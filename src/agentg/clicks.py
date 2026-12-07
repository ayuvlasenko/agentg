import asyncio
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from dataclasses import dataclass, replace
from functools import partial

from telethon import TelegramClient
from telethon.tl import functions, types
from telethon.tl.custom import Message, MessageButton

from agentg import log, miniapps
from agentg.buttons import ButtonSelector, locate_button
from agentg.errors import AgentgError, option_name
from agentg.reaction import Waiting, acted_and_counted, collect, other_chat
from agentg.serialize import serialize_button, serialize_callback_answer, serialize_message
from agentg.watch import SNAPSHOT_SIZE, ChatSignals, Snapshot, snapshot_of, standing_if_given, take_snapshot

CALLBACK_ANSWER_SECONDS = 3.0
ANSWERED_TYPES = (types.InlineButtonTypeCallback, types.InlineButtonTypeGame)
BUTTON_OF_OPTION = {
    "choose": types.ButtonTypeRequestPeer,
    "share_phone": types.ButtonTypeRequestPhone,
    "location": types.ButtonTypeRequestGeoLocation,
    "web_data": types.ButtonTypeSimpleWebView,
}


@dataclass(frozen=True)
class RequestedData:
    share_phone: bool = False
    location: tuple[float, float] | None = None
    chosen: tuple = ()
    web_data: str | None = None

    def given(self) -> dict[str, bool]:
        return {
            "choose": bool(self.chosen),
            "share_phone": self.share_phone,
            "location": self.location is not None,
            "web_data": self.web_data is not None,
        }


NOTHING_REQUESTED = RequestedData()


@dataclass(frozen=True)
class Chosen:
    peer_ids: list[int]


@dataclass(frozen=True)
class WebData:
    data: str


async def press_button(
    client: TelegramClient,
    peer,
    message_id: int | None,
    selector: ButtonSelector,
    waiting: Waiting | None,
    watch=None,
    requested: RequestedData = NOTHING_REQUESTED,
) -> dict:
    watch = await other_chat(client, peer, watch)
    watched = peer if watch is None else watch
    listening = ChatSignals().listen(client, watched) if waiting is not None else nullcontext()
    with listening as signals:
        watches_this_chat = waiting is not None and watch is None
        reads_recent = watches_this_chat or message_id is None
        recent = await client.get_messages(peer, limit=SNAPSHOT_SIZE) if reads_recent else []
        message, button = await locate_button(client, peer, recent, message_id, selector)
        _check_options(button, requested)
        if requested.web_data is None:
            shown = await _shown_without_the_bot(client, peer, message, button)
            if shown is not None:
                return _local_payload(message, button, shown, waiting)
        _check_sharing(button, requested)

        press = _press_of(client, peer, message, button, requested, _answer_window(waiting))
        if waiting is None:
            return _click_payload(message, button, await press())
        if watch is None:
            snapshot = snapshot_of(recent, extra=[message])
        else:
            snapshot = await take_snapshot(client, watch)
        payload = await _click_and_collect(
            client, watched, message, button, press, snapshot, signals, waiting, track_sent=watch is None
        )
        if watch is None and "sent" in payload:
            payload["last_id"] = max(payload["last_id"], payload["sent"]["id"])
        return payload


def describe_click(outcome: object) -> dict:
    match outcome:
        case types.messages.BotCallbackAnswer() | None:
            return {"callback": serialize_callback_answer(outcome)}
        case Message():
            return {"sent": serialize_message(outcome)}
        case Chosen():
            return {"chosen": outcome.peer_ids}
        case WebData():
            return {"web_data": outcome.data}
    return {}


def _press_of(
    client: TelegramClient,
    peer,
    message: Message,
    button: MessageButton,
    requested: RequestedData,
    answer_seconds: float,
) -> Callable[[], Awaitable[object]]:
    if isinstance(button.button.type, types.ButtonTypeRequestPeer):
        return partial(_send_choice, client, peer, message, button, requested.chosen)
    if requested.web_data is not None:
        return partial(_send_web_data, client, message, button, requested.web_data)
    if isinstance(button.button.type, types.ButtonTypeDefault) and not message.is_private:
        return partial(client.send_message, peer, button.text, reply_to=message.id, parse_mode=None)
    return partial(_answer, button, requested.share_phone, requested.location, answer_seconds)


async def _shown_without_the_bot(
    client: TelegramClient, peer, message: Message, button: MessageButton
) -> dict | None:
    match button.button.type:
        case types.InlineButtonTypeUrl(url=url) | types.InlineButtonTypeUrlAuth(url=url):
            return {"url": url}
        case types.InlineButtonTypeCopy(copy_text=text):
            return {"copied": text}
        case types.InlineButtonTypeUserProfile(user_id=user_id):
            return {"user_id": user_id}
        case types.InlineButtonTypeSwitchInline(query=query, same_peer=same_peer):
            return {"switch_inline": {"query": query, "same_peer": bool(same_peer)}}
        case types.InlineButtonTypeWebView(url=url):
            return await miniapps.button_app(client, peer, await message.get_input_sender(), url)
        case types.ButtonTypeSimpleWebView(url=url):
            return await miniapps.keyboard_app(client, await message.get_input_sender(), url)
    return None


def _local_payload(message: Message, button: MessageButton, shown: dict, waiting: Waiting | None) -> dict:
    if waiting is not None and (waiting.expecting or waiting.expect_silence):
        raise AgentgError(
            "nothing_to_expect",
            "This button sends nothing to the bot, so an expectation cannot be checked",
            button=serialize_button(button.button),
        )
    log.note("clicked", message=message.id, button=button.text, shown=next(iter(shown)))
    return {"message_id": message.id, "button": serialize_button(button.button), **shown}


async def _click_and_collect(
    client: TelegramClient,
    watched,
    message: Message,
    button: MessageButton,
    press: Callable[[], Awaitable[object]],
    snapshot: Snapshot,
    signals: ChatSignals,
    waiting: Waiting,
    track_sent: bool,
) -> dict:
    signals.act_begins()
    if isinstance(button.button.type, ANSWERED_TYPES):
        outcome, collected = await _press_while_collecting(
            client, watched, press, snapshot, signals, waiting, track_sent
        )
    else:
        outcome, standing = await acted_and_counted(client, watched, press)
        _note_outcome(outcome, signals, track_sent)
        collected = await collect(client, watched, replace(snapshot, standing=standing), signals, waiting)

    if collected["status"] == "no_reaction" and _is_reaction(outcome):
        collected["status"] = "ok"
    return _click_payload(message, button, outcome) | collected


async def _press_while_collecting(
    client: TelegramClient,
    watched,
    press: Callable[[], Awaitable[object]],
    snapshot: Snapshot,
    signals: ChatSignals,
    waiting: Waiting,
    track_sent: bool,
) -> tuple[object, dict]:
    signals.expect_answer()
    answering = asyncio.ensure_future(press())
    answering.add_done_callback(lambda task: _signal_outcome(task, signals, track_sent))
    counting = asyncio.ensure_future(standing_if_given(client, watched))

    async def collect_once_counted() -> dict:
        counted = replace(snapshot, standing=await counting)
        return await collect(client, watched, counted, signals, waiting)

    watching = asyncio.ensure_future(collect_once_counted())
    done, _ = await asyncio.wait({answering, watching}, return_when=asyncio.FIRST_EXCEPTION)
    failed = next((task for task in done if task.exception() is not None), None)
    if failed is not None:
        answering.cancel()
        watching.cancel()
        raise failed.exception()
    return await answering, await watching


def _check_options(button: MessageButton, requested: RequestedData) -> None:
    given = requested.given()
    for name, kind in BUTTON_OF_OPTION.items():
        if given[name] and not isinstance(button.button.type, kind):
            raise AgentgError(
                "option_not_for_button",
                f"{option_name(name)} goes with another type of button than this one",
                button=serialize_button(button.button),
            )


def _check_sharing(button: MessageButton, requested: RequestedData) -> None:
    kind = button.button.type
    if isinstance(kind, types.ButtonTypeRequestPeer) and not requested.chosen:
        raise AgentgError(
            "choice_required",
            "This button asks to choose a user or a chat for the bot. "
            f"Name each one with {option_name('choose')}",
            button=serialize_button(button.button),
        )
    if isinstance(kind, types.ButtonTypeRequestPhone) and not requested.share_phone:
        raise AgentgError(
            "share_phone_required",
            "This button sends the account's phone number to the bot. "
            f"Allow it with {option_name('share_phone')}",
            button=serialize_button(button.button),
        )
    if isinstance(kind, types.ButtonTypeRequestGeoLocation) and requested.location is None:
        raise AgentgError(
            "location_required",
            f"This button sends a location. Give its latitude and longitude with {option_name('location')}",
            button=serialize_button(button.button),
        )


def _answer_window(waiting: Waiting | None) -> float:
    if waiting is None:
        return CALLBACK_ANSWER_SECONDS
    return waiting.timeout if waiting.expect_silence else min(CALLBACK_ANSWER_SECONDS, waiting.timeout)


async def _answer(
    button: MessageButton,
    share_phone: bool = False,
    location: tuple[float, float] | None = None,
    answer_seconds: float = CALLBACK_ANSWER_SECONDS,
) -> object:
    share_geo = None if location is None else (location[1], location[0])
    pressing = asyncio.ensure_future(button.click(share_phone=share_phone or None, share_geo=share_geo))
    if not isinstance(button.button.type, ANSWERED_TYPES):
        return await pressing
    done, _ = await asyncio.wait({pressing}, timeout=answer_seconds)
    if not done:
        pressing.cancel()
        return None
    return pressing.result()


async def _send_choice(
    client: TelegramClient, peer, message: Message, button: MessageButton, chosen: tuple
) -> Chosen:
    await client(
        functions.messages.SendBotRequestedPeerRequest(
            peer, button.button.type.button_id, list(chosen), msg_id=message.id
        )
    )
    return Chosen([await client.get_peer_id(choice) for choice in chosen])


async def _send_web_data(
    client: TelegramClient, message: Message, button: MessageButton, data: str
) -> WebData:
    bot = await message.get_input_sender()
    await client(functions.messages.SendWebViewDataRequest(bot, button.text, data))
    return WebData(data)


def _signal_outcome(task: asyncio.Future, signals: ChatSignals, track_sent: bool) -> None:
    if not task.cancelled() and task.exception() is None:
        _note_outcome(task.result(), signals, track_sent)
    signals.answer_came()


def _note_outcome(outcome: object, signals: ChatSignals, track_sent: bool) -> None:
    if _is_reaction(outcome):
        signals.react(outcome.message)
    elif track_sent and isinstance(outcome, Message):
        signals.track_own(serialize_message(outcome))


def _click_payload(message: Message, button: MessageButton, outcome: object) -> dict:
    payload = {"message_id": message.id, "button": serialize_button(button.button), **describe_click(outcome)}
    log.note(
        "clicked",
        message=message.id,
        button=button.text,
        answered=payload.get("callback", {}).get("answered"),
    )
    return payload


def _is_reaction(outcome: object) -> bool:
    return isinstance(outcome, types.messages.BotCallbackAnswer) and bool(outcome.message or outcome.url)

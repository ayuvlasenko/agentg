import asyncio
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, replace
from functools import partial

from telethon import TelegramClient
from telethon.tl import functions, types
from telethon.tl.custom import Message, MessageButton

from agentg import log, miniapps
from agentg.buttons import button_labels, find_button
from agentg.content import post
from agentg.errors import EXIT_EXPECTATION_FAILED, EXIT_NO_REACTION, AgentgError, option
from agentg.serialize import (
    serialize_button,
    serialize_callback_answer,
    serialize_inline_result,
    serialize_message,
)
from agentg.watch import (
    SNAPSHOT_SIZE,
    ChatSignals,
    Snapshot,
    Standing,
    read_until,
    snapshot_of,
    standing_if_given,
    standing_of,
    take_snapshot,
    watch_changes,
    with_own_reactions_as_in,
)

CALLBACK_ANSWER_SECONDS = 3.0
ANSWERED_TYPES = (types.InlineButtonTypeCallback, types.InlineButtonTypeGame)
REPLY_KEYBOARDS = (types.ReplyKeyboardMarkup, types.ReplyKeyboardHide)
BUTTON_OF_OPTION = {
    "choose": types.ButtonTypeRequestPeer,
    "share_phone": types.ButtonTypeRequestPhone,
    "location": types.ButtonTypeRequestGeoLocation,
    "web_data": types.ButtonTypeSimpleWebView,
}

STATUS_EXIT_CODES = {
    "no_reaction": EXIT_NO_REACTION,
    "expectation_failed": EXIT_EXPECTATION_FAILED,
}


DEFAULT_TIMEOUT = 15.0
DEFAULT_SETTLE = 1.0


@dataclass(frozen=True)
class Waiting:
    timeout: float
    settle: float
    expect: str | None = None
    expect_button: str | None = None
    expect_silence: bool = False

    @property
    def expecting(self) -> bool:
        return self.expect is not None or self.expect_button is not None


@dataclass(frozen=True)
class Chosen:
    peer_ids: list[int]


@dataclass(frozen=True)
class WebData:
    data: str


async def observe(
    client: TelegramClient,
    watched,
    act: Callable[[], Awaitable[dict]],
    waiting: Waiting | None,
    track_sent: bool = False,
    also: Iterable[int] = (),
    reacted_as: Iterable[dict] = (),
) -> dict:
    if waiting is None:
        return await act()

    signals = ChatSignals().listen(client, watched)
    try:
        snapshot = await take_snapshot(client, watched, also)
        signals.act_begins()
        done, standing = await acted_and_counted(client, watched, act)
        snapshot = replace(snapshot, standing=standing)
        if track_sent:
            for message in own_messages(done):
                signals.track_own(message)
        for message in reacted_as:
            snapshot = with_own_reactions_as_in(snapshot, message)
        return done | await collect(client, watched, snapshot, signals, waiting)
    finally:
        signals.close()


async def acted_and_counted(
    client: TelegramClient, watched, act: Callable[[], Awaitable[object]]
) -> tuple[object, Standing]:
    acting = asyncio.ensure_future(act())
    counting = asyncio.ensure_future(standing_if_given(client, watched))
    try:
        return await acting, await counting
    except BaseException:
        acting.cancel()
        counting.cancel()
        raise


def own_messages(done: dict) -> list[dict]:
    return done.get("album") or [done[label] for label in ("sent", "edited") if label in done]


async def send_message(
    client: TelegramClient,
    peer,
    content: dict,
    waiting: Waiting | None,
    reply_to: int | None = None,
    watch=None,
) -> dict:
    return await send_and_observe(
        client, peer, partial(post, client, peer, content, reply_to), waiting, watch
    )


async def inline_results(client: TelegramClient, peer, bot, query: str, offset: str | None) -> dict:
    results = await client.inline_query(bot, query, entity=peer, offset=offset)
    payload = {
        "results": [
            {"index": index, **serialize_inline_result(result)} for index, result in enumerate(results)
        ],
        "more": bool(results.next_offset),
    }
    if results.next_offset:
        payload["next"] = results.next_offset
    if results.switch_pm is not None:
        payload["switch_pm"] = {"text": results.switch_pm.text, "start_param": results.switch_pm.start_param}
    return payload


async def send_inline_result(
    client: TelegramClient,
    peer,
    bot,
    query: str,
    pick: int,
    waiting: Waiting | None,
    offset: str | None = None,
    watch=None,
) -> dict:
    async def post_result() -> list[Message]:
        results = await client.inline_query(bot, query, entity=peer, offset=offset)
        if pick >= len(results):
            raise AgentgError(
                "result_not_found",
                f"The bot returned {len(results)} results, so there is no result {pick}",
                results=len(results),
            )
        return [await results[pick].click(peer)]

    return await send_and_observe(client, peer, post_result, waiting, watch)


async def send_and_observe(
    client: TelegramClient,
    peer,
    post_messages: Callable[[], Awaitable[list[Message]]],
    waiting: Waiting | None,
    watch,
    label: str = "sent",
) -> dict:
    watch = await other_chat(client, peer, watch)

    async def act() -> dict:
        sent = [serialize_message(message) for message in await post_messages()]
        ids = ",".join(str(message["id"]) for message in sent)
        log.note(label, id=ids, expecting=waiting is not None and waiting.expecting)
        return {label: sent[0], "album": sent} if len(sent) > 1 else {label: sent[0]}

    payload = await observe(client, peer if watch is None else watch, act, waiting, track_sent=watch is None)
    if waiting is not None and watch is None:
        payload["last_id"] = max(payload["last_id"], *(message["id"] for message in own_messages(payload)))
    return payload


async def press_button(
    client: TelegramClient,
    peer,
    message_id: int | None,
    waiting: Waiting | None,
    *,
    text: str | None = None,
    position: tuple[int, int] | None = None,
    data: str | None = None,
    watch=None,
    share_phone: bool = False,
    location: tuple[float, float] | None = None,
    chosen: tuple = (),
    web_data: str | None = None,
) -> dict:
    watch = await other_chat(client, peer, watch)
    watched = peer if watch is None else watch
    signals = ChatSignals().listen(client, watched) if waiting else None
    try:
        watches_this_chat = waiting is not None and watch is None
        recent = (
            await client.get_messages(peer, limit=SNAPSHOT_SIZE)
            if watches_this_chat or message_id is None
            else []
        )
        message, button = await locate_button(
            client, peer, recent, message_id, text=text, position=position, data=data
        )
        _check_options(
            button,
            {
                "choose": bool(chosen),
                "share_phone": share_phone,
                "location": location is not None,
                "web_data": web_data is not None,
            },
        )
        shown = None if web_data is not None else await _shown_without_the_bot(client, peer, message, button)
        if shown is not None:
            return _local_payload(message, button, shown, waiting)
        _check_sharing(button, share_phone, location, chosen)

        answer_seconds = _answer_window(waiting)
        if isinstance(button.button.type, types.ButtonTypeRequestPeer):
            press = partial(_send_choice, client, peer, message, button, chosen)
        elif web_data is not None:
            press = partial(_send_web_data, client, message, button, web_data)
        elif isinstance(button.button.type, types.ButtonTypeDefault) and not message.is_private:
            press = partial(client.send_message, peer, button.text, reply_to=message.id, parse_mode=None)
        else:
            press = partial(_answer, button, share_phone, location, answer_seconds)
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
    finally:
        if signals is not None:
            signals.close()


async def other_chat(client: TelegramClient, peer, watch):
    if watch is None or await client.get_peer_id(watch) == await client.get_peer_id(peer):
        return None
    return watch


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
    signals.answer_pending = True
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


def _check_options(button: MessageButton, given: dict[str, bool]) -> None:
    for name, kind in BUTTON_OF_OPTION.items():
        if given[name] and not isinstance(button.button.type, kind):
            raise AgentgError(
                "option_not_for_button",
                f"{option(name)} goes with another type of button than this one",
                button=serialize_button(button.button),
            )


def _check_sharing(
    button: MessageButton, share_phone: bool, location: tuple[float, float] | None, chosen: tuple
) -> None:
    kind = button.button.type
    if isinstance(kind, types.ButtonTypeRequestPeer) and not chosen:
        raise AgentgError(
            "choice_required",
            f"This button asks to choose a user or a chat for the bot. Name each one with {option('choose')}",
            button=serialize_button(button.button),
        )
    if isinstance(kind, types.ButtonTypeRequestPhone) and not share_phone:
        raise AgentgError(
            "share_phone_required",
            f"This button sends the account's phone number to the bot. Allow it with {option('share_phone')}",
            button=serialize_button(button.button),
        )
    if isinstance(kind, types.ButtonTypeRequestGeoLocation) and location is None:
        raise AgentgError(
            "location_required",
            f"This button sends a location. Give its latitude and longitude with {option('location')}",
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
    client: TelegramClient, peer, message: Message, button: MessageButton, chosen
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


async def wait_for(
    client: TelegramClient, peer, after: int, waiting: Waiting, seen: dict[int, dict] | None = None
) -> dict:
    standing = await standing_of(client, peer)
    signals = ChatSignals().listen(client, peer)
    deadline = time.monotonic() + waiting.timeout
    try:
        earlier = await read_until(
            deadline, client.get_messages(peer, limit=SNAPSHOT_SIZE, offset_id=after + 1)
        )
        edited_meanwhile = signals.edited_ids()
        read = {
            message.id: serialize_message(message)
            for message in earlier or []
            if message.id not in edited_meanwhile
        }
        snapshot = Snapshot(read | (seen or {}), after, standing)
        left = replace(waiting, timeout=max(deadline - time.monotonic(), 0.0))
        return await collect(
            client, peer, snapshot, signals, left, from_cursor=True, prepared=earlier is not None
        )
    finally:
        signals.close()


async def collect(
    client: TelegramClient,
    peer,
    snapshot: Snapshot,
    signals: ChatSignals,
    waiting: Waiting,
    from_cursor: bool = False,
    prepared: bool = True,
) -> dict:
    result = await watch_changes(
        client,
        peer,
        snapshot,
        timeout=waiting.timeout,
        settle=waiting.settle,
        expect=waiting.expect,
        expect_button=waiting.expect_button,
        signals=signals,
        from_cursor=from_cursor,
    )
    reacted = bool(result.changes) or signals.reacted_at is not None
    if waiting.expect_silence and not reacted and not (prepared and result.read_to_the_end):
        raise AgentgError(
            "history_not_read",
            "Telegram did not return the chat's messages in time, so the silence is unchecked. Run it "
            f"again, with a longer {option('timeout')} when a long backlog is to be read",
        )
    if waiting.expect_silence:
        status = "expectation_failed" if reacted else "ok"
    elif waiting.expecting and not result.matched:
        status = "expectation_failed"
    elif not reacted:
        status = "no_reaction"
    else:
        status = "ok"

    log.note("result", status=status, changes=len(result.changes))
    payload = {
        "status": status,
        "changes": result.changes,
        "settled": result.settled,
        "last_id": result.last_id,
    }
    if waiting.expecting:
        payload["matched"] = result.matched
    if waiting.expect_silence:
        payload["matched"] = not reacted
    return payload


async def locate_button(
    client: TelegramClient,
    peer,
    recent: list[Message],
    message_id: int | None,
    *,
    text: str | None,
    position: tuple[int, int] | None,
    data: str | None,
) -> tuple[Message, MessageButton]:
    if message_id is not None:
        message = next((message for message in recent if message.id == message_id), None)
        message = message or await client.get_messages(peer, ids=message_id)
        if message is None:
            raise AgentgError("message_not_found", f"Message {message_id} does not exist in this chat")
        rows = await message.get_buttons()
        if not rows:
            raise AgentgError("no_buttons", f"Message {message_id} has no buttons")
        return message, find_button(rows, text=text, position=position, data=data)

    newest_rows = None
    replaced = _replaced_keyboards(recent)
    for message in recent:
        skipped = message.id in replaced or _keyboard_of_others(message)
        rows = await message.get_buttons() if message.reply_markup and not skipped else None
        if not rows:
            continue
        newest_rows = newest_rows or rows
        try:
            return message, find_button(rows, text=text, position=position, data=data)
        except AgentgError as error:
            if error.code != "button_not_found":
                raise
    raise AgentgError(
        "button_not_found",
        f"None of the last {SNAPSHOT_SIZE} messages has a matching button",
        newest_buttons=button_labels(newest_rows) if newest_rows else [],
    )


def _replaced_keyboards(recent: list[Message]) -> set[int]:
    newer_sent, hidden_by, replaced = False, set(), set()
    for message in recent:
        if not isinstance(message.reply_markup, REPLY_KEYBOARDS) or _keyboard_of_others(message):
            continue
        if isinstance(message.reply_markup, types.ReplyKeyboardHide):
            hidden_by.add(message.sender_id)
            continue
        if newer_sent or message.sender_id in hidden_by:
            replaced.add(message.id)
        newer_sent = True
    return replaced


def _keyboard_of_others(message: Message) -> bool:
    markup = message.reply_markup
    selective = isinstance(markup, REPLY_KEYBOARDS) and bool(markup.selective)
    return selective and not message.is_private and not message.mentioned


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

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial

from telethon import TelegramClient
from telethon.tl import types
from telethon.tl.custom import Message, MessageButton

from agentg import log
from agentg.buttons import button_labels, find_button
from agentg.content import post
from agentg.errors import EXIT_EXPECTATION_FAILED, EXIT_NO_REACTION, AgentgError
from agentg.serialize import serialize_button, serialize_callback_answer, serialize_message
from agentg.watch import SNAPSHOT_SIZE, ChatSignals, Snapshot, snapshot_of, take_snapshot, watch_changes

CALLBACK_ANSWER_SECONDS = 3.0
ANSWERED_TYPES = (types.InlineButtonTypeCallback, types.InlineButtonTypeGame)

STATUS_EXIT_CODES = {
    "no_reaction": EXIT_NO_REACTION,
    "expectation_failed": EXIT_EXPECTATION_FAILED,
}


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


def parse_peer(value: str | int) -> str | int:
    if isinstance(value, int):
        return value
    return int(value) if value.lstrip("-").isdigit() else value


async def observe(
    client: TelegramClient,
    watched,
    act: Callable[[], Awaitable[dict]],
    waiting: Waiting | None,
    track_sent: bool = False,
) -> dict:
    if waiting is None:
        return await act()

    signals = ChatSignals().listen(client, watched)
    try:
        snapshot = (await take_snapshot(client, watched)).with_queued(*signals.drain())
        done = await act()
        if track_sent:
            for message in done.get("album", [done["sent"]]):
                signals.track_sent(message)
        return done | await collect(client, watched, snapshot, signals, waiting)
    finally:
        signals.close()


async def send_message(
    client: TelegramClient,
    peer,
    content: dict,
    waiting: Waiting | None,
    reply_to: int | None = None,
    watch=None,
) -> dict:
    watch = await _other_chat(client, peer, watch)

    async def act() -> dict:
        sent = [serialize_message(message) for message in await post(client, peer, content, reply_to)]
        ids = ",".join(str(message["id"]) for message in sent)
        log.note("sent", id=ids, expecting=waiting is not None and waiting.expecting)
        return {"sent": sent[0], "album": sent} if len(sent) > 1 else {"sent": sent[0]}

    payload = await observe(client, peer if watch is None else watch, act, waiting, track_sent=watch is None)
    if waiting is not None and watch is None:
        sent_ids = [message["id"] for message in payload.get("album", [payload["sent"]])]
        payload["last_id"] = max(payload["last_id"], *sent_ids)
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
) -> dict:
    watch = await _other_chat(client, peer, watch)
    watched = peer if watch is None else watch
    signals = ChatSignals().listen(client, watched) if waiting else None
    try:
        needs_recent = (waiting is not None and watch is None) or message_id is None
        recent = await client.get_messages(peer, limit=SNAPSHOT_SIZE) if needs_recent else []
        message, button = await locate_button(
            client, peer, recent, message_id, text=text, position=position, data=data
        )
        if isinstance(button.button.type, types.InlineButtonTypeUrl):
            return _open_url(message, button, waiting)
        _check_sharing(button, share_phone, location)

        answer_seconds = waiting.timeout if waiting is not None and waiting.expect_silence else None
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


async def _other_chat(client: TelegramClient, peer, watch):
    if watch is None or await client.get_peer_id(watch) == await client.get_peer_id(peer):
        return None
    return watch


def _open_url(message: Message, button: MessageButton, waiting: Waiting | None) -> dict:
    if waiting is not None and (waiting.expecting or waiting.expect_silence):
        raise AgentgError(
            "nothing_to_expect",
            "A url button sends nothing to the bot, so an expectation cannot be checked",
            button=serialize_button(button.button),
        )
    log.note("clicked", message=message.id, button=button.text, url=True)
    return {"message_id": message.id, "button": serialize_button(button.button), "url": button.url}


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
    snapshot = snapshot.with_queued(*signals.drain())
    if isinstance(button.button.type, ANSWERED_TYPES):
        outcome, collected = await _press_while_collecting(
            client, watched, press, snapshot, signals, waiting, track_sent
        )
    else:
        outcome = await press()
        _note_outcome(outcome, signals, track_sent)
        collected = await collect(client, watched, snapshot, signals, waiting)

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
    answering = asyncio.ensure_future(press())
    answering.add_done_callback(lambda task: _signal_outcome(task, signals, track_sent))
    watching = asyncio.ensure_future(collect(client, watched, snapshot, signals, waiting))
    done, _ = await asyncio.wait({answering, watching}, return_when=asyncio.FIRST_EXCEPTION)
    failed = next((task for task in done if task.exception() is not None), None)
    if failed is not None:
        answering.cancel()
        watching.cancel()
        raise failed.exception()
    return await answering, await watching


def _check_sharing(button: MessageButton, share_phone: bool, location: tuple[float, float] | None) -> None:
    kind = button.button.type
    if isinstance(kind, types.ButtonTypeRequestPhone) and not share_phone:
        raise AgentgError(
            "share_phone_required",
            "This button sends the account's phone number to the bot. Pass --share-phone to press it",
            button=serialize_button(button.button),
        )
    if isinstance(kind, types.ButtonTypeRequestGeoLocation) and location is None:
        raise AgentgError(
            "location_required",
            "This button sends a location. Pass --location with the latitude and longitude to send",
            button=serialize_button(button.button),
        )


async def _answer(
    button: MessageButton,
    share_phone: bool = False,
    location: tuple[float, float] | None = None,
    answer_seconds: float | None = None,
) -> object:
    share_geo = None if location is None else (location[1], location[0])
    pressing = asyncio.ensure_future(button.click(share_phone=share_phone or None, share_geo=share_geo))
    if not isinstance(button.button.type, ANSWERED_TYPES):
        return await pressing
    window = CALLBACK_ANSWER_SECONDS if answer_seconds is None else answer_seconds
    done, _ = await asyncio.wait({pressing}, timeout=window)
    if not done:
        pressing.cancel()
        return None
    return pressing.result()


def _signal_outcome(task: asyncio.Future, signals: ChatSignals, track_sent: bool) -> None:
    if task.cancelled() or task.exception() is not None:
        return
    _note_outcome(task.result(), signals, track_sent)


def _note_outcome(outcome: object, signals: ChatSignals, track_sent: bool) -> None:
    if _is_reaction(outcome):
        signals.react()
    elif track_sent and isinstance(outcome, Message):
        signals.track_sent(serialize_message(outcome))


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


async def wait_for(client: TelegramClient, peer, after: int, waiting: Waiting) -> dict:
    signals = ChatSignals().listen(client, peer)
    try:
        return await collect(client, peer, Snapshot({}, after), signals, waiting, from_cursor=True)
    finally:
        signals.close()


async def collect(
    client: TelegramClient,
    peer,
    snapshot: Snapshot,
    signals: ChatSignals,
    waiting: Waiting,
    from_cursor: bool = False,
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
    for message in recent:
        rows = await message.get_buttons() if message.reply_markup else None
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


def describe_click(outcome: object) -> dict:
    match outcome:
        case types.messages.BotCallbackAnswer() | None:
            return {"callback": serialize_callback_answer(outcome)}
        case Message():
            return {"sent": serialize_message(outcome)}
    return {}

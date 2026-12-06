import asyncio
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, replace

from telethon import TelegramClient
from telethon.tl.custom import Message

from agentg import log
from agentg.errors import AgentgError, option_name
from agentg.serialize import serialize_message
from agentg.watch import (
    SNAPSHOT_SIZE,
    ChatSignals,
    Snapshot,
    Standing,
    read_until,
    standing_if_given,
    standing_of,
    take_snapshot,
    watch_changes,
    with_own_reactions_as_in,
)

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

    with ChatSignals().listen(client, watched) as signals:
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


async def other_chat(client: TelegramClient, peer, watch):
    if watch is None or await client.get_peer_id(watch) == await client.get_peer_id(peer):
        return None
    return watch


async def wait_for(
    client: TelegramClient, peer, after: int, waiting: Waiting, seen: dict[int, dict] | None = None
) -> dict:
    standing = await standing_of(client, peer)
    with ChatSignals().listen(client, peer) as signals:
        deadline = time.monotonic() + waiting.timeout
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
            f"again, with a longer {option_name('timeout')} when a long backlog is to be read",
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

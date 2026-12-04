import asyncio
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

from telethon import TelegramClient, events
from telethon.tl import types
from telethon.tl.custom import Message

from agentg import log
from agentg.serialize import serialize_message

SNAPSHOT_SIZE = 10
NEW_MESSAGES_LIMIT = 100
REFRESH_LIMIT = 100
TYPING_SECONDS = 6
FALLBACK_POLL_SECONDS = 2.0


@dataclass(frozen=True)
class Snapshot:
    messages: dict[int, dict]
    last_id: int
    same_second_edits: dict[int, list[dict]] = field(default_factory=dict)

    def with_queued(self, messages: list[Message], deleted: set[int]) -> "Snapshot":
        newer = {
            message.id: serialize_message(message)
            for message in messages
            if message.id > self.last_id or _edited_after(message, self.messages.get(message.id))
        }
        known = {key: value for key, value in (self.messages | newer).items() if key not in deleted}
        same_second_edits = dict(self.same_second_edits)
        for message in messages:
            read = self.messages.get(message.id)
            if message.id in known and read is not None and _edited_in_the_same_second(message, read):
                same_second_edits[message.id] = [
                    *same_second_edits.get(message.id, []),
                    serialize_message(message),
                ]
        return Snapshot(known, max([self.last_id, *newer]), same_second_edits)


def _edited_after(message: Message, known: dict | None) -> bool:
    if known is None or message.edit_date is None:
        return False
    stored_edit = known.get("edit_date")
    return stored_edit is None or message.edit_date > datetime.fromisoformat(stored_edit)


def _edited_in_the_same_second(message: Message, read: dict) -> bool:
    stored_edit = read.get("edit_date")
    return (
        message.edit_date is not None
        and stored_edit is not None
        and message.edit_date == datetime.fromisoformat(stored_edit)
    )


def _stored_version(message: dict) -> datetime:
    return datetime.fromisoformat(message.get("edit_date") or message["date"])


@dataclass(frozen=True)
class WatchResult:
    changes: list[dict]
    settled: bool
    last_id: int
    matched: bool = False


async def take_snapshot(client: TelegramClient, peer) -> Snapshot:
    return snapshot_of(await client.get_messages(peer, limit=SNAPSHOT_SIZE))


def snapshot_of(recent: list[Message], extra: Iterable[Message] = ()) -> Snapshot:
    messages = {message.id: serialize_message(message) for message in [*recent, *extra]}
    last_id = max((message.id for message in recent), default=0)
    return Snapshot(messages, last_id)


class ChatSignals:
    def __init__(self):
        self._changed = asyncio.Event()
        self._messages: list[Message] = []
        self._deleted: set[int] = set()
        self.sent: dict[int, dict] = {}
        self._typing: dict[int | None, float] = {}
        self._client: TelegramClient | None = None
        self._channel_id: int | None = None
        self.reacted_at: float | None = None

    @property
    def typing_until(self) -> float:
        return max(self._typing.values(), default=0.0)

    @property
    def in_channel(self) -> bool:
        return self._channel_id is not None

    def listen(self, client: TelegramClient, peer) -> "ChatSignals":
        self._client = client
        self._channel_id = peer.channel_id if isinstance(peer, types.InputPeerChannel) else None
        client.add_event_handler(self.on_message, events.NewMessage(chats=peer))
        client.add_event_handler(self.on_edit, events.MessageEdited(chats=peer))
        client.add_event_handler(
            self.on_delete, events.Raw((types.UpdateDeleteMessages, types.UpdateDeleteChannelMessages))
        )
        client.add_event_handler(self.on_typing, events.UserUpdate(chats=peer))
        return self

    def close(self) -> None:
        if self._client is not None:
            for handler in (self.on_message, self.on_edit, self.on_delete, self.on_typing):
                self._client.remove_event_handler(handler)

    async def on_message(self, event) -> None:
        log.note("update", kind="new", id=event.message.id, out=bool(event.out))
        if not event.out:
            self._typing.pop(event.message.sender_id, None)
        self._messages.append(event.message)
        self._changed.set()

    async def on_edit(self, event) -> None:
        log.note("update", kind="edited", id=event.message.id)
        self._messages.append(event.message)
        self._changed.set()

    async def on_delete(self, update) -> None:
        if not self._in_watched_chat(update):
            return
        log.note("update", kind="deleted", ids=",".join(map(str, update.messages)))
        self._deleted.update(update.messages)
        self._changed.set()

    def _in_watched_chat(self, update) -> bool:
        if isinstance(update, types.UpdateDeleteChannelMessages):
            return update.channel_id == self._channel_id
        return self._channel_id is None

    async def on_typing(self, event) -> None:
        if event.action is None:
            return
        log.note("update", kind="typing", sender=event.sender_id, action=type(event.action).__name__)
        if event.cancel:
            self._typing.pop(event.sender_id, None)
        else:
            self._typing[event.sender_id] = time.monotonic() + TYPING_SECONDS

    def track_sent(self, message: dict) -> None:
        self.sent[message["id"]] = message

    def react(self) -> None:
        self.reacted_at = time.monotonic()
        self._changed.set()

    async def wait(self, seconds: float) -> None:
        if seconds > 0:
            try:
                await asyncio.wait_for(self._changed.wait(), seconds)
            except TimeoutError:
                pass
        self._changed.clear()

    def drain(self) -> tuple[list[Message], set[int]]:
        messages, deleted = self._messages, self._deleted
        self._messages, self._deleted = [], set()
        return messages, deleted


class Collection:
    def __init__(self, snapshot: Snapshot, from_cursor: bool, certain_deletions: bool):
        self.snapshot = snapshot
        self.from_cursor = from_cursor
        self.certain_deletions = certain_deletions
        self.known: dict[int, dict | None] = dict(snapshot.messages)
        self.changes: dict[int, dict] = {}
        self.revisions: list[dict] = []
        self.polled_through = snapshot.last_id
        self.read_through = snapshot.last_id
        self.caught_up = True
        self._deferred_messages: list[Message] = []
        self._deferred_deletions: list[int] = []
        self._versions: dict[int, datetime] = {}
        self._snapshot_versions = {
            message_id: _stored_version(message) for message_id, message in snapshot.messages.items()
        }
        self._refresh_from = 0

    def ordered(self) -> list[dict]:
        return [self.changes[key] for key in sorted(self.changes)]

    def last_id(self) -> int:
        new_ids = [change["id"] for change in self.changes.values() if change["change"] == "new"]
        read = self.read_through if self.from_cursor else self.snapshot.last_id
        return max([read, *new_ids])

    def remember_sent(self, sent: dict[int, dict]) -> None:
        for message_id, message in sent.items():
            self.known.setdefault(message_id, message)

    def apply_events(self, messages: list[Message], deleted: Iterable[int]) -> bool:
        changed = False
        for message in messages:
            if self._below_cursor(message.id):
                continue
            if not self._read_past(message.id):
                self._deferred_messages.append(message)
            elif message.out:
                changed |= self._remember_own(message, live=True)
            else:
                changed |= self._record(message, self._kind(message.id))
        for message_id in deleted:
            if self._below_cursor(message_id):
                continue
            if not self._read_past(message_id):
                self._deferred_deletions.append(message_id)
            else:
                changed |= self._record_deletion(message_id, self.certain_deletions)
        return changed

    async def poll(self, client: TelegramClient, peer) -> bool:
        changed = await self._refresh(client, peer) if self.caught_up else False
        fresh = await client.get_messages(
            peer, min_id=self.polled_through, limit=NEW_MESSAGES_LIMIT, reverse=True
        )
        self.caught_up = len(fresh) < NEW_MESSAGES_LIMIT
        if fresh:
            self.read_through = max(self.read_through, *(message.id for message in fresh))
        if not self.caught_up:
            self.polled_through = self.read_through

        for message in fresh:
            if message.out:
                changed |= self._remember_own(message, live=False)
            else:
                changed |= self._record(message, "new")

        messages, deletions = self._deferred_messages, self._deferred_deletions
        self._deferred_messages, self._deferred_deletions = [], []
        return self.apply_events(messages, deletions) or changed

    async def _refresh(self, client: TelegramClient, peer) -> bool:
        watched_ids = self._refresh_batch()
        existing = await client.get_messages(peer, ids=watched_ids) if watched_ids else []

        changed = False
        for message_id, message in zip(watched_ids, existing, strict=True):
            if message is None:
                changed |= self._record_deletion(message_id, certain=True)
            elif message.out:
                changed |= self._remember_own(message, live=False)
            else:
                changed |= self._record(message, self._kind(message_id))
        return changed

    def _refresh_batch(self) -> list[int]:
        watched = sorted(message_id for message_id, message in self.known.items() if message is not None)
        if len(watched) <= REFRESH_LIMIT:
            return watched
        start = self._refresh_from % len(watched)
        self._refresh_from = start + REFRESH_LIMIT
        return (watched[start:] + watched[:start])[:REFRESH_LIMIT]

    def _below_cursor(self, message_id: int) -> bool:
        return self.from_cursor and message_id <= self.snapshot.last_id

    def _read_past(self, message_id: int) -> bool:
        return self.caught_up or message_id <= self.polled_through

    def _kind(self, message_id: int) -> str:
        return "new" if message_id > self.snapshot.last_id else "edited"

    def _record(self, message: Message, change: str) -> bool:
        version = message.edit_date or message.date
        if version is not None and version < self._snapshot_versions.get(message.id, version):
            return False
        if version is not None and version < self._versions.get(message.id, version):
            self.revisions.append({"change": change, **serialize_message(message)})
            return False
        if version is not None:
            self._versions[message.id] = version

        current = serialize_message(message)
        previous = self.known.get(message.id)
        if previous is not None:
            current["sender"] = max(previous["sender"], current["sender"], key=len)
        self.known[message.id] = current

        if previous is not None and (
            _without_sender(previous) == _without_sender(current)
            or self._seen_before_the_action(message, current)
        ):
            if message.id in self.changes:
                self.changes[message.id]["sender"] = current["sender"]
            return False

        self.changes[message.id] = {"change": change, **current}
        self.revisions.append(self.changes[message.id])
        return True

    def _seen_before_the_action(self, message: Message, current: dict) -> bool:
        if message.edit_date is None or message.edit_date != self._snapshot_versions.get(message.id):
            return False
        earlier = self.snapshot.same_second_edits.get(message.id, [])
        return any(_without_sender(edit) == _without_sender(current) for edit in earlier)

    def _remember_own(self, message: Message, live: bool) -> bool:
        edited_post = bool(message.post) and message.edit_date is not None and not message.edit_hide
        if message.id in self.known:
            return edited_post and self.known[message.id] is not None and self._record(message, "edited")
        if live and edited_post:
            return self._record(message, "edited")
        self.known[message.id] = serialize_message(message)
        return False

    def _record_deletion(self, message_id: int, certain: bool) -> bool:
        already_deleted = message_id in self.known and self.known[message_id] is None
        unknown_here = message_id not in self.known and not certain
        if already_deleted or unknown_here:
            return False
        self.known[message_id] = None
        self.changes[message_id] = {"change": "deleted", "id": message_id}
        return True


async def watch_changes(
    client: TelegramClient,
    peer,
    snapshot: Snapshot,
    *,
    timeout: float,
    settle: float,
    expect: str | None = None,
    expect_button: str | None = None,
    signals: ChatSignals | None = None,
    poll_interval: float = FALLBACK_POLL_SECONDS,
    from_cursor: bool = False,
) -> WatchResult:
    signals = signals or ChatSignals()
    collection = Collection(snapshot, from_cursor, certain_deletions=signals.in_channel)
    started = time.monotonic()
    deadline = started + timeout
    last_change = None
    last_news = started
    if from_cursor:
        if await collection.poll(client, peer):
            last_change = time.monotonic()
        last_news = time.monotonic()

    while True:
        now = time.monotonic()
        messages, deleted = signals.drain()
        collection.remember_sent(signals.sent)
        if collection.apply_events(messages, deleted):
            last_change = now
        if messages or deleted:
            last_news = now
        if not collection.caught_up or now - last_news >= poll_interval:
            polled = await collection.poll(client, peer)
            log.note("fallback_poll", found_changes=polled, took=time.monotonic() - now)
            now = time.monotonic()
            last_news = now
            if polled:
                last_change = now
        if signals.reacted_at is not None and (last_change is None or signals.reacted_at > last_change):
            last_change = signals.reacted_at

        if _expectations_met(collection.revisions, expect, expect_button):
            return _finish("expected_text", collection, started, settled=False, matched=True)
        quiet = (
            collection.caught_up
            and last_change is not None
            and now - last_change >= settle
            and now >= signals.typing_until
        )
        if quiet or now >= deadline:
            return _finish("quiet" if quiet else "timeout", collection, started, settled=quiet)

        wake_at = min(last_news + poll_interval, deadline) if collection.caught_up else now
        if last_change is not None:
            wake_at = min(wake_at, max(last_change + settle, signals.typing_until))
        await signals.wait(wake_at - now)


def _without_sender(message: dict) -> dict:
    return {key: value for key, value in message.items() if key != "sender"}


def _expectations_met(changes: list[dict], expect: str | None, expect_button: str | None) -> bool:
    if expect is None and expect_button is None:
        return False
    text_seen = expect is None or any(expect in change.get("text", "") for change in changes)
    button_seen = expect_button is None or any(
        expect_button in label for change in changes for label in _button_labels(change)
    )
    return text_seen and button_seen


def _button_labels(change: dict) -> list[str]:
    rows = change.get("inline_keyboard", []) + change.get("reply_keyboard", {}).get("rows", [])
    return [button["text"] for row in rows for button in row]


def _finish(
    reason: str, collection: Collection, started: float, *, settled: bool, matched: bool = False
) -> WatchResult:
    changes = collection.ordered()
    log.note("watch_end", reason=reason, changes=len(changes), took=time.monotonic() - started)
    for change in changes:
        log.detail("change", kind=change["change"], id=change["id"], text=change.get("text"))
    return WatchResult(changes, settled=settled, last_id=collection.last_id(), matched=matched)

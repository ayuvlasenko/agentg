import asyncio
import time
from collections.abc import Awaitable, Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import NamedTuple

from telethon import TelegramClient, errors, events
from telethon.tl import functions, types
from telethon.tl.custom import Message

from agentg import log
from agentg.serialize import serialize_message, serialize_reactions, without_none

Told = tuple[Message, int | None]
Deleted = dict[int, int | None]
Reacted = tuple[int, list | None, bool]
SNAPSHOT_SIZE = 10
SOONEST_REPEAT_SECONDS = 1.0
UNSEEN_BY_A_READER = ("sender", "edit_date", "reactions")
CHANGED_BY_A_VOTE = ("total_voters", "solution")
NEW_MESSAGES_LIMIT = 100
REFRESH_LIMIT = 100
TYPING_SECONDS = 6
FALLBACK_POLL_SECONDS = 2.0
READ_SPACING_SECONDS = 0.3
CLOSING_LOOK_SECONDS = 5.0


class Standing(NamedTuple):
    pts: int | None = None


NOT_COUNTED = Standing()


@dataclass(frozen=True)
class Snapshot:
    messages: dict[int, dict]
    last_id: int
    standing: Standing = NOT_COUNTED


def _version(message: dict) -> datetime:
    return datetime.fromisoformat(message.get("edit_date") or message["date"])


@dataclass(frozen=True)
class WatchResult:
    changes: list[dict]
    settled: bool
    last_id: int
    matched: bool = False
    read_to_the_end: bool = True


async def take_snapshot(client: TelegramClient, peer, also: Iterable[int] = ()) -> Snapshot:
    recent = await client.get_messages(peer, limit=SNAPSHOT_SIZE)
    older = sorted(set(also) - {message.id for message in recent})
    read = await client.get_messages(peer, ids=older) if older else []
    return snapshot_of(recent, [message for message in read if message is not None])


async def standing_if_given(client: TelegramClient, peer) -> Standing:
    try:
        async with asyncio.timeout(SOONEST_REPEAT_SECONDS):
            return await standing_of(client, peer)
    except (TimeoutError, errors.RPCError) as refusal:
        log.note("count_refused", error=type(refusal).__name__)
        return NOT_COUNTED


def snapshot_of(
    recent: list[Message], extra: Iterable[Message] = (), standing: Standing = NOT_COUNTED
) -> Snapshot:
    messages = {message.id: serialize_message(message) for message in [*extra, *recent]}
    last_id = max((message.id for message in recent), default=0)
    return Snapshot(messages, last_id, standing)


async def standing_of(client: TelegramClient, peer) -> Standing:
    found = await client(functions.messages.GetPeerDialogsRequest([types.InputDialogPeer(peer)]))
    if isinstance(peer, types.InputPeerChannel):
        return Standing(next((dialog.pts for dialog in found.dialogs), None))
    return Standing(found.state.pts)


def with_own_reactions_as_in(snapshot: Snapshot, reacted: dict) -> Snapshot:
    before = snapshot.messages[reacted["id"]]
    own = {
        _reaction_kind(reaction): reaction
        for reaction in reacted.get("reactions", [])
        if reaction.get("chosen")
    }
    by_others = _reactions_of_others(before)
    kinds = own | {_reaction_kind(reaction): reaction for reaction in before.get("reactions", [])}
    listed = [
        without_none(
            reaction | {"count": by_others.get(kind, 0) + (kind in own), "chosen": kind in own or None}
        )
        for kind, reaction in kinds.items()
        if kind in own or kind in by_others
    ]
    return replace(snapshot, messages=snapshot.messages | {reacted["id"]: _with_reactions(before, listed)})


def _with_reactions(message: dict, reactions: list | None, own_as_in: dict | None = None) -> dict:
    if own_as_in is not None:
        own = {_reaction_kind(known) for known in own_as_in.get("reactions", []) if known.get("chosen")}
        reactions = [
            reaction | {"chosen": True} if _reaction_kind(reaction) in own else reaction
            for reaction in reactions or []
        ]
    without = {key: value for key, value in message.items() if key != "reactions"}
    return without | ({"reactions": reactions} if reactions else {})


class ServiceMessage(events.NewMessage):
    @classmethod
    def build(cls, update, others=None, self_id=None):
        arrived = isinstance(update, (types.UpdateNewMessage, types.UpdateNewChannelMessage))
        if arrived and isinstance(update.message, types.MessageService):
            return cls.Event(update.message)


class ChatSignals:
    def __init__(self):
        self._changed = asyncio.Event()
        self._messages: list[Told] = []
        self._deleted: Deleted = {}
        self.own: dict[int, dict] = {}
        self._typing: dict[int | None, float] = {}
        self._client: TelegramClient | None = None
        self._channel_id: int | None = None
        self.reacted_at: float | None = None
        self.toasts: list[str] = []
        self.answer_pending = False
        self._reacted: list[Reacted] = []
        self._edited: set[int] = set()
        self._before_the_action: tuple[list[Told], Deleted, list[Reacted]] = ([], {}, [])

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
        client.add_event_handler(self.on_message, ServiceMessage(chats=peer))
        client.add_event_handler(self.on_edit, events.MessageEdited(chats=peer))
        client.add_event_handler(
            self.on_delete, events.Raw((types.UpdateDeleteMessages, types.UpdateDeleteChannelMessages))
        )
        client.add_event_handler(self.on_typing, events.UserUpdate(chats=peer))
        client.add_event_handler(self.on_reactions, events.Raw(types.UpdateMessageReactions))
        return self

    def close(self) -> None:
        if self._client is not None:
            for handler in (self.on_message, self.on_edit, self.on_delete, self.on_typing, self.on_reactions):
                self._client.remove_event_handler(handler)

    def __enter__(self) -> "ChatSignals":
        return self

    def __exit__(self, *raised) -> None:
        self.close()

    async def on_message(self, event) -> None:
        pts = _pts(event)
        log.note("update", kind="new", id=event.message.id, out=bool(event.out), pts=pts)
        if not event.out:
            self._typing.pop(event.message.sender_id, None)
        self._messages.append((event.message, pts))
        self._changed.set()

    async def on_edit(self, event) -> None:
        pts = _pts(event)
        log.note("update", kind="edited", id=event.message.id, pts=pts)
        self._edited.add(event.message.id)
        self._messages.append((event.message, pts))
        self._changed.set()

    async def on_delete(self, update) -> None:
        in_channel = isinstance(update, types.UpdateDeleteChannelMessages)
        if not self._in_watched_chat(update.channel_id if in_channel else None):
            return
        pts = update.pts or None
        log.note("update", kind="deleted", ids=",".join(map(str, update.messages)), pts=pts)
        self._deleted.update(dict.fromkeys(update.messages, pts))
        self._changed.set()

    def _in_watched_chat(self, channel_id: int | None) -> bool:
        return channel_id == self._channel_id

    async def on_typing(self, event) -> None:
        if event.action is None:
            return
        log.note("update", kind="typing", sender=event.sender_id, action=type(event.action).__name__)
        if event.cancel:
            self._typing.pop(event.sender_id, None)
        else:
            self._typing[event.sender_id] = time.monotonic() + TYPING_SECONDS

    async def on_reactions(self, update) -> None:
        in_channel = isinstance(update.peer, types.PeerChannel)
        if not self._in_watched_chat(update.peer.channel_id if in_channel else None):
            return
        without_own = bool(update.reactions.min)
        self._reacted.append((update.msg_id, serialize_reactions(update.reactions), without_own))
        self._changed.set()

    def track_own(self, message: dict) -> None:
        self.own[message["id"]] = message

    def take_own(self) -> dict[int, dict]:
        own, self.own = self.own, {}
        return own

    def react(self, toast: str | None = None) -> None:
        self.reacted_at = time.monotonic()
        if toast:
            self.toasts.append(toast)
        self._changed.set()

    def expect_answer(self) -> None:
        self.answer_pending = True

    def answer_came(self) -> None:
        self.answer_pending = False
        self._changed.set()

    async def wait(self, seconds: float) -> None:
        if seconds > 0:
            try:
                await asyncio.wait_for(self._changed.wait(), seconds)
            except TimeoutError:
                pass
        self._changed.clear()

    def act_begins(self) -> None:
        self._before_the_action = self.drain()

    def heard_before_the_action(self) -> tuple[list[Told], Deleted, list[Reacted]]:
        before, self._before_the_action = self._before_the_action, ([], {}, [])
        return before

    def edited_ids(self) -> set[int]:
        return set(self._edited)

    @property
    def heard(self) -> bool:
        return bool(self._messages or self._deleted or self._reacted)

    def drain(self) -> tuple[list[Told], Deleted, list[Reacted]]:
        messages, deleted, reacted = self._messages, self._deleted, self._reacted
        self._messages, self._deleted, self._reacted, self._edited = [], {}, [], set()
        return messages, deleted, reacted


def _pts(event) -> int | None:
    return getattr(event.original_update, "pts", None) or None


def _counted_already(standing: Standing, pts: int | None) -> bool:
    return pts is not None and standing.pts is not None and pts <= standing.pts


def _told_after(counted_at: int | None, held: dict | None, version: datetime, pts: int | None) -> bool:
    if pts is not None and counted_at is not None:
        return pts > counted_at
    return held is None or version > _version(held)


def _serialized(message: Message, previous: dict | None) -> dict:
    current = serialize_message(message)
    if previous is not None and message.reactions is not None and message.reactions.min:
        return _with_reactions(current, current.get("reactions"), previous)
    return current


@dataclass
class Held:
    content: dict | None = None
    in_this_chat: bool = False
    before_the_action: bool = False
    own: bool = False
    told_of: bool = False
    gone: bool = False


class Collection:
    def __init__(self, snapshot: Snapshot, from_cursor: bool, certain_deletions: bool):
        self.snapshot = snapshot
        self.from_cursor = from_cursor
        self.certain_deletions = certain_deletions
        self.held = {
            message_id: Held(content, in_this_chat=True, before_the_action=True)
            for message_id, content in snapshot.messages.items()
        }
        self.changes: dict[int, dict] = {}
        self.revisions: list[dict] = []
        self.read_through = snapshot.last_id
        self.caught_up = True
        self.cursor_read = not from_cursor
        self._touched: set[int] = set()
        self._early: list[Told] = []
        self._early_deletions: Deleted = {}
        self._refresh_from = 0
        self._first_sent: int | None = None

    def ordered(self) -> list[dict]:
        return [self.changes[key] for key in sorted(self.changes)]

    def last_id(self) -> int:
        came_before = [
            message_id for message_id, held in self.held.items() if held.before_the_action and held.told_of
        ]
        read = self.read_through if self.from_cursor else max([self.snapshot.last_id, *came_before])
        if not self.read_to_the_end:
            return read
        new_ids = [change["id"] for change in self.changes.values() if change["change"] == "new"]
        return max([read, *new_ids])

    @property
    def read_to_the_end(self) -> bool:
        return self.caught_up and self.cursor_read

    @property
    def unread(self) -> bool:
        return bool(self._touched)

    def remember_own(self, own: dict[int, dict]) -> None:
        for message_id, content in own.items():
            held = self._of(message_id)
            held.own = held.in_this_chat = True
            if not held.gone:
                held.content = content
        sent = [message_id for message_id in own if message_id > self.snapshot.last_id]
        first_so_far = [] if self._first_sent is None else [self._first_sent]
        self._first_sent = min([*sent, *first_so_far], default=None)

    def forget_what_changed_before(
        self, messages: list[Told], deleted: Deleted, reacted: Iterable[Reacted] = ()
    ) -> None:
        for message, _ in messages:
            told = self._of(message.id)
            told.told_of = told.in_this_chat = True
        named = [message.id for message, _ in messages] + [message_id for message_id, *_ in reacted]
        for message_id in [*named, *deleted]:
            self._unsure_of(message_id)

    def notice(self, messages: list[Told], deleted: Deleted, reacted: Iterable[Reacted] = ()) -> bool:
        changed = False
        for message, pts in messages:
            changed |= self._told(message, pts)
        for message_id, reactions, without_own in reacted:
            changed |= self._told_of_reactions(message_id, reactions, without_own)
        for message_id, pts in deleted.items():
            changed |= self._told_of_a_deletion(message_id, pts)
        return changed

    async def read(self, client: TelegramClient, peer, everything: bool) -> bool:
        touched, self._touched = self._touched, set()
        if everything and self.caught_up:
            touched = touched | set(self._refresh_batch())
        there = sorted(message_id for message_id in touched if not self._of(message_id).gone)

        changed = await self._reread(client, peer, there)
        if everything:
            changed |= await self._read_on(client, peer)
        if self.read_to_the_end:
            changed |= self._weigh_what_was_told_early()
        return changed

    def _of(self, message_id: int) -> Held:
        return self.held.setdefault(message_id, Held())

    def _unsure_of(self, message_id: int) -> None:
        held = self._of(message_id)
        held.content = None
        held.before_the_action = True

    def _told(self, message: Message, pts: int | None) -> bool:
        held = self._of(message.id)
        held.told_of = held.in_this_chat = True

        if self._sent_or_later(message.id):
            pts = None
        counted = _counted_already(self.snapshot.standing, pts)
        if counted and self._past_the_cursor(message.id):
            return False
        if counted or (message.edit_date is None and self._below_the_sent(message.id)):
            self._unsure_of(message.id)
            return False
        if not self.read_to_the_end and message.id > self.read_through:
            self._early.append((message, pts))
            return False
        return self._told_after_the_snapshot(message, pts) and self._take(message, told=True)

    def _told_of_reactions(self, message_id: int, reactions: list | None, without_own: bool) -> bool:
        previous = self._of(message_id).content
        if previous is None:
            return False
        log.note("update", kind="reactions", id=message_id)
        self._touched.add(message_id)
        seen = _with_reactions(previous, reactions, previous if without_own else None)
        return self._record_reactions(previous, seen)

    def _told_of_a_deletion(self, message_id: int, pts: int | None) -> bool:
        if self._sent_or_later(message_id):
            pts = None
        if _counted_already(self.snapshot.standing, pts):
            self._unsure_of(message_id)
            return False
        if not self.read_to_the_end and message_id > self.read_through:
            self._early_deletions[message_id] = pts
            return False
        return (self.certain_deletions or self._of(message_id).in_this_chat) and self._gone(message_id)

    def _weigh_what_was_told_early(self) -> bool:
        early, self._early = self._early, []
        early_deletions, self._early_deletions = self._early_deletions, {}

        unread = []
        for message, pts in early:
            held = self._of(message.id)
            if held.content is not None:
                self._passed(message)
            elif not held.gone:
                unread.append((message, pts))
        return self.notice(unread, early_deletions)

    def _passed(self, message: Message) -> None:
        if _version_by_others(message) and self._told_after_the_snapshot(message, None):
            self.revisions.append({"change": self._kind(message.id), **serialize_message(message)})

    def _past_the_cursor(self, message_id: int) -> bool:
        return self.from_cursor and message_id > self.snapshot.last_id

    def _told_after_the_snapshot(self, message: Message, pts: int | None) -> bool:
        version = message.edit_date or message.date
        before_the_watch = self.snapshot.messages.get(message.id)
        boundary = self.snapshot.standing.pts
        return version is not None and _told_after(boundary, before_the_watch, version, pts)

    async def _read_on(self, client: TelegramClient, peer) -> bool:
        fresh = await client.get_messages(
            peer, min_id=self.read_through, limit=NEW_MESSAGES_LIMIT, reverse=True
        )
        self.caught_up = len(fresh) < NEW_MESSAGES_LIMIT
        self.cursor_read = True

        changed = False
        for message in fresh:
            self.read_through = max(self.read_through, message.id)
            changed |= self._take(message)
        return changed

    async def _reread(self, client: TelegramClient, peer, message_ids: list[int]) -> bool:
        existing = await client.get_messages(peer, ids=message_ids) if message_ids else []

        changed = False
        for message_id, message in zip(message_ids, existing, strict=True):
            if message is None:
                changed |= self._gone(message_id)
            else:
                changed |= self._take(message)
        return changed

    def _refresh_batch(self) -> list[int]:
        watched = sorted(message_id for message_id, held in self.held.items() if held.content is not None)
        if len(watched) <= REFRESH_LIMIT:
            return watched
        start = self._refresh_from % len(watched)
        self._refresh_from = start + REFRESH_LIMIT
        return (watched[start:] + watched[:start])[:REFRESH_LIMIT]

    def _kind(self, message_id: int) -> str:
        held = self._of(message_id)
        seen_before = held.before_the_action or held.own or self._below_the_sent(message_id)
        return "new" if message_id > self.snapshot.last_id and not seen_before else "edited"

    def _below_the_sent(self, message_id: int) -> bool:
        return self._first_sent is not None and self.snapshot.last_id < message_id < self._first_sent

    def _sent_or_later(self, message_id: int) -> bool:
        return self._first_sent is not None and message_id >= self._first_sent

    def _take(self, message: Message, told: bool = False) -> bool:
        held = self._of(message.id)
        held.in_this_chat = True
        if held.gone:
            return False

        previous = held.content
        current = _serialized(message, previous)
        if previous is not None:
            current["sender"] = max(previous["sender"], current["sender"], key=len)
        held.content = current
        reported = self.changes.get(message.id)
        if reported is not None:
            self.changes[message.id] = {"change": reported["change"], **current}

        if previous is None:
            if not _by_the_account(message) and self._kind(message.id) == "new":
                return self._report("new", current, None)
            edit_told = told and not message.edit_hide and _version_by_others(message)
            return edit_told and self._report("edited", current, None)
        if _version_by_others(message) and _content(previous) != _content(current):
            return self._report(self._kind(message.id), current, previous)
        return self._record_reactions(previous, current)

    def _report(self, kind: str, current: dict, previous: dict | None) -> bool:
        self.changes[current["id"]] = {"change": kind, **current}
        self.revisions.append(self.changes[current["id"]])
        if previous is not None or kind == "new":
            self.revisions.append(
                {"change": "reaction", "reactions": _added_reactions(previous or {}, current)}
            )
        return True

    def _record_reactions(self, previous: dict, current: dict) -> bool:
        reported = self.changes.get(current["id"])
        if _reactions_of_others(previous) != _reactions_of_others(current):
            kind = "reaction" if reported is None else reported["change"]
            self.changes[current["id"]] = {"change": kind, **current}
            self.revisions.append({"change": "reaction", "reactions": _added_reactions(previous, current)})
            return True
        if reported is not None:
            self.changes[current["id"]] = without_none(
                reported | {"sender": current["sender"], "reactions": current.get("reactions")}
            )
        return False

    def _gone(self, message_id: int) -> bool:
        held = self._of(message_id)
        if held.gone:
            return False
        held.gone, held.content = True, None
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
    read_spacing: float = READ_SPACING_SECONDS,
    from_cursor: bool = False,
) -> WatchResult:
    signals = signals or ChatSignals()
    collection = Collection(snapshot, from_cursor, certain_deletions=signals.in_channel)
    collection.forget_what_changed_before(*signals.heard_before_the_action())
    started = time.monotonic()
    deadline = started + timeout
    last_change = None
    last_look = None if from_cursor else started
    last_read = None

    while True:
        now = time.monotonic()
        if _hear(collection, signals):
            last_change = now
        looking = last_look is None or now - last_look >= poll_interval or not collection.caught_up
        looked = None
        read_again_at = now if looking or last_read is None else last_read + read_spacing
        if collection.unread and now < min(read_again_at, deadline):
            await asyncio.sleep(min(read_again_at, deadline) - now)
            continue
        if collection.unread or looking:
            looked = await read_until(deadline, collection.read(client, peer, everything=looking))
            if looking:
                log.note("fallback_poll", found_changes=bool(looked), took=time.monotonic() - now)
            now = last_look = last_read = time.monotonic()
            if looked:
                last_change = now
        if signals.reacted_at is not None and (last_change is None or signals.reacted_at > last_change):
            last_change = signals.reacted_at

        if _expectations_met(collection.revisions, signals.toasts, expect, expect_button):
            return _finish("expected_text", collection, started, settled=False, matched=True)
        if signals.heard and now < deadline:
            continue
        quiet = (
            collection.caught_up
            and last_change is not None
            and now - last_change >= settle
            and now >= signals.typing_until
            and not signals.answer_pending
        )
        if quiet or now >= deadline:
            whole = looking and looked is not None and not signals.heard
            stirred = False
            if not whole:
                whole, stirred = await _closing_look(client, peer, collection, signals)
            whole = whole and collection.read_to_the_end
            if _expectations_met(collection.revisions, signals.toasts, expect, expect_button):
                return _finish("expected_text", collection, started, settled=False, matched=True)
            if stirred and time.monotonic() < deadline:
                last_change = last_look = time.monotonic()
                continue
            if not whole and time.monotonic() < deadline:
                continue
            reason = "quiet" if quiet and whole and not stirred else "timeout"
            return _finish(reason, collection, started, settled=reason == "quiet", whole=whole)

        wake_at = min(last_look + poll_interval, deadline) if collection.caught_up else now
        if last_change is not None and not signals.answer_pending:
            wake_at = min(wake_at, max(last_change + settle, signals.typing_until))
        await signals.wait(wake_at - now)


def _hear(collection: Collection, signals: ChatSignals) -> bool:
    collection.remember_own(signals.take_own())
    return collection.notice(*signals.drain())


async def _closing_look(
    client: TelegramClient, peer, collection: Collection, signals: ChatSignals
) -> tuple[bool, bool]:
    started = time.monotonic()
    stirred = _hear(collection, signals)
    looked = await read_until(started + CLOSING_LOOK_SECONDS, collection.read(client, peer, everything=True))
    stirred |= bool(looked) | _hear(collection, signals)
    log.note("closing_look", whole=looked is not None, found_changes=stirred, took=time.monotonic() - started)
    return looked is not None, stirred


async def read_until(deadline: float, reading: Awaitable[bool]) -> bool | None:
    try:
        async with asyncio.timeout(deadline - time.monotonic()) as budget:
            return await reading
    except TimeoutError:
        if not budget.expired():
            raise
        return None


def _by_the_account(message: Message) -> bool:
    return bool(message.out) and not message.via_bot_id


def _version_by_others(message: Message) -> bool:
    edited_post = bool(message.post) and message.edit_date is not None and not message.edit_hide
    return edited_post or not _by_the_account(message)


def _content(message: dict) -> dict:
    content = {key: value for key, value in message.items() if key not in UNSEEN_BY_A_READER}
    media = content.get("media", {})
    if media.get("type") == "poll":
        content["media"] = {key: value for key, value in media.items() if key not in CHANGED_BY_A_VOTE} | {
            "options": [option["text"] for option in media["options"]]
        }
    return content


def _expectations_met(
    changes: list[dict], toasts: list[str], expect: str | None, expect_button: str | None
) -> bool:
    if expect is None and expect_button is None:
        return False
    texts = [*toasts, *(text for change in changes for text in _texts(change))]
    text_seen = expect is None or any(expect in text for text in texts)
    button_seen = expect_button is None or any(
        expect_button in label for change in changes for label in _button_labels(change)
    )
    return text_seen and button_seen


def _reactions_of_others(message: dict) -> dict[str, int]:
    counted = {}
    for reaction in message.get("reactions", []):
        by_others = reaction["count"] - bool(reaction.get("chosen"))
        if by_others > 0:
            counted[_reaction_kind(reaction)] = by_others
    return counted


def _added_reactions(previous: dict, current: dict) -> list[dict]:
    before, after = _reactions_of_others(previous), _reactions_of_others(current)
    return [
        reaction
        for reaction in current.get("reactions", [])
        if after.get(_reaction_kind(reaction), 0) > before.get(_reaction_kind(reaction), 0)
    ]


def _reaction_kind(reaction: dict) -> str:
    return str({key: value for key, value in reaction.items() if key not in ("count", "chosen", "by")})


MEDIA_TEXTS = ("question", "title", "description", "address", "name")


def _texts(change: dict) -> list[str]:
    if change["change"] == "reaction":
        return [
            reaction["emoji"]
            for reaction in change.get("reactions", [])
            if "emoji" in reaction and reaction["count"] > bool(reaction.get("chosen"))
        ]
    media = change.get("media", {})
    options = [option["text"] for option in media.get("options", [])]
    return [change.get("text", ""), *(media[key] for key in MEDIA_TEXTS if key in media), *options]


def _button_labels(change: dict) -> list[str]:
    rows = change.get("inline_keyboard", []) + change.get("reply_keyboard", {}).get("rows", [])
    return [button["text"] for row in rows for button in row]


def _finish(
    reason: str,
    collection: Collection,
    started: float,
    *,
    settled: bool,
    matched: bool = False,
    whole: bool = True,
) -> WatchResult:
    changes = collection.ordered()
    log.note(
        "watch_end",
        reason=reason,
        changes=len(changes),
        snapshot_pts=collection.snapshot.standing.pts,
        took=time.monotonic() - started,
    )
    for change in changes:
        log.note("change", kind=change["change"], id=change["id"], text=change.get("text"))
    return WatchResult(
        changes,
        settled=settled,
        last_id=collection.last_id(),
        matched=matched,
        read_to_the_end=whole and collection.read_to_the_end,
    )

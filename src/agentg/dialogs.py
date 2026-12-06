import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime

from telethon import TelegramClient, errors, utils
from telethon.tl import types
from telethon.tl.custom import Dialog

from agentg.errors import AgentgError
from agentg.serialize import serialize_dialog

CURSOR = re.compile(r"(\d+)\.(\d+)\.(-?\d+)\.(\d+)")


@dataclass(frozen=True)
class Anchor:
    date: int
    message_id: int
    peer_id: int


@dataclass(frozen=True)
class Position:
    anchor: Anchor | None
    skip: int

    def cursor(self) -> str:
        anchor = self.anchor or Anchor(0, 0, 0)
        return f"{anchor.date}.{anchor.message_id}.{anchor.peer_id}.{self.skip}"

    def after(self, dialog: Dialog) -> "Position":
        if dialog.pinned or dialog.message is None:
            return Position(self.anchor, self.skip + 1)
        message = dialog.message
        return Position(Anchor(int(message.date.timestamp()), message.id, dialog.id), 0)


def parse_cursor(value: str) -> Position:
    match = CURSOR.fullmatch(value)
    if match is None:
        raise ValueError(f"{value!r} is not a cursor from the next field of agentg chats")
    date, message_id, peer_id, skip = map(int, match.groups())
    return Position(Anchor(date, message_id, peer_id) if date else None, skip)


def parse_peer(value: str | int) -> str | int:
    if isinstance(value, int):
        return value
    return int(value) if value.lstrip("-").isdigit() else value


async def resolve_peer(client: TelegramClient, value: str | int):
    peer = parse_peer(value)
    try:
        if isinstance(peer, str):
            return await _current_owner(client, peer)
        found = await client.get_input_entity(peer)
        if not _of_another_kind(found, peer):
            return found
    except (ValueError, errors.UsernameInvalidError) as error:
        if not isinstance(peer, int):
            raise AgentgError("peer_not_found", str(error)) from None
    async for dialog in client.iter_dialogs():
        if dialog.id == peer:
            return dialog.input_entity
    raise AgentgError("peer_not_found", f"None of the account's chats has the id {peer}")


async def _current_owner(client: TelegramClient, name: str):
    remembered = await client.get_input_entity(name)
    if isinstance(remembered, types.InputPeerSelf) or await _still_goes_by(client, remembered, name):
        return remembered
    return utils.get_input_peer(await client.get_entity(name))


async def _still_goes_by(client: TelegramClient, peer, name: str) -> bool:
    username, is_invite = utils.parse_username(name)
    phone = utils.parse_phone(name)
    if is_invite or (username is None and phone is None):
        return True
    try:
        entity = await client.get_entity(peer)
    except (errors.ChannelPrivateError, errors.ChannelInvalidError):
        return False
    if username is None:
        return getattr(entity, "phone", None) == phone
    names = [getattr(entity, "username", None)]
    names += [extra.username for extra in getattr(entity, "usernames", None) or []]
    return username in [name.lower() for name in names if name]


def _of_another_kind(found, peer: str | int) -> bool:
    return isinstance(peer, int) and utils.get_peer_id(found) != peer


async def dialog_page(client: TelegramClient, limit: int, start: Position, query: str | None) -> dict:
    found: list[tuple[Dialog, Position]] = []
    async for dialog, position in _scan(client, start):
        if query is None or name_matches(dialog.name, getattr(dialog.entity, "username", None), query):
            found.append((dialog, position))
            if len(found) > limit:
                break

    page = found[:limit]
    payload = {"chats": [serialize_dialog(dialog) for dialog, _ in page], "more": len(found) > limit}
    if payload["more"]:
        payload["next"] = page[-1][1].cursor()
    return payload


async def _scan(client: TelegramClient, start: Position) -> AsyncIterator[tuple[Dialog, Position]]:
    if start.anchor is None:
        dialogs = client.iter_dialogs()
    else:
        dialogs = client.iter_dialogs(
            offset_date=datetime.fromtimestamp(start.anchor.date, UTC),
            offset_id=start.anchor.message_id,
            offset_peer=await resolve_peer(client, start.anchor.peer_id),
            ignore_pinned=True,
        )

    position = Position(start.anchor, 0)
    async for dialog in dialogs:
        position = position.after(dialog)
        if position.anchor == start.anchor and position.skip <= start.skip:
            continue
        yield dialog, position


def name_matches(name: str, username: str | None, query: str) -> bool:
    needle = query.casefold()
    found_in_username = bool(username) and needle.removeprefix("@") in username.casefold()
    return needle in name.casefold() or found_in_username

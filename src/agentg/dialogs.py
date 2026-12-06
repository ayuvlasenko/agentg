import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime

from telethon import TelegramClient
from telethon.tl.custom import Dialog

from agentg.content import TELEGRAM_INT_MAX
from agentg.peers import name_matches, resolve_peer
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
    fields = None if match is None else [int(field) for field in match.groups()]
    if fields is None or max(fields[0], fields[1]) > TELEGRAM_INT_MAX:
        raise ValueError(f"{value!r} is not a cursor from the next field of agentg chats")
    date, message_id, peer_id, skip = fields
    return Position(Anchor(date, message_id, peer_id) if date else None, skip)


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

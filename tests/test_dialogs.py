import asyncio
from datetime import timedelta
from types import SimpleNamespace

import pytest
from click.testing import CliRunner
from telethon.tl import types

from agentg.cli import cli
from agentg.dialogs import Position, dialog_page, parse_cursor
from tests.conftest import SENT_AT


def chat(chat_id: int, name: str, *, minutes: int | None = None, pinned: bool = False, username=None):
    message = (
        None
        if minutes is None
        else SimpleNamespace(id=chat_id * 10, date=SENT_AT - timedelta(minutes=minutes))
    )
    return SimpleNamespace(
        id=chat_id,
        name=name,
        pinned=pinned,
        folder_id=None,
        message=message,
        entity=SimpleNamespace(username=username),
        input_entity=types.InputPeerChannel(channel_id=chat_id, access_hash=chat_id),
        is_user=False,
        is_group=True,
        unread_count=0,
    )


class FakeDialogs:
    def __init__(self, *dialogs):
        self.dialogs = dialogs
        self.known = {}
        self.scans = 0

    async def get_input_entity(self, peer):
        if peer in self.known:
            return self.known[peer]
        raise ValueError(f"Could not find the input entity for {peer!r}")

    async def iter_dialogs(self, offset_date=None, offset_id=0, offset_peer=None, ignore_pinned=False):
        self.scans += 1
        for dialog in self.dialogs:
            if ignore_pinned and dialog.pinned:
                continue
            if offset_date is not None and (
                dialog.message is None or (dialog.message.date, dialog.message.id) >= (offset_date, offset_id)
            ):
                continue
            self.known[dialog.id] = dialog.input_entity
            yield dialog


ACCOUNT_CHATS = FakeDialogs(
    chat(1, "Pinned old", minutes=500, pinned=True),
    chat(2, "Pinned test group", minutes=5, pinned=True),
    chat(3, "Pinned empty", pinned=True),
    chat(4, "Family", minutes=1),
    chat(5, "Bot test", minutes=2, username="my_test_bot"),
    chat(7, "Another test", minutes=3),
    chat(6, "Work", minutes=3),
    chat(8, "News", minutes=4),
)


def all_pages(client, limit: int, query: str | None = None) -> list[dict]:
    pages = [asyncio.run(dialog_page(client, limit, Position(None, 0), query))]
    while pages[-1]["more"]:
        start = parse_cursor(pages[-1]["next"])
        pages.append(asyncio.run(dialog_page(client, limit, start, query)))
    return pages


@pytest.mark.parametrize("limit", [1, 2, 3, 4, 10])
def test_pages_list_every_chat_once_in_telegram_order(limit):
    pages = all_pages(ACCOUNT_CHATS, limit)

    ids = [entry["id"] for page in pages for entry in page["chats"]]
    assert ids == [1, 2, 3, 4, 5, 7, 6, 8]
    assert all(len(page["chats"]) == limit for page in pages[:-1])
    assert "next" not in pages[-1]


def test_pinned_and_archived_chats_are_marked():
    archived = chat(9, "Old group", minutes=9)
    archived.folder_id = 1
    client = FakeDialogs(chat(1, "Pinned", minutes=5, pinned=True), chat(4, "Family", minutes=1), archived)

    page = asyncio.run(dialog_page(client, 30, Position(None, 0), None))

    assert [(entry.get("pinned"), entry.get("archived")) for entry in page["chats"]] == [
        (True, None),
        (None, None),
        (None, True),
    ]


def test_query_pages_over_the_matching_names_and_usernames():
    pages = all_pages(ACCOUNT_CHATS, 1, query="TEST")
    by_username = all_pages(ACCOUNT_CHATS, 30, query="@my_test")

    assert [page["chats"][0]["name"] for page in pages] == ["Pinned test group", "Bot test", "Another test"]
    assert [entry["id"] for entry in by_username[0]["chats"]] == [5]


@pytest.mark.parametrize("cursor", ["page-2", "2147483648.5.7.0", "1700000000.2147483648.7.0"])
def test_a_malformed_cursor_is_a_usage_error(cursor):
    result = CliRunner().invoke(cli, ["chats", "--after", cursor])

    assert result.exit_code == 2
    assert "is not a cursor" in result.stderr

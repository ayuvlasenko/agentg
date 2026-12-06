import asyncio
from datetime import timedelta
from types import SimpleNamespace

import pytest
from click.testing import CliRunner
from telethon import errors
from telethon.tl import types

from agentg.cli import cli
from agentg.dialogs import Position, dialog_page, parse_cursor, resolve_peer
from agentg.errors import AgentgError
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


def test_unknown_numeric_id_is_found_among_the_chats():
    client = FakeDialogs(*ACCOUNT_CHATS.dialogs)

    entity = asyncio.run(resolve_peer(client, "6"))

    assert entity == types.InputPeerChannel(channel_id=6, access_hash=6)


class RenamedChannel(FakeDialogs):
    async def get_input_entity(self, peer):
        return types.InputPeerChannel(channel_id=1, access_hash=1)

    async def get_entity(self, peer):
        return types.Channel(id=2, title="New owner of the name", photo=None, date=SENT_AT, access_hash=2)


def test_username_that_moved_to_another_chat_resolves_to_its_owner_of_today():
    by_name = asyncio.run(resolve_peer(RenamedChannel(), "@old_name"))
    by_id = asyncio.run(resolve_peer(RenamedChannel(), "-1000000000001"))

    assert by_name == types.InputPeerChannel(channel_id=2, access_hash=2)
    assert by_id == types.InputPeerChannel(channel_id=1, access_hash=1)


def test_group_id_is_not_taken_for_a_user_with_the_same_number():
    group = chat(-77, "Basic group")

    class RemembersTheUser(FakeDialogs):
        async def get_input_entity(self, peer):
            return types.InputPeerUser(user_id=77, access_hash=1)

    resolved = asyncio.run(resolve_peer(RemembersTheUser(group), -77))

    assert resolved == group.input_entity


def test_user_id_is_not_taken_for_a_channel_with_the_same_number():
    private_chat = chat(77, "Jane")

    class RemembersTheChannel(FakeDialogs):
        async def get_input_entity(self, peer):
            return types.InputPeerChannel(channel_id=77, access_hash=1)

    resolved = asyncio.run(resolve_peer(RemembersTheChannel(private_chat), 77))
    with pytest.raises(AgentgError) as unknown:
        asyncio.run(resolve_peer(RemembersTheChannel(), 77))

    assert resolved == private_chat.input_entity
    assert unknown.value.code == "peer_not_found"


def test_remembered_chat_that_still_has_the_username_is_not_looked_up_by_name_again():
    class StillNamed(FakeDialogs):
        async def get_input_entity(self, peer):
            return types.InputPeerChannel(channel_id=1, access_hash=1)

        async def get_entity(self, peer):
            assert not isinstance(peer, str)
            return types.Channel(
                id=1,
                title="Renamed",
                photo=None,
                date=SENT_AT,
                usernames=[types.Username("Old_Name", active=True)],
            )

    resolved = asyncio.run(resolve_peer(StillNamed(), "@old_name"))

    assert resolved == types.InputPeerChannel(channel_id=1, access_hash=1)


class RefusingUsernames(FakeDialogs):
    async def get_input_entity(self, peer):
        raise errors.UsernameInvalidError(request=None)


def test_username_telegram_calls_invalid_fails_with_peer_not_found():
    with pytest.raises(AgentgError) as raised:
        asyncio.run(resolve_peer(RefusingUsernames(), "@abc"))

    assert raised.value.code == "peer_not_found"


@pytest.mark.parametrize("peer", ["-100555", "@nobody"])
def test_peer_outside_the_chats_fails_with_peer_not_found(peer):
    client = FakeDialogs(*ACCOUNT_CHATS.dialogs)

    with pytest.raises(AgentgError) as raised:
        asyncio.run(resolve_peer(client, peer))

    assert raised.value.code == "peer_not_found"
    assert client.scans == (1 if peer.lstrip("-").isdigit() else 0)


def test_a_malformed_cursor_is_a_usage_error():
    result = CliRunner().invoke(cli, ["chats", "--after", "page-2"])

    assert result.exit_code == 2
    assert "is not a cursor" in result.stderr

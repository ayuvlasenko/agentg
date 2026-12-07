import asyncio

import pytest
from telethon import errors
from telethon.tl import types

from agentg.errors import AgentgError
from agentg.peers import resolve_peer
from tests.conftest import SENT_AT
from tests.test_dialogs import ACCOUNT_CHATS, FakeDialogs, chat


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


@pytest.mark.parametrize("peer", ["--100555", "²"])
def test_text_that_only_looks_like_a_number_is_looked_up_by_name(peer):
    with pytest.raises(AgentgError) as raised:
        asyncio.run(resolve_peer(FakeDialogs(), peer))

    assert raised.value.code == "peer_not_found"

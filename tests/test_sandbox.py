import asyncio

import pytest
from telethon import errors
from telethon.tl import functions, types

from agentg import accounts, sandbox
from agentg.accounts import Account
from agentg.errors import AgentgError
from tests.test_membership import FakeTelegram, channel


def created(channel_id: int) -> types.Updates:
    return types.Updates(updates=[], users=[], chats=[channel(channel_id)], date=None, seq=0)


def test_created_chat_can_be_deleted_once():
    account = Account("alice")
    telegram = FakeTelegram({functions.channels.CreateChannelRequest: created(77)})

    chat = asyncio.run(sandbox.create_chat(telegram, account, "agentg test", "supergroup", []))["chat"]
    deleted = asyncio.run(
        sandbox.delete_chat(telegram, account, types.InputPeerChannel(channel_id=77, access_hash=1))
    )

    assert chat["id"] == deleted["deleted"] == -1000000000077
    assert isinstance(telegram.requests[-1], functions.channels.DeleteChannelRequest)
    assert accounts.known_test_chats(account) == []


def test_chat_not_created_by_agentg_is_never_deleted():
    account = Account("alice")
    accounts.record_test_chat(Account("bob"), -1000000000077)
    telegram = FakeTelegram()

    with pytest.raises(AgentgError) as error:
        asyncio.run(
            sandbox.delete_chat(telegram, account, types.InputPeerChannel(channel_id=77, access_hash=1))
        )

    assert error.value.code == "not_a_test_chat"
    assert telegram.requests == []


def test_basic_group_needs_a_member():
    with pytest.raises(AgentgError) as error:
        asyncio.run(sandbox.create_chat(FakeTelegram(), Account("alice"), "agentg test", "group", []))

    assert error.value.code == "member_required"


def test_chat_whose_member_telegram_refuses_is_named_and_can_be_deleted():
    account = Account("alice")
    telegram = FakeTelegram(
        {
            functions.channels.CreateChannelRequest: created(77),
            functions.channels.InviteToChannelRequest: errors.UserBotError(request=None),
        }
    )
    bot = types.InputPeerUser(user_id=500, access_hash=2)

    with pytest.raises(AgentgError) as error:
        asyncio.run(sandbox.create_chat(telegram, account, "agentg test", "channel", [bot]))

    assert error.value.code == "user_bot"
    assert error.value.details["chat"]["id"] == -1000000000077
    assert accounts.known_test_chats(account) == [-1000000000077]


def test_group_or_channel_is_refused_as_a_member_before_creating_anything():
    telegram = FakeTelegram()
    group = types.InputPeerChannel(channel_id=88, access_hash=1)

    with pytest.raises(AgentgError) as error:
        asyncio.run(sandbox.create_chat(telegram, Account("alice"), "agentg test", "supergroup", [group]))

    assert error.value.code == "not_a_user"
    assert telegram.requests == []

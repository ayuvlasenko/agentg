import asyncio
import json
from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace

from telethon import errors
from telethon.tl import functions, types

from agentg import accounts, members
from agentg import cli as cli_module
from agentg.accounts import Account
from tests.conftest import SENT_AT
from tests.test_cli import invoke
from tests.test_membership import BASIC_GROUP, BOT, GROUP, FakeTelegram


def users(*ids: int) -> list[types.User]:
    return [types.User(id=user_id, first_name=f"User {user_id}", bot=user_id >= 500) for user_id in ids]


def channel_members(count: int) -> types.channels.ChannelParticipants:
    restrictions = types.ChatBannedRights(until_date=SENT_AT + timedelta(days=1), send_messages=True)
    return types.channels.ChannelParticipants(
        count=count,
        participants=[
            types.ChannelParticipantCreator(user_id=1, admin_rights=types.ChatAdminRights(change_info=True)),
            types.ChannelParticipantAdmin(
                user_id=2,
                promoted_by=1,
                date=SENT_AT,
                admin_rights=types.ChatAdminRights(ban_users=True, other=True),
                rank="Mod",
            ),
            types.ChannelParticipantBanned(
                peer=types.PeerUser(3), kicked_by=2, date=SENT_AT, banned_rights=restrictions
            ),
            types.ChannelParticipant(user_id=500, date=SENT_AT),
        ],
        chats=[],
        users=users(1, 2, 3, 500),
    )


def test_members_of_a_supergroup_come_with_status_rights_and_restrictions():
    telegram = FakeTelegram({functions.channels.GetParticipantsRequest: channel_members(count=10)})

    page = asyncio.run(members.list_members(telegram, GROUP, "all", None, 4, 0))
    searched = asyncio.run(members.list_members(telegram, GROUP, "all", "user", 4, 4))

    assert [(member["user"]["id"], member["status"]) for member in page["members"]] == [
        (1, "creator"),
        (2, "admin"),
        (3, "restricted"),
        (500, "member"),
    ]
    assert page["members"][1]["rights"] == ["restrict_members", "manage_chat"]
    assert page["members"][1]["rank"] == "Mod"
    assert page["members"][2]["restrictions"] == ["send_messages"]
    assert page["members"][2]["until"] == (SENT_AT + timedelta(days=1)).isoformat()
    assert (page["more"], page["next"]) == (True, 4)
    assert isinstance(telegram.requests[0].filter, types.ChannelParticipantsRecent)
    assert telegram.requests[1].filter == types.ChannelParticipantsSearch("user")
    assert telegram.requests[1].offset == 4
    assert searched["next"] == 8


def test_one_membership_shows_a_ban_and_a_user_who_never_joined():
    banned = types.channels.ChannelParticipant(
        participant=types.ChannelParticipantBanned(
            peer=types.PeerUser(3),
            kicked_by=2,
            date=SENT_AT,
            banned_rights=types.ChatBannedRights(until_date=None, view_messages=True),
            left=True,
        ),
        chats=[],
        users=users(3),
    )
    found = FakeTelegram({functions.channels.GetParticipantRequest: banned})
    absent = FakeTelegram(
        {functions.channels.GetParticipantRequest: errors.UserNotParticipantError(request=None)},
        entities={77: users(4)[0]},
    )

    member = asyncio.run(members.member_status(found, GROUP, BOT))
    stranger = asyncio.run(members.member_status(absent, GROUP, types.InputPeerChannel(77, 0)))

    assert member == {
        "user": {"id": 3, "name": "User 3"},
        "status": "banned",
        "left": True,
        "date": SENT_AT.isoformat(),
    }
    assert stranger == {"user": {"id": 4, "name": "User 4"}, "status": "not_member"}


def test_basic_group_members_are_filtered_and_paged_locally():
    participants = types.ChatParticipants(
        chat_id=55,
        participants=[
            types.ChatParticipantCreator(user_id=1),
            types.ChatParticipantAdmin(user_id=2, inviter_id=1, date=SENT_AT),
            types.ChatParticipant(user_id=500, inviter_id=1, date=SENT_AT),
            types.ChatParticipant(user_id=501, inviter_id=1, date=SENT_AT),
        ],
        version=1,
    )
    full = SimpleNamespace(
        full_chat=SimpleNamespace(participants=participants), users=users(1, 2, 500, 501), chats=[]
    )
    telegram = FakeTelegram({functions.messages.GetFullChatRequest: full})

    admins = asyncio.run(members.list_members(telegram, BASIC_GROUP, "admins", None, 30, 0))
    bots = asyncio.run(members.list_members(telegram, BASIC_GROUP, "bots", "user 50", 1, 0))
    rest = asyncio.run(members.list_members(telegram, BASIC_GROUP, "bots", "user 50", 1, bots["next"]))
    lookup = asyncio.run(members.member_status(telegram, BASIC_GROUP, types.InputPeerUser(501, 0)))
    myself = asyncio.run(members.member_status(telegram, BASIC_GROUP, types.InputPeerSelf()))

    assert [member["status"] for member in admins["members"]] == ["creator", "admin"]
    assert [member["user"]["id"] for member in bots["members"] + rest["members"]] == [500, 501]
    assert (bots["more"], rest["more"]) == (True, False)
    assert lookup["status"] == "member"
    assert myself["status"] == "creator"


def test_members_command_lists_a_page_or_shows_one_membership(monkeypatch):
    joined = types.channels.ChannelParticipant(
        participant=types.ChannelParticipant(user_id=500, date=SENT_AT), chats=[], users=users(500)
    )
    telegram = FakeTelegram(
        {
            functions.channels.GetParticipantsRequest: channel_members(count=4),
            functions.channels.GetParticipantRequest: joined,
        }
    )

    @asynccontextmanager
    async def fake_open_client(account, **options):
        yield telegram

    monkeypatch.setattr(cli_module, "open_client", fake_open_client)
    accounts.record_user(Account("alice"), types.User(id=1), "main")

    listed = invoke("members", "@group", "--limit", "4")
    one = invoke("members", "@group", "@bot")

    assert listed[0] == one[0] == 0
    assert [member["status"] for member in json.loads(listed[1])["members"]] == [
        "creator",
        "admin",
        "restricted",
        "member",
    ]
    assert json.loads(one[1])["member"]["status"] == "member"

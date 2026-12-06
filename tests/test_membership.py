import asyncio
from datetime import timedelta
from types import SimpleNamespace

import pytest
from telethon import errors, utils
from telethon.tl import functions, types

from agentg import membership
from agentg.errors import AgentgError
from agentg.reaction import Waiting
from agentg.watch import SNAPSHOT_SIZE
from tests.conftest import SENT_AT, make_message

GROUP = types.InputPeerChannel(channel_id=77, access_hash=1)
BASIC_GROUP = types.InputPeerChat(chat_id=55)
BOT = types.InputPeerUser(user_id=500, access_hash=2)


class FakeTelegram:
    def __init__(self, responses: dict | None = None, entities: dict | None = None):
        self.responses = responses or {}
        self.entities = entities or {}
        self.requests = []

    async def __call__(self, request):
        self.requests.append(request)
        response = self.responses.get(type(request))
        if isinstance(response, Exception):
            raise response
        return response

    async def get_input_entity(self, peer):
        return GROUP if peer == "@group" else BOT

    async def get_entity(self, peer):
        if isinstance(peer, str):
            peer = await self.get_input_entity(peer)
        if isinstance(peer, types.InputPeerChannel):
            return self.entities.get(peer.channel_id) or channel(peer.channel_id)
        return self.entities.get(peer.user_id) or types.User(id=peer.user_id, access_hash=peer.access_hash)

    async def get_peer_id(self, peer):
        return 1 if isinstance(peer, types.InputPeerSelf) else utils.get_peer_id(peer)

    async def kick_participant(self, chat, user):
        self.requests.append(("kick", chat, user))


def channel(channel_id: int = 77, broadcast: bool = False, date=None) -> types.Channel:
    return types.Channel(
        id=channel_id,
        title="Test group",
        photo=types.ChatPhotoEmpty(),
        date=date,
        access_hash=1,
        megagroup=not broadcast,
        broadcast=broadcast,
    )


def joined_updates() -> types.messages.ChatInviteJoinResultOk:
    service = types.MessageService(
        id=41,
        peer_id=types.PeerChannel(77),
        date=None,
        action=types.MessageActionChatJoinedByLink(inviter_id=1),
    )
    updates = types.Updates(
        updates=[types.UpdateNewChannelMessage(message=service, pts=1, pts_count=1)],
        users=[],
        chats=[channel()],
        date=None,
        seq=0,
    )
    return types.messages.ChatInviteJoinResultOk(updates)


def test_invite_link_is_accepted_and_names_the_chat_with_its_id():
    telegram = FakeTelegram({functions.messages.ImportChatInviteRequest: joined_updates()})

    joined = asyncio.run(membership.join(telegram, "https://t.me/+AbCdEf"))

    assert telegram.requests[0].hash == "AbCdEf"
    assert joined.payload == {
        "membership": "joined",
        "chat": {"id": -1000000000077, "title": "Test group", "type": "group"},
    }
    assert joined.after == 41


def test_reaction_after_joining_is_collected_after_the_join_message(monkeypatch):
    telegram = FakeTelegram({functions.messages.ImportChatInviteRequest: joined_updates()})
    waits = []

    async def wait_for(client, peer, after, waiting):
        waits.append((peer, after))
        return {"status": "ok", "changes": [], "last_id": after}

    monkeypatch.setattr(membership, "wait_for", wait_for)

    payload = asyncio.run(
        membership.join_chat(telegram, "https://t.me/+AbCdEf", Waiting(5, 1, expect="Welcome"))
    )

    assert waits == [(types.InputPeerChannel(channel_id=77, access_hash=1), 41)]
    assert payload["membership"] == "joined"


def test_join_request_cannot_be_watched_in_the_chat_itself():
    invite = types.ChatInvite(
        title="Private club", photo=types.PhotoEmpty(id=0), participants_count=3, color=0
    )
    telegram = FakeTelegram(
        {
            functions.messages.ImportChatInviteRequest: errors.InviteRequestSentError(request=None),
            functions.messages.CheckChatInviteRequest: invite,
        }
    )

    with pytest.raises(AgentgError) as error:
        asyncio.run(membership.join_chat(telegram, "t.me/+AbCdEf", Waiting(5, 1, expect="Welcome")))

    assert error.value.code == "not_joined"
    assert error.value.details == {"membership": "requested", "chat": {"title": "Private club"}}


def test_joining_a_public_group_twice_reports_the_membership():
    telegram = FakeTelegram(
        {functions.channels.JoinChannelRequest: errors.UserAlreadyParticipantError(request=None)},
        {77: channel()},
    )

    joined = asyncio.run(membership.join(telegram, "@group"))

    assert joined.payload["membership"] == "already_member"
    assert joined.chat == GROUP


def test_user_peer_cannot_be_joined():
    with pytest.raises(AgentgError) as error:
        asyncio.run(membership.join(FakeTelegram(), "@bot"))

    assert error.value.code == "not_joinable"


@pytest.mark.parametrize(
    ("broadcast", "granted"),
    [
        (
            False,
            {"change_info", "delete_messages", "ban_users", "invite_users", "pin_messages", "manage_call"},
        ),
        (
            True,
            {
                "change_info",
                "post_messages",
                "edit_messages",
                "delete_messages",
                "invite_users",
                "manage_call",
            },
        ),
    ],
)
def test_promotion_without_rights_grants_the_defaults_of_the_chat_type(broadcast, granted):
    telegram = FakeTelegram(entities={77: channel(broadcast=broadcast)})

    asyncio.run(membership.promote(telegram, GROUP, BOT, None))

    rights = telegram.requests[0].admin_rights.to_dict()
    assert {name for name, value in rights.items() if value is True} == granted | {"other"}


def test_promotion_with_rights_and_rank_grants_only_those():
    telegram = FakeTelegram(entities={77: channel()})

    payload = asyncio.run(
        membership.promote(telegram, GROUP, BOT, None, rights=["restrict_members"], rank="Moderator")
    )

    request = telegram.requests[0]
    assert request.admin_rights == types.ChatAdminRights(ban_users=True)
    assert request.rank == "Moderator"
    assert payload == {"admin": True, "rights": ["restrict_members"], "rank": "Moderator"}


def test_basic_group_refuses_separate_rights():
    with pytest.raises(AgentgError) as error:
        asyncio.run(membership.promote(FakeTelegram(), BASIC_GROUP, BOT, None, rights=["pin_messages"]))

    assert error.value.code == "needs_supergroup"


def test_bot_added_with_a_start_parameter_is_started_in_the_group():
    invited = types.messages.InvitedUsers(updates=types.Updates([], [], [], None, 0), missing_invitees=[])
    telegram = FakeTelegram(
        {functions.channels.InviteToChannelRequest: invited}, {500: types.User(id=500, bot=True)}
    )

    payload = asyncio.run(membership.add_member(telegram, GROUP, BOT, None, start="ref42"))

    started = telegram.requests[1]
    assert isinstance(started, functions.messages.StartBotRequest)
    assert (started.peer, started.start_param) == (GROUP, "ref42")
    assert payload == {"added": True, "started": "ref42"}


def test_user_named_with_a_start_parameter_is_not_added_since_only_a_bot_starts():
    telegram = FakeTelegram(entities={500: types.User(id=500, first_name="Jane")})

    with pytest.raises(AgentgError) as error:
        asyncio.run(membership.add_member(telegram, GROUP, BOT, None, start="ref42"))

    assert error.value.code == "not_a_bot"
    assert telegram.requests == []


def test_member_that_telegram_did_not_add_is_an_error():
    invited = types.messages.InvitedUsers(
        updates=types.Updates([], [], [], None, 0),
        missing_invitees=[types.MissingInvitee(user_id=500)],
    )
    telegram = FakeTelegram({functions.channels.InviteToChannelRequest: invited})

    with pytest.raises(AgentgError) as error:
        asyncio.run(membership.add_member(telegram, GROUP, BOT, None))

    assert error.value.code == "not_added"


def test_private_chat_cannot_be_left_or_managed():
    telegram = FakeTelegram()

    with pytest.raises(AgentgError) as error:
        asyncio.run(membership.leave_chat(telegram, BOT, None))

    assert error.value.code == "not_a_group"
    assert telegram.requests == []


def test_joining_an_unknown_username_fails_with_peer_not_found():
    class NoSuchUsername(FakeTelegram):
        async def get_input_entity(self, peer):
            raise ValueError(f'No user has "{peer}" as username')

    with pytest.raises(AgentgError) as raised:
        asyncio.run(membership.join(NoSuchUsername(), "@nobody"))

    assert raised.value.code == "peer_not_found"


def test_join_that_a_bot_mini_app_must_approve_names_the_bot():
    bot = types.User(id=500, username="guard_bot", bot=True)
    result = types.messages.ChatInviteJoinResultWebView(bot_id=500, query_id=1, users=[bot])
    telegram = FakeTelegram({functions.messages.ImportChatInviteRequest: result})

    joined = asyncio.run(membership.join(telegram, "https://t.me/+AbCdEf"))

    assert joined.payload == {
        "membership": "web_view",
        "bot": {"id": 500, "username": "guard_bot", "bot": True},
    }
    assert joined.chat is None


def joined_without_a_message(joined_at) -> types.messages.ChatInviteJoinResultOk:
    updates = types.Updates(updates=[], users=[], chats=[channel()], date=joined_at, seq=0)
    return types.messages.ChatInviteJoinResultOk(updates)


def history_around_the_join():
    before = make_message(40, "older")
    before.date = SENT_AT - timedelta(seconds=5)
    after = [make_message(message_id, "Welcome") for message_id in range(41 + SNAPSHOT_SIZE, 40, -1)]
    history = [*after, before]

    async def get_messages(peer, limit, offset_date=None):
        return [message for message in history if offset_date is None or message.date < offset_date][:limit]

    return get_messages


def test_reaction_to_a_join_without_a_join_message_counts_from_the_join_time(monkeypatch):
    telegram = FakeTelegram({functions.messages.ImportChatInviteRequest: joined_without_a_message(SENT_AT)})
    telegram.get_messages = history_around_the_join()
    waits = []

    async def wait_for(client, peer, after, waiting):
        waits.append(after)
        return {"status": "ok", "changes": [], "last_id": after}

    monkeypatch.setattr(membership, "wait_for", wait_for)

    asyncio.run(membership.join_chat(telegram, "https://t.me/+AbCdEf", Waiting(5, 1, expect="Welcome")))

    assert waits == [40]


def test_reaction_to_a_public_join_without_a_join_message_counts_from_what_was_there_before_it(monkeypatch):
    telegram = FakeTelegram({functions.channels.JoinChannelRequest: joined_without_a_message(SENT_AT)})
    in_the_join_second = [make_message(41, "posted just before the join"), make_message(40, "older")]
    waits = []

    async def get_messages(peer, limit, offset_date=None):
        assert not telegram.requests
        return in_the_join_second[:limit]

    async def wait_for(client, peer, after, waiting):
        waits.append(after)
        return {"status": "ok", "changes": [], "last_id": after}

    telegram.get_messages = get_messages
    monkeypatch.setattr(membership, "wait_for", wait_for)

    asyncio.run(membership.join_chat(telegram, "@group", Waiting(5, 1, expect="Welcome")))

    assert waits == [41]


@pytest.mark.parametrize(
    ("refusal", "invite", "membership_state", "chat"),
    [
        (errors.InviteRequestSentError, types.ChatInviteAlready(chat=channel()), "joined", GROUP),
        (
            errors.UserAlreadyParticipantError,
            types.ChatInviteAlready(chat=channel()),
            "already_member",
            GROUP,
        ),
        (errors.InviteRequestSentError, types.ChatInvitePeek(chat=channel(), expires=0), "requested", None),
    ],
)
def test_invite_state_after_a_refused_import_follows_the_check(refusal, invite, membership_state, chat):
    telegram = FakeTelegram(
        {
            functions.messages.ImportChatInviteRequest: refusal(request=None),
            functions.messages.CheckChatInviteRequest: invite,
        }
    )

    joined = asyncio.run(membership.join(telegram, "t.me/+AbCdEf"))

    assert joined.payload == {
        "membership": membership_state,
        "chat": {"id": -1000000000077, "title": "Test group", "type": "group"},
    }
    assert joined.chat == chat


def test_reaction_to_an_approved_join_request_counts_from_the_join_time(monkeypatch):
    telegram = FakeTelegram(
        {
            functions.messages.ImportChatInviteRequest: errors.InviteRequestSentError(request=None),
            functions.messages.CheckChatInviteRequest: types.ChatInviteAlready(chat=channel(date=SENT_AT)),
        }
    )
    telegram.get_messages = history_around_the_join()
    waits = []

    async def wait_for(client, peer, after, waiting):
        waits.append(after)
        return {"status": "ok", "changes": [], "last_id": after}

    monkeypatch.setattr(membership, "wait_for", wait_for)

    asyncio.run(membership.join_chat(telegram, "https://t.me/+AbCdEf", Waiting(5, 1, expect="Welcome")))

    assert waits == [40]


def test_member_is_removed_from_a_basic_group_only():
    telegram = FakeTelegram()

    payload = asyncio.run(membership.remove_member(telegram, BASIC_GROUP, BOT, None))
    with pytest.raises(AgentgError) as error:
        asyncio.run(membership.remove_member(telegram, GROUP, BOT, None))

    assert payload == {"removed": True}
    assert [type(request) for request in telegram.requests] == [functions.messages.DeleteChatUserRequest]
    assert (telegram.requests[0].chat_id, telegram.requests[0].user_id) == (55, BOT)
    assert error.value.code == "needs_basic_group"


def test_ban_and_unban_each_set_the_rights_once_in_a_supergroup_only():
    telegram = FakeTelegram()

    banned = asyncio.run(membership.ban(telegram, GROUP, BOT, None))
    unbanned = asyncio.run(membership.unban(telegram, GROUP, BOT, None))
    with pytest.raises(AgentgError) as error:
        asyncio.run(membership.ban(telegram, BASIC_GROUP, BOT, None))

    assert (banned, unbanned) == ({"banned": True}, {"banned": False})
    assert [request.banned_rights for request in telegram.requests] == [
        types.ChatBannedRights(until_date=None, view_messages=True),
        types.ChatBannedRights(until_date=None),
    ]
    assert error.value.code == "needs_supergroup"
    assert 'remove-member ("remove_member" in a scenario)' in str(error.value)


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

    page = asyncio.run(membership.list_members(telegram, GROUP, "all", None, 4, 0))
    searched = asyncio.run(membership.list_members(telegram, GROUP, "all", "user", 4, 4))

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

    member = asyncio.run(membership.member_status(found, GROUP, BOT))
    stranger = asyncio.run(membership.member_status(absent, GROUP, types.InputPeerChannel(77, 0)))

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

    admins = asyncio.run(membership.list_members(telegram, BASIC_GROUP, "admins", None, 30, 0))
    bots = asyncio.run(membership.list_members(telegram, BASIC_GROUP, "bots", "user 50", 1, 0))
    rest = asyncio.run(membership.list_members(telegram, BASIC_GROUP, "bots", "user 50", 1, bots["next"]))
    lookup = asyncio.run(membership.member_status(telegram, BASIC_GROUP, types.InputPeerUser(501, 0)))
    myself = asyncio.run(membership.member_status(telegram, BASIC_GROUP, types.InputPeerSelf()))

    assert [member["status"] for member in admins["members"]] == ["creator", "admin"]
    assert [member["user"]["id"] for member in bots["members"] + rest["members"]] == [500, 501]
    assert (bots["more"], rest["more"]) == (True, False)
    assert lookup["status"] == "member"
    assert myself["status"] == "creator"

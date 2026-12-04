import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from telethon import errors, utils
from telethon.tl import functions, types

from agentg import membership
from agentg.actions import Waiting
from agentg.errors import AgentgError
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
        return self.entities[peer.channel_id]

    async def get_peer_id(self, peer):
        return utils.get_peer_id(peer)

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
    assert joined.join_message_id == 41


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
    telegram = FakeTelegram({functions.channels.InviteToChannelRequest: invited})

    payload = asyncio.run(membership.add_member(telegram, GROUP, BOT, None, start="ref42"))

    started = telegram.requests[1]
    assert isinstance(started, functions.messages.StartBotRequest)
    assert (started.peer, started.start_param) == (GROUP, "ref42")
    assert payload == {"added": True, "started": "ref42"}


def test_a_start_parameter_telegram_would_refuse_is_rejected_before_the_bot_is_added():
    telegram = FakeTelegram()

    with pytest.raises(AgentgError) as error:
        asyncio.run(membership.add_member(telegram, GROUP, BOT, None, start="x" * 65))

    assert error.value.code == "invalid_start"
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


def participant(rights: types.ChatBannedRights | None) -> types.channels.ChannelParticipant:
    if rights is None:
        found = types.ChannelParticipant(user_id=500, date=None)
    else:
        found = types.ChannelParticipantBanned(
            peer=types.PeerUser(500), kicked_by=1, date=None, banned_rights=rights
        )
    return types.channels.ChannelParticipant(participant=found, chats=[], users=[])


def rights_sent(telegram: FakeTelegram) -> list[types.ChatBannedRights]:
    return [
        request.banned_rights
        for request in telegram.requests
        if isinstance(request, functions.channels.EditBannedRequest)
    ]


def test_member_is_removed_and_can_come_back():
    telegram = FakeTelegram({functions.channels.GetParticipantRequest: participant(None)})

    payload = asyncio.run(membership.remove_member(telegram, GROUP, BOT, None))

    assert payload == {"removed": True}
    assert rights_sent(telegram) == [
        types.ChatBannedRights(until_date=None, view_messages=True),
        types.ChatBannedRights(until_date=None),
    ]


def test_removal_puts_the_restrictions_back_with_the_unban():
    muted = types.ChatBannedRights(until_date=None, send_messages=True)
    telegram = FakeTelegram({functions.channels.GetParticipantRequest: participant(muted)})

    asyncio.run(membership.remove_member(telegram, GROUP, BOT, None))

    assert rights_sent(telegram) == [types.ChatBannedRights(until_date=None, view_messages=True), muted]


def test_removal_drops_a_restriction_that_ends_too_soon_to_set_again():
    ending = types.ChatBannedRights(until_date=datetime.now(UTC) + timedelta(seconds=10), send_messages=True)
    telegram = FakeTelegram({functions.channels.GetParticipantRequest: participant(ending)})

    asyncio.run(membership.remove_member(telegram, GROUP, BOT, None))

    assert rights_sent(telegram)[-1] == types.ChatBannedRights(until_date=None)


def test_removal_leaves_a_banned_user_banned():
    banned = types.ChatBannedRights(until_date=None, view_messages=True)
    telegram = FakeTelegram({functions.channels.GetParticipantRequest: participant(banned)})

    payload = asyncio.run(membership.remove_member(telegram, GROUP, BOT, None))

    assert payload == {"removed": True, "banned": True}
    assert rights_sent(telegram) == []


class RestoreFails(FakeTelegram):
    async def __call__(self, request):
        if (
            isinstance(request, functions.channels.EditBannedRequest)
            and not request.banned_rights.view_messages
        ):
            raise ConnectionError("connection lost")
        return await super().__call__(request)


def test_retry_after_an_interrupted_removal_puts_back_the_original_restrictions():
    muted = types.ChatBannedRights(until_date=None, send_messages=True)
    banned = types.ChatBannedRights(until_date=None, view_messages=True)
    interrupted = RestoreFails({functions.channels.GetParticipantRequest: participant(muted)})
    with pytest.raises(ConnectionError):
        asyncio.run(membership.remove_member(interrupted, GROUP, BOT, None))
    retry = FakeTelegram({functions.channels.GetParticipantRequest: participant(banned)})
    later = FakeTelegram({functions.channels.GetParticipantRequest: participant(banned)})

    retried = asyncio.run(membership.remove_member(retry, GROUP, BOT, None))
    removed_again = asyncio.run(membership.remove_member(later, GROUP, BOT, None))

    assert retried == {"removed": True}
    assert rights_sent(retry) == [banned, muted]
    assert removed_again == {"removed": True, "banned": True}


def test_refused_ban_leaves_no_record_that_would_lift_a_later_ban():
    muted = types.ChatBannedRights(until_date=None, send_messages=True)
    banned = types.ChatBannedRights(until_date=None, view_messages=True)
    refused = FakeTelegram(
        {
            functions.channels.GetParticipantRequest: participant(muted),
            functions.channels.EditBannedRequest: errors.ChatAdminRequiredError(request=None),
        }
    )
    with pytest.raises(errors.ChatAdminRequiredError):
        asyncio.run(membership.remove_member(refused, GROUP, BOT, None))
    later = FakeTelegram({functions.channels.GetParticipantRequest: participant(banned)})

    payload = asyncio.run(membership.remove_member(later, GROUP, BOT, None))

    assert payload == {"removed": True, "banned": True}
    assert rights_sent(later) == []


def test_record_of_an_interrupted_removal_yields_to_rights_changed_since():
    muted = types.ChatBannedRights(until_date=None, send_messages=True)
    no_links = types.ChatBannedRights(until_date=None, embed_links=True)
    interrupted = RestoreFails({functions.channels.GetParticipantRequest: participant(muted)})
    with pytest.raises(ConnectionError):
        asyncio.run(membership.remove_member(interrupted, GROUP, BOT, None))
    changed = FakeTelegram({functions.channels.GetParticipantRequest: participant(no_links)})

    asyncio.run(membership.remove_member(changed, GROUP, BOT, None))

    assert rights_sent(changed)[-1] == no_links


def test_someone_elses_timed_ban_is_not_taken_for_an_interrupted_removal():
    muted = types.ChatBannedRights(until_date=None, send_messages=True)
    timed_ban = types.ChatBannedRights(until_date=datetime.now(UTC) + timedelta(days=1), view_messages=True)
    banned = types.ChatBannedRights(until_date=None, view_messages=True)
    interrupted = RestoreFails({functions.channels.GetParticipantRequest: participant(muted)})
    with pytest.raises(ConnectionError):
        asyncio.run(membership.remove_member(interrupted, GROUP, BOT, None))
    moderated = FakeTelegram({functions.channels.GetParticipantRequest: participant(timed_ban)})
    later = FakeTelegram({functions.channels.GetParticipantRequest: participant(banned)})

    during_the_ban = asyncio.run(membership.remove_member(moderated, GROUP, BOT, None))
    after_it = asyncio.run(membership.remove_member(later, GROUP, BOT, None))

    assert during_the_ban == after_it == {"removed": True, "banned": True}
    assert rights_sent(moderated) == rights_sent(later) == []


def test_restriction_that_telegram_dates_to_zero_is_kept_as_permanent():
    forever = types.ChatBannedRights(until_date=datetime.fromtimestamp(0, UTC), send_messages=True)
    telegram = FakeTelegram({functions.channels.GetParticipantRequest: participant(forever)})

    asyncio.run(membership.remove_member(telegram, GROUP, BOT, None))

    assert rights_sent(telegram)[-1] == forever


def test_member_of_a_basic_group_is_removed_without_a_ban_check():
    telegram = FakeTelegram()

    payload = asyncio.run(membership.remove_member(telegram, BASIC_GROUP, BOT, None))

    assert payload == {"removed": True}
    assert telegram.requests == [("kick", BASIC_GROUP, BOT)]

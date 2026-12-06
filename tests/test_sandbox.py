import asyncio

import pytest
from telethon import errors
from telethon.tl import functions, types

from agentg import sandbox
from agentg.errors import AgentgError
from tests.test_membership import FakeTelegram, channel


def created(channel_id: int) -> types.Updates:
    return types.Updates(updates=[], users=[], chats=[channel(channel_id)], date=None, seq=0)


def test_created_chat_is_deleted_by_the_id_it_was_printed_with():
    telegram = FakeTelegram({functions.channels.CreateChannelRequest: created(77)})

    chat = asyncio.run(sandbox.create_chat(telegram, "agentg test", "supergroup", []))["chat"]
    deleted = asyncio.run(sandbox.delete_chat(telegram, types.InputPeerChannel(channel_id=77, access_hash=1)))

    assert chat["id"] == deleted["deleted"] == -1000000000077
    assert isinstance(telegram.requests[-1], functions.channels.DeleteChannelRequest)


def test_basic_group_is_deleted_and_a_private_chat_is_not_a_chat_to_delete():
    telegram = FakeTelegram()

    deleted = asyncio.run(sandbox.delete_chat(telegram, types.InputPeerChat(chat_id=55)))
    with pytest.raises(AgentgError) as error:
        asyncio.run(sandbox.delete_chat(telegram, types.InputPeerUser(user_id=500, access_hash=2)))

    assert deleted == {"deleted": -55}
    assert [type(request) for request in telegram.requests] == [functions.messages.DeleteChatRequest]
    assert error.value.code == "not_a_group"


def test_basic_group_needs_a_member():
    with pytest.raises(AgentgError) as error:
        asyncio.run(sandbox.create_chat(FakeTelegram(), "agentg test", "group", []))

    assert error.value.code == "member_required"


def test_chat_whose_member_telegram_refuses_is_named_in_the_error():
    telegram = FakeTelegram(
        {
            functions.channels.CreateChannelRequest: created(77),
            functions.channels.InviteToChannelRequest: errors.UserBotError(request=None),
        }
    )
    bot = types.InputPeerUser(user_id=500, access_hash=2)

    with pytest.raises(AgentgError) as error:
        asyncio.run(sandbox.create_chat(telegram, "agentg test", "channel", [bot]))

    assert error.value.code == "user_bot"
    assert error.value.details["chat"]["id"] == -1000000000077


def test_group_or_channel_is_refused_as_a_member_before_creating_anything():
    telegram = FakeTelegram()
    group = types.InputPeerChannel(channel_id=88, access_hash=1)

    with pytest.raises(AgentgError) as error:
        asyncio.run(sandbox.create_chat(telegram, "agentg test", "supergroup", [group]))

    assert error.value.code == "not_a_user"
    assert telegram.requests == []


FORUM = types.InputPeerChannel(channel_id=77, access_hash=1)


def test_only_a_supergroup_is_created_with_topics():
    telegram = FakeTelegram({functions.channels.CreateChannelRequest: created(77)})

    asyncio.run(sandbox.create_chat(telegram, "agentg test", "supergroup", [], forum=True))
    with pytest.raises(AgentgError) as error:
        asyncio.run(sandbox.create_chat(telegram, "agentg test", "channel", [], forum=True))

    assert telegram.requests[0].forum
    assert error.value.code == "needs_supergroup"
    assert len(telegram.requests) == 1


def test_created_topic_is_named_by_the_id_of_its_first_message():
    announcement = types.MessageService(
        id=12, peer_id=types.PeerChannel(77), date=None, action=types.MessageActionTopicCreate("Support", 0)
    )
    updates = types.Updates(
        updates=[types.UpdateNewChannelMessage(announcement, pts=1, pts_count=1)],
        users=[],
        chats=[],
        date=None,
        seq=0,
    )
    telegram = FakeTelegram({functions.messages.CreateForumTopicRequest: updates})

    assert asyncio.run(sandbox.create_topic(telegram, FORUM, "Support")) == {
        "topic": {"id": 12, "title": "Support"}
    }


def test_topics_are_listed_by_id_with_the_closed_ones_marked():
    def topic(topic_id: int, title: str, closed: bool = False) -> types.ForumTopic:
        return types.ForumTopic(
            id=topic_id,
            date=None,
            peer=types.PeerChannel(77),
            title=title,
            icon_color=0,
            top_message=topic_id,
            read_inbox_max_id=0,
            read_outbox_max_id=0,
            unread_count=0,
            unread_mentions_count=0,
            unread_reactions_count=0,
            unread_poll_votes_count=0,
            from_id=types.PeerUser(1),
            notify_settings=types.PeerNotifySettings(),
            closed=closed,
        )

    found = types.messages.ForumTopics(
        count=2,
        topics=[topic(12, "Support", closed=True), topic(1, "General")],
        messages=[],
        chats=[],
        users=[],
        pts=1,
    )
    telegram = FakeTelegram({functions.messages.GetForumTopicsRequest: found})

    assert asyncio.run(sandbox.list_topics(telegram, FORUM)) == {
        "topics": [{"id": 1, "title": "General"}, {"id": 12, "title": "Support", "closed": True}]
    }

from telethon import TelegramClient, errors, utils
from telethon.tl import functions, types

from agentg.errors import AgentgError, with_details
from agentg.serialize import serialize_chat, without_none

CHAT_TYPES = ("supergroup", "group", "channel")
TOPICS_LIMIT = 100


async def create_chat(
    client: TelegramClient, title: str, kind: str, members: list, forum: bool = False
) -> dict:
    if any(not isinstance(member, types.InputPeerUser) for member in members):
        raise AgentgError("not_a_user", "A member must be a bot or a user, not a group or a channel")
    if forum and kind != "supergroup":
        raise AgentgError("needs_supergroup", "Only a supergroup can have topics")
    if kind == "group":
        if not members:
            raise AgentgError("member_required", "Telegram creates a basic group only with a member")
        created = await client(functions.messages.CreateChatRequest(users=members, title=title))
        updates, missing = created.updates, created.missing_invitees
    else:
        updates = await client(
            functions.channels.CreateChannelRequest(
                title=title,
                about="",
                megagroup=kind == "supergroup",
                broadcast=kind == "channel",
                forum=forum or None,
            )
        )
        missing = []

    chat = serialize_chat(updates.chats[0])
    if members and kind != "group":
        channel = utils.get_input_peer(updates.chats[0])
        try:
            invited = await client(functions.channels.InviteToChannelRequest(channel, members))
        except errors.RPCError as error:
            raise with_details(error, chat=chat) from error
        missing = invited.missing_invitees

    if missing:
        return {"chat": chat, "not_added": [invitee.user_id for invitee in missing]}
    return {"chat": chat}


async def delete_chat(client: TelegramClient, chat) -> dict:
    if isinstance(chat, types.InputPeerChannel):
        await client(functions.channels.DeleteChannelRequest(chat))
    elif isinstance(chat, types.InputPeerChat):
        await client(functions.messages.DeleteChatRequest(chat.chat_id))
    else:
        raise AgentgError("not_a_group", "This works only in a group or a channel")
    return {"deleted": await client.get_peer_id(chat)}


async def create_topic(client: TelegramClient, chat, title: str) -> dict:
    created = await client(functions.messages.CreateForumTopicRequest(chat, title))
    topic_id = next(
        update.message.id for update in created.updates if isinstance(update, types.UpdateNewChannelMessage)
    )
    return {"topic": {"id": topic_id, "title": title}}


async def list_topics(client: TelegramClient, chat) -> dict:
    found = await client(
        functions.messages.GetForumTopicsRequest(
            chat, offset_date=None, offset_id=0, offset_topic=0, limit=TOPICS_LIMIT
        )
    )
    topics = [
        without_none({"id": topic.id, "title": topic.title, "closed": topic.closed or None})
        for topic in found.topics
        if isinstance(topic, types.ForumTopic)
    ]
    return {"topics": sorted(topics, key=lambda topic: topic["id"])}


async def invite_link(client: TelegramClient, chat, request: bool) -> dict:
    invite = await client(functions.messages.ExportChatInviteRequest(chat, request_needed=request or None))
    return {"link": invite.link, "request_needed": request}

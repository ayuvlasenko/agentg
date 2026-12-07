import re
from dataclasses import dataclass
from datetime import datetime

from telethon import TelegramClient, errors, utils
from telethon.tl import functions, types

from agentg.errors import AgentgError, option_name
from agentg.peers import parse_peer, resolve_peer
from agentg.reaction import Waiting, observe, wait_for
from agentg.serialize import serialize_chat, serialize_entity, without_none

RIGHT_FIELDS = {
    "change_info": "change_info",
    "post_messages": "post_messages",
    "edit_messages": "edit_messages",
    "delete_messages": "delete_messages",
    "restrict_members": "ban_users",
    "invite_users": "invite_users",
    "pin_messages": "pin_messages",
    "manage_topics": "manage_topics",
    "promote_members": "add_admins",
    "manage_video_chats": "manage_call",
    "anonymous": "anonymous",
    "manage_chat": "other",
    "post_stories": "post_stories",
    "edit_stories": "edit_stories",
    "delete_stories": "delete_stories",
}
GROUP_RIGHTS = (
    "change_info",
    "delete_messages",
    "restrict_members",
    "invite_users",
    "pin_messages",
    "manage_video_chats",
    "manage_chat",
)
CHANNEL_RIGHTS = (
    "change_info",
    "post_messages",
    "edit_messages",
    "delete_messages",
    "invite_users",
    "manage_video_chats",
    "manage_chat",
)
START_PARAM = re.compile(r"[A-Za-z0-9_-]{1,64}")

NOT_JOINED = {
    "requested": "it sent a join request for an admin or a bot to approve",
    "web_view": "a bot's mini app has to approve the join, and agentg cannot run mini apps",
}


@dataclass(frozen=True)
class Joined:
    payload: dict
    chat: types.TypeInputPeer | None = None
    after: int | None = None
    joined_at: datetime | None = None


async def join_chat(client: TelegramClient, target: str | int, waiting: Waiting | None, watch=None) -> dict:
    if watch is not None:
        return await observe(client, watch, lambda: _join_payload(client, target), waiting)

    joined = await join(client, target, before_a_wait=waiting is not None)
    if waiting is None:
        return joined.payload
    if joined.chat is None:
        raise AgentgError(
            "not_joined",
            f"Telegram did not join the chat yet: {NOT_JOINED[joined.payload['membership']]}. Name the "
            f"chat where the reaction comes, such as the bot's private chat, with {option_name('watch')}",
            **joined.payload,
        )

    return joined.payload | await wait_for(client, joined.chat, await reaction_start(client, joined), waiting)


async def reaction_start(client: TelegramClient, joined: Joined) -> int:
    if joined.after is not None:
        return joined.after
    return await _last_id_before(client, joined.chat, joined.joined_at)


async def _last_id_before(client: TelegramClient, chat, moment: datetime | None = None) -> int:
    earlier = await client.get_messages(chat, limit=1, offset_date=moment)
    return earlier[0].id if earlier else 0


async def _join_payload(client: TelegramClient, target: str | int) -> dict:
    return (await join(client, target)).payload


async def join(client: TelegramClient, target: str | int, before_a_wait: bool = False) -> Joined:
    peer = parse_peer(target)
    if isinstance(peer, str):
        invite_hash, is_invite = utils.parse_username(peer)
        if is_invite:
            return await _accept_invite(client, invite_hash)

    channel = await resolve_peer(client, peer)
    if not isinstance(channel, types.InputPeerChannel):
        raise AgentgError(
            "not_joinable",
            f"{target} is not a public group or channel. Join a private group by its invite link",
        )
    seen = await _last_id_before(client, channel) if before_a_wait else None
    try:
        result = await client(functions.channels.JoinChannelRequest(channel))
    except errors.UserAlreadyParticipantError:
        chat = serialize_chat(await client.get_entity(channel))
        return Joined({"membership": "already_member", "chat": chat}, channel, seen)
    except errors.InviteRequestSentError:
        chat = serialize_chat(await client.get_entity(channel))
        return Joined({"membership": "requested", "chat": chat})
    return _joined(result, seen)


async def _accept_invite(client: TelegramClient, invite_hash: str) -> Joined:
    try:
        result = await client(functions.messages.ImportChatInviteRequest(invite_hash))
    except errors.UserAlreadyParticipantError:
        return await _invite_state(client, invite_hash, "already_member")
    except errors.InviteRequestSentError:
        return await _invite_state(client, invite_hash, "joined")
    return _joined(result)


async def _invite_state(client: TelegramClient, invite_hash: str, membership: str) -> Joined:
    invite = await client(functions.messages.CheckChatInviteRequest(invite_hash))
    if isinstance(invite, types.ChatInviteAlready):
        approved = membership == "joined" and isinstance(invite.chat, types.Channel)
        return Joined(
            {"membership": membership, "chat": serialize_chat(invite.chat)},
            utils.get_input_peer(invite.chat),
            joined_at=invite.chat.date if approved else None,
        )
    if isinstance(invite, types.ChatInvitePeek):
        return Joined({"membership": "requested", "chat": serialize_chat(invite.chat)})
    return Joined({"membership": "requested", "chat": {"title": invite.title}})


def _joined(
    result: types.messages.ChatInviteJoinResultOk | types.messages.ChatInviteJoinResultWebView,
    seen_before: int | None = None,
) -> Joined:
    if isinstance(result, types.messages.ChatInviteJoinResultWebView):
        bot = next(user for user in result.users if user.id == result.bot_id)
        return Joined({"membership": "web_view", "bot": serialize_entity(bot)})

    updates = result.updates
    chat = next(chat for chat in updates.chats if isinstance(chat, types.Chat | types.Channel))
    message_ids = [
        update.message.id
        for update in updates.updates
        if isinstance(update, types.UpdateNewMessage | types.UpdateNewChannelMessage)
    ]
    return Joined(
        {"membership": "joined", "chat": serialize_chat(chat)},
        utils.get_input_peer(chat),
        max(message_ids, default=seen_before),
        updates.date,
    )


async def leave_chat(client: TelegramClient, chat, waiting: Waiting | None, watch=None) -> dict:
    require_group(chat)

    async def act() -> dict:
        await client.kick_participant(chat, "me")
        return {"left": True}

    return await observe(client, watch, act, waiting)


async def block(client: TelegramClient, peer) -> dict:
    await client(functions.contacts.BlockRequest(peer))
    return {"blocked": True}


async def unblock(client: TelegramClient, peer, waiting: Waiting | None, watch=None) -> dict:
    async def act() -> dict:
        await client(functions.contacts.UnblockRequest(peer))
        return {"blocked": False}

    return await observe(client, peer if watch is None else watch, act, waiting)


async def add_member(
    client: TelegramClient, chat, user, waiting: Waiting | None, watch=None, start: str | None = None
) -> dict:
    require_group(chat)
    if start is not None and not getattr(await client.get_entity(user), "bot", False):
        raise AgentgError(
            "not_a_bot",
            f"{option_name('start')} starts a bot, and this member is not one. Nobody was added",
        )

    async def act() -> dict:
        if isinstance(chat, types.InputPeerChannel):
            invited = await client(functions.channels.InviteToChannelRequest(chat, [user]))
        else:
            invited = await client(functions.messages.AddChatUserRequest(chat.chat_id, user, fwd_limit=0))
        if invited.missing_invitees:
            raise AgentgError(
                "not_added",
                "Telegram did not add the user, usually because of their privacy settings",
            )
        if start is None:
            return {"added": True}
        await client(functions.messages.StartBotRequest(bot=user, peer=chat, start_param=start))
        return {"added": True, "started": start}

    return await observe(client, chat if watch is None else watch, act, waiting)


async def remove_member(client: TelegramClient, chat, user, waiting: Waiting | None, watch=None) -> dict:
    require_group(chat)
    if not isinstance(chat, types.InputPeerChat):
        raise AgentgError(
            "needs_basic_group",
            "Telegram removes a member only from a basic group. In a supergroup or a channel use ban",
        )

    async def act() -> dict:
        await client(functions.messages.DeleteChatUserRequest(chat.chat_id, user))
        return {"removed": True}

    return await observe(client, chat if watch is None else watch, act, waiting)


async def ban(client: TelegramClient, chat, user, waiting: Waiting | None, watch=None) -> dict:
    return await _set_ban(client, chat, user, True, waiting, watch)


async def unban(client: TelegramClient, chat, user, waiting: Waiting | None, watch=None) -> dict:
    return await _set_ban(client, chat, user, False, waiting, watch)


async def _set_ban(client: TelegramClient, chat, user, banned: bool, waiting: Waiting | None, watch) -> dict:
    require_group(chat)
    if not isinstance(chat, types.InputPeerChannel):
        raise AgentgError(
            "needs_supergroup",
            'A basic group has no bans. Remove the member with remove-member ("remove_member" in a scenario)',
        )

    async def act() -> dict:
        rights = types.ChatBannedRights(until_date=None, view_messages=banned or None)
        await client(functions.channels.EditBannedRequest(chat, user, rights))
        return {"banned": banned}

    return await observe(client, chat if watch is None else watch, act, waiting)


async def promote(
    client: TelegramClient,
    chat,
    user,
    waiting: Waiting | None,
    watch=None,
    rights: list[str] | None = None,
    rank: str | None = None,
) -> dict:
    require_group(chat)

    async def act() -> dict:
        if isinstance(chat, types.InputPeerChat):
            if rights or rank:
                raise AgentgError(
                    "needs_supergroup",
                    "A basic group has no separate admin rights or ranks. Create a supergroup",
                )
            await client(functions.messages.EditChatAdminRequest(chat.chat_id, user, is_admin=True))
            return {"admin": True}

        entity = await client.get_entity(chat)
        granted = list(rights or (CHANNEL_RIGHTS if entity.broadcast else GROUP_RIGHTS))
        admin_rights = types.ChatAdminRights(**{RIGHT_FIELDS[right]: True for right in granted})
        await client(functions.channels.EditAdminRequest(chat, user, admin_rights, rank=rank))
        return without_none({"admin": True, "rights": granted, "rank": rank or None})

    return await observe(client, chat if watch is None else watch, act, waiting)


async def demote(client: TelegramClient, chat, user, waiting: Waiting | None, watch=None) -> dict:
    require_group(chat)

    async def act() -> dict:
        if isinstance(chat, types.InputPeerChat):
            await client(functions.messages.EditChatAdminRequest(chat.chat_id, user, is_admin=False))
        else:
            await client(functions.channels.EditAdminRequest(chat, user, types.ChatAdminRights(), rank=""))
        return {"admin": False}

    return await observe(client, chat if watch is None else watch, act, waiting)


def require_group(chat) -> None:
    if not isinstance(chat, types.InputPeerChannel | types.InputPeerChat):
        raise AgentgError("not_a_group", "This works only in a group or a channel")

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from telethon import TelegramClient, errors, utils
from telethon.tl import functions, types

from agentg import accounts
from agentg.actions import Waiting, observe, parse_peer, wait_for
from agentg.errors import AgentgError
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
SHORTEST_RESTRICTION = timedelta(seconds=30)
LONGEST_RESTRICTION = timedelta(days=366)

NOT_JOINED = {
    "requested": "it sent a join request for an admin or a bot to approve",
    "web_view": "a bot's mini app has to approve the join, and agentg cannot run mini apps",
}


@dataclass(frozen=True)
class Joined:
    payload: dict
    chat: types.TypeInputPeer | None = None
    join_message_id: int | None = None
    joined_at: datetime | None = None


async def join_chat(client: TelegramClient, target: str | int, waiting: Waiting | None, watch=None) -> dict:
    if watch is not None:
        return await observe(client, watch, lambda: _join_payload(client, target), waiting)

    joined = await join(client, target)
    if waiting is None:
        return joined.payload
    if joined.chat is None:
        raise AgentgError(
            "not_joined",
            f"Telegram did not join the chat yet: {NOT_JOINED[joined.payload['membership']]}. Pass "
            "--watch with the chat where the reaction comes, such as the bot's private chat",
            **joined.payload,
        )

    after = joined.join_message_id
    if after is None:
        after = await _last_id_before(client, joined.chat, joined.joined_at)
    return joined.payload | await wait_for(client, joined.chat, after, waiting)


async def _last_id_before(client: TelegramClient, chat, moment: datetime | None) -> int:
    earlier = await client.get_messages(chat, limit=1, offset_date=moment)
    return earlier[0].id if earlier else 0


async def _join_payload(client: TelegramClient, target: str | int) -> dict:
    return (await join(client, target)).payload


async def join(client: TelegramClient, target: str | int) -> Joined:
    peer = parse_peer(target)
    if isinstance(peer, str):
        invite_hash, is_invite = utils.parse_username(peer)
        if is_invite:
            return await _accept_invite(client, invite_hash)

    channel = await client.get_input_entity(peer)
    if not isinstance(channel, types.InputPeerChannel):
        raise AgentgError(
            "not_joinable",
            f"{target} is not a public group or channel. Join a private group by its invite link",
        )
    try:
        result = await client(functions.channels.JoinChannelRequest(channel))
    except errors.UserAlreadyParticipantError:
        chat = serialize_chat(await client.get_entity(channel))
        return Joined({"membership": "already_member", "chat": chat}, channel)
    except errors.InviteRequestSentError:
        chat = serialize_chat(await client.get_entity(channel))
        return Joined({"membership": "requested", "chat": chat})
    return _joined(result)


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


def _joined(result: types.messages.TypeChatInviteJoinResult) -> Joined:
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
        max(message_ids, default=None),
        updates.date,
    )


async def leave_chat(client: TelegramClient, chat, waiting: Waiting | None, watch=None) -> dict:
    _require_group(chat)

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
    _require_group(chat)
    if start is not None and not START_PARAM.fullmatch(start):
        raise AgentgError(
            "invalid_start", "A start parameter is 1 to 64 letters, digits, _ or -", start=start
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
    _require_group(chat)

    async def act() -> dict:
        if isinstance(chat, types.InputPeerChat):
            await client.kick_participant(chat, user)
            return {"removed": True}
        chat_id, user_id = await client.get_peer_id(chat), await client.get_peer_id(user)
        current = _lasting(await _current_restrictions(client, chat, user))
        unfinished = accounts.unfinished_removal(chat_id, user_id)
        resuming = unfinished is not None and current.view_messages and _permanent(current)
        if unfinished is not None and not resuming:
            accounts.forget_removal(chat_id, user_id)
        restrictions = _lasting(_restrictions_from_json(unfinished)) if resuming else current
        if restrictions.view_messages:
            return {"removed": True, "banned": True}

        accounts.start_removal(chat_id, user_id, _restrictions_to_json(restrictions))
        banned = types.ChatBannedRights(until_date=None, view_messages=True)
        try:
            await client(functions.channels.EditBannedRequest(chat, user, banned))
        except errors.RPCError:
            if not resuming:
                accounts.forget_removal(chat_id, user_id)
            raise
        await client(functions.channels.EditBannedRequest(chat, user, restrictions))
        accounts.forget_removal(chat_id, user_id)
        return {"removed": True}

    return await observe(client, chat if watch is None else watch, act, waiting)


async def _current_restrictions(client: TelegramClient, chat, user) -> types.ChatBannedRights:
    try:
        found = await client(functions.channels.GetParticipantRequest(chat, user))
    except errors.UserNotParticipantError:
        return types.ChatBannedRights(until_date=None)
    participant = found.participant
    if not isinstance(participant, types.ChannelParticipantBanned):
        return types.ChatBannedRights(until_date=None)
    return participant.banned_rights


def _lasting(restrictions: types.ChatBannedRights) -> types.ChatBannedRights:
    until = restrictions.until_date
    if not _permanent(restrictions) and until - datetime.now(UTC) < SHORTEST_RESTRICTION:
        return types.ChatBannedRights(until_date=None)
    return restrictions


def _permanent(restrictions: types.ChatBannedRights) -> bool:
    until = restrictions.until_date
    return until is None or until.timestamp() <= 0 or until - datetime.now(UTC) > LONGEST_RESTRICTION


def _restrictions_to_json(restrictions: types.ChatBannedRights) -> dict:
    fields = {key: value for key, value in restrictions.to_dict().items() if key != "_"}
    until = fields.pop("until_date")
    return fields | {"until_date": None if until is None else until.timestamp()}


def _restrictions_from_json(stored: dict) -> types.ChatBannedRights:
    until = stored["until_date"]
    return types.ChatBannedRights(
        **stored | {"until_date": None if until is None else datetime.fromtimestamp(until, UTC)}
    )


async def promote(
    client: TelegramClient,
    chat,
    user,
    waiting: Waiting | None,
    watch=None,
    rights: list[str] | None = None,
    rank: str | None = None,
) -> dict:
    _require_group(chat)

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
    _require_group(chat)

    async def act() -> dict:
        if isinstance(chat, types.InputPeerChat):
            await client(functions.messages.EditChatAdminRequest(chat.chat_id, user, is_admin=False))
        else:
            await client(functions.channels.EditAdminRequest(chat, user, types.ChatAdminRights(), rank=""))
        return {"admin": False}

    return await observe(client, chat if watch is None else watch, act, waiting)


def _require_group(chat) -> None:
    if not isinstance(chat, types.InputPeerChannel | types.InputPeerChat):
        raise AgentgError("not_a_group", "This works only in a group or a channel")

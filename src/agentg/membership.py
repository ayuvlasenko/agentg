import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from telethon import TelegramClient, errors, utils
from telethon.tl import functions, types

from agentg.actions import Waiting, observe, wait_for
from agentg.dialogs import name_matches, parse_peer, resolve_peer
from agentg.errors import AgentgError, option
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
LONGEST_RESTRICTION = timedelta(days=366)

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
            f"chat where the reaction comes, such as the bot's private chat, with {option('watch')}",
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


def _joined(result: types.messages.TypeChatInviteJoinResult, seen_before: int | None = None) -> Joined:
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
    if start is not None and not getattr(await client.get_entity(user), "bot", False):
        raise AgentgError(
            "not_a_bot",
            f"{option('start')} starts a bot, and this member is not one. Nobody was added",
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
    _require_group(chat)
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


def _permanent(restrictions: types.ChatBannedRights) -> bool:
    until = restrictions.until_date
    return until is None or until.timestamp() <= 0 or until - datetime.now(UTC) > LONGEST_RESTRICTION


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


MEMBER_FILTERS = ("all", "admins", "bots", "restricted", "banned")
MEMBER_STATUSES = ("creator", "admin", "member", "restricted", "banned", "left", "not_member")
RIGHT_NAMES = {field: right for right, field in RIGHT_FIELDS.items()}
MEMBERS_PER_REQUEST = 200


async def list_members(
    client: TelegramClient, chat, member_filter: str, query: str | None, limit: int, offset: int
) -> dict:
    _require_group(chat)
    if isinstance(chat, types.InputPeerChannel) and member_filter in ("all", "restricted", "banned"):
        found = await client(
            functions.channels.GetParticipantsRequest(
                chat, _participants_filter(member_filter, query), offset, limit, hash=0
            )
        )
        page = [_member(participant, _peers(found)) for participant in found.participants]
        return _members_page(page, offset, bool(page) and offset + len(page) < found.count)

    members = [
        member
        for member in await _all_members(client, chat, member_filter)
        if query is None or _member_matches(member["user"], query)
    ]
    return _members_page(members[offset : offset + limit], offset, offset + limit < len(members))


async def member_status(client: TelegramClient, chat, user) -> dict:
    _require_group(chat)
    if isinstance(chat, types.InputPeerChat):
        user_id = await client.get_peer_id(user)
        members = await _all_members(client, chat, "all")
        found = next((member for member in members if member["user"]["id"] == user_id), None)
    else:
        try:
            result = await client(functions.channels.GetParticipantRequest(chat, user))
            found = _member(result.participant, _peers(result))
        except errors.UserNotParticipantError:
            found = None
    return found or {"user": serialize_entity(await client.get_entity(user)), "status": "not_member"}


def _participants_filter(member_filter: str, query: str | None) -> types.TypeChannelParticipantsFilter:
    if member_filter == "restricted":
        return types.ChannelParticipantsBanned(query or "")
    if member_filter == "banned":
        return types.ChannelParticipantsKicked(query or "")
    return types.ChannelParticipantsSearch(query) if query else types.ChannelParticipantsRecent()


async def _all_members(client: TelegramClient, chat, member_filter: str) -> list[dict]:
    if isinstance(chat, types.InputPeerChannel):
        kind = (
            types.ChannelParticipantsAdmins()
            if member_filter == "admins"
            else types.ChannelParticipantsBots()
        )
        found = await client(
            functions.channels.GetParticipantsRequest(chat, kind, 0, MEMBERS_PER_REQUEST, hash=0)
        )
        return [_member(participant, _peers(found)) for participant in found.participants]

    full = await client(functions.messages.GetFullChatRequest(chat.chat_id))
    participants = full.full_chat.participants
    if not isinstance(participants, types.ChatParticipants):
        raise AgentgError("members_hidden", "Telegram does not show the members of this group to the account")
    members = [_member(participant, _peers(full)) for participant in participants.participants]
    if member_filter == "admins":
        return [member for member in members if member["status"] in ("creator", "admin")]
    if member_filter == "bots":
        return [member for member in members if member["user"].get("bot")]
    return members if member_filter == "all" else []


def _peers(result) -> dict:
    return {utils.get_peer_id(entity): entity for entity in (*result.users, *result.chats)}


def _member(participant, peers: dict) -> dict:
    peer = participant.peer if hasattr(participant, "peer") else types.PeerUser(participant.user_id)
    data = {"user": serialize_entity(peers[utils.get_peer_id(peer)]), "status": _status(participant)}
    admin_rights = getattr(participant, "admin_rights", None)
    if admin_rights is not None:
        data["rights"] = [RIGHT_NAMES.get(field, field) for field, granted in _flags(admin_rights) if granted]
    if isinstance(participant, types.ChannelParticipantBanned):
        restrictions = participant.banned_rights
        denied = [field for field, value in _flags(restrictions) if value and field != "view_messages"]
        data |= {
            "restrictions": denied or None,
            "until": None if _permanent(restrictions) else restrictions.until_date.isoformat(),
            "left": participant.left or None,
        }
    date = getattr(participant, "date", None)
    return without_none(
        data | {"rank": getattr(participant, "rank", None) or None, "date": date and date.isoformat()}
    )


def _status(participant) -> str:
    match participant:
        case types.ChannelParticipantCreator() | types.ChatParticipantCreator():
            return "creator"
        case types.ChannelParticipantAdmin() | types.ChatParticipantAdmin():
            return "admin"
        case types.ChannelParticipantBanned():
            return "banned" if participant.banned_rights.view_messages else "restricted"
        case types.ChannelParticipantLeft():
            return "left"
    return "member"


def _flags(rights) -> list[tuple[str, bool]]:
    return [(field, value) for field, value in rights.to_dict().items() if isinstance(value, bool)]


def _member_matches(entity: dict, query: str) -> bool:
    return name_matches(entity.get("name") or entity.get("title") or "", entity.get("username"), query)


def _members_page(page: list[dict], offset: int, more: bool) -> dict:
    payload = {"members": page, "more": more}
    if more:
        payload["next"] = offset + len(page)
    return payload

from datetime import UTC, datetime, timedelta

from telethon import TelegramClient, errors, utils
from telethon.tl import functions, types

from agentg.errors import AgentgError
from agentg.membership import RIGHT_FIELDS, require_group
from agentg.peers import name_matches
from agentg.serialize import serialize_entity, without_none

MEMBER_FILTERS = ("all", "admins", "bots", "restricted", "banned")
MEMBER_STATUSES = ("creator", "admin", "member", "restricted", "banned", "left", "not_member")
RIGHT_NAMES = {field: right for right, field in RIGHT_FIELDS.items()}
LONGEST_RESTRICTION = timedelta(days=366)
MEMBERS_PER_REQUEST = 200


async def list_members(
    client: TelegramClient, chat, member_filter: str, query: str | None, limit: int, offset: int
) -> dict:
    require_group(chat)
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
    require_group(chat)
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


def _permanent(restrictions: types.ChatBannedRights) -> bool:
    until = restrictions.until_date
    return until is None or until.timestamp() <= 0 or until - datetime.now(UTC) > LONGEST_RESTRICTION

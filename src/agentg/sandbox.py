from telethon import TelegramClient, errors, utils
from telethon.tl import functions, types

from agentg import accounts
from agentg.accounts import Account
from agentg.errors import AgentgError, with_details
from agentg.serialize import serialize_chat

CHAT_TYPES = ("supergroup", "group", "channel")


async def create_chat(client: TelegramClient, account: Account, title: str, kind: str, members: list) -> dict:
    if any(not isinstance(member, types.InputPeerUser) for member in members):
        raise AgentgError("not_a_user", "A member must be a bot or a user, not a group or a channel")
    if kind == "group":
        if not members:
            raise AgentgError("member_required", "Telegram creates a basic group only with a member")
        created = await client(functions.messages.CreateChatRequest(users=members, title=title))
        updates, missing = created.updates, created.missing_invitees
    else:
        updates = await client(
            functions.channels.CreateChannelRequest(
                title=title, about="", megagroup=kind == "supergroup", broadcast=kind == "channel"
            )
        )
        missing = []

    chat = serialize_chat(updates.chats[0])
    accounts.record_test_chat(account, chat["id"])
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


async def delete_chat(client: TelegramClient, account: Account, chat) -> dict:
    chat_id = await client.get_peer_id(chat)
    if chat_id not in accounts.known_test_chats(account):
        raise AgentgError(
            "not_a_test_chat",
            f"agentg deletes only the chats that {account.name!r} created with agentg chat create",
        )
    if isinstance(chat, types.InputPeerChannel):
        await client(functions.channels.DeleteChannelRequest(chat))
    else:
        await client(functions.messages.DeleteChatRequest(chat.chat_id))
    accounts.forget_test_chat(account, chat_id)
    return {"deleted": chat_id}


async def invite_link(client: TelegramClient, chat, request: bool) -> dict:
    invite = await client(functions.messages.ExportChatInviteRequest(chat, request_needed=request or None))
    return {"link": invite.link, "request_needed": request}

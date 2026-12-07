import re

from telethon import TelegramClient, errors, utils
from telethon.tl import types

from agentg.errors import AgentgError

NUMERIC_ID = re.compile(r"-?[0-9]+")


def parse_peer(value: str | int) -> str | int:
    if isinstance(value, int):
        return value
    return int(value) if NUMERIC_ID.fullmatch(value) else value


async def resolve_peer(client: TelegramClient, value: str | int):
    peer = parse_peer(value)
    try:
        if isinstance(peer, str):
            return await _current_owner(client, peer)
        found = await client.get_input_entity(peer)
        if not _of_another_kind(found, peer):
            return found
    except (ValueError, errors.UsernameInvalidError) as error:
        if not isinstance(peer, int):
            raise AgentgError("peer_not_found", str(error)) from None
    async for dialog in client.iter_dialogs():
        if dialog.id == peer:
            return dialog.input_entity
    raise AgentgError("peer_not_found", f"None of the account's chats has the id {peer}")


async def resolve_if_given(client: TelegramClient, value: str | int | None):
    return None if value is None else await resolve_peer(client, value)


async def resolve_user(client: TelegramClient, value: str | int):
    entity = await resolve_peer(client, value)
    if not isinstance(entity, types.InputPeerUser):
        raise AgentgError("not_a_user", f"{value} is a group or a channel, not a bot")
    return entity


def name_matches(name: str, username: str | None, query: str) -> bool:
    needle = query.casefold()
    found_in_username = bool(username) and needle.removeprefix("@") in username.casefold()
    return needle in name.casefold() or found_in_username


async def _current_owner(client: TelegramClient, name: str):
    remembered = await client.get_input_entity(name)
    if isinstance(remembered, types.InputPeerSelf) or await _still_goes_by(client, remembered, name):
        return remembered
    return utils.get_input_peer(await client.get_entity(name))


async def _still_goes_by(client: TelegramClient, peer, name: str) -> bool:
    username, is_invite = utils.parse_username(name)
    phone = utils.parse_phone(name)
    if is_invite or (username is None and phone is None):
        return True
    try:
        entity = await client.get_entity(peer)
    except (errors.ChannelPrivateError, errors.ChannelInvalidError):
        return False
    if username is None:
        return getattr(entity, "phone", None) == phone
    names = [getattr(entity, "username", None)]
    names += [extra.username for extra in getattr(entity, "usernames", None) or []]
    return username in [name.lower() for name in names if name]


def _of_another_kind(found, peer: str | int) -> bool:
    return isinstance(peer, int) and utils.get_peer_id(found) != peer

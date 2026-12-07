import click
from telethon import TelegramClient

from agentg import membership
from agentg.cli.options import (
    ON_REQUEST_HELP,
    PeerCommand,
    ReactionFlags,
    account_option,
    reaction_options,
    start_parameter,
)
from agentg.cli.running import checked, run_with_client
from agentg.peers import resolve_if_given, resolve_peer


@click.command(
    help="Join a public group or channel by its username, t.me link or id, or a private one by its "
    'invite link (t.me/+...). The output names the chat with its id under "chat". When the chat '
    'approves new members, Telegram sends a join request instead and "membership" is "requested". '
    "The reaction is collected in the joined chat, or in --watch, which a join request needs."
    + ON_REQUEST_HELP,
    cls=PeerCommand,
)
@click.argument("chat")
@reaction_options
@account_option
def join(
    chat: str,
    reaction: ReactionFlags,
    account_name: str | None,
) -> None:
    waiting = reaction.waiting_on_request()

    async def work(client: TelegramClient) -> dict:
        watched = await resolve_if_given(client, reaction.watch)
        return checked(await membership.join_chat(client, chat, waiting, watched))

    run_with_client(account_name, work, waiting=waiting)


@click.command(
    help="Leave a group or channel. The account may lose sight of the chat, so a reaction is collected "
    "only in the chat given by --watch, such as the bot's private chat." + ON_REQUEST_HELP,
    cls=PeerCommand,
)
@click.argument("chat")
@reaction_options
@account_option
def leave(
    chat: str,
    reaction: ReactionFlags,
    account_name: str | None,
) -> None:
    if reaction.watch is None and reaction.expects:
        raise click.UsageError("leave collects a reaction only in the chat given by --watch.")
    waiting = reaction.waiting_on_request()

    async def work(client: TelegramClient) -> dict:
        entity = await resolve_peer(client, chat)
        watched = await resolve_if_given(client, reaction.watch)
        return checked(await membership.leave_chat(client, entity, waiting, watched))

    run_with_client(account_name, work, waiting=waiting)


@click.command(
    name="block",
    help="Block a bot or user, as Stop bot in the Telegram app does. The bot gets a my_chat_member "
    "update with the status kicked and can no longer message the account.",
    cls=PeerCommand,
)
@click.argument("peer")
@account_option
def block_peer(peer: str, account_name: str | None) -> None:
    async def work(client: TelegramClient) -> dict:
        return await membership.block(client, await resolve_peer(client, peer))

    run_with_client(account_name, work)


@click.command(
    name="unblock",
    help="Unblock a bot or user. The bot gets a my_chat_member update with the status member. The "
    "Telegram app's Restart button sends /start after that; do it with send. The reaction is "
    "collected in the private chat with the bot, or in --watch." + ON_REQUEST_HELP,
    cls=PeerCommand,
)
@click.argument("peer")
@reaction_options
@account_option
def unblock_peer(
    peer: str,
    reaction: ReactionFlags,
    account_name: str | None,
) -> None:
    waiting = reaction.waiting_on_request()

    async def work(client: TelegramClient) -> dict:
        entity = await resolve_peer(client, peer)
        watched = await resolve_if_given(client, reaction.watch)
        return checked(await membership.unblock(client, entity, waiting, watched))

    run_with_client(account_name, work, waiting=waiting)


@click.command(
    name="add-member",
    help="Add a bot or user to a group; the account must be allowed to add members. --start PARAM "
    "then starts the bot in the group with that parameter, as a t.me/<bot>?startgroup=PARAM link "
    "does. A channel takes a bot only as an admin: use promote. The reaction is collected in the "
    "group, or in --watch." + ON_REQUEST_HELP,
    cls=PeerCommand,
)
@click.argument("chat")
@click.argument("user")
@click.option(
    "--start",
    callback=start_parameter,
    help="Start parameter for the bot, as in a startgroup link: up to 64 letters, digits, _ or -. "
    "A member that is not a bot fails with not_a_bot and is not added.",
)
@reaction_options
@account_option
def add_member(
    chat: str,
    user: str,
    start: str | None,
    reaction: ReactionFlags,
    account_name: str | None,
) -> None:
    waiting = reaction.waiting_on_request()

    async def work(client: TelegramClient) -> dict:
        group, member = await resolve_peer(client, chat), await resolve_peer(client, user)
        watched = await resolve_if_given(client, reaction.watch)
        payload = await membership.add_member(client, group, member, waiting, watched, start=start)
        return checked(payload)

    run_with_client(account_name, work, waiting=waiting)


@click.command(
    name="remove-member",
    help="Remove a bot or user from a basic group. Telegram has this only there: in a supergroup or a "
    "channel use ban. The reaction is collected in the group, or in --watch." + ON_REQUEST_HELP,
    cls=PeerCommand,
)
@click.argument("chat")
@click.argument("user")
@reaction_options
@account_option
def remove_member(
    chat: str,
    user: str,
    reaction: ReactionFlags,
    account_name: str | None,
) -> None:
    waiting = reaction.waiting_on_request()

    async def work(client: TelegramClient) -> dict:
        group, member = await resolve_peer(client, chat), await resolve_peer(client, user)
        watched = await resolve_if_given(client, reaction.watch)
        return checked(await membership.remove_member(client, group, member, waiting, watched))

    run_with_client(account_name, work, waiting=waiting)


@click.command(
    name="ban",
    help="Ban a bot or user in a supergroup or a channel: they are out of the chat and cannot come back on "
    "their own until unbanned; add-member brings them back too. A basic group has no bans: use "
    "remove-member. The reaction is collected in the chat, or in --watch." + ON_REQUEST_HELP,
    cls=PeerCommand,
)
@click.argument("chat")
@click.argument("user")
@reaction_options
@account_option
def ban(
    chat: str,
    user: str,
    reaction: ReactionFlags,
    account_name: str | None,
) -> None:
    waiting = reaction.waiting_on_request()

    async def work(client: TelegramClient) -> dict:
        group, member = await resolve_peer(client, chat), await resolve_peer(client, user)
        watched = await resolve_if_given(client, reaction.watch)
        return checked(await membership.ban(client, group, member, waiting, watched))

    run_with_client(account_name, work, waiting=waiting)


@click.command(
    name="unban",
    help="Lift the ban of a bot or user in a supergroup or a channel, and any restrictions they had. They "
    "do not come back by this: they can join again or be added. The reaction is collected in the chat, "
    "or in --watch." + ON_REQUEST_HELP,
    cls=PeerCommand,
)
@click.argument("chat")
@click.argument("user")
@reaction_options
@account_option
def unban(
    chat: str,
    user: str,
    reaction: ReactionFlags,
    account_name: str | None,
) -> None:
    waiting = reaction.waiting_on_request()

    async def work(client: TelegramClient) -> dict:
        group, member = await resolve_peer(client, chat), await resolve_peer(client, user)
        watched = await resolve_if_given(client, reaction.watch)
        return checked(await membership.unban(client, group, member, waiting, watched))

    run_with_client(account_name, work, waiting=waiting)


@click.command(
    help="Make a bot or user an admin of a group or channel. Rights carry the Bot API names without "
    "can_. Without --right it grants change_info, delete_messages, restrict_members, invite_users, "
    "pin_messages, manage_video_chats and manage_chat in a group; in a channel post_messages and "
    "edit_messages replace restrict_members and pin_messages. A basic group has no separate rights. "
    "The reaction is collected in the group, or in --watch." + ON_REQUEST_HELP,
    cls=PeerCommand,
)
@click.argument("chat")
@click.argument("user")
@click.option(
    "--right",
    "rights",
    multiple=True,
    type=click.Choice(list(membership.RIGHT_FIELDS)),
    help="Grant only the given rights. Repeat for several.",
)
@click.option("--rank", help="Custom admin title shown in the group.")
@reaction_options
@account_option
def promote(
    chat: str,
    user: str,
    rights: tuple[str, ...],
    rank: str | None,
    reaction: ReactionFlags,
    account_name: str | None,
) -> None:
    waiting = reaction.waiting_on_request()

    async def work(client: TelegramClient) -> dict:
        group, member = await resolve_peer(client, chat), await resolve_peer(client, user)
        watched = await resolve_if_given(client, reaction.watch)
        payload = await membership.promote(
            client,
            group,
            member,
            waiting,
            watched,
            rights=list(rights),
            rank=rank,
        )
        return checked(payload)

    run_with_client(account_name, work, waiting=waiting)


@click.command(
    help="Take the admin rights of a bot or user away. The reaction is collected in the group, or in "
    "--watch." + ON_REQUEST_HELP,
    cls=PeerCommand,
)
@click.argument("chat")
@click.argument("user")
@reaction_options
@account_option
def demote(
    chat: str,
    user: str,
    reaction: ReactionFlags,
    account_name: str | None,
) -> None:
    waiting = reaction.waiting_on_request()

    async def work(client: TelegramClient) -> dict:
        group, member = await resolve_peer(client, chat), await resolve_peer(client, user)
        watched = await resolve_if_given(client, reaction.watch)
        return checked(await membership.demote(client, group, member, waiting, watched))

    run_with_client(account_name, work, waiting=waiting)

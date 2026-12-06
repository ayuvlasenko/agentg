from pathlib import Path

import click
from telethon import TelegramClient

from agentg import bots, members, messages, miniapps
from agentg.cli.options import MESSAGE_ID, PeerCommand, account_option, positive_seconds
from agentg.cli.running import run_with_client
from agentg.content import TELEGRAM_INT_MAX
from agentg.dialogs import Position, dialog_page, parse_cursor
from agentg.downloads import DOWNLOAD_TIMEOUT, message_with_file, save_file
from agentg.peers import resolve_if_given, resolve_peer, resolve_user
from agentg.serialize import serialize_entity, serialize_media


@click.command(help="Show the Telegram user of the account.")
@account_option
def whoami(account_name: str | None) -> None:
    async def work(client: TelegramClient) -> dict:
        return {"user": serialize_entity(await client.get_me())}

    run_with_client(account_name, work)


def cursor_option(ctx: click.Context, param: click.Parameter, value: str | None):
    try:
        return None if value is None else parse_cursor(value)
    except ValueError as error:
        raise click.BadParameter(str(error)) from None


@click.command(
    help="List a page of the account's chats with their ids: pinned chats first, then the rest by their "
    "latest message, archived chats included. more: true means further chats follow: pass next as --after "
    "for the next page. --query keeps the chats whose name or username contains the text, ignoring case, "
    "and pages over them the same way. A command given a numeric id the session has not seen looks it up "
    "among these chats itself."
)
@click.option("--limit", type=click.IntRange(min=1), default=30, show_default=True, help="Chats per page.")
@click.option("--after", callback=cursor_option, help="The next value of the previous page.")
@click.option("--query", help="Keep the chats whose name or username contains this text.")
@account_option
def chats(limit: int, after: Position | None, query: str | None, account_name: str | None) -> None:
    async def work(client: TelegramClient) -> dict:
        return await dialog_page(client, limit, after or Position(None, 0), query)

    run_with_client(account_name, work)


@click.command(
    name="members",
    help="List a page of the members of a group or channel with their status: creator, admin, member, "
    "restricted or banned, with an admin's rights and a restricted or banned member's restrictions and "
    "end date. more: true means further members follow: pass next as --after for the next page. "
    "--filter picks admins, bots, restricted or banned members; --query keeps those whose name or "
    "username contains the text, but in a supergroup or channel, unless --filter is admins or bots, "
    "Telegram searches and matches only the start of a word. With USER it shows that one user's "
    "membership instead, left and not_member included, under member. Telegram may refuse the list to "
    "an account that is not an admin.",
    cls=PeerCommand,
)
@click.argument("chat")
@click.argument("user", required=False)
@click.option(
    "--filter",
    "member_filter",
    type=click.Choice(members.MEMBER_FILTERS),
    default="all",
    show_default=True,
    help="Which members to list.",
)
@click.option("--query", help="Keep the members whose name or username matches this text.")
@click.option(
    "--limit",
    type=click.IntRange(1, members.MEMBERS_PER_REQUEST),
    default=30,
    show_default=True,
    help="Members per page.",
)
@click.option(
    "--after",
    type=click.IntRange(0, TELEGRAM_INT_MAX),
    default=0,
    help="The next value of the previous page.",
)
@account_option
def chat_members(
    chat: str,
    user: str | None,
    member_filter: str,
    query: str | None,
    limit: int,
    after: int,
    account_name: str | None,
) -> None:
    if user is not None and (member_filter != "all" or query is not None or after):
        raise click.UsageError("USER shows one membership and takes no --filter, --query or --after.")

    async def work(client: TelegramClient) -> dict:
        group = await resolve_peer(client, chat)
        if user is not None:
            return {"member": await members.member_status(client, group, await resolve_peer(client, user))}
        return await members.list_members(client, group, member_filter, query, limit, after)

    run_with_client(account_name, work)


@click.command(
    help="Show a page of a chat's messages, oldest first. Without --after it is the newest messages, "
    "or the ones before --before, and more: true means older ones precede them: pass the first id as "
    "--before for the previous page. With --after it is the messages right after that id, up to "
    "--before when given, and more: true means newer ones follow: pass the last id as --after for the "
    "next page. --query and --from keep only the messages that contain the text or come from that "
    "sender, and page the same way.",
    cls=PeerCommand,
)
@click.argument("peer")
@click.option("--limit", type=click.IntRange(min=1), default=20, show_default=True, help="Messages per page.")
@click.option(
    "--after", type=click.IntRange(0, TELEGRAM_INT_MAX - 1), help="Start right after this message id."
)
@click.option("--before", type=MESSAGE_ID, help="End right before this message id.")
@click.option("--query", help="Keep the messages whose text contains this, as Telegram's search matches it.")
@click.option("--from", "sender", help="Keep the messages from this bot or user.")
@account_option
def history(
    peer: str,
    limit: int,
    after: int | None,
    before: int | None,
    query: str | None,
    sender: str | None,
    account_name: str | None,
) -> None:
    async def work(client: TelegramClient) -> dict:
        entity, author = await resolve_peer(client, peer), await resolve_if_given(client, sender)
        return await messages.history_page(client, entity, limit, after, before, query, author)

    run_with_client(account_name, work)


@click.command(
    help="Download the file, photo or other media of a message and print where it went. Without "
    "MESSAGE_ID it takes the newest of the last 10 messages that has a file. --out takes an existing "
    "directory, where the file keeps the name Telegram gives it and a taken name gets a number, or a "
    "file path, which is overwritten. By default the file goes to ~/.cache/agentg/downloads, under "
    "$XDG_CACHE_HOME when it is set. A download that takes longer than --timeout fails with "
    "download_timeout and leaves no partial file.",
    cls=PeerCommand,
)
@click.argument("peer")
@click.argument("message_id", type=MESSAGE_ID, required=False)
@click.option("--out", type=click.Path(path_type=Path), help="An existing directory, or a file path.")
@click.option(
    "--timeout",
    default=DOWNLOAD_TIMEOUT,
    show_default=True,
    callback=positive_seconds,
    help="Maximum seconds the download may take.",
)
@account_option
def download(
    peer: str, message_id: int | None, out: Path | None, timeout: float, account_name: str | None
) -> None:
    async def work(client: TelegramClient) -> dict:
        message = await message_with_file(client, await resolve_peer(client, peer), message_id)
        path = await save_file(client, message, out, timeout)
        return {"message_id": message.id, "path": str(path), "media": serialize_media(message)}

    run_with_client(account_name, work, hold_seconds=timeout)


@click.command(
    name="bot-info",
    help="Show a bot's description, commands and menu button, and what it is set up for: whether it "
    "can be added to groups, reads every group message, answers inline queries and has a main Mini App.",
    cls=PeerCommand,
)
@click.argument("peer")
@account_option
def bot_info(peer: str, account_name: str | None) -> None:
    async def work(client: TelegramClient) -> dict:
        return await bots.bot_info(client, await resolve_user(client, peer))

    run_with_client(account_name, work)


@click.command(
    name="mini-app",
    help="Print the link Telegram opens for a Mini App of a bot, with the signed launch data of this "
    "account in it, under web_view. Without APP it is the bot's main Mini App, the one its profile "
    "opens; --menu takes the one behind the menu button; APP is the short name of a named app, as in "
    "t.me/<bot>/<APP>. --start passes the start parameter of a ?startapp= link. Nothing is sent to "
    "the chat. agentg does not run the app: open the link in a browser.",
    cls=PeerCommand,
)
@click.argument("bot")
@click.argument("app_name", metavar="[APP]", required=False)
@click.option("--menu", is_flag=True, help="Open the Mini App of the bot's menu button.")
@click.option("--start", help="Start parameter, as in a t.me/<bot>?startapp=PARAM link.")
@account_option
def mini_app(bot: str, app_name: str | None, menu: bool, start: str | None, account_name: str | None) -> None:
    if menu and (app_name is not None or start is not None):
        raise click.UsageError("--menu takes no APP and no --start.")

    async def work(client: TelegramClient) -> dict:
        entity = await resolve_user(client, bot)
        if menu:
            return await miniapps.menu_app(client, entity)
        if app_name is not None:
            return await miniapps.named_app(client, entity, app_name, start)
        return await miniapps.main_app(client, entity, start)

    run_with_client(account_name, work)

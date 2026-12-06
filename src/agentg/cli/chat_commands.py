import click
from telethon import TelegramClient

from agentg import sandbox
from agentg.cli.options import PeerCommand, account_option
from agentg.cli.running import run_with_client
from agentg.peers import resolve_peer


@click.group(
    help="Groups and channels: create one for a test, invite to it, delete it, and the topics of a "
    "group that has them."
)
def chat() -> None:
    pass


@chat.command(
    name="create",
    help="Create a group or channel owned by the account and print it with its id. A basic group "
    "(--type group) needs at least one --member. --forum gives a supergroup topics.",
)
@click.argument("title")
@click.option(
    "--type", "kind", type=click.Choice(sandbox.CHAT_TYPES), default="supergroup", show_default=True
)
@click.option("--member", "members", multiple=True, help="Bot or user to add. Repeat for several.")
@click.option("--forum", is_flag=True, help="Turn topics on in the supergroup.")
@account_option
def chat_create(
    title: str, kind: str, members: tuple[str, ...], forum: bool, account_name: str | None
) -> None:
    async def work(client: TelegramClient) -> dict:
        users = [await resolve_peer(client, member) for member in members]
        return await sandbox.create_chat(client, title, kind, users, forum)

    run_with_client(account_name, work)


@chat.command(
    name="delete",
    help="Delete a group or channel for everyone, with all its messages. It cannot be undone. Telegram "
    "lets only the owner of the chat do it.",
    cls=PeerCommand,
)
@click.argument("chat_peer", metavar="CHAT")
@account_option
def chat_delete(chat_peer: str, account_name: str | None) -> None:
    async def work(client: TelegramClient) -> dict:
        return await sandbox.delete_chat(client, await resolve_peer(client, chat_peer))

    run_with_client(account_name, work)


@chat.command(
    name="invite",
    help="Create an invite link to a group or channel. With --request the link sends join requests, "
    "which an admin or a bot must approve.",
    cls=PeerCommand,
)
@click.argument("chat_peer", metavar="CHAT")
@click.option("--request", is_flag=True, help="Make the link send join requests.")
@account_option
def chat_invite(chat_peer: str, request: bool, account_name: str | None) -> None:
    async def work(client: TelegramClient) -> dict:
        return await sandbox.invite_link(client, await resolve_peer(client, chat_peer), request)

    run_with_client(account_name, work)


@chat.command(
    name="topic",
    help="Create a topic in a group with topics and print its id, the one send --topic takes. The "
    "account needs the right to manage topics.",
    cls=PeerCommand,
)
@click.argument("chat_peer", metavar="CHAT")
@click.argument("title")
@account_option
def chat_topic(chat_peer: str, title: str, account_name: str | None) -> None:
    async def work(client: TelegramClient) -> dict:
        return await sandbox.create_topic(client, await resolve_peer(client, chat_peer), title)

    run_with_client(account_name, work)


@chat.command(
    name="topics",
    help="List the topics of a group with topics, up to 100, with their ids. The General topic has "
    "the id 1 and is the chat itself: send reaches it without --topic.",
    cls=PeerCommand,
)
@click.argument("chat_peer", metavar="CHAT")
@account_option
def chat_topics(chat_peer: str, account_name: str | None) -> None:
    async def work(client: TelegramClient) -> dict:
        return await sandbox.list_topics(client, await resolve_peer(client, chat_peer))

    run_with_client(account_name, work)

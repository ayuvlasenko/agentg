import asyncio
import json
import math
import os
import re
import shutil
import sys
import time
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from importlib import resources
from pathlib import Path

import click
from telethon import TelegramClient
from telethon.tl import functions, types

from agentg import accounts, content, log, membership, sandbox, scenario
from agentg.accounts import Account
from agentg.actions import STATUS_EXIT_CODES, Waiting, parse_peer, press_button, send_message, wait_for
from agentg.errors import AgentgError, OutcomeFailed, describe_error
from agentg.login import interactive_login, qr_login, send_code, sign_in
from agentg.serialize import (
    json_default,
    serialize_dialog,
    serialize_entity,
    serialize_menu_button,
    serialize_message,
    without_none,
)
from agentg.session import is_authorized, open_client, open_login

NEGATIVE_NUMBER = re.compile(r"-\d+(\.\d+)?")


class PeerCommand(click.Command):
    ignore_unknown_options = True

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        options = {
            name: param
            for param in self.get_params(ctx)
            if isinstance(param, click.Option)
            for name in (*param.opts, *param.secondary_opts)
        }
        position = 0
        while position < len(args) and args[position] != "--":
            token = args[position]
            position += 1
            if len(token) < 2 or not token.startswith("-") or NEGATIVE_NUMBER.fullmatch(token):
                continue
            name = token.partition("=")[0] if token.startswith("--") else token[:2]
            option = options.get(name)
            if option is None:
                raise click.NoSuchOption(name, possibilities=list(options), ctx=ctx)
            if not (option.is_flag or option.count):
                position += option.nargs - (token != name)
        return super().parse_args(ctx, args)


RUN_HELP = """Run a JSON scenario of steps over one connection per account and stop at the
first step that fails. Reads the scenario from SOURCE, or from stdin when SOURCE is -.

\b
Example:
  {
    "peer": "@my_bot",
    "timeout": 15,
    "settle": 1,
    "steps": [
      {"send": "/start", "expect": "Main menu"},
      {"click": "Language", "expect_button": "English"},
      {"click": {"pos": [1, 0]}, "expect": "Main menu"},
      {"join": "https://t.me/+AbCdEf", "watch": "@my_bot", "expect": "Welcome"},
      {"wait": true, "expect": "Report ready", "timeout": 60}
    ]
  }

\b
A step is exactly one of:
  send           the text to send, or an object with "text" or one of
                 "file" (a path, or a list of 2 to 10 paths for an album,
                 with "kind" and "text" as caption), "location"
                 ([latitude, longitude]), "contact" (true), "dice" or
                 "poll" ({"question", "options", "quiz"})
  click          a button label, or an object with one of "text", "pos"
                 ([row, column], zero-based) or "data", plus an optional
                 "message" id, "share_phone" (true) and "location"
  wait           true; collects messages after the last one an earlier
                 step saw in that chat
  join           a chat to join: username, link, invite link or id
  leave          a chat to leave
  block          a bot or user to block
  unblock        a bot or user to unblock
  add_member     a bot or user to add to the step's chat; takes "start"
  remove_member  a bot or user to remove from the step's chat
  promote        a bot or user to make an admin of the step's chat; takes
                 "rights" (a list) and "rank"
  demote         a bot or user whose admin rights to take away
Each step may add "expect" (a substring of a new or edited message text),
"expect_button" (a substring of a button label) or "expect_silence" (true:
nothing may happen within the timeout), and "timeout" and "settle". "peer"
sets the chat a step acts in, "watch" the chat where its reaction is
collected, and "as" the account that acts, by default the one of -a. join,
leave, unblock and the member steps collect a reaction only with an
expectation or "watch", and leave only with "watch"; block takes only "as".
The top-level "peer", "timeout" and "settle" apply to every step.

The output lists every step with its status. A failing step ends the run and
sets the exit code: 4 no reaction, 7 expectation failed, 5 flood wait, or the
error's own code (1 for most) for a step that could not run.
"""

account_option = click.option(
    "--account",
    "-a",
    "account_name",
    envvar="AGENTG_ACCOUNT",
    help="Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.",
)


def positive_seconds(context: click.Context, parameter: click.Parameter, value: float) -> float:
    if not (math.isfinite(value) and value > 0):
        raise click.BadParameter("must be a positive number of seconds.")
    return value


def wait_options(command: Callable) -> Callable:
    expect = click.option(
        "--expect",
        help="Return as soon as a new or edited message text contains this non-empty text; fail otherwise.",
    )
    expect_button = click.option(
        "--expect-button",
        help="Return as soon as a new or edited message has a button whose label contains this "
        "non-empty text; fail otherwise.",
    )
    settle = click.option(
        "--settle",
        default=1.0,
        show_default=True,
        callback=positive_seconds,
        help="Seconds of silence, with the bot not typing, that end the wait.",
    )
    expect_silence = click.option(
        "--expect-silence",
        is_flag=True,
        help="Succeed only if nothing happens within --timeout: no message, edit, deletion or toast.",
    )
    timeout = click.option(
        "--timeout",
        default=15.0,
        show_default=True,
        callback=positive_seconds,
        help="Maximum seconds to wait.",
    )
    return timeout(settle(expect(expect_button(expect_silence(command)))))


watch_option = click.option(
    "--watch",
    help="Collect the reaction in this chat instead of the one acted in, e.g. the bot's private chat "
    "after an action in a group.",
)


def reaction_options(command: Callable) -> Callable:
    return watch_option(wait_options(command))


ON_REQUEST = (
    " It returns at once unless --watch, --expect, --expect-button or --expect-silence asks it to "
    "collect the reaction, the same way send does."
)


def emit(payload: dict) -> None:
    click.echo(json.dumps(payload, ensure_ascii=False, default=json_default))


def fail(payload: dict, exit_code: int) -> None:
    log.note(
        "error", error=payload.get("error"), seconds=payload.get("seconds"), message=payload.get("message")
    )
    click.echo(json.dumps(payload, ensure_ascii=False, default=json_default), err=True)
    sys.exit(exit_code)


def handle(action: Callable[[], dict]) -> None:
    log.reveal()
    try:
        payload = action()
    except OutcomeFailed as outcome:
        emit(outcome.payload)
        sys.exit(outcome.exit_code)
    except Exception as error:
        fail(*describe_error(error))
    emit(payload)


def with_client(account: Account, work: Callable[[TelegramClient], Awaitable[dict]], **options) -> dict:
    async def session() -> dict:
        async with open_client(account, **options) as client:
            return await work(client)

    return asyncio.run(session())


def with_login(
    account: Account,
    requested_app: str | None,
    step: Callable[[TelegramClient, str], Awaitable[dict]],
    **options,
) -> dict:
    async def session() -> dict:
        async with open_login(account, requested_app, **options) as (client, app):
            return await step(client, app)

    return asyncio.run(session())


async def with_clients(
    involved: list[Account],
    work: Callable[[dict[str, TelegramClient]], Awaitable[dict]],
    **options,
) -> dict:
    async with AsyncExitStack() as stack:
        clients = {
            account.name: await stack.enter_async_context(open_client(account, **options))
            for account in involved
        }
        return await work(clients)


def run(
    account_name: str | None,
    work: Callable[[TelegramClient], Awaitable[dict]],
    *,
    hold_seconds: float = 0,
    receive_updates: bool = False,
) -> None:
    def action() -> dict:
        account = accounts.resolve_account(account_name)
        return with_client(account, work, hold_seconds=hold_seconds, receive_updates=receive_updates)

    handle(action)


def waiting_for(
    no_wait: bool,
    timeout: float,
    settle: float,
    expect: str | None,
    expect_button: str | None,
    expect_silence: bool,
    watch: str | None = None,
) -> Waiting | None:
    if not no_wait:
        return checked_waiting(timeout, settle, expect, expect_button, expect_silence)
    if expect is not None or expect_button is not None or expect_silence or watch is not None:
        raise click.UsageError(
            "--no-wait does not take --expect, --expect-button, --expect-silence or --watch."
        )
    return None


def waiting_on_request(
    watch: str | None,
    timeout: float,
    settle: float,
    expect: str | None,
    expect_button: str | None,
    expect_silence: bool,
) -> Waiting | None:
    if watch is None and expect is None and expect_button is None and not expect_silence:
        return None
    return checked_waiting(timeout, settle, expect, expect_button, expect_silence)


def checked_waiting(
    timeout: float, settle: float, expect: str | None, expect_button: str | None, expect_silence: bool
) -> Waiting:
    if expect_silence and (expect is not None or expect_button is not None):
        raise click.UsageError("--expect-silence does not go with --expect or --expect-button.")
    if expect == "" or expect_button == "":
        raise click.UsageError("--expect and --expect-button need a text to look for.")
    return Waiting(timeout, settle, expect, expect_button, expect_silence)


def run_waiting(
    account_name: str | None, work: Callable[[TelegramClient], Awaitable[dict]], waiting: Waiting | None
) -> None:
    hold_seconds = 0 if waiting is None else waiting.timeout
    run(account_name, work, hold_seconds=hold_seconds, receive_updates=waiting is not None)


async def resolve(client: TelegramClient, peer: str | None):
    return None if peer is None else await client.get_input_entity(parse_peer(peer))


def message_content(
    text: str | None,
    file_paths: tuple[str, ...],
    kind: str | None,
    location: tuple[float, float] | None,
    contact: bool,
    dice: str | None,
    poll: str | None,
    options: tuple[str, ...],
    quiz: int | None,
) -> dict:
    if poll is None and (options or quiz is not None):
        raise click.UsageError("--option and --quiz go with --poll.")
    message = without_none(
        {
            "text": text,
            "file": file_paths[0] if len(file_paths) == 1 else list(file_paths) or None,
            "kind": kind,
            "location": None if location is None else list(location),
            "contact": contact or None,
            "dice": dice,
        }
    )
    if poll is not None:
        message["poll"] = without_none({"question": poll, "options": list(options), "quiz": quiz})
    issue = content.problem(message)
    if issue is not None:
        raise click.UsageError(f"Cannot send: {issue}.")
    return message


def checked(payload: dict) -> dict:
    status = payload.get("status", "ok")
    if status != "ok":
        raise OutcomeFailed(payload, STATUS_EXIT_CODES[status])
    return payload


@click.group(help="Telegram user client for AI agents that test Telegram bots. Prints JSON.")
@click.version_option(package_name="agentg")
def cli() -> None:
    pass


@cli.group(
    help="Telegram apps from https://my.telegram.org, stored under local names. "
    "Each account connects through the app it logged in through."
)
def app() -> None:
    pass


@app.command(
    name="add",
    help="Store the api_id and api_hash of a Telegram app under a name. The first app becomes the "
    "default one, which new accounts log in through.",
)
@click.argument("name")
@click.option("--api-id", type=click.IntRange(1, 2**31 - 1), required=True)
@click.option("--api-hash", required=True)
def app_add(name: str, api_id: int, api_hash: str) -> None:
    handle(lambda: accounts.add_app(name, api_id, api_hash))


@app.command(
    name="list", help="List the apps with their api_id and the accounts that use each, without the api_hash."
)
def app_list() -> None:
    handle(lambda: {"apps": accounts.list_apps()})


@app.command(
    name="default",
    help="Make an app the default one for new accounts. Accounts that logged in before keep their app.",
)
@click.argument("name")
def app_default(name: str) -> None:
    def action() -> dict:
        accounts.set_default_app(name)
        return {"default_app": name}

    handle(action)


@app.command(name="remove", help="Forget an app. Refused while an account uses it.")
@click.argument("name")
def app_remove(name: str) -> None:
    def action() -> dict:
        accounts.remove_app(name)
        return {"removed": name}

    handle(action)


@cli.command(
    help=(
        "Log an account in. On a terminal it prompts for the phone, the code and the password. "
        "Without a terminal it runs in steps: --phone sends the code, --code signs in, "
        "--password-stdin reads the two-step verification password from stdin. "
        "--qr logs in by a QR code scanned in Telegram instead of a code. "
        "A new account logs in through the default app, or the one --app names, and keeps that app "
        "for every later command."
    )
)
@click.argument("name")
@click.option("--phone", help="Phone number in international format, e.g. +12025550123.")
@click.option("--code", help="Login code that Telegram sent.")
@click.option(
    "--password-stdin",
    is_flag=True,
    help="Read the two-step verification password from stdin. An empty one fails with empty_password.",
)
@click.option("--qr", is_flag=True, help="Show a QR code to scan in Telegram instead of using a login code.")
@click.option(
    "--app",
    "requested_app",
    help="App for a new account. An account that agentg already knows, as account list shows, keeps its "
    "own and refuses another.",
)
def login(
    name: str, phone: str | None, code: str | None, password_stdin: bool, qr: bool, requested_app: str | None
) -> None:
    if qr and (phone or code):
        raise click.UsageError("--qr does not take --phone or --code.")

    def action() -> dict:
        account = accounts.account_named(name)
        password = sys.stdin.read().rstrip("\n") if password_stdin else None
        if password == "":
            raise AgentgError("empty_password", "The password read from stdin is empty.")
        if not (qr or code or password or phone or sys.stdin.isatty()):
            raise AgentgError("phone_required", "Pass --phone to send the login code.")

        accounts.login_app(account, requested_app)
        if qr:
            return with_login(
                account,
                requested_app,
                lambda client, app: qr_login(client, account, app, password),
                reset_if_unauthorized=True,
                receive_updates=True,
            )

        if code or password:
            return with_login(
                account, requested_app, lambda client, app: sign_in(client, account, app, code, password)
            )

        if sys.stdin.isatty():
            return with_login(
                account,
                requested_app,
                lambda client, app: interactive_login(client, account, app, phone),
                reset_if_unauthorized=True,
            )

        return with_login(
            account,
            requested_app,
            lambda client, app: send_code(client, account, app, phone),
            reset_if_unauthorized=True,
        )

    handle(action)


@cli.group(help="Manage logged-in accounts.")
def account() -> None:
    pass


@account.command(name="list", help="List accounts without contacting Telegram.")
def account_list() -> None:
    handle(lambda: {"accounts": accounts.list_accounts()})


@account.command(name="default", help="Make an account the default one.")
@click.argument("name")
def account_default(name: str) -> None:
    def action() -> dict:
        accounts.set_default(name)
        return {"default_account": name}

    handle(action)


@account.command(
    name="remove",
    help="Log the account out on Telegram's side and delete its local files. A session copied "
    "from another machine is only deleted locally.",
)
@click.argument("name")
def account_remove(name: str) -> None:
    async def log_out(client: TelegramClient) -> dict:
        if not await is_authorized(client):
            return {"logged_out": False}
        if not await client.log_out():
            raise AgentgError(
                "logout_failed",
                "Telegram did not confirm the log out. The session is kept, so the removal can be retried.",
            )
        return {"logged_out": True}

    def action() -> dict:
        account = accounts.resolve_account(name)
        with accounts.locked(account):
            logged_out = False
            if account.session_file.exists() and accounts.session_origin(account) is None:
                logged_out = with_client(account, log_out, require_auth=False, take_lock=False)["logged_out"]
            accounts.forget_account(account)
        return {"removed": name, "logged_out": logged_out}

    handle(action)


@cli.command(help="Show the Telegram user of the account.")
@account_option
def whoami(account_name: str | None) -> None:
    async def work(client: TelegramClient) -> dict:
        return {"user": serialize_entity(await client.get_me())}

    run(account_name, work)


@cli.command(
    help="Send a message and collect the reaction until the chat settles. TEXT is the message, or the "
    "caption of --file. Instead of a text, send a file, an album of files, a location, the account's own "
    "contact, a dice or a poll. A TEXT that starts with a dash goes after --, as in "
    "send @my_bot -- '-1 point'.",
    cls=PeerCommand,
)
@click.argument("peer")
@click.argument("text", required=False)
@click.option(
    "--file",
    "file_paths",
    multiple=True,
    type=click.Path(exists=True, dir_okay=False),
    help="File to send. An image goes as a photo, a video as a video, audio as audio and anything else "
    "as a document, unless --kind says otherwise. Repeat it for an album of 2 to 10 files, with the "
    "caption on the first.",
)
@click.option(
    "--kind",
    type=click.Choice(content.KINDS),
    help="Send --file as a document, a voice message, a round video note or a sticker. An album takes "
    "only document.",
)
@click.option("--location", type=(float, float), help="Send a location: latitude and longitude.")
@click.option("--contact", is_flag=True, help="Send the account's own contact, with its phone number.")
@click.option("--dice", help="Send an animated dice: 🎲, 🎯, 🏀, ⚽, 🎳 or 🎰.")
@click.option("--poll", help="Send a poll with this question.")
@click.option("--option", "options", multiple=True, help="Poll option. Repeat for each.")
@click.option("--quiz", type=int, help="Make the poll a quiz whose correct option has this zero-based index.")
@click.option("--reply-to", type=int, help="Message id to reply to.")
@click.option("--no-wait", is_flag=True, help="Return right after sending.")
@reaction_options
@account_option
def send(
    peer: str,
    text: str | None,
    file_paths: tuple[str, ...],
    kind: str | None,
    location: tuple[float, float] | None,
    contact: bool,
    dice: str | None,
    poll: str | None,
    options: tuple[str, ...],
    quiz: int | None,
    reply_to: int | None,
    no_wait: bool,
    watch: str | None,
    timeout: float,
    settle: float,
    expect: str | None,
    expect_button: str | None,
    expect_silence: bool,
    account_name: str | None,
) -> None:
    log.reveal(text)
    message = message_content(text, file_paths, kind, location, contact, dice, poll, options, quiz)
    waiting = waiting_for(no_wait, timeout, settle, expect, expect_button, expect_silence, watch)

    async def work(client: TelegramClient) -> dict:
        entity = await client.get_input_entity(parse_peer(peer))
        watched = await resolve(client, watch)
        return checked(await send_message(client, entity, message, waiting, reply_to=reply_to, watch=watched))

    run_waiting(account_name, work, waiting)


@cli.command(
    help="Collect the messages after a message id, those already in the chat and those that arrive, "
    "and their edits. Changes to messages at or below the id are not reported. When the timeout cuts "
    "a long backlog short, last_id stops at the last message read.",
    cls=PeerCommand,
)
@click.argument("peer")
@click.option("--after", type=int, required=True, help="Collect messages with a greater id.")
@wait_options
@account_option
def wait(
    peer: str,
    after: int,
    timeout: float,
    settle: float,
    expect: str | None,
    expect_button: str | None,
    expect_silence: bool,
    account_name: str | None,
) -> None:
    log.reveal()
    waiting = checked_waiting(timeout, settle, expect, expect_button, expect_silence)

    async def work(client: TelegramClient) -> dict:
        entity = await client.get_input_entity(parse_peer(peer))
        return checked(await wait_for(client, entity, after, waiting))

    run_waiting(account_name, work, waiting)


@cli.command(
    name="click",
    cls=PeerCommand,
    help="Press a button and collect the reaction. Select the button with exactly one of --text, "
    "--pos or --data. Without MESSAGE_ID it takes the newest of the last 10 messages that has "
    "a matching button. For a callback button the output's callback.answered tells whether the "
    "bot answered the press within 3 seconds, or within --timeout with --expect-silence; false "
    "means the button keeps spinning in the Telegram app, usually a missing answerCallbackQuery "
    "in the bot.",
)
@click.argument("peer")
@click.argument("message_id", type=int, required=False)
@click.option("--text", help="Exact button text.")
@click.option("--pos", type=(int, int), help="Zero-based row and column, e.g. --pos 0 1.")
@click.option("--data", help="Callback data of an inline button.")
@click.option(
    "--share-phone", is_flag=True, help="Allow a button that sends the account's phone number to the bot."
)
@click.option("--location", type=(float, float), help="Latitude and longitude for a location button.")
@click.option("--no-wait", is_flag=True, help="Return right after the click.")
@reaction_options
@account_option
def click_button(
    peer: str,
    message_id: int | None,
    text: str | None,
    pos: tuple[int, int] | None,
    data: str | None,
    share_phone: bool,
    location: tuple[float, float] | None,
    no_wait: bool,
    watch: str | None,
    timeout: float,
    settle: float,
    expect: str | None,
    expect_button: str | None,
    expect_silence: bool,
    account_name: str | None,
) -> None:
    log.reveal()
    if sum(selector is not None for selector in (text, pos, data)) != 1:
        raise click.UsageError("Pass exactly one of --text, --pos, --data.")
    waiting = waiting_for(no_wait, timeout, settle, expect, expect_button, expect_silence, watch)

    async def work(client: TelegramClient) -> dict:
        entity = await client.get_input_entity(parse_peer(peer))
        payload = await press_button(
            client,
            entity,
            message_id,
            waiting,
            text=text,
            position=pos,
            data=data,
            watch=await resolve(client, watch),
            share_phone=share_phone,
            location=location,
        )
        return checked(payload)

    run_waiting(account_name, work, waiting)


@cli.command(
    help="Join a public group or channel by its username, t.me link or id, or a private one by its "
    'invite link (t.me/+...). The output names the chat with its id under "chat". When the chat '
    'approves new members, Telegram sends a join request instead and "membership" is "requested". '
    "The reaction is collected in the joined chat, or in --watch, which a join request needs." + ON_REQUEST,
    cls=PeerCommand,
)
@click.argument("chat")
@reaction_options
@account_option
def join(
    chat: str,
    watch: str | None,
    timeout: float,
    settle: float,
    expect: str | None,
    expect_button: str | None,
    expect_silence: bool,
    account_name: str | None,
) -> None:
    log.reveal()
    waiting = waiting_on_request(watch, timeout, settle, expect, expect_button, expect_silence)

    async def work(client: TelegramClient) -> dict:
        return checked(await membership.join_chat(client, chat, waiting, await resolve(client, watch)))

    run_waiting(account_name, work, waiting)


@cli.command(
    help="Leave a group or channel. The account may lose sight of the chat, so a reaction is collected "
    "only in the chat given by --watch, such as the bot's private chat." + ON_REQUEST,
    cls=PeerCommand,
)
@click.argument("chat")
@reaction_options
@account_option
def leave(
    chat: str,
    watch: str | None,
    timeout: float,
    settle: float,
    expect: str | None,
    expect_button: str | None,
    expect_silence: bool,
    account_name: str | None,
) -> None:
    log.reveal()
    if watch is None and (expect is not None or expect_button is not None or expect_silence):
        raise click.UsageError("leave collects a reaction only in the chat given by --watch.")
    waiting = waiting_on_request(watch, timeout, settle, expect, expect_button, expect_silence)

    async def work(client: TelegramClient) -> dict:
        entity = await client.get_input_entity(parse_peer(chat))
        return checked(await membership.leave_chat(client, entity, waiting, await resolve(client, watch)))

    run_waiting(account_name, work, waiting)


@cli.command(
    name="block",
    help="Block a bot or user, as Stop bot in the Telegram app does. The bot gets a my_chat_member "
    "update with the status kicked and can no longer message the account.",
    cls=PeerCommand,
)
@click.argument("peer")
@account_option
def block_peer(peer: str, account_name: str | None) -> None:
    async def work(client: TelegramClient) -> dict:
        return await membership.block(client, await client.get_input_entity(parse_peer(peer)))

    run(account_name, work)


@cli.command(
    name="unblock",
    help="Unblock a bot or user. The bot gets a my_chat_member update with the status member. The "
    "Telegram app's Restart button sends /start after that; do it with send. The reaction is "
    "collected in the private chat with the bot, or in --watch." + ON_REQUEST,
    cls=PeerCommand,
)
@click.argument("peer")
@reaction_options
@account_option
def unblock_peer(
    peer: str,
    watch: str | None,
    timeout: float,
    settle: float,
    expect: str | None,
    expect_button: str | None,
    expect_silence: bool,
    account_name: str | None,
) -> None:
    log.reveal()
    waiting = waiting_on_request(watch, timeout, settle, expect, expect_button, expect_silence)

    async def work(client: TelegramClient) -> dict:
        entity = await client.get_input_entity(parse_peer(peer))
        return checked(await membership.unblock(client, entity, waiting, await resolve(client, watch)))

    run_waiting(account_name, work, waiting)


@cli.command(
    name="add-member",
    help="Add a bot or user to a group; the account must be allowed to add members. --start PARAM "
    "then starts the bot in the group with that parameter, as a t.me/<bot>?startgroup=PARAM link "
    "does. A channel takes a bot only as an admin: use promote. The reaction is collected in the "
    "group, or in --watch." + ON_REQUEST,
    cls=PeerCommand,
)
@click.argument("chat")
@click.argument("user")
@click.option(
    "--start", help="Start parameter for the bot, as in a startgroup link: up to 64 letters, digits, _ or -."
)
@reaction_options
@account_option
def add_member(
    chat: str,
    user: str,
    start: str | None,
    watch: str | None,
    timeout: float,
    settle: float,
    expect: str | None,
    expect_button: str | None,
    expect_silence: bool,
    account_name: str | None,
) -> None:
    log.reveal()
    waiting = waiting_on_request(watch, timeout, settle, expect, expect_button, expect_silence)

    async def work(client: TelegramClient) -> dict:
        group, member = await resolve(client, chat), await resolve(client, user)
        payload = await membership.add_member(
            client, group, member, waiting, await resolve(client, watch), start=start
        )
        return checked(payload)

    run_waiting(account_name, work, waiting)


@cli.command(
    name="remove-member",
    help="Remove a bot or user from a group or channel. In a supergroup or channel it bans and unbans "
    "at once and keeps the restrictions the user had; run it again to finish a removal that was cut off. "
    "The reaction is collected in the group, or in --watch." + ON_REQUEST,
    cls=PeerCommand,
)
@click.argument("chat")
@click.argument("user")
@reaction_options
@account_option
def remove_member(
    chat: str,
    user: str,
    watch: str | None,
    timeout: float,
    settle: float,
    expect: str | None,
    expect_button: str | None,
    expect_silence: bool,
    account_name: str | None,
) -> None:
    log.reveal()
    waiting = waiting_on_request(watch, timeout, settle, expect, expect_button, expect_silence)

    async def work(client: TelegramClient) -> dict:
        group, member = await resolve(client, chat), await resolve(client, user)
        return checked(
            await membership.remove_member(client, group, member, waiting, await resolve(client, watch))
        )

    run_waiting(account_name, work, waiting)


@cli.command(
    help="Make a bot or user an admin of a group or channel. Rights carry the Bot API names without "
    "can_. Without --right it grants change_info, delete_messages, restrict_members, invite_users, "
    "pin_messages, manage_video_chats and manage_chat in a group; in a channel post_messages and "
    "edit_messages replace restrict_members and pin_messages. A basic group has no separate rights. "
    "The reaction is collected in the group, or in --watch." + ON_REQUEST,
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
    watch: str | None,
    timeout: float,
    settle: float,
    expect: str | None,
    expect_button: str | None,
    expect_silence: bool,
    account_name: str | None,
) -> None:
    log.reveal()
    waiting = waiting_on_request(watch, timeout, settle, expect, expect_button, expect_silence)

    async def work(client: TelegramClient) -> dict:
        group, member = await resolve(client, chat), await resolve(client, user)
        payload = await membership.promote(
            client, group, member, waiting, await resolve(client, watch), rights=list(rights), rank=rank
        )
        return checked(payload)

    run_waiting(account_name, work, waiting)


@cli.command(
    help="Take the admin rights of a bot or user away. The reaction is collected in the group, or in "
    "--watch." + ON_REQUEST,
    cls=PeerCommand,
)
@click.argument("chat")
@click.argument("user")
@reaction_options
@account_option
def demote(
    chat: str,
    user: str,
    watch: str | None,
    timeout: float,
    settle: float,
    expect: str | None,
    expect_button: str | None,
    expect_silence: bool,
    account_name: str | None,
) -> None:
    log.reveal()
    waiting = waiting_on_request(watch, timeout, settle, expect, expect_button, expect_silence)

    async def work(client: TelegramClient) -> dict:
        group, member = await resolve(client, chat), await resolve(client, user)
        return checked(await membership.demote(client, group, member, waiting, await resolve(client, watch)))

    run_waiting(account_name, work, waiting)


@cli.command(
    name="run",
    help=RUN_HELP,
)
@click.argument("source")
@account_option
def run_scenario(source: str, account_name: str | None) -> None:
    def action() -> dict:
        loaded = scenario.load_scenario(source)
        default = None
        if None in scenario.account_names(loaded, None):
            default = accounts.resolve_account(account_name).name
        involved = [
            accounts.resolve_account(name) for name in sorted(scenario.account_names(loaded, default))
        ]
        payload = asyncio.run(
            with_clients(
                involved,
                lambda clients: scenario.run_scenario(clients, loaded, default),
                hold_seconds=scenario.hold_seconds(loaded),
                receive_updates=True,
            )
        )
        if payload["status"] != "ok":
            failed = payload["steps"][-1]
            raise OutcomeFailed(payload, failed.get("exit_code") or STATUS_EXIT_CODES[failed["status"]])
        return payload

    handle(action)


@cli.command(
    help="List the account's chats with their ids, newest first. A new session knows numeric ids "
    "of private groups only after this."
)
@click.option("--limit", type=click.IntRange(min=1), default=30, show_default=True)
@account_option
def chats(limit: int, account_name: str | None) -> None:
    async def work(client: TelegramClient) -> dict:
        return {"chats": [serialize_dialog(dialog) for dialog in await client.get_dialogs(limit=limit)]}

    run(account_name, work)


@cli.command(
    help="Show a page of a chat's messages, oldest first. Without --after it is the newest messages, "
    "or the ones before --before, and more: true means older ones precede them: pass the first id as "
    "--before for the previous page. With --after it is the messages right after that id, up to "
    "--before when given, and more: true means newer ones follow: pass the last id as --after for the "
    "next page.",
    cls=PeerCommand,
)
@click.argument("peer")
@click.option("--limit", type=click.IntRange(min=1), default=20, show_default=True, help="Messages per page.")
@click.option("--after", type=click.IntRange(min=0), help="Start right after this message id.")
@click.option("--before", type=click.IntRange(min=1), help="End right before this message id.")
@account_option
def history(peer: str, limit: int, after: int | None, before: int | None, account_name: str | None) -> None:
    async def work(client: TelegramClient) -> dict:
        entity = await client.get_input_entity(parse_peer(peer))
        if after is None:
            newest_first = await client.get_messages(entity, limit=limit + 1, offset_id=before or 0)
            page = list(reversed(newest_first[:limit]))
            more = len(newest_first) > limit
        else:
            oldest_first = await client.get_messages(
                entity, limit=limit + 1, min_id=after, max_id=before or 0, reverse=True
            )
            page = list(oldest_first[:limit])
            more = len(oldest_first) > limit
        return {"messages": [serialize_message(message) for message in page], "more": more}

    run(account_name, work)


@cli.command(
    name="bot-info",
    help="Show a bot's description, commands and menu button.",
    cls=PeerCommand,
)
@click.argument("peer")
@account_option
def bot_info(peer: str, account_name: str | None) -> None:
    async def work(client: TelegramClient) -> dict:
        entity = await client.get_input_entity(parse_peer(peer))
        if not isinstance(entity, types.InputPeerUser):
            raise AgentgError("not_a_user", f"{peer} is a group or a channel, not a bot")
        full = await client(functions.users.GetFullUserRequest(entity))
        user = next(user for user in full.users if user.id == full.full_user.id)
        payload = {"user": serialize_entity(user), "about": full.full_user.about}

        info = full.full_user.bot_info
        if info is not None:
            payload["description"] = info.description
            payload["commands"] = [
                {"command": command.command, "description": command.description}
                for command in info.commands or []
            ]
            payload["menu_button"] = serialize_menu_button(info.menu_button)
        return payload

    run(account_name, work)


@cli.group(help="Test chats that the account owns: create them, invite to them, delete them.")
def chat() -> None:
    pass


@chat.command(
    name="create",
    help="Create a group or channel owned by the account and print it with its id. A basic group "
    "(--type group) needs at least one --member. Only chats made here can be deleted with chat delete.",
)
@click.argument("title")
@click.option(
    "--type", "kind", type=click.Choice(sandbox.CHAT_TYPES), default="supergroup", show_default=True
)
@click.option("--member", "members", multiple=True, help="Bot or user to add. Repeat for several.")
@account_option
def chat_create(title: str, kind: str, members: tuple[str, ...], account_name: str | None) -> None:
    def action() -> dict:
        account = accounts.resolve_account(account_name)

        async def work(client: TelegramClient) -> dict:
            users = [await resolve(client, member) for member in members]
            return await sandbox.create_chat(client, account, title, kind, users)

        return with_client(account, work)

    handle(action)


@chat.command(
    name="delete",
    help="Delete a group or channel for everyone. Only chats the account created with chat create.",
    cls=PeerCommand,
)
@click.argument("chat_peer", metavar="CHAT")
@account_option
def chat_delete(chat_peer: str, account_name: str | None) -> None:
    def action() -> dict:
        account = accounts.resolve_account(account_name)

        async def work(client: TelegramClient) -> dict:
            return await sandbox.delete_chat(client, account, await resolve(client, chat_peer))

        return with_client(account, work)

    handle(action)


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
        return await sandbox.invite_link(client, await resolve(client, chat_peer), request)

    run(account_name, work)


@cli.group(help="The agent skill that teaches AI agents to use agentg.")
def skill() -> None:
    pass


@skill.command(
    name="install",
    help="Copy the skill bundled with this agentg version into <skills-dir>/agentg. "
    "Run it again after updating agentg.",
)
@click.option(
    "--skills-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=Path.home() / ".claude" / "skills",
    show_default=True,
)
def skill_install(skills_dir: Path) -> None:
    def action() -> dict:
        target = skills_dir / "agentg"
        with resources.as_file(resources.files("agentg") / "skill") as source:
            shutil.copytree(source, target, dirs_exist_ok=True)
        return {"installed": str(target)}

    handle(action)


def main() -> None:
    os.umask(0o077)
    log.setup(sys.argv[1:])
    log.note("start")
    started = time.monotonic()
    exit_code = 1
    try:
        cli()
        exit_code = 0
    except SystemExit as exit:
        exit_code = exit.code if isinstance(exit.code, int) else int(exit.code is not None)
        raise
    finally:
        log.note("end", exit=exit_code, took=time.monotonic() - started)

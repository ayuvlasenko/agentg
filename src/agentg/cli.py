import asyncio
import json
import math
import os
import re
import shutil
import sys
import time
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack, suppress
from importlib import resources
from pathlib import Path

import click
from telethon import TelegramClient, errors
from telethon.tl import types

from agentg import (
    accounts,
    apps,
    bots,
    content,
    locks,
    log,
    membership,
    messages,
    miniapps,
    sandbox,
    scenario,
)
from agentg.accounts import Account
from agentg.actions import (
    DEFAULT_SETTLE,
    DEFAULT_TIMEOUT,
    STATUS_EXIT_CODES,
    Waiting,
    inline_results,
    press_button,
    send_inline_result,
    send_message,
    wait_for,
)
from agentg.dialogs import Position, dialog_page, parse_cursor, resolve_peer
from agentg.downloads import DOWNLOAD_TIMEOUT, message_with_file, save_file
from agentg.errors import AgentgError, OutcomeFailed, describe_error
from agentg.login import ask, interactive_login, qr_login, send_code, sign_in
from agentg.serialize import (
    json_default,
    serialize_entity,
    serialize_media,
    without_none,
)
from agentg.session import is_authorized, open_client, open_login, session_origin
from agentg.watch import CLOSING_LOOK_SECONDS

NEGATIVE_NUMBER = re.compile(r"-\d+(\.\d+)?")
HOMEBREW_SKILL = Path("share", "agentg", "skill")
API_ID = click.IntRange(1, 2**31 - 1)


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
                 "poll" ({"question", "options", "quiz"}); the step takes
                 "reply_to" (a message) or "topic" (a topic id)
  click          a button label, or an object with one of "text", "pos"
                 ([row, column], zero-based) or "data", plus an optional
                 "message", "share_phone" (true), "location", "choose" (a
                 list of peers for a button that asks for one) and
                 "web_data" (the data a keyboard Mini App returns)
  vote           the zero-based index of a poll option, a list of them,
                 or an object with "options" and "message"
  react          an emoji, or an object with "emoji" and "message"
  edit           an object with "message" and the new "text"
  forward        an object with "from" (the chat the messages are in) and
                 "message" (a message, or a list of them)
  delete         a message, or a list of them
  inline         an object with "bot", "pick" (the zero-based index of the
                 result to send into the step's chat) and an optional
                 "query"
  wait           true; collects messages after the last one an earlier
                 step saw in that chat, or after what was in it before
                 the first step that acted there, and the edits and
                 deletions of the messages earlier steps reported there
  join           a chat to join: username, link, invite link or id
  leave          a chat to leave
  block          a bot or user to block
  unblock        a bot or user to unblock
  add_member     a bot or user to add to the step's chat; takes "start"
  remove_member  a bot or user to remove from the step's chat, a basic
                 group
  ban            a bot or user to ban in the step's chat, a supergroup or
                 a channel
  unban          a bot or user whose ban in the step's chat to lift
  promote        a bot or user to make an admin of the step's chat; takes
                 "rights" (a list) and "rank"
  demote         a bot or user whose admin rights to take away
  member         a bot or user whose membership in the step's chat to
                 show; "expect_status" fails the step unless the status
                 is that one: creator, admin, member, restricted, banned,
                 left or not_member
  download       true for the newest message with a file in the step's
                 chat, or a message; takes "out" (a directory or a
                 file path, relative to the scenario file) and "timeout"
                 (DOWNLOAD_SECONDS by default)
  pause          the seconds to wait before the next step; it acts as no
                 account and collects nothing: a step that acts after it
                 takes what reached the chat meanwhile for what was there
                 before, and a wait after it still collects that
A message is its id, or {"step": N} for the message that step N sent or
edited, counting the steps from 1. A step of another account can be named
this way only in a supergroup or a channel, where every account sees the
same ids. A step can name only a message sent to the chat it acts in;
"forward" looks for it in its "from" chat.
Each step may add "expect" (a substring of a new or edited message's text,
of what its media says or of a pressed button's toast), "expect_button" (a
substring of a button label) or "expect_silence" (true: nothing may happen
within the timeout),
and "timeout" and "settle". "peer" sets the chat a step acts in, "watch"
the chat where its reaction is collected, and "as" the account that acts,
by default the one of -a. join, leave, unblock, add_member,
remove_member, ban, unban, promote and demote collect a reaction only with
an expectation or "watch", and leave only with "watch"; block takes only
"as"; member, download and delete collect none; pause takes no other key.
The top-level "peer", "timeout" and "settle" apply to every step, but the
timeout of a download is its own.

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


def start_parameter(context: click.Context, parameter: click.Parameter, value: str | None) -> str | None:
    if value is not None and not membership.START_PARAM.fullmatch(value):
        raise click.BadParameter("must be 1 to 64 letters, digits, _ or -.")
    return value


def wait_options(command: Callable) -> Callable:
    expect = click.option(
        "--expect",
        help="Return as soon as a new or edited message contains this non-empty text, in its text or in "
        "what its media says, such as a poll question or a file name, or the toast of a pressed button "
        "or the emoji of a reaction put while it waits does; fail otherwise.",
    )
    expect_button = click.option(
        "--expect-button",
        help="Return as soon as a new or edited message has a button whose label contains this "
        "non-empty text; fail otherwise.",
    )
    settle = click.option(
        "--settle",
        default=DEFAULT_SETTLE,
        show_default=True,
        callback=positive_seconds,
        help="Seconds of silence, with the bot not typing, that end the wait.",
    )
    expect_silence = click.option(
        "--expect-silence",
        is_flag=True,
        help="Succeed only if nothing happens within --timeout: no message, edit, deletion, reaction or "
        "toast. Fails with history_not_read when the chat could not be read to check it. Does not go "
        "with --expect or --expect-button.",
    )
    timeout = click.option(
        "--timeout",
        default=DEFAULT_TIMEOUT,
        show_default=True,
        callback=positive_seconds,
        help="Maximum seconds to wait. A last read of the chat follows it and takes up to "
        f"{CLOSING_LOOK_SECONDS:g} more when Telegram is slow.",
    )
    return timeout(settle(expect(expect_button(expect_silence(command)))))


watch_option = click.option(
    "--watch",
    help="Collect the reaction in this chat instead of the one acted in, e.g. the bot's private chat "
    "after an action in a group.",
)


def reaction_options(command: Callable) -> Callable:
    return watch_option(wait_options(command))


NO_WAIT_ALONE = " Does not go with --watch or an expectation."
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
    *,
    hold_seconds: float,
    **options,
) -> dict:
    with locks.locked(*involved, hold_seconds=hold_seconds):
        async with AsyncExitStack() as stack:
            clients = {
                account.name: await stack.enter_async_context(
                    open_client(account, take_lock=False, **options)
                )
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
    return None if peer is None else await resolve_peer(client, peer)


async def resolve_user(client: TelegramClient, peer: str):
    entity = await resolve_peer(client, peer)
    if not isinstance(entity, types.InputPeerUser):
        raise AgentgError("not_a_user", f"{peer} is a group or a channel, not a bot")
    return entity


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
    "default one, which new accounts log in through. On a terminal it prompts for the ones not passed, "
    "the api_hash without echo, which keeps it out of the shell history. Without a terminal both "
    "options are required.",
)
@click.argument("name")
@click.option("--api-id", type=API_ID)
@click.option("--api-hash")
def app_add(name: str, api_id: int | None, api_hash: str | None) -> None:
    if not sys.stdin.isatty():
        for value, option in ((api_id, "--api-id"), (api_hash, "--api-hash")):
            if value is None:
                raise click.UsageError(f"Missing option '{option}'.")

    def action() -> dict:
        apps.check_new_app_name(name)
        return apps.add_app(
            name,
            ask("api_id", value_type=API_ID) if api_id is None else api_id,
            ask("api_hash", hide_input=True) if api_hash is None else api_hash,
        )

    handle(action)


@app.command(
    name="list", help="List the apps with their api_id and the accounts that use each, without the api_hash."
)
def app_list() -> None:
    handle(lambda: {"apps": apps.list_apps()})


@app.command(
    name="default",
    help="Make an app the default one for new accounts. Accounts that logged in before keep their app.",
)
@click.argument("name")
def app_default(name: str) -> None:
    def action() -> dict:
        apps.set_default_app(name)
        return {"default_app": name}

    handle(action)


@app.command(name="remove", help="Forget an app. Refused while an account uses it.")
@click.argument("name")
def app_remove(name: str) -> None:
    def action() -> dict:
        apps.remove_app(name)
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


@account.command(
    name="list",
    help="List accounts without contacting Telegram. skill_outdated names the folders where skill "
    "install put a copy of the agent skill that is no longer the one this agentg comes with.",
)
def account_list() -> None:
    def action() -> dict:
        outdated = outdated_skills()
        return {"accounts": accounts.list_accounts()} | ({"skill_outdated": outdated} if outdated else {})

    handle(action)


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
    "from another machine, or one Telegram does not recognize, is only deleted locally.",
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
        with locks.locked(account):
            logged_out = False
            if account.session_file.exists() and session_origin(account) is None:
                with suppress(errors.AuthKeyNotFound):
                    logged_out = with_client(account, log_out, require_auth=False, take_lock=False)[
                        "logged_out"
                    ]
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
@click.option(
    "--topic",
    type=click.IntRange(min=2),
    help="Send into this topic of a group with topics, by its id. Does not go with --reply-to.",
)
@click.option("--no-wait", is_flag=True, help="Return right after sending." + NO_WAIT_ALONE)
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
    topic: int | None,
    no_wait: bool,
    watch: str | None,
    timeout: float,
    settle: float,
    expect: str | None,
    expect_button: str | None,
    expect_silence: bool,
    account_name: str | None,
) -> None:
    if reply_to is not None and topic is not None:
        raise click.UsageError("--topic does not go with --reply-to: a reply lands where its message is.")
    message = message_content(text, file_paths, kind, location, contact, dice, poll, options, quiz)
    waiting = waiting_for(no_wait, timeout, settle, expect, expect_button, expect_silence, watch)

    async def work(client: TelegramClient) -> dict:
        entity = await resolve_peer(client, peer)
        watched = await resolve(client, watch)
        payload = await send_message(
            client, entity, message, waiting, reply_to=reply_to or topic, watch=watched
        )
        return checked(payload)

    run_waiting(account_name, work, waiting)


@cli.command(
    help="Ask an inline bot in a chat, as typing @bot query there does, and list its results. more: "
    "true means further results follow: pass next as --after for the next page. --pick N sends result "
    "N of the page into the chat and collects the reaction the way send does; the sent message names "
    "the bot under via_bot_id. A QUERY that starts with a dash goes after --.",
    cls=PeerCommand,
)
@click.argument("peer")
@click.argument("bot")
@click.argument("query", default="")
@click.option("--pick", type=click.IntRange(min=0), help="Zero-based index of the result to send.")
@click.option("--after", help="The next value of the previous page.")
@click.option("--no-wait", is_flag=True, help="Return right after sending the picked result." + NO_WAIT_ALONE)
@reaction_options
@account_option
def inline(
    peer: str,
    bot: str,
    query: str,
    pick: int | None,
    after: str | None,
    no_wait: bool,
    watch: str | None,
    timeout: float,
    settle: float,
    expect: str | None,
    expect_button: str | None,
    expect_silence: bool,
    account_name: str | None,
) -> None:
    asks_reaction = expect is not None or expect_button is not None or expect_silence or watch is not None
    if pick is None and (no_wait or asks_reaction):
        raise click.UsageError(
            "--no-wait, --watch, --expect, --expect-button and --expect-silence go with --pick."
        )
    sending = pick is not None
    waiting = (
        waiting_for(no_wait, timeout, settle, expect, expect_button, expect_silence, watch)
        if sending
        else None
    )

    async def work(client: TelegramClient) -> dict:
        chat, inline_bot = await resolve_peer(client, peer), await resolve_peer(client, bot)
        if pick is None:
            return await inline_results(client, chat, inline_bot, query, after)
        payload = await send_inline_result(
            client, chat, inline_bot, query, pick, waiting, offset=after, watch=await resolve(client, watch)
        )
        return checked(payload)

    run_waiting(account_name, work, waiting)


@cli.command(
    help="Vote in a poll and collect the reaction, as a bot that asked for poll answers gets one. "
    "Without MESSAGE_ID it takes the newest of the last 10 messages that has a poll. --option is the "
    "zero-based index of an option, repeated for a poll with several answers; --retract takes the vote "
    "back. The output shows the poll after the vote under media: a quiz then tells the correct option "
    "and its solution.",
    cls=PeerCommand,
)
@click.argument("peer")
@click.argument("message_id", type=int, required=False)
@click.option(
    "--option", "options", multiple=True, type=click.IntRange(min=0), help="Zero-based index of an option."
)
@click.option("--retract", is_flag=True, help="Take the vote back.")
@click.option("--no-wait", is_flag=True, help="Return right after voting." + NO_WAIT_ALONE)
@reaction_options
@account_option
def vote(
    peer: str,
    message_id: int | None,
    options: tuple[int, ...],
    retract: bool,
    no_wait: bool,
    watch: str | None,
    timeout: float,
    settle: float,
    expect: str | None,
    expect_button: str | None,
    expect_silence: bool,
    account_name: str | None,
) -> None:
    if retract == bool(options):
        raise click.UsageError("Pass --option for each answer, or --retract alone.")
    waiting = waiting_for(no_wait, timeout, settle, expect, expect_button, expect_silence, watch)

    async def work(client: TelegramClient) -> dict:
        entity = await resolve_peer(client, peer)
        watched = await resolve(client, watch)
        return checked(await messages.vote(client, entity, message_id, options, waiting, watched))

    run_waiting(account_name, work, waiting)


@cli.command(
    help="Put a reaction on a message and collect what follows, as a bot that asked for reaction "
    "updates gets one. Without MESSAGE_ID it takes the newest of the last 10 messages that someone else "
    "sent. --remove takes the account's reaction off. The output lists the message's reactions.",
    cls=PeerCommand,
)
@click.argument("peer")
@click.argument("message_id", type=int, required=False)
@click.option("--emoji", help="The reaction, e.g. 👍.")
@click.option("--remove", is_flag=True, help="Take the account's reaction off.")
@click.option("--no-wait", is_flag=True, help="Return right after reacting." + NO_WAIT_ALONE)
@reaction_options
@account_option
def react(
    peer: str,
    message_id: int | None,
    emoji: str | None,
    remove: bool,
    no_wait: bool,
    watch: str | None,
    timeout: float,
    settle: float,
    expect: str | None,
    expect_button: str | None,
    expect_silence: bool,
    account_name: str | None,
) -> None:
    if remove == bool(emoji):
        raise click.UsageError("Pass --emoji with the reaction, or --remove alone.")
    waiting = waiting_for(no_wait, timeout, settle, expect, expect_button, expect_silence, watch)

    async def work(client: TelegramClient) -> dict:
        entity = await resolve_peer(client, peer)
        watched = await resolve(client, watch)
        return checked(await messages.react(client, entity, message_id, emoji, waiting, watched))

    run_waiting(account_name, work, waiting)


@cli.command(
    help="Replace the text, or the caption, of a message the account sent and collect the reaction: "
    "the bot gets it as an edited message. The output shows the message under edited. A TEXT that "
    "starts with a dash goes after --.",
    cls=PeerCommand,
)
@click.argument("peer")
@click.argument("message_id", type=int)
@click.argument("text")
@click.option("--no-wait", is_flag=True, help="Return right after editing." + NO_WAIT_ALONE)
@reaction_options
@account_option
def edit(
    peer: str,
    message_id: int,
    text: str,
    no_wait: bool,
    watch: str | None,
    timeout: float,
    settle: float,
    expect: str | None,
    expect_button: str | None,
    expect_silence: bool,
    account_name: str | None,
) -> None:
    if text == "":
        raise click.UsageError("The new text is empty.")
    waiting = waiting_for(no_wait, timeout, settle, expect, expect_button, expect_silence, watch)

    async def work(client: TelegramClient) -> dict:
        entity = await resolve_peer(client, peer)
        watched = await resolve(client, watch)
        return checked(await messages.edit_message(client, entity, message_id, text, waiting, watched))

    run_waiting(account_name, work, waiting)


@cli.command(
    help="Forward messages from the chat FROM into PEER and collect the reaction; the bot sees where "
    "they come from. Several ids forward together, an album stays an album. The output is that of "
    "send: sent, and album for several messages. Ids that FROM lacks are listed under not_forwarded; "
    "when it lacks them all, the command fails with message_not_found.",
    cls=PeerCommand,
)
@click.argument("peer")
@click.argument("source", metavar="FROM")
@click.argument("message_ids", metavar="MESSAGE_ID...", type=int, nargs=-1, required=True)
@click.option("--no-wait", is_flag=True, help="Return right after forwarding." + NO_WAIT_ALONE)
@reaction_options
@account_option
def forward(
    peer: str,
    source: str,
    message_ids: tuple[int, ...],
    no_wait: bool,
    watch: str | None,
    timeout: float,
    settle: float,
    expect: str | None,
    expect_button: str | None,
    expect_silence: bool,
    account_name: str | None,
) -> None:
    waiting = waiting_for(no_wait, timeout, settle, expect, expect_button, expect_silence, watch)

    async def work(client: TelegramClient) -> dict:
        entity, origin = await resolve_peer(client, peer), await resolve_peer(client, source)
        watched = await resolve(client, watch)
        return checked(await messages.forward(client, entity, origin, message_ids, waiting, watched))

    run_waiting(account_name, work, waiting)


@cli.command(
    help="Delete messages, for everyone where Telegram allows it: the account's own messages, any "
    "message of a private chat, and other people's messages where the account is an admin with that "
    "right. A message Telegram left in place is listed under not_deleted. In a basic group a message "
    "of someone else disappears only for the account and is still listed under deleted. An id that "
    "does not exist "
    "fails the call with message_not_found before anything is deleted. Telegram tells a bot nothing "
    "about a deletion, so no reaction is collected.",
    cls=PeerCommand,
)
@click.argument("peer")
@click.argument("message_ids", metavar="MESSAGE_ID...", type=int, nargs=-1, required=True)
@account_option
def delete(peer: str, message_ids: tuple[int, ...], account_name: str | None) -> None:
    async def work(client: TelegramClient) -> dict:
        return await messages.delete_messages(client, await resolve_peer(client, peer), message_ids)

    run(account_name, work)


@cli.command(
    help="Collect the messages after a message id, those already in the chat and those that arrive, "
    "and their edits. An earlier message counts when it is edited or deleted while the command waits; "
    "what happened to it before the command started does not. In a private chat or a basic group a "
    "deletion counts only for a message the command read: one of the ten newest at or below --after "
    "that was still there at its first read, or one that came after. When the timeout cuts a long "
    "backlog short, last_id stops at the last message read. With --expect-silence, the command fails "
    "with history_not_read when Telegram did not give in time the messages it starts from or the "
    "ones past --after.",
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
    waiting = checked_waiting(timeout, settle, expect, expect_button, expect_silence)

    async def work(client: TelegramClient) -> dict:
        entity = await resolve_peer(client, peer)
        return checked(await wait_for(client, entity, after, waiting))

    run_waiting(account_name, work, waiting)


@cli.command(
    name="click",
    cls=PeerCommand,
    help="Press a button and collect the reaction. Select the button with exactly one of --text, "
    "--pos or --data. Without MESSAGE_ID it takes the newest of the last 10 messages that has "
    "a matching button, skipping a reply keyboard that a newer one replaced or its bot removed. For a "
    "callback button the output's callback.answered tells whether the bot answered the press within "
    "3 seconds, or within --timeout when that is shorter or with --expect-silence; false means the "
    "button keeps spinning in the Telegram app, usually a missing answerCallbackQuery "
    "in the bot. A button that sends nothing to the bot returns what it holds instead: url, copied, "
    "user_id, switch_inline with the query for the inline command, or web_view with the link "
    "Telegram opens for a mini app. --share-phone, --location, --choose and --web-data each go with "
    "one type of button and fail with option_not_for_button on another.",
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
@click.option(
    "--choose",
    "choices",
    multiple=True,
    help="User, bot, group or channel to give to a button that asks to choose one. Repeat for several.",
)
@click.option(
    "--web-data",
    help="For a reply-keyboard button that opens a Mini App: send this text to the bot as the data "
    "the app returns when it closes, instead of printing the app's link.",
)
@click.option("--no-wait", is_flag=True, help="Return right after the click." + NO_WAIT_ALONE)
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
    choices: tuple[str, ...],
    web_data: str | None,
    no_wait: bool,
    watch: str | None,
    timeout: float,
    settle: float,
    expect: str | None,
    expect_button: str | None,
    expect_silence: bool,
    account_name: str | None,
) -> None:
    if sum(selector is not None for selector in (text, pos, data)) != 1:
        raise click.UsageError("Pass exactly one of --text, --pos, --data.")
    waiting = waiting_for(no_wait, timeout, settle, expect, expect_button, expect_silence, watch)

    async def work(client: TelegramClient) -> dict:
        entity = await resolve_peer(client, peer)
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
            chosen=tuple([await resolve_peer(client, choice) for choice in choices]),
            web_data=web_data,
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
    if watch is None and (expect is not None or expect_button is not None or expect_silence):
        raise click.UsageError("leave collects a reaction only in the chat given by --watch.")
    waiting = waiting_on_request(watch, timeout, settle, expect, expect_button, expect_silence)

    async def work(client: TelegramClient) -> dict:
        entity = await resolve_peer(client, chat)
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
        return await membership.block(client, await resolve_peer(client, peer))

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
    waiting = waiting_on_request(watch, timeout, settle, expect, expect_button, expect_silence)

    async def work(client: TelegramClient) -> dict:
        entity = await resolve_peer(client, peer)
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
    watch: str | None,
    timeout: float,
    settle: float,
    expect: str | None,
    expect_button: str | None,
    expect_silence: bool,
    account_name: str | None,
) -> None:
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
    help="Remove a bot or user from a basic group. Telegram has this only there: in a supergroup or a "
    "channel use ban. The reaction is collected in the group, or in --watch." + ON_REQUEST,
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
    waiting = waiting_on_request(watch, timeout, settle, expect, expect_button, expect_silence)

    async def work(client: TelegramClient) -> dict:
        group, member = await resolve(client, chat), await resolve(client, user)
        return checked(
            await membership.remove_member(client, group, member, waiting, await resolve(client, watch))
        )

    run_waiting(account_name, work, waiting)


@cli.command(
    name="ban",
    help="Ban a bot or user in a supergroup or a channel: they are out of the chat and cannot come back on "
    "their own until unbanned; add-member brings them back too. A basic group has no bans: use "
    "remove-member. The reaction is collected in the chat, or in --watch." + ON_REQUEST,
    cls=PeerCommand,
)
@click.argument("chat")
@click.argument("user")
@reaction_options
@account_option
def ban(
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
    waiting = waiting_on_request(watch, timeout, settle, expect, expect_button, expect_silence)

    async def work(client: TelegramClient) -> dict:
        group, member = await resolve(client, chat), await resolve(client, user)
        return checked(await membership.ban(client, group, member, waiting, await resolve(client, watch)))

    run_waiting(account_name, work, waiting)


@cli.command(
    name="unban",
    help="Lift the ban of a bot or user in a supergroup or a channel, and any restrictions they had. They "
    "do not come back by this: they can join again or be added. The reaction is collected in the chat, "
    "or in --watch." + ON_REQUEST,
    cls=PeerCommand,
)
@click.argument("chat")
@click.argument("user")
@reaction_options
@account_option
def unban(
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
    waiting = waiting_on_request(watch, timeout, settle, expect, expect_button, expect_silence)

    async def work(client: TelegramClient) -> dict:
        group, member = await resolve(client, chat), await resolve(client, user)
        return checked(await membership.unban(client, group, member, waiting, await resolve(client, watch)))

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
    waiting = waiting_on_request(watch, timeout, settle, expect, expect_button, expect_silence)

    async def work(client: TelegramClient) -> dict:
        group, member = await resolve(client, chat), await resolve(client, user)
        return checked(await membership.demote(client, group, member, waiting, await resolve(client, watch)))

    run_waiting(account_name, work, waiting)


@cli.command(
    name="run",
    help=RUN_HELP.replace("DOWNLOAD_SECONDS", f"{DOWNLOAD_TIMEOUT:g}"),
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


def cursor_option(ctx: click.Context, param: click.Parameter, value: str | None):
    try:
        return None if value is None else parse_cursor(value)
    except ValueError as error:
        raise click.BadParameter(str(error)) from None


@cli.command(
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

    run(account_name, work)


@cli.command(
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
    type=click.Choice(membership.MEMBER_FILTERS),
    default="all",
    show_default=True,
    help="Which members to list.",
)
@click.option("--query", help="Keep the members whose name or username matches this text.")
@click.option(
    "--limit",
    type=click.IntRange(1, membership.MEMBERS_PER_REQUEST),
    default=30,
    show_default=True,
    help="Members per page.",
)
@click.option("--after", type=click.IntRange(min=0), default=0, help="The next value of the previous page.")
@account_option
def members(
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
            return {"member": await membership.member_status(client, group, await resolve_peer(client, user))}
        return await membership.list_members(client, group, member_filter, query, limit, after)

    run(account_name, work)


@cli.command(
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
@click.option("--after", type=click.IntRange(min=0), help="Start right after this message id.")
@click.option("--before", type=click.IntRange(min=1), help="End right before this message id.")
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
        entity, author = await resolve_peer(client, peer), await resolve(client, sender)
        return await messages.history_page(client, entity, limit, after, before, query, author)

    run(account_name, work)


@cli.command(
    help="Download the file, photo or other media of a message and print where it went. Without "
    "MESSAGE_ID it takes the newest of the last 10 messages that has a file. --out takes an existing "
    "directory, where the file keeps the name Telegram gives it and a taken name gets a number, or a "
    "file path, which is overwritten. By default the file goes to ~/.cache/agentg/downloads, under "
    "$XDG_CACHE_HOME when it is set. A download that takes longer than --timeout fails with "
    "download_timeout and leaves no partial file.",
    cls=PeerCommand,
)
@click.argument("peer")
@click.argument("message_id", type=int, required=False)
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

    run(account_name, work, hold_seconds=timeout)


@cli.command(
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

    run(account_name, work)


@cli.command(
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

    run(account_name, work)


@cli.group(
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
        users = [await resolve(client, member) for member in members]
        return await sandbox.create_chat(client, title, kind, users, forum)

    run(account_name, work)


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

    run(account_name, work)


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

    run(account_name, work)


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

    run(account_name, work)


skills_dir_option = click.option(
    "--skills-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=Path.home() / ".claude" / "skills",
    show_default="~/.claude/skills",
)


@cli.group(help="The agent skill that teaches AI agents to use agentg.")
def skill() -> None:
    pass


@skill.command(
    name="install",
    help="Put the skill bundled with this agentg version into <skills-dir>/agentg. "
    "An agentg installed with Homebrew makes it a link to the skill of the installed formula, "
    "so brew upgrade updates the skill too, and the output names the link target under linked_to. "
    "Any other agentg copies the skill: run skill update after updating agentg, "
    "account list names a copy that fell behind.",
)
@skills_dir_option
def skill_install(skills_dir: Path) -> None:
    def action() -> dict:
        target, formula_skill = install_skill(skills_dir.resolve() / "agentg")
        accounts.record_skill_folder(target)
        return {"installed": str(target)} | ({"linked_to": str(formula_skill)} if formula_skill else {})

    handle(action)


@skill.command(
    name="update",
    help="Install the skill again, as skill install does, into every folder skill install put it into, "
    "and list those folders under updated. It installs nothing when skill install was never run, "
    "and skips a folder whose skill was deleted by hand. "
    "Run it after updating agentg, for example as the postinstall of agentg in mise.",
)
def skill_update() -> None:
    def action() -> dict:
        present = [
            folder
            for folder in accounts.skill_folders()
            if folder.is_symlink() or (folder / "SKILL.md").is_file()
        ]
        return {"updated": [str(install_skill(folder)[0]) for folder in present]}

    handle(action)


@skill.command(
    name="remove",
    help="Remove the skill that skill install put into <skills-dir>/agentg, the copy or the link, "
    "and forget the folder. A folder that skill install did not write to stays as it is. "
    "With Homebrew, run it before brew uninstall agentg, which leaves the link pointing nowhere.",
)
@skills_dir_option
def skill_remove(skills_dir: Path) -> None:
    def action() -> dict:
        target = skills_dir.resolve() / "agentg"
        installed = {target, target.resolve()} & set(accounts.skill_folders())
        if not installed:
            raise AgentgError("skill_not_installed", f"skill install did not put the skill into {target}")
        delete_skill(target)
        accounts.forget_skill_folders(installed)
        return {"removed": str(target)}

    handle(action)


def homebrew_skill() -> Path | None:
    keg = Path(sys.prefix).resolve().parent
    if keg.parent.name != "agentg" or keg.parent.parent.name != "Cellar":
        return None
    formula_skill = keg.parents[2] / "opt" / "agentg" / HOMEBREW_SKILL
    return formula_skill if formula_skill.resolve() == (keg / HOMEBREW_SKILL).resolve() else None


def install_skill(target: Path) -> tuple[Path, Path | None]:
    formula_skill = homebrew_skill()
    if formula_skill:
        link_skill(target, formula_skill)
        return target, formula_skill
    return copy_skill(target), None


def link_skill(target: Path, formula_skill: Path) -> None:
    delete_skill(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.symlink_to(formula_skill, target_is_directory=True)


def delete_skill(target: Path) -> None:
    if target.is_symlink():
        target.unlink()
    elif target.exists():
        shutil.rmtree(target)


def copy_skill(target: Path) -> Path:
    if target.is_symlink() and (not target.exists() or target.resolve().match(f"*/{HOMEBREW_SKILL}")):
        target.unlink()
    target = target.resolve()
    with resources.as_file(resources.files("agentg") / "skill") as source:
        shutil.copytree(source, target, dirs_exist_ok=True)
    return target


def outdated_skills() -> list[str]:
    files = (resources.files("agentg") / "skill").iterdir()
    bundled = {file.name: file.read_text() for file in files if file.is_file()}
    installed = [folder for folder in accounts.skill_folders() if (folder / "SKILL.md").is_file()]
    return [str(folder) for folder in installed if _differs(folder, bundled)]


def _differs(folder: Path, bundled: dict[str, str]) -> bool:
    return any(
        not (folder / name).is_file() or (folder / name).read_text() != text for name, text in bundled.items()
    )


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

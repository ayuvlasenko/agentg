import asyncio

import click
from telethon import TelegramClient

from agentg import accounts, content, messages, scenario, scenario_format
from agentg.buttons import ButtonSelector
from agentg.cli.options import (
    MESSAGE_ID,
    NO_WAIT_ALONE,
    PeerCommand,
    ReactionFlags,
    account_option,
    location_parameter,
    reaction_options,
    wait_options,
)
from agentg.cli.running import checked, respond, run_with_client, with_clients
from agentg.clicks import RequestedData, press_button
from agentg.content import TELEGRAM_INT_MAX
from agentg.downloads import DOWNLOAD_TIMEOUT
from agentg.errors import STATUS_EXIT_CODES, OutcomeFailed
from agentg.inline import inline_results, send_inline_result
from agentg.messages import send_message
from agentg.peers import resolve_if_given, resolve_peer
from agentg.reaction import wait_for
from agentg.serialize import without_none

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


@click.command(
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
@click.option("--reply-to", type=MESSAGE_ID, help="Message id to reply to.")
@click.option(
    "--topic",
    type=click.IntRange(2, TELEGRAM_INT_MAX),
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
    reaction: ReactionFlags,
    account_name: str | None,
) -> None:
    if reply_to is not None and topic is not None:
        raise click.UsageError("--topic does not go with --reply-to: a reply lands where its message is.")
    message = message_content(text, file_paths, kind, location, contact, dice, poll, options, quiz)
    waiting = reaction.waiting_unless(no_wait)

    async def work(client: TelegramClient) -> dict:
        entity = await resolve_peer(client, peer)
        watched = await resolve_if_given(client, reaction.watch)
        payload = await send_message(
            client, entity, message, waiting, reply_to=reply_to or topic, watch=watched
        )
        return checked(payload)

    run_with_client(account_name, work, waiting=waiting)


@click.command(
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
    reaction: ReactionFlags,
    account_name: str | None,
) -> None:
    if pick is None and (no_wait or reaction.asks_for_a_reaction):
        raise click.UsageError(
            "--no-wait, --watch, --expect, --expect-button and --expect-silence go with --pick."
        )
    sending = pick is not None
    waiting = reaction.waiting_unless(no_wait) if sending else None

    async def work(client: TelegramClient) -> dict:
        chat, inline_bot = await resolve_peer(client, peer), await resolve_peer(client, bot)
        watched = await resolve_if_given(client, reaction.watch)
        if pick is None:
            return await inline_results(client, chat, inline_bot, query, after)
        payload = await send_inline_result(
            client,
            chat,
            inline_bot,
            query,
            pick,
            waiting,
            offset=after,
            watch=watched,
        )
        return checked(payload)

    run_with_client(account_name, work, waiting=waiting)


@click.command(
    help="Vote in a poll and collect the reaction, as a bot that asked for poll answers gets one. "
    "Without MESSAGE_ID it takes the newest of the last 10 messages that has a poll. --option is the "
    "zero-based index of an option, repeated for a poll with several answers; --retract takes the vote "
    "back. The output shows the poll after the vote under media: a quiz then tells the correct option "
    "and its solution.",
    cls=PeerCommand,
)
@click.argument("peer")
@click.argument("message_id", type=MESSAGE_ID, required=False)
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
    reaction: ReactionFlags,
    account_name: str | None,
) -> None:
    if retract == bool(options):
        raise click.UsageError("Pass --option for each answer, or --retract alone.")
    waiting = reaction.waiting_unless(no_wait)

    async def work(client: TelegramClient) -> dict:
        entity = await resolve_peer(client, peer)
        watched = await resolve_if_given(client, reaction.watch)
        return checked(await messages.vote(client, entity, message_id, options, waiting, watched))

    run_with_client(account_name, work, waiting=waiting)


@click.command(
    help="Put a reaction on a message and collect what follows, as a bot that asked for reaction "
    "updates gets one. Without MESSAGE_ID it takes the newest of the last 10 messages that someone else "
    "sent. --remove takes the account's reaction off. The output lists the message's reactions.",
    cls=PeerCommand,
)
@click.argument("peer")
@click.argument("message_id", type=MESSAGE_ID, required=False)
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
    reaction: ReactionFlags,
    account_name: str | None,
) -> None:
    if remove == bool(emoji):
        raise click.UsageError("Pass --emoji with the reaction, or --remove alone.")
    waiting = reaction.waiting_unless(no_wait)

    async def work(client: TelegramClient) -> dict:
        entity = await resolve_peer(client, peer)
        watched = await resolve_if_given(client, reaction.watch)
        return checked(await messages.react(client, entity, message_id, emoji, waiting, watched))

    run_with_client(account_name, work, waiting=waiting)


@click.command(
    help="Replace the text, or the caption, of a message the account sent and collect the reaction: "
    "the bot gets it as an edited message. The output shows the message under edited. A TEXT that "
    "starts with a dash goes after --.",
    cls=PeerCommand,
)
@click.argument("peer")
@click.argument("message_id", type=MESSAGE_ID)
@click.argument("text")
@click.option("--no-wait", is_flag=True, help="Return right after editing." + NO_WAIT_ALONE)
@reaction_options
@account_option
def edit(
    peer: str,
    message_id: int,
    text: str,
    no_wait: bool,
    reaction: ReactionFlags,
    account_name: str | None,
) -> None:
    if text == "":
        raise click.UsageError("The new text is empty.")
    waiting = reaction.waiting_unless(no_wait)

    async def work(client: TelegramClient) -> dict:
        entity = await resolve_peer(client, peer)
        watched = await resolve_if_given(client, reaction.watch)
        return checked(await messages.edit_message(client, entity, message_id, text, waiting, watched))

    run_with_client(account_name, work, waiting=waiting)


@click.command(
    help="Forward messages from the chat FROM into PEER and collect the reaction; the bot sees where "
    "they come from. Several ids forward together, an album stays an album. The output is that of "
    "send: sent, and album for several messages. Ids that FROM lacks are listed under not_forwarded; "
    "when it lacks them all, the command fails with message_not_found.",
    cls=PeerCommand,
)
@click.argument("peer")
@click.argument("source", metavar="FROM")
@click.argument("message_ids", metavar="MESSAGE_ID...", type=MESSAGE_ID, nargs=-1, required=True)
@click.option("--no-wait", is_flag=True, help="Return right after forwarding." + NO_WAIT_ALONE)
@reaction_options
@account_option
def forward(
    peer: str,
    source: str,
    message_ids: tuple[int, ...],
    no_wait: bool,
    reaction: ReactionFlags,
    account_name: str | None,
) -> None:
    waiting = reaction.waiting_unless(no_wait)

    async def work(client: TelegramClient) -> dict:
        entity, origin = await resolve_peer(client, peer), await resolve_peer(client, source)
        watched = await resolve_if_given(client, reaction.watch)
        return checked(await messages.forward(client, entity, origin, message_ids, waiting, watched))

    run_with_client(account_name, work, waiting=waiting)


@click.command(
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
@click.argument("message_ids", metavar="MESSAGE_ID...", type=MESSAGE_ID, nargs=-1, required=True)
@account_option
def delete(peer: str, message_ids: tuple[int, ...], account_name: str | None) -> None:
    async def work(client: TelegramClient) -> dict:
        return await messages.delete_messages(client, await resolve_peer(client, peer), message_ids)

    run_with_client(account_name, work)


@click.command(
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
@click.option(
    "--after",
    type=click.IntRange(0, TELEGRAM_INT_MAX - 1),
    required=True,
    help="Collect messages with a greater id.",
)
@wait_options
@account_option
def wait(
    peer: str,
    after: int,
    reaction: ReactionFlags,
    account_name: str | None,
) -> None:
    waiting = reaction.waiting()

    async def work(client: TelegramClient) -> dict:
        entity = await resolve_peer(client, peer)
        return checked(await wait_for(client, entity, after, waiting))

    run_with_client(account_name, work, waiting=waiting)


@click.command(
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
@click.argument("message_id", type=MESSAGE_ID, required=False)
@click.option("--text", help="Exact button text.")
@click.option("--pos", type=(int, int), help="Zero-based row and column, e.g. --pos 0 1.")
@click.option("--data", help="Callback data of an inline button.")
@click.option(
    "--share-phone", is_flag=True, help="Allow a button that sends the account's phone number to the bot."
)
@click.option(
    "--location",
    type=(float, float),
    callback=location_parameter,
    help="Latitude and longitude for a location button.",
)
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
    reaction: ReactionFlags,
    account_name: str | None,
) -> None:
    if sum(selector is not None for selector in (text, pos, data)) != 1:
        raise click.UsageError("Pass exactly one of --text, --pos, --data.")
    waiting = reaction.waiting_unless(no_wait)

    async def work(client: TelegramClient) -> dict:
        entity = await resolve_peer(client, peer)
        requested = RequestedData(
            share_phone=share_phone,
            location=location,
            chosen=tuple([await resolve_peer(client, choice) for choice in choices]),
            web_data=web_data,
        )
        watched = await resolve_if_given(client, reaction.watch)
        selector = ButtonSelector(text=text, position=pos, data=data)
        payload = await press_button(client, entity, message_id, selector, waiting, watched, requested)
        return checked(payload)

    run_with_client(account_name, work, waiting=waiting)


@click.command(
    name="run",
    help=RUN_HELP.replace("DOWNLOAD_SECONDS", f"{DOWNLOAD_TIMEOUT:g}"),
)
@click.argument("source")
@account_option
def run_scenario(source: str, account_name: str | None) -> None:
    def action() -> dict:
        loaded = scenario_format.load_scenario(source)
        default = None
        if None in scenario_format.account_names(loaded, None):
            default = accounts.resolve_account(account_name).name
        involved = [
            accounts.resolve_account(name) for name in sorted(scenario_format.account_names(loaded, default))
        ]
        payload = asyncio.run(
            with_clients(
                involved,
                lambda clients: scenario.run_scenario(clients, loaded, default),
                hold_seconds=scenario_format.hold_seconds(loaded),
                receive_updates=True,
            )
        )
        if payload["status"] != "ok":
            failed = payload["steps"][-1]
            raise OutcomeFailed(payload, failed.get("exit_code") or STATUS_EXIT_CODES[failed["status"]])
        return payload

    respond(action)

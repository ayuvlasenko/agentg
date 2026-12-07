import functools
import math
import re
from collections.abc import Callable
from dataclasses import dataclass

import click

from agentg import content, membership
from agentg.content import TELEGRAM_INT_MAX
from agentg.reaction import DEFAULT_SETTLE, DEFAULT_TIMEOUT, Waiting
from agentg.watch import CLOSING_LOOK_SECONDS

NEGATIVE_NUMBER = re.compile(r"-\d+(\.\d+)?")
API_ID = click.IntRange(1, TELEGRAM_INT_MAX)
MESSAGE_ID = click.IntRange(1, TELEGRAM_INT_MAX)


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


def location_parameter(
    context: click.Context, parameter: click.Parameter, value: tuple[float, float] | None
) -> tuple[float, float] | None:
    if value is not None and not content.is_location(value):
        raise click.BadParameter("must be a latitude from -90 to 90 and a longitude from -180 to 180.")
    return value


def start_parameter(context: click.Context, parameter: click.Parameter, value: str | None) -> str | None:
    if value is not None and not membership.START_PARAM.fullmatch(value):
        raise click.BadParameter("must be 1 to 64 letters, digits, _ or -.")
    return value


@dataclass(frozen=True)
class ReactionFlags:
    timeout: float
    settle: float
    expect: str | None
    expect_button: str | None
    expect_silence: bool
    watch: str | None = None

    @property
    def expects(self) -> bool:
        return self.expect is not None or self.expect_button is not None or self.expect_silence

    @property
    def asks_for_a_reaction(self) -> bool:
        return self.watch is not None or self.expects

    def waiting(self) -> Waiting:
        if self.expect_silence and (self.expect is not None or self.expect_button is not None):
            raise click.UsageError("--expect-silence does not go with --expect or --expect-button.")
        if self.expect == "" or self.expect_button == "":
            raise click.UsageError("--expect and --expect-button need a text to look for.")
        return Waiting(self.timeout, self.settle, self.expect, self.expect_button, self.expect_silence)

    def waiting_unless(self, no_wait: bool) -> Waiting | None:
        if not no_wait:
            return self.waiting()
        if self.asks_for_a_reaction:
            raise click.UsageError(
                "--no-wait does not take --expect, --expect-button, --expect-silence or --watch."
            )
        return None

    def waiting_on_request(self) -> Waiting | None:
        return self.waiting() if self.asks_for_a_reaction else None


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
    return timeout(settle(expect(expect_button(expect_silence(_given_as_reaction_flags(command))))))


watch_option = click.option(
    "--watch",
    help="Collect the reaction in this chat instead of the one acted in, e.g. the bot's private chat "
    "after an action in a group.",
)


def reaction_options(command: Callable) -> Callable:
    return watch_option(wait_options(command))


def _given_as_reaction_flags(command: Callable) -> Callable:
    @functools.wraps(command)
    def with_flags(*args, timeout, settle, expect, expect_button, expect_silence, watch=None, **kwargs):
        flags = ReactionFlags(timeout, settle, expect, expect_button, expect_silence, watch)
        return command(*args, reaction=flags, **kwargs)

    return with_flags


NO_WAIT_ALONE = " Does not go with --watch or an expectation."
ON_REQUEST_HELP = (
    " It returns at once unless --watch, --expect, --expect-button or --expect-silence asks it to "
    "collect the reaction, the same way send does."
)

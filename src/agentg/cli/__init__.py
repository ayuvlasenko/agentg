import os
import sys
import time

import click

from agentg import log
from agentg.cli import action_commands, chat_commands, membership_commands, read_commands, setup_commands


@click.group(help="Telegram user client for AI agents that test Telegram bots. Prints JSON.")
@click.version_option(package_name="agentg")
def cli() -> None:
    pass


for command in (
    setup_commands.app,
    setup_commands.login,
    setup_commands.account,
    setup_commands.skill,
    read_commands.whoami,
    action_commands.send,
    action_commands.inline,
    action_commands.vote,
    action_commands.react,
    action_commands.edit,
    action_commands.forward,
    action_commands.delete,
    action_commands.wait,
    action_commands.click_button,
    action_commands.run_scenario,
    membership_commands.join,
    membership_commands.leave,
    membership_commands.block_peer,
    membership_commands.unblock_peer,
    membership_commands.add_member,
    membership_commands.remove_member,
    membership_commands.ban,
    membership_commands.unban,
    membership_commands.promote,
    membership_commands.demote,
    read_commands.chats,
    read_commands.chat_members,
    read_commands.history,
    read_commands.download,
    read_commands.bot_info,
    read_commands.mini_app,
    chat_commands.chat,
):
    cli.add_command(command)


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

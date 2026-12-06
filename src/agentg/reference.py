from importlib import resources
from pathlib import Path

import click

from agentg.cli import cli

WIDTH = 100
TITLE = "# agentg command reference"
ORIGIN = (
    "What `agentg <command> --help` prints for every command, taken from the CLI itself. "
    "The skill explains how to use them."
)


def command_reference() -> str:
    root = click.Context(cli, info_name="agentg", terminal_width=WIDTH, max_content_width=WIDTH)
    sections = [_section(context) for context in _contexts(root)]
    return "\n\n".join([TITLE, ORIGIN, *sections]) + "\n"


def _contexts(context: click.Context) -> list[click.Context]:
    found = [context]
    if isinstance(context.command, click.Group):
        for name in context.command.list_commands(context):
            command = context.command.get_command(context, name)
            child = click.Context(
                command, info_name=name, parent=context, terminal_width=WIDTH, max_content_width=WIDTH
            )
            found += _contexts(child)
    return found


def _section(context: click.Context) -> str:
    return f"## {context.command_path}\n\n```\n{context.get_help()}\n```"


def bundled_reference() -> Path:
    return Path(str(resources.files("agentg") / "skill" / "reference.md"))


if __name__ == "__main__":
    bundled_reference().write_text(command_reference())

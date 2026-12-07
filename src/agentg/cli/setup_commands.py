import asyncio
import sys
from pathlib import Path

import click

from agentg import accounts, apps, skills
from agentg.cli.options import API_ID
from agentg.cli.running import respond
from agentg.errors import AgentgError
from agentg.login import log_in
from agentg.session import remove_account
from agentg.terminal import ask


@click.group(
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

    respond(action)


@app.command(
    name="list", help="List the apps with their api_id and the accounts that use each, without the api_hash."
)
def app_list() -> None:
    respond(lambda: {"apps": apps.list_apps()})


@app.command(
    name="default",
    help="Make an app the default one for new accounts. Accounts that logged in before keep their app.",
)
@click.argument("name")
def app_default(name: str) -> None:
    def action() -> dict:
        apps.set_default_app(name)
        return {"default_app": name}

    respond(action)


@app.command(name="remove", help="Forget an app. Refused while an account uses it.")
@click.argument("name")
def app_remove(name: str) -> None:
    def action() -> dict:
        apps.remove_app(name)
        return {"removed": name}

    respond(action)


@click.command(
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
        return asyncio.run(log_in(account, requested_app, phone=phone, code=code, password=password, qr=qr))

    respond(action)


@click.group(help="Manage logged-in accounts.")
def account() -> None:
    pass


@account.command(
    name="list",
    help="List accounts without contacting Telegram. skill_outdated names the folders where skill "
    "install put a copy of the agent skill that is no longer the one this agentg comes with.",
)
def account_list() -> None:
    def action() -> dict:
        outdated = skills.outdated()
        return {"accounts": accounts.list_accounts()} | ({"skill_outdated": outdated} if outdated else {})

    respond(action)


@account.command(name="default", help="Make an account the default one.")
@click.argument("name")
def account_default(name: str) -> None:
    def action() -> dict:
        accounts.set_default(name)
        return {"default_account": name}

    respond(action)


@account.command(
    name="remove",
    help="Log the account out on Telegram's side and delete its local files. A session copied "
    "from another machine, or one Telegram does not recognize, is only deleted locally.",
)
@click.argument("name")
def account_remove(name: str) -> None:
    def action() -> dict:
        logged_out = asyncio.run(remove_account(accounts.resolve_account(name)))
        return {"removed": name, "logged_out": logged_out}

    respond(action)


skills_dir_option = click.option(
    "--skills-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=Path.home() / ".claude" / "skills",
    show_default="~/.claude/skills",
)


@click.group(help="The agent skill that teaches AI agents to use agentg.")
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
    respond(lambda: skills.install(skills_dir))


@skill.command(
    name="update",
    help="Install the skill again, as skill install does, into every folder skill install put it into, "
    "and list those folders under updated. It installs nothing when skill install was never run, "
    "and skips a folder whose skill was deleted by hand. "
    "Run it after updating agentg, for example as the postinstall of agentg in mise.",
)
def skill_update() -> None:
    respond(skills.update)


@skill.command(
    name="remove",
    help="Remove the skill that skill install put into <skills-dir>/agentg, the copy or the link, "
    "and forget the folder. A folder that skill install did not write to stays as it is. "
    "With Homebrew, run it before brew uninstall agentg, which leaves the link pointing nowhere.",
)
@skills_dir_option
def skill_remove(skills_dir: Path) -> None:
    respond(lambda: skills.remove(skills_dir))

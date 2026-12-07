import json
import platform
import re
import socket
import subprocess
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext, suppress
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path

from telethon import TelegramClient, errors
from telethon.tl import functions

from agentg import accounts, apps, locks, log
from agentg.accounts import Account
from agentg.apps import App
from agentg.errors import REVOKED_SESSION_ERRORS, AgentgError, NotAuthorized

FLOOD_SLEEP_SECONDS = 5
LOGIN_HOLD_SECONDS = 600


@dataclass(frozen=True)
class LoginSession:
    client: TelegramClient
    account: Account
    app_name: str
    authorized: bool


@asynccontextmanager
async def open_client(
    account: Account,
    *,
    require_auth: bool = True,
    reset_if_unauthorized: bool = False,
    hold_seconds: float = 0,
    receive_updates: bool = False,
    take_lock: bool = True,
) -> AsyncIterator[TelegramClient]:
    with locks.locked(account, hold_seconds=hold_seconds) if take_lock else nullcontext():
        _refuse_foreign_session(account)
        app = accounts.app_of(account)
        connecting = _connected(account, app, require_auth, reset_if_unauthorized, receive_updates)
        async with connecting as (client, _):
            yield client


@asynccontextmanager
async def open_login(
    account: Account,
    requested_app: str | None,
    *,
    reset_if_unauthorized: bool = False,
    receive_updates: bool = False,
) -> AsyncIterator[LoginSession]:
    with locks.locked(account, hold_seconds=LOGIN_HOLD_SECONDS):
        accounts.refuse_a_name_taken_in_another_case(account)
        _refuse_foreign_session(account)
        app_name = accounts.login_app(account, requested_app)
        app = apps.credentials(app_name)
        connecting = _connected(account, app, False, reset_if_unauthorized, receive_updates)
        async with connecting as (client, authorized):
            yield LoginSession(client, account, app_name, authorized)


async def remove_account(account: Account) -> bool:
    with locks.locked(account):
        logged_out = False
        if account.session_file.exists() and session_origin(account) is None:
            with suppress(errors.AuthKeyNotFound):
                logged_out = await _log_out(account)
        accounts.forget_account(account)
    return logged_out


async def _log_out(account: Account) -> bool:
    async with _connected(account, accounts.app_of(account), False, False, False) as (client, authorized):
        if not authorized:
            return False
        if not await client.log_out():
            raise AgentgError(
                "logout_failed",
                "Telegram did not confirm the log out. The session is kept, so the removal can be retried.",
            )
        return True


def session_origin(account: Account) -> str | None:
    if not account.session_file.exists():
        return None
    if not account.binding_file.exists():
        return "an unknown machine"

    binding = json.loads(account.binding_file.read_text())
    if binding["machine_id"] == machine_id():
        return None
    return binding["hostname"]


def bind_session(account: Account) -> None:
    binding = {"machine_id": machine_id(), "hostname": socket.gethostname()}
    account.binding_file.write_text(json.dumps(binding))


def machine_id() -> str:
    linux_id = Path("/etc/machine-id")
    if linux_id.exists():
        return linux_id.read_text().strip()

    if platform.system() == "Darwin":
        output = subprocess.run(
            ["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"], capture_output=True, text=True, check=True
        ).stdout
        match = re.search(r'"IOPlatformUUID" = "([^"]+)"', output)
        if match:
            return match.group(1)

    return socket.gethostname()


def _refuse_foreign_session(account: Account) -> None:
    origin = session_origin(account)
    if origin is not None:
        log.note("session_foreign", account=account.name, origin=origin)
        raise NotAuthorized(
            "session_foreign",
            f"The session of {account.name!r} was created on {origin}. One session used on two "
            f"machines gets revoked by Telegram. Run: agentg account remove {account.name}, "
            f"then agentg login {account.name}",
        )


@asynccontextmanager
async def _connected(
    account: Account, app: App, require_auth: bool, reset_if_unauthorized: bool, receive_updates: bool
) -> AsyncIterator[tuple[TelegramClient, bool]]:
    started = time.monotonic()
    client = await _connect(account, app, receive_updates)
    try:
        authorized = await is_authorized(client)
        log.note(
            "connected",
            account=account.name,
            took=time.monotonic() - started,
            authorized=authorized,
            updates=receive_updates,
        )
        if not authorized:
            if require_auth:
                raise NotAuthorized(
                    "not_authorized",
                    f"Account {account.name!r} is not logged in. Run: agentg login {account.name}",
                )
            if reset_if_unauthorized:
                log.note("session_reset", account=account.name)
                await client.disconnect()
                accounts.delete_session(account)
                client = await _connect(account, app, receive_updates)
        yield client, authorized
    finally:
        await client.disconnect()


async def _connect(account: Account, app: App, receive_updates: bool) -> TelegramClient:
    if not account.session_file.exists():
        bind_session(account)
    client = TelegramClient(
        str(account.session_base),
        app.api_id,
        app.api_hash,
        device_model="agentg",
        app_version=version("agentg"),
        receive_updates=receive_updates,
        flood_sleep_threshold=FLOOD_SLEEP_SECONDS,
        raise_last_call_error=True,
    )
    await client.connect()
    return client


async def is_authorized(client: TelegramClient) -> bool:
    try:
        await client(functions.updates.GetStateRequest())
    except (errors.UnauthorizedError, *REVOKED_SESSION_ERRORS):
        return False
    return True

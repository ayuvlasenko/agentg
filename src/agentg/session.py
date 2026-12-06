import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext
from importlib.metadata import version

from telethon import TelegramClient, errors
from telethon.tl import functions

from agentg import accounts, log
from agentg.accounts import Account, App
from agentg.errors import REVOKED_SESSION_ERRORS, NotAuthorized

FLOOD_SLEEP_SECONDS = 5
LOGIN_HOLD_SECONDS = 600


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
    with accounts.locked(account, hold_seconds=hold_seconds) if take_lock else nullcontext():
        _refuse_foreign_session(account)
        app = accounts.app_credentials(accounts.account_app(account))
        async with _connected(account, app, require_auth, reset_if_unauthorized, receive_updates) as client:
            yield client


@asynccontextmanager
async def open_login(
    account: Account,
    requested_app: str | None,
    *,
    reset_if_unauthorized: bool = False,
    receive_updates: bool = False,
) -> AsyncIterator[tuple[TelegramClient, str]]:
    with accounts.locked(account, hold_seconds=LOGIN_HOLD_SECONDS):
        accounts.refuse_a_name_taken_in_another_case(account)
        _refuse_foreign_session(account)
        app_name = accounts.login_app(account, requested_app)
        app = accounts.app_credentials(app_name)
        async with _connected(account, app, False, reset_if_unauthorized, receive_updates) as client:
            yield client, app_name


def _refuse_foreign_session(account: Account) -> None:
    origin = accounts.session_origin(account)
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
) -> AsyncIterator[TelegramClient]:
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
        yield client
    finally:
        await client.disconnect()


async def _connect(account: Account, app: App, receive_updates: bool) -> TelegramClient:
    if not account.session_file.exists():
        accounts.bind_session(account)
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

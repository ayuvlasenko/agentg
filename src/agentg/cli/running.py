import asyncio
import json
import sys
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack

import click
from telethon import TelegramClient

from agentg import accounts, locks, log
from agentg.accounts import Account
from agentg.errors import STATUS_EXIT_CODES, OutcomeFailed, describe_error, foreseen
from agentg.reaction import Waiting
from agentg.serialize import json_default
from agentg.session import open_client


def respond(action: Callable[[], dict]) -> None:
    log.reveal()
    try:
        payload = action()
    except OutcomeFailed as outcome:
        _emit(outcome.payload)
        sys.exit(outcome.exit_code)
    except Exception as error:
        if not foreseen(error):
            log.note_traceback(error)
        _fail(*describe_error(error))
    _emit(payload)


def run_with_client(
    account_name: str | None,
    work: Callable[[TelegramClient], Awaitable[dict]],
    *,
    waiting: Waiting | None = None,
    hold_seconds: float = 0,
) -> None:
    async def session() -> dict:
        account = accounts.resolve_account(account_name)
        hold = hold_seconds if waiting is None else waiting.timeout
        async with open_client(account, hold_seconds=hold, receive_updates=waiting is not None) as client:
            return await work(client)

    respond(lambda: asyncio.run(session()))


async def with_clients(
    involved: list[Account],
    work: Callable[[dict[str, TelegramClient]], Awaitable[dict]],
    *,
    hold_seconds: float,
    receive_updates: bool,
) -> dict:
    with locks.locked(*involved, hold_seconds=hold_seconds):
        async with AsyncExitStack() as stack:
            clients = {
                account.name: await stack.enter_async_context(
                    open_client(account, take_lock=False, receive_updates=receive_updates)
                )
                for account in involved
            }
            return await work(clients)


def checked(payload: dict) -> dict:
    status = payload.get("status", "ok")
    if status != "ok":
        raise OutcomeFailed(payload, STATUS_EXIT_CODES[status])
    return payload


def _emit(payload: dict) -> None:
    click.echo(json.dumps(payload, ensure_ascii=False, default=json_default))


def _fail(payload: dict, exit_code: int) -> None:
    log.note(
        "error", error=payload.get("error"), seconds=payload.get("seconds"), message=payload.get("message")
    )
    click.echo(json.dumps(payload, ensure_ascii=False, default=json_default), err=True)
    sys.exit(exit_code)

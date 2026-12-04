import io
import signal
import sys
from collections.abc import Iterator
from contextlib import contextmanager

import click
import qrcode
from telethon import TelegramClient, errors

from agentg import accounts, log
from agentg.accounts import Account
from agentg.errors import AgentgError, NotAuthorized
from agentg.serialize import serialize_entity, serialize_sent_code
from agentg.session import is_authorized

QR_ATTEMPTS = 10


async def send_code(client: TelegramClient, account: Account, app_name: str, phone: str) -> dict:
    if await is_authorized(client):
        return await authorized_status(client, account, app_name)

    sent = await client.send_code_request(phone)
    accounts.record_phone(account, phone, app_name)
    accounts.save_pending_login(account, phone, sent.phone_code_hash)
    result = {"status": "code_sent", "account": account.name, "phone": phone, **serialize_sent_code(sent)}
    log.note("code_sent", account=account.name, delivery=result.get("delivery", {}).get("type"))
    return result


def describe_delivery(sent: dict) -> str:
    delivery = sent.get("delivery", {"type": "an unknown channel"})
    details = ", ".join(f"{key}: {value}" for key, value in delivery.items() if key != "type")
    return f"Code sent via {delivery['type']}" + (f" ({details})" if details else "")


async def sign_in(
    client: TelegramClient, account: Account, app_name: str, code: str | None, password: str | None
) -> dict:
    user = None
    if code:
        pending = accounts.load_pending_login(account)
        try:
            user = await client.sign_in(pending["phone"], code, phone_code_hash=pending["phone_code_hash"])
        except errors.SessionPasswordNeededError:
            if password is None:
                raise password_required(account) from None
    if user is None:
        user = await client.sign_in(password=password)

    accounts.clear_pending_login(account)
    accounts.record_user(account, user, app_name)
    log.note("authorized", account=account.name, user_id=user.id)
    return {"status": "authorized", "account": account.name, "user": serialize_entity(user)}


async def interactive_login(
    client: TelegramClient, account: Account, app_name: str, phone: str | None
) -> dict:
    if await is_authorized(client):
        return await authorized_status(client, account, app_name)

    sent = await send_code(client, account, app_name, phone or ask("Phone number"))
    click.echo(describe_delivery(sent), err=True)
    code = ask("Login code")
    try:
        return await sign_in(client, account, app_name, code, None)
    except NotAuthorized as error:
        if error.code != "password_required":
            raise

    return await sign_in(client, account, app_name, None, ask_password(account))


async def qr_login(client: TelegramClient, account: Account, app_name: str, password: str | None) -> dict:
    if await is_authorized(client):
        return await authorized_status(client, account, app_name)

    qr = await client.qr_login()
    accounts.record_app(account, app_name)
    for attempt in range(1, QR_ATTEMPTS + 1):
        log.note("qr_shown", account=account.name, attempt=attempt)
        show_qr(qr.url, attempt)
        try:
            user = await qr.wait()
        except TimeoutError:
            await qr.recreate()
            continue
        except errors.SessionPasswordNeededError:
            return await sign_in(client, account, app_name, None, password or ask_password(account))

        accounts.record_user(account, user, app_name)
        log.note("authorized", account=account.name, user_id=user.id, method="qr")
        return {"status": "authorized", "account": account.name, "user": serialize_entity(user)}

    raise AgentgError(
        "qr_expired", f"Nobody scanned the QR code. Run again: agentg login {account.name} --qr"
    )


def show_qr(url: str, attempt: int) -> None:
    code = qrcode.QRCode(border=1)
    code.add_data(url)
    picture = io.StringIO()
    code.print_ascii(out=picture, invert=True)
    click.echo(picture.getvalue(), err=True)
    click.echo(
        f"QR code {attempt}/{QR_ATTEMPTS}, replaced in about 30 seconds. Scan it in Telegram on a device "
        "where the account is logged in: Settings > Devices > Link Desktop Device. "
        f"Or open this link there: {url}",
        err=True,
    )


def ask_password(account: Account) -> str:
    if not sys.stdin.isatty():
        raise password_required(account)
    return ask("Two-step verification password", hide_input=True)


def password_required(account: Account) -> NotAuthorized:
    return NotAuthorized(
        "password_required",
        f"Account {account.name!r} has two-step verification. "
        f"Run: agentg login {account.name} --password-stdin < <file with the password>",
    )


async def authorized_status(client: TelegramClient, account: Account, app_name: str) -> dict:
    user = await client.get_me()
    accounts.record_user(account, user, app_name)
    return {"status": "authorized", "account": account.name, "user": serialize_entity(user)}


def ask(question: str, hide_input: bool = False) -> str:
    with interruptible():
        return click.prompt(question, hide_input=hide_input, err=True)


@contextmanager
def interruptible() -> Iterator[None]:
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)

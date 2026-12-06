import io
import json
import sys

import click
import qrcode
from telethon import errors
from telethon.tl import types

from agentg import accounts, log
from agentg.accounts import Account
from agentg.errors import AgentgError, NotAuthorized
from agentg.serialize import serialize_entity, serialize_sent_code
from agentg.session import LoginSession, open_login
from agentg.terminal import ask

QR_ATTEMPTS = 10


async def log_in(
    account: Account,
    requested_app: str | None,
    *,
    phone: str | None,
    code: str | None,
    password: str | None,
    qr: bool,
) -> dict:
    if not qr and (code or password):
        async with open_login(account, requested_app) as login:
            return await sign_in(login, code, password)

    async with open_login(account, requested_app, reset_if_unauthorized=True, receive_updates=qr) as login:
        if login.authorized:
            return _authorized(login, await login.client.get_me(), "session")
        if qr:
            return await qr_login(login, password)
        with accounts.app_reserved(account, login.app_name):
            if sys.stdin.isatty():
                return await interactive_login(login, phone)
            return await send_code(login, phone)


async def send_code(login: LoginSession, phone: str) -> dict:
    account = login.account
    sent = await login.client.send_code_request(phone)
    accounts.record_phone(account, phone, login.app_name)
    pending = {"phone": phone, "phone_code_hash": sent.phone_code_hash}
    account.pending_login_file.write_text(json.dumps(pending))
    result = {"status": "code_sent", "account": account.name, "phone": phone, **serialize_sent_code(sent)}
    log.note("code_sent", account=account.name, delivery=result.get("delivery", {}).get("type"))
    return result


async def sign_in(login: LoginSession, code: str | None, password: str | None) -> dict:
    user = None
    if code:
        pending = _pending_login(login.account)
        try:
            user = await login.client.sign_in(
                pending["phone"], code, phone_code_hash=pending["phone_code_hash"]
            )
        except errors.SessionPasswordNeededError:
            if password is None:
                raise password_required(login.account) from None
    if user is None:
        user = await login.client.sign_in(password=password)

    login.account.pending_login_file.unlink(missing_ok=True)
    return _authorized(login, user, "code")


async def interactive_login(login: LoginSession, phone: str | None) -> dict:
    sent = await send_code(login, phone or ask("Phone number"))
    click.echo(describe_delivery(sent), err=True)
    code = ask("Login code")
    try:
        return await sign_in(login, code, None)
    except NotAuthorized as error:
        if error.code != "password_required":
            raise

    return await sign_in(login, None, ask_password(login.account))


async def qr_login(login: LoginSession, password: str | None) -> dict:
    qr = await login.client.qr_login()
    with accounts.app_reserved(login.account, login.app_name):
        user = await _wait_for_scan(login, qr)
    if user is None:
        return await sign_in(login, None, password or ask_password(login.account))
    return _authorized(login, user, "qr")


async def _wait_for_scan(login: LoginSession, qr) -> types.User | None:
    for attempt in range(1, QR_ATTEMPTS + 1):
        log.note("qr_shown", account=login.account.name, attempt=attempt)
        show_qr(qr.url, attempt)
        try:
            return await qr.wait()
        except TimeoutError:
            await qr.recreate()
        except errors.SessionPasswordNeededError:
            return None

    raise AgentgError(
        "qr_expired", f"Nobody scanned the QR code. Run again: agentg login {login.account.name} --qr"
    )


def describe_delivery(sent: dict) -> str:
    delivery = sent.get("delivery", {"type": "an unknown channel"})
    details = ", ".join(f"{key}: {value}" for key, value in delivery.items() if key != "type")
    return f"Code sent via {delivery['type']}" + (f" ({details})" if details else "")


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


def _pending_login(account: Account) -> dict:
    if not account.pending_login_file.exists():
        raise AgentgError(
            "no_pending_login",
            f"No login in progress for {account.name!r}. Run: agentg login {account.name} --phone <phone>",
        )
    return json.loads(account.pending_login_file.read_text())


def _authorized(login: LoginSession, user: types.User, method: str) -> dict:
    accounts.record_user(login.account, user, login.app_name)
    log.note("authorized", account=login.account.name, user_id=user.id, method=method)
    return {"status": "authorized", "account": login.account.name, "user": serialize_entity(user)}

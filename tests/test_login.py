import asyncio
import os
import pty
import sys
import time
from contextlib import asynccontextmanager
from functools import partial

import pytest
from telethon import errors
from telethon.tl import types

from agentg import accounts, apps, log, login, paths, session
from agentg.accounts import Account
from agentg.errors import AgentgError, NotAuthorized
from agentg.login import qr_login
from agentg.session import LoginSession
from tests.conftest import read_until

PROMPT_IN_EVENT_LOOP = """
import asyncio
from agentg.terminal import ask

async def main():
    ask("Login code")

asyncio.run(main())
"""


def test_first_ctrl_c_stops_a_prompt_inside_the_event_loop():
    pid, terminal = pty.fork()
    if pid == 0:
        os.execv(sys.executable, [sys.executable, "-c", PROMPT_IN_EVENT_LOOP])

    assert b"Login code" in read_until(terminal, b"Login code", timeout=10)
    os.write(terminal, b"\x03")

    deadline = time.monotonic() + 5
    finished = 0
    while not finished and time.monotonic() < deadline:
        finished, _ = os.waitpid(pid, os.WNOHANG)
        time.sleep(0.05)
    if not finished:
        os.kill(pid, 9)
        os.waitpid(pid, 0)

    assert finished, "one Ctrl+C did not stop the prompt"


USER = types.User(id=7, username="john_test", phone="10000000007")


class FakeQR:
    url = "tg://login?token=abc"

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.recreated = 0

    async def wait(self):
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def recreate(self):
        self.recreated += 1


class FakeClient:
    def __init__(self, qr: FakeQR):
        self.qr = qr
        self.passwords = []

    async def __call__(self, request):
        raise errors.AuthKeyUnregisteredError(request=request)

    async def qr_login(self):
        return self.qr

    async def sign_in(self, *, password):
        self.passwords.append(password)
        return USER


class LoggedInClient:
    async def __call__(self, request):
        return None

    async def get_me(self):
        return USER


@pytest.mark.usefixtures("detached_log_handlers")
def test_login_into_a_session_that_is_already_logged_in_is_logged_with_its_user(monkeypatch):
    @asynccontextmanager
    async def logged_in(account, requested_app, **options):
        yield LoginSession(LoggedInClient(), account, "main", authorized=True)

    monkeypatch.setattr(login, "open_login", logged_in)
    log.setup(["login", "alice"])

    result = asyncio.run(
        login.log_in(Account("alice"), None, phone="+10000000007", code=None, password=None, qr=False)
    )

    assert result["status"] == "authorized"
    assert "event=authorized account=alice user_id=7 method=session" in paths.log_file().read_text()


class NewSessionClient:
    def __init__(self, requests: list, session_path, api_id, api_hash, **options):
        self.requests = requests

    async def connect(self):
        pass

    async def disconnect(self):
        pass

    async def __call__(self, request):
        self.requests.append(type(request).__name__)
        raise errors.AuthKeyUnregisteredError(request=request)

    async def send_code_request(self, phone):
        return types.auth.SentCode(type=types.auth.SentCodeTypeApp(length=5), phone_code_hash="hash")

    async def sign_in(self, phone=None, code=None, *, password=None, phone_code_hash=None):
        return USER


def interactive(monkeypatch) -> None:
    monkeypatch.setattr(session, "TelegramClient", partial(NewSessionClient, []))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)


def test_sending_a_code_asks_telegram_once_whether_the_session_is_logged_in(monkeypatch):
    requests = []
    monkeypatch.setattr(session, "TelegramClient", partial(NewSessionClient, requests))
    apps.add_app("main", 1, "main-hash")

    result = asyncio.run(
        login.log_in(Account("alice"), None, phone="+10000000007", code=None, password=None, qr=False)
    )

    assert result["status"] == "code_sent"
    assert requests == ["GetStateRequest"]


def test_the_app_of_an_interactive_login_cannot_be_removed_while_it_asks_for_the_phone(monkeypatch):
    apps.add_app("main", 1, "main-hash")
    interactive(monkeypatch)
    refusals = []

    def answer(question, **options):
        if question == "Phone number":
            try:
                apps.remove_app("main")
            except AgentgError as error:
                refusals.append(error.code)
            return "+10000000007"
        return "12345"

    monkeypatch.setattr(login, "ask", answer)

    result = asyncio.run(login.log_in(Account("john"), None, phone=None, code=None, password=None, qr=False))

    assert result["status"] == "authorized"
    assert refusals == ["app_in_use"]
    assert [app["name"] for app in apps.list_apps()] == ["main"]


def test_an_interactive_login_stopped_at_the_phone_prompt_leaves_no_account(monkeypatch):
    apps.add_app("main", 1, "main-hash")
    interactive(monkeypatch)

    def interrupted(question, **options):
        raise KeyboardInterrupt

    monkeypatch.setattr(login, "ask", interrupted)

    with pytest.raises(KeyboardInterrupt):
        asyncio.run(login.log_in(Account("john"), None, phone=None, code=None, password=None, qr=False))

    assert accounts.list_accounts() == []


def test_an_interactive_login_stopped_at_the_code_prompt_keeps_the_phone_it_sent_the_code_to(monkeypatch):
    apps.add_app("main", 1, "main-hash")
    interactive(monkeypatch)

    def answer(question, **options):
        if question == "Phone number":
            return "+10000000007"
        raise KeyboardInterrupt

    monkeypatch.setattr(login, "ask", answer)

    with pytest.raises(KeyboardInterrupt):
        asyncio.run(login.log_in(Account("john"), None, phone=None, code=None, password=None, qr=False))

    assert [(account["name"], account["phone"]) for account in accounts.list_accounts()] == [
        ("john", "+10000000007")
    ]


def test_a_qr_login_whose_app_was_removed_meanwhile_fails_before_showing_a_code():
    with pytest.raises(AgentgError) as error:
        asyncio.run(qr_login(LoginSession(FakeClient(FakeQR(USER)), Account("john"), "main", False), None))

    assert error.value.code == "app_not_found"
    assert accounts.list_accounts() == []


def test_expired_qr_codes_are_replaced_until_one_is_scanned():
    apps.add_app("main", 1, "main-hash")
    qr = FakeQR(TimeoutError(), TimeoutError(), USER)

    result = asyncio.run(qr_login(LoginSession(FakeClient(qr), Account("john"), "main", False), None))

    assert result["status"] == "authorized"
    assert qr.recreated == 2
    assert accounts.list_accounts()[0] | {"session": None} == {
        "name": "john",
        "default": True,
        "session": None,
        "user_id": 7,
        "username": "john_test",
        "app": "main",
        "phone": "+10000000007",
    }


def test_a_qr_code_nobody_scanned_leaves_no_account():
    apps.add_app("main", 1, "main-hash")
    qr = FakeQR(*[TimeoutError()] * login.QR_ATTEMPTS)

    with pytest.raises(AgentgError) as expired:
        asyncio.run(qr_login(LoginSession(FakeClient(qr), Account("john"), "main", False), None))

    assert expired.value.code == "qr_expired"
    assert accounts.list_accounts() == []


def test_scanned_qr_on_an_account_with_two_step_verification_uses_the_password():
    apps.add_app("main", 1, "main-hash")
    client = FakeClient(FakeQR(errors.SessionPasswordNeededError(request=None)))

    result = asyncio.run(qr_login(LoginSession(client, Account("john"), "main", False), "secret"))

    assert result["status"] == "authorized"
    assert client.passwords == ["secret"]


def test_scanned_qr_that_waits_for_the_password_keeps_its_app_for_the_password_step():
    apps.add_app("main", 1, "main-hash")
    apps.add_app("second", 2, "second-hash")
    client = FakeClient(FakeQR(errors.SessionPasswordNeededError(request=None)))

    with pytest.raises(NotAuthorized):
        asyncio.run(qr_login(LoginSession(client, Account("john"), "second", False), None))

    assert accounts.login_app(Account("john"), None) == "second"


class AppRemovingQR(FakeQR):
    def __init__(self):
        super().__init__(USER)
        self.removal = None

    async def wait(self):
        try:
            apps.remove_app("main")
        except AgentgError as error:
            self.removal = error.code
        return await super().wait()


def test_the_app_of_a_qr_login_cannot_be_removed_while_the_code_is_shown():
    apps.add_app("main", 1, "main-hash")
    qr = AppRemovingQR()

    asyncio.run(qr_login(LoginSession(FakeClient(qr), Account("john"), "main", False), None))

    assert qr.removal == "app_in_use"
    assert [app["name"] for app in apps.list_apps()] == ["main"]


def test_missing_password_without_a_terminal_says_how_to_pass_it():
    apps.add_app("main", 1, "main-hash")
    client = FakeClient(FakeQR(errors.SessionPasswordNeededError(request=None)))

    with pytest.raises(NotAuthorized) as error:
        asyncio.run(qr_login(LoginSession(client, Account("john"), "main", False), None))

    assert error.value.code == "password_required"
    assert "--password-stdin" in str(error.value)


def test_login_gives_up_when_nobody_scans(monkeypatch):
    apps.add_app("main", 1, "main-hash")
    monkeypatch.setattr(login, "QR_ATTEMPTS", 2)

    with pytest.raises(AgentgError) as error:
        asyncio.run(
            qr_login(
                LoginSession(
                    FakeClient(FakeQR(TimeoutError(), TimeoutError())), Account("john"), "main", False
                ),
                None,
            )
        )

    assert error.value.code == "qr_expired"

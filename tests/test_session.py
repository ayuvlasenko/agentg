import asyncio
import json
import threading
import time
from functools import partial

import pytest
from telethon import TelegramClient, errors
from telethon.client import users
from telethon.network import MTProtoSender
from telethon.tl import types

from agentg import accounts, apps, locks, paths, session
from agentg.accounts import Account
from agentg.errors import AgentgError, describe_error
from agentg.session import open_client, open_login


class RecordingClient:
    def __init__(self, connections: list, session_path, api_id, api_hash, **options):
        connections.append((api_id, api_hash))

    async def connect(self):
        pass

    async def __call__(self, request):
        return None

    async def disconnect(self):
        pass


def test_account_connects_through_its_own_app_after_the_default_changes(monkeypatch):
    connections = []
    monkeypatch.setattr(session, "TelegramClient", partial(RecordingClient, connections))
    alice = Account("alice")
    apps.add_app("main", 1, "main-hash")
    apps.add_app("second", 2, "second-hash")
    accounts.record_user(alice, types.User(id=1), accounts.login_app(alice, None))
    apps.set_default_app("second")

    async def connect():
        async with open_client(alice):
            pass

    asyncio.run(connect())

    assert connections == [(1, "main-hash")]


def test_login_through_another_app_is_refused_under_the_account_lock_before_connecting(monkeypatch):
    connections = []
    monkeypatch.setattr(session, "TelegramClient", partial(RecordingClient, connections))
    alice = Account("alice")
    apps.add_app("main", 1, "main-hash")
    apps.add_app("second", 2, "second-hash")
    accounts.record_user(alice, types.User(id=1), "main")

    async def connect():
        async with open_login(alice, "second"):
            pass

    with pytest.raises(AgentgError) as mismatch:
        asyncio.run(connect())

    assert mismatch.value.code == "app_mismatch"
    assert connections == []


def test_login_under_a_name_taken_in_another_case_is_refused_under_the_lock_before_connecting(monkeypatch):
    connections = []
    monkeypatch.setattr(session, "TelegramClient", partial(RecordingClient, connections))
    apps.add_app("main", 1, "main-hash")
    accounts.record_user(Account("Alice"), types.User(id=1), "main")

    async def connect():
        async with open_login(Account("alice"), None):
            pass

    with pytest.raises(AgentgError) as taken:
        asyncio.run(connect())

    assert taken.value.code == "account_name_taken"
    assert connections == []


def test_login_without_an_app_takes_the_one_a_concurrent_login_recorded(monkeypatch):
    connections = []
    monkeypatch.setattr(session, "TelegramClient", partial(RecordingClient, connections))
    alice = Account("alice")
    apps.add_app("main", 1, "main-hash")
    apps.add_app("second", 2, "second-hash")
    accounts.record_user(alice, types.User(id=1), "second")

    async def connect():
        async with open_login(alice, None) as login:
            return login.app_name

    app = asyncio.run(connect())

    assert app == "second"
    assert connections == [(2, "second-hash")]


def test_a_call_queued_behind_a_login_waits_for_it_instead_of_failing(monkeypatch):
    monkeypatch.setattr(session, "TelegramClient", partial(RecordingClient, []))
    monkeypatch.setattr(locks, "HOLD_MARGIN_SECONDS", 0)
    monkeypatch.setattr(session, "LOGIN_HOLD_SECONDS", 2)
    alice = Account("alice")
    apps.add_app("main", 1, "main-hash")
    inside = threading.Event()

    async def scan_slowly():
        async with open_login(alice, None):
            inside.set()
            await asyncio.sleep(0.3)

    login = threading.Thread(target=asyncio.run, args=(scan_slowly(),))
    login.start()
    inside.wait()

    started = time.monotonic()
    with locks.locked(alice):
        waited = time.monotonic() - started
    login.join()

    assert waited >= 0.2


class AnsweringClient:
    def __init__(self, answer: Exception, session_path, api_id, api_hash, **options):
        self.answer = answer

    async def connect(self):
        pass

    async def __call__(self, request):
        raise self.answer

    async def disconnect(self):
        pass


def test_new_session_is_bound_to_this_machine_before_its_file_appears(monkeypatch):
    bound_first = []

    class SessionWritingClient(RecordingClient):
        def __init__(self, connections: list, session_path, *args, **options):
            bound_first.append(Account("alice").binding_file.exists())
            Account("alice").session_file.write_text("auth key")

    monkeypatch.setattr(session, "TelegramClient", partial(SessionWritingClient, []))
    apps.add_app("main", 1, "main-hash")

    asyncio.run(log_in_again(Account("alice")))

    assert bound_first == [True]
    assert session.session_origin(Account("alice")) is None


def logged_in_account(monkeypatch, answer: Exception) -> Account:
    monkeypatch.setattr(session, "TelegramClient", partial(AnsweringClient, answer))
    alice = Account("alice")
    apps.add_app("main", 1, "main-hash")
    accounts.record_user(alice, types.User(id=1), "main")
    paths.sessions_dir().mkdir(parents=True)
    alice.session_file.write_text("auth key")
    session.bind_session(alice)
    return alice


async def log_in_again(account: Account) -> None:
    async with open_login(account, None, reset_if_unauthorized=True):
        pass


async def use(account: Account) -> None:
    async with open_client(account):
        pass


@pytest.mark.parametrize(
    "refusal",
    [
        errors.AuthKeyUnregisteredError(request=None),
        errors.SessionRevokedError(request=None),
        errors.UserDeactivatedError(request=None),
        errors.AuthKeyDuplicatedError(request=None),
    ],
)
def test_session_telegram_no_longer_accepts_counts_as_logged_out(monkeypatch, refusal):
    alice = logged_in_account(monkeypatch, refusal)

    with pytest.raises(AgentgError) as raised:
        asyncio.run(use(alice))
    asyncio.run(log_in_again(alice))

    assert raised.value.code == "not_authorized"
    assert not alice.session_file.exists()


@pytest.mark.parametrize(
    "failure",
    [
        errors.FloodWaitError(request=None, capture=30),
        errors.BadRequestError(request=None, message="CONNECTION_NOT_INITED"),
        ValueError("Request was unsuccessful 5 time(s)"),
        errors.AuthKeyNotFound(),
    ],
)
def test_failed_login_check_is_not_taken_for_a_logged_out_session(monkeypatch, failure):
    alice = logged_in_account(monkeypatch, failure)

    with pytest.raises(type(failure)):
        asyncio.run(use(alice))
    with pytest.raises(type(failure)):
        asyncio.run(log_in_again(alice))

    assert alice.session_file.read_text() == "auth key"


def test_command_fails_with_telegrams_own_error_when_its_server_keeps_failing(monkeypatch):
    def failing_send(sender, request, ordered=False):
        failed = asyncio.get_running_loop().create_future()
        failed.set_exception(errors.RpcCallFailError(request=request))
        return failed

    async def connected(client):
        pass

    async def at_once(seconds):
        pass

    monkeypatch.setattr(MTProtoSender, "send", failing_send)
    monkeypatch.setattr(TelegramClient, "connect", connected)
    monkeypatch.setattr(users.asyncio, "sleep", at_once)
    alice = Account("alice")
    apps.add_app("main", 1, "main-hash")
    accounts.record_user(alice, types.User(id=1), "main")

    with pytest.raises(errors.RPCError) as raised:
        asyncio.run(use(alice))

    assert describe_error(raised.value)[0]["error"] == "rpc_call_fail"


def test_session_from_another_machine_is_detected():
    account = Account("alice")
    paths.sessions_dir().mkdir(parents=True)
    account.session_file.write_text("session")

    assert session.session_origin(account) == "an unknown machine"

    session.bind_session(account)
    assert session.session_origin(account) is None

    account.binding_file.write_text(json.dumps({"machine_id": "other", "hostname": "macbook"}))
    assert session.session_origin(account) == "macbook"


class LogOutClient(RecordingClient):
    def __init__(self, confirmed: bool, session_path, api_id, api_hash, **options):
        self.confirmed = confirmed

    async def log_out(self):
        return self.confirmed


def logged_in_account_that_logs_out(monkeypatch, confirmed: bool) -> Account:
    alice = logged_in_account(monkeypatch, errors.AuthKeyUnregisteredError(request=None))
    monkeypatch.setattr(session, "TelegramClient", partial(LogOutClient, confirmed))
    return alice


def test_failed_log_out_keeps_the_session_for_a_retry(monkeypatch):
    alice = logged_in_account_that_logs_out(monkeypatch, confirmed=False)

    with pytest.raises(AgentgError) as refused:
        asyncio.run(session.remove_account(alice))

    assert refused.value.code == "logout_failed"
    assert alice.session_file.exists()
    assert accounts.list_accounts()[0]["name"] == "alice"


def test_confirmed_log_out_removes_the_account_but_keeps_its_lock_file(monkeypatch):
    alice = logged_in_account_that_logs_out(monkeypatch, confirmed=True)

    logged_out = asyncio.run(session.remove_account(alice))

    assert logged_out is True
    assert not alice.session_file.exists()
    assert alice.lock_file.exists()
    assert accounts.list_accounts() == []


def test_removing_a_logged_out_session_deletes_it_without_logging_out(monkeypatch):
    alice = logged_in_account(monkeypatch, errors.AuthKeyUnregisteredError(request=None))

    logged_out = asyncio.run(session.remove_account(alice))

    assert logged_out is False
    assert not alice.session_file.exists()
    assert accounts.list_accounts() == []


def test_session_telegram_does_not_recognize_is_removed_without_a_log_out(monkeypatch):
    alice = logged_in_account(monkeypatch, errors.AuthKeyNotFound())

    logged_out = asyncio.run(session.remove_account(alice))

    assert logged_out is False
    assert not alice.session_file.exists()

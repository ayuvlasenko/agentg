import asyncio
import threading
import time
from functools import partial

import pytest
from telethon.tl import types

from agentg import accounts, session
from agentg.accounts import Account
from agentg.errors import AgentgError
from agentg.session import open_client, open_login


class RecordingClient:
    def __init__(self, connections: list, session_path, api_id, api_hash, **options):
        connections.append((api_id, api_hash))

    async def connect(self):
        pass

    async def is_user_authorized(self):
        return True

    async def disconnect(self):
        pass


def test_account_connects_through_its_own_app_after_the_default_changes(monkeypatch):
    connections = []
    monkeypatch.setattr(session, "TelegramClient", partial(RecordingClient, connections))
    alice = Account("alice")
    accounts.add_app("main", 1, "main-hash")
    accounts.add_app("second", 2, "second-hash")
    accounts.record_user(alice, types.User(id=1), accounts.login_app(alice, None))
    accounts.set_default_app("second")

    async def connect():
        async with open_client(alice):
            pass

    asyncio.run(connect())

    assert connections == [(1, "main-hash")]


def test_login_through_another_app_is_refused_under_the_account_lock_before_connecting(monkeypatch):
    connections = []
    monkeypatch.setattr(session, "TelegramClient", partial(RecordingClient, connections))
    alice = Account("alice")
    accounts.add_app("main", 1, "main-hash")
    accounts.add_app("second", 2, "second-hash")
    accounts.record_user(alice, types.User(id=1), "main")

    async def connect():
        async with open_login(alice, "second"):
            pass

    with pytest.raises(AgentgError) as mismatch:
        asyncio.run(connect())

    assert mismatch.value.code == "app_mismatch"
    assert connections == []


def test_login_without_an_app_takes_the_one_a_concurrent_login_recorded(monkeypatch):
    connections = []
    monkeypatch.setattr(session, "TelegramClient", partial(RecordingClient, connections))
    alice = Account("alice")
    accounts.add_app("main", 1, "main-hash")
    accounts.add_app("second", 2, "second-hash")
    accounts.record_user(alice, types.User(id=1), "second")

    async def connect():
        async with open_login(alice, None) as (_, app):
            return app

    app = asyncio.run(connect())

    assert app == "second"
    assert connections == [(2, "second-hash")]


def test_a_call_queued_behind_a_login_waits_for_it_instead_of_failing(monkeypatch):
    monkeypatch.setattr(session, "TelegramClient", partial(RecordingClient, []))
    monkeypatch.setattr(accounts, "HOLD_MARGIN_SECONDS", 0)
    monkeypatch.setattr(session, "LOGIN_HOLD_SECONDS", 2)
    alice = Account("alice")
    accounts.add_app("main", 1, "main-hash")
    inside = threading.Event()

    async def scan_slowly():
        async with open_login(alice, None):
            inside.set()
            await asyncio.sleep(0.3)

    login = threading.Thread(target=asyncio.run, args=(scan_slowly(),))
    login.start()
    inside.wait()

    started = time.monotonic()
    with accounts.locked(alice):
        waited = time.monotonic() - started
    login.join()

    assert waited >= 0.2

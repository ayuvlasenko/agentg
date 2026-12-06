import json
import os
import subprocess
import threading
import time

import pytest

from agentg import locks
from agentg.accounts import Account
from agentg.errors import AccountBusy


def test_call_waits_while_the_holder_is_within_its_expected_end():
    account = Account("alice")
    acquired = threading.Event()

    def hold():
        with locks.locked(account, hold_seconds=1):
            acquired.set()
            time.sleep(0.5)

    holder = threading.Thread(target=hold)
    holder.start()
    acquired.wait()
    started = time.monotonic()

    with locks.locked(account):
        waited = time.monotonic() - started
    holder.join()

    assert waited >= 0.4
    assert account.lock_file.read_text() == ""


def test_call_gives_up_when_the_holder_runs_past_its_expected_end(monkeypatch):
    monkeypatch.setattr(locks, "HOLD_MARGIN_SECONDS", 0)
    account = Account("alice")

    with locks.locked(account, hold_seconds=0.2):
        with pytest.raises(AccountBusy) as error:
            with locks.locked(account):
                pass

    holder = error.value.details["holder"]
    assert holder["pid"] == os.getpid()
    assert set(holder) == {"pid", "command", "expected_end"}


def test_record_of_a_dead_holder_is_ignored(monkeypatch):
    monkeypatch.setattr(locks, "UNKNOWN_HOLDER_WAIT_SECONDS", 0.2)
    account = Account("alice")
    finished = subprocess.Popen(["true"])
    finished.wait()

    with locks.locked(account, hold_seconds=60):
        account.lock_file.write_text(json.dumps({"pid": finished.pid, "command": "", "deadline": 0}))
        with pytest.raises(AccountBusy) as error:
            with locks.locked(account):
                pass

    assert error.value.details["holder"] is None


def test_call_for_several_accounts_holds_none_of_them_while_one_is_busy(monkeypatch):
    monkeypatch.setattr(locks, "HOLD_MARGIN_SECONDS", 0)
    alice, bob = Account("alice"), Account("bob")
    bob_held, bob_released, found_bob_busy = threading.Event(), threading.Event(), threading.Event()
    deadlines = {}
    lock_all = locks._lock_all

    def lock_all_and_tell_of_a_busy_one(locks):
        busy = lock_all(locks)
        if busy is not None:
            found_bob_busy.set()
        return busy

    monkeypatch.setattr(locks, "_lock_all", lock_all_and_tell_of_a_busy_one)

    def hold_bob():
        with locks.locked(bob, hold_seconds=5):
            bob_held.set()
            bob_released.wait()

    def hold_both():
        with locks.locked(alice, bob, hold_seconds=5):
            deadlines.update(
                {
                    account.name: json.loads(account.lock_file.read_text())["deadline"]
                    for account in (alice, bob)
                }
            )

    holder = threading.Thread(target=hold_bob)
    holder.start()
    bob_held.wait()
    scenario = threading.Thread(target=hold_both)
    scenario.start()
    found_bob_busy.wait()

    started = time.monotonic()
    with locks.locked(alice, hold_seconds=1):
        alice_waited = time.monotonic() - started
    released_at = time.time()
    bob_released.set()
    holder.join()
    scenario.join()

    assert alice_waited < 2 * locks.LOCK_RETRY_SECONDS
    assert deadlines["alice"] >= released_at + 5
    assert deadlines["bob"] >= released_at + 5
    assert alice.lock_file.read_text() == bob.lock_file.read_text() == ""

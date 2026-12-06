import json
import os
import subprocess
import threading
import time

import pytest
from telethon.tl import types

from agentg import accounts
from agentg.accounts import Account
from agentg.errors import AccountBusy, AgentgError


def test_first_logged_in_account_becomes_default_and_list_shows_login_details():
    alice, bob = Account("alice"), Account("bob")
    accounts.record_phone(alice, "+10000000001", "main")
    accounts.record_user(bob, types.User(id=42, username="bob_test", phone="10000000002"), "second")

    listed = accounts.list_accounts()

    assert listed == [
        {"name": "alice", "default": False, "session": False, "phone": "+10000000001", "app": "main"},
        {
            "name": "bob",
            "default": True,
            "session": False,
            "user_id": 42,
            "username": "bob_test",
            "app": "second",
            "phone": "+10000000002",
        },
    ]


def test_account_is_resolved_by_name_or_default():
    accounts.record_phone(Account("alice"), "+10000000001", "main")
    accounts.record_phone(Account("bob"), "+10000000002", "main")
    accounts.set_default("bob")

    assert accounts.resolve_account(None) == Account("bob")
    assert accounts.resolve_account("alice") == Account("alice")
    with pytest.raises(AgentgError, match="does not exist"):
        accounts.resolve_account("carol")


def test_an_empty_account_name_never_means_the_default():
    accounts.record_user(Account("alice"), types.User(id=1), "main")

    with pytest.raises(AgentgError) as resolved:
        accounts.resolve_account("")
    with pytest.raises(AgentgError) as made_default:
        accounts.set_default("")

    assert resolved.value.code == made_default.value.code == "invalid_account_name"
    assert accounts.load_config()["default_account"] == "alice"


def test_forgetting_the_default_account_moves_default_to_another():
    alice, bob = Account("alice"), Account("bob")
    accounts.record_user(alice, types.User(id=1, phone="10000000001"), "main")
    accounts.record_user(bob, types.User(id=2, phone="10000000002"), "main")
    accounts.sessions_dir().mkdir(parents=True)
    alice.session_file.write_text("session")

    accounts.forget_account(alice)

    assert not alice.session_file.exists()
    assert accounts.load_config()["default_account"] == "bob"


def test_account_names_are_safe_file_names():
    with pytest.raises(AgentgError, match="letters, digits"):
        accounts.account_named("../alice")


def test_account_name_that_differs_from_a_known_one_only_in_case_is_refused():
    accounts.record_user(Account("Alice"), types.User(id=1), "main")

    with pytest.raises(AgentgError) as raised:
        accounts.refuse_a_name_taken_in_another_case(Account("alice"))
    accounts.refuse_a_name_taken_in_another_case(Account("Alice"))
    accounts.refuse_a_name_taken_in_another_case(Account("bob"))

    assert raised.value.code == "account_name_taken"


def test_new_accounts_log_in_through_the_default_app_and_keep_their_own():
    alice, bob = Account("alice"), Account("bob")
    accounts.add_app("main", 1, "main-hash")
    accounts.add_app("second", 2, "second-hash")

    accounts.record_user(alice, types.User(id=1), accounts.login_app(alice, None))
    accounts.set_default_app("second")

    assert accounts.login_app(alice, None) == "main"
    assert accounts.login_app(bob, None) == "second"
    assert accounts.account_app(alice) == "main"
    assert accounts.app_credentials("main") == accounts.App(1, "main-hash")


def test_known_account_refuses_another_app_from_its_first_login_step():
    alice = Account("alice")
    accounts.add_app("main", 1, "main-hash")
    accounts.add_app("second", 2, "second-hash")
    accounts.record_phone(alice, "+10000000001", accounts.login_app(alice, "second"))

    kept = accounts.login_app(alice, None)
    with pytest.raises(AgentgError) as mismatch:
        accounts.login_app(alice, "main")

    assert kept == "second"
    assert mismatch.value.code == "app_mismatch"
    assert mismatch.value.details == {"app": "second"}
    assert "agentg account remove alice" in str(mismatch.value)


def test_choosing_the_login_app_leaves_no_account_behind():
    alice = Account("alice")
    accounts.add_app("main", 1, "main-hash")
    accounts.add_app("second", 2, "second-hash")

    accounts.login_app(alice, None)
    other = accounts.login_app(alice, "second")
    accounts.remove_app("main")

    assert other == "second"
    assert accounts.list_accounts() == []


def test_login_needs_a_stored_app():
    with pytest.raises(AgentgError, match="my.telegram.org") as no_app:
        accounts.login_app(Account("alice"), None)
    accounts.add_app("main", 1, "main-hash")
    with pytest.raises(AgentgError) as unknown:
        accounts.login_app(Account("alice"), "other")

    assert no_app.value.code == "no_app"
    assert unknown.value.code == "app_not_found"


def test_first_app_becomes_the_default_and_the_list_names_its_accounts_without_the_hash():
    assert accounts.add_app("main", 1, "main-hash") == {"app": "main", "api_id": 1, "default": True}
    assert accounts.add_app("second", 2, "second-hash") == {"app": "second", "api_id": 2, "default": False}
    accounts.record_user(Account("alice"), types.User(id=1), "second")

    listed = accounts.list_apps()

    assert listed == [
        {"name": "main", "api_id": 1, "default": True, "accounts": []},
        {"name": "second", "api_id": 2, "default": False, "accounts": ["alice"]},
    ]


def test_an_app_name_is_taken_once_and_the_refusal_names_its_accounts():
    accounts.add_app("main", 1, "main-hash")
    accounts.add_app("second", 2, "second-hash")
    accounts.record_user(Account("alice"), types.User(id=1), "main")

    with pytest.raises(AgentgError) as used:
        accounts.add_app("main", 3, "other-hash")
    with pytest.raises(AgentgError) as unused:
        accounts.add_app("second", 3, "other-hash")
    with pytest.raises(AgentgError) as invalid:
        accounts.add_app("my app", 3, "other-hash")

    assert used.value.code == unused.value.code == "app_exists"
    assert used.value.details == {"accounts": ["alice"]}
    assert "remove its accounts (alice), then run: agentg app remove main" in str(used.value)
    assert str(unused.value).endswith("To replace it, run: agentg app remove second")
    assert invalid.value.code == "invalid_app_name"
    assert [app["api_id"] for app in accounts.list_apps()] == [1, 2]


def test_app_in_use_is_kept_and_removing_the_default_app_moves_the_default():
    accounts.add_app("main", 1, "main-hash")
    accounts.add_app("second", 2, "second-hash")
    accounts.record_user(Account("alice"), types.User(id=1), "second")

    with pytest.raises(AgentgError) as in_use:
        accounts.remove_app("second")
    accounts.remove_app("main")

    assert in_use.value.code == "app_in_use"
    assert in_use.value.details == {"accounts": ["alice"]}
    assert accounts.list_apps() == [{"name": "second", "api_id": 2, "default": True, "accounts": ["alice"]}]


def test_call_waits_while_the_holder_is_within_its_expected_end():
    account = Account("alice")
    acquired = threading.Event()

    def hold():
        with accounts.locked(account, hold_seconds=1):
            acquired.set()
            time.sleep(0.5)

    holder = threading.Thread(target=hold)
    holder.start()
    acquired.wait()
    started = time.monotonic()

    with accounts.locked(account):
        waited = time.monotonic() - started
    holder.join()

    assert waited >= 0.4
    assert account.lock_file.read_text() == ""


def test_call_gives_up_when_the_holder_runs_past_its_expected_end(monkeypatch):
    monkeypatch.setattr(accounts, "HOLD_MARGIN_SECONDS", 0)
    account = Account("alice")

    with accounts.locked(account, hold_seconds=0.2):
        with pytest.raises(AccountBusy) as error:
            with accounts.locked(account):
                pass

    holder = error.value.details["holder"]
    assert holder["pid"] == os.getpid()
    assert set(holder) == {"pid", "command", "expected_end"}


def test_record_of_a_dead_holder_is_ignored(monkeypatch):
    monkeypatch.setattr(accounts, "UNKNOWN_HOLDER_WAIT_SECONDS", 0.2)
    account = Account("alice")
    finished = subprocess.Popen(["true"])
    finished.wait()

    with accounts.locked(account, hold_seconds=60):
        account.lock_file.write_text(json.dumps({"pid": finished.pid, "command": "", "deadline": 0}))
        with pytest.raises(AccountBusy) as error:
            with accounts.locked(account):
                pass

    assert error.value.details["holder"] is None


def test_session_from_another_machine_is_detected():
    account = Account("alice")
    accounts.sessions_dir().mkdir(parents=True)
    account.session_file.write_text("session")

    assert accounts.session_origin(account) == "an unknown machine"

    accounts.bind_session(account)
    assert accounts.session_origin(account) is None

    account.binding_file.write_text(json.dumps({"machine_id": "other", "hostname": "macbook"}))
    assert accounts.session_origin(account) == "macbook"


def test_parallel_config_writers_keep_both_entries():
    alice, bob = Account("alice"), Account("bob")
    inside = threading.Event()

    def slow_writer():
        with accounts.editing_config() as config:
            inside.set()
            time.sleep(0.3)
            config["accounts"]["alice"] = {"user_id": 1}

    writer = threading.Thread(target=slow_writer)
    writer.start()
    inside.wait()
    accounts.record_user(bob, types.User(id=2), "main")
    writer.join()

    assert set(accounts.load_config()["accounts"]) == {alice.name, bob.name}


def test_removing_the_default_skips_accounts_that_never_finished_logging_in():
    alice, bob, carol = Account("alice"), Account("bob"), Account("carol")
    accounts.record_user(alice, types.User(id=1), "main")
    accounts.record_phone(bob, "+10000000002", "main")
    accounts.record_user(carol, types.User(id=3), "main")

    accounts.forget_account(alice)

    assert accounts.load_config()["default_account"] == "carol"


def test_call_for_several_accounts_holds_none_of_them_while_one_is_busy(monkeypatch):
    monkeypatch.setattr(accounts, "HOLD_MARGIN_SECONDS", 0)
    alice, bob = Account("alice"), Account("bob")
    bob_held, bob_released, found_bob_busy = threading.Event(), threading.Event(), threading.Event()
    deadlines = {}
    lock_all = accounts._lock_all

    def lock_all_and_tell_of_a_busy_one(locks):
        busy = lock_all(locks)
        if busy is not None:
            found_bob_busy.set()
        return busy

    monkeypatch.setattr(accounts, "_lock_all", lock_all_and_tell_of_a_busy_one)

    def hold_bob():
        with accounts.locked(bob, hold_seconds=5):
            bob_held.set()
            bob_released.wait()

    def hold_both():
        with accounts.locked(alice, bob, hold_seconds=5):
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
    with accounts.locked(alice, hold_seconds=1):
        alice_waited = time.monotonic() - started
    released_at = time.time()
    bob_released.set()
    holder.join()
    scenario.join()

    assert alice_waited < 2 * accounts.LOCK_RETRY_SECONDS
    assert deadlines["alice"] >= released_at + 5
    assert deadlines["bob"] >= released_at + 5
    assert alice.lock_file.read_text() == bob.lock_file.read_text() == ""

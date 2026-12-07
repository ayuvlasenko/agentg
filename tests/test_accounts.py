import pytest
from telethon.tl import types

from agentg import accounts, apps
from agentg.accounts import Account
from agentg.apps import App
from agentg.config import load_config
from agentg.errors import AgentgError
from agentg.paths import sessions_dir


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
    assert load_config()["default_account"] == "alice"


def test_forgetting_the_default_account_moves_default_to_another():
    alice, bob = Account("alice"), Account("bob")
    accounts.record_user(alice, types.User(id=1, phone="10000000001"), "main")
    accounts.record_user(bob, types.User(id=2, phone="10000000002"), "main")
    sessions_dir().mkdir(parents=True)
    alice.session_file.write_text("session")

    accounts.forget_account(alice)

    assert not alice.session_file.exists()
    assert load_config()["default_account"] == "bob"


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
    apps.add_app("main", 1, "main-hash")
    apps.add_app("second", 2, "second-hash")

    accounts.record_user(alice, types.User(id=1), accounts.login_app(alice, None))
    apps.set_default_app("second")

    assert accounts.login_app(alice, None) == "main"
    assert accounts.login_app(bob, None) == "second"
    assert accounts.app_of(alice) == App(1, "main-hash")


def test_known_account_refuses_another_app_from_its_first_login_step():
    alice = Account("alice")
    apps.add_app("main", 1, "main-hash")
    apps.add_app("second", 2, "second-hash")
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
    apps.add_app("main", 1, "main-hash")
    apps.add_app("second", 2, "second-hash")

    accounts.login_app(alice, None)
    other = accounts.login_app(alice, "second")
    apps.remove_app("main")

    assert other == "second"
    assert accounts.list_accounts() == []


def test_login_needs_a_stored_app():
    with pytest.raises(AgentgError, match="my.telegram.org") as no_app:
        accounts.login_app(Account("alice"), None)
    apps.add_app("main", 1, "main-hash")
    with pytest.raises(AgentgError) as unknown:
        accounts.login_app(Account("alice"), "other")

    assert no_app.value.code == "no_app"
    assert unknown.value.code == "app_not_found"


def test_removing_the_default_skips_accounts_that_never_finished_logging_in():
    alice, bob, carol = Account("alice"), Account("bob"), Account("carol")
    accounts.record_user(alice, types.User(id=1), "main")
    accounts.record_phone(bob, "+10000000002", "main")
    accounts.record_user(carol, types.User(id=3), "main")

    accounts.forget_account(alice)

    assert load_config()["default_account"] == "carol"


def test_a_login_undone_after_its_account_was_made_default_moves_the_default_on():
    apps.add_app("main", 1, "main-hash")
    accounts.record_user(Account("bob"), types.User(id=2), "main")

    with pytest.raises(KeyboardInterrupt):
        with accounts.app_reserved(Account("john"), "main"):
            accounts.set_default("john")
            raise KeyboardInterrupt

    assert load_config()["default_account"] == "bob"
    assert [account["name"] for account in accounts.list_accounts()] == ["bob"]

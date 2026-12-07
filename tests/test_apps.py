import pytest
from telethon.tl import types

from agentg import accounts, apps
from agentg.accounts import Account
from agentg.errors import AgentgError


def test_first_app_becomes_the_default_and_the_list_names_its_accounts_without_the_hash():
    assert apps.add_app("main", 1, "main-hash") == {"app": "main", "api_id": 1, "default": True}
    assert apps.add_app("second", 2, "second-hash") == {"app": "second", "api_id": 2, "default": False}
    accounts.record_user(Account("alice"), types.User(id=1), "second")

    listed = apps.list_apps()

    assert listed == [
        {"name": "main", "api_id": 1, "default": True, "accounts": []},
        {"name": "second", "api_id": 2, "default": False, "accounts": ["alice"]},
    ]


def test_an_app_name_is_taken_once_and_the_refusal_names_its_accounts():
    apps.add_app("main", 1, "main-hash")
    apps.add_app("second", 2, "second-hash")
    accounts.record_user(Account("alice"), types.User(id=1), "main")

    with pytest.raises(AgentgError) as used:
        apps.add_app("main", 3, "other-hash")
    with pytest.raises(AgentgError) as unused:
        apps.add_app("second", 3, "other-hash")
    with pytest.raises(AgentgError) as invalid:
        apps.add_app("my app", 3, "other-hash")

    assert used.value.code == unused.value.code == "app_exists"
    assert used.value.details == {"accounts": ["alice"]}
    assert "remove its accounts (alice), then run: agentg app remove main" in str(used.value)
    assert str(unused.value).endswith("To replace it, run: agentg app remove second")
    assert invalid.value.code == "invalid_app_name"
    assert [app["api_id"] for app in apps.list_apps()] == [1, 2]


def test_app_in_use_is_kept_and_removing_the_default_app_moves_the_default():
    apps.add_app("main", 1, "main-hash")
    apps.add_app("second", 2, "second-hash")
    accounts.record_user(Account("alice"), types.User(id=1), "second")

    with pytest.raises(AgentgError) as in_use:
        apps.remove_app("second")
    apps.remove_app("main")

    assert in_use.value.code == "app_in_use"
    assert in_use.value.details == {"accounts": ["alice"]}
    assert apps.list_apps() == [{"name": "second", "api_id": 2, "default": True, "accounts": ["alice"]}]

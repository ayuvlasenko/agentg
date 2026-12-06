from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from telethon.tl import types

from agentg import apps
from agentg.apps import App
from agentg.config import check_local_name, editing_config, load_config
from agentg.errors import AgentgError
from agentg.paths import sessions_dir

NO_APP_MESSAGE = (
    "No Telegram app is stored. Create an app at https://my.telegram.org "
    "and run: agentg app add main --api-id <id> --api-hash <hash>"
)


@dataclass(frozen=True)
class Account:
    name: str

    @property
    def session_base(self) -> Path:
        return sessions_dir() / self.name

    @property
    def session_file(self) -> Path:
        return sessions_dir() / f"{self.name}.session"

    @property
    def session_files(self) -> list[Path]:
        journal = sessions_dir() / f"{self.name}.session-journal"
        return [self.session_file, journal, self.binding_file, self.pending_login_file]

    @property
    def binding_file(self) -> Path:
        return sessions_dir() / f"{self.name}.machine.json"

    @property
    def pending_login_file(self) -> Path:
        return sessions_dir() / f"{self.name}.login.json"

    @property
    def lock_file(self) -> Path:
        return sessions_dir() / f"{self.name}.lock"


def account_named(name: str) -> Account:
    check_local_name(name, "account")
    return Account(name)


def refuse_a_name_taken_in_another_case(account: Account) -> None:
    for known in load_config()["accounts"]:
        if known != account.name and known.casefold() == account.name.casefold():
            raise AgentgError(
                "account_name_taken",
                f"Account {known!r} exists, and a name that differs from it only in case would share "
                f"its session on a disk that ignores case. Use {known!r} or another name",
            )


def resolve_account(name: str | None) -> Account:
    return Account(_existing_account(load_config(), name))


def _existing_account(config: dict, name: str | None) -> str:
    if name is None:
        name = config["default_account"]
        if name is None:
            raise AgentgError("no_account", "No account is logged in. Run: agentg login <name>")
    else:
        check_local_name(name, "account")
    if name not in config["accounts"]:
        raise AgentgError("account_not_found", f"Account {name!r} does not exist. Run: agentg login {name}")
    return name


def login_app(account: Account, requested: str | None) -> str:
    config = load_config()
    if requested is not None:
        apps.require_app(config, requested)
    current = config["accounts"].get(account.name, {}).get("app")
    if current is not None and requested not in (None, current):
        raise AgentgError(
            "app_mismatch",
            f"Account {account.name!r} logs in through app {current!r}. To move it to {requested!r}, "
            f"run: agentg account remove {account.name}, "
            f"then agentg login {account.name} --app {requested}",
            app=current,
        )
    chosen = current or requested or config["default_app"]
    if chosen is None:
        raise AgentgError("no_app", NO_APP_MESSAGE)
    return chosen


def app_of(account: Account) -> App:
    return apps.credentials(load_config()["accounts"][account.name]["app"])


def record_phone(account: Account, phone: str, app_name: str) -> None:
    with editing_config() as config:
        entry = config["accounts"].setdefault(account.name, {})
        entry |= {"phone": phone, "app": app_name}


def record_app(account: Account, app_name: str) -> bool:
    with editing_config() as config:
        apps.require_app(config, app_name)
        created = account.name not in config["accounts"]
        config["accounts"].setdefault(account.name, {})["app"] = app_name
        return created


@contextmanager
def app_reserved(account: Account, app_name: str) -> Iterator[None]:
    created = record_app(account, app_name)
    try:
        yield
    except BaseException:
        if created:
            with editing_config() as config:
                if config["accounts"].get(account.name) == {"app": app_name}:
                    _drop_entry(config, account.name)
        raise


def record_user(account: Account, user: types.User, app_name: str) -> None:
    with editing_config() as config:
        entry = config["accounts"].setdefault(account.name, {})
        entry |= {"user_id": user.id, "username": user.username, "app": app_name}
        if user.phone:
            entry["phone"] = f"+{user.phone}"
        if config["default_account"] is None:
            config["default_account"] = account.name


def list_accounts() -> list[dict]:
    config = load_config()
    return [
        {
            "name": name,
            "default": name == config["default_account"],
            "session": Account(name).session_file.exists(),
            **{key: value for key, value in entry.items() if value is not None},
        }
        for name, entry in config["accounts"].items()
    ]


def set_default(name: str) -> None:
    with editing_config() as config:
        config["default_account"] = _existing_account(config, name)


def delete_session(account: Account) -> None:
    for path in account.session_files:
        path.unlink(missing_ok=True)


def forget_account(account: Account) -> None:
    delete_session(account)
    with editing_config() as config:
        _drop_entry(config, account.name)


def _drop_entry(config: dict, name: str) -> None:
    config["accounts"].pop(name, None)
    if config["default_account"] == name:
        logged_in = (other for other, entry in config["accounts"].items() if "user_id" in entry)
        config["default_account"] = next(logged_in, None)

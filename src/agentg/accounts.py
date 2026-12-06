import fcntl
import json
import os
import platform
import re
import socket
import subprocess
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

from telethon.tl import types

from agentg import log
from agentg.errors import AccountBusy, AgentgError

HOLD_MARGIN_SECONDS = 30
UNKNOWN_HOLDER_WAIT_SECONDS = 60
LOCK_RETRY_SECONDS = 0.2
LOCAL_NAME = re.compile(r"[A-Za-z0-9_-]+")
NO_APP_MESSAGE = (
    "No Telegram app is stored. Create an app at https://my.telegram.org "
    "and run: agentg app add main --api-id <id> --api-hash <hash>"
)


def config_file() -> Path:
    return _xdg_dir("XDG_CONFIG_HOME", ".config") / "agentg" / "config.json"


def sessions_dir() -> Path:
    return _xdg_dir("XDG_DATA_HOME", ".local/share") / "agentg" / "sessions"


def downloads_dir() -> Path:
    return _xdg_dir("XDG_CACHE_HOME", ".cache") / "agentg" / "downloads"


def _xdg_dir(variable: str, fallback: str) -> Path:
    return Path(os.environ.get(variable) or Path.home() / fallback)


@dataclass(frozen=True)
class App:
    api_id: int
    api_hash: str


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


def load_config() -> dict:
    path = config_file()
    stored = json.loads(path.read_text()) if path.exists() else {}
    return {"apps": {}, "default_app": None, "default_account": None, "accounts": {}} | stored


@contextmanager
def editing_config() -> Iterator[dict]:
    path = config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        config = load_config()
        yield config
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(config, indent=2) + "\n")
        temporary.replace(path)


def add_app(name: str, api_id: int, api_hash: str) -> dict:
    with editing_config() as config:
        _refuse_taken_app_name(config, name)
        config["apps"][name] = {"api_id": api_id, "api_hash": api_hash}
        config["default_app"] = config["default_app"] or name
        return {"app": name, "api_id": api_id, "default": config["default_app"] == name}


def check_new_app_name(name: str) -> None:
    _refuse_taken_app_name(load_config(), name)


def _refuse_taken_app_name(config: dict, name: str) -> None:
    _check_local_name(name, "app")
    if name in config["apps"]:
        users = _accounts_using(config, name)
        removal = f"remove its accounts ({', '.join(users)}), then " if users else ""
        raise AgentgError(
            "app_exists",
            f"App {name!r} already exists. To replace it, {removal}run: agentg app remove {name}",
            accounts=users,
        )


def list_apps() -> list[dict]:
    config = load_config()
    return [
        {
            "name": name,
            "api_id": app["api_id"],
            "default": name == config["default_app"],
            "accounts": _accounts_using(config, name),
        }
        for name, app in config["apps"].items()
    ]


def set_default_app(name: str) -> None:
    with editing_config() as config:
        _require_app(config, name)
        config["default_app"] = name


def remove_app(name: str) -> None:
    with editing_config() as config:
        _require_app(config, name)
        users = _accounts_using(config, name)
        if users:
            raise AgentgError(
                "app_in_use",
                f"App {name!r} is the app of {', '.join(users)}. Remove these accounts first.",
                accounts=users,
            )
        del config["apps"][name]
        if config["default_app"] == name:
            config["default_app"] = next(iter(config["apps"]), None)


def login_app(account: Account, requested: str | None) -> str:
    config = load_config()
    if requested is not None:
        _require_app(config, requested)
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


def account_app(account: Account) -> str:
    return load_config()["accounts"][account.name]["app"]


def app_credentials(name: str) -> App:
    config = load_config()
    _require_app(config, name)
    app = config["apps"][name]
    return App(app["api_id"], app["api_hash"])


def _accounts_using(config: dict, app_name: str) -> list[str]:
    return [name for name, entry in config["accounts"].items() if entry.get("app") == app_name]


def _require_app(config: dict, name: str) -> None:
    if name not in config["apps"]:
        raise AgentgError(
            "app_not_found",
            f"App {name!r} does not exist. Run: agentg app add {name} --api-id <id> --api-hash <hash>",
        )


def _check_local_name(name: str, kind: str) -> None:
    if not LOCAL_NAME.fullmatch(name):
        raise AgentgError(
            f"invalid_{kind}_name", f"{kind.capitalize()} names may contain only letters, digits, '_' and '-'"
        )


def account_named(name: str) -> Account:
    _check_local_name(name, "account")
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
        _check_local_name(name, "account")
    if name not in config["accounts"]:
        raise AgentgError("account_not_found", f"Account {name!r} does not exist. Run: agentg login {name}")
    return name


def record_phone(account: Account, phone: str, app_name: str) -> None:
    with editing_config() as config:
        entry = config["accounts"].setdefault(account.name, {})
        entry |= {"phone": phone, "app": app_name}


def record_app(account: Account, app_name: str) -> None:
    with editing_config() as config:
        config["accounts"].setdefault(account.name, {})["app"] = app_name


def record_user(account: Account, user: types.User, app_name: str) -> None:
    with editing_config() as config:
        entry = config["accounts"].setdefault(account.name, {})
        entry |= {"user_id": user.id, "username": user.username, "app": app_name}
        if user.phone:
            entry["phone"] = f"+{user.phone}"
        if config["default_account"] is None:
            config["default_account"] = account.name


def record_skill_folder(folder: Path) -> None:
    with editing_config() as config:
        config["skill_folders"] = sorted({*config.get("skill_folders", []), str(folder)})


def forget_skill_folders(folders: set[Path]) -> None:
    with editing_config() as config:
        config["skill_folders"] = sorted(
            {*config.get("skill_folders", [])} - {str(folder) for folder in folders}
        )


def skill_folders() -> list[Path]:
    return [Path(folder) for folder in load_config().get("skill_folders", [])]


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
        config["accounts"].pop(account.name, None)
        if config["default_account"] == account.name:
            logged_in = (name for name, entry in config["accounts"].items() if "user_id" in entry)
            config["default_account"] = next(logged_in, None)


@contextmanager
def locked(*held: Account, hold_seconds: float = 0) -> Iterator[None]:
    sessions_dir().mkdir(parents=True, exist_ok=True)
    unknown_holder_deadline = time.time() + UNKNOWN_HOLDER_WAIT_SECONDS
    with ExitStack() as opened:
        locks = {account: opened.enter_context(_open_lock(account)) for account in held}
        started = time.monotonic()
        holders: dict[Account, dict | None] = {}
        while (busy := _lock_all(locks)) is not None:
            holder = holders[busy] = _read_holder(busy) or holders.get(busy)
            deadline = holder["deadline"] if holder else unknown_holder_deadline
            if time.time() >= deadline:
                log.note("account_busy", account=busy.name, holder_pid=holder and holder["pid"])
                raise AccountBusy(
                    "account_busy",
                    f"Account {busy.name!r} is held by another agentg call past its expected end. "
                    "Retry later.",
                    holder=_describe_holder(holder),
                )
            time.sleep(LOCK_RETRY_SECONDS)

        waited = time.monotonic() - started
        if waited >= LOCK_RETRY_SECONDS:
            for account, holder in holders.items():
                log.note(
                    "lock_waited", account=account.name, took=waited, holder_pid=holder and holder["pid"]
                )
        for lock in locks.values():
            _write_holder(lock, hold_seconds)
        try:
            yield
        finally:
            for lock in locks.values():
                lock.seek(0)
                lock.truncate()


def _open_lock(account: Account) -> TextIO:
    return os.fdopen(os.open(account.lock_file, os.O_RDWR | os.O_CREAT, 0o600), "r+")


def _lock_all(locks: dict[Account, TextIO]) -> Account | None:
    taken = []
    for account, lock in locks.items():
        if not _try_lock(lock):
            for earlier in taken:
                fcntl.flock(earlier, fcntl.LOCK_UN)
            return account
        taken.append(lock)
    return None


def _try_lock(lock: TextIO) -> bool:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _write_holder(lock: TextIO, hold_seconds: float) -> None:
    holder = {
        "pid": os.getpid(),
        "command": log.command_line(),
        "deadline": time.time() + hold_seconds + HOLD_MARGIN_SECONDS,
    }
    lock.seek(0)
    lock.truncate()
    lock.write(json.dumps(holder))
    lock.flush()


def _read_holder(account: Account) -> dict | None:
    try:
        holder = json.loads(account.lock_file.read_text())
        pid = holder["pid"]
    except (OSError, ValueError, KeyError):
        return None
    return holder if _is_running(pid) else None


def _is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _describe_holder(holder: dict | None) -> dict | None:
    if holder is None:
        return None
    expected_end = datetime.fromtimestamp(holder["deadline"], UTC).isoformat()
    return {"pid": holder["pid"], "command": holder["command"], "expected_end": expected_end}


def machine_id() -> str:
    linux_id = Path("/etc/machine-id")
    if linux_id.exists():
        return linux_id.read_text().strip()

    if platform.system() == "Darwin":
        output = subprocess.run(
            ["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"], capture_output=True, text=True, check=True
        ).stdout
        match = re.search(r'"IOPlatformUUID" = "([^"]+)"', output)
        if match:
            return match.group(1)

    return socket.gethostname()


def bind_session(account: Account) -> None:
    binding = {"machine_id": machine_id(), "hostname": socket.gethostname()}
    account.binding_file.write_text(json.dumps(binding))


def session_origin(account: Account) -> str | None:
    if not account.session_file.exists():
        return None
    if not account.binding_file.exists():
        return "an unknown machine"

    binding = json.loads(account.binding_file.read_text())
    if binding["machine_id"] == machine_id():
        return None
    return binding["hostname"]


def save_pending_login(account: Account, phone: str, phone_code_hash: str) -> None:
    pending = {"phone": phone, "phone_code_hash": phone_code_hash}
    account.pending_login_file.write_text(json.dumps(pending))


def load_pending_login(account: Account) -> dict:
    if not account.pending_login_file.exists():
        raise AgentgError(
            "no_pending_login",
            f"No login in progress for {account.name!r}. Run: agentg login {account.name} --phone <phone>",
        )
    return json.loads(account.pending_login_file.read_text())


def clear_pending_login(account: Account) -> None:
    account.pending_login_file.unlink(missing_ok=True)

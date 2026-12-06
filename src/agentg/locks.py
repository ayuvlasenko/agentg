import fcntl
import json
import os
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from typing import TextIO

from agentg import log
from agentg.accounts import Account
from agentg.errors import AccountBusy
from agentg.paths import sessions_dir

HOLD_MARGIN_SECONDS = 30
UNKNOWN_HOLDER_WAIT_SECONDS = 60
LOCK_RETRY_SECONDS = 0.2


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

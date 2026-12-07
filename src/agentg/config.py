import fcntl
import json
import re
from collections.abc import Iterator
from contextlib import contextmanager

from agentg.errors import AgentgError
from agentg.paths import config_file

LOCAL_NAME = re.compile(r"[A-Za-z0-9_-]+")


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


def check_local_name(name: str, kind: str) -> None:
    if not LOCAL_NAME.fullmatch(name):
        raise AgentgError(
            f"invalid_{kind}_name", f"{kind.capitalize()} names may contain only letters, digits, '_' and '-'"
        )

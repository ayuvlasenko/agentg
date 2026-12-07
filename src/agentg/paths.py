import os
from pathlib import Path


def config_file() -> Path:
    return _xdg_dir("XDG_CONFIG_HOME", ".config") / "agentg" / "config.json"


def sessions_dir() -> Path:
    return _xdg_dir("XDG_DATA_HOME", ".local/share") / "agentg" / "sessions"


def downloads_dir() -> Path:
    return _xdg_dir("XDG_CACHE_HOME", ".cache") / "agentg" / "downloads"


def log_file() -> Path:
    return _xdg_dir("XDG_STATE_HOME", ".local/state") / "agentg" / "agentg.log"


def _xdg_dir(variable: str, fallback: str) -> Path:
    return Path(os.environ.get(variable) or Path.home() / fallback)

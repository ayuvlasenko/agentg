import json
import logging
import os
import shlex
from pathlib import Path

ROTATE_BYTES = 10 * 1024 * 1024
SECRET_OPTIONS = ("--code", "--api-hash")
CONTENT_OPTIONS = ("--expect", "--expect-button", "--poll", "--option")
HIDDEN = "***"

logger = logging.getLogger("agentg")
_command: list[str] = []
_revealed = [False]


def log_file() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return Path(base) / "agentg" / "agentg.log"


class _CommandField(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        command = command_line() if _revealed[0] else " ".join(_command[:1])
        record.cmd = json.dumps(command, ensure_ascii=False)
        return True


def setup(argv: list[str]) -> None:
    logging.raiseExceptions = False
    _command[:] = masked(argv)
    debug = os.environ.get("AGENTG_LOG", "").lower() == "debug"
    _revealed[0] = debug
    path = log_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > ROTATE_BYTES:
            path.replace(path.with_suffix(".log.1"))
        handler = logging.FileHandler(path, encoding="utf-8")
    except OSError:
        return

    handler.addFilter(_CommandField())
    handler.setFormatter(
        logging.Formatter(f"%(asctime)s pid={os.getpid()} cmd=%(cmd)s %(message)s", "%Y-%m-%dT%H:%M:%S")
    )
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG if debug else logging.INFO)

    telethon = logging.getLogger("telethon")
    telethon.addHandler(handler)
    telethon.setLevel(logging.INFO if debug else logging.WARNING)
    telethon.propagate = False

    logging.captureWarnings(True)
    warnings = logging.getLogger("py.warnings")
    warnings.addHandler(handler)
    warnings.propagate = False


def masked(argv: list[str], options: tuple[str, ...] = SECRET_OPTIONS) -> list[str]:
    result = []
    hide_next = False
    for argument in argv:
        if hide_next:
            result.append(HIDDEN)
            hide_next = False
        elif argument in options:
            result.append(argument)
            hide_next = True
        elif argument.startswith(tuple(f"{option}=" for option in options)):
            result.append(argument.split("=", 1)[0] + "=" + HIDDEN)
        else:
            result.append(argument)
    return result


def reveal(*secrets: str | None) -> None:
    if not _revealed[0]:
        _command[:] = masked(_command, CONTENT_OPTIONS)
        _hide(*secrets)
    _revealed[0] = True


def _hide(*values: str | None) -> None:
    secrets = {value for value in values if value}
    for index, argument in enumerate(_command):
        option, separator, value = argument.partition("=")
        if argument in secrets:
            _command[index] = HIDDEN
        elif separator and option.startswith("--") and value in secrets:
            _command[index] = f"{option}={HIDDEN}"


def command_line() -> str:
    return shlex.join(_command)


def note(event: str, **fields) -> None:
    logger.info(_format(event, fields))


def detail(event: str, **fields) -> None:
    logger.debug(_format(event, fields))


def _format(event: str, fields: dict) -> str:
    parts = [f"event={event}"]
    for key, value in fields.items():
        if value is None:
            continue
        if isinstance(value, float):
            value = f"{value:.2f}"
        text = str(value)
        if not text or any(char.isspace() or char in '"=' for char in text):
            text = json.dumps(text, ensure_ascii=False)
        parts.append(f"{key}={text}")
    return " ".join(parts)

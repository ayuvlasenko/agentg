import re

from telethon import errors
from telethon.errors.rpcerrorlist import rpc_errors_dict, rpc_errors_re

from agentg.serialize import snake_case

EXIT_ERROR = 1
EXIT_NOT_AUTHORIZED = 3
EXIT_NO_REACTION = 4
EXIT_FLOOD_WAIT = 5
EXIT_ACCOUNT_BUSY = 6
EXIT_EXPECTATION_FAILED = 7
STATUS_EXIT_CODES = {
    "no_reaction": EXIT_NO_REACTION,
    "expectation_failed": EXIT_EXPECTATION_FAILED,
}

RPC_ERROR_CODES = {error_class: code for code, error_class in rpc_errors_dict.items()} | {
    error_class: re.sub(r"_?\(\\d\+\)", "", pattern) for pattern, error_class in rpc_errors_re
}

REVOKED_SESSION_ERRORS = (
    errors.AuthKeyDuplicatedError,
    errors.AuthKeyUnregisteredError,
    errors.SessionRevokedError,
    errors.SessionExpiredError,
)


def option_name(name: str) -> str:
    return f'--{name.replace("_", "-")} ("{name}" in a scenario)'


class AgentgError(Exception):
    exit_code = EXIT_ERROR

    def __init__(self, code: str, message: str, **details):
        super().__init__(message)
        self.code = code
        self.details = details

    def to_dict(self) -> dict:
        return {"error": self.code, "message": str(self), **self.details}


class NotAuthorized(AgentgError):
    exit_code = EXIT_NOT_AUTHORIZED


class AccountBusy(AgentgError):
    exit_code = EXIT_ACCOUNT_BUSY


class OutcomeFailed(Exception):
    def __init__(self, payload: dict, exit_code: int):
        super().__init__(payload.get("status", "failed"))
        self.payload = payload
        self.exit_code = exit_code


def describe_error(error: Exception) -> tuple[dict, int]:
    if isinstance(error, AgentgError):
        return error.to_dict(), error.exit_code
    if isinstance(error, REVOKED_SESSION_ERRORS):
        message = f"Telegram revoked the session: {error}. Log in again with: agentg login <account>"
        return {"error": "session_revoked", "message": message}, EXIT_NOT_AUTHORIZED
    if isinstance(error, errors.AuthKeyNotFound):
        message = (
            "Telegram did not recognize the session key, which can be a passing failure on its side. Run "
            "the command again later. If it keeps failing, run: agentg account remove <account>, then "
            "agentg login <account>"
        )
        return {"error": "session_not_recognized", "message": message}, EXIT_NOT_AUTHORIZED
    if isinstance(error, errors.RPCError):
        code = (RPC_ERROR_CODES.get(type(error)) or error.message or "rpc_error").lower()
        seconds = getattr(error, "seconds", None)
        if seconds is not None:
            cause = None if code == "flood_wait" else code
            payload = {"error": "flood_wait", "cause": cause, "message": str(error), "seconds": seconds}
            return {key: value for key, value in payload.items() if value is not None}, EXIT_FLOOD_WAIT
        return {"error": code, "message": str(error)}, EXIT_ERROR
    return {"error": snake_case(type(error).__name__), "message": str(error)}, EXIT_ERROR


def foreseen(error: Exception) -> bool:
    return isinstance(error, AgentgError | errors.RPCError | errors.AuthKeyNotFound)


def with_details(error: Exception, **details) -> AgentgError:
    payload, exit_code = describe_error(error)
    described = AgentgError(payload.pop("error"), payload.pop("message"), **payload, **details)
    described.exit_code = exit_code
    return described

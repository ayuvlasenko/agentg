from dataclasses import dataclass

from agentg.config import check_local_name, editing_config, load_config
from agentg.errors import AgentgError


@dataclass(frozen=True)
class App:
    api_id: int
    api_hash: str


def add_app(name: str, api_id: int, api_hash: str) -> dict:
    with editing_config() as config:
        _refuse_taken_name(config, name)
        config["apps"][name] = {"api_id": api_id, "api_hash": api_hash}
        config["default_app"] = config["default_app"] or name
        return {"app": name, "api_id": api_id, "default": config["default_app"] == name}


def check_new_app_name(name: str) -> None:
    _refuse_taken_name(load_config(), name)


def list_apps() -> list[dict]:
    config = load_config()
    return [
        {
            "name": name,
            "api_id": app["api_id"],
            "default": name == config["default_app"],
            "accounts": accounts_using(config, name),
        }
        for name, app in config["apps"].items()
    ]


def set_default_app(name: str) -> None:
    with editing_config() as config:
        require_app(config, name)
        config["default_app"] = name


def remove_app(name: str) -> None:
    with editing_config() as config:
        require_app(config, name)
        users = accounts_using(config, name)
        if users:
            raise AgentgError(
                "app_in_use",
                f"App {name!r} is the app of {', '.join(users)}. Remove these accounts first.",
                accounts=users,
            )
        del config["apps"][name]
        if config["default_app"] == name:
            config["default_app"] = next(iter(config["apps"]), None)


def credentials(name: str) -> App:
    config = load_config()
    require_app(config, name)
    app = config["apps"][name]
    return App(app["api_id"], app["api_hash"])


def accounts_using(config: dict, app_name: str) -> list[str]:
    return [name for name, entry in config["accounts"].items() if entry.get("app") == app_name]


def require_app(config: dict, name: str) -> None:
    if name not in config["apps"]:
        raise AgentgError(
            "app_not_found",
            f"App {name!r} does not exist. Run: agentg app add {name} --api-id <id> --api-hash <hash>",
        )


def _refuse_taken_name(config: dict, name: str) -> None:
    check_local_name(name, "app")
    if name in config["apps"]:
        users = accounts_using(config, name)
        removal = f"remove its accounts ({', '.join(users)}), then " if users else ""
        raise AgentgError(
            "app_exists",
            f"App {name!r} already exists. To replace it, {removal}run: agentg app remove {name}",
            accounts=users,
        )

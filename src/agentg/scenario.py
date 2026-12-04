import json
import math
import sys
from pathlib import Path

from telethon import TelegramClient

from agentg import actions, content, log, membership
from agentg.accounts import LOCAL_NAME
from agentg.actions import Waiting, parse_peer
from agentg.errors import EXIT_FLOOD_WAIT, AgentgError, describe_error

ACTIONS = (
    "send",
    "click",
    "wait",
    "join",
    "leave",
    "block",
    "unblock",
    "add_member",
    "remove_member",
    "promote",
    "demote",
)
IN_CHAT = {"send", "click", "wait", "add_member", "remove_member", "promote", "demote"}
ON_REQUEST = {"join", "leave", "unblock", "add_member", "remove_member", "promote", "demote"}
REACTION_KEYS = {"expect", "expect_button", "expect_silence", "timeout", "settle"}
ASKING_KEYS = ("watch", "expect", "expect_button", "expect_silence")
ACTION_KEYS = {
    "send": {"as", "peer", "watch", *REACTION_KEYS},
    "click": {"as", "peer", "watch", *REACTION_KEYS},
    "wait": {"as", "peer", *REACTION_KEYS},
    "join": {"as", "watch", *REACTION_KEYS},
    "leave": {"as", "watch", *REACTION_KEYS},
    "block": {"as"},
    "unblock": {"as", "watch", *REACTION_KEYS},
    "add_member": {"as", "peer", "watch", "start", *REACTION_KEYS},
    "remove_member": {"as", "peer", "watch", *REACTION_KEYS},
    "promote": {"as", "peer", "watch", "rights", "rank", *REACTION_KEYS},
    "demote": {"as", "peer", "watch", *REACTION_KEYS},
}
SCENARIO_KEYS = {"peer", "steps", "timeout", "settle"}
SELECTORS = ("text", "pos", "data")
CLICK_KEYS = {*SELECTORS, "message", "share_phone", "location"}
DEFAULT_TIMEOUT = 15.0
DEFAULT_SETTLE = 1.0


def load_scenario(source: str) -> dict:
    try:
        text = sys.stdin.read() if source == "-" else Path(source).read_text()
    except OSError as error:
        raise AgentgError("invalid_scenario", f"Cannot read the scenario: {error}") from None
    try:
        scenario = json.loads(text, object_pairs_hook=_without_duplicate_keys)
    except json.JSONDecodeError as error:
        raise AgentgError("invalid_scenario", f"The scenario is not valid JSON: {error}") from None

    _check_scenario(scenario)
    files_base = Path.cwd() if source == "-" else Path(source).resolve().parent
    for number, step in enumerate(scenario["steps"], 1):
        _check_step(number, step, has_peer="peer" in scenario, files_base=files_base)
    return scenario


def _without_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
    keys = [key for key, _ in pairs]
    repeated = sorted({key for key in keys if keys.count(key) > 1})
    if repeated:
        _invalid(f"The scenario repeats keys in one object: {', '.join(repeated)}")
    return dict(pairs)


def _check_scenario(scenario: object) -> None:
    if not isinstance(scenario, dict):
        _invalid('The scenario must be a JSON object with "steps"')
    _check_keys("The scenario", scenario, SCENARIO_KEYS)
    if "peer" in scenario and not _is_peer(scenario["peer"]):
        _invalid('"peer" must be a username, a t.me link or a numeric id')
    if not isinstance(scenario.get("steps"), list) or not scenario["steps"]:
        _invalid('The scenario needs a non-empty list of "steps"')
    _check_durations("The scenario", scenario)


def _check_step(number: int, step: object, has_peer: bool, files_base: Path) -> None:
    where = f"Step {number}"
    if not isinstance(step, dict):
        _invalid(f"{where} must be a JSON object")
    named = [action for action in ACTIONS if action in step]
    if len(named) != 1:
        _invalid(f"{where} must have exactly one of: {', '.join(ACTIONS)}")
    action = named[0]
    _check_keys(f'{where} ("{action}")', step, {action, *ACTION_KEYS[action]})
    for key in ("expect", "expect_button", "start"):
        if key in step and not _is_text(step[key]):
            _invalid(f'{where}: "{key}" must be a non-empty string')
    for key in ("peer", "watch"):
        if key in step and not _is_peer(step[key]):
            _invalid(f'{where}: "{key}" must be a username, a t.me link or a numeric id')
    if "as" in step and not (isinstance(step["as"], str) and LOCAL_NAME.fullmatch(step["as"])):
        _invalid(f'{where}: "as" must be an account name')
    if "expect_silence" in step and step["expect_silence"] is not True:
        _invalid(f'{where}: "expect_silence" must be true')
    if "expect_silence" in step and ("expect" in step or "expect_button" in step):
        _invalid(f'{where}: "expect_silence" does not go with "expect" or "expect_button"')
    _check_durations(where, step)

    if action in IN_CHAT and "peer" not in step and not has_peer:
        _invalid(f'{where} needs a "peer", in the step or at the top of the scenario')
    if action == "leave" and "watch" not in step and any(key in step for key in ASKING_KEYS):
        _invalid(f'{where}: "leave" collects a reaction only in the chat given by "watch"')
    if action == "send" and isinstance(step["send"], dict) and "file" in step["send"]:
        step["send"]["file"] = _from_base(files_base, step["send"]["file"])
    _check_value(where, action, step)


def _check_value(where: str, action: str, step: dict) -> None:
    value = step[action]
    if action == "send":
        if not isinstance(value, str | dict):
            _invalid(f'{where}: "send" must be a text or an object')
        issue = content.problem(message_of(value))
        if issue is not None:
            _invalid(f'{where}: "send": {issue}')
    elif action == "wait" and value is not True:
        _invalid(f'{where}: "wait" must be true')
    elif action == "click":
        _check_click(where, value)
    elif action not in ("send", "wait", "click") and not _is_peer(value):
        _invalid(f'{where}: "{action}" must be a username, a t.me link or a numeric id')

    rights = step.get("rights")
    if "rights" in step and not (
        isinstance(rights, list)
        and rights
        and all(isinstance(right, str) and right in membership.RIGHT_FIELDS for right in rights)
    ):
        _invalid(f'{where}: "rights" must be a list of: {", ".join(membership.RIGHT_FIELDS)}')
    if "rank" in step and not isinstance(step["rank"], str):
        _invalid(f'{where}: "rank" must be a string')
    if "start" in step and not membership.START_PARAM.fullmatch(step["start"]):
        _invalid(f'{where}: "start" must be up to 64 letters, digits, _ or -')


def _check_click(where: str, target: object) -> None:
    if _is_text(target):
        return
    if not isinstance(target, dict):
        _invalid(f'{where}: "click" must be a button label or an object with one of text, pos, data')
    _check_keys(f'{where}: "click"', target, CLICK_KEYS)
    chosen = [selector for selector in SELECTORS if selector in target]
    if len(chosen) != 1:
        _invalid(f'{where}: "click" must have exactly one of: {", ".join(SELECTORS)}')
    for key in ("text", "data"):
        if key in target and not _is_text(target[key]):
            _invalid(f'{where}: "click.{key}" must be a non-empty string')
    position = target.get("pos")
    if "pos" in target and not (
        isinstance(position, list) and len(position) == 2 and all(_is_count(value) for value in position)
    ):
        _invalid(f'{where}: "click.pos" must be [row, column] with two non-negative integers')
    if "message" in target and not _is_count(target["message"]):
        _invalid(f'{where}: "click.message" must be a message id')
    if "share_phone" in target and target["share_phone"] is not True:
        _invalid(f'{where}: "click.share_phone" must be true')
    if "location" in target and content.problem({"location": target["location"]}) is not None:
        _invalid(f'{where}: "click.location" must be [latitude, longitude] in degrees')


def _check_keys(where: str, data: dict, allowed: set[str]) -> None:
    unknown = sorted(set(data) - allowed)
    if unknown:
        _invalid(f"{where} has unknown keys: {', '.join(unknown)}")


def _check_durations(where: str, data: dict) -> None:
    for key in ("timeout", "settle"):
        value = data.get(key)
        if key in data and not (
            isinstance(value, int | float)
            and not isinstance(value, bool)
            and math.isfinite(value)
            and value > 0
        ):
            _invalid(f'{where}: "{key}" must be a positive number of seconds')


def _from_base(base: Path, files: object) -> object:
    if isinstance(files, list):
        return [str(base / path) if _is_text(path) else path for path in files]
    return str(base / files) if _is_text(files) else files


def message_of(value: str | dict) -> dict:
    return {"text": value} if isinstance(value, str) else value


def _is_text(value: object) -> bool:
    return isinstance(value, str) and value != ""


def _is_peer(value: object) -> bool:
    return _is_text(value) or (isinstance(value, int) and not isinstance(value, bool))


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _invalid(message: str) -> None:
    raise AgentgError("invalid_scenario", message)


def hold_seconds(scenario: dict) -> float:
    return sum(waiting_for(scenario, step).timeout for step in scenario["steps"])


def account_names(scenario: dict, default: str | None) -> set[str | None]:
    return {step.get("as", default) for step in scenario["steps"]}


def waiting_for(scenario: dict, step: dict) -> Waiting:
    return Waiting(
        timeout=step.get("timeout", scenario.get("timeout", DEFAULT_TIMEOUT)),
        settle=step.get("settle", scenario.get("settle", DEFAULT_SETTLE)),
        expect=step.get("expect"),
        expect_button=step.get("expect_button"),
        expect_silence=step.get("expect_silence", False),
    )


async def run_scenario(clients: dict[str, TelegramClient], scenario: dict, default: str | None) -> dict:
    cursors: dict[str, dict[int, int]] = {}

    results = []
    for number, step in enumerate(scenario["steps"], 1):
        account = step.get("as", default)
        try:
            payload = {"status": "ok"} | await run_step(
                clients[account], scenario, step, cursors.setdefault(account, {})
            )
        except Exception as error:
            details, exit_code = describe_error(error)
            status = "flood_wait" if exit_code == EXIT_FLOOD_WAIT else "error"
            payload = {"status": status, "exit_code": exit_code, **details}

        log.note("step", number=number, action=_action(step), account=account, status=payload["status"])
        results.append({"step": number, "do": step, **payload})
        if payload["status"] != "ok":
            break

    return {"status": results[-1]["status"], "steps": results}


async def run_step(client: TelegramClient, scenario: dict, step: dict, cursors: dict[int, int]) -> dict:
    action = _action(step)
    chat = await _resolve(client, step.get("peer", scenario.get("peer"))) if action in IN_CHAT else None
    watch = await _resolve(client, step.get("watch"))
    asked = action not in ON_REQUEST or any(key in step for key in ASKING_KEYS)
    waiting = waiting_for(scenario, step) if asked else None

    payload, watched = await _perform(client, action, step, chat, watch, waiting, cursors)
    if watch is not None:
        watched = await client.get_peer_id(watch)
    if "last_id" in payload and watched is not None:
        cursors[watched] = payload["last_id"]
    return payload


async def _perform(
    client: TelegramClient, action: str, step: dict, chat, watch, waiting: Waiting | None, cursors: dict
) -> tuple[dict, int | None]:
    value = step[action]
    in_chat = None if chat is None else await client.get_peer_id(chat)

    if action == "send":
        return await actions.send_message(client, chat, message_of(value), waiting, watch=watch), in_chat
    if action == "click":
        target = value if isinstance(value, dict) else {"text": value}
        position = target.get("pos")
        payload = await actions.press_button(
            client,
            chat,
            target.get("message"),
            waiting,
            text=target.get("text"),
            position=tuple(position) if position is not None else None,
            data=target.get("data"),
            watch=watch,
            share_phone=target.get("share_phone", False),
            location=tuple(target["location"]) if "location" in target else None,
        )
        return payload, in_chat
    if action == "wait":
        after = cursors.get(in_chat)
        if after is None:
            recent = await client.get_messages(chat, limit=1)
            after = recent[0].id if recent else 0
        return await actions.wait_for(client, chat, after, waiting), in_chat
    if action == "join":
        payload = await membership.join_chat(client, value, waiting, watch)
        return payload, payload.get("chat", {}).get("id")

    target = await _resolve(client, value)
    if action == "leave":
        return await membership.leave_chat(client, target, waiting, watch), None
    if action == "block":
        return await membership.block(client, target), None
    if action == "unblock":
        return await membership.unblock(client, target, waiting, watch), await client.get_peer_id(target)
    if action == "add_member":
        return await membership.add_member(client, chat, target, waiting, watch, step.get("start")), in_chat
    if action == "remove_member":
        return await membership.remove_member(client, chat, target, waiting, watch), in_chat
    if action == "promote":
        payload = await membership.promote(
            client, chat, target, waiting, watch, step.get("rights"), step.get("rank")
        )
        return payload, in_chat
    return await membership.demote(client, chat, target, waiting, watch), in_chat


async def _resolve(client: TelegramClient, peer: str | int | None):
    return None if peer is None else await client.get_input_entity(parse_peer(peer))


def _action(step: dict) -> str:
    return next(action for action in ACTIONS if action in step)

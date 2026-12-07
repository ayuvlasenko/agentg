import json
import math
import sys
from pathlib import Path

from agentg import content, members, membership
from agentg.config import LOCAL_NAME
from agentg.content import TELEGRAM_INT_MAX, is_count, is_text
from agentg.downloads import DOWNLOAD_TIMEOUT
from agentg.errors import AgentgError
from agentg.reaction import DEFAULT_SETTLE, DEFAULT_TIMEOUT, Waiting
from agentg.watch import CLOSING_LOOK_SECONDS

SENDING = ("send", "click", "inline", "edit", "forward")
REACTION_KEYS = {"expect", "expect_button", "expect_silence", "timeout", "settle"}
ASKING_KEYS = ("watch", "expect", "expect_button", "expect_silence")
ACTION_KEYS = {
    "send": {"as", "peer", "watch", "reply_to", "topic", *REACTION_KEYS},
    "click": {"as", "peer", "watch", *REACTION_KEYS},
    "wait": {"as", "peer", *REACTION_KEYS},
    "join": {"as", "watch", *REACTION_KEYS},
    "leave": {"as", "watch", *REACTION_KEYS},
    "block": {"as"},
    "unblock": {"as", "watch", *REACTION_KEYS},
    "add_member": {"as", "peer", "watch", "start", *REACTION_KEYS},
    "remove_member": {"as", "peer", "watch", *REACTION_KEYS},
    "ban": {"as", "peer", "watch", *REACTION_KEYS},
    "unban": {"as", "peer", "watch", *REACTION_KEYS},
    "promote": {"as", "peer", "watch", "rights", "rank", *REACTION_KEYS},
    "demote": {"as", "peer", "watch", *REACTION_KEYS},
    "member": {"as", "peer", "expect_status"},
    "download": {"as", "peer", "out", "timeout"},
    "inline": {"as", "peer", "watch", *REACTION_KEYS},
    "vote": {"as", "peer", "watch", *REACTION_KEYS},
    "react": {"as", "peer", "watch", *REACTION_KEYS},
    "edit": {"as", "peer", "watch", *REACTION_KEYS},
    "forward": {"as", "peer", "watch", *REACTION_KEYS},
    "delete": {"as", "peer"},
    "pause": set(),
}
ACTIONS = tuple(ACTION_KEYS)
IN_CHAT = {action for action, keys in ACTION_KEYS.items() if "peer" in keys}
SCENARIO_KEYS = {"peer", "steps", "timeout", "settle"}
SELECTORS = ("text", "pos", "data")
CLICK_KEYS = {*SELECTORS, "message", "share_phone", "location", "choose", "web_data"}
INLINE_KEYS = {"bot", "query", "pick"}
FIRST_TOPIC = 2
A_PEER = "a username, a t.me link or a numeric id"
A_MESSAGE = 'a message id or {"step": <an earlier step that sent a message>}'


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
    senders: set[int] = set()
    for number, step in enumerate(scenario["steps"], 1):
        if isinstance(step, dict):
            _take_paths_from(files_base, step)
        _check_step(number, step, senders, has_peer="peer" in scenario)
        if any(action in step for action in SENDING):
            senders.add(number)
    return scenario


def action_of(step: dict) -> str:
    return next(action for action in ACTIONS if action in step)


def message_of(value: str | dict) -> dict:
    return {"text": value} if isinstance(value, str) else value


def waiting_for(scenario: dict, step: dict) -> Waiting:
    return Waiting(
        timeout=step.get("timeout", scenario.get("timeout", DEFAULT_TIMEOUT)),
        settle=step.get("settle", scenario.get("settle", DEFAULT_SETTLE)),
        expect=step.get("expect"),
        expect_button=step.get("expect_button"),
        expect_silence=step.get("expect_silence", False),
    )


def download_timeout(step: dict) -> float:
    return step.get("timeout", DOWNLOAD_TIMEOUT)


def hold_seconds(scenario: dict) -> float:
    return sum(_step_seconds(scenario, step) for step in scenario["steps"])


def account_names(scenario: dict, default: str | None) -> set[str | None]:
    return {step.get("as", default) for step in scenario["steps"] if "pause" not in step}


def _step_seconds(scenario: dict, step: dict) -> float:
    if "pause" in step:
        return step["pause"]
    if "download" in step:
        return download_timeout(step)
    return waiting_for(scenario, step).timeout + CLOSING_LOOK_SECONDS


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
        _invalid(f'"peer" must be {A_PEER}')
    if not isinstance(scenario.get("steps"), list) or not scenario["steps"]:
        _invalid('The scenario needs a non-empty list of "steps"')
    _check_durations("The scenario", scenario)


def _check_step(number: int, step: object, senders: set[int], has_peer: bool) -> None:
    where = f"Step {number}"
    if not isinstance(step, dict):
        _invalid(f"{where} must be a JSON object")
    named = [action for action in ACTIONS if action in step]
    if len(named) != 1:
        _invalid(f"{where} must have exactly one of: {', '.join(ACTIONS)}")
    action = named[0]
    _check_keys(f'{where} ("{action}")', step, {action, *ACTION_KEYS[action]})
    _check_step_keys(where, step, senders)

    if action in IN_CHAT and "peer" not in step and not has_peer:
        _invalid(f'{where} needs a "peer", in the step or at the top of the scenario')
    if action == "leave" and "watch" not in step and any(key in step for key in ASKING_KEYS):
        _invalid(f'{where}: "leave" collects a reaction only in the chat given by "watch"')
    check_value = VALUE_CHECKS.get(action)
    if check_value is not None:
        check_value(where, step[action], senders)
    elif not _is_peer(step[action]):
        _invalid(f'{where}: "{action}" must be {A_PEER}')


def _check_step_keys(where: str, step: dict, senders: set[int]) -> None:
    for key in ("expect", "expect_button", "start"):
        if key in step and not is_text(step[key]):
            _invalid(f'{where}: "{key}" must be a non-empty string')
    for key in ("peer", "watch"):
        if key in step and not _is_peer(step[key]):
            _invalid(f'{where}: "{key}" must be {A_PEER}')
    if "as" in step and not (isinstance(step["as"], str) and LOCAL_NAME.fullmatch(step["as"])):
        _invalid(f'{where}: "as" must be an account name')
    if "expect_silence" in step and step["expect_silence"] is not True:
        _invalid(f'{where}: "expect_silence" must be true')
    if "expect_silence" in step and ("expect" in step or "expect_button" in step):
        _invalid(f'{where}: "expect_silence" does not go with "expect" or "expect_button"')
    _check_durations(where, step)
    if "out" in step and not is_text(step["out"]):
        _invalid(f'{where}: "out" must be a directory or a file path')

    if "reply_to" in step and not _is_message(step["reply_to"], senders):
        _invalid(f'{where}: "reply_to" must be {A_MESSAGE}')
    if "topic" in step and not (is_count(step["topic"]) and FIRST_TOPIC <= step["topic"] <= TELEGRAM_INT_MAX):
        _invalid(f'{where}: "topic" must be the id of a topic, from {FIRST_TOPIC} to {TELEGRAM_INT_MAX}')
    if "topic" in step and "reply_to" in step:
        _invalid(f'{where}: "topic" does not go with "reply_to": a reply lands where its message is')
    if "expect_status" in step and step["expect_status"] not in members.MEMBER_STATUSES:
        _invalid(f'{where}: "expect_status" must be one of: {", ".join(members.MEMBER_STATUSES)}')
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


def _check_send(where: str, value: object, senders: set[int]) -> None:
    if not isinstance(value, str | dict):
        _invalid(f'{where}: "send" must be a text or an object')
    issue = content.problem(message_of(value))
    if issue is not None:
        _invalid(f'{where}: "send": {issue}')


def _check_wait(where: str, value: object, senders: set[int]) -> None:
    if value is not True:
        _invalid(f'{where}: "wait" must be true')


def _check_pause(where: str, value: object, senders: set[int]) -> None:
    if not _is_duration(value):
        _invalid(f'{where}: "pause" must be a positive number of seconds')


def _check_download(where: str, value: object, senders: set[int]) -> None:
    if value is not True and not _is_message(value, senders):
        _invalid(f'{where}: "download" must be true, for the newest file, or {A_MESSAGE}')


def _check_click(where: str, target: object, senders: set[int]) -> None:
    if is_text(target):
        return
    if not isinstance(target, dict):
        _invalid(f'{where}: "click" must be a button label or an object with one of text, pos, data')
    _check_keys(f'{where}: "click"', target, CLICK_KEYS)
    chosen = [selector for selector in SELECTORS if selector in target]
    if len(chosen) != 1:
        _invalid(f'{where}: "click" must have exactly one of: {", ".join(SELECTORS)}')
    for key in ("text", "data", "web_data"):
        if key in target and not is_text(target[key]):
            _invalid(f'{where}: "click.{key}" must be a non-empty string')
    position = target.get("pos")
    if "pos" in target and not (
        isinstance(position, list) and len(position) == 2 and all(is_count(value) for value in position)
    ):
        _invalid(f'{where}: "click.pos" must be [row, column] with two non-negative integers')
    if "message" in target and not _is_message(target["message"], senders):
        _invalid(f'{where}: "click.message" must be {A_MESSAGE}')
    if "share_phone" in target and target["share_phone"] is not True:
        _invalid(f'{where}: "click.share_phone" must be true')
    if "location" in target and content.problem({"location": target["location"]}) is not None:
        _invalid(f'{where}: "click.location" must be [latitude, longitude] in degrees')
    choices = target.get("choose")
    if "choose" in target and not (
        isinstance(choices, list) and choices and all(_is_peer(choice) for choice in choices)
    ):
        _invalid(f'{where}: "click.choose" must be a list of usernames, t.me links or numeric ids')


def _check_inline(where: str, target: object, senders: set[int]) -> None:
    if not isinstance(target, dict):
        _invalid(f'{where}: "inline" must be an object with "bot", "pick" and an optional "query"')
    _check_keys(f'{where}: "inline"', target, INLINE_KEYS)
    if not _is_peer(target.get("bot")):
        _invalid(f'{where}: "inline.bot" must be {A_PEER}')
    if not is_count(target.get("pick")):
        _invalid(f'{where}: "inline.pick" must be the zero-based index of the result to send')
    if not isinstance(target.get("query", ""), str):
        _invalid(f'{where}: "inline.query" must be a string')


def _check_vote(where: str, value: object, senders: set[int]) -> None:
    target = value if isinstance(value, dict) else {"options": value}
    _check_keys(f'{where}: "vote"', target, {"options", "message"})
    options = target.get("options")
    if not (is_count(options) or (isinstance(options, list) and options and all(map(is_count, options)))):
        _invalid(f'{where}: "vote" must be the zero-based index of an option, or a list of them')
    if "message" in target and not _is_message(target["message"], senders):
        _invalid(f'{where}: "vote.message" must be {A_MESSAGE}')


def _check_react(where: str, value: object, senders: set[int]) -> None:
    target = value if isinstance(value, dict) else {"emoji": value}
    _check_keys(f'{where}: "react"', target, {"emoji", "message"})
    if not is_text(target.get("emoji")):
        _invalid(f'{where}: "react" must be an emoji, or an object with "emoji" and an optional "message"')
    if "message" in target and not _is_message(target["message"], senders):
        _invalid(f'{where}: "react.message" must be {A_MESSAGE}')


def _check_edit(where: str, value: object, senders: set[int]) -> None:
    if not isinstance(value, dict):
        _invalid(f'{where}: "edit" must be an object with "message" and "text"')
    _check_keys(f'{where}: "edit"', value, {"message", "text"})
    if not _is_message(value.get("message"), senders):
        _invalid(f'{where}: "edit.message" must be {A_MESSAGE}')
    if not is_text(value.get("text")):
        _invalid(f'{where}: "edit.text" must be a non-empty string')


def _check_forward(where: str, value: object, senders: set[int]) -> None:
    if not isinstance(value, dict):
        _invalid(f'{where}: "forward" must be an object with "from" and "message"')
    _check_keys(f'{where}: "forward"', value, {"from", "message"})
    if not _is_peer(value.get("from")):
        _invalid(f'{where}: "forward.from" must be {A_PEER}')
    if not _are_messages(value.get("message"), senders):
        _invalid(f'{where}: "forward.message" must be {A_MESSAGE}, or a list of them')


def _check_delete(where: str, value: object, senders: set[int]) -> None:
    if not _are_messages(value, senders):
        _invalid(f'{where}: "delete" must be {A_MESSAGE}, or a list of them')


VALUE_CHECKS = {
    "send": _check_send,
    "wait": _check_wait,
    "pause": _check_pause,
    "download": _check_download,
    "click": _check_click,
    "inline": _check_inline,
    "vote": _check_vote,
    "react": _check_react,
    "edit": _check_edit,
    "forward": _check_forward,
    "delete": _check_delete,
}


def _check_keys(where: str, data: dict, allowed: set[str]) -> None:
    unknown = sorted(set(data) - allowed)
    if unknown:
        _invalid(f"{where} has unknown keys: {', '.join(unknown)}")


def _check_durations(where: str, data: dict) -> None:
    for key in ("timeout", "settle"):
        if key in data and not _is_duration(data[key]):
            _invalid(f'{where}: "{key}" must be a positive number of seconds')


def _is_duration(value: object) -> bool:
    return (
        isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value) and value > 0
    )


def _take_paths_from(base: Path, step: dict) -> None:
    if isinstance(step.get("send"), dict) and "file" in step["send"]:
        step["send"]["file"] = _from_base(base, step["send"]["file"])
    if "out" in step:
        step["out"] = _from_base(base, step["out"])


def _from_base(base: Path, files: object) -> object:
    if isinstance(files, list):
        return [str(base / path) if is_text(path) else path for path in files]
    return str(base / files) if is_text(files) else files


def _is_peer(value: object) -> bool:
    return is_text(value) or (isinstance(value, int) and not isinstance(value, bool))


def _is_message(value: object, senders: set[int]) -> bool:
    if isinstance(value, dict):
        return set(value) == {"step"} and is_count(value["step"]) and value["step"] in senders
    return is_count(value) and 0 < value <= TELEGRAM_INT_MAX


def _are_messages(value: object, senders: set[int]) -> bool:
    several = value if isinstance(value, list) else [value]
    return bool(several) and all(_is_message(message, senders) for message in several)


def _invalid(message: str) -> None:
    raise AgentgError("invalid_scenario", message)

import asyncio
import json
import math
import sys
from dataclasses import dataclass, field
from pathlib import Path

from telethon import TelegramClient, utils
from telethon.tl import types

from agentg import clicks, content, inline, log, members, membership, messages, reaction
from agentg.buttons import ButtonSelector
from agentg.config import LOCAL_NAME
from agentg.content import is_count, is_text
from agentg.downloads import DOWNLOAD_TIMEOUT, message_with_file, save_file
from agentg.errors import EXIT_FLOOD_WAIT, AgentgError, describe_error
from agentg.peers import resolve_peer
from agentg.reaction import DEFAULT_SETTLE, DEFAULT_TIMEOUT, Waiting
from agentg.serialize import serialize_media

READING = {"member", "download"}
SENDING = ("send", "click", "inline", "edit", "forward")
ON_REQUEST = {"join", "leave", "unblock", "add_member", "remove_member", "ban", "unban", "promote", "demote"}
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
ON_A_MESSAGE = ("vote", "react", "edit", "forward", "delete")
SCENARIO_KEYS = {"peer", "steps", "timeout", "settle"}
SELECTORS = ("text", "pos", "data")
CLICK_KEYS = {*SELECTORS, "message", "share_phone", "location", "choose", "web_data"}
INLINE_KEYS = {"bot", "query", "pick"}
FIRST_TOPIC = 2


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


def _check_step(number: int, step: object, senders: set[int], has_peer: bool) -> None:
    where = f"Step {number}"
    if not isinstance(step, dict):
        _invalid(f"{where} must be a JSON object")
    named = [action for action in ACTIONS if action in step]
    if len(named) != 1:
        _invalid(f"{where} must have exactly one of: {', '.join(ACTIONS)}")
    action = named[0]
    _check_keys(f'{where} ("{action}")', step, {action, *ACTION_KEYS[action]})
    for key in ("expect", "expect_button", "start"):
        if key in step and not is_text(step[key]):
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
    if "out" in step and not is_text(step["out"]):
        _invalid(f'{where}: "out" must be a directory or a file path')
    _check_value(where, action, step, senders)


def _check_value(where: str, action: str, step: dict, senders: set[int]) -> None:
    value = step[action]
    if action == "send":
        if not isinstance(value, str | dict):
            _invalid(f'{where}: "send" must be a text or an object')
        issue = content.problem(message_of(value))
        if issue is not None:
            _invalid(f'{where}: "send": {issue}')
        if "reply_to" in step and not _is_message(step["reply_to"], senders):
            _invalid(f'{where}: "reply_to" must be {A_MESSAGE}')
        if "topic" in step and not (is_count(step["topic"]) and step["topic"] >= FIRST_TOPIC):
            _invalid(f'{where}: "topic" must be the id of a topic, {FIRST_TOPIC} or greater')
        if "topic" in step and "reply_to" in step:
            _invalid(f'{where}: "topic" does not go with "reply_to": a reply lands where its message is')
    elif action == "wait":
        if value is not True:
            _invalid(f'{where}: "wait" must be true')
    elif action == "pause":
        if not _is_duration(value):
            _invalid(f'{where}: "pause" must be a positive number of seconds')
    elif action == "click":
        _check_click(where, value, senders)
    elif action == "inline":
        _check_inline(where, value)
    elif action == "download":
        if value is not True and not _is_message(value, senders):
            _invalid(f'{where}: "download" must be true, for the newest file, or {A_MESSAGE}')
    elif action in MESSAGE_CHECKS:
        MESSAGE_CHECKS[action](where, value, senders)
    elif not _is_peer(value):
        _invalid(f'{where}: "{action}" must be a username, a t.me link or a numeric id')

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
        _invalid(f'{where}: "forward.from" must be a username, a t.me link or a numeric id')
    if not _are_messages(value.get("message"), senders):
        _invalid(f'{where}: "forward.message" must be {A_MESSAGE}, or a list of them')


def _check_delete(where: str, value: object, senders: set[int]) -> None:
    if not _are_messages(value, senders):
        _invalid(f'{where}: "delete" must be {A_MESSAGE}, or a list of them')


MESSAGE_CHECKS = {
    "vote": _check_vote,
    "react": _check_react,
    "edit": _check_edit,
    "forward": _check_forward,
    "delete": _check_delete,
}
A_MESSAGE = 'a message id or {"step": <an earlier step that sent a message>}'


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


def _check_inline(where: str, target: object) -> None:
    if not isinstance(target, dict):
        _invalid(f'{where}: "inline" must be an object with "bot", "pick" and an optional "query"')
    _check_keys(f'{where}: "inline"', target, INLINE_KEYS)
    if not _is_peer(target.get("bot")):
        _invalid(f'{where}: "inline.bot" must be a username, a t.me link or a numeric id')
    if not is_count(target.get("pick")):
        _invalid(f'{where}: "inline.pick" must be the zero-based index of the result to send')
    if not isinstance(target.get("query", ""), str):
        _invalid(f'{where}: "inline.query" must be a string')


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


def message_of(value: str | dict) -> dict:
    return {"text": value} if isinstance(value, str) else value


def _is_peer(value: object) -> bool:
    return is_text(value) or (isinstance(value, int) and not isinstance(value, bool))


def _is_message(value: object, senders: set[int]) -> bool:
    if isinstance(value, dict):
        return set(value) == {"step"} and is_count(value["step"]) and value["step"] in senders
    return is_count(value) and value > 0


def _are_messages(value: object, senders: set[int]) -> bool:
    several = value if isinstance(value, list) else [value]
    return bool(several) and all(_is_message(message, senders) for message in several)


def _invalid(message: str) -> None:
    raise AgentgError("invalid_scenario", message)


def hold_seconds(scenario: dict) -> float:
    return sum(_step_seconds(scenario, step) for step in scenario["steps"])


def _step_seconds(scenario: dict, step: dict) -> float:
    if "pause" in step:
        return step["pause"]
    if "download" in step:
        return _download_timeout(step)
    return waiting_for(scenario, step).timeout


def _download_timeout(step: dict) -> float:
    return step.get("timeout", DOWNLOAD_TIMEOUT)


def account_names(scenario: dict, default: str | None) -> set[str | None]:
    return {step.get("as", default) for step in scenario["steps"] if "pause" not in step}


def waiting_for(scenario: dict, step: dict) -> Waiting:
    return Waiting(
        timeout=step.get("timeout", scenario.get("timeout", DEFAULT_TIMEOUT)),
        settle=step.get("settle", scenario.get("settle", DEFAULT_SETTLE)),
        expect=step.get("expect"),
        expect_button=step.get("expect_button"),
        expect_silence=step.get("expect_silence", False),
    )


@dataclass
class Memory:
    cursors: dict[int, int] = field(default_factory=dict)
    messages: dict[int, dict[int, dict]] = field(default_factory=dict)
    peers: dict[str | int, object] = field(default_factory=dict)

    async def peer(self, client: TelegramClient, peer: str | int | None):
        if peer is None:
            return None
        if peer not in self.peers:
            self.peers[peer] = await resolve_peer(client, peer)
        return self.peers[peer]

    async def note_what_is_there(self, client: TelegramClient, chat) -> None:
        chat_id = await client.get_peer_id(chat)
        if chat_id not in self.cursors:
            newest = await client.get_messages(chat, limit=1)
            self.cursors[chat_id] = newest[0].id if newest else 0

    def remember(self, chat_id: int, payload: dict, own: list[dict]) -> None:
        self.cursors[chat_id] = payload["last_id"]
        messages = self.messages.setdefault(chat_id, {})
        messages.update({message["id"]: message for message in own})
        for change in payload["changes"]:
            if change["change"] == "deleted":
                messages.pop(change["id"], None)
            else:
                messages[change["id"]] = {key: value for key, value in change.items() if key != "change"}

    def remember_own(self, chat_id: int, own: list[dict]) -> None:
        self.messages.setdefault(chat_id, {}).update({message["id"]: message for message in own})


@dataclass(frozen=True)
class Origin:
    account: str | None
    chat_id: int
    message_id: int


@dataclass(frozen=True)
class Sender:
    account: str | None
    sent: dict[int, Origin]

    def message_id(self, reference: int | dict, chat_id: int) -> int:
        if not isinstance(reference, dict):
            return reference
        number = reference["step"]
        if number not in self.sent:
            raise AgentgError("invalid_reference", f"Step {number} sent no message to refer to")
        origin = self.sent[number]
        _, kind = utils.resolve_id(chat_id)
        if origin.account != self.account and kind is not types.PeerChannel:
            raise AgentgError(
                "invalid_reference",
                f"Step {number} acted as another account, and outside a supergroup or a channel each "
                "account numbers the messages its own way",
            )
        if origin.chat_id != chat_id:
            raise AgentgError(
                "invalid_reference",
                f"Step {number} sent its message into another chat than the one this step takes it from",
            )
        return origin.message_id

    def message_ids(self, references: int | dict | list, chat_id: int) -> list[int]:
        several = references if isinstance(references, list) else [references]
        return [self.message_id(reference, chat_id) for reference in several]


async def run_scenario(clients: dict[str, TelegramClient], scenario: dict, default: str | None) -> dict:
    memories: dict[str, Memory] = {}
    sent: dict[int, Origin] = {}

    results = []
    for number, step in enumerate(scenario["steps"], 1):
        if "pause" in step:
            await asyncio.sleep(step["pause"])
            log.note("step", number=number, action="pause", status="ok")
            results.append({"step": number, "do": step, "status": "ok"})
            continue

        account = step.get("as", default)
        try:
            outcome, acted_in = await run_step(
                clients[account],
                scenario,
                step,
                memories.setdefault(account, Memory()),
                Sender(account, sent),
            )
            payload = {"status": "ok"} | outcome
            own = payload.get("sent") or payload.get("edited")
            if own is not None:
                sent[number] = Origin(account, acted_in, own["id"])
        except Exception as error:
            details, exit_code = describe_error(error)
            status = "flood_wait" if exit_code == EXIT_FLOOD_WAIT else "error"
            payload = {"status": status, "exit_code": exit_code, **details}

        log.note("step", number=number, action=_action(step), account=account, status=payload["status"])
        results.append({"step": number, "do": step, **payload})
        if payload["status"] != "ok":
            break

    return {"status": results[-1]["status"], "steps": results}


async def run_step(
    client: TelegramClient, scenario: dict, step: dict, memory: Memory, sender: Sender
) -> tuple[dict, int | None]:
    action = _action(step)
    chat = await memory.peer(client, step.get("peer", scenario.get("peer"))) if action in IN_CHAT else None
    acts_in = await memory.peer(client, step["unblock"]) if action == "unblock" else chat
    if acts_in is not None and action not in READING:
        await memory.note_what_is_there(client, acts_in)
    watch = await memory.peer(client, step.get("watch"))
    asked = action not in ON_REQUEST or any(key in step for key in ASKING_KEYS)
    waiting = waiting_for(scenario, step) if asked else None

    payload, acted_in = await _perform(client, action, step, chat, watch, waiting, memory, sender)
    watched = acted_in if watch is None else await client.get_peer_id(watch)
    own = reaction.own_messages(payload)
    if "last_id" in payload and watched is not None:
        memory.remember(watched, payload, own if watched == acted_in else [])
    if own and watched != acted_in:
        memory.remember_own(acted_in, own)
    for message_id in payload.get("deleted", []):
        memory.messages.get(acted_in, {}).pop(message_id, None)
    return payload, acted_in


async def _perform(
    client: TelegramClient,
    action: str,
    step: dict,
    chat,
    watch,
    waiting: Waiting | None,
    memory: Memory,
    sender: Sender,
) -> tuple[dict, int | None]:
    value = step[action]
    in_chat = None if chat is None else await client.get_peer_id(chat)

    if action == "send":
        reply_to = sender.message_id(step["reply_to"], in_chat) if "reply_to" in step else step.get("topic")
        payload = await messages.send_message(
            client, chat, message_of(value), waiting, reply_to=reply_to, watch=watch
        )
        return payload, in_chat
    if action in ON_A_MESSAGE:
        payload = await _act_on_message(client, action, value, chat, in_chat, watch, waiting, memory, sender)
        return payload, in_chat
    if action == "click":
        target = value if isinstance(value, dict) else {"text": value}
        position = target.get("pos")
        selector = ButtonSelector(
            text=target.get("text"),
            position=tuple(position) if position is not None else None,
            data=target.get("data"),
        )
        requested = clicks.RequestedData(
            share_phone=target.get("share_phone", False),
            location=tuple(target["location"]) if "location" in target else None,
            chosen=tuple([await memory.peer(client, choice) for choice in target.get("choose", [])]),
            web_data=target.get("web_data"),
        )
        message_id = sender.message_id(target["message"], in_chat) if "message" in target else None
        payload = await clicks.press_button(client, chat, message_id, selector, waiting, watch, requested)
        return payload, in_chat
    if action == "wait":
        after = memory.cursors[in_chat]
        return await reaction.wait_for(client, chat, after, waiting, memory.messages.get(in_chat)), in_chat
    if action == "join":
        return await _join(client, value, waiting, watch, memory)

    if action == "inline":
        bot = await memory.peer(client, value["bot"])
        payload = await inline.send_inline_result(
            client, chat, bot, value.get("query", ""), value["pick"], waiting, watch=watch
        )
        return payload, in_chat
    if action == "download":
        message_id = None if value is True else sender.message_id(value, in_chat)
        message = await message_with_file(client, chat, message_id)
        out = Path(step["out"]) if "out" in step else None
        path = await save_file(client, message, out, _download_timeout(step))
        return {"message_id": message.id, "path": str(path), "media": serialize_media(message)}, None

    target = await memory.peer(client, value)
    if action == "member":
        return _checked_member(await members.member_status(client, chat, target), step), None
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
    if action == "ban":
        return await membership.ban(client, chat, target, waiting, watch), in_chat
    if action == "unban":
        return await membership.unban(client, chat, target, waiting, watch), in_chat
    if action == "promote":
        payload = await membership.promote(
            client, chat, target, waiting, watch, step.get("rights"), step.get("rank")
        )
        return payload, in_chat
    if action == "demote":
        return await membership.demote(client, chat, target, waiting, watch), in_chat
    raise NotImplementedError(f'The step "{action}" has no way to run')


async def _join(
    client: TelegramClient, target: str | int, waiting: Waiting | None, watch, memory: Memory
) -> tuple[dict, int | None]:
    if waiting is not None and watch is None:
        payload = await membership.join_chat(client, target, waiting)
        return payload, payload.get("chat", {}).get("id")

    entered: list[membership.Joined] = []

    async def join() -> dict:
        entered.append(await membership.join(client, target, before_a_wait=True))
        return entered[0].payload

    payload = await reaction.observe(client, watch, join, waiting)
    joined = entered[0]
    if joined.chat is None:
        return payload, None
    chat_id = await client.get_peer_id(joined.chat)
    if chat_id not in memory.cursors:
        memory.cursors[chat_id] = await membership.reaction_start(client, joined)
    return payload, chat_id


async def _act_on_message(
    client: TelegramClient,
    action: str,
    value,
    chat,
    in_chat: int,
    watch,
    waiting: Waiting | None,
    memory: Memory,
    sender: Sender,
) -> dict:
    if action == "delete":
        return await messages.delete_messages(client, chat, sender.message_ids(value, in_chat))
    if action == "edit":
        message_id = sender.message_id(value["message"], in_chat)
        return await messages.edit_message(client, chat, message_id, value["text"], waiting, watch)
    if action == "forward":
        source = await memory.peer(client, value["from"])
        message_ids = sender.message_ids(value["message"], await client.get_peer_id(source))
        return await messages.forward(client, chat, source, message_ids, waiting, watch)

    target = value if isinstance(value, dict) else {"options" if action == "vote" else "emoji": value}
    message_id = sender.message_id(target["message"], in_chat) if "message" in target else None
    if action == "react":
        return await messages.react(client, chat, message_id, target["emoji"], waiting, watch)
    if action == "vote":
        options = target["options"] if isinstance(target["options"], list) else [target["options"]]
        return await messages.vote(client, chat, message_id, options, waiting, watch)
    raise NotImplementedError(f'The step "{action}" has no way to run')


def _checked_member(member: dict, step: dict) -> dict:
    if "expect_status" not in step:
        return {"member": member}
    matched = member["status"] == step["expect_status"]
    return {"status": "ok" if matched else "expectation_failed", "member": member, "matched": matched}


def _action(step: dict) -> str:
    return next(action for action in ACTIONS if action in step)

import asyncio
from dataclasses import dataclass, field
from pathlib import Path

from telethon import TelegramClient, utils
from telethon.tl import types

from agentg import clicks, inline, log, members, membership, messages, reaction
from agentg.buttons import ButtonSelector
from agentg.downloads import message_with_file, save_file
from agentg.errors import EXIT_FLOOD_WAIT, AgentgError, describe_error, foreseen
from agentg.peers import resolve_peer
from agentg.reaction import Waiting
from agentg.scenario_format import ASKING_KEYS, IN_CHAT, action_of, download_timeout, message_of, waiting_for
from agentg.serialize import serialize_media

READING = {"member", "download"}
ON_REQUEST = {"join", "leave", "unblock", "add_member", "remove_member", "ban", "unban", "promote", "demote"}

Acted = tuple[dict, int | None]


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


@dataclass(frozen=True)
class StepRun:
    client: TelegramClient
    step: dict
    chat: object
    chat_id: int | None
    watch: object
    waiting: Waiting | None
    memory: Memory
    sender: Sender

    @property
    def value(self):
        return self.step[action_of(self.step)]

    async def peer(self, value: str | int):
        return await self.memory.peer(self.client, value)

    def message_id(self, reference: int | dict) -> int:
        return self.sender.message_id(reference, self.chat_id)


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
            if not foreseen(error):
                log.note_traceback(error)
            details, exit_code = describe_error(error)
            status = "flood_wait" if exit_code == EXIT_FLOOD_WAIT else "error"
            payload = {"status": status, "exit_code": exit_code, **details}

        log.note("step", number=number, action=action_of(step), account=account, status=payload["status"])
        results.append({"step": number, "do": step, **payload})
        if payload["status"] != "ok":
            break

    return {"status": results[-1]["status"], "steps": results}


async def run_step(
    client: TelegramClient, scenario: dict, step: dict, memory: Memory, sender: Sender
) -> Acted:
    action = action_of(step)
    chat = await memory.peer(client, step.get("peer", scenario.get("peer"))) if action in IN_CHAT else None
    acts_in = await memory.peer(client, step["unblock"]) if action == "unblock" else chat
    if acts_in is not None and action not in READING:
        await memory.note_what_is_there(client, acts_in)
    watch = await memory.peer(client, step.get("watch"))
    asked = action not in ON_REQUEST or any(key in step for key in ASKING_KEYS)
    waiting = waiting_for(scenario, step) if asked else None
    chat_id = None if chat is None else await client.get_peer_id(chat)

    run = StepRun(client, step, chat, chat_id, watch, waiting, memory, sender)
    payload, acted_in = await STEP_RUNNERS[action](run)
    watched = acted_in if watch is None else await client.get_peer_id(watch)
    own = reaction.own_messages(payload)
    if "last_id" in payload and watched is not None:
        memory.remember(watched, payload, own if watched == acted_in else [])
    if own and watched != acted_in:
        memory.remember_own(acted_in, own)
    for message_id in payload.get("deleted", []):
        memory.messages.get(acted_in, {}).pop(message_id, None)
    return payload, acted_in


async def _send(run: StepRun) -> Acted:
    reply_to = run.message_id(run.step["reply_to"]) if "reply_to" in run.step else run.step.get("topic")
    content = message_of(run.value)
    payload = await messages.send_message(
        run.client, run.chat, content, run.waiting, reply_to=reply_to, watch=run.watch
    )
    return payload, run.chat_id


async def _click(run: StepRun) -> Acted:
    target = run.value if isinstance(run.value, dict) else {"text": run.value}
    message_id = run.message_id(target["message"]) if "message" in target else None
    position = target.get("pos")
    selector = ButtonSelector(
        text=target.get("text"),
        position=tuple(position) if position is not None else None,
        data=target.get("data"),
    )
    requested = clicks.RequestedData(
        share_phone=target.get("share_phone", False),
        location=tuple(target["location"]) if "location" in target else None,
        chosen=tuple([await run.peer(choice) for choice in target.get("choose", [])]),
        web_data=target.get("web_data"),
    )
    payload = await clicks.press_button(
        run.client, run.chat, message_id, selector, run.waiting, run.watch, requested
    )
    return payload, run.chat_id


async def _wait(run: StepRun) -> Acted:
    after = run.memory.cursors[run.chat_id]
    seen = run.memory.messages.get(run.chat_id)
    return await reaction.wait_for(run.client, run.chat, after, run.waiting, seen), run.chat_id


async def _join(run: StepRun) -> Acted:
    if run.waiting is not None and run.watch is None:
        payload = await membership.join_chat(run.client, run.value, run.waiting)
        return payload, payload.get("chat", {}).get("id")

    entered: list[membership.Joined] = []

    async def join() -> dict:
        entered.append(await membership.join(run.client, run.value, before_a_wait=True))
        return entered[0].payload

    payload = await reaction.observe(run.client, run.watch, join, run.waiting)
    joined = entered[0]
    if joined.chat is None:
        return payload, None
    chat_id = await run.client.get_peer_id(joined.chat)
    if chat_id not in run.memory.cursors:
        run.memory.cursors[chat_id] = await membership.reaction_start(run.client, joined)
    return payload, chat_id


async def _inline(run: StepRun) -> Acted:
    bot = await run.peer(run.value["bot"])
    query, pick = run.value.get("query", ""), run.value["pick"]
    payload = await inline.send_inline_result(
        run.client, run.chat, bot, query, pick, run.waiting, watch=run.watch
    )
    return payload, run.chat_id


async def _download(run: StepRun) -> Acted:
    message_id = None if run.value is True else run.message_id(run.value)
    message = await message_with_file(run.client, run.chat, message_id)
    out = Path(run.step["out"]) if "out" in run.step else None
    path = await save_file(run.client, message, out, download_timeout(run.step))
    return {"message_id": message.id, "path": str(path), "media": serialize_media(message)}, None


async def _vote(run: StepRun) -> Acted:
    target = run.value if isinstance(run.value, dict) else {"options": run.value}
    message_id = run.message_id(target["message"]) if "message" in target else None
    options = target["options"] if isinstance(target["options"], list) else [target["options"]]
    return await messages.vote(run.client, run.chat, message_id, options, run.waiting, run.watch), run.chat_id


async def _react(run: StepRun) -> Acted:
    target = run.value if isinstance(run.value, dict) else {"emoji": run.value}
    message_id = run.message_id(target["message"]) if "message" in target else None
    payload = await messages.react(run.client, run.chat, message_id, target["emoji"], run.waiting, run.watch)
    return payload, run.chat_id


async def _edit(run: StepRun) -> Acted:
    message_id = run.message_id(run.value["message"])
    payload = await messages.edit_message(
        run.client, run.chat, message_id, run.value["text"], run.waiting, run.watch
    )
    return payload, run.chat_id


async def _forward(run: StepRun) -> Acted:
    source = await run.peer(run.value["from"])
    message_ids = run.sender.message_ids(run.value["message"], await run.client.get_peer_id(source))
    payload = await messages.forward(run.client, run.chat, source, message_ids, run.waiting, run.watch)
    return payload, run.chat_id


async def _delete(run: StepRun) -> Acted:
    message_ids = run.sender.message_ids(run.value, run.chat_id)
    return await messages.delete_messages(run.client, run.chat, message_ids), run.chat_id


async def _member(run: StepRun) -> Acted:
    member = await members.member_status(run.client, run.chat, await run.peer(run.value))
    if "expect_status" not in run.step:
        return {"member": member}, None
    matched = member["status"] == run.step["expect_status"]
    return {"status": "ok" if matched else "expectation_failed", "member": member, "matched": matched}, None


async def _leave(run: StepRun) -> Acted:
    return await membership.leave_chat(run.client, await run.peer(run.value), run.waiting, run.watch), None


async def _block(run: StepRun) -> Acted:
    return await membership.block(run.client, await run.peer(run.value)), None


async def _unblock(run: StepRun) -> Acted:
    target = await run.peer(run.value)
    payload = await membership.unblock(run.client, target, run.waiting, run.watch)
    return payload, await run.client.get_peer_id(target)


async def _add_member(run: StepRun) -> Acted:
    user, start = await run.peer(run.value), run.step.get("start")
    payload = await membership.add_member(run.client, run.chat, user, run.waiting, run.watch, start)
    return payload, run.chat_id


async def _remove_member(run: StepRun) -> Acted:
    user = await run.peer(run.value)
    return await membership.remove_member(run.client, run.chat, user, run.waiting, run.watch), run.chat_id


async def _ban(run: StepRun) -> Acted:
    user = await run.peer(run.value)
    return await membership.ban(run.client, run.chat, user, run.waiting, run.watch), run.chat_id


async def _unban(run: StepRun) -> Acted:
    user = await run.peer(run.value)
    return await membership.unban(run.client, run.chat, user, run.waiting, run.watch), run.chat_id


async def _promote(run: StepRun) -> Acted:
    user, rights, rank = await run.peer(run.value), run.step.get("rights"), run.step.get("rank")
    payload = await membership.promote(run.client, run.chat, user, run.waiting, run.watch, rights, rank)
    return payload, run.chat_id


async def _demote(run: StepRun) -> Acted:
    user = await run.peer(run.value)
    return await membership.demote(run.client, run.chat, user, run.waiting, run.watch), run.chat_id


STEP_RUNNERS = {
    "send": _send,
    "click": _click,
    "wait": _wait,
    "join": _join,
    "inline": _inline,
    "download": _download,
    "vote": _vote,
    "react": _react,
    "edit": _edit,
    "forward": _forward,
    "delete": _delete,
    "member": _member,
    "leave": _leave,
    "block": _block,
    "unblock": _unblock,
    "add_member": _add_member,
    "remove_member": _remove_member,
    "ban": _ban,
    "unban": _unban,
    "promote": _promote,
    "demote": _demote,
}

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from functools import partial

from telethon import TelegramClient, errors
from telethon.tl import functions, types
from telethon.tl.custom import Message

from agentg import log
from agentg.content import post
from agentg.errors import AgentgError
from agentg.reaction import Waiting, observe, other_chat, send_and_observe
from agentg.serialize import serialize_media, serialize_message, serialize_reactions
from agentg.watch import SNAPSHOT_SIZE

SCAN_SIZE = 100
SENDERS_TELEGRAM_DOES_NOT_FILTER = (types.InputPeerUser, types.InputPeerSelf)


@dataclass(frozen=True)
class Wanted:
    fits: Callable[[Message], bool]
    error: str
    when_newest: str
    when_named: str | None = None


async def send_message(
    client: TelegramClient,
    peer,
    content: dict,
    waiting: Waiting | None,
    reply_to: int | None = None,
    watch=None,
) -> dict:
    return await send_and_observe(
        client, peer, partial(post, client, peer, content, reply_to), waiting, watch
    )


async def history_page(
    client: TelegramClient,
    peer,
    limit: int,
    after: int | None,
    before: int | None,
    query: str | None,
    sender,
) -> dict:
    if sender is not None and isinstance(peer, SENDERS_TELEGRAM_DOES_NOT_FILTER):
        sender_id = await client.get_peer_id(sender)
        found = await _sent_by(client, peer, sender_id, limit + 1, after, before, query)
    elif after is None:
        found = await client.get_messages(
            peer, limit=limit + 1, offset_id=before or 0, search=query, from_user=sender
        )
    else:
        found = await client.get_messages(
            peer,
            limit=limit + 1,
            min_id=after,
            max_id=before or 0,
            reverse=True,
            search=query,
            from_user=sender,
        )
    page = found[:limit] if after is not None else list(reversed(found[:limit]))
    return {"messages": [serialize_message(message) for message in page], "more": len(found) > limit}


async def _sent_by(
    client: TelegramClient,
    peer,
    sender_id: int,
    wanted: int,
    after: int | None,
    before: int | None,
    query: str | None,
) -> list[Message]:
    found: list[Message] = []
    while len(found) < wanted:
        if after is None:
            scanned = await client.get_messages(peer, limit=SCAN_SIZE, offset_id=before or 0, search=query)
        else:
            scanned = await client.get_messages(
                peer, limit=SCAN_SIZE, min_id=after, max_id=before or 0, reverse=True, search=query
            )
        if not scanned:
            break
        found += [message for message in scanned if message.sender_id == sender_id]
        if after is None:
            before = scanned[-1].id
        else:
            after = scanned[-1].id
    return found[:wanted]


async def vote(
    client: TelegramClient,
    peer,
    message_id: int | None,
    options: Sequence[int],
    waiting: Waiting | None,
    watch=None,
) -> dict:
    watch = await other_chat(client, peer, watch)
    message = await target(client, peer, message_id, WITH_POLL)
    answers = message.media.poll.answers
    unknown = [option for option in options if option >= len(answers)]
    if unknown:
        raise AgentgError(
            "option_not_found",
            f"The poll has {len(answers)} options, so there is no option {unknown[0]}",
            options=[answer.text.text for answer in answers],
        )

    async def act() -> dict:
        chosen = [answers[option].option for option in options]
        await client(functions.messages.SendVoteRequest(peer, message.id, chosen))
        log.note("voted", message=message.id, options=",".join(map(str, options)))
        voted = await client.get_messages(peer, ids=message.id)
        return {"message_id": message.id} | ({"media": serialize_media(voted)} if voted else {})

    return await _act_on(client, peer, message, act, waiting, watch)


async def react(
    client: TelegramClient,
    peer,
    message_id: int | None,
    emoji: str | None,
    waiting: Waiting | None,
    watch=None,
) -> dict:
    watch = await other_chat(client, peer, watch)
    message = await target(client, peer, message_id, REACTABLE)

    reacted_as: list[dict] = []

    async def act() -> dict:
        reaction = [] if emoji is None else [types.ReactionEmoji(emoji)]
        await client(functions.messages.SendReactionRequest(peer, message.id, reaction=reaction))
        log.note("reacted", message=message.id, emoji=emoji)
        reacted = await client.get_messages(peer, ids=message.id)
        if reacted is not None:
            reacted_as.append(serialize_message(reacted))
        return {
            "message_id": message.id,
            "reactions": serialize_reactions(reacted and reacted.reactions) or [],
        }

    return await _act_on(client, peer, message, act, waiting, watch, reacted_as)


async def edit_message(
    client: TelegramClient, peer, message_id: int, text: str, waiting: Waiting | None, watch=None
) -> dict:
    async def edit() -> list[Message]:
        return [await client.edit_message(peer, message_id, text, parse_mode=None)]

    return await send_and_observe(client, peer, edit, waiting, watch, label="edited")


async def forward(
    client: TelegramClient, peer, source, message_ids: Sequence[int], waiting: Waiting | None, watch=None
) -> dict:
    wanted = list(message_ids)
    left: list[int] = []

    async def post() -> list[Message]:
        try:
            forwarded = await client.forward_messages(peer, wanted, source)
        except errors.MessageIdInvalidError:
            found = await client.get_messages(source, ids=wanted)
            if any(message is not None for message in found):
                raise
            forwarded = found
        left.extend(
            message_id for message_id, message in zip(wanted, forwarded, strict=True) if message is None
        )
        if len(left) == len(wanted):
            raise AgentgError(
                "message_not_found",
                "Telegram forwarded none of these messages, as it does for ids the chat they come from lacks",
                messages=left,
            )
        return [message for message in forwarded if message is not None]

    payload = await send_and_observe(client, peer, post, waiting, watch)
    return payload | ({"not_forwarded": left} if left else {})


async def delete_messages(client: TelegramClient, peer, message_ids: Sequence[int]) -> dict:
    wanted = list(message_ids)
    found = await client.get_messages(peer, ids=wanted)
    missing = [message_id for message_id, message in zip(wanted, found, strict=True) if message is None]
    if missing:
        raise AgentgError("message_not_found", "These messages do not exist in this chat", messages=missing)

    await client.delete_messages(peer, wanted, revoke=True)
    kept = [message.id for message in await client.get_messages(peer, ids=wanted) if message is not None]
    deleted = [message_id for message_id in wanted if message_id not in kept]
    log.note("deleted", ids=",".join(map(str, deleted)), kept=",".join(map(str, kept)))
    return {"deleted": deleted} | ({"not_deleted": kept} if kept else {})


async def _act_on(
    client: TelegramClient,
    peer,
    message: Message,
    act,
    waiting: Waiting | None,
    watch,
    reacted_as: Iterable[dict] = (),
) -> dict:
    if watch is not None:
        return await observe(client, watch, act, waiting)
    return await observe(client, peer, act, waiting, also=[message.id], reacted_as=reacted_as)


async def target(client: TelegramClient, peer, message_id: int | None, wanted: Wanted) -> Message:
    if message_id is None:
        recent = await client.get_messages(peer, limit=SNAPSHOT_SIZE)
        newest = next((message for message in recent if wanted.fits(message)), None)
        if newest is None:
            raise AgentgError(wanted.error, f"None of the last {SNAPSHOT_SIZE} messages {wanted.when_newest}")
        return newest

    message = await client.get_messages(peer, ids=message_id)
    if message is None:
        raise AgentgError("message_not_found", f"Message {message_id} does not exist in this chat")
    if wanted.when_named is not None and not wanted.fits(message):
        raise AgentgError(wanted.error, f"Message {message_id} {wanted.when_named}")
    return message


def _takes_a_reaction_of_others(message: Message) -> bool:
    return not message.out and (message.action is None or bool(message.reactions_are_possible))


def _has_poll(message: Message) -> bool:
    return isinstance(message.media, types.MessageMediaPoll)


WITH_POLL = Wanted(_has_poll, "no_poll", when_newest="has a poll", when_named="has no poll")
REACTABLE = Wanted(_takes_a_reaction_of_others, "no_message", when_newest="comes from another participant")

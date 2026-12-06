import asyncio

import pytest
from telethon import errors
from telethon.tl import functions, types

from agentg import messages
from agentg.errors import AgentgError
from agentg.reaction import Waiting
from tests.conftest import SENT_AT, make_message
from tests.test_watch import FakeChat, reactions

GROUP = types.InputPeerChat(chat_id=77)
SAVED = types.InputPeerSelf()


def quiz(message_id: int) -> object:
    answers = [
        types.PollAnswer(text=types.TextWithEntities(text, []), option=bytes([index]))
        for index, text in enumerate(["3", "4"])
    ]
    poll = types.Poll(id=1, question=types.TextWithEntities("2+2?", []), answers=answers, hash=0, quiz=True)
    return make_message(message_id, media=types.MessageMediaPoll(poll, types.PollResults()))


class Telegram:
    def __init__(
        self,
        *chat_messages,
        undeletable: tuple[int, ...] = (),
        absent: tuple[int, ...] = (),
        refused: tuple[int, ...] = (),
        deletes_the_target: bool = False,
    ):
        self.deletes_the_target = deletes_the_target
        self.messages = {message.id: message for message in chat_messages}
        self.undeletable = undeletable
        self.absent = absent
        self.refused = refused
        self.requests = []

    async def get_messages(self, peer, *, ids=None, limit=None):
        if isinstance(ids, list):
            return [self.messages.get(message_id) for message_id in ids]
        if ids is not None:
            return self.messages.get(ids)
        return sorted(self.messages.values(), key=lambda message: -message.id)[:limit]

    async def get_peer_id(self, peer):
        return -peer.chat_id

    async def __call__(self, request):
        self.requests.append(request)
        if self.deletes_the_target:
            del self.messages[request.msg_id]

    async def edit_message(self, peer, message_id, text, **options):
        return make_message(message_id, text, out=True)

    async def forward_messages(self, peer, message_ids, source):
        alone_and_absent = len(message_ids) == 1 and message_ids[0] in self.absent
        if alone_and_absent or set(message_ids) & set(self.refused):
            raise errors.MessageIdInvalidError(request=None)
        return [
            None if message_id in self.absent else make_message(900 + index, f"copy of {message_id}")
            for index, message_id in enumerate(message_ids)
        ]

    async def delete_messages(self, peer, message_ids, revoke):
        for message_id in message_ids:
            if message_id not in self.undeletable:
                del self.messages[message_id]


def test_vote_sends_the_option_of_the_newest_poll_and_shows_the_poll():
    telegram = Telegram(quiz(5), make_message(6, "Pick one"))

    payload = asyncio.run(messages.vote(telegram, GROUP, None, [1], None))

    assert isinstance(telegram.requests[0], functions.messages.SendVoteRequest)
    assert (telegram.requests[0].msg_id, telegram.requests[0].options) == (5, [b"\x01"])
    assert payload["message_id"] == 5
    assert payload["media"]["question"] == "2+2?"


def test_vote_for_an_option_the_poll_lacks_sends_nothing():
    telegram = Telegram(quiz(5))

    with pytest.raises(AgentgError) as raised:
        asyncio.run(messages.vote(telegram, GROUP, 5, [2], None))

    assert raised.value.code == "option_not_found"
    assert raised.value.details["options"] == ["3", "4"]
    assert telegram.requests == []


def test_vote_needs_a_poll():
    telegram = Telegram(make_message(6, "No poll here"))

    with pytest.raises(AgentgError) as newest:
        asyncio.run(messages.vote(telegram, GROUP, None, [0], None))
    with pytest.raises(AgentgError) as by_id:
        asyncio.run(messages.vote(telegram, GROUP, 6, [0], None))

    assert newest.value.code == by_id.value.code == "no_poll"


def test_reaction_goes_to_the_newest_message_of_someone_else_and_can_be_taken_off():
    telegram = Telegram(make_message(5, "Welcome"), make_message(6, "/start", out=True))

    asyncio.run(messages.react(telegram, GROUP, None, "👍", None))
    asyncio.run(messages.react(telegram, GROUP, 6, None, None))

    put, taken_off = telegram.requests
    assert (put.msg_id, put.reaction) == (5, [types.ReactionEmoji("👍")])
    assert (taken_off.msg_id, taken_off.reaction) == (6, [])


class ThanksForAReaction(FakeChat):
    def add_event_handler(self, *args):
        pass

    def remove_event_handler(self, *args):
        pass

    async def get_messages(self, peer, *, ids=None, **options):
        if isinstance(ids, int):
            return self.messages.get(ids)
        return await super().get_messages(peer, ids=ids, **options)

    async def __call__(self, request):
        if not isinstance(request, functions.messages.SendReactionRequest):
            return await super().__call__(request)
        liked = reactions(("👍", 1), chosen="👍")
        self.put(make_message(request.msg_id, "Thanks", edit_date=SENT_AT, reactions=liked))


def test_bot_edit_made_before_the_reaction_is_read_back_is_its_reaction():
    chat = ThanksForAReaction(make_message(5, "Welcome"))
    waiting = Waiting(timeout=0.5, settle=0.05, expect="Thanks")

    payload = asyncio.run(messages.react(chat, GROUP, 5, "👍", waiting))

    assert (payload["status"], payload["matched"]) == ("ok", True)
    assert [(change["change"], change["text"]) for change in payload["changes"]] == [("edited", "Thanks")]


def test_reaction_skips_a_service_message_that_takes_none():
    pinned = make_message(7, action=types.MessageActionPinMessage())
    telegram = Telegram(make_message(5, "Welcome"), make_message(6, "/start", out=True), pinned)

    asyncio.run(messages.react(telegram, GROUP, None, "👍", None))

    assert telegram.requests[0].msg_id == 5


def test_vote_and_reaction_report_a_target_the_bot_deleted_at_once():
    voted = asyncio.run(messages.vote(Telegram(quiz(5), deletes_the_target=True), GROUP, 5, [1], None))
    reacted = asyncio.run(
        messages.react(Telegram(make_message(5, "Welcome"), deletes_the_target=True), GROUP, 5, "👍", None)
    )

    assert voted == {"message_id": 5}
    assert reacted == {"message_id": 5, "reactions": []}


def test_edit_shows_the_message_as_edited():
    payload = asyncio.run(messages.edit_message(Telegram(), GROUP, 6, "fixed", None))

    assert (payload["edited"]["id"], payload["edited"]["text"]) == (6, "fixed")


def test_several_forwarded_messages_come_back_as_an_album():
    payload = asyncio.run(messages.forward(Telegram(), GROUP, SAVED, [3, 4], None))

    assert payload["sent"]["id"] == 900
    assert [message["text"] for message in payload["album"]] == ["copy of 3", "copy of 4"]
    assert "not_forwarded" not in payload


def test_forward_names_the_messages_the_source_chat_lacks():
    payload = asyncio.run(messages.forward(Telegram(absent=(4,)), GROUP, SAVED, [3, 4, 5], None))

    assert [message["text"] for message in payload["album"]] == ["copy of 3", "copy of 5"]
    assert payload["not_forwarded"] == [4]


def test_forward_of_one_message_among_missing_ones_is_not_an_album():
    payload = asyncio.run(messages.forward(Telegram(absent=(3,)), GROUP, SAVED, [3, 4], None))

    assert payload["sent"]["text"] == "copy of 4"
    assert "album" not in payload
    assert payload["not_forwarded"] == [3]


@pytest.mark.parametrize("missing", [[3], [3, 4]])
def test_forward_of_only_missing_messages_fails(missing):
    with pytest.raises(AgentgError) as raised:
        asyncio.run(messages.forward(Telegram(absent=tuple(missing)), GROUP, SAVED, missing, None))

    assert raised.value.code == "message_not_found"
    assert raised.value.details["messages"] == missing


@pytest.mark.parametrize("wanted", [[3], [3, 4]])
def test_forward_that_telegram_refuses_for_an_existing_message_keeps_telegrams_error(wanted):
    telegram = Telegram(make_message(3, "pinned a message"), refused=(3,), absent=(4,))

    with pytest.raises(errors.MessageIdInvalidError):
        asyncio.run(messages.forward(telegram, GROUP, SAVED, wanted, None))


def test_delete_names_the_messages_telegram_left_in_place():
    telegram = Telegram(make_message(5, "Welcome"), make_message(6, "/start", out=True), undeletable=(5,))

    result = asyncio.run(messages.delete_messages(telegram, GROUP, [6, 5]))

    assert result == {"deleted": [6], "not_deleted": [5]}


def test_delete_of_any_message_reports_only_what_is_gone():
    telegram = Telegram(make_message(5, "Welcome"), make_message(6, "/start", out=True))

    assert asyncio.run(messages.delete_messages(telegram, GROUP, [5, 6])) == {"deleted": [5, 6]}
    assert telegram.messages == {}


def test_delete_of_a_message_that_does_not_exist_deletes_nothing():
    telegram = Telegram(make_message(6, "/start", out=True))

    with pytest.raises(AgentgError) as raised:
        asyncio.run(messages.delete_messages(telegram, GROUP, [6, 9]))

    assert raised.value.code == "message_not_found"
    assert raised.value.details["messages"] == [9]
    assert list(telegram.messages) == [6]

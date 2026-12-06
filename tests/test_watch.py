import asyncio
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest
from telethon.tl import types

from agentg import log, paths
from agentg import watch as watch_module
from agentg.serialize import serialize_message
from agentg.watch import (
    ChatSignals,
    Snapshot,
    Standing,
    snapshot_of,
    standing_of,
    take_snapshot,
    watch_changes,
    with_own_reactions_as_in,
)
from tests.conftest import BOT_ID, SENT_AT, make_message, told

FAST = {"timeout": 1.0, "settle": 0.05, "poll_interval": 0.01}


class FakeChat:
    def __init__(self, *messages):
        self.messages = {message.id: message for message in messages}
        self.scheduled: dict[int, Callable[[], None]] = {}
        self.polls = 0
        self.id_requests: list[list[int]] = []
        self.pts = 0
        self.channel_pts: int | None = None
        self.without_dialog = False

    def at_poll(self, number: int, change: Callable[[], None]) -> None:
        self.scheduled[number] = change

    async def get_messages(self, peer, *, ids=None, min_id=None, offset_id=None, limit=None, reverse=False):
        if ids is not None:
            self.id_requests.append(list(ids))
            return [self.messages.get(message_id) for message_id in ids]

        self.polls += 1
        if self.polls in self.scheduled:
            self.scheduled[self.polls]()
        in_range = [
            message
            for message in self.messages.values()
            if message.id > (min_id or 0) and (offset_id is None or message.id < offset_id)
        ]
        return sorted(in_range, key=lambda message: message.id, reverse=not reverse)[:limit]

    async def __call__(self, request):
        dialogs = [] if self.without_dialog else [SimpleNamespace(pts=self.channel_pts)]
        return SimpleNamespace(dialogs=dialogs, state=SimpleNamespace(pts=self.pts, date=SENT_AT, qts=0))

    async def get_peer_id(self, peer):
        return BOT_ID

    def put(self, message) -> None:
        self.messages[message.id] = message

    def tell(self, message, pts: int) -> None:
        self.put(message)
        if self.channel_pts is None:
            self.pts = pts
        else:
            self.channel_pts = pts


def watch(chat: FakeChat, snapshot: Snapshot, **options):
    return asyncio.run(watch_changes(chat, "bot", snapshot, **(FAST | options)))


def test_snapshot_reads_a_message_older_than_the_last_ten_only_when_asked_for_it():
    chat = FakeChat(*(make_message(message_id, f"message {message_id}") for message_id in range(1, 13)))

    snapshot = asyncio.run(take_snapshot(chat, "bot", also=[1, 12]))

    assert sorted(snapshot.messages) == [1, *range(3, 13)]
    assert chat.id_requests == [[1]]


def test_new_reply_is_reported_once_with_its_latest_edit():
    chat = FakeChat(make_message(1, "hello"))
    snapshot = asyncio.run(take_snapshot(chat, "bot"))
    chat.polls = 0
    chat.at_poll(2, lambda: chat.put(make_message(2, "Loading…")))
    chat.at_poll(3, lambda: chat.put(make_message(2, "Done", edit_date=SENT_AT)))

    result = watch(chat, snapshot)

    assert result.settled
    assert [(change["change"], change["id"], change["text"]) for change in result.changes] == [
        ("new", 2, "Done")
    ]


def test_edit_and_deletion_of_earlier_messages_are_reported():
    chat = FakeChat(make_message(1, "menu"), make_message(2, "old notice"))
    snapshot = asyncio.run(take_snapshot(chat, "bot"))
    chat.polls = 0
    chat.at_poll(1, lambda: chat.put(make_message(1, "menu v2", edit_date=SENT_AT)))
    chat.at_poll(2, lambda: chat.messages.pop(2))

    result = watch(chat, snapshot)

    assert [(change["change"], change["id"]) for change in result.changes] == [("edited", 1), ("deleted", 2)]


def test_own_messages_do_not_count_as_a_reaction():
    chat = FakeChat()
    chat.at_poll(1, lambda: chat.put(make_message(1, "/start", out=True)))

    result = watch(chat, Snapshot({}, 0), timeout=0.2)

    assert result.changes == []
    assert not result.settled


def test_messages_after_the_given_id_are_collected_without_a_snapshot():
    chat = FakeChat(make_message(1, "before"), make_message(2, "after"))

    result = watch(chat, Snapshot({}, 1))

    assert [change["id"] for change in result.changes] == [2]


def test_callback_answer_counts_as_a_reaction_that_can_settle_alone():
    chat = FakeChat(make_message(1, "menu"))
    snapshot = asyncio.run(take_snapshot(chat, "bot"))

    signals = ChatSignals()
    signals.react()

    result = watch(chat, snapshot, signals=signals)

    assert result.settled
    assert result.changes == []


class ReplyDuringThePoll(FakeChat):
    def __init__(self, signals: ChatSignals, reply):
        super().__init__(make_message(1, "/report", out=True))
        self.signals = signals
        self.reply = reply

    async def get_messages(self, peer, *, ids=None, **options):
        read = await super().get_messages(peer, ids=ids, **options)
        if ids is None and self.reply is not None:
            await asyncio.sleep(0.1)
            reply, self.reply = self.reply, None
            await self.signals.on_message(told(reply))
            self.put(reply)
        return read


def test_reply_that_arrives_while_the_chat_is_being_read_is_not_left_out():
    signals = ChatSignals()
    chat = ReplyDuringThePoll(signals, make_message(3, "Report ready"))

    async def scenario():
        await signals.on_message(told(make_message(2, "Processing…")))
        chat.put(make_message(2, "Processing…"))
        return await watch_changes(
            chat,
            "bot",
            snapshot_of([make_message(1, "/report", out=True)]),
            timeout=2,
            settle=0.05,
            expect="Report ready",
            signals=signals,
            poll_interval=0.01,
        )

    result = asyncio.run(scenario())

    assert result.matched
    assert [change["id"] for change in result.changes] == [2, 3]


def test_snapshot_includes_an_older_clicked_message():
    chat = FakeChat(*(make_message(message_id) for message_id in range(1, 21)))
    clicked = make_message(3, "old keyboard", reply_markup=types.ReplyKeyboardHide())

    snapshot = snapshot_of(asyncio.run(chat.get_messages("bot", limit=10)), extra=[clicked])

    assert 3 in snapshot.messages
    assert snapshot.last_id == 20


def test_snapshot_keeps_the_history_copy_of_a_message_read_earlier_as_well():
    read_earlier = make_message(5, "Pick one")
    in_history = make_message(5, "Closed", edit_date=SENT_AT)

    snapshot = snapshot_of([in_history], extra=[read_earlier])

    assert snapshot.messages[5]["text"] == "Closed"


def typing(cancel: bool = False, sender_id: int = BOT_ID) -> SimpleNamespace:
    return SimpleNamespace(action=object(), cancel=cancel, sender_id=sender_id)


def test_chat_update_wakes_the_watch_before_the_poll_interval():
    chat = FakeChat()
    signals = ChatSignals()

    async def bot_replies():
        await asyncio.sleep(0.05)
        chat.put(make_message(1, "Welcome"))
        await signals.on_message(told(make_message(1, "Welcome")))

    async def scenario():
        reply = asyncio.create_task(bot_replies())
        result = await watch_changes(
            chat, "bot", Snapshot({}, 0), timeout=10, settle=0.05, signals=signals, poll_interval=5
        )
        await reply
        return result

    started = time.monotonic()
    result = asyncio.run(scenario())

    assert time.monotonic() - started < 1
    assert result.settled
    assert [change["text"] for change in result.changes] == ["Welcome"]


def test_watch_does_not_settle_while_the_bot_is_typing(monkeypatch):
    monkeypatch.setattr(watch_module, "TYPING_SECONDS", 0.3)
    chat = FakeChat(make_message(1, "Working on it"))
    signals = ChatSignals()
    asyncio.run(signals.on_typing(typing()))

    started = time.monotonic()
    result = watch(chat, Snapshot({}, 0), signals=signals)

    assert result.settled
    assert time.monotonic() - started >= 0.3


def test_typing_ends_with_a_new_message_or_a_cancel_and_ignores_status_updates():
    signals = ChatSignals()

    asyncio.run(signals.on_typing(typing()))
    asyncio.run(signals.on_message(told(make_message(1))))
    assert signals.typing_until == 0

    asyncio.run(signals.on_typing(typing()))
    asyncio.run(signals.on_typing(typing(cancel=True)))
    assert signals.typing_until == 0

    asyncio.run(signals.on_typing(SimpleNamespace(action=None, cancel=False)))
    assert signals.typing_until == 0


def test_expected_text_ends_the_watch_without_waiting_for_silence():
    chat = FakeChat()
    chat.at_poll(1, lambda: chat.put(make_message(1, "Главное меню")))

    started = time.monotonic()
    result = watch(chat, Snapshot({}, 0), settle=5, expect="меню")

    assert result.matched
    assert time.monotonic() - started < 1


@pytest.mark.usefixtures("detached_log_handlers")
def test_collected_changes_are_logged_with_their_texts():
    log.setup(["send", "@bot", "/start"])
    chat = FakeChat()
    chat.at_poll(1, lambda: chat.put(make_message(1, "Main menu")))

    watch(chat, Snapshot({}, 0))

    assert 'event=change kind=new id=1 text="Main menu"' in paths.log_file().read_text()


def poll_message(voters: int, closed: bool = False):
    poll = types.Poll(
        id=1,
        hash=0,
        question=types.TextWithEntities("Lunch?", []),
        answers=[types.PollAnswer(types.TextWithEntities("Soup", []), b"0")],
        closed=closed,
    )
    results = types.PollResults(
        results=[types.PollAnswerVoters(option=b"0", voters=voters)], total_voters=voters
    )
    return make_message(1, media=types.MessageMediaPoll(poll=poll, results=results))


def test_a_vote_in_a_poll_is_not_a_change_but_closing_the_poll_is():
    voted = FakeChat(poll_message(voters=1))
    voted_snapshot = asyncio.run(take_snapshot(voted, "bot"))
    voted.polls = 0
    voted.at_poll(1, lambda: voted.put(poll_message(voters=2)))
    closed = FakeChat(poll_message(voters=1))
    closed_snapshot = asyncio.run(take_snapshot(closed, "bot"))
    closed.polls = 0
    closed.at_poll(1, lambda: closed.put(poll_message(voters=2, closed=True)))

    after_vote = watch(voted, voted_snapshot)
    after_closing = watch(closed, closed_snapshot)

    assert after_vote.changes == []
    assert [change["change"] for change in after_closing.changes] == ["edited"]
    assert after_closing.changes[0]["media"]["total_voters"] == 2


def quiz_message(answered: bool):
    poll = types.Poll(
        id=1,
        hash=0,
        question=types.TextWithEntities("2+2?", []),
        answers=[types.PollAnswer(types.TextWithEntities("4", []), b"0")],
        quiz=True,
    )
    voters = types.PollAnswerVoters(option=b"0", voters=1, chosen=True, correct=True)
    results = types.PollResults(
        results=[voters] if answered else None,
        total_voters=1 if answered else 0,
        solution="Because arithmetic" if answered else None,
    )
    return make_message(1, media=types.MessageMediaPoll(poll=poll, results=results))


def test_the_solution_a_quiz_shows_after_a_vote_is_not_a_change():
    chat = FakeChat(quiz_message(answered=False))
    snapshot = asyncio.run(take_snapshot(chat, "bot"))
    chat.polls = 0
    chat.at_poll(1, lambda: chat.put(quiz_message(answered=True)))

    result = watch(chat, snapshot, timeout=0.2, expect="2+2?")

    assert not result.matched
    assert result.changes == []


def test_expected_text_is_found_in_what_the_media_says():
    chat = FakeChat()
    chat.at_poll(1, lambda: chat.put(poll_message(voters=0)))

    by_question = watch(chat, Snapshot({}, 0), settle=5, expect="Lunch")
    by_option = watch(chat, Snapshot({}, 0), settle=5, expect="Soup")

    assert by_question.matched and by_option.matched


def test_quiet_chat_without_the_expected_text_ends_unmatched():
    chat = FakeChat()
    chat.at_poll(1, lambda: chat.put(make_message(1, "Unknown command")))

    result = watch(chat, Snapshot({}, 0), expect="Главное меню")

    assert not result.matched
    assert result.settled


def test_edit_and_deletion_that_updates_tell_of_are_reported():
    snapshot = snapshot_of([make_message(2, "notice"), make_message(1, "menu")])
    edited = make_message(1, "menu v2", edit_date=SENT_AT + timedelta(seconds=1))
    signals = ChatSignals()

    async def scenario():
        await signals.on_edit(told(edited))
        await signals.on_delete(SimpleNamespace(messages=[2, 999], pts=None))
        return await watch_changes(
            FakeChat(edited), "bot", snapshot, timeout=5, settle=0.05, signals=signals, poll_interval=10
        )

    result = asyncio.run(scenario())

    assert [(change["change"], change["id"]) for change in result.changes] == [("edited", 1), ("deleted", 2)]


def test_a_late_update_older_than_the_snapshot_is_not_a_reaction():
    snapshot = snapshot_of([make_message(1, "Main menu", edit_date=SENT_AT + timedelta(seconds=2))])
    signals = ChatSignals()
    older = make_message(1, "Saved", edit_date=SENT_AT + timedelta(seconds=1))

    async def scenario():
        await signals.on_edit(told(older))
        return await watch_changes(
            FakeChat(make_message(1, "Main menu", edit_date=SENT_AT + timedelta(seconds=2))),
            "bot",
            snapshot,
            timeout=0.3,
            settle=0.05,
            signals=signals,
            poll_interval=10,
            expect="Saved",
        )

    result = asyncio.run(scenario())

    assert result.changes == []
    assert not result.matched


class SlowFirstRead(FakeChat):
    def __init__(self, *messages):
        super().__init__(*messages)
        self.slow = True

    async def get_messages(self, peer, **options):
        if self.slow and options.get("ids") is None:
            self.slow = False
            await asyncio.sleep(0.3)
        return await super().get_messages(peer, **options)


def test_a_slow_poll_counts_the_quiet_time_from_when_it_returns():
    chat = SlowFirstRead(make_message(1, "Working"))
    signals = ChatSignals()
    working_event = told(make_message(1, "Working"))

    async def scenario():
        loop = asyncio.get_running_loop()
        loop.call_later(0.1, lambda: asyncio.ensure_future(signals.on_message(working_event)))
        loop.call_later(0.45, lambda: chat.put(make_message(2, "Done")))
        return await watch_changes(
            chat,
            "bot",
            Snapshot({}, 0),
            timeout=2,
            settle=0.25,
            signals=signals,
            poll_interval=0.05,
            expect="Done",
        )

    result = asyncio.run(scenario())

    assert result.matched
    assert [change["text"] for change in result.changes] == ["Working", "Done"]


def test_message_seen_by_an_event_and_then_by_a_poll_counts_once():
    from_event = make_message(5, "Welcome")
    from_history = make_message(5, "Welcome")
    from_history._sender = types.User(id=500, username="my_bot", bot=True)
    chat = FakeChat(from_history)
    signals = ChatSignals()

    async def scenario():
        await signals.on_message(told(from_event))
        return await watch_changes(
            chat, "bot", Snapshot({}, 4), timeout=5, settle=0.3, signals=signals, poll_interval=0.05
        )

    result = asyncio.run(scenario())

    assert len(result.changes) == 1
    assert result.changes[0]["sender"] == {"id": 500, "username": "my_bot", "bot": True}
    assert result.settled


def language_menu(message_id: int) -> object:
    markup = types.ReplyInlineMarkup(
        rows=[
            types.KeyboardInlineButtonRow(
                buttons=[
                    types.KeyboardInlineButton("English", types.InlineButtonTypeCallback(b"en")),
                    types.KeyboardInlineButton("📘 Main menu", types.InlineButtonTypeCallback(b"menu")),
                ]
            )
        ]
    )
    return make_message(message_id, "Choose a language", reply_markup=markup)


def test_expected_text_ignores_button_labels():
    chat = FakeChat()
    chat.at_poll(1, lambda: chat.put(language_menu(1)))

    result = watch(chat, Snapshot({}, 0), expect="Main menu")

    assert not result.matched


def test_expected_button_matches_a_label_of_a_new_or_edited_message():
    chat = FakeChat()
    chat.at_poll(1, lambda: chat.put(language_menu(1)))

    result = watch(chat, Snapshot({}, 0), settle=5, expect="language", expect_button="English")

    assert result.matched


def test_closed_signals_stop_listening_to_the_chat():
    class Recorder:
        def __init__(self):
            self.handlers = []

        def add_event_handler(self, callback, event):
            self.handlers.append(callback)

        def remove_event_handler(self, callback):
            self.handlers = [handler for handler in self.handlers if handler != callback]

    client = Recorder()
    first = ChatSignals().listen(client, "bot")
    ChatSignals().listen(client, "bot")

    first.close()

    assert client.handlers
    assert all(handler.__self__ is not first for handler in client.handlers)


def test_service_message_reaches_the_signals_as_an_update():
    subscribed = []

    class Recorder:
        def add_event_handler(self, callback, event):
            subscribed.append((callback, event))

    signals = ChatSignals().listen(Recorder(), types.InputPeerChannel(channel_id=77, access_hash=0))
    pinned = types.MessageService(
        id=5, peer_id=types.PeerChannel(77), date=SENT_AT, action=types.MessageActionPinMessage()
    )
    update = types.UpdateNewChannelMessage(message=pinned, pts=1, pts_count=1)

    receivers = [callback for callback, event in subscribed if type(event).build(update) is not None]

    assert signals.on_message in receivers


def test_wait_reads_messages_already_past_the_cursor_even_when_an_update_comes_first():
    third = make_message(815, "third")
    chat = FakeChat(make_message(812, "old"), make_message(813, "first"), make_message(814, "second"), third)
    signals = ChatSignals()

    async def scenario():
        await signals.on_message(told(third))
        return await watch_changes(
            chat,
            "bot",
            Snapshot({}, 812),
            timeout=5,
            settle=0.05,
            signals=signals,
            poll_interval=5,
            from_cursor=True,
        )

    result = asyncio.run(scenario())

    assert [change["id"] for change in result.changes] == [813, 814, 815]
    assert result.last_id == 815


def deletion_signals(peer) -> ChatSignals:
    class Recorder:
        def add_event_handler(self, callback, event):
            pass

    return ChatSignals().listen(Recorder(), peer)


def test_deletions_count_only_in_the_watched_chats_id_space():
    channel = deletion_signals(types.InputPeerChannel(channel_id=77, access_hash=0))
    private = deletion_signals(types.InputPeerUser(user_id=500, access_hash=0))
    other_channel = types.UpdateDeleteChannelMessages(channel_id=88, messages=[1], pts=0, pts_count=0)
    same_channel = types.UpdateDeleteChannelMessages(channel_id=77, messages=[2], pts=0, pts_count=0)
    common = types.UpdateDeleteMessages(messages=[3], pts=0, pts_count=0)

    for update in (other_channel, same_channel, common):
        asyncio.run(channel.on_delete(update))
        asyncio.run(private.on_delete(update))

    assert channel.drain() == ([], {2: None}, [])
    assert private.drain() == ([], {3: None}, [])


def test_bot_editing_a_message_sent_through_it_is_a_reaction():
    sent = make_message(2, "Order: pizza", out=True, via_bot_id=BOT_ID)
    edited = make_message(
        2, "Order received", out=True, via_bot_id=BOT_ID, edit_date=SENT_AT + timedelta(seconds=2)
    )

    result = watch(FakeChat(edited), snapshot_of([sent]), expect="Order received")

    assert result.matched
    assert [(change["change"], change["id"]) for change in result.changes] == [("edited", 2)]


@pytest.mark.parametrize("live", [True, False])
def test_bot_editing_the_inline_result_just_sent_is_an_edit(live):
    sent = make_message(7, "Order: pizza", out=True, via_bot_id=BOT_ID)
    edited = make_message(
        7, "Order received", out=True, via_bot_id=BOT_ID, edit_date=SENT_AT + timedelta(seconds=2)
    )
    menu = make_message(5, "menu")
    signals = ChatSignals()
    signals.track_own(serialize_message(sent))

    async def scenario():
        if live:
            await signals.on_edit(told(edited))
        return await watch_changes(
            FakeChat(menu, edited), "bot", snapshot_of([menu]), signals=signals, **FAST
        )

    result = asyncio.run(scenario())

    assert [(change["change"], change["id"], change["text"]) for change in result.changes] == [
        ("edited", 7, "Order received")
    ]


def test_message_a_bot_posts_in_the_accounts_name_is_new():
    chat = FakeChat(make_message(1, "Open the app"))
    snapshot = asyncio.run(take_snapshot(chat, "bot"))
    chat.at_poll(2, lambda: chat.put(make_message(2, "Order #1", out=True, via_bot_id=BOT_ID)))

    result = watch(chat, snapshot)

    assert [(change["change"], change["id"], change["text"]) for change in result.changes] == [
        ("new", 2, "Order #1")
    ]


def reactions(*counted, chosen: str | None = None) -> types.MessageReactions:
    return types.MessageReactions(
        results=[
            types.ReactionCount(
                types.ReactionEmoji(emoji), count, chosen_order=0 if emoji == chosen else None
            )
            for emoji, count in counted
        ]
    )


def test_reaction_of_another_participant_to_the_sent_message_is_a_change():
    sent = make_message(2, "/start", out=True)
    liked = make_message(
        2, "/start", out=True, edit_date=SENT_AT, edit_hide=True, reactions=reactions(("👍", 1))
    )

    result = watch(FakeChat(liked), snapshot_of([sent]), expect="👍")

    assert result.matched
    assert [(change["change"], change["id"]) for change in result.changes] == [("reaction", 2)]
    assert result.changes[0]["reactions"] == [{"emoji": "👍", "count": 1}]


@pytest.mark.parametrize(
    ("before", "after", "expect", "matched"),
    [
        ([("👀", 1)], [("👀", 1), ("👍", 1)], "👀", False),
        ([("👀", 1)], [("👀", 1), ("👍", 1)], "👍", True),
        ([("👀", 1)], [("👀", 2)], "👀", True),
        ([("👀", 2), ("👍", 1)], [("👀", 1), ("👍", 1)], "👀", False),
        ([("👀", 1)], [], "👀", False),
    ],
)
def test_expected_emoji_matches_only_a_reaction_put_during_the_watch(before, after, expect, matched):
    seen = make_message(2, "/start", out=True, reactions=reactions(*before))
    now = make_message(2, "/start", out=True, edit_date=SENT_AT, edit_hide=True, reactions=reactions(*after))

    result = watch(FakeChat(now), snapshot_of([seen]), timeout=0.2, expect=expect)

    assert result.matched is matched
    assert [(change["change"], change["id"]) for change in result.changes] == [("reaction", 2)]
    assert result.changes[0].get("reactions", []) == [
        {"emoji": emoji, "count": count} for emoji, count in after
    ]


def reactions_to_an_unseen_message(*states: types.MessageReactions, **expected):
    signals = ChatSignals()

    async def scenario():
        chat = FakeChat(make_message(50, "latest"))
        watching = asyncio.ensure_future(
            watch_changes(
                chat,
                "bot",
                snapshot_of([make_message(50, "latest")]),
                timeout=0.3,
                settle=0.05,
                signals=signals,
                poll_interval=10,
                read_spacing=0,
                **expected,
            )
        )
        for state in states:
            old = make_message(3, "Old menu", edit_date=SENT_AT, edit_hide=True, reactions=state)
            chat.put(old)
            await signals.on_edit(told(old))
            await asyncio.sleep(0.05)
        return await watching

    return asyncio.run(scenario())


@pytest.mark.parametrize("now", [reactions(("👀", 1), ("👍", 1)), reactions()])
@pytest.mark.parametrize("expected", [{"expect": "👀"}, {"expect": "Old menu"}, {}])
def test_reaction_to_a_message_older_than_the_snapshot_is_not_a_change(now, expected):
    result = reactions_to_an_unseen_message(now, **expected)

    assert not result.matched
    assert result.changes == []


def test_second_reaction_to_a_message_older_than_the_snapshot_is_compared_with_the_first():
    first, second = reactions(("👀", 1)), reactions(("👀", 1), ("👍", 1))

    already_there = reactions_to_an_unseen_message(first, second, expect="👀")
    put_now = reactions_to_an_unseen_message(first, second, expect="👍")

    assert not already_there.matched
    assert put_now.matched
    assert [(change["change"], change["id"]) for change in put_now.changes] == [("reaction", 3)]


def reaction_update(message_id: int, *counted, channel_id: int | None = None) -> SimpleNamespace:
    peer = types.PeerUser(BOT_ID) if channel_id is None else types.PeerChannel(channel_id)
    return SimpleNamespace(peer=peer, msg_id=message_id, reactions=reactions(*counted))


def test_reaction_put_between_the_snapshot_and_the_action_is_not_a_reaction_to_it():
    sent = make_message(2, "/start", out=True)
    chat = FakeChat(make_message(2, "/start", out=True, reactions=reactions(("👀", 1))))
    signals = ChatSignals()

    async def scenario():
        await signals.on_reactions(reaction_update(2, ("👀", 1)))
        signals.act_begins()
        return await watch_changes(
            chat, "bot", snapshot_of([sent]), signals=signals, expect="👀", **(FAST | {"timeout": 0.2})
        )

    result = asyncio.run(scenario())

    assert not result.matched
    assert result.changes == []


def test_deletion_after_the_action_counts_for_a_message_someone_reacted_to_before_it():
    signals = ChatSignals()

    async def scenario():
        await signals.on_reactions(reaction_update(2, ("👀", 1)))
        signals.act_begins()
        await signals.on_delete(types.UpdateDeleteMessages(messages=[2], pts=9, pts_count=1))
        return await watch_changes(
            FakeChat(),
            "bot",
            snapshot_of([make_message(2, "Menu")], standing=Standing(8)),
            signals=signals,
            **(FAST | {"timeout": 0.2}),
        )

    result = asyncio.run(scenario())

    assert result.changes == [{"change": "deleted", "id": 2}]


def test_text_the_account_sent_from_another_device_while_a_wait_read_on_does_not_match():
    sent_elsewhere = make_message(12, "Menu", out=True)
    chat = FakeChat(make_message(11, "Hello"), sent_elsewhere)
    signals = ChatSignals()

    async def scenario():
        await signals.on_message(told(sent_elsewhere, out=True))
        return await watch_changes(
            chat,
            "bot",
            Snapshot({}, 10),
            signals=signals,
            expect="Menu",
            from_cursor=True,
            **(FAST | {"timeout": 0.3}),
        )

    result = asyncio.run(scenario())

    assert not result.matched
    assert [change["id"] for change in result.changes] == [11]


def test_reaction_told_of_after_the_action_to_a_message_that_changed_before_it_is_not_weighed():
    liked_twice = make_message(2, "Post", reactions=reactions(("👍", 2)))
    signals = ChatSignals()

    async def scenario():
        await signals.on_reactions(reaction_update(2, ("👍", 1)))
        signals.act_begins()
        await signals.on_reactions(reaction_update(2, ("👍", 2)))
        return await watch_changes(
            FakeChat(liked_twice),
            "bot",
            snapshot_of([make_message(2, "Post", reactions=reactions(("👍", 1)))]),
            signals=signals,
            expect="👍",
            **(FAST | {"timeout": 0.2}),
        )

    result = asyncio.run(scenario())

    assert not result.matched
    assert result.changes == []


def test_reaction_put_and_taken_off_between_two_reads_of_the_chat_is_still_seen():
    sent = make_message(2, "/start", out=True)
    signals = ChatSignals()

    async def scenario():
        await signals.on_reactions(reaction_update(2, ("👀", 1)))
        await signals.on_reactions(reaction_update(2))
        return await watch_changes(
            FakeChat(sent), "bot", snapshot_of([sent]), signals=signals, expect="👀", **FAST
        )

    result = asyncio.run(scenario())

    assert result.matched
    assert [(change["change"], change["id"]) for change in result.changes] == [("reaction", 2)]
    assert "reactions" not in result.changes[0]


def test_reaction_update_that_leaves_out_the_accounts_own_choice_does_not_make_it_someone_elses():
    liked = make_message(2, "Post", reactions=reactions(("👍", 1), chosen="👍"))
    signals = ChatSignals()
    for_everyone = reaction_update(2, ("👍", 1), ("❤", 1))
    for_everyone.reactions.min = True
    loved_too = make_message(2, "Post", reactions=reactions(("👍", 1), ("❤", 1), chosen="👍"))

    async def scenario():
        await signals.on_reactions(for_everyone)
        return await watch_changes(
            FakeChat(loved_too), "bot", snapshot_of([liked]), signals=signals, expect="👍", **FAST
        )

    result = asyncio.run(scenario())

    assert not result.matched
    assert result.changes[0]["reactions"] == [
        {"emoji": "👍", "count": 1, "chosen": True},
        {"emoji": "❤", "count": 1},
    ]


def test_reaction_put_on_a_message_just_before_its_deletion_is_still_seen():
    sent = make_message(2, "/start", out=True)
    signals = ChatSignals()

    async def scenario():
        await signals.on_reactions(reaction_update(2, ("👀", 1)))
        await signals.on_delete(types.UpdateDeleteMessages(messages=[2], pts=1, pts_count=1))
        return await watch_changes(
            FakeChat(), "bot", snapshot_of([sent]), signals=signals, expect="👀", **FAST
        )

    result = asyncio.run(scenario())

    assert result.matched
    assert result.changes == [{"change": "deleted", "id": 2}]


def after_a_reaction(before, reacted) -> Snapshot:
    return with_own_reactions_as_in(snapshot_of([before]), serialize_message(reacted))


def test_own_reaction_the_action_left_is_not_someone_elses_in_an_update_without_it():
    liked = make_message(2, "Post", reactions=reactions(("👍", 1), chosen="👍"))
    signals = ChatSignals()
    for_everyone = reaction_update(2, ("👍", 1))
    for_everyone.reactions.min = True

    async def scenario():
        await signals.on_reactions(for_everyone)
        return await watch_changes(
            FakeChat(liked), "bot", after_a_reaction(make_message(2, "Post"), liked), signals=signals, **FAST
        )

    result = asyncio.run(scenario())

    assert result.changes == []


@pytest.mark.parametrize(
    ("before", "reacted"),
    [
        (None, reactions(("👍", 1), chosen="👍")),
        (reactions(("👎", 1), ("👍", 1), chosen="👎"), reactions(("👍", 2), chosen="👍")),
        (reactions(("👍", 2), chosen="👍"), reactions(("👍", 1))),
    ],
)
def test_putting_replacing_or_taking_off_the_accounts_own_reaction_is_not_a_change(before, reacted):
    left = make_message(2, "Post", reactions=reacted)

    result = watch(FakeChat(left), after_a_reaction(make_message(2, "Post", reactions=before), left))

    assert result.changes == []


def test_bot_edit_that_the_read_after_the_reaction_already_held_is_a_change():
    thanked = make_message(
        2, "Thanks", edit_date=SENT_AT + timedelta(seconds=1), reactions=reactions(("👍", 1), chosen="👍")
    )
    signals = ChatSignals()

    async def scenario():
        await signals.on_edit(told(thanked, pts=1))
        return await watch_changes(
            FakeChat(thanked),
            "bot",
            after_a_reaction(make_message(2, "Post"), thanked),
            signals=signals,
            expect="Thanks",
            **FAST,
        )

    result = asyncio.run(scenario())

    assert result.matched
    assert [(change["change"], change["text"]) for change in result.changes] == [("edited", "Thanks")]


def test_reaction_of_another_participant_that_the_read_after_the_reaction_already_held_is_a_change():
    both = make_message(2, "Post", reactions=reactions(("👍", 1), ("🔥", 1), chosen="👍"))

    result = watch(FakeChat(both), after_a_reaction(make_message(2, "Post"), both))

    assert [change["change"] for change in result.changes] == ["reaction"]


def test_update_during_a_slow_first_history_read_counts_once_the_closing_look_reads_the_chat():
    done = make_message(5, "Done")
    chat = SlowHistoryChat(done)
    signals = ChatSignals()

    async def scenario():
        loop = asyncio.get_running_loop()
        loop.call_later(0.05, lambda: asyncio.ensure_future(signals.on_message(told(done))))
        return await watch_changes(
            chat,
            "bot",
            Snapshot({}, 4),
            timeout=0.1,
            settle=0.05,
            expect="Done",
            signals=signals,
            from_cursor=True,
        )

    result = asyncio.run(scenario())

    assert result.matched
    assert (result.last_id, result.read_to_the_end) == (5, True)


def test_quiet_chat_is_read_once_more_and_a_reply_no_update_told_of_keeps_the_watch_going():
    chat = FakeChat(make_message(1, "Working"))
    chat.at_poll(1, lambda: chat.put(make_message(2, "Done")))
    signals = ChatSignals()

    async def scenario():
        await signals.on_message(told(make_message(1, "Working")))
        return await watch_changes(
            chat, "bot", Snapshot({}, 0), timeout=5, settle=0.05, signals=signals, poll_interval=10
        )

    result = asyncio.run(scenario())

    assert result.settled
    assert [change["text"] for change in result.changes] == ["Working", "Done"]


def test_quiet_chat_is_not_settled_while_a_full_page_of_it_leaves_more_to_read(monkeypatch):
    monkeypatch.setattr(watch_module, "NEW_MESSAGES_LIMIT", 2)
    forwards = [make_message(message_id, "forwarded", out=True) for message_id in (1, 2)]
    chat = FakeChat(*forwards, make_message(3, "Got them"))
    signals = ChatSignals()
    signals.react()

    result = asyncio.run(
        watch_changes(chat, "bot", Snapshot({}, 0), timeout=2, settle=0.05, signals=signals, poll_interval=10)
    )

    assert result.settled
    assert [change["text"] for change in result.changes] == ["Got them"]


class HistoryThatStalls(FakeChat):
    def __init__(self, stalled_reads: set[int], *messages):
        super().__init__(*messages)
        self.stalled_reads = stalled_reads
        self.reads = 0

    async def get_messages(self, peer, **options):
        self.reads += 1
        if self.reads in self.stalled_reads:
            await asyncio.sleep(5)
        return await super().get_messages(peer, **options)


@pytest.mark.parametrize(
    ("stalled_reads", "settled"),
    [({2}, True), (set(range(2, 100)), False)],
)
def test_quiet_chat_is_not_reported_settled_until_the_closing_look_has_read_it(
    monkeypatch, stalled_reads, settled
):
    monkeypatch.setattr(watch_module, "CLOSING_LOOK_SECONDS", 0.05)
    chat = HistoryThatStalls(stalled_reads, make_message(1, "Working"))
    signals = ChatSignals()

    async def scenario():
        await signals.on_message(told(make_message(1, "Working")))
        return await watch_changes(
            chat, "bot", Snapshot({}, 0), timeout=0.4, settle=0.05, signals=signals, poll_interval=10
        )

    result = asyncio.run(scenario())

    assert (result.settled, result.read_to_the_end) == (settled, settled)


def test_reaction_update_of_another_chat_changes_nothing_here():
    sent = make_message(2, "/start", out=True)
    in_channel = channel_signals(77)
    in_private_chat = ChatSignals()

    async def scenario():
        await in_channel.on_reactions(reaction_update(2, ("👀", 1), channel_id=78))
        await in_channel.on_reactions(reaction_update(2, ("👀", 1)))
        await in_private_chat.on_reactions(reaction_update(2, ("👀", 1), channel_id=78))
        await in_private_chat.on_reactions(reaction_update(9, ("👀", 1)))
        return [
            await watch_changes(
                FakeChat(sent),
                "bot",
                snapshot_of([sent]),
                signals=signals,
                timeout=0.1,
                settle=0.05,
                poll_interval=10,
            )
            for signals in (in_channel, in_private_chat)
        ]

    results = asyncio.run(scenario())

    assert [result.changes for result in results] == [[], []]


def test_the_accounts_own_reaction_is_not_a_change():
    menu = make_message(1, "Menu")
    liked = make_message(
        1, "Menu", edit_date=SENT_AT, edit_hide=True, reactions=reactions(("👍", 1), chosen="👍")
    )

    result = watch(FakeChat(liked), snapshot_of([menu]), timeout=0.2, expect="Menu")

    assert not result.matched
    assert result.changes == []


def test_reaction_to_a_new_message_stays_a_new_message():
    chat = FakeChat(make_message(1, "hello"))
    snapshot = asyncio.run(take_snapshot(chat, "bot"))
    chat.at_poll(2, lambda: chat.put(make_message(2, "Vote here")))
    chat.at_poll(3, lambda: chat.put(make_message(2, "Vote here", reactions=reactions(("🔥", 2)))))

    result = watch(chat, snapshot, settle=0.2)

    assert [(change["change"], change["reactions"]) for change in result.changes] == [
        ("new", [{"emoji": "🔥", "count": 2}])
    ]


def test_expected_emoji_matches_a_reaction_that_comes_with_a_new_message_or_an_edit():
    posted = FakeChat(make_message(1, "hello"))
    posted_snapshot = asyncio.run(take_snapshot(posted, "bot"))
    posted.put(make_message(2, "Vote here", reactions=reactions(("🔥", 1))))
    loading = make_message(3, "Loading")
    done = make_message(3, "Done", edit_date=SENT_AT, reactions=reactions(("👍", 1)))
    kept = make_message(3, "Done", edit_date=SENT_AT, reactions=reactions(("👀", 1)))
    seen_with_it = make_message(3, "Loading", reactions=reactions(("👀", 1)))

    on_new = watch(posted, posted_snapshot, timeout=0.2, expect="🔥")
    on_edit = watch(FakeChat(done), snapshot_of([loading]), timeout=0.2, expect="👍")
    already_there = watch(FakeChat(kept), snapshot_of([seen_with_it]), timeout=0.2, expect="👀")

    assert on_new.matched
    assert on_edit.matched
    assert [change["change"] for change in on_edit.changes] == ["edited"]
    assert not already_there.matched


def test_reaction_update_is_a_change():
    sent = make_message(2, "/start", out=True)
    chat = FakeChat(make_message(2, "/start", out=True, reactions=reactions(("👀", 1))))
    signals = ChatSignals()

    async def scenario():
        await signals.on_reactions(reaction_update(2, ("👀", 1)))
        return await watch_changes(
            chat, "bot", snapshot_of([sent]), timeout=5, settle=0.05, signals=signals, poll_interval=10
        )

    result = asyncio.run(scenario())

    assert [(change["change"], change["reactions"]) for change in result.changes] == [
        ("reaction", [{"emoji": "👀", "count": 1}])
    ]


def test_the_accounts_own_edit_of_its_post_is_not_a_reaction():
    edited = make_message(5, "Final", out=True, post=True, edit_date=SENT_AT)
    signals = ChatSignals()
    signals.track_own(serialize_message(edited))

    result = watch(
        FakeChat(edited),
        snapshot_of([make_message(5, "Draft", out=True, post=True)]),
        timeout=0.2,
        signals=signals,
    )

    assert result.changes == []


def test_own_message_edited_elsewhere_is_not_a_reaction():
    chat = FakeChat(make_message(2, "edited elsewhere", out=True, edit_date=SENT_AT), make_message(1, "bot"))
    snapshot = snapshot_of([make_message(2, "hi", out=True), make_message(1, "bot")])

    result = watch(chat, snapshot, timeout=0.2)

    assert result.changes == []


def test_bot_deleting_your_earlier_message_is_a_reaction():
    chat = FakeChat(make_message(1, "bot"))
    snapshot = snapshot_of([make_message(2, "/spam", out=True), make_message(1, "bot")])

    result = watch(chat, snapshot)

    assert result.changes == [{"change": "deleted", "id": 2}]


def test_deletion_of_the_sent_message_is_reported_from_its_event():
    signals = ChatSignals()

    async def scenario():
        signals.track_own(serialize_message(make_message(5, "/admin", out=True)))
        await signals.on_delete(types.UpdateDeleteMessages(messages=[5], pts=0, pts_count=0))
        return await watch_changes(
            FakeChat(), "bot", Snapshot({}, 4), timeout=5, settle=0.05, signals=signals, poll_interval=10
        )

    result = asyncio.run(scenario())

    assert result.changes == [{"change": "deleted", "id": 5}]


def test_reply_deleted_during_the_watch_is_reported_by_the_fallback_poll():
    chat = FakeChat(make_message(1, "menu"))
    snapshot = asyncio.run(take_snapshot(chat, "bot"))
    chat.polls = 0
    chat.at_poll(1, lambda: chat.put(make_message(2, "temporary")))
    chat.at_poll(2, lambda: chat.messages.pop(2))

    result = watch(chat, snapshot, settle=0.1)

    assert result.changes[-1] == {"change": "deleted", "id": 2}


def test_typing_belongs_to_its_sender():
    signals = ChatSignals()
    asyncio.run(signals.on_typing(typing(sender_id=BOT_ID)))

    from_someone_else = make_message(9, "hi", from_id=types.PeerUser(600))
    asyncio.run(signals.on_message(told(from_someone_else)))
    asyncio.run(signals.on_typing(typing(cancel=True, sender_id=600)))
    assert signals.typing_until > 0

    asyncio.run(signals.on_message(told(make_message(10, "done"))))
    assert signals.typing_until == 0


class SlowHistoryChat(FakeChat):
    async def get_messages(self, peer, *, ids=None, min_id=None, limit=None, reverse=False):
        if ids is None:
            await asyncio.sleep(0.3)
        return await super().get_messages(peer, ids=ids, min_id=min_id, limit=limit, reverse=reverse)


def test_history_read_that_outlasts_the_timeout_and_the_closing_look_is_cut(monkeypatch):
    monkeypatch.setattr(watch_module, "CLOSING_LOOK_SECONDS", 0.05)
    started = time.monotonic()

    result = asyncio.run(watch_changes(SlowHistoryChat(), "bot", Snapshot({}, 4), timeout=0.1, settle=0.05))

    assert time.monotonic() - started < 0.25
    assert (result.changes, result.settled, result.read_to_the_end) == ([], False, False)


def test_update_during_a_first_history_read_that_never_ends_waits_for_a_call_that_reads_it(monkeypatch):
    monkeypatch.setattr(watch_module, "CLOSING_LOOK_SECONDS", 0.05)
    chat = SlowHistoryChat()
    signals = ChatSignals()

    async def scenario():
        async def late_update():
            await asyncio.sleep(0.05)
            await signals.on_message(told(make_message(5, "Done")))

        task = asyncio.create_task(late_update())
        result = await watch_changes(
            chat,
            "bot",
            Snapshot({}, 4),
            timeout=0.1,
            settle=0.05,
            expect="Done",
            signals=signals,
            from_cursor=True,
        )
        await task
        return result

    result = asyncio.run(scenario())

    assert not result.matched
    assert (result.changes, result.last_id, result.read_to_the_end) == ([], 4, False)


class Subscriptions:
    def add_event_handler(self, callback, event):
        pass

    def remove_event_handler(self, callback):
        pass


def channel_signals(channel_id: int = 77) -> ChatSignals:
    return ChatSignals().listen(Subscriptions(), types.InputPeerChannel(channel_id=channel_id, access_hash=0))


def channel_deletion(channel_id: int, *message_ids: int):
    return types.UpdateDeleteChannelMessages(
        channel_id=channel_id, messages=list(message_ids), pts=1, pts_count=1
    )


@pytest.mark.parametrize("from_cursor", [True, False])
def test_live_changes_to_earlier_messages_count_for_wait_as_they_do_for_send(from_cursor):
    async def watch_older_changes():
        signals = channel_signals()
        done = make_message(811, "Done", edit_date=SENT_AT)
        await signals.on_edit(told(done))
        await signals.on_delete(channel_deletion(77, 810))
        return await watch_changes(
            FakeChat(done),
            "bot",
            Snapshot({}, 812),
            timeout=0.3,
            settle=0.05,
            expect="Done",
            signals=signals,
            poll_interval=10,
            from_cursor=from_cursor,
        )

    result = asyncio.run(watch_older_changes())

    assert result.matched
    assert [(change["change"], change["id"]) for change in result.changes] == [
        ("deleted", 810),
        ("edited", 811),
    ]


def test_wait_reports_an_earlier_message_that_changed_since_it_was_last_seen():
    seen = serialize_message(make_message(812, "Processing"))
    chat = FakeChat(make_message(812, "Done", edit_date=SENT_AT + timedelta(seconds=3)))

    result = watch(chat, Snapshot({812: seen}, 812), expect="Done", from_cursor=True)

    assert result.matched
    assert [(change["change"], change["id"], change["text"]) for change in result.changes] == [
        ("edited", 812, "Done")
    ]


def test_expectation_sees_a_text_that_a_quick_edit_replaced():
    signals = ChatSignals()

    async def scenario():
        await signals.on_message(told(make_message(5, "Saved")))
        menu = make_message(5, "Main menu", edit_date=SENT_AT)
        await signals.on_edit(told(menu))
        return await watch_changes(
            FakeChat(menu),
            "bot",
            Snapshot({}, 4),
            timeout=5,
            settle=0.05,
            expect="Saved",
            signals=signals,
            poll_interval=10,
        )

    result = asyncio.run(scenario())

    assert result.matched
    assert [change["text"] for change in result.changes] == ["Main menu"]


def test_channel_deletion_of_a_message_older_than_the_snapshot_is_a_reaction():
    signals = channel_signals(77)
    snapshot = snapshot_of([make_message(50, "latest")])

    async def scenario():
        await signals.on_delete(channel_deletion(77, 20))
        await signals.on_delete(channel_deletion(78, 21))
        return await watch_changes(
            FakeChat(make_message(50, "latest")),
            "bot",
            snapshot,
            timeout=5,
            settle=0.05,
            signals=signals,
            poll_interval=10,
        )

    result = asyncio.run(scenario())

    assert result.changes == [{"change": "deleted", "id": 20}]


def backlog(count: int, out: bool = False) -> FakeChat:
    return FakeChat(
        *(make_message(message_id, f"m{message_id}", out=out) for message_id in range(1, count + 1))
    )


def test_wait_catches_up_on_a_long_backlog_page_by_page():
    chat = backlog(251)
    signals = ChatSignals()

    async def scenario():
        await signals.on_message(told(make_message(251, "m251")))
        return await watch_changes(
            chat,
            "bot",
            Snapshot({}, 0),
            timeout=5,
            settle=0.05,
            signals=signals,
            poll_interval=5,
            from_cursor=True,
        )

    result = asyncio.run(scenario())

    assert [change["id"] for change in result.changes] == list(range(1, 252))
    assert result.last_id == 251


def test_wait_cut_short_mid_backlog_returns_a_cursor_that_skips_nothing():
    chat = backlog(251)
    signals = ChatSignals()

    async def scenario():
        await signals.on_message(told(make_message(251, "m251")))
        return await watch_changes(
            chat,
            "bot",
            Snapshot({}, 0),
            timeout=0,
            settle=0.05,
            signals=signals,
            poll_interval=5,
            from_cursor=True,
        )

    result = asyncio.run(scenario())

    assert [change["id"] for change in result.changes] == list(range(1, 101))
    assert result.last_id == 100


def test_catch_up_reads_each_page_once_and_refreshes_in_rotating_batches():
    chat = backlog(251)

    result = asyncio.run(
        watch_changes(
            chat, "bot", Snapshot({}, 0), timeout=0.3, settle=0.1, poll_interval=0.01, from_cursor=True
        )
    )

    assert len(result.changes) == 251
    assert all(len(ids) <= 100 for ids in chat.id_requests)
    assert set().union(*chat.id_requests) == set(range(1, 252))


def watch_backlog_with_live_updates(expect: str | None):
    chat = backlog(149)
    chat.put(make_message(150, "Menu", edit_date=SENT_AT))
    signals = ChatSignals()

    async def scenario():
        await signals.on_message(told(make_message(150, "Done")))
        await signals.on_edit(told(make_message(150, "Menu", edit_date=SENT_AT)))
        await signals.on_message(told(make_message(151, "temporary")))
        await signals.on_delete(SimpleNamespace(messages=[151], pts=None))
        return await watch_changes(
            chat,
            "bot",
            Snapshot({}, 0),
            timeout=5,
            settle=0.05,
            expect=expect,
            signals=signals,
            poll_interval=5,
            from_cursor=True,
        )

    return asyncio.run(scenario())


def test_updates_past_the_page_being_read_wait_until_the_catch_up_reaches_them():
    expected = watch_backlog_with_live_updates(expect="Done")
    settled = watch_backlog_with_live_updates(expect=None)

    assert expected.matched
    assert [(change["change"], change["id"], change.get("text")) for change in settled.changes[-2:]] == [
        ("new", 150, "Menu"),
        ("deleted", 151, None),
    ]


def test_wait_cut_short_moves_its_cursor_past_pages_of_own_messages():
    chat = backlog(250, out=True)

    result = asyncio.run(
        watch_changes(chat, "bot", Snapshot({}, 0), timeout=0, settle=0.05, poll_interval=5, from_cursor=True)
    )

    assert result.changes == []
    assert result.last_id == 100


def test_a_page_ahead_of_a_deferred_update_keeps_its_newer_text():
    chat = backlog(149)
    chat.put(make_message(150, "Done", edit_date=SENT_AT + timedelta(seconds=5)))

    async def scenario(expect: str | None):
        signals = ChatSignals()
        await signals.on_message(told(make_message(150, "Working")))
        return await watch_changes(
            chat,
            "bot",
            Snapshot({}, 0),
            timeout=5,
            settle=0.05,
            expect=expect,
            signals=signals,
            poll_interval=5,
            from_cursor=True,
        )

    settled = asyncio.run(scenario(expect=None))
    working = asyncio.run(scenario(expect="Working"))

    assert settled.changes[-1]["text"] == "Done"
    assert working.matched


def test_bot_editing_the_accounts_post_in_a_channel_is_a_reaction():
    post = make_message(5, "Draft", out=True, post=True)
    snapshot = snapshot_of([post])
    chat = FakeChat(make_message(5, "Draft ✅ approved", out=True, post=True, edit_date=SENT_AT))

    result = watch(chat, snapshot, timeout=0.3, expect="approved")

    assert result.matched
    assert [(change["change"], change["id"]) for change in result.changes] == [("edited", 5)]


def test_two_edits_of_a_channel_post_within_one_second_both_count():
    post = make_message(5, "Draft", out=True, post=True)
    signals = ChatSignals()

    async def scenario():
        await signals.on_edit(told(make_message(5, "Working", out=True, post=True, edit_date=SENT_AT)))
        await signals.on_edit(told(make_message(5, "Published", out=True, post=True, edit_date=SENT_AT)))
        published = FakeChat(make_message(5, "Published", out=True, post=True, edit_date=SENT_AT))
        return await watch_changes(
            published, "bot", snapshot_of([post]), timeout=5, settle=0.05, signals=signals, poll_interval=10
        )

    result = asyncio.run(scenario())

    assert [change["text"] for change in result.changes] == ["Published"]


def test_live_edit_of_a_channel_post_older_than_the_snapshot_is_a_reaction():
    signals = ChatSignals()

    async def scenario():
        status = make_message(3, "Status: up", out=True, post=True, edit_date=SENT_AT)
        await signals.on_edit(told(status))
        return await watch_changes(
            FakeChat(status, make_message(50, "latest")),
            "bot",
            snapshot_of([make_message(50, "latest")]),
            timeout=5,
            settle=0.05,
            signals=signals,
            poll_interval=10,
        )

    result = asyncio.run(scenario())

    assert [(change["change"], change["id"], change["text"]) for change in result.changes] == [
        ("edited", 3, "Status: up")
    ]


def test_own_post_read_from_history_with_an_old_edit_is_not_a_reaction():
    chat = FakeChat(
        make_message(50, "latest"),
        make_message(51, "posted and fixed earlier", out=True, post=True, edit_date=SENT_AT),
    )

    result = watch(chat, snapshot_of([make_message(50, "latest")]), timeout=0.2)

    assert result.changes == []


def test_history_says_what_a_message_holds_when_an_update_from_the_same_second_differs():
    loading = make_message(2, "Loading")
    working = make_message(2, "Working", edit_date=SENT_AT + timedelta(seconds=5))
    done = make_message(2, "Done", edit_date=SENT_AT + timedelta(seconds=5))
    chat = FakeChat(make_message(1, "/report", out=True), done)
    signals = ChatSignals()

    async def scenario():
        await signals.on_edit(told(working))
        return await watch_changes(
            chat,
            "bot",
            Snapshot({2: serialize_message(loading)}, 2),
            signals=signals,
            expect="Done",
            from_cursor=True,
            **FAST,
        )

    result = asyncio.run(scenario())

    assert result.matched
    assert [(change["change"], change["text"]) for change in result.changes] == [("edited", "Done")]


def test_late_update_of_the_version_the_wait_started_from_matches_no_expectation():
    saved = make_message(1, "Saved", edit_date=SENT_AT)
    signals = ChatSignals()
    chat = FakeChat(make_message(1, "Main menu", edit_date=SENT_AT + timedelta(seconds=5)))

    async def scenario():
        await signals.on_edit(told(saved))
        return await watch_changes(
            chat,
            "bot",
            Snapshot({1: serialize_message(saved)}, 1),
            signals=signals,
            expect="Saved",
            from_cursor=True,
            **(FAST | {"timeout": 0.2}),
        )

    result = asyncio.run(scenario())

    assert not result.matched
    assert [(change["change"], change["text"]) for change in result.changes] == [("edited", "Main menu")]


def heard_before_the_action(edits: list = (), arrived: list = (), deleted: list = ()) -> ChatSignals:
    signals = ChatSignals()

    async def told_before_the_action():
        for message in arrived:
            await signals.on_message(told(message, pts=1))
        for number, message in enumerate(edits, start=1):
            await signals.on_edit(told(message, pts=number))
        await signals.on_delete(SimpleNamespace(messages=list(deleted), pts=None))

    asyncio.run(told_before_the_action())
    signals.act_begins()
    return signals


def test_what_updates_tell_of_before_an_action_is_not_its_reaction_whatever_the_snapshot_held():
    snapshot = snapshot_of([make_message(2, "two"), make_message(1, "one")])
    reply = make_message(3, "late reply")
    edited = make_message(1, "one, edited", edit_date=SENT_AT + timedelta(seconds=1))
    signals = heard_before_the_action(edits=[edited], arrived=[reply], deleted=[2])

    result = watch(FakeChat(edited, reply), snapshot, signals=signals, timeout=0.3, expect="late reply")

    assert (result.matched, result.changes) == (False, [])


def test_message_that_changed_before_the_action_is_reported_when_it_changes_after_it():
    snapshot = snapshot_of([make_message(1, "one")])
    before = make_message(1, "one, edited", edit_date=SENT_AT + timedelta(seconds=1))
    after = make_message(1, "one, edited again", edit_date=SENT_AT + timedelta(seconds=2))
    signals = heard_before_the_action(edits=[before])
    asyncio.run(signals.on_edit(told(after, pts=5)))

    result = watch(FakeChat(after), snapshot, signals=signals, timeout=0.3)

    assert [(change["change"], change["text"]) for change in result.changes] == [
        ("edited", "one, edited again")
    ]


@pytest.mark.parametrize(("told_at", "reported"), [(7, []), (8, [("new", "late reply")])])
def test_message_telegram_counted_before_the_action_is_not_its_reaction_though_told_of_after_it(
    told_at, reported
):
    reply = make_message(3, "late reply")
    snapshot = replace(snapshot_of([make_message(2, "two")]), standing=Standing(7))
    signals = ChatSignals()
    asyncio.run(signals.on_message(told(reply, pts=told_at)))

    result = watch(FakeChat(make_message(2, "two"), reply), snapshot, signals=signals, timeout=0.3)

    assert [(change["change"], change["text"]) for change in result.changes] == reported


@pytest.mark.parametrize("told_of", [True, False])
def test_message_with_an_id_below_the_one_the_account_sent_came_before_it_and_is_not_its_reaction(told_of):
    before, sent, after = (
        make_message(11, "late reply"),
        make_message(12, "/start", out=True),
        make_message(13, "Menu"),
    )
    snapshot = replace(snapshot_of([make_message(10, "Hello")]), standing=Standing(7))
    signals = ChatSignals()
    signals.track_own(serialize_message(sent))

    async def scenario():
        if told_of:
            await signals.on_message(told(before, pts=8))
        await signals.on_message(told(after, pts=10))
        chat = FakeChat(make_message(10, "Hello"), before, sent, after)
        return await watch_changes(chat, "bot", snapshot, signals=signals, expect="late reply", **FAST)

    result = asyncio.run(scenario())

    assert not result.matched
    assert [(change["change"], change["id"]) for change in result.changes] == [("new", 13)]


A_USER = types.InputPeerUser(user_id=BOT_ID, access_hash=0)
A_CHANNEL = types.InputPeerChannel(channel_id=77, access_hash=0)


@pytest.mark.parametrize(
    ("peer", "telegram_says", "told_at", "counts"),
    [
        (A_USER, {"pts": 7}, 8, True),
        (A_USER, {"pts": 7}, 7, False),
        (A_CHANNEL, {"pts": 9000, "channel_pts": 5}, 6, True),
        (A_CHANNEL, {"pts": 9000, "channel_pts": 5}, 5, False),
        (A_USER, {"pts": 7, "without_dialog": True}, 8, True),
        (A_CHANNEL, {"pts": 9000, "without_dialog": True}, 6, False),
    ],
)
def test_text_shown_and_taken_back_in_the_second_of_the_snapshot_counts_when_numbered_after_it(
    peer, telegram_says, told_at, counts
):
    chat = FakeChat(make_message(1, "Menu", edit_date=SENT_AT))
    vars(chat).update(telegram_says)
    signals = ChatSignals()

    async def scenario():
        snapshot = replace(await take_snapshot(chat, peer), standing=await standing_of(chat, peer))
        await signals.on_edit(told(make_message(1, "Saved", edit_date=SENT_AT), pts=told_at))
        return await watch_changes(
            chat, peer, snapshot, signals=signals, expect="Saved", **(FAST | {"timeout": 0.3})
        )

    result = asyncio.run(scenario())

    assert result.matched is counts
    assert [change["text"] for change in result.changes] == (["Saved"] if counts else [])


@pytest.mark.parametrize(("told_at", "reported"), [(5, []), (6, [{"change": "deleted", "id": 2}])])
def test_channel_deletion_told_of_late_counts_only_when_numbered_after_the_snapshot(told_at, reported):
    snapshot = replace(snapshot_of([make_message(1, "kept")]), standing=Standing(5))
    signals = channel_signals(77)

    async def scenario():
        await signals.on_delete(types.UpdateDeleteChannelMessages(77, [2], told_at, 1))
        return await watch_changes(
            FakeChat(make_message(1, "kept")),
            A_CHANNEL,
            snapshot,
            signals=signals,
            **(FAST | {"timeout": 0.2}),
        )

    result = asyncio.run(scenario())

    assert result.changes == reported


def test_reply_telethon_recovered_without_a_count_is_seen_though_the_bot_edited_it_away_since():
    snapshot = replace(snapshot_of([make_message(1, "/start", out=True)]), standing=Standing(7))
    edited_since = FakeChat(make_message(2, "Menu", edit_date=SENT_AT))
    signals = ChatSignals()

    async def scenario():
        await signals.on_message(told(make_message(2, "Done"), pts=0))
        return await watch_changes(edited_since, "bot", snapshot, signals=signals, expect="Done", **FAST)

    result = asyncio.run(scenario())

    assert result.matched


def edited_to(text: str, second: int):
    return make_message(10, text, edit_date=SENT_AT + timedelta(seconds=second))


@pytest.mark.parametrize(
    ("counted", "seconds"),
    [(True, (1, 2)), (True, (1, 1)), (False, (1, 2))],
)
def test_text_a_bot_edits_away_and_puts_back_at_once_is_an_edit_to_that_text(counted, seconds):
    loading, ready = edited_to("Loading", seconds[0]), edited_to("Ready", seconds[1])
    standing = Standing(7) if counted else Standing()
    signals = ChatSignals()

    async def scenario():
        await signals.on_edit(told(loading, pts=8 if counted else None))
        await signals.on_edit(told(ready, pts=9 if counted else None))
        there = snapshot_of([edited_to("Ready", 0)], standing=standing)
        return await watch_changes(FakeChat(ready), "bot", there, signals=signals, expect="Ready", **FAST)

    result = asyncio.run(scenario())

    assert result.matched
    assert [(change["change"], change["text"]) for change in result.changes] == [("edited", "Ready")]


class NeverRead(FakeChat):
    async def get_messages(self, peer, **options):
        await asyncio.sleep(5)


@pytest.mark.parametrize("seconds", [(1, 2, 3), (1, 1, 1)])
def test_last_of_the_edits_updates_told_of_is_the_change_though_the_chat_cannot_be_read(monkeypatch, seconds):
    monkeypatch.setattr(watch_module, "CLOSING_LOOK_SECONDS", 0.05)
    signals = ChatSignals()

    async def scenario():
        for pts, (text, second) in enumerate(
            zip(["Checking", "Almost done", "Done"], seconds, strict=True), start=8
        ):
            await signals.on_edit(told(edited_to(text, second), pts=pts))
        there = snapshot_of([edited_to("Working", 0)], standing=Standing(7))
        waited = {"timeout": 0.2, "settle": 0.05, "expect": "Done", "signals": signals}
        return await watch_changes(NeverRead(), "bot", there, **waited)

    result = asyncio.run(scenario())

    assert result.matched
    assert [(change["change"], change["text"]) for change in result.changes] == [("edited", "Done")]


def test_reaction_updates_that_come_one_after_another_start_a_read_no_more_often_than_the_spacing_allows():
    post = make_message(10, "Post")
    chat = FakeChat(post)
    signals = ChatSignals()

    async def stream():
        for number in range(1, 16):
            await signals.on_reactions(reaction_update(10, ("👍", number)))
            await asyncio.sleep(0.02)

    async def scenario():
        streaming = asyncio.ensure_future(stream())
        paced = {"timeout": 0.5, "settle": 5, "poll_interval": 5, "read_spacing": 0.2, "signals": signals}
        await watch_changes(chat, "bot", snapshot_of([post]), **paced)
        await streaming

    asyncio.run(scenario())

    assert 2 <= len(chat.id_requests) <= 4

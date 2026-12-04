import asyncio
import time
from collections.abc import Callable
from datetime import timedelta
from types import SimpleNamespace

from telethon.tl import types

from agentg import watch as watch_module
from agentg.serialize import serialize_message
from agentg.watch import ChatSignals, Snapshot, snapshot_of, take_snapshot, watch_changes
from tests.conftest import BOT_ID, SENT_AT, make_message

FAST = {"timeout": 1.0, "settle": 0.05, "poll_interval": 0.01}


class FakeChat:
    def __init__(self, *messages):
        self.messages = {message.id: message for message in messages}
        self.scheduled: dict[int, Callable[[], None]] = {}
        self.polls = 0
        self.id_requests: list[list[int]] = []

    def at_poll(self, number: int, change: Callable[[], None]) -> None:
        self.scheduled[number] = change

    async def get_messages(self, peer, *, ids=None, min_id=None, limit=None, reverse=False):
        if ids is not None:
            self.id_requests.append(list(ids))
            return [self.messages.get(message_id) for message_id in ids]

        self.polls += 1
        if self.polls in self.scheduled:
            self.scheduled[self.polls]()
        newer = [message for message in self.messages.values() if message.id > (min_id or 0)]
        return sorted(newer, key=lambda message: message.id, reverse=not reverse)[:limit]

    def put(self, message) -> None:
        self.messages[message.id] = message


def watch(chat: FakeChat, snapshot: Snapshot, **options):
    return asyncio.run(watch_changes(chat, "bot", snapshot, **(FAST | options)))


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


def test_snapshot_includes_an_older_clicked_message():
    chat = FakeChat(*(make_message(message_id) for message_id in range(1, 21)))
    clicked = make_message(3, "old keyboard", reply_markup=types.ReplyKeyboardHide())

    snapshot = snapshot_of(asyncio.run(chat.get_messages("bot", limit=10)), extra=[clicked])

    assert 3 in snapshot.messages
    assert snapshot.last_id == 20


def typing(cancel: bool = False, sender_id: int = BOT_ID) -> SimpleNamespace:
    return SimpleNamespace(action=object(), cancel=cancel, sender_id=sender_id)


def test_chat_update_wakes_the_watch_before_the_poll_interval():
    chat = FakeChat()
    signals = ChatSignals()

    async def bot_replies():
        await asyncio.sleep(0.05)
        await signals.on_message(SimpleNamespace(out=False, message=make_message(1, "Welcome")))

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
    asyncio.run(signals.on_message(SimpleNamespace(out=False, message=make_message(1))))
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


def test_quiet_chat_without_the_expected_text_ends_unmatched():
    chat = FakeChat()
    chat.at_poll(1, lambda: chat.put(make_message(1, "Unknown command")))

    result = watch(chat, Snapshot({}, 0), expect="Главное меню")

    assert not result.matched
    assert result.settled


class NoHistory:
    async def get_messages(self, *args, **kwargs):
        raise AssertionError("the watch read history although events covered the changes")


def test_events_alone_report_edits_and_deletions_in_this_chat():
    snapshot = snapshot_of([make_message(2, "notice"), make_message(1, "menu")])
    signals = ChatSignals()

    async def scenario():
        await signals.on_edit(SimpleNamespace(message=make_message(1, "menu v2", edit_date=SENT_AT)))
        await signals.on_delete(SimpleNamespace(messages=[2, 999]))
        return await watch_changes(
            NoHistory(), "bot", snapshot, timeout=5, settle=0.05, signals=signals, poll_interval=10
        )

    result = asyncio.run(scenario())

    assert [(change["change"], change["id"]) for change in result.changes] == [("edited", 1), ("deleted", 2)]


def test_a_late_update_older_than_the_snapshot_is_not_a_reaction():
    snapshot = snapshot_of([make_message(1, "Main menu", edit_date=SENT_AT + timedelta(seconds=2))])
    signals = ChatSignals()
    older = make_message(1, "Saved", edit_date=SENT_AT + timedelta(seconds=1))

    async def scenario():
        await signals.on_edit(SimpleNamespace(message=older))
        return await watch_changes(
            NoHistory(),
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
    working_event = SimpleNamespace(out=False, message=make_message(1, "Working"))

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
        await signals.on_message(SimpleNamespace(out=False, message=from_event))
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

    assert len(client.handlers) == 4
    assert all(handler.__self__ is not first for handler in client.handlers)


def test_wait_reads_messages_already_past_the_cursor_even_when_an_update_comes_first():
    chat = FakeChat(make_message(812, "old"), make_message(813, "first"), make_message(814, "second"))
    signals = ChatSignals()

    async def scenario():
        await signals.on_message(SimpleNamespace(out=False, message=make_message(815, "third")))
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

    assert channel.drain() == ([], {2})
    assert private.drain() == ([], {3})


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
        signals.track_sent(serialize_message(make_message(5, "/admin", out=True)))
        await signals.on_delete(types.UpdateDeleteMessages(messages=[5], pts=0, pts_count=0))
        return await watch_changes(
            NoHistory(), "bot", Snapshot({}, 4), timeout=5, settle=0.05, signals=signals, poll_interval=10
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
    asyncio.run(signals.on_message(SimpleNamespace(out=False, message=from_someone_else)))
    asyncio.run(signals.on_typing(typing(cancel=True, sender_id=600)))
    assert signals.typing_until > 0

    asyncio.run(signals.on_message(SimpleNamespace(out=False, message=make_message(10, "done"))))
    assert signals.typing_until == 0


class SlowHistoryChat(FakeChat):
    async def get_messages(self, peer, *, ids=None, min_id=None, limit=None, reverse=False):
        if ids is None:
            await asyncio.sleep(0.3)
        return await super().get_messages(peer, ids=ids, min_id=min_id, limit=limit, reverse=reverse)


def test_update_that_arrives_during_a_slow_first_history_read_is_not_lost():
    chat = SlowHistoryChat()
    signals = ChatSignals()

    async def scenario():
        async def late_update():
            await asyncio.sleep(0.05)
            await signals.on_message(SimpleNamespace(out=False, message=make_message(5, "Done")))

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

    assert result.matched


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


def test_wait_ignores_live_changes_at_or_below_its_cursor_while_send_keeps_them():
    async def watch_older_changes(from_cursor: bool):
        signals = channel_signals()
        await signals.on_edit(SimpleNamespace(message=make_message(811, "Done", edit_date=SENT_AT)))
        await signals.on_delete(channel_deletion(77, 810))
        return await watch_changes(
            FakeChat(),
            "bot",
            Snapshot({}, 812),
            timeout=0.3,
            settle=0.05,
            expect="Done",
            signals=signals,
            poll_interval=10,
            from_cursor=from_cursor,
        )

    waited = asyncio.run(watch_older_changes(from_cursor=True))
    sent = asyncio.run(watch_older_changes(from_cursor=False))

    assert not waited.matched
    assert waited.changes == []
    assert sent.matched
    assert [(change["change"], change["id"]) for change in sent.changes] == [
        ("deleted", 810),
        ("edited", 811),
    ]


def test_expectation_sees_a_text_that_a_quick_edit_replaced():
    signals = ChatSignals()

    async def scenario():
        await signals.on_message(SimpleNamespace(out=False, message=make_message(5, "Saved")))
        await signals.on_edit(SimpleNamespace(message=make_message(5, "Main menu", edit_date=SENT_AT)))
        return await watch_changes(
            NoHistory(),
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
            NoHistory(), "bot", snapshot, timeout=5, settle=0.05, signals=signals, poll_interval=10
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
        await signals.on_message(SimpleNamespace(out=False, message=make_message(251, "m251")))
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
        await signals.on_message(SimpleNamespace(out=False, message=make_message(251, "m251")))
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

    assert [change["id"] for change in result.changes] == list(range(1, 201))
    assert result.last_id == 200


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
        await signals.on_message(SimpleNamespace(out=False, message=make_message(150, "Done")))
        await signals.on_edit(SimpleNamespace(message=make_message(150, "Menu", edit_date=SENT_AT)))
        await signals.on_message(SimpleNamespace(out=False, message=make_message(151, "temporary")))
        await signals.on_delete(SimpleNamespace(messages=[151]))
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
    assert result.last_id == 200


def test_a_page_ahead_of_a_deferred_update_keeps_its_newer_text():
    chat = backlog(149)
    chat.put(make_message(150, "Done", edit_date=SENT_AT + timedelta(seconds=5)))
    signals = ChatSignals()

    async def scenario(expect: str | None):
        await signals.on_message(SimpleNamespace(out=False, message=make_message(150, "Working")))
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
        await signals.on_edit(
            SimpleNamespace(message=make_message(5, "Working", out=True, post=True, edit_date=SENT_AT))
        )
        await signals.on_edit(
            SimpleNamespace(message=make_message(5, "Published", out=True, post=True, edit_date=SENT_AT))
        )
        return await watch_changes(
            NoHistory(), "bot", snapshot_of([post]), timeout=5, settle=0.05, signals=signals, poll_interval=10
        )

    result = asyncio.run(scenario())

    assert [change["text"] for change in result.changes] == ["Published"]


def test_live_edit_of_a_channel_post_older_than_the_snapshot_is_a_reaction():
    signals = ChatSignals()

    async def scenario():
        await signals.on_edit(
            SimpleNamespace(message=make_message(3, "Status: up", out=True, post=True, edit_date=SENT_AT))
        )
        return await watch_changes(
            NoHistory(),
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


def test_updates_queued_before_an_action_join_its_snapshot():
    snapshot = snapshot_of([make_message(2, "two"), make_message(1, "one")])
    queued = [make_message(3, "late reply"), make_message(1, "one, edited", edit_date=SENT_AT)]

    joined = snapshot.with_queued(queued, {2})

    assert joined.last_id == 3
    assert {message_id: message["text"] for message_id, message in joined.messages.items()} == {
        1: "one, edited",
        3: "late reply",
    }


def test_a_same_second_edit_queued_before_the_action_is_not_its_reaction():
    snapshot = snapshot_of([make_message(1, "A", edit_date=SENT_AT)]).with_queued(
        [make_message(1, "B", edit_date=SENT_AT)], set()
    )
    unchanged = FakeChat(make_message(1, "B", edit_date=SENT_AT))
    edited_after = FakeChat(make_message(1, "C", edit_date=SENT_AT + timedelta(seconds=1)))

    quiet = watch(unchanged, snapshot, timeout=0.3, expect="B")
    reaction = watch(edited_after, snapshot, timeout=0.3)

    assert quiet.changes == []
    assert not quiet.matched
    assert [change["text"] for change in reaction.changes] == ["C"]


def test_a_queued_edit_replaces_the_snapshot_only_when_it_is_newer():
    snapshot = snapshot_of(
        [make_message(2, "two, edited", edit_date=SENT_AT + timedelta(minutes=2)), make_message(1, "one")]
    )
    queued = [
        make_message(2, "two, older edit", edit_date=SENT_AT + timedelta(minutes=1)),
        make_message(1, "one, edited after the read", edit_date=SENT_AT + timedelta(minutes=1)),
    ]

    joined = snapshot.with_queued(queued, set())

    assert joined.last_id == 2
    assert {message_id: message["text"] for message_id, message in joined.messages.items()} == {
        1: "one, edited after the read",
        2: "two, edited",
    }

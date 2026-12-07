import asyncio
import time
from functools import partial

import pytest
from telethon import errors
from telethon.tl import types

from agentg import clicks, messages, reaction
from agentg import watch as watch_module
from agentg.clicks import press_button
from agentg.errors import AgentgError
from agentg.reaction import Waiting
from agentg.serialize import serialize_message
from agentg.watch import SNAPSHOT_SIZE, WatchResult
from tests.conftest import BOT_ID, SENT_AT, make_message, told
from tests.test_clicks import ENGLISH, SilentButton, keyboard_message, press
from tests.test_watch import FakeChat


class TwoChats(FakeChat):
    def __init__(self):
        super().__init__()
        self.read_from = []
        self.sent_to = []

    def add_event_handler(self, *args):
        pass

    def remove_event_handler(self, *args):
        pass

    async def get_messages(self, peer, **options):
        self.read_from.append(peer)
        return [make_message(10, "older")]

    async def send_message(self, peer, text, **options):
        self.sent_to.append(peer)
        return make_message(900, text, out=True)

    async def get_peer_id(self, peer):
        return {"group": -100, "dm": 500}[peer]


def test_reaction_is_collected_in_the_watched_chat(monkeypatch):
    client = TwoChats()
    collected = {}

    async def collect(client, peer, snapshot, signals, waiting):
        collected.update(peer=peer, last_id=snapshot.last_id)
        return {"status": "ok", "changes": [], "settled": True, "last_id": snapshot.last_id}

    monkeypatch.setattr(reaction, "collect", collect)

    payload = asyncio.run(
        messages.send_message(client, "group", {"text": "/play"}, Waiting(5, 1), watch="dm")
    )

    assert client.sent_to == ["group"]
    assert client.read_from == ["dm"]
    assert collected == {"peer": "dm", "last_id": 10}
    assert payload["last_id"] == 10


class Quiet:
    reacted_at = None


def silence(monkeypatch, changes: list[dict]) -> dict:
    async def watch_changes(*args, **kwargs):
        return WatchResult(changes, settled=bool(changes), last_id=5)

    monkeypatch.setattr(reaction, "watch_changes", watch_changes)
    waiting = Waiting(timeout=1, settle=0.1, expect_silence=True)
    return asyncio.run(reaction.collect(None, "bot", None, Quiet(), waiting))


def test_silence_holds_when_nothing_happens(monkeypatch):
    payload = silence(monkeypatch, [])

    assert (payload["status"], payload["matched"]) == ("ok", True)


def test_any_reaction_breaks_the_silence(monkeypatch):
    payload = silence(monkeypatch, [{"change": "new", "id": 6, "text": "Admin menu"}])

    assert (payload["status"], payload["matched"]) == ("expectation_failed", False)


class CommandEatingChat(FakeChat):
    def add_event_handler(self, *args):
        pass

    def remove_event_handler(self, *args):
        pass

    async def send_message(self, peer, text, **options):
        return make_message(900, text, out=True)


def test_wait_reads_the_messages_past_its_cursor_and_watches_the_ones_before_it(monkeypatch):
    monkeypatch.setattr(reaction, "watch_changes", partial(reaction.watch_changes, poll_interval=0.02))
    chat = CommandEatingChat(make_message(10, "Processing"), make_message(11, "One more thing"))
    chat.at_poll(3, lambda: chat.put(make_message(10, "Done", edit_date=SENT_AT)))

    payload = asyncio.run(reaction.wait_for(chat, "bot", 10, Waiting(timeout=1, settle=0.1)))

    assert [(change["change"], change["id"], change["text"]) for change in payload["changes"]] == [
        ("edited", 10, "Done"),
        ("new", 11, "One more thing"),
    ]


class EditedWhileTheWaitReadsWhatWasThere(CommandEatingChat):
    def __init__(self):
        super().__init__(make_message(10, "Done", edit_date=SENT_AT))
        self.listener = None

    def add_event_handler(self, callback, event):
        self.listener = self.listener or callback.__self__

    async def get_messages(self, peer, *, offset_id=None, **options):
        if offset_id is not None:
            await self.listener.on_edit(told(make_message(10, "Done", edit_date=SENT_AT)))
        return await super().get_messages(peer, offset_id=offset_id, **options)


def test_wait_reports_an_edit_that_arrives_while_it_reads_the_messages_before_its_cursor(monkeypatch):
    monkeypatch.setattr(reaction, "watch_changes", partial(reaction.watch_changes, poll_interval=0.02))
    waiting = Waiting(timeout=1, settle=0.1, expect="Done")

    payload = asyncio.run(reaction.wait_for(EditedWhileTheWaitReadsWhatWasThere(), "bot", 10, waiting))

    assert payload["status"] == "ok"
    assert [(change["change"], change["id"], change["text"]) for change in payload["changes"]] == [
        ("edited", 10, "Done")
    ]


class HistoryThatNeverComes(CommandEatingChat):
    async def get_messages(self, peer, *, min_id=None, **options):
        if min_id is not None:
            await asyncio.sleep(5)
        return await super().get_messages(peer, min_id=min_id, **options)


def test_silence_is_not_confirmed_when_the_messages_past_the_cursor_were_never_read(monkeypatch):
    monkeypatch.setattr(watch_module, "CLOSING_LOOK_SECONDS", 0.05)
    waiting = Waiting(timeout=0.1, settle=0.05, expect_silence=True)

    with pytest.raises(AgentgError) as error:
        asyncio.run(reaction.wait_for(HistoryThatNeverComes(make_message(10, "Menu")), "bot", 10, waiting))

    assert error.value.code == "history_not_read"


class ChatThatKeepsWhatIsSent(CommandEatingChat):
    async def send_message(self, peer, text, **options):
        sent = make_message(900, text, out=True)
        self.put(sent)
        return sent


class UnreadableAfterTheSend(ChatThatKeepsWhatIsSent):
    async def get_messages(self, peer, *, min_id=None, **options):
        if min_id is not None:
            await asyncio.sleep(5)
        return await super().get_messages(peer, min_id=min_id, **options)


def test_silence_after_a_send_is_not_confirmed_when_the_chat_could_not_be_read_again(monkeypatch):
    monkeypatch.setattr(watch_module, "CLOSING_LOOK_SECONDS", 0.05)
    waiting = Waiting(timeout=0.1, settle=0.05, expect_silence=True)

    with pytest.raises(AgentgError) as error:
        asyncio.run(messages.send_message(UnreadableAfterTheSend(), "bot", {"text": "/quiet"}, waiting))

    assert error.value.code == "history_not_read"


def test_silence_after_a_send_reads_the_chat_for_a_reply_no_update_told_of():
    chat = ChatThatKeepsWhatIsSent()
    chat.at_poll(2, lambda: chat.put(make_message(901, "Not allowed")))
    waiting = Waiting(timeout=0.1, settle=0.05, expect_silence=True)

    payload = asyncio.run(messages.send_message(chat, "bot", {"text": "/admin"}, waiting))

    assert payload["status"] == "expectation_failed"
    assert [change["text"] for change in payload["changes"]] == ["Not allowed"]


class CursorMessageToldOfWhileTheWaitReadsWhatWasThere(CommandEatingChat):
    def __init__(self):
        super().__init__(make_message(10, "Menu"))
        self.listener = None

    def add_event_handler(self, callback, event):
        self.listener = self.listener or callback.__self__

    async def get_messages(self, peer, *, offset_id=None, **options):
        if offset_id is not None:
            late = told(make_message(10, "Menu"))
            await self.listener.on_message(late)
        return await super().get_messages(peer, offset_id=offset_id, **options)


def test_wait_does_not_take_a_late_word_of_its_cursor_message_for_an_edit():
    chat = CursorMessageToldOfWhileTheWaitReadsWhatWasThere()
    waiting = Waiting(timeout=0.2, settle=0.05, expect_silence=True)

    payload = asyncio.run(reaction.wait_for(chat, "bot", 10, waiting))

    assert (payload["status"], payload["changes"]) == ("ok", [])


class ChatWithItsListener(FakeChat):
    def __init__(self, *messages):
        super().__init__(*messages)
        self.listener = None
        self.pts = 7

    def add_event_handler(self, callback, event):
        self.listener = self.listener or callback.__self__

    def remove_event_handler(self, callback):
        pass


class ShownAndTakenBackOnceTheWaitWatches(ChatWithItsListener):
    def __init__(self):
        super().__init__(make_message(10, "Menu", edit_date=SENT_AT))

    async def get_messages(self, peer, *, offset_id=None, **options):
        if offset_id is None and self.pts == 7:
            self.pts = 8
            await self.listener.on_edit(told(make_message(10, "Saved", edit_date=SENT_AT), pts=8))
        return await super().get_messages(peer, offset_id=offset_id, **options)


def test_wait_counts_a_text_its_cursor_message_showed_and_took_back_in_the_second_of_its_last_edit():
    waiting = Waiting(timeout=0.5, settle=0.05, expect="Saved")

    payload = asyncio.run(reaction.wait_for(ShownAndTakenBackOnceTheWaitWatches(), "bot", 10, waiting))

    assert (payload["status"], payload["matched"]) == ("ok", True)


def test_click_counts_a_text_the_keyboard_showed_and_took_back_in_the_second_it_was_sent(monkeypatch):
    monkeypatch.setattr(clicks, "CALLBACK_ANSWER_SECONDS", 0.1)
    chat = ChatWithItsListener()
    flashed = told(make_message(1, "Saved", edit_date=SENT_AT), pts=8)
    button = SilentButton(lambda: asyncio.ensure_future(chat.listener.on_edit(flashed)))

    payload = press(chat, button, Waiting(timeout=0.5, settle=0.05, expect="Saved"), text="English")

    assert (payload["status"], payload["matched"]) == ("ok", True)


class EditedAsSoonAsSomebodyListens(ChatWithItsListener):
    def __init__(self):
        super().__init__(make_message(10, "Working"))
        self.edited = False

    async def edit_once_heard(self):
        if self.listener is not None and not self.edited:
            self.edited = True
            done = make_message(10, "Done", edit_date=SENT_AT)
            self.tell(done, self.pts + 1)
            await self.listener.on_edit(told(done, pts=self.pts))

    async def __call__(self, request):
        await self.edit_once_heard()
        return await super().__call__(request)

    async def get_messages(self, peer, **options):
        await self.edit_once_heard()
        return await super().get_messages(peer, **options)


def test_wait_reports_an_edit_of_its_cursor_message_made_once_it_listens():
    waiting = Waiting(timeout=0.5, settle=0.05, expect="Done")

    payload = asyncio.run(reaction.wait_for(EditedAsSoonAsSomebodyListens(), "bot", 10, waiting))

    assert (payload["status"], payload["matched"]) == ("ok", True)


class SlowFirstRead(ChatWithItsListener):
    async def get_messages(self, peer, *, offset_id=None, **options):
        if offset_id is not None:
            done = make_message(10, "Done", edit_date=SENT_AT)
            asyncio.get_running_loop().call_later(0.4, self.edit_and_tell, done)
            await asyncio.sleep(0.6)
        return await super().get_messages(peer, offset_id=offset_id, **options)

    def edit_and_tell(self, done):
        self.tell(done, self.pts + 1)
        asyncio.ensure_future(self.listener.on_edit(told(done, pts=self.pts)))


def test_wait_watches_for_its_timeout_from_the_moment_it_listens_however_slow_telegram_is(monkeypatch):
    monkeypatch.setattr(watch_module, "CLOSING_LOOK_SECONDS", 0.05)
    started = time.monotonic()

    payload = asyncio.run(
        reaction.wait_for(
            SlowFirstRead(make_message(10, "Working")), "bot", 10, Waiting(timeout=0.2, settle=0.05)
        )
    )

    assert (payload["status"], payload["changes"]) == ("no_reaction", [])
    assert time.monotonic() - started < 0.4


class FirstReadThatNeverComes(ChatWithItsListener):
    async def get_messages(self, peer, *, offset_id=None, **options):
        if offset_id is not None:
            await asyncio.sleep(5)
        return await super().get_messages(peer, offset_id=offset_id, **options)


def test_silence_is_not_confirmed_when_telegram_did_not_give_what_the_wait_starts_from(monkeypatch):
    monkeypatch.setattr(watch_module, "CLOSING_LOOK_SECONDS", 0.05)
    waiting = Waiting(timeout=0.2, settle=0.05, expect_silence=True)
    chat = FirstReadThatNeverComes(make_message(10, "Menu"))
    started = time.monotonic()

    with pytest.raises(AgentgError) as error:
        asyncio.run(reaction.wait_for(chat, "bot", 10, waiting))

    assert error.value.code == "history_not_read"
    assert time.monotonic() - started < 0.5


def test_silence_is_confirmed_when_telegram_gave_what_the_wait_starts_from_and_nothing_came():
    waiting = Waiting(timeout=0.2, settle=0.05, expect_silence=True)

    payload = asyncio.run(
        reaction.wait_for(ChatWithItsListener(make_message(10, "Menu")), "bot", 10, waiting)
    )

    assert (payload["status"], payload["matched"]) == ("ok", True)


def test_wait_watches_a_remembered_message_newer_than_its_cursor(monkeypatch):
    monkeypatch.setattr(reaction, "watch_changes", partial(reaction.watch_changes, poll_interval=0.02))
    seen = {
        14: serialize_message(make_message(14, "/order", out=True)),
        15: serialize_message(make_message(15, "Order: pizza", out=True, via_bot_id=BOT_ID)),
    }
    edited = make_message(15, "Order received", out=True, via_bot_id=BOT_ID, edit_date=SENT_AT)
    chat = CommandEatingChat(make_message(10, "Menu"), edited)

    payload = asyncio.run(reaction.wait_for(chat, "bot", 10, Waiting(timeout=1, settle=0.1), seen))

    assert [(change["change"], change["id"]) for change in payload["changes"]] == [
        ("deleted", 14),
        ("edited", 15),
    ]


def test_silence_breaks_when_the_bot_deletes_the_sent_command(monkeypatch):
    monkeypatch.setattr(reaction, "watch_changes", partial(reaction.watch_changes, poll_interval=0.02))
    chat = CommandEatingChat(make_message(10, "older"))
    waiting = Waiting(timeout=1, settle=0.1, expect_silence=True)

    payload = asyncio.run(messages.send_message(chat, "bot", {"text": "/admin"}, waiting))

    assert payload["status"] == "expectation_failed"
    assert payload["changes"] == [{"change": "deleted", "id": 900}]


class AlbumEatingChat(CommandEatingChat):
    async def send_file(self, peer, files, **options):
        album = [make_message(900 + index, "", out=True) for index in range(len(files))]
        self.put(album[0])
        return album


def test_album_reports_each_message_and_a_deleted_one_breaks_the_silence(monkeypatch):
    monkeypatch.setattr(reaction, "watch_changes", partial(reaction.watch_changes, poll_interval=0.02))
    chat = AlbumEatingChat(make_message(10, "older"))
    waiting = Waiting(timeout=1, settle=0.1, expect_silence=True)

    payload = asyncio.run(messages.send_message(chat, "bot", {"file": ["a.jpg", "b.jpg"]}, waiting))

    assert payload["sent"]["id"] == 900
    assert [message["id"] for message in payload["album"]] == [900, 901]
    assert payload["changes"] == [{"change": "deleted", "id": 901}]
    assert payload["last_id"] == 901


class PostEditedBeforeTheSnapshot(FakeChat):
    def __init__(self):
        super().__init__(make_message(5, "Published", out=True, post=True, edit_date=SENT_AT))
        self.listener = None

    def add_event_handler(self, callback, event):
        self.listener = self.listener or callback.__self__

    def remove_event_handler(self, callback):
        pass

    async def get_messages(self, peer, *, ids=None, min_id=None, limit=None, reverse=False):
        if ids is None and min_id is None:
            working = make_message(5, "Working", out=True, post=True, edit_date=SENT_AT)
            await self.listener.on_edit(told(working))
        return await super().get_messages(peer, ids=ids, min_id=min_id, limit=limit, reverse=reverse)

    async def send_message(self, peer, text, **options):
        sent = make_message(900, text, out=True)
        self.put(sent)
        return sent


class BusyUntilTheSend(FakeChat):
    def __init__(self):
        super().__init__(make_message(10, "Hello"))
        self.listener = None
        self.busy = True

    def add_event_handler(self, callback, event):
        self.listener = self.listener or callback.__self__

    def remove_event_handler(self, callback):
        pass

    async def get_messages(self, peer, **options):
        if self.busy:
            chatter = make_message(max(self.messages) + 1, "Menu")
            self.put(chatter)
            await self.listener.on_message(told(chatter))
        return await super().get_messages(peer, **options)

    async def send_message(self, peer, text, **options):
        self.busy = False
        sent = make_message(900, text, out=True)
        self.put(sent)
        return sent


def test_what_arrives_before_the_action_in_a_chat_that_never_goes_quiet_is_not_its_reaction(monkeypatch):
    monkeypatch.setattr(reaction, "watch_changes", partial(reaction.watch_changes, poll_interval=0.02))
    waiting = Waiting(timeout=0.5, settle=0.1, expect="Menu")

    payload = asyncio.run(messages.send_message(BusyUntilTheSend(), "bot", {"text": "/start"}, waiting))

    assert payload["status"] == "expectation_failed"
    assert payload["changes"] == []


class EditedOnceItIsRead(ChatWithItsListener):
    def __init__(self, shown):
        super().__init__(shown)
        self.shown = shown.id
        self.read_already = False

    async def get_messages(self, peer, **options):
        read = await super().get_messages(peer, **options)
        if not self.read_already:
            self.read_already = True
            saved = make_message(self.shown, "Saved", edit_date=SENT_AT)
            self.tell(saved, self.pts + 1)
            await self.listener.on_edit(told(saved, pts=self.pts))
        return read

    async def send_message(self, peer, text, **options):
        sent = make_message(900, text, out=True)
        self.put(sent)
        return sent


def test_same_second_edit_made_right_after_the_chat_is_read_is_not_the_reaction_to_a_send(monkeypatch):
    monkeypatch.setattr(reaction, "watch_changes", partial(reaction.watch_changes, poll_interval=0.02))
    chat = EditedOnceItIsRead(make_message(10, "Menu", edit_date=SENT_AT))
    waiting = Waiting(timeout=0.5, settle=0.1, expect="Saved")

    payload = asyncio.run(messages.send_message(chat, "bot", {"text": "/start"}, waiting))

    assert (payload["status"], payload["changes"]) == ("expectation_failed", [])


def test_same_second_edit_made_right_after_the_chat_is_read_is_not_the_reaction_to_a_click(monkeypatch):
    monkeypatch.setattr(clicks, "CALLBACK_ANSWER_SECONDS", 0.1)
    monkeypatch.setattr(reaction, "watch_changes", partial(reaction.watch_changes, poll_interval=0.02))
    chat = EditedOnceItIsRead(keyboard_message(SilentButton(lambda: None)))
    waiting = Waiting(timeout=0.5, settle=0.1, expect="Saved")

    payload = asyncio.run(asyncio.wait_for(press_button(chat, "bot", None, ENGLISH, waiting), 3))

    assert (payload["status"], payload["changes"]) == ("expectation_failed", [])


class EditedTwiceOnceItIsRead(ChatWithItsListener):
    def __init__(self):
        super().__init__(make_message(10, "Menu", edit_date=SENT_AT))
        self.done = make_message(10, "Done", edit_date=SENT_AT)
        self.read_already = False

    async def get_messages(self, peer, **options):
        read = await super().get_messages(peer, **options)
        if not self.read_already:
            self.read_already = True
            working = make_message(10, "Working", edit_date=SENT_AT)
            self.tell(working, self.pts + 1)
            self.tell(self.done, self.pts + 1)
            await self.listener.on_edit(told(working, pts=self.pts - 1))
        return read

    async def send_message(self, peer, text, **options):
        await self.listener.on_edit(told(self.done, pts=self.pts))
        sent = make_message(900, text, out=True)
        self.put(sent)
        return sent


def test_second_of_two_edits_made_before_the_action_and_told_of_after_it_is_not_its_reaction(monkeypatch):
    monkeypatch.setattr(reaction, "watch_changes", partial(reaction.watch_changes, poll_interval=0.02))
    waiting = Waiting(timeout=0.5, settle=0.1, expect="Done")

    payload = asyncio.run(
        messages.send_message(EditedTwiceOnceItIsRead(), "bot", {"text": "/start"}, waiting)
    )

    assert (payload["status"], payload["changes"]) == ("expectation_failed", [])


class ReplyBeforeTheActionToldOfAfterIt(ChatWithItsListener):
    def __init__(self):
        super().__init__(make_message(10, "Hello"))
        self.reply = make_message(11, "Menu")
        self.read_already = False

    async def get_messages(self, peer, **options):
        read = await super().get_messages(peer, **options)
        if not self.read_already:
            self.read_already = True
            self.tell(self.reply, self.pts + 1)
        return read

    async def send_message(self, peer, text, **options):
        await self.listener.on_message(told(self.reply, pts=self.pts))
        sent = make_message(900, text, out=True)
        self.put(sent)
        return sent


def test_message_that_came_before_the_action_and_is_told_of_after_it_is_not_its_reaction(monkeypatch):
    monkeypatch.setattr(reaction, "watch_changes", partial(reaction.watch_changes, poll_interval=0.02))
    waiting = Waiting(timeout=0.5, settle=0.1, expect="Menu")

    payload = asyncio.run(
        messages.send_message(ReplyBeforeTheActionToldOfAfterIt(), "bot", {"text": "/start"}, waiting)
    )

    assert (payload["status"], payload["changes"]) == ("expectation_failed", [])


class ReplyBeforeAnEditToldOfAfterIt(ChatWithItsListener):
    def __init__(self):
        super().__init__(make_message(5, "draft", out=True), make_message(10, "Hello"))
        self.reply = make_message(11, "Menu")
        self.read_already = False

    async def get_messages(self, peer, **options):
        read = await super().get_messages(peer, **options)
        if not self.read_already:
            self.read_already = True
            self.tell(self.reply, self.pts + 1)
        return read

    async def edit_message(self, peer, message_id, text, **options):
        await self.listener.on_message(told(self.reply, pts=self.pts))
        edited = make_message(message_id, text, out=True, edit_date=SENT_AT)
        self.put(edited)
        return edited


def test_message_that_came_before_an_edit_and_is_told_of_after_it_is_not_its_reaction(monkeypatch):
    monkeypatch.setattr(reaction, "watch_changes", partial(reaction.watch_changes, poll_interval=0.02))
    waiting = Waiting(timeout=0.5, settle=0.1, expect="Menu")

    payload = asyncio.run(messages.edit_message(ReplyBeforeAnEditToldOfAfterIt(), "bot", 5, "final", waiting))

    assert (payload["status"], payload["changes"]) == ("expectation_failed", [])


class RepliedBeforeTheCountWasTaken(ChatWithItsListener):
    def __init__(self):
        super().__init__(make_message(10, "Hello"))

    async def send_message(self, peer, text, **options):
        sent = make_message(11, text, out=True)
        self.put(sent)
        reply = make_message(12, "Menu")
        self.tell(reply, self.pts + 1)
        await self.listener.on_message(told(reply, pts=self.pts))
        return sent


def test_reply_after_a_sent_message_counts_though_the_count_of_the_chat_already_held_it(monkeypatch):
    monkeypatch.setattr(reaction, "watch_changes", partial(reaction.watch_changes, poll_interval=0.02))
    waiting = Waiting(timeout=0.5, settle=0.1, expect="Menu")

    payload = asyncio.run(
        messages.send_message(RepliedBeforeTheCountWasTaken(), "bot", {"text": "/start"}, waiting)
    )

    assert payload["status"] == "ok"
    assert [(change["change"], change["id"]) for change in payload["changes"]] == [("new", 12)]


class CommandDeletedBeforeTheCountWasTaken(ChatWithItsListener):
    def __init__(self):
        super().__init__(make_message(10, "Hello"))

    async def send_message(self, peer, text, **options):
        sent = make_message(11, text, out=True)
        self.pts += 1
        await self.listener.on_delete(types.UpdateDeleteMessages(messages=[11], pts=self.pts, pts_count=1))
        return sent


def test_deleting_the_sent_command_breaks_the_silence_though_the_count_of_the_chat_already_held_it(
    monkeypatch,
):
    monkeypatch.setattr(reaction, "watch_changes", partial(reaction.watch_changes, poll_interval=0.02))
    waiting = Waiting(timeout=0.5, settle=0.1, expect_silence=True)

    payload = asyncio.run(
        messages.send_message(CommandDeletedBeforeTheCountWasTaken(), "bot", {"text": "/admin"}, waiting)
    )

    assert payload["status"] == "expectation_failed"
    assert payload["changes"] == [{"change": "deleted", "id": 11}]


class CountsOnceTheRequestArrives(ChatWithItsListener):
    async def __call__(self, request):
        await asyncio.sleep(0.01)
        return await super().__call__(request)


class MessageArrivesAsTheClickDoes(CountsOnceTheRequestArrives):
    def __init__(self):
        super().__init__(keyboard_message(SilentButton(self.receive_the_click)))

    def receive_the_click(self):
        arrived = make_message(2, "Done")
        self.tell(arrived, self.pts + 1)
        asyncio.ensure_future(self.listener.on_message(told(arrived, pts=self.pts)))


def test_message_that_reaches_the_chat_while_the_click_is_on_its_way_is_not_its_reaction(monkeypatch):
    monkeypatch.setattr(clicks, "CALLBACK_ANSWER_SECONDS", 0.1)
    monkeypatch.setattr(reaction, "watch_changes", partial(reaction.watch_changes, poll_interval=0.02))
    waiting = Waiting(timeout=0.5, settle=0.1, expect="Done")

    payload = asyncio.run(
        asyncio.wait_for(
            press_button(MessageArrivesAsTheClickDoes(), "bot", None, ENGLISH, waiting),
            3,
        )
    )

    assert (payload["status"], payload["changes"]) == ("expectation_failed", [])


class EditedAsTheMessageIsSent(CountsOnceTheRequestArrives):
    def __init__(self):
        super().__init__(make_message(10, "Menu"))

    async def send_message(self, peer, text, **options):
        saved = make_message(10, "Saved", edit_date=SENT_AT)
        self.tell(saved, self.pts + 1)
        asyncio.ensure_future(self.listener.on_edit(told(saved, pts=self.pts)))
        sent = make_message(900, text, out=True)
        self.put(sent)
        return sent


def test_edit_made_while_the_message_is_on_its_way_is_not_the_reaction_to_it(monkeypatch):
    monkeypatch.setattr(reaction, "watch_changes", partial(reaction.watch_changes, poll_interval=0.02))
    waiting = Waiting(timeout=0.5, settle=0.1, expect="Saved")

    payload = asyncio.run(
        messages.send_message(EditedAsTheMessageIsSent(), "bot", {"text": "/start"}, waiting)
    )

    assert (payload["status"], payload["changes"]) == ("expectation_failed", [])


class AnsweredWithoutACount(ChatWithItsListener):
    def __init__(self, count):
        super().__init__(make_message(10, "Hello"))
        self.count = count

    async def __call__(self, request):
        return await self.count(request)

    async def send_message(self, peer, text, **options):
        sent = make_message(900, text, out=True)
        self.put(sent)
        self.put(make_message(901, "Menu"))
        return sent


async def refused(request):
    raise errors.FloodWaitError(request=request, capture=30)


async def never_answered(request):
    await asyncio.Event().wait()


@pytest.mark.parametrize("count", [refused, never_answered])
def test_action_already_sent_is_watched_though_telegram_gives_no_count(monkeypatch, count):
    monkeypatch.setattr(watch_module, "SOONEST_REPEAT_SECONDS", 0.05)
    monkeypatch.setattr(reaction, "watch_changes", partial(reaction.watch_changes, poll_interval=0.02))
    waiting = Waiting(timeout=1, settle=0.1, expect="Menu")

    payload = asyncio.run(
        messages.send_message(AnsweredWithoutACount(count), "bot", {"text": "/start"}, waiting)
    )

    assert (payload["status"], payload["sent"]["id"]) == ("ok", 900)
    assert [change["text"] for change in payload["changes"]] == ["Menu"]


class RepliedBeforeARepeatedCountCame(ChatWithItsListener):
    def __init__(self):
        super().__init__(make_message(10, "Hello"))

    async def __call__(self, request):
        await asyncio.sleep(1.05)
        return await super().__call__(request)

    async def send_message(self, peer, text, **options):
        sent = make_message(900, text, out=True)
        self.put(sent)
        reply = make_message(901, "Menu")
        self.tell(reply, self.pts + 1)
        asyncio.ensure_future(self.listener.on_message(told(reply, pts=self.pts)))
        return sent


def test_reply_is_the_reaction_though_a_count_telegram_made_the_client_repeat_holds_it(monkeypatch):
    monkeypatch.setattr(reaction, "watch_changes", partial(reaction.watch_changes, poll_interval=0.02))
    waiting = Waiting(timeout=3, settle=0.1, expect="Menu")

    payload = asyncio.run(
        messages.send_message(RepliedBeforeARepeatedCountCame(), "bot", {"text": "/start"}, waiting)
    )

    assert payload["status"] == "ok"
    assert [change["text"] for change in payload["changes"]] == ["Menu"]


class ToldOfAMessagePastTheCursorOnceTheWaitListens(ChatWithItsListener):
    def __init__(self):
        super().__init__(make_message(10, "Hello"), make_message(11, "Menu"))
        self.told_already = False

    async def get_messages(self, peer, **options):
        if not self.told_already:
            self.told_already = True
            await self.listener.on_message(told(self.messages[11], pts=self.pts))
        return await super().get_messages(peer, **options)


def test_wait_reports_a_message_past_its_cursor_that_telegram_counted_before_it_began():
    waiting = Waiting(timeout=0.5, settle=0.05, expect="Menu")

    payload = asyncio.run(
        reaction.wait_for(ToldOfAMessagePastTheCursorOnceTheWaitListens(), "bot", 10, waiting)
    )

    assert payload["status"] == "ok"
    assert [(change["change"], change["text"]) for change in payload["changes"]] == [("new", "Menu")]


def test_updates_queued_before_the_action_are_not_its_reaction(monkeypatch):
    monkeypatch.setattr(reaction, "watch_changes", partial(reaction.watch_changes, poll_interval=0.02))
    waiting = Waiting(timeout=0.5, settle=0.1, expect="Working")

    payload = asyncio.run(
        messages.send_message(PostEditedBeforeTheSnapshot(), "channel", {"text": "/status"}, waiting)
    )

    assert payload["status"] == "expectation_failed"
    assert payload["changes"] == []


def test_reply_that_arrives_before_the_click_is_not_its_reaction(monkeypatch):
    monkeypatch.setattr(clicks, "CALLBACK_ANSWER_SECONDS", 0.1)
    monkeypatch.setattr(reaction, "watch_changes", partial(reaction.watch_changes, poll_interval=0.02))
    button = SilentButton(lambda: None)
    chat = FakeChat(keyboard_message(button))
    listeners = []
    chat.add_event_handler = lambda callback, event: listeners.append(callback.__self__)
    chat.remove_event_handler = lambda *args: None
    read_history = chat.get_messages

    async def get_messages(peer, **options):
        if options.get("limit") == SNAPSHOT_SIZE and options.get("ids") is None:
            late_reply = make_message(2, "Done")
            chat.put(late_reply)
            await listeners[0].on_message(told(late_reply))
            return [keyboard_message(button)]
        return await read_history(peer, **options)

    chat.get_messages = get_messages
    waiting = Waiting(timeout=0.5, settle=0.1, expect="Done")

    payload = asyncio.run(asyncio.wait_for(press_button(chat, "bot", None, ENGLISH, waiting), 3))

    assert payload["status"] == "expectation_failed"
    assert payload["last_id"] == 2


class AliasedAlbumChat(AlbumEatingChat):
    async def get_peer_id(self, peer):
        return 500


def test_watching_the_chat_written_to_still_tracks_the_sent_messages(monkeypatch):
    monkeypatch.setattr(reaction, "watch_changes", partial(reaction.watch_changes, poll_interval=0.02))
    chat = AliasedAlbumChat(make_message(10, "older"))
    waiting = Waiting(timeout=1, settle=0.1, expect_silence=True)

    payload = asyncio.run(
        messages.send_message(chat, "bot", {"file": ["a.jpg", "b.jpg"]}, waiting, watch="@bot_alias")
    )

    assert payload["changes"] == [{"change": "deleted", "id": 901}]
    assert payload["last_id"] == 901

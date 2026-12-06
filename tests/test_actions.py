import asyncio
import time
from functools import partial
from types import SimpleNamespace

import pytest
from telethon import errors, utils
from telethon.tl import functions, types

from agentg import actions
from agentg import watch as watch_module
from agentg.actions import Waiting, press_button
from agentg.errors import AgentgError
from agentg.serialize import serialize_message
from agentg.watch import WatchResult
from tests.conftest import BOT_ID, SENT_AT, make_message, told
from tests.test_watch import FakeChat

BOT = types.InputPeerUser(user_id=500, access_hash=0)


class SilentButton:
    text = "English"
    button = types.KeyboardInlineButton("English", types.InlineButtonTypeCallback(b"en"))
    data = b"en"

    def __init__(self, on_click):
        self.on_click = on_click

    async def click(self, **options):
        self.on_click()
        await asyncio.Event().wait()


def keyboard_message(button: SilentButton):
    markup = types.ReplyInlineMarkup(rows=[types.KeyboardInlineButtonRow(buttons=[button.button])])
    message = make_message(1, "Выберите язык", reply_markup=markup)

    async def get_buttons():
        return [[button]]

    async def get_input_sender():
        return BOT

    message.get_buttons = get_buttons
    message.get_input_sender = get_input_sender
    return message


def test_click_does_not_wait_for_a_callback_answer_that_never_comes(monkeypatch):
    monkeypatch.setattr(actions, "CALLBACK_ANSWER_SECONDS", 0.3)
    monkeypatch.setattr(actions, "watch_changes", partial(actions.watch_changes, poll_interval=0.02))
    chat = FakeChat(make_message(1, "Выберите язык"))
    button = SilentButton(lambda: chat.put(make_message(1, "Main menu", edit_date=SENT_AT)))
    original_get_messages = chat.get_messages

    async def get_messages(peer, **options):
        if options.get("limit") == actions.SNAPSHOT_SIZE and options.get("ids") is None:
            return [keyboard_message(button)]
        return await original_get_messages(peer, **options)

    chat.get_messages = get_messages
    chat.add_event_handler = lambda *args: None
    chat.remove_event_handler = lambda *args: None

    started = time.monotonic()
    waiting = Waiting(timeout=5, settle=0.1, expect="Main menu")
    payload = asyncio.run(asyncio.wait_for(press_button(chat, "bot", None, waiting, text="English"), 3))

    assert time.monotonic() - started < 2
    assert payload["status"] == "ok"
    assert payload["callback"] == {"answered": False}
    assert [change["text"] for change in payload["changes"]] == ["Main menu"]


class SlowButton(SilentButton):
    async def click(self, **options):
        self.on_click()
        await asyncio.sleep(0.2)
        return types.messages.BotCallbackAnswer(cache_time=0)


def test_click_counts_an_answer_that_comes_after_the_expected_text(monkeypatch):
    monkeypatch.setattr(actions, "CALLBACK_ANSWER_SECONDS", 1)
    monkeypatch.setattr(actions, "watch_changes", partial(actions.watch_changes, poll_interval=0.02))
    chat = FakeChat(make_message(1, "Выберите язык"))
    button = SlowButton(lambda: chat.put(make_message(1, "Main menu", edit_date=SENT_AT)))
    original_get_messages = chat.get_messages

    async def get_messages(peer, **options):
        if options.get("limit") == actions.SNAPSHOT_SIZE and options.get("ids") is None:
            return [keyboard_message(button)]
        return await original_get_messages(peer, **options)

    chat.get_messages = get_messages
    chat.add_event_handler = lambda *args: None
    chat.remove_event_handler = lambda *args: None

    waiting = Waiting(timeout=5, settle=0.1, expect="Main menu")
    payload = asyncio.run(asyncio.wait_for(press_button(chat, "bot", None, waiting, text="English"), 3))

    assert payload["callback"] == {"answered": True}


def press(chat, button, waiting, in_group: bool = False, **selector):
    original_get_messages = chat.get_messages
    message = keyboard_message(button)
    if in_group:
        message.peer_id = message._chat_peer = types.PeerChat(77)
    chat.put(message)

    async def get_messages(peer, **options):
        if options.get("limit") == actions.SNAPSHOT_SIZE and options.get("ids") is None:
            return [message]
        return await original_get_messages(peer, **options)

    chat.get_messages = get_messages
    if not hasattr(chat, "add_event_handler"):
        chat.add_event_handler = lambda *args: None
        chat.remove_event_handler = lambda *args: None
    return asyncio.run(asyncio.wait_for(press_button(chat, "bot", None, waiting, **selector), 3))


class ToastButton(SilentButton):
    def __init__(self, delay: float):
        super().__init__(lambda: None)
        self.delay = delay

    async def click(self, **options):
        await asyncio.sleep(self.delay)
        return types.messages.BotCallbackAnswer(cache_time=0, message="Saved")


def test_toast_within_the_window_ends_the_wait_quickly():
    started = time.monotonic()

    payload = press(FakeChat(), ToastButton(0.2), Waiting(timeout=5, settle=0.1), text="English")

    assert time.monotonic() - started < 1.5
    assert payload["status"] == "ok"
    assert payload["callback"] == {"answered": True, "message": "Saved"}


def test_expected_text_is_found_in_the_toast():
    waiting = Waiting(timeout=5, settle=0.1, expect="Saved")

    payload = press(FakeChat(), ToastButton(0.2), waiting, text="English")

    assert payload["status"] == "ok"
    assert payload["matched"]


class WorkingButton(SilentButton):
    def __init__(self, chat: FakeChat, seconds: float):
        super().__init__(lambda: chat.put(make_message(2, "Processing…")))
        self.seconds = seconds

    async def click(self, **options):
        self.on_click()
        await asyncio.sleep(self.seconds)
        return types.messages.BotCallbackAnswer(cache_time=0, message="Saved")


@pytest.mark.parametrize(
    ("waiting", "status"),
    [
        (Waiting(timeout=5, settle=0.1, expect="Saved"), "ok"),
        (Waiting(timeout=5, settle=0.1, expect="Deleted"), "expectation_failed"),
    ],
)
def test_toast_that_comes_after_the_chat_went_quiet_still_counts_for_the_expectation(
    monkeypatch, waiting, status
):
    monkeypatch.setattr(actions, "watch_changes", partial(actions.watch_changes, poll_interval=0.02))
    chat = FakeChat()
    button = WorkingButton(chat, 0.6)
    chat.put(keyboard_message(button))
    started = time.monotonic()

    payload = press(chat, button, waiting, text="English")

    assert time.monotonic() - started < 1.5
    assert payload["status"] == status
    assert payload["callback"] == {"answered": True, "message": "Saved"}
    assert [change["text"] for change in payload["changes"]] == ["Processing…"]


@pytest.mark.parametrize(("expect", "status"), [(None, "no_reaction"), ("Saved", "expectation_failed")])
def test_answer_is_not_awaited_past_the_timeout(expect, status):
    started = time.monotonic()

    payload = press(
        FakeChat(), ToastButton(0.8), Waiting(timeout=0.3, settle=0.1, expect=expect), text="English"
    )

    assert time.monotonic() - started < 0.7
    assert payload["callback"] == {"answered": False}
    assert payload["status"] == status


def test_answer_after_the_window_counts_as_unanswered(monkeypatch):
    monkeypatch.setattr(actions, "CALLBACK_ANSWER_SECONDS", 0.1)

    payload = press(FakeChat(), ToastButton(0.5), Waiting(timeout=0.3, settle=0.1), text="English")

    assert payload["callback"] == {"answered": False}
    assert payload["status"] == "no_reaction"


class FailingButton(SilentButton):
    def __init__(self):
        super().__init__(lambda: None)

    async def click(self, **options):
        raise errors.MessageIdInvalidError(request=None)


def test_failed_click_stops_the_watch_at_once():
    started = time.monotonic()

    with pytest.raises(errors.MessageIdInvalidError):
        press(FakeChat(), FailingButton(), Waiting(timeout=5, settle=0.1), text="English")

    assert time.monotonic() - started < 1


class UrlButton(SilentButton):
    text = "Site"
    button = types.KeyboardInlineButton("Site", types.InlineButtonTypeUrl("https://example.com"))
    url = "https://example.com"

    def __init__(self):
        super().__init__(lambda: None)


def test_url_button_refuses_an_expectation_and_returns_the_url_without_one():
    with pytest.raises(AgentgError) as error:
        press(FakeChat(), UrlButton(), Waiting(timeout=1, settle=0.1, expect="Done"), text="Site")
    assert error.value.code == "nothing_to_expect"

    payload = press(FakeChat(), UrlButton(), Waiting(timeout=1, settle=0.1), text="Site")
    assert payload["url"] == "https://example.com"


def test_toast_after_one_second_still_ends_the_wait_early():
    started = time.monotonic()

    payload = press(FakeChat(), ToastButton(1.2), Waiting(timeout=5, settle=0.1), text="English")

    assert time.monotonic() - started < 2.5
    assert payload["status"] == "ok"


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

    monkeypatch.setattr(actions, "collect", collect)

    payload = asyncio.run(actions.send_message(client, "group", {"text": "/play"}, Waiting(5, 1), watch="dm"))

    assert client.sent_to == ["group"]
    assert client.read_from == ["dm"]
    assert collected == {"peer": "dm", "last_id": 10}
    assert payload["last_id"] == 10


class RequestButton(SilentButton):
    def __init__(self, kind, text: str):
        super().__init__(lambda: None)
        self.text = text
        self.button = types.KeyboardButton(text, kind)
        self.clicked_with = None

    async def click(self, **options):
        self.clicked_with = options
        return make_message(2, "", out=True)


class ChatThatTakesMessages(FakeChat):
    def __init__(self):
        super().__init__()
        self.sent = []

    async def send_message(self, peer, text, **options):
        self.sent.append((text, options))
        return make_message(900, text, out=True)


def test_text_button_of_a_keyboard_is_sent_as_a_reply_to_its_message_only_in_a_group():
    in_group, in_private = ChatThatTakesMessages(), ChatThatTakesMessages()
    group_button = RequestButton(types.ButtonTypeDefault(), "Join")
    private_button = RequestButton(types.ButtonTypeDefault(), "Join")

    payload = press(in_group, group_button, None, in_group=True, text="Join")
    press(in_private, private_button, None, text="Join")

    assert in_group.sent == [("Join", {"reply_to": 1, "parse_mode": None})]
    assert payload["sent"]["text"] == "Join"
    assert group_button.clicked_with is None
    assert in_private.sent == []
    assert private_button.clicked_with is not None


def test_phone_button_needs_explicit_consent():
    button = RequestButton(types.ButtonTypeRequestPhone(), "📱 Share phone")

    with pytest.raises(AgentgError) as error:
        press(FakeChat(), button, None, text="📱 Share phone")

    assert error.value.code == "share_phone_required"
    assert '--share-phone ("share_phone" in a scenario)' in str(error.value)
    assert button.clicked_with is None


def test_phone_button_shares_the_phone_when_allowed():
    button = RequestButton(types.ButtonTypeRequestPhone(), "📱 Share phone")

    payload = press(FakeChat(), button, None, text="📱 Share phone", share_phone=True)

    assert button.clicked_with["share_phone"] is True
    assert payload["sent"]["id"] == 2


def test_location_button_sends_the_given_coordinates():
    button = RequestButton(types.ButtonTypeRequestGeoLocation(), "📍 Send location")

    with pytest.raises(AgentgError) as error:
        press(FakeChat(), button, None, text="📍 Send location")
    assert error.value.code == "location_required"

    press(FakeChat(), button, None, text="📍 Send location", location=(55.75, 37.62))
    assert button.clicked_with["share_geo"] == (37.62, 55.75)


class Quiet:
    reacted_at = None


def silence(monkeypatch, changes: list[dict]) -> dict:
    async def watch_changes(*args, **kwargs):
        return WatchResult(changes, settled=bool(changes), last_id=5)

    monkeypatch.setattr(actions, "watch_changes", watch_changes)
    waiting = Waiting(timeout=1, settle=0.1, expect_silence=True)
    return asyncio.run(actions.collect(None, "bot", None, Quiet(), waiting))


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
    monkeypatch.setattr(actions, "watch_changes", partial(actions.watch_changes, poll_interval=0.02))
    chat = CommandEatingChat(make_message(10, "Processing"), make_message(11, "One more thing"))
    chat.at_poll(3, lambda: chat.put(make_message(10, "Done", edit_date=SENT_AT)))

    payload = asyncio.run(actions.wait_for(chat, "bot", 10, Waiting(timeout=1, settle=0.1)))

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
    monkeypatch.setattr(actions, "watch_changes", partial(actions.watch_changes, poll_interval=0.02))
    waiting = Waiting(timeout=1, settle=0.1, expect="Done")

    payload = asyncio.run(actions.wait_for(EditedWhileTheWaitReadsWhatWasThere(), "bot", 10, waiting))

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
        asyncio.run(actions.wait_for(HistoryThatNeverComes(make_message(10, "Menu")), "bot", 10, waiting))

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
        asyncio.run(actions.send_message(UnreadableAfterTheSend(), "bot", {"text": "/quiet"}, waiting))

    assert error.value.code == "history_not_read"


def test_silence_after_a_send_reads_the_chat_for_a_reply_no_update_told_of():
    chat = ChatThatKeepsWhatIsSent()
    chat.at_poll(2, lambda: chat.put(make_message(901, "Not allowed")))
    waiting = Waiting(timeout=0.1, settle=0.05, expect_silence=True)

    payload = asyncio.run(actions.send_message(chat, "bot", {"text": "/admin"}, waiting))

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

    payload = asyncio.run(actions.wait_for(chat, "bot", 10, waiting))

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

    payload = asyncio.run(actions.wait_for(ShownAndTakenBackOnceTheWaitWatches(), "bot", 10, waiting))

    assert (payload["status"], payload["matched"]) == ("ok", True)


def test_click_counts_a_text_the_keyboard_showed_and_took_back_in_the_second_it_was_sent(monkeypatch):
    monkeypatch.setattr(actions, "CALLBACK_ANSWER_SECONDS", 0.1)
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

    payload = asyncio.run(actions.wait_for(EditedAsSoonAsSomebodyListens(), "bot", 10, waiting))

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
        actions.wait_for(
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
        asyncio.run(actions.wait_for(chat, "bot", 10, waiting))

    assert error.value.code == "history_not_read"
    assert time.monotonic() - started < 0.5


def test_silence_is_confirmed_when_telegram_gave_what_the_wait_starts_from_and_nothing_came():
    waiting = Waiting(timeout=0.2, settle=0.05, expect_silence=True)

    payload = asyncio.run(actions.wait_for(ChatWithItsListener(make_message(10, "Menu")), "bot", 10, waiting))

    assert (payload["status"], payload["matched"]) == ("ok", True)


def test_wait_watches_a_remembered_message_newer_than_its_cursor(monkeypatch):
    monkeypatch.setattr(actions, "watch_changes", partial(actions.watch_changes, poll_interval=0.02))
    seen = {
        14: serialize_message(make_message(14, "/order", out=True)),
        15: serialize_message(make_message(15, "Order: pizza", out=True, via_bot_id=BOT_ID)),
    }
    edited = make_message(15, "Order received", out=True, via_bot_id=BOT_ID, edit_date=SENT_AT)
    chat = CommandEatingChat(make_message(10, "Menu"), edited)

    payload = asyncio.run(actions.wait_for(chat, "bot", 10, Waiting(timeout=1, settle=0.1), seen))

    assert [(change["change"], change["id"]) for change in payload["changes"]] == [
        ("deleted", 14),
        ("edited", 15),
    ]


def test_silence_breaks_when_the_bot_deletes_the_sent_command(monkeypatch):
    monkeypatch.setattr(actions, "watch_changes", partial(actions.watch_changes, poll_interval=0.02))
    chat = CommandEatingChat(make_message(10, "older"))
    waiting = Waiting(timeout=1, settle=0.1, expect_silence=True)

    payload = asyncio.run(actions.send_message(chat, "bot", {"text": "/admin"}, waiting))

    assert payload["status"] == "expectation_failed"
    assert payload["changes"] == [{"change": "deleted", "id": 900}]


class AlbumEatingChat(CommandEatingChat):
    async def send_file(self, peer, files, **options):
        album = [make_message(900 + index, "", out=True) for index in range(len(files))]
        self.put(album[0])
        return album


def test_album_reports_each_message_and_a_deleted_one_breaks_the_silence(monkeypatch):
    monkeypatch.setattr(actions, "watch_changes", partial(actions.watch_changes, poll_interval=0.02))
    chat = AlbumEatingChat(make_message(10, "older"))
    waiting = Waiting(timeout=1, settle=0.1, expect_silence=True)

    payload = asyncio.run(actions.send_message(chat, "bot", {"file": ["a.jpg", "b.jpg"]}, waiting))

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
    monkeypatch.setattr(actions, "watch_changes", partial(actions.watch_changes, poll_interval=0.02))
    waiting = Waiting(timeout=0.5, settle=0.1, expect="Menu")

    payload = asyncio.run(actions.send_message(BusyUntilTheSend(), "bot", {"text": "/start"}, waiting))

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
    monkeypatch.setattr(actions, "watch_changes", partial(actions.watch_changes, poll_interval=0.02))
    chat = EditedOnceItIsRead(make_message(10, "Menu", edit_date=SENT_AT))
    waiting = Waiting(timeout=0.5, settle=0.1, expect="Saved")

    payload = asyncio.run(actions.send_message(chat, "bot", {"text": "/start"}, waiting))

    assert (payload["status"], payload["changes"]) == ("expectation_failed", [])


def test_same_second_edit_made_right_after_the_chat_is_read_is_not_the_reaction_to_a_click(monkeypatch):
    monkeypatch.setattr(actions, "CALLBACK_ANSWER_SECONDS", 0.1)
    monkeypatch.setattr(actions, "watch_changes", partial(actions.watch_changes, poll_interval=0.02))
    chat = EditedOnceItIsRead(keyboard_message(SilentButton(lambda: None)))
    waiting = Waiting(timeout=0.5, settle=0.1, expect="Saved")

    payload = asyncio.run(asyncio.wait_for(press_button(chat, "bot", None, waiting, text="English"), 3))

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
    monkeypatch.setattr(actions, "watch_changes", partial(actions.watch_changes, poll_interval=0.02))
    waiting = Waiting(timeout=0.5, settle=0.1, expect="Done")

    payload = asyncio.run(actions.send_message(EditedTwiceOnceItIsRead(), "bot", {"text": "/start"}, waiting))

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
    monkeypatch.setattr(actions, "watch_changes", partial(actions.watch_changes, poll_interval=0.02))
    waiting = Waiting(timeout=0.5, settle=0.1, expect="Menu")

    payload = asyncio.run(
        actions.send_message(ReplyBeforeTheActionToldOfAfterIt(), "bot", {"text": "/start"}, waiting)
    )

    assert (payload["status"], payload["changes"]) == ("expectation_failed", [])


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
    monkeypatch.setattr(actions, "CALLBACK_ANSWER_SECONDS", 0.1)
    monkeypatch.setattr(actions, "watch_changes", partial(actions.watch_changes, poll_interval=0.02))
    waiting = Waiting(timeout=0.5, settle=0.1, expect="Done")

    payload = asyncio.run(
        asyncio.wait_for(
            press_button(MessageArrivesAsTheClickDoes(), "bot", None, waiting, text="English"), 3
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
    monkeypatch.setattr(actions, "watch_changes", partial(actions.watch_changes, poll_interval=0.02))
    waiting = Waiting(timeout=0.5, settle=0.1, expect="Saved")

    payload = asyncio.run(
        actions.send_message(EditedAsTheMessageIsSent(), "bot", {"text": "/start"}, waiting)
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
    monkeypatch.setattr(actions, "watch_changes", partial(actions.watch_changes, poll_interval=0.02))
    waiting = Waiting(timeout=1, settle=0.1, expect="Menu")

    payload = asyncio.run(
        actions.send_message(AnsweredWithoutACount(count), "bot", {"text": "/start"}, waiting)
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
    monkeypatch.setattr(actions, "watch_changes", partial(actions.watch_changes, poll_interval=0.02))
    waiting = Waiting(timeout=3, settle=0.1, expect="Menu")

    payload = asyncio.run(
        actions.send_message(RepliedBeforeARepeatedCountCame(), "bot", {"text": "/start"}, waiting)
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
        actions.wait_for(ToldOfAMessagePastTheCursorOnceTheWaitListens(), "bot", 10, waiting)
    )

    assert payload["status"] == "ok"
    assert [(change["change"], change["text"]) for change in payload["changes"]] == [("new", "Menu")]


def test_updates_queued_before_the_action_are_not_its_reaction(monkeypatch):
    monkeypatch.setattr(actions, "watch_changes", partial(actions.watch_changes, poll_interval=0.02))
    waiting = Waiting(timeout=0.5, settle=0.1, expect="Working")

    payload = asyncio.run(
        actions.send_message(PostEditedBeforeTheSnapshot(), "channel", {"text": "/status"}, waiting)
    )

    assert payload["status"] == "expectation_failed"
    assert payload["changes"] == []


def test_reply_that_arrives_before_the_click_is_not_its_reaction(monkeypatch):
    monkeypatch.setattr(actions, "CALLBACK_ANSWER_SECONDS", 0.1)
    monkeypatch.setattr(actions, "watch_changes", partial(actions.watch_changes, poll_interval=0.02))
    button = SilentButton(lambda: None)
    chat = FakeChat(keyboard_message(button))
    listeners = []
    chat.add_event_handler = lambda callback, event: listeners.append(callback.__self__)
    chat.remove_event_handler = lambda *args: None
    read_history = chat.get_messages

    async def get_messages(peer, **options):
        if options.get("limit") == actions.SNAPSHOT_SIZE and options.get("ids") is None:
            late_reply = make_message(2, "Done")
            chat.put(late_reply)
            await listeners[0].on_message(told(late_reply))
            return [keyboard_message(button)]
        return await read_history(peer, **options)

    chat.get_messages = get_messages
    waiting = Waiting(timeout=0.5, settle=0.1, expect="Done")

    payload = asyncio.run(asyncio.wait_for(press_button(chat, "bot", None, waiting, text="English"), 3))

    assert payload["status"] == "expectation_failed"
    assert payload["last_id"] == 2


class AliasedAlbumChat(AlbumEatingChat):
    async def get_peer_id(self, peer):
        return 500


def test_watching_the_chat_written_to_still_tracks_the_sent_messages(monkeypatch):
    monkeypatch.setattr(actions, "watch_changes", partial(actions.watch_changes, poll_interval=0.02))
    chat = AliasedAlbumChat(make_message(10, "older"))
    waiting = Waiting(timeout=1, settle=0.1, expect_silence=True)

    payload = asyncio.run(
        actions.send_message(chat, "bot", {"file": ["a.jpg", "b.jpg"]}, waiting, watch="@bot_alias")
    )

    assert payload["changes"] == [{"change": "deleted", "id": 901}]
    assert payload["last_id"] == 901


def test_silence_breaks_when_the_bot_deletes_the_text_of_a_reply_button(monkeypatch):
    monkeypatch.setattr(actions, "watch_changes", partial(actions.watch_changes, poll_interval=0.02))
    button = RequestButton(types.ButtonTypeDefault(), "Menu")
    waiting = Waiting(timeout=0.5, settle=0.1, expect_silence=True)

    payload = press(FakeChat(keyboard_message(button)), button, waiting, text="Menu")

    assert payload["status"] == "expectation_failed"
    assert payload["changes"] == [{"change": "deleted", "id": 2}]


class SlowReplyButton(RequestButton):
    def __init__(self, chat: FakeChat, seconds: float):
        super().__init__(types.ButtonTypeDefault(), "Menu")
        self.chat = chat
        self.seconds = seconds

    async def click(self, **options):
        await asyncio.sleep(self.seconds)
        sent = make_message(2, "Menu", out=True)
        self.chat.put(sent)
        self.chat.put(make_message(3, "Main menu"))
        return sent


def test_reply_button_counts_the_timeout_from_when_its_text_is_sent(monkeypatch):
    monkeypatch.setattr(actions, "watch_changes", partial(actions.watch_changes, poll_interval=0.02))
    chat = FakeChat()
    button = SlowReplyButton(chat, 0.5)
    chat.put(keyboard_message(button))
    waiting = Waiting(timeout=0.3, settle=0.1, expect="Main menu")

    payload = press(chat, button, waiting, text="Menu")

    assert payload["status"] == "ok"
    assert payload["sent"]["id"] == 2
    assert [change["text"] for change in payload["changes"]] == ["Main menu"]


def test_silence_waits_for_a_toast_past_the_answer_window(monkeypatch):
    monkeypatch.setattr(actions, "CALLBACK_ANSWER_SECONDS", 0.1)
    waiting = Waiting(timeout=1, settle=0.1, expect_silence=True)

    payload = press(FakeChat(), ToastButton(0.3), waiting, text="English")

    assert payload["callback"] == {"answered": True, "message": "Saved"}
    assert payload["status"] == "expectation_failed"


class Telegram(FakeChat):
    def __init__(self, response=None):
        super().__init__()
        self.response = response
        self.requests = []

    async def __call__(self, request):
        asked_of_the_chat = (
            functions.messages.GetPeerDialogsRequest,
            functions.updates.GetDifferenceRequest,
            functions.updates.GetChannelDifferenceRequest,
        )
        if isinstance(request, asked_of_the_chat):
            return await super().__call__(request)
        self.requests.append(request)
        return self.response

    async def get_peer_id(self, peer):
        return BOT_ID if peer == "bot" else utils.get_peer_id(peer)


def labelled(text: str, kind, *, inline: bool = True) -> SilentButton:
    button = SilentButton(lambda: None)
    button.text = text
    button.button = (types.KeyboardInlineButton if inline else types.KeyboardButton)(text, kind)
    return button


def test_buttons_that_send_nothing_to_the_bot_show_what_they_hold():
    copy = labelled("Copy code", types.InlineButtonTypeCopy("PROMO-42"))
    search = labelled("Search", types.InlineButtonTypeSwitchInline(query="pizza", same_peer=True))
    profile = labelled("Author", types.InlineButtonTypeUserProfile(user_id=7))

    copied = press(Telegram(), copy, None, text="Copy code")
    switched = press(Telegram(), search, None, text="Search")
    shown = press(Telegram(), profile, None, text="Author")
    with pytest.raises(AgentgError) as error:
        press(Telegram(), copy, Waiting(timeout=1, settle=0.1, expect="Done"), text="Copy code")

    assert copied["copied"] == "PROMO-42"
    assert switched["switch_inline"] == {"query": "pizza", "same_peer": True}
    assert shown["user_id"] == 7
    assert error.value.code == "nothing_to_expect"


def test_web_app_button_returns_the_link_telegram_opens():
    opened = types.WebViewResultUrl(url="https://app.example.com/#tgWebAppData=signed")
    inline_chat, keyboard_chat = Telegram(opened), Telegram(opened)
    in_message = labelled("Open app", types.InlineButtonTypeWebView("https://app.example.com"))
    in_keyboard = labelled("Open app", types.ButtonTypeSimpleWebView("https://app.example.com"), inline=False)

    from_message = press(inline_chat, in_message, None, text="Open app")
    from_keyboard = press(keyboard_chat, in_keyboard, None, text="Open app")

    assert from_message["web_view"] == from_keyboard["web_view"] == opened.url
    assert isinstance(inline_chat.requests[0], functions.messages.RequestWebViewRequest)
    assert (inline_chat.requests[0].bot, inline_chat.requests[0].url) == (BOT, "https://app.example.com")
    assert isinstance(keyboard_chat.requests[0], functions.messages.RequestSimpleWebViewRequest)


def test_peer_request_button_sends_the_chosen_peers():
    kind = types.ButtonTypeRequestPeer(button_id=3, peer_type=types.RequestPeerTypeUser(), max_quantity=2)
    button = labelled("Pick users", kind, inline=False)
    chat = Telegram()
    chosen = (types.InputPeerUser(7, 0), types.InputPeerUser(8, 0))

    with pytest.raises(AgentgError) as error:
        press(Telegram(), button, None, text="Pick users")
    payload = press(chat, button, None, text="Pick users", chosen=chosen)

    assert error.value.code == "choice_required"
    assert payload["chosen"] == [7, 8]
    assert (chat.requests[0].button_id, chat.requests[0].msg_id) == (3, 1)
    assert chat.requests[0].requested_peers == list(chosen)


class InlineAnswers(list):
    next_offset = "20"
    switch_pm = types.InlineBotSwitchPM(text="Log in first", start_param="login")


class InlineBot(Telegram):
    def __init__(self):
        super().__init__()
        self.queries = []
        self.posted = []

    async def inline_query(self, bot, query, *, entity, offset):
        self.queries.append((query, offset))
        return InlineAnswers(self.answer(title) for title in ("Soup", "Salad"))

    def answer(self, title: str):
        async def click(peer):
            self.posted.append(title)
            return make_message(11, title, out=True, via_bot_id=500)

        markup = types.ReplyInlineMarkup(
            [
                types.KeyboardInlineButtonRow(
                    [types.KeyboardInlineButton("Order", types.InlineButtonTypeCallback(b"o"))]
                )
            ]
        )
        return SimpleNamespace(
            result=SimpleNamespace(id=title.lower()),
            type="article",
            title=title,
            description=None,
            url=None,
            document=None,
            message=types.BotInlineMessageText(message=f"I want {title}", reply_markup=markup),
            click=click,
        )


def test_inline_results_are_listed_with_what_each_would_send():
    chat = InlineBot()

    page = asyncio.run(actions.inline_results(chat, "chat", BOT, "lunch", None))

    assert chat.queries == [("lunch", None)]
    assert page["results"][1] == {
        "index": 1,
        "id": "salad",
        "type": "article",
        "title": "Salad",
        "text": "I want Salad",
        "inline_keyboard": [[{"text": "Order", "type": "callback", "data": "o"}]],
    }
    assert (page["more"], page["next"]) == (True, "20")
    assert page["switch_pm"] == {"text": "Log in first", "start_param": "login"}


def test_picked_inline_result_is_sent_and_a_missing_one_is_an_error():
    chat = InlineBot()

    payload = asyncio.run(actions.send_inline_result(chat, "chat", BOT, "lunch", 1, None))
    with pytest.raises(AgentgError) as error:
        asyncio.run(actions.send_inline_result(chat, "chat", BOT, "lunch", 2, None))

    assert chat.posted == ["Salad"]
    assert (payload["sent"]["text"], payload["sent"]["via_bot_id"]) == ("Salad", 500)
    assert error.value.code == "result_not_found"


def test_keyboard_mini_app_button_hands_its_data_to_the_bot():
    form = labelled("Open form", types.ButtonTypeSimpleWebView("https://example.com/form"), inline=False)
    telegram = Telegram()

    payload = press(telegram, form, None, text="Open form", web_data='{"size": "L"}')

    sent = telegram.requests[0]
    assert isinstance(sent, functions.messages.SendWebViewDataRequest)
    assert (sent.button_text, sent.data) == ("Open form", '{"size": "L"}')
    assert payload["web_data"] == '{"size": "L"}'


@pytest.mark.parametrize(
    "options",
    [
        {"share_phone": True},
        {"location": (55.75, 37.62)},
        {"chosen": (BOT,)},
        {"web_data": "{}"},
    ],
)
def test_an_option_meant_for_another_type_of_button_stops_the_click(options):
    menu = RequestButton(types.ButtonTypeDefault(), "Menu")

    with pytest.raises(AgentgError) as error:
        press(Telegram(), menu, None, text="Menu", **options)

    assert error.value.code == "option_not_for_button"
    assert menu.clicked_with is None

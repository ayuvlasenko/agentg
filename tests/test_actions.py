import asyncio
import time
from functools import partial
from types import SimpleNamespace

import pytest
from telethon import errors
from telethon.tl import types

from agentg import actions
from agentg.actions import Waiting, press_button
from agentg.errors import AgentgError
from agentg.watch import WatchResult
from tests.conftest import SENT_AT, make_message
from tests.test_watch import FakeChat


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

    message.get_buttons = get_buttons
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


def press(chat, button, waiting, **selector):
    original_get_messages = chat.get_messages

    async def get_messages(peer, **options):
        if options.get("limit") == actions.SNAPSHOT_SIZE and options.get("ids") is None:
            return [keyboard_message(button)]
        return await original_get_messages(peer, **options)

    chat.get_messages = get_messages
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


class TwoChats:
    def __init__(self):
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


def test_phone_button_needs_explicit_consent():
    button = RequestButton(types.ButtonTypeRequestPhone(), "📱 Share phone")

    with pytest.raises(AgentgError) as error:
        press(FakeChat(), button, None, text="📱 Share phone")

    assert error.value.code == "share_phone_required"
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
            await self.listener.on_edit(SimpleNamespace(message=working))
        return await super().get_messages(peer, ids=ids, min_id=min_id, limit=limit, reverse=reverse)

    async def send_message(self, peer, text, **options):
        sent = make_message(900, text, out=True)
        self.put(sent)
        return sent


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
            await listeners[0].on_message(SimpleNamespace(out=False, message=late_reply))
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

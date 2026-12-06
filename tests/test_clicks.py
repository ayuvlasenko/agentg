import asyncio
import time
from functools import partial

import pytest
from telethon import errors, utils
from telethon.tl import functions, types

from agentg import clicks, reaction
from agentg.buttons import ButtonSelector
from agentg.clicks import RequestedData, press_button
from agentg.errors import AgentgError
from agentg.reaction import Waiting
from agentg.watch import SNAPSHOT_SIZE
from tests.conftest import BOT_ID, SENT_AT, make_message
from tests.test_watch import FakeChat

BOT = types.InputPeerUser(user_id=500, access_hash=0)
ENGLISH = ButtonSelector(text="English")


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
    monkeypatch.setattr(clicks, "CALLBACK_ANSWER_SECONDS", 0.3)
    monkeypatch.setattr(reaction, "watch_changes", partial(reaction.watch_changes, poll_interval=0.02))
    chat = FakeChat(make_message(1, "Выберите язык"))
    button = SilentButton(lambda: chat.put(make_message(1, "Main menu", edit_date=SENT_AT)))
    original_get_messages = chat.get_messages

    async def get_messages(peer, **options):
        if options.get("limit") == SNAPSHOT_SIZE and options.get("ids") is None:
            return [keyboard_message(button)]
        return await original_get_messages(peer, **options)

    chat.get_messages = get_messages
    chat.add_event_handler = lambda *args: None
    chat.remove_event_handler = lambda *args: None

    started = time.monotonic()
    waiting = Waiting(timeout=5, settle=0.1, expect="Main menu")
    payload = asyncio.run(asyncio.wait_for(press_button(chat, "bot", None, ENGLISH, waiting), 3))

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
    monkeypatch.setattr(clicks, "CALLBACK_ANSWER_SECONDS", 1)
    monkeypatch.setattr(reaction, "watch_changes", partial(reaction.watch_changes, poll_interval=0.02))
    chat = FakeChat(make_message(1, "Выберите язык"))
    button = SlowButton(lambda: chat.put(make_message(1, "Main menu", edit_date=SENT_AT)))
    original_get_messages = chat.get_messages

    async def get_messages(peer, **options):
        if options.get("limit") == SNAPSHOT_SIZE and options.get("ids") is None:
            return [keyboard_message(button)]
        return await original_get_messages(peer, **options)

    chat.get_messages = get_messages
    chat.add_event_handler = lambda *args: None
    chat.remove_event_handler = lambda *args: None

    waiting = Waiting(timeout=5, settle=0.1, expect="Main menu")
    payload = asyncio.run(asyncio.wait_for(press_button(chat, "bot", None, ENGLISH, waiting), 3))

    assert payload["callback"] == {"answered": True}


def press(chat, button, waiting, in_group: bool = False, text: str | None = None, **requested):
    original_get_messages = chat.get_messages
    message = keyboard_message(button)
    if in_group:
        message.peer_id = message._chat_peer = types.PeerChat(77)
    chat.put(message)

    async def get_messages(peer, **options):
        if options.get("limit") == SNAPSHOT_SIZE and options.get("ids") is None:
            return [message]
        return await original_get_messages(peer, **options)

    chat.get_messages = get_messages
    if not hasattr(chat, "add_event_handler"):
        chat.add_event_handler = lambda *args: None
        chat.remove_event_handler = lambda *args: None
    selector = ButtonSelector(text=text)
    pressing = press_button(chat, "bot", None, selector, waiting, requested=RequestedData(**requested))
    return asyncio.run(asyncio.wait_for(pressing, 3))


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
    monkeypatch.setattr(reaction, "watch_changes", partial(reaction.watch_changes, poll_interval=0.02))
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
    monkeypatch.setattr(clicks, "CALLBACK_ANSWER_SECONDS", 0.1)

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


def test_silence_breaks_when_the_bot_deletes_the_text_of_a_reply_button(monkeypatch):
    monkeypatch.setattr(reaction, "watch_changes", partial(reaction.watch_changes, poll_interval=0.02))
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
    monkeypatch.setattr(reaction, "watch_changes", partial(reaction.watch_changes, poll_interval=0.02))
    chat = FakeChat()
    button = SlowReplyButton(chat, 0.5)
    chat.put(keyboard_message(button))
    waiting = Waiting(timeout=0.3, settle=0.1, expect="Main menu")

    payload = press(chat, button, waiting, text="Menu")

    assert payload["status"] == "ok"
    assert payload["sent"]["id"] == 2
    assert [change["text"] for change in payload["changes"]] == ["Main menu"]


def test_silence_waits_for_a_toast_past_the_answer_window(monkeypatch):
    monkeypatch.setattr(clicks, "CALLBACK_ANSWER_SECONDS", 0.1)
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

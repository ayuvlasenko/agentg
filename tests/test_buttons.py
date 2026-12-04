import asyncio

import pytest
from telethon.tl import types
from telethon.tl.custom import MessageButton

from agentg.actions import locate_button
from agentg.buttons import find_button
from agentg.errors import AgentgError


def inline(text: str, kind) -> MessageButton:
    return MessageButton(None, types.KeyboardInlineButton(text, kind), "chat", None, 1)


ROWS = [
    [
        inline("Yes", types.InlineButtonTypeCallback(b"answer:yes")),
        inline("No", types.InlineButtonTypeCallback(b"answer:no")),
    ],
    [inline("Open app", types.InlineButtonTypeWebView("https://app.example.com"))],
    [
        inline("Again", types.InlineButtonTypeCallback(b"again:1")),
        inline("Again", types.InlineButtonTypeCallback(b"again:2")),
    ],
]


def test_button_is_found_by_text_position_or_data():
    assert find_button(ROWS, text="No").data == b"answer:no"
    assert find_button(ROWS, position=(0, 0)).text == "Yes"
    assert find_button(ROWS, data="again:2").data == b"again:2"


def test_missing_button_error_lists_what_is_there():
    with pytest.raises(AgentgError) as error:
        find_button(ROWS, text="Maybe")

    assert error.value.code == "button_not_found"
    assert error.value.details["buttons"][0] == ["Yes", "No"]


def test_same_text_on_several_buttons_asks_for_a_position():
    with pytest.raises(AgentgError) as error:
        find_button(ROWS, text="Again")

    assert error.value.code == "button_ambiguous"
    assert error.value.details["positions"] == [[2, 0], [2, 1]]


def test_button_without_a_click_action_is_rejected_with_its_details():
    with pytest.raises(AgentgError) as error:
        find_button(ROWS, text="Open app")

    assert error.value.code == "unsupported_button"
    assert error.value.details["button"] == {
        "text": "Open app",
        "type": "web_view",
        "url": "https://app.example.com",
    }


def test_click_without_message_id_names_the_newest_keyboard_when_nothing_matches():
    class Message:
        def __init__(self, message_id, rows):
            self.id = message_id
            self.reply_markup = object() if rows else None
            self.rows = rows

        async def get_buttons(self):
            return self.rows

    recent = [Message(3, None), Message(2, ROWS[:1]), Message(1, ROWS)]

    with pytest.raises(AgentgError) as error:
        asyncio.run(locate_button(None, "bot", recent, None, text="Maybe", position=None, data=None))

    assert error.value.details["newest_buttons"] == [["Yes", "No"]]


def test_click_without_message_id_takes_the_newest_message_that_has_the_button():
    class Message:
        def __init__(self, message_id, rows):
            self.id = message_id
            self.reply_markup = object()
            self.rows = rows

        async def get_buttons(self):
            return self.rows

    recent = [Message(3, [ROWS[0][:1]]), Message(2, ROWS[:1]), Message(1, ROWS)]

    message, button = asyncio.run(
        locate_button(None, "bot", recent, None, text="No", position=None, data=None)
    )

    assert message.id == 2
    assert button.data == b"answer:no"


def test_switch_inline_button_is_refused_because_telethon_would_start_the_bot():
    rows = [[inline("Search", types.InlineButtonTypeSwitchInline(query="pizza"))]]

    with pytest.raises(AgentgError) as error:
        find_button(rows, text="Search")

    assert error.value.code == "unsupported_button"


def test_position_without_message_id_skips_keyboards_too_small_for_it():
    class Message:
        def __init__(self, message_id, rows):
            self.id = message_id
            self.reply_markup = object()
            self.rows = rows

        async def get_buttons(self):
            return self.rows

    recent = [Message(2, [ROWS[0]]), Message(1, ROWS)]

    message, button = asyncio.run(
        locate_button(None, "bot", recent, None, text=None, position=(2, 1), data=None)
    )

    assert message.id == 1
    assert button.data == b"again:2"

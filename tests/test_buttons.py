import asyncio

import pytest
from telethon.tl import types
from telethon.tl.custom import MessageButton

from agentg.buttons import ButtonSelector, find_button, locate_button
from agentg.errors import AgentgError
from tests.conftest import make_message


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
    assert find_button(ROWS, ButtonSelector(text="No")).data == b"answer:no"
    assert find_button(ROWS, ButtonSelector(position=(0, 0))).text == "Yes"
    assert find_button(ROWS, ButtonSelector(data="again:2")).data == b"again:2"


def test_missing_button_error_lists_what_is_there():
    with pytest.raises(AgentgError) as error:
        find_button(ROWS, ButtonSelector(text="Maybe"))

    assert error.value.code == "button_not_found"
    assert error.value.details["buttons"][0] == ["Yes", "No"]


def test_same_text_on_several_buttons_asks_for_a_position():
    with pytest.raises(AgentgError) as error:
        find_button(ROWS, ButtonSelector(text="Again"))

    assert error.value.code == "button_ambiguous"
    assert '--pos ("pos" in a scenario)' in str(error.value)
    assert error.value.details["positions"] == [[2, 0], [2, 1]]


def test_button_without_a_click_action_is_rejected_with_its_details():
    rows = [[inline("Pay 5 XTR", types.InlineButtonTypeBuy())]]

    with pytest.raises(AgentgError) as error:
        find_button(rows, ButtonSelector(text="Pay 5 XTR"))

    assert error.value.code == "unsupported_button"
    assert error.value.details["button"] == {"text": "Pay 5 XTR", "type": "buy"}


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
        asyncio.run(locate_button(None, "bot", recent, None, ButtonSelector(text="Maybe")))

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

    message, button = asyncio.run(locate_button(None, "bot", recent, None, ButtonSelector(text="No")))

    assert message.id == 2
    assert button.data == b"answer:no"


def test_position_without_message_id_skips_keyboards_too_small_for_it():
    class Message:
        def __init__(self, message_id, rows):
            self.id = message_id
            self.reply_markup = object()
            self.rows = rows

        async def get_buttons(self):
            return self.rows

    recent = [Message(2, [ROWS[0]]), Message(1, ROWS)]

    message, button = asyncio.run(locate_button(None, "bot", recent, None, ButtonSelector(position=(2, 1))))

    assert message.id == 1
    assert button.data == b"again:2"


def with_buttons(message, buttons: list):
    rows = [[MessageButton(None, button, "chat", None, message.id) for button in buttons]]

    async def get_buttons():
        return rows

    message.get_buttons = get_buttons
    return message


def reply_keyboard(message_id: int, *labels: str):
    buttons = [types.KeyboardButton(label, types.ButtonTypeDefault()) for label in labels]
    markup = types.ReplyKeyboardMarkup(rows=[types.KeyboardButtonRow(buttons)])
    return with_buttons(make_message(message_id, "Choose", reply_markup=markup), buttons)


def locate(recent: list, message_id: int | None, label: str):
    return asyncio.run(locate_button(None, "bot", recent, message_id, ButtonSelector(text=label)))


def test_reply_keyboard_that_the_bot_replaced_or_removed_is_not_pressed_without_an_id():
    replaced = [reply_keyboard(2, "Settings"), reply_keyboard(1, "Menu")]
    removed = [make_message(2, "Bye", reply_markup=types.ReplyKeyboardHide()), reply_keyboard(1, "Menu")]

    for recent in (replaced, removed):
        with pytest.raises(AgentgError) as error:
            locate(recent, None, "Menu")
        assert error.value.code == "button_not_found"

    message, _ = locate(replaced, 1, "Menu")
    assert message.id == 1


def keyboard_of(sender_id: int, message_id: int, label: str):
    button = types.KeyboardButton(label, types.ButtonTypeDefault())
    markup = types.ReplyKeyboardMarkup(rows=[types.KeyboardButtonRow([button])])
    message = make_message(message_id, "Choose", reply_markup=markup, from_id=types.PeerUser(sender_id))
    return with_buttons(message, [button])


def test_reply_keyboard_of_one_bot_is_replaced_by_a_newer_one_of_another_but_not_by_its_removal():
    first, second = 500, 600
    hidden_by_another = make_message(
        3, "Bye", reply_markup=types.ReplyKeyboardHide(), from_id=types.PeerUser(second)
    )

    with pytest.raises(AgentgError) as error:
        locate([keyboard_of(second, 2, "Vote"), keyboard_of(first, 1, "Join")], None, "Join")
    message, _ = locate([hidden_by_another, keyboard_of(first, 1, "Join")], None, "Join")

    assert error.value.code == "button_not_found"
    assert message.id == 1


def test_reply_keyboard_stays_replaced_after_the_bot_that_replaced_it_removes_its_own():
    first, second = 500, 600
    removed = make_message(3, "Bye", reply_markup=types.ReplyKeyboardHide(), from_id=types.PeerUser(second))
    recent = [removed, keyboard_of(second, 2, "Vote"), keyboard_of(first, 1, "Join")]

    for label in ("Join", "Vote"):
        with pytest.raises(AgentgError) as error:
            locate(recent, None, label)
        assert error.value.code == "button_not_found"


def group_keyboard(message_id: int, label: str, selective: bool, mentioned: bool = False):
    button = types.KeyboardButton(label, types.ButtonTypeDefault())
    markup = types.ReplyKeyboardMarkup(rows=[types.KeyboardButtonRow([button])], selective=selective)
    message = make_message(message_id, "Choose", reply_markup=markup, mentioned=mentioned)
    message.peer_id = message._chat_peer = types.PeerChat(77)
    return with_buttons(message, [button])


def test_keyboard_a_group_bot_shows_to_someone_else_is_neither_pressed_nor_a_replacement():
    for_another = group_keyboard(3, "Their move", selective=True)
    for_everyone = group_keyboard(2, "Join", selective=False)

    with pytest.raises(AgentgError) as error:
        locate([for_another, for_everyone], None, "Their move")
    message, _ = locate([for_another, for_everyone], None, "Join")

    assert error.value.code == "button_not_found"
    assert message.id == 2


def test_keyboard_a_group_bot_shows_to_the_account_or_in_a_private_chat_is_pressed():
    for_the_account = group_keyboard(3, "Your move", selective=True, mentioned=True)
    selective = types.ReplyKeyboardMarkup(
        rows=[types.KeyboardButtonRow([types.KeyboardButton("Menu", types.ButtonTypeDefault())])],
        selective=True,
    )
    private = with_buttons(make_message(4, "Choose", reply_markup=selective), selective.rows[0].buttons)

    in_group, _ = locate([for_the_account, group_keyboard(2, "Join", selective=False)], None, "Your move")
    in_private, _ = locate([private], None, "Menu")

    assert (in_group.id, in_private.id) == (3, 4)


def test_inline_keyboard_of_an_older_message_stays_pressable():
    confirm = types.KeyboardInlineButton("Yes", types.InlineButtonTypeCallback(b"yes"))
    markup = types.ReplyInlineMarkup([types.KeyboardInlineButtonRow([confirm])])
    question = with_buttons(make_message(2, "Sure?", reply_markup=markup), [confirm])

    message, _ = locate([reply_keyboard(3, "Menu"), question, reply_keyboard(1, "Old")], None, "Yes")

    assert message.id == 2

from telethon.tl import types

from agentg.serialize import (
    serialize_callback_answer,
    serialize_entity,
    serialize_message,
    serialize_sent_code,
)
from tests.conftest import BOT_ID, SENT_AT, make_message


def test_inline_keyboard_lists_buttons_with_their_payload():
    markup = types.ReplyInlineMarkup(
        rows=[
            types.KeyboardInlineButtonRow(
                buttons=[
                    types.KeyboardInlineButton(
                        "Pay", types.InlineButtonTypeCallback(b"pay:42", requires_password=False)
                    ),
                    types.KeyboardInlineButton("Site", types.InlineButtonTypeUrl("https://example.com")),
                ]
            ),
            types.KeyboardInlineButtonRow(
                buttons=[types.KeyboardInlineButton("Raw", types.InlineButtonTypeCallback(b"\xff\x00"))]
            ),
        ]
    )
    message = make_message(7, "Choose", reply_markup=markup)

    data = serialize_message(message)

    assert data["inline_keyboard"] == [
        [
            {"text": "Pay", "type": "callback", "data": "pay:42"},
            {"text": "Site", "type": "url", "url": "https://example.com"},
        ],
        [{"text": "Raw", "type": "callback", "data_base64": "/wA="}],
    ]


def test_reply_keyboard_marks_plain_buttons_as_text():
    markup = types.ReplyKeyboardMarkup(
        rows=[
            types.KeyboardButtonRow(
                buttons=[
                    types.KeyboardButton("Menu", types.ButtonTypeDefault()),
                    types.KeyboardButton("Share phone", types.ButtonTypeRequestPhone()),
                ]
            )
        ],
        resize=True,
        placeholder="Pick one",
    )
    message = make_message(8, "Keyboard", reply_markup=markup)

    data = serialize_message(message)

    assert data["reply_keyboard"] == {
        "rows": [[{"text": "Menu", "type": "text"}, {"text": "Share phone", "type": "request_phone"}]],
        "resize": True,
        "placeholder": "Pick one",
    }


def test_message_keeps_text_formatting_edits_and_reply_target():
    message = make_message(
        9,
        "Total: 10",
        entities=[types.MessageEntityBold(offset=0, length=6)],
        edit_date=SENT_AT,
        reply_to=types.MessageReplyHeader(reply_to_msg_id=3),
    )

    data = serialize_message(message)

    assert data == {
        "id": 9,
        "date": "2026-12-03T12:00:00+00:00",
        "out": False,
        "sender": {"id": BOT_ID},
        "text": "Total: 10",
        "edit_date": "2026-12-03T12:00:00+00:00",
        "reply_to": 3,
        "entities": [{"type": "bold", "offset": 0, "length": 6}],
    }


def test_callback_answer_tells_silent_answer_from_no_answer():
    silent = types.messages.BotCallbackAnswer(cache_time=0)
    toast = types.messages.BotCallbackAnswer(cache_time=0, message="Saved", alert=False)

    assert serialize_callback_answer(None) == {"answered": False}
    assert serialize_callback_answer(silent) == {"answered": True}
    assert serialize_callback_answer(toast) == {"answered": True, "message": "Saved", "alert": False}


def test_sent_code_tells_where_the_code_went_and_the_fallback():
    in_app = types.auth.SentCode(
        type=types.auth.SentCodeTypeApp(length=5),
        phone_code_hash="hash",
        next_type=types.auth.CodeTypeSms(),
        timeout=60,
    )
    by_email = types.auth.SentCode(
        type=types.auth.SentCodeTypeEmailCode(email_pattern="j***@example.com", length=6),
        phone_code_hash="hash",
    )

    assert serialize_sent_code(in_app) == {
        "delivery": {"type": "app", "length": 5},
        "next_delivery": "sms",
        "resend_after": 60,
    }
    assert serialize_sent_code(by_email)["delivery"] == {
        "type": "email_code",
        "email_pattern": "j***@example.com",
        "length": 6,
    }


def test_user_phone_is_in_international_format():
    user = types.User(id=7, first_name="John", last_name="Doe", phone="10000000007")

    assert serialize_entity(user) == {"id": 7, "name": "John Doe", "phone": "+10000000007"}


def test_document_media_names_its_kind():
    voice = types.Document(
        id=1,
        access_hash=0,
        file_reference=b"",
        date=SENT_AT,
        mime_type="audio/ogg",
        size=10,
        dc_id=2,
        attributes=[types.DocumentAttributeAudio(duration=3, voice=True)],
    )
    message = make_message(5, media=types.MessageMediaDocument(document=voice))

    assert serialize_message(message)["media"] == {
        "type": "document",
        "kind": "voice",
        "mime_type": "audio/ogg",
        "size": 10,
    }


def test_dice_shows_what_it_rolled():
    message = make_message(5, media=types.MessageMediaDice(value=4, emoticon="🎲"))

    assert serialize_message(message)["media"] == {"type": "dice", "emoji": "🎲", "value": 4}

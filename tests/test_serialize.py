from telethon.extensions import BinaryReader
from telethon.tl import types
from telethon.tl.custom import InlineResult

from agentg.serialize import (
    serialize_callback_answer,
    serialize_entity,
    serialize_inline_result,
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


def test_reply_keyboard_marks_plain_buttons_as_text_and_carries_only_the_flags_the_bot_set():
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
    message = make_message(8, "Keyboard", reply_markup=BinaryReader(bytes(markup)).tgread_object())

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
        "entities": [{"type": "bold", "offset": 0, "length": 6, "text": "Total:"}],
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


def test_channel_that_sent_a_message_has_the_id_its_chat_goes_by():
    channel = types.Channel(id=77, title="News", photo=None, date=SENT_AT, username="news")
    group = types.Chat(id=55, title="Team", photo=None, participants_count=2, date=SENT_AT, version=1)

    assert serialize_entity(channel) == {"id": -1000000000077, "username": "news", "title": "News"}
    assert serialize_entity(group) == {"id": -55, "title": "Team"}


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


def test_poll_shows_its_question_options_and_votes():
    poll = types.Poll(
        id=1,
        hash=0,
        question=types.TextWithEntities("Lunch?", []),
        answers=[
            types.PollAnswer(types.TextWithEntities("Soup", []), b"0"),
            types.PollAnswer(types.TextWithEntities("Salad", []), b"1"),
        ],
        quiz=True,
    )
    results = types.PollResults(
        results=[
            types.PollAnswerVoters(option=b"0", voters=2, chosen=True),
            types.PollAnswerVoters(option=b"1", voters=1, correct=True),
        ],
        total_voters=3,
    )
    message = make_message(5, media=types.MessageMediaPoll(poll=poll, results=results))

    assert serialize_message(message)["media"] == {
        "type": "poll",
        "question": "Lunch?",
        "options": [
            {"text": "Soup", "voters": 2, "chosen": True},
            {"text": "Salad", "voters": 1, "correct": True},
        ],
        "total_voters": 3,
        "quiz": True,
    }


def test_poll_without_results_lists_only_the_option_texts():
    poll = types.Poll(
        id=1,
        hash=0,
        question=types.TextWithEntities("Lunch?", []),
        answers=[types.PollAnswer(types.TextWithEntities("Soup", []), b"0")],
    )
    message = make_message(5, media=types.MessageMediaPoll(poll=poll, results=types.PollResults()))

    assert serialize_message(message)["media"] == {
        "type": "poll",
        "question": "Lunch?",
        "options": [{"text": "Soup"}],
    }


def test_location_venue_contact_and_invoice_carry_their_data():
    point = types.GeoPoint(long=37.62, lat=55.75, access_hash=0)
    venue = types.MessageMediaVenue(
        geo=point, title="Office", address="Main st 1", provider="", venue_id="", venue_type=""
    )
    contact = types.MessageMediaContact(
        phone_number="+10000000001", first_name="Test", last_name="User", vcard="", user_id=42
    )
    invoice = types.MessageMediaInvoice(
        title="Pro plan", description="One month", currency="USD", total_amount=499, start_param="", test=True
    )

    media = [
        serialize_message(make_message(5, media=item))["media"]
        for item in (types.MessageMediaGeo(geo=point), venue, contact, invoice)
    ]

    assert media == [
        {"type": "geo", "latitude": 55.75, "longitude": 37.62},
        {"type": "venue", "latitude": 55.75, "longitude": 37.62, "title": "Office", "address": "Main st 1"},
        {"type": "contact", "phone": "+10000000001", "name": "Test User", "user_id": 42},
        {
            "type": "invoice",
            "title": "Pro plan",
            "description": "One month",
            "currency": "USD",
            "total_amount": 499,
            "test": True,
        },
    ]


def test_service_message_action_carries_its_fields():
    added = types.MessageService(
        id=7,
        peer_id=types.PeerChannel(77),
        date=SENT_AT,
        action=types.MessageActionChatAddUser(users=[500, 501]),
    )
    pinned = types.MessageService(
        id=8, peer_id=types.PeerChannel(77), date=SENT_AT, action=types.MessageActionPinMessage()
    )

    timer = types.MessageService(
        id=9, peer_id=types.PeerChannel(77), date=SENT_AT, action=types.MessageActionSetMessagesTTL(period=60)
    )

    assert serialize_message(added)["action"] == {"type": "chat_add_user", "users": [500, 501]}
    assert serialize_message(pinned)["action"] == {"type": "pin_message"}
    assert serialize_message(timer)["action"] == {"type": "set_messages_ttl", "period": 60}


def test_entity_text_is_right_after_emoji_that_shift_the_offsets():
    link = types.MessageEntityTextUrl(offset=10, length=4, url="https://example.com")
    message = make_message(1, "✅ Done 👍 link", entities=[link])

    assert serialize_message(message)["entities"][0]["text"] == "link"


def test_forwarded_album_message_in_a_topic_says_where_it_belongs():
    forwarded = make_message(
        7,
        "photo",
        fwd_from=types.MessageFwdHeader(date=SENT_AT, from_id=types.PeerChannel(1234), channel_post=55),
        grouped_id=900,
        noforwards=True,
        reply_to=types.MessageReplyHeader(reply_to_msg_id=3, forum_topic=True),
    )
    answer = make_message(
        8, "ok", reply_to=types.MessageReplyHeader(reply_to_msg_id=7, reply_to_top_id=3, forum_topic=True)
    )

    data = serialize_message(forwarded)

    assert data["forward"] == {"from_id": -1000000001234, "message_id": 55, "date": SENT_AT.isoformat()}
    assert (data["media_group_id"], data["protected"], data["topic"]) == (900, True, 3)
    assert "reply_to" not in data
    assert (serialize_message(answer)["reply_to"], serialize_message(answer)["topic"]) == (7, 3)


LINK_PREVIEW = types.MessageMediaWebPage(
    types.WebPage(
        id=1,
        url="https://example.com",
        display_url="example.com",
        hash=0,
        photo=types.Photo(
            id=1,
            access_hash=1,
            file_reference=b"",
            date=SENT_AT,
            sizes=[types.PhotoSize("x", 90, 90, 5000)],
            dc_id=2,
        ),
    )
)


def test_link_preview_is_not_a_file():
    message = make_message(1, "see https://example.com", media=LINK_PREVIEW)

    assert serialize_message(message)["media"] == {"type": "web_page", "url": "https://example.com"}


def test_inline_results_with_media_are_told_apart_by_what_they_hold():
    clip = types.WebDocument("https://example.com/cat.mp4", 0, 52000, "video/mp4", [])
    found = types.BotInlineResult(
        id="7", type="gif", send_message=types.BotInlineMessageMediaAuto(message=""), content=clip
    )

    assert serialize_inline_result(InlineResult(None, found)) == {
        "id": "7",
        "type": "gif",
        "content_url": "https://example.com/cat.mp4",
        "mime_type": "video/mp4",
        "size": 52000,
    }

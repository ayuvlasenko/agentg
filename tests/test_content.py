import asyncio

import pytest
from telethon.tl import types

from agentg import content


class Poster:
    def __init__(self):
        self.calls = []

    async def send_message(self, peer, text, **options):
        self.calls.append(("message", text, options))

    async def send_file(self, peer, file, **options):
        self.calls.append(("file", file, options))

    async def get_me(self):
        return types.User(id=1, first_name="Test", phone="10000000001")


def post(message: dict) -> tuple:
    poster = Poster()
    asyncio.run(content.post(poster, "bot", message))
    return poster.calls[0]


@pytest.fixture
def photo(tmp_path):
    path = tmp_path / "photo.jpg"
    path.write_bytes(b"jpeg")
    return str(path)


def test_messages_that_can_be_sent(photo):
    for message in [
        {"text": "hi"},
        {"file": photo},
        {"file": photo, "kind": "document", "text": "the report"},
        {"location": [55.75, 37.62]},
        {"contact": True},
        {"dice": "🎲"},
        {"poll": {"question": "Lunch?", "options": ["Yes", "No"], "quiz": 1}},
    ]:
        assert content.problem(message) is None, message


@pytest.mark.parametrize(
    "message",
    [
        {},
        {"text": ""},
        {"dice": "🎲", "location": [0, 0]},
        {"dice": "🎲", "text": "roll"},
        {"kind": "voice", "text": "hi"},
        {"file": "missing.ogg"},
        {"location": [91, 0]},
        {"location": [55.75]},
        {"contact": "+10000000001"},
        {"poll": {"question": "Lunch?", "options": ["Yes"]}},
        {"poll": {"question": "Lunch?", "options": ["Yes", "No"], "quiz": 2}},
        {"text": "hi", "color": "red"},
    ],
)
def test_messages_that_cannot_be_sent_are_explained(message):
    assert content.problem(message)


def test_album_takes_two_to_ten_existing_files_and_only_the_document_kind(photo):
    assert content.problem({"file": [photo, photo], "kind": "document", "text": "trip"}) is None
    assert content.problem({"file": [photo]}) == "an album holds 2 to 10 files"
    assert content.problem({"file": [photo] * 11}) == "an album holds 2 to 10 files"
    assert "cannot go in an album" in content.problem({"file": [photo, photo], "kind": "voice"})
    assert content.problem({"file": [photo, "missing.jpg"]}) == "no such file: missing.jpg"
    assert content.problem({"file": [photo, 5]}) == "no such file: 5"


def test_album_goes_in_one_call_with_the_caption_once(photo):
    kind, files, options = post({"file": [photo, photo], "text": "trip"})

    assert (kind, files) == ("file", [photo, photo])
    assert options["caption"] == "trip"


def test_sticker_file_goes_as_a_sticker_without_caption(photo):
    assert content.problem({"file": photo, "kind": "sticker", "text": "hi"}) == "a sticker takes no caption"

    _, _, options = post({"file": photo, "kind": "sticker"})

    assert options["force_document"] is True
    assert isinstance(options["attributes"][0], types.DocumentAttributeSticker)


def test_voice_file_is_sent_as_a_voice_note_with_its_caption(photo):
    kind, file, options = post({"file": photo, "kind": "voice", "text": "listen"})

    assert (kind, file) == ("file", photo)
    assert options["voice_note"] is True
    assert options["caption"] == "listen"
    assert options["parse_mode"] is None


def test_location_is_sent_with_latitude_and_longitude_in_place():
    _, media, _ = post({"location": [55.75, 37.62]})

    assert media == types.InputMediaGeoPoint(types.InputGeoPoint(lat=55.75, long=37.62))


def test_contact_is_the_accounts_own():
    _, media, _ = post({"contact": True})

    assert (media.phone_number, media.first_name) == ("10000000001", "Test")


def test_quiz_marks_its_correct_option():
    _, media, _ = post({"poll": {"question": "2 + 2?", "options": ["3", "4"], "quiz": 1}})

    assert media.poll.quiz is True
    assert media.correct_answers == [1]
    assert [answer.text.text for answer in media.poll.answers] == ["3", "4"]


def test_plain_text_is_sent_without_markdown_parsing():
    kind, text, options = post({"text": "*not bold*"})

    assert (kind, text, options["parse_mode"]) == ("message", "*not bold*", None)

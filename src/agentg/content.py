import math
import random
from pathlib import Path

from telethon import TelegramClient
from telethon.tl import types
from telethon.tl.custom import Message

MEDIA = ("file", "location", "contact", "dice", "poll")
CONTENT_KEYS = {"text", "kind", *MEDIA}
KINDS = ("document", "voice", "video_note", "sticker")
KIND_OPTIONS = {
    None: {},
    "document": {"force_document": True},
    "voice": {"voice_note": True},
    "video_note": {"video_note": True},
    "sticker": {
        "force_document": True,
        "attributes": [types.DocumentAttributeSticker(alt="", stickerset=types.InputStickerSetEmpty())],
    },
}
POLL_KEYS = {"question", "options", "quiz"}
ALBUM_SIZE = (2, 10)
TELEGRAM_INT_MAX = 2**31 - 1


def problem(content: dict) -> str | None:
    unknown = sorted(set(content) - CONTENT_KEYS)
    if unknown:
        return f"unknown keys: {', '.join(unknown)}"
    media = [key for key in MEDIA if key in content]
    if len(media) > 1:
        return "send one of a file, a location, a contact, a dice or a poll"
    if not media and not is_text(content.get("text")):
        return "nothing to send: give a text, a file, a location, a contact, a dice or a poll"
    if "text" in content and not is_text(content["text"]):
        return "the text must be a non-empty string"
    if "text" in content and media and media != ["file"]:
        return f"a {media[0]} takes no text; only a file takes one, as its caption"
    if "kind" in content and "file" not in content:
        return "a kind needs a file"
    if content.get("kind", KINDS[0]) not in KINDS:
        return f"the kind must be one of: {', '.join(KINDS)}"
    if content.get("kind") == "sticker" and "text" in content:
        return "a sticker takes no caption"
    return _media_problem(content, media[0]) if media else None


def _media_problem(content: dict, media: str) -> str | None:
    value = content[media]
    if media == "file":
        return _files_problem(value, content.get("kind"))
    if media == "location" and not is_location(value):
        return "the location must be [latitude, longitude] in degrees"
    if media == "contact" and value is not True:
        return "contact must be true: it shares the account's own contact"
    if media == "dice" and not is_text(value):
        return "the dice must be an emoji such as 🎲"
    if media == "poll":
        return _poll_problem(value)
    return None


def _files_problem(value: object, kind: str | None) -> str | None:
    if isinstance(value, list):
        smallest, largest = ALBUM_SIZE
        if not smallest <= len(value) <= largest:
            return f"an album holds {smallest} to {largest} files"
        if kind not in (None, "document"):
            return f"a {kind} cannot go in an album; only files of the document kind can"
    for path in value if isinstance(value, list) else [value]:
        if not (is_text(path) and Path(path).is_file()):
            return f"no such file: {path}"
    return None


def _poll_problem(poll: object) -> str | None:
    if not isinstance(poll, dict) or set(poll) - POLL_KEYS or not is_text(poll.get("question")):
        return 'the poll must be an object with "question", "options" and an optional "quiz"'
    options = poll.get("options")
    if not (isinstance(options, list) and len(options) >= 2 and all(is_text(option) for option in options)):
        return "the poll needs at least two non-empty options"
    quiz = poll.get("quiz")
    if "quiz" in poll and not (is_count(quiz) and quiz < len(options)):
        return "quiz must be the zero-based index of the correct option"
    return None


def is_text(value: object) -> bool:
    return isinstance(value, str) and value != ""


def is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def is_location(value: object) -> bool:
    if not (isinstance(value, list | tuple) and len(value) == 2):
        return False
    if not all(isinstance(part, int | float) and not isinstance(part, bool) for part in value):
        return False
    latitude, longitude = value
    finite = math.isfinite(latitude) and math.isfinite(longitude)
    return finite and abs(latitude) <= 90 and abs(longitude) <= 180


async def post(client: TelegramClient, peer, content: dict, reply_to: int | None = None) -> list[Message]:
    text = content.get("text", "")
    if "file" in content:
        options = KIND_OPTIONS[content.get("kind")]
        sent = await client.send_file(
            peer, content["file"], caption=text, parse_mode=None, reply_to=reply_to, **options
        )
        return sent if isinstance(sent, list) else [sent]
    media = await _input_media(client, content)
    if media is None:
        return [await client.send_message(peer, text, reply_to=reply_to, parse_mode=None)]
    return [await client.send_file(peer, media, reply_to=reply_to)]


async def _input_media(client: TelegramClient, content: dict) -> types.TypeInputMedia | None:
    if "location" in content:
        latitude, longitude = content["location"]
        return types.InputMediaGeoPoint(types.InputGeoPoint(lat=latitude, long=longitude))
    if "contact" in content:
        me = await client.get_me()
        return types.InputMediaContact(
            phone_number=me.phone, first_name=me.first_name or "", last_name=me.last_name or "", vcard=""
        )
    if "dice" in content:
        return types.InputMediaDice(content["dice"])
    if "poll" in content:
        return _poll_media(content["poll"])
    return None


def _poll_media(poll: dict) -> types.InputMediaPoll:
    answers = [types.InputPollAnswer(text=types.TextWithEntities(option, [])) for option in poll["options"]]
    quiz = poll.get("quiz")
    return types.InputMediaPoll(
        poll=types.Poll(
            id=random.getrandbits(63),
            question=types.TextWithEntities(poll["question"], []),
            answers=answers,
            hash=0,
            quiz=quiz is not None or None,
        ),
        correct_answers=None if quiz is None else [quiz],
    )

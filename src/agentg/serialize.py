import base64
import re
from datetime import datetime

from telethon import utils
from telethon.tl import types
from telethon.tl.custom import Dialog, InlineResult, Message
from telethon.tl.tlobject import TLObject

BUTTON_TYPE_PREFIXES = ("InlineButtonType", "ButtonType")
DOCUMENT_KINDS = {
    "voice": "voice",
    "video_note": "video_note",
    "sticker": "sticker",
    "gif": "animation",
    "video": "video",
    "audio": "audio",
}


WORD_START = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def snake_case(name: str) -> str:
    return WORD_START.sub("_", name).lower()


def type_name(obj: object, prefix: str) -> str:
    return snake_case(type(obj).__name__.removeprefix(prefix))


def iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def json_default(value: object) -> object:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, bytes):
        return base64.b64encode(value).decode()
    raise TypeError(f"Cannot serialize {type(value).__name__}")


def without_none(data: dict) -> dict:
    return {key: value for key, value in data.items() if value is not None}


def tl_fields(obj: object) -> dict:
    fields = {}
    for key, value in obj.to_dict().items():
        if key == "_" or value is None or value is False:
            continue
        if isinstance(value, bytes):
            try:
                fields[key] = value.decode()
            except UnicodeDecodeError:
                fields[f"{key}_base64"] = base64.b64encode(value).decode()
        else:
            fields[key] = value
    return fields


def serialize_entity(entity: object) -> dict:
    if isinstance(entity, types.User):
        name = " ".join(part for part in (entity.first_name, entity.last_name) if part)
        return without_none(
            {
                "id": entity.id,
                "username": entity.username,
                "name": name or None,
                "phone": f"+{entity.phone}" if entity.phone else None,
                "bot": True if entity.bot else None,
            }
        )
    return without_none(
        {
            "id": utils.get_peer_id(entity),
            "username": getattr(entity, "username", None),
            "title": getattr(entity, "title", None),
        }
    )


def serialize_chat(chat: types.Chat | types.Channel) -> dict:
    return without_none(
        {
            "id": utils.get_peer_id(chat),
            "title": chat.title,
            "type": "channel" if getattr(chat, "broadcast", False) else "group",
            "username": getattr(chat, "username", None),
        }
    )


def serialize_button(button: types.KeyboardButton | types.KeyboardInlineButton) -> dict:
    kind = type(button.type).__name__
    for prefix in BUTTON_TYPE_PREFIXES:
        kind = kind.removeprefix(prefix)
    return {
        "text": button.text,
        "type": "text" if kind == "Default" else snake_case(kind),
        **tl_fields(button.type),
    }


def serialize_markup(markup: types.TypeReplyMarkup) -> dict:
    match markup:
        case types.ReplyInlineMarkup():
            return {
                "inline_keyboard": [
                    [serialize_button(button) for button in row.buttons] for row in markup.rows
                ]
            }
        case types.ReplyKeyboardMarkup():
            keyboard = {
                "rows": [[serialize_button(button) for button in row.buttons] for row in markup.rows],
                "resize": markup.resize or None,
                "single_use": markup.single_use or None,
                "persistent": markup.persistent or None,
                "placeholder": markup.placeholder,
            }
            return {"reply_keyboard": without_none(keyboard)}
        case types.ReplyKeyboardHide():
            return {"reply_keyboard_removed": True}
        case types.ReplyKeyboardForceReply():
            return {"force_reply": without_none({"placeholder": markup.placeholder})}
    return {}


def has_file(message: Message) -> bool:
    return message.file is not None and not isinstance(message.media, types.MessageMediaWebPage)


def serialize_media(message: Message) -> dict | None:
    media = message.media
    if media is None:
        return None

    data = {"type": type_name(media, "MessageMedia")}
    if isinstance(media, types.MessageMediaDocument):
        kind = next((kind for attribute, kind in DOCUMENT_KINDS.items() if getattr(message, attribute)), None)
        data |= without_none({"kind": kind})
    if isinstance(media, types.MessageMediaDice):
        data |= {"emoji": media.emoticon, "value": media.value}
    if has_file(message):
        data |= without_none(
            {"name": message.file.name, "mime_type": message.file.mime_type, "size": message.file.size}
        )
    if isinstance(media, types.MessageMediaWebPage) and isinstance(media.webpage, types.WebPage):
        data["url"] = media.webpage.url
    return data | without_none(_media_details(media))


def _media_details(media: types.TypeMessageMedia) -> dict:
    match media:
        case types.MessageMediaPoll():
            return _poll(media.poll, media.results)
        case types.MessageMediaGeoLive():
            return _point(media.geo) | {"period": media.period, "heading": media.heading}
        case types.MessageMediaVenue():
            return _point(media.geo) | {"title": media.title, "address": media.address}
        case types.MessageMediaGeo():
            return _point(media.geo)
        case types.MessageMediaContact():
            name = " ".join(part for part in (media.first_name, media.last_name) if part)
            return {
                "phone": media.phone_number or None,
                "name": name or None,
                "user_id": media.user_id or None,
            }
        case types.MessageMediaInvoice():
            return {
                "title": media.title,
                "description": media.description or None,
                "currency": media.currency,
                "total_amount": media.total_amount,
                "test": media.test or None,
            }
    return {}


def _point(geo: types.TypeGeoPoint) -> dict:
    if not isinstance(geo, types.GeoPoint):
        return {}
    return {"latitude": geo.lat, "longitude": geo.long}


def _poll(poll: types.Poll, results: types.PollResults) -> dict:
    counted = {voters.option: voters for voters in results.results or []}
    options = []
    for answer in poll.answers:
        voters = counted.get(answer.option)
        option = {"text": answer.text.text}
        if voters is not None:
            option |= {
                "voters": voters.voters,
                "chosen": voters.chosen or None,
                "correct": voters.correct or None,
            }
        options.append(without_none(option))
    return {
        "question": poll.question.text,
        "options": options,
        "total_voters": results.total_voters,
        "closed": poll.closed or None,
        "quiz": poll.quiz or None,
        "solution": results.solution,
        "multiple_choice": poll.multiple_choice or None,
        "public_voters": poll.public_voters or None,
    }


def serialize_reactions(reactions: types.MessageReactions | None) -> list[dict] | None:
    if reactions is None:
        return None
    senders: dict[str, list[int]] = {}
    for recent in reactions.recent_reactions or []:
        senders.setdefault(str(_reaction(recent.reaction)), []).append(utils.get_peer_id(recent.peer_id))
    listed = [
        without_none(
            {
                **_reaction(counted.reaction),
                "count": counted.count,
                "chosen": counted.chosen_order is not None or None,
                "by": senders.get(str(_reaction(counted.reaction))),
            }
        )
        for counted in reactions.results
    ]
    return listed or None


def _reaction(reaction: types.TypeReaction) -> dict:
    match reaction:
        case types.ReactionEmoji():
            return {"emoji": reaction.emoticon}
        case types.ReactionCustomEmoji():
            return {"custom_emoji_id": reaction.document_id}
    return {"type": type_name(reaction, "Reaction")}


def serialize_action(action: types.TypeMessageAction) -> dict:
    data = {"type": type_name(action, "MessageAction")}
    for key in action.to_dict():
        value = _plain_value(getattr(action, key, None))
        if key != "_" and value is not None:
            data[key] = value
    return data


def _plain_value(value: object) -> object:
    if isinstance(value, types.PeerUser | types.PeerChat | types.PeerChannel):
        return utils.get_peer_id(value)
    if isinstance(value, list):
        items = [_plain_value(item) for item in value]
        return items if items and None not in items else None
    if value is False or isinstance(value, TLObject | bytes):
        return None
    return value


def serialize_inline_result(result: InlineResult) -> dict:
    message = result.message
    content = result.document
    data = {
        "id": result.result.id,
        "type": result.type,
        "title": result.title,
        "description": result.description,
        "url": result.url,
        "content_url": getattr(content, "url", None),
        "mime_type": getattr(content, "mime_type", None),
        "size": getattr(content, "size", None),
        "text": getattr(message, "message", None) or None,
    }
    markup = getattr(message, "reply_markup", None)
    if markup is not None:
        data |= serialize_markup(markup)
    return without_none(data)


def serialize_text_entity(entity: types.TypeMessageEntity, text: str) -> dict:
    return {"type": type_name(entity, "MessageEntity"), **tl_fields(entity), "text": text}


def _reply(header: types.TypeMessageReplyHeader | None) -> dict:
    if not isinstance(header, types.MessageReplyHeader):
        return {}
    if not header.forum_topic:
        return {"reply_to": header.reply_to_msg_id}
    if header.reply_to_top_id:
        return {"reply_to": header.reply_to_msg_id, "topic": header.reply_to_top_id}
    return {"topic": header.reply_to_msg_id}


def _forward(header: types.MessageFwdHeader | None) -> dict | None:
    if header is None:
        return None
    return without_none(
        {
            "from_id": utils.get_peer_id(header.from_id) if header.from_id else None,
            "from_name": header.from_name,
            "message_id": header.channel_post,
            "date": iso(header.date),
        }
    )


def serialize_message(message: Message) -> dict:
    sender = serialize_entity(message.sender) if message.sender else {"id": message.sender_id}
    data = {
        "id": message.id,
        "date": iso(message.date),
        "out": bool(message.out),
        "sender": sender,
        "text": message.message or "",
        "edit_date": iso(message.edit_date),
        **_reply(message.reply_to),
        "forward": _forward(message.fwd_from),
        "via_bot_id": message.via_bot_id,
        "media_group_id": message.grouped_id,
        "protected": message.noforwards or None,
        "action": serialize_action(message.action) if message.action else None,
        "entities": [serialize_text_entity(*found) for found in message.get_entities_text()] or None,
        "media": serialize_media(message),
        "reactions": serialize_reactions(message.reactions),
    }
    if message.reply_markup:
        data |= serialize_markup(message.reply_markup)
    return without_none(data)


def serialize_dialog(dialog: Dialog) -> dict:
    if dialog.is_user:
        kind = "bot" if dialog.entity.bot else "user"
    else:
        kind = "group" if dialog.is_group else "channel"
    return without_none(
        {
            "id": dialog.id,
            "name": dialog.name,
            "type": kind,
            "username": getattr(dialog.entity, "username", None),
            "unread": dialog.unread_count or None,
            "pinned": dialog.pinned or None,
            "archived": bool(dialog.folder_id) or None,
        }
    )


def serialize_sent_code(
    sent: types.auth.SentCode | types.auth.SentCodeSuccess | types.auth.SentCodePaymentRequired,
) -> dict:
    sent_type = getattr(sent, "type", None)
    next_type = getattr(sent, "next_type", None)
    return without_none(
        {
            "delivery": {"type": type_name(sent_type, "SentCodeType"), **tl_fields(sent_type)}
            if sent_type
            else None,
            "next_delivery": type_name(next_type, "CodeType") if next_type else None,
            "resend_after": getattr(sent, "timeout", None),
        }
    )


def serialize_callback_answer(answer: types.messages.BotCallbackAnswer | None) -> dict:
    if answer is None:
        return {"answered": False}
    return without_none(
        {"answered": True, "message": answer.message, "alert": answer.alert, "url": answer.url}
    )


def serialize_menu_button(button: types.TypeBotMenuButton | None) -> dict:
    match button:
        case types.BotMenuButton():
            return {"type": "web_app", "text": button.text, "url": button.url}
        case types.BotMenuButtonCommands():
            return {"type": "commands"}
    return {"type": "default"}

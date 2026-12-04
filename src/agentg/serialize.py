import base64
from datetime import datetime

from telethon import utils
from telethon.tl import types
from telethon.tl.custom import Dialog, Message

BUTTON_TYPE_PREFIXES = ("InlineButtonType", "ButtonType")
DOCUMENT_KINDS = {
    "voice": "voice",
    "video_note": "video_note",
    "sticker": "sticker",
    "gif": "animation",
    "video": "video",
    "audio": "audio",
}


def snake_case(name: str) -> str:
    return "".join(f"_{char.lower()}" if char.isupper() else char for char in name).lstrip("_")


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
            "id": entity.id,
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
                "resize": markup.resize,
                "single_use": markup.single_use,
                "persistent": markup.persistent,
                "placeholder": markup.placeholder,
            }
            return {"reply_keyboard": without_none(keyboard)}
        case types.ReplyKeyboardHide():
            return {"reply_keyboard_removed": True}
        case types.ReplyKeyboardForceReply():
            return {"force_reply": without_none({"placeholder": markup.placeholder})}
    return {}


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
    if message.file:
        data |= without_none(
            {"name": message.file.name, "mime_type": message.file.mime_type, "size": message.file.size}
        )
    if isinstance(media, types.MessageMediaWebPage) and isinstance(media.webpage, types.WebPage):
        data["url"] = media.webpage.url
    return data


def serialize_text_entity(entity: types.TypeMessageEntity) -> dict:
    return {"type": type_name(entity, "MessageEntity"), **tl_fields(entity)}


def serialize_message(message: Message) -> dict:
    sender = serialize_entity(message.sender) if message.sender else {"id": message.sender_id}
    data = {
        "id": message.id,
        "date": iso(message.date),
        "out": bool(message.out),
        "sender": sender,
        "text": message.message or "",
        "edit_date": iso(message.edit_date),
        "reply_to": getattr(message.reply_to, "reply_to_msg_id", None),
        "action": type_name(message.action, "MessageAction") if message.action else None,
        "entities": [serialize_text_entity(entity) for entity in message.entities or []] or None,
        "media": serialize_media(message),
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
        }
    )


def serialize_sent_code(sent: types.auth.TypeSentCode) -> dict:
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

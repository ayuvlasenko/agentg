from telethon import TelegramClient
from telethon.tl import functions

from agentg.serialize import serialize_entity, serialize_menu_button


async def bot_info(client: TelegramClient, bot) -> dict:
    full = await client(functions.users.GetFullUserRequest(bot))
    user = next(user for user in full.users if user.id == full.full_user.id)
    payload = {"user": serialize_entity(user), "about": full.full_user.about}

    info = full.full_user.bot_info
    if user.bot:
        payload |= {
            "can_join_groups": not user.bot_nochats,
            "can_read_all_group_messages": bool(user.bot_chat_history),
            "supports_inline_queries": user.bot_inline_placeholder is not None,
            "has_main_web_app": bool(user.bot_has_main_app),
        }
    if info is not None:
        payload["description"] = info.description
        payload["commands"] = [
            {"command": command.command, "description": command.description}
            for command in info.commands or []
        ]
        payload["menu_button"] = serialize_menu_button(info.menu_button)
    return payload

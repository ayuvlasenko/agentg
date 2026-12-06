from telethon import TelegramClient, utils
from telethon.tl import functions, types

from agentg.errors import AgentgError

PLATFORM = "tdesktop"


async def main_app(client: TelegramClient, bot, start: str | None) -> dict:
    opened = await client(functions.messages.RequestMainWebViewRequest(bot, bot, PLATFORM, start_param=start))
    return {"web_view": opened.url}


async def menu_app(client: TelegramClient, bot) -> dict:
    full = await client(functions.users.GetFullUserRequest(bot))
    info = full.full_user.bot_info
    button = None if info is None else info.menu_button
    if not isinstance(button, types.BotMenuButton):
        raise AgentgError("no_menu_app", "The menu button of this bot opens no Mini App")
    opened = await client(
        functions.messages.RequestWebViewRequest(bot, bot, PLATFORM, from_bot_menu=True, url=button.url)
    )
    return {"web_view": opened.url}


async def named_app(client: TelegramClient, bot, short_name: str, start: str | None) -> dict:
    app = types.InputBotAppShortName(utils.get_input_user(bot), short_name)
    opened = await client(functions.messages.RequestAppWebViewRequest(bot, app, PLATFORM, start_param=start))
    return {"web_view": opened.url}


async def button_app(client: TelegramClient, peer, bot, url: str) -> dict:
    opened = await client(functions.messages.RequestWebViewRequest(peer, bot, PLATFORM, url=url))
    return {"web_view": opened.url}


async def keyboard_app(client: TelegramClient, bot, url: str) -> dict:
    opened = await client(functions.messages.RequestSimpleWebViewRequest(bot, PLATFORM, url=url))
    return {"web_view": opened.url}

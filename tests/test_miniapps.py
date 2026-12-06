import asyncio
from types import SimpleNamespace

import pytest
from telethon.tl import functions, types

from agentg import miniapps
from agentg.errors import AgentgError

BOT = types.InputPeerUser(user_id=500, access_hash=7)


class Telegram:
    def __init__(self, menu_button):
        self.menu_button = menu_button
        self.requests = []

    async def __call__(self, request):
        self.requests.append(request)
        if isinstance(request, functions.users.GetFullUserRequest):
            bot_info = SimpleNamespace(menu_button=self.menu_button)
            return SimpleNamespace(full_user=SimpleNamespace(bot_info=bot_info))
        return SimpleNamespace(url="https://app.example.com/#tgWebAppData=signed")


def test_menu_app_opens_the_url_of_the_menu_button():
    telegram = Telegram(types.BotMenuButton("Order", "https://app.example.com/"))

    opened = asyncio.run(miniapps.menu_app(telegram, BOT))

    assert opened == {"web_view": "https://app.example.com/#tgWebAppData=signed"}
    assert (telegram.requests[-1].url, telegram.requests[-1].from_bot_menu) == (
        "https://app.example.com/",
        True,
    )


def test_menu_button_without_a_mini_app_is_reported():
    telegram = Telegram(types.BotMenuButtonCommands())

    with pytest.raises(AgentgError) as error:
        asyncio.run(miniapps.menu_app(telegram, BOT))

    assert error.value.code == "no_menu_app"


def test_main_and_named_apps_carry_the_start_parameter():
    telegram = Telegram(None)

    asyncio.run(miniapps.main_app(telegram, BOT, "promo"))
    asyncio.run(miniapps.named_app(telegram, BOT, "shop", "ref42"))

    main, named = telegram.requests
    assert main.start_param == "promo"
    assert (named.app.short_name, named.app.bot_id.user_id, named.start_param) == ("shop", 500, "ref42")

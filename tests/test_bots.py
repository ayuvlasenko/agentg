import asyncio
from types import SimpleNamespace

from telethon.tl import types

from agentg import bots

BOT = types.InputPeerUser(user_id=500, access_hash=7)


def full_user(user: types.User, bot_info=None) -> SimpleNamespace:
    async def telegram(request):
        return SimpleNamespace(
            users=[types.User(id=1, first_name="Someone else"), user],
            full_user=SimpleNamespace(id=user.id, about="Orders pizza", bot_info=bot_info),
        )

    return telegram


def test_bot_info_shows_what_the_bot_is_set_up_for_with_its_commands_and_menu_button():
    bot = types.User(
        id=500,
        first_name="Pizza",
        username="pizza_bot",
        bot=True,
        bot_nochats=True,
        bot_inline_placeholder="Search…",
        bot_has_main_app=True,
    )
    described = types.BotInfo(
        description="Send /order to begin",
        commands=[types.BotCommand("order", "Order a pizza")],
        menu_button=types.BotMenuButton("Open", "https://app.example.com/"),
    )

    info = asyncio.run(bots.bot_info(full_user(bot, described), BOT))

    assert info == {
        "user": {"id": 500, "username": "pizza_bot", "name": "Pizza", "bot": True},
        "about": "Orders pizza",
        "can_join_groups": False,
        "can_read_all_group_messages": False,
        "supports_inline_queries": True,
        "has_main_web_app": True,
        "description": "Send /order to begin",
        "commands": [{"command": "order", "description": "Order a pizza"}],
        "menu_button": {"type": "web_app", "text": "Open", "url": "https://app.example.com/"},
    }


def test_bot_info_of_a_user_has_no_bot_settings():
    person = types.User(id=500, first_name="Jane")

    info = asyncio.run(bots.bot_info(full_user(person), BOT))

    assert info == {"user": {"id": 500, "name": "Jane"}, "about": "Orders pizza"}

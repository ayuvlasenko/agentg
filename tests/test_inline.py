import asyncio
from types import SimpleNamespace

import pytest
from telethon.tl import types

from agentg import inline
from agentg.errors import AgentgError
from tests.conftest import make_message
from tests.test_clicks import BOT, Telegram


class InlineAnswers(list):
    next_offset = "20"
    switch_pm = types.InlineBotSwitchPM(text="Log in first", start_param="login")


class InlineBot(Telegram):
    def __init__(self):
        super().__init__()
        self.queries = []
        self.posted = []

    async def inline_query(self, bot, query, *, entity, offset):
        self.queries.append((query, offset))
        return InlineAnswers(self.answer(title) for title in ("Soup", "Salad"))

    def answer(self, title: str):
        async def click(peer):
            self.posted.append(title)
            return make_message(11, title, out=True, via_bot_id=500)

        markup = types.ReplyInlineMarkup(
            [
                types.KeyboardInlineButtonRow(
                    [types.KeyboardInlineButton("Order", types.InlineButtonTypeCallback(b"o"))]
                )
            ]
        )
        return SimpleNamespace(
            result=SimpleNamespace(id=title.lower()),
            type="article",
            title=title,
            description=None,
            url=None,
            document=None,
            message=types.BotInlineMessageText(message=f"I want {title}", reply_markup=markup),
            click=click,
        )


def test_inline_results_are_listed_with_what_each_would_send():
    chat = InlineBot()

    page = asyncio.run(inline.inline_results(chat, "chat", BOT, "lunch", None))

    assert chat.queries == [("lunch", None)]
    assert page["results"][1] == {
        "index": 1,
        "id": "salad",
        "type": "article",
        "title": "Salad",
        "text": "I want Salad",
        "inline_keyboard": [[{"text": "Order", "type": "callback", "data": "o"}]],
    }
    assert (page["more"], page["next"]) == (True, "20")
    assert page["switch_pm"] == {"text": "Log in first", "start_param": "login"}


def test_picked_inline_result_is_sent_and_a_missing_one_is_an_error():
    chat = InlineBot()

    payload = asyncio.run(inline.send_inline_result(chat, "chat", BOT, "lunch", 1, None))
    with pytest.raises(AgentgError) as error:
        asyncio.run(inline.send_inline_result(chat, "chat", BOT, "lunch", 2, None))

    assert chat.posted == ["Salad"]
    assert (payload["sent"]["text"], payload["sent"]["via_bot_id"]) == ("Salad", 500)
    assert error.value.code == "result_not_found"

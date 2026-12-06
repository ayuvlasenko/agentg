from telethon import TelegramClient
from telethon.tl.custom import Message

from agentg.errors import AgentgError
from agentg.reaction import Waiting, send_and_observe
from agentg.serialize import serialize_inline_result


async def inline_results(client: TelegramClient, peer, bot, query: str, offset: str | None) -> dict:
    results = await client.inline_query(bot, query, entity=peer, offset=offset)
    payload = {
        "results": [
            {"index": index, **serialize_inline_result(result)} for index, result in enumerate(results)
        ],
        "more": bool(results.next_offset),
    }
    if results.next_offset:
        payload["next"] = results.next_offset
    if results.switch_pm is not None:
        payload["switch_pm"] = {"text": results.switch_pm.text, "start_param": results.switch_pm.start_param}
    return payload


async def send_inline_result(
    client: TelegramClient,
    peer,
    bot,
    query: str,
    pick: int,
    waiting: Waiting | None,
    offset: str | None = None,
    watch=None,
) -> dict:
    async def post_result() -> list[Message]:
        results = await client.inline_query(bot, query, entity=peer, offset=offset)
        if pick >= len(results):
            raise AgentgError(
                "result_not_found",
                f"The bot returned {len(results)} results, so there is no result {pick}",
                results=len(results),
            )
        return [await results[pick].click(peer)]

    return await send_and_observe(client, peer, post_result, waiting, watch)

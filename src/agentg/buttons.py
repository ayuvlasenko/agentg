from dataclasses import dataclass

from telethon import TelegramClient
from telethon.tl import types
from telethon.tl.custom import Message, MessageButton

from agentg.errors import AgentgError, option_name
from agentg.serialize import serialize_button
from agentg.watch import SNAPSHOT_SIZE

CLICKABLE_TYPES = (
    types.InlineButtonTypeCallback,
    types.InlineButtonTypeGame,
    types.InlineButtonTypeUrl,
    types.ButtonTypeDefault,
    types.ButtonTypeRequestPhone,
    types.ButtonTypeRequestGeoLocation,
    types.ButtonTypeRequestPeer,
    types.ButtonTypeSimpleWebView,
    types.InlineButtonTypeUrlAuth,
    types.InlineButtonTypeCopy,
    types.InlineButtonTypeUserProfile,
    types.InlineButtonTypeSwitchInline,
    types.InlineButtonTypeWebView,
)
REPLY_KEYBOARDS = (types.ReplyKeyboardMarkup, types.ReplyKeyboardHide)


@dataclass(frozen=True)
class ButtonSelector:
    text: str | None = None
    position: tuple[int, int] | None = None
    data: str | None = None

    def matches(self, button: MessageButton) -> bool:
        if self.text is not None:
            return button.text == self.text
        return button.data == self.data.encode()


async def locate_button(
    client: TelegramClient, peer, recent: list[Message], message_id: int | None, selector: ButtonSelector
) -> tuple[Message, MessageButton]:
    if message_id is not None:
        message = next((message for message in recent if message.id == message_id), None)
        message = message or await client.get_messages(peer, ids=message_id)
        if message is None:
            raise AgentgError("message_not_found", f"Message {message_id} does not exist in this chat")
        rows = await message.get_buttons()
        if not rows:
            raise AgentgError("no_buttons", f"Message {message_id} has no buttons")
        return message, find_button(rows, selector)

    newest_rows = None
    replaced = _replaced_keyboards(recent)
    for message in recent:
        skipped = message.id in replaced or _keyboard_of_others(message)
        rows = await message.get_buttons() if message.reply_markup and not skipped else None
        if not rows:
            continue
        newest_rows = newest_rows or rows
        try:
            return message, find_button(rows, selector)
        except AgentgError as error:
            if error.code != "button_not_found":
                raise
    raise AgentgError(
        "button_not_found",
        f"None of the last {SNAPSHOT_SIZE} messages has a matching button",
        newest_buttons=button_labels(newest_rows) if newest_rows else [],
    )


def find_button(rows: list[list[MessageButton]], selector: ButtonSelector) -> MessageButton:
    if selector.position is not None:
        row, column = selector.position
        if 0 <= row < len(rows) and 0 <= column < len(rows[row]):
            return _clickable(rows[row][column])
        raise AgentgError(
            "button_not_found", f"No button at row {row}, column {column}", buttons=button_labels(rows)
        )

    matches = [
        (row_index, column_index, button)
        for row_index, row in enumerate(rows)
        for column_index, button in enumerate(row)
        if selector.matches(button)
    ]
    if not matches:
        raise AgentgError("button_not_found", "No button matches", buttons=button_labels(rows))
    if len(matches) > 1:
        positions = [[row, column] for row, column, _ in matches]
        raise AgentgError(
            "button_ambiguous",
            f"Several buttons match. Give the position of one with {option_name('pos')}",
            positions=positions,
        )
    return _clickable(matches[0][2])


def button_labels(rows: list[list[MessageButton]]) -> list[list[str]]:
    return [[button.text for button in row] for row in rows]


def _clickable(button: MessageButton) -> MessageButton:
    if not isinstance(button.button.type, CLICKABLE_TYPES):
        raise AgentgError(
            "unsupported_button",
            "agentg cannot click this button type",
            button=serialize_button(button.button),
        )
    return button


def _replaced_keyboards(recent: list[Message]) -> set[int]:
    newer_sent, hidden_by, replaced = False, set(), set()
    for message in recent:
        if not isinstance(message.reply_markup, REPLY_KEYBOARDS) or _keyboard_of_others(message):
            continue
        if isinstance(message.reply_markup, types.ReplyKeyboardHide):
            hidden_by.add(message.sender_id)
            continue
        if newer_sent or message.sender_id in hidden_by:
            replaced.add(message.id)
        newer_sent = True
    return replaced


def _keyboard_of_others(message: Message) -> bool:
    markup = message.reply_markup
    selective = isinstance(markup, REPLY_KEYBOARDS) and bool(markup.selective)
    return selective and not message.is_private and not message.mentioned

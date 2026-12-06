from telethon.tl import types
from telethon.tl.custom import MessageButton

from agentg.errors import AgentgError, option
from agentg.serialize import serialize_button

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


def find_button(
    rows: list[list[MessageButton]],
    *,
    text: str | None = None,
    position: tuple[int, int] | None = None,
    data: str | None = None,
) -> MessageButton:
    if position is not None:
        row, column = position
        if 0 <= row < len(rows) and 0 <= column < len(rows[row]):
            return _clickable(rows[row][column])
        raise AgentgError(
            "button_not_found", f"No button at row {row}, column {column}", buttons=button_labels(rows)
        )

    matches = [
        (row_index, column_index, button)
        for row_index, row in enumerate(rows)
        for column_index, button in enumerate(row)
        if (button.text == text if text is not None else button.data == data.encode())
    ]
    if not matches:
        raise AgentgError("button_not_found", "No button matches", buttons=button_labels(rows))
    if len(matches) > 1:
        positions = [[row, column] for row, column, _ in matches]
        raise AgentgError(
            "button_ambiguous",
            f"Several buttons match. Give the position of one with {option('pos')}",
            positions=positions,
        )
    return _clickable(matches[0][2])


def _clickable(button: MessageButton) -> MessageButton:
    if not isinstance(button.button.type, CLICKABLE_TYPES):
        raise AgentgError(
            "unsupported_button",
            "agentg cannot click this button type",
            button=serialize_button(button.button),
        )
    return button


def button_labels(rows: list[list[MessageButton]]) -> list[list[str]]:
    return [[button.text for button in row] for row in rows]

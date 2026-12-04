from datetime import UTC, datetime

import pytest
from telethon.tl import types
from telethon.tl.custom import Message

BOT_ID = 500
SENT_AT = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("AGENTG_ACCOUNT", raising=False)
    return tmp_path


def make_message(message_id: int, text: str = "", **fields) -> Message:
    return Message(
        id=message_id,
        peer_id=types.PeerUser(BOT_ID),
        date=SENT_AT,
        message=text,
        **fields,
    )

import logging
import os
import select
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from telethon.tl import types
from telethon.tl.custom import Message

BOT_ID = 500
SENT_AT = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


def read_until(descriptor: int, marker: bytes, timeout: float) -> bytes:
    output = b""
    deadline = time.monotonic() + timeout
    while marker not in output and time.monotonic() < deadline:
        ready, _, _ = select.select([descriptor], [], [], 0.1)
        if ready:
            output += os.read(descriptor, 1024)
    return output


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.delenv("AGENTG_ACCOUNT", raising=False)
    return tmp_path


@pytest.fixture
def detached_log_handlers():
    yield
    logging.captureWarnings(False)
    for name in ("agentg", "telethon", "py.warnings"):
        logger = logging.getLogger(name)
        logger.propagate = True
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()


def make_message(message_id: int, text: str = "", **fields) -> Message:
    return Message(
        id=message_id,
        peer_id=types.PeerUser(BOT_ID),
        date=SENT_AT,
        message=text,
        **fields,
    )


def told(message: Message, pts: int | None = None, out: bool = False) -> SimpleNamespace:
    return SimpleNamespace(message=message, out=out, original_update=SimpleNamespace(pts=pts))


class AnswersByName:
    async def get_entity(self, peer):
        resolved = await self.get_input_entity(peer) if isinstance(peer, str) else peer
        if isinstance(resolved, types.InputPeerChannel):
            return types.Channel(
                id=resolved.channel_id, title="Group", photo=None, date=None, access_hash=resolved.access_hash
            )
        return types.User(id=resolved.user_id, access_hash=resolved.access_hash)

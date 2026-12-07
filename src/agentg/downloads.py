import asyncio
import tempfile
from pathlib import Path

from telethon import TelegramClient
from telethon.tl.custom import Message

from agentg import messages
from agentg.errors import AgentgError, option_name
from agentg.paths import downloads_dir
from agentg.serialize import has_file

DOWNLOAD_TIMEOUT = 300.0
WITH_FILE = messages.Wanted(
    has_file, "no_file", when_newest="has a file", when_named="has no file to download"
)


async def message_with_file(client: TelegramClient, peer, message_id: int | None) -> Message:
    return await messages.target(client, peer, message_id, WITH_FILE)


async def save_file(client: TelegramClient, message: Message, out: Path | None, timeout: float) -> Path:
    into_folder = out is None or out.is_dir()
    folder = (out or downloads_dir()) if into_folder else out.parent
    folder.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(dir=folder, prefix=".agentg-") as partial:
        try:
            saved = Path(await asyncio.wait_for(client.download_media(message, file=partial), timeout))
        except TimeoutError:
            raise AgentgError(
                "download_timeout",
                f"The file did not download within {timeout:g} seconds. "
                f"Allow more with {option_name('timeout')}",
                size=message.file.size,
            ) from None
        return saved.replace(_taken_free_path(folder / saved.name) if into_folder else out).resolve()


def _taken_free_path(path: Path) -> Path:
    candidate, number = path, 0
    while True:
        try:
            candidate.touch(exist_ok=False)
        except FileExistsError:
            number += 1
            candidate = path.with_stem(f"{path.stem} ({number})")
        else:
            return candidate

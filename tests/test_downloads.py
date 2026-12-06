import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path

from click.testing import CliRunner
from telethon.tl import types

from agentg import accounts, downloads, paths
from agentg import cli as cli_module
from agentg.accounts import Account
from agentg.cli import cli
from tests.conftest import SENT_AT, AnswersByName, make_message
from tests.test_serialize import LINK_PREVIEW

REPORT = types.Document(
    id=1,
    access_hash=0,
    file_reference=b"",
    date=SENT_AT,
    mime_type="application/pdf",
    size=7,
    dc_id=2,
    attributes=[types.DocumentAttributeFilename("report.pdf")],
)


class ChatWithFiles(AnswersByName):
    def __init__(self, seconds: float = 0):
        self.seconds = seconds
        self.messages = {
            5: make_message(5, "Your report", media=types.MessageMediaDocument(document=REPORT)),
            6: make_message(6, "No file here"),
            7: make_message(7, "Read https://example.com", media=LINK_PREVIEW),
        }

    async def get_input_entity(self, peer):
        return types.InputPeerUser(user_id=500, access_hash=0)

    async def get_messages(self, entity, *, ids=None, limit=None):
        if ids is not None:
            return self.messages.get(ids)
        return sorted(self.messages.values(), key=lambda message: -message.id)[:limit]

    async def download_media(self, message, file):
        target = Path(file) / message.file.name
        target.write_bytes(b"%PDF-")
        await asyncio.sleep(self.seconds)
        target.write_bytes(b"%PDF-1.")
        return str(target)


def downloading(monkeypatch, *args: str, seconds: float = 0):
    @asynccontextmanager
    async def fake_open_client(account, **options):
        yield ChatWithFiles(seconds)

    monkeypatch.setattr(cli_module, "open_client", fake_open_client)
    accounts.record_user(Account("alice"), types.User(id=1), "main")
    result = CliRunner().invoke(cli, ["download", "@bot", *args])
    return result.exit_code, result.stdout, result.stderr


def test_file_goes_to_the_downloads_folder_by_default(monkeypatch):
    exit_code, stdout, _ = downloading(monkeypatch, "5")

    payload = json.loads(stdout)
    assert exit_code == 0
    assert payload["path"] == str(paths.downloads_dir() / "report.pdf")
    assert payload["message_id"] == 5
    assert payload["media"] == {
        "type": "document",
        "name": "report.pdf",
        "mime_type": "application/pdf",
        "size": 7,
    }
    assert Path(payload["path"]).read_bytes() == b"%PDF-1."


def test_newest_message_with_a_file_is_taken_without_an_id(monkeypatch):
    exit_code, stdout, _ = downloading(monkeypatch)

    assert exit_code == 0
    assert json.loads(stdout)["message_id"] == 5


def test_out_file_is_overwritten_and_a_taken_name_in_a_folder_gets_a_number(monkeypatch, tmp_path):
    target = tmp_path / "copy.pdf"
    target.write_bytes(b"old")
    (tmp_path / "report.pdf").write_bytes(b"old")

    to_file = downloading(monkeypatch, "5", "--out", str(target))
    to_folder = downloading(monkeypatch, "5", "--out", str(tmp_path))

    assert to_file[0] == to_folder[0] == 0
    assert json.loads(to_file[1])["path"] == str(target)
    assert target.read_bytes() == b"%PDF-1."
    assert json.loads(to_folder[1])["path"] == str(tmp_path / "report (1).pdf")
    assert (tmp_path / "report.pdf").read_bytes() == b"old"


def test_two_downloads_of_one_name_into_a_folder_take_different_names(tmp_path):
    first = downloads._taken_free_path(tmp_path / "report.pdf")
    second = downloads._taken_free_path(tmp_path / "report.pdf")

    assert (first.name, second.name) == ("report.pdf", "report (1).pdf")


def test_slow_download_fails_with_a_timeout_and_leaves_nothing_behind(monkeypatch, tmp_path):
    folder = tmp_path / "files"
    folder.mkdir()

    exit_code, _, stderr = downloading(monkeypatch, "5", "--out", str(folder), "--timeout", "0.05", seconds=1)

    assert exit_code == 1
    assert json.loads(stderr)["error"] == "download_timeout"
    assert list(folder.iterdir()) == []


def test_message_without_a_file_or_missing_message_fails(monkeypatch):
    no_file = downloading(monkeypatch, "6")
    link_preview = downloading(monkeypatch, "7")
    missing = downloading(monkeypatch, "9")

    assert no_file[0] == link_preview[0] == missing[0] == 1
    assert json.loads(no_file[2])["error"] == json.loads(link_preview[2])["error"] == "no_file"
    assert json.loads(missing[2])["error"] == "message_not_found"

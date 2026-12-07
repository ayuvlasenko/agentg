import warnings
from contextlib import asynccontextmanager

import pytest
from click.testing import CliRunner
from telethon.tl import types

from agentg import accounts, locks, log, paths
from agentg import cli as cli_module
from agentg.accounts import Account
from agentg.cli import running
from agentg.errors import AgentgError

pytestmark = pytest.mark.usefixtures("detached_log_handlers")


def test_log_line_names_the_command_without_its_secrets():
    log.setup(["login", "john", "--code", "12345"])
    log.reveal()

    log.note("connected", account="john", took=0.6234, reason="two words", missing=None)

    content = paths.log_file().read_text()
    assert "12345" not in content
    assert "cmd=\"login john --code '***'\"" in content
    assert 'event=connected account=john took=0.62 reason="two words"\n' in content


@pytest.mark.parametrize("written", [["--api-hash", "0123abcd"], ["--api-hash=0123abcd"]])
def test_api_hash_stays_out_of_the_log_and_the_lock_record(written):
    log.setup(["app", "add", "main", "--api-id", "1", *written])
    log.reveal()
    account = Account("alice")

    log.note("app_added")
    with locks.locked(account):
        record = account.lock_file.read_text()

    assert "0123abcd" not in paths.log_file().read_text()
    assert "0123abcd" not in record
    assert "--api-id 1" in record


def test_large_log_moves_aside_when_a_command_starts(monkeypatch):
    monkeypatch.setattr(log, "ROTATE_BYTES", 10)
    path = paths.log_file()
    path.parent.mkdir(parents=True)
    path.write_text("old lines that exceed the limit\n")

    log.setup(["whoami"])

    assert path.with_suffix(".log.1").read_text() == "old lines that exceed the limit\n"
    assert path.read_text() == ""


def test_unusable_log_location_does_not_break_the_command(tmp_path, monkeypatch):
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("")
    monkeypatch.setenv("XDG_STATE_HOME", str(blocker))

    log.setup(["whoami"])
    log.note("start")


def test_sent_text_and_expected_texts_are_logged_with_the_command():
    log.setup(["send", "@bot", "my text", "--expect", "Welcome", "--expect-button=Pay"])
    log.reveal()

    log.note("sent", id=5)

    content = paths.log_file().read_text()
    assert "cmd=\"send @bot 'my text' --expect Welcome --expect-button=Pay\"" in content


def test_percent_sign_in_the_command_does_not_break_logging():
    log.setup(["send", "@bot", "100%"])
    log.reveal()

    log.note("sent", id=5)

    assert "event=sent id=5" in paths.log_file().read_text()


def test_lock_holder_record_shows_the_masked_command(tmp_path):
    log.setup(["login", "alice", "--code", "12345"])
    log.reveal()
    account = Account("alice")

    with locks.locked(account):
        record = account.lock_file.read_text()

    assert "12345" not in record
    assert "--code '***'" in record


def test_crashed_command_is_logged_with_a_failing_exit_code(monkeypatch):
    def crash():
        raise RuntimeError("boom")

    monkeypatch.setattr(cli_module, "cli", crash)
    monkeypatch.setattr("sys.argv", ["agentg", "whoami"])

    with pytest.raises(RuntimeError):
        cli_module.main()

    assert "event=end exit=1" in paths.log_file().read_text()


def test_start_line_names_only_the_subcommand_before_the_command_line_is_parsed():
    log.setup(["login", "alice", "--cod", "12345"])

    log.note("start")
    log.reveal()
    log.note("code_sent")

    lines = paths.log_file().read_text().splitlines()
    assert 'cmd="login" event=start' in lines[0]
    assert 'cmd="login alice --cod 12345" event=code_sent' in lines[1]


def test_command_line_that_click_rejects_never_reaches_the_log(monkeypatch):
    monkeypatch.setattr("sys.argv", ["agentg", "send", "@bot", "my secret", "--expct", "Menu"])

    with pytest.raises(SystemExit) as exit:
        cli_module.main()

    content = paths.log_file().read_text()
    assert exit.value.code == 2
    assert "my secret" not in content
    assert 'cmd="send" event=end exit=2' in content


@pytest.mark.parametrize(
    "arguments",
    [
        ["send", "@bot", "my secret", "--no-wait", "--expect", "Menu"],
        ["send", "@bot", "my secret", "--poll", "Lunch?"],
        ["inline", "@bot", "@gif", "my secret", "--no-wait"],
        ["vote", "@bot", "--retract", "--option", "1", "--expect", "my secret"],
        ["react", "@bot", "--expect", "my secret"],
        ["edit", "@bot", "5", "", "--expect", "my secret"],
        ["click", "@bot", "--expect", "my secret"],
        ["leave", "@chat", "--expect", "my secret"],
        ["wait", "@bot", "--expect", "my secret", "--expect-silence"],
        ["join", "@chat", "--expect", "my secret", "--expect-silence"],
        ["ban", "@chat", "@user", "--expect", "my secret", "--expect-silence"],
    ],
)
def test_command_line_that_a_command_rejects_itself_never_reaches_the_log(monkeypatch, arguments):
    monkeypatch.setattr("sys.argv", ["agentg", *arguments])

    with pytest.raises(SystemExit) as exit:
        cli_module.main()

    content = paths.log_file().read_text()
    assert exit.value.code == 2
    assert "my secret" not in content
    assert f'cmd="{arguments[0]}" event=end exit=2' in content


def test_send_logs_its_text_once_the_command_line_is_parsed():
    arguments = ["send", "@bot", "my text", "--timeout", "3"]
    log.setup(arguments)

    CliRunner().invoke(cli_module.cli, arguments)

    content = paths.log_file().read_text()
    assert "cmd=\"send @bot 'my text' --timeout 3\" event=error error=no_account" in content


class BrokenClient:
    async def get_me(self):
        return {}["user"]


@pytest.mark.parametrize("raised", [None, AgentgError("no_account", "No account is logged in.")])
def test_an_error_nobody_foresaw_leaves_its_traceback_in_the_log(monkeypatch, raised):
    @asynccontextmanager
    async def fake_open_client(account, **options):
        if raised is not None:
            raise raised
        yield BrokenClient()

    monkeypatch.setattr(running, "open_client", fake_open_client)
    accounts.record_user(Account("alice"), types.User(id=1), "main")
    log.setup(["whoami"])

    result = CliRunner().invoke(cli_module.cli, ["whoami"])

    content = paths.log_file().read_text()
    assert result.exit_code == 1
    if raised is None:
        assert "event=traceback error=KeyError" in content
        assert "in get_me" in content
    else:
        assert "event=traceback" not in content


def test_library_warnings_go_to_the_log_instead_of_stderr(capsys):
    log.setup(["send", "@bot", "--file", "voice.ogg"])

    warnings.warn("invalid character in URL-safe Base64", FutureWarning, stacklevel=1)

    assert capsys.readouterr().err == ""
    assert "invalid character in URL-safe Base64" in paths.log_file().read_text()

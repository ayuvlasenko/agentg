import logging
import warnings

import pytest

from agentg import log


@pytest.fixture(autouse=True)
def detached_handlers():
    yield
    logging.captureWarnings(False)
    for name in ("agentg", "telethon", "py.warnings"):
        logger = logging.getLogger(name)
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()


def test_log_line_names_the_command_without_its_secrets():
    log.setup(["login", "john", "--code", "12345"])
    log.reveal()

    log.note("connected", account="john", took=0.6234, reason="two words", missing=None)

    content = log.log_file().read_text()
    assert "12345" not in content
    assert "cmd=\"login john --code '***'\"" in content
    assert 'event=connected account=john took=0.62 reason="two words"\n' in content


def test_detail_lines_appear_only_in_debug_mode(monkeypatch):
    log.setup(["send", "@bot", "/start"])
    log.detail("change", text="hello")
    assert "event=change" not in log.log_file().read_text()

    monkeypatch.setenv("AGENTG_LOG", "debug")
    log.setup(["send", "@bot", "/start"])
    log.detail("change", text="hello")
    assert "event=change text=hello" in log.log_file().read_text()


def test_large_log_moves_aside_when_a_command_starts(monkeypatch):
    monkeypatch.setattr(log, "ROTATE_BYTES", 10)
    path = log.log_file()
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


def test_sent_text_and_expected_texts_stay_out_of_the_command_field():
    log.setup(["send", "@bot", "my secret", "--expect", "Welcome", "--expect-button=Pay"])
    log.reveal("my secret")

    log.note("sent", id=5)

    content = log.log_file().read_text()
    assert "my secret" not in content and "Welcome" not in content
    assert "cmd=\"send @bot '***' --expect '***' '--expect-button=***'\"" in content


def test_every_repetition_of_an_expectation_or_poll_option_is_masked():
    log.setup(
        [
            "send",
            "@bot",
            "--poll",
            "Lunch?",
            "--option",
            "Soup",
            "--option=Salad",
            "--expect",
            "first",
            "--expect",
            "second",
        ]
    )
    log.reveal()

    log.note("sent", id=5)

    content = log.log_file().read_text()
    assert not any(value in content for value in ("Lunch?", "Soup", "Salad", "first", "second"))


def test_percent_sign_in_the_command_does_not_break_logging():
    log.setup(["send", "@bot", "100%"])
    log.reveal()

    log.note("sent", id=5)

    assert "event=sent id=5" in log.log_file().read_text()


def test_lock_holder_record_shows_the_masked_command(tmp_path):
    from agentg import accounts
    from agentg.accounts import Account

    log.setup(["login", "alice", "--code", "12345"])
    log.reveal()
    account = Account("alice")

    with accounts.locked(account):
        record = account.lock_file.read_text()

    assert "12345" not in record
    assert "--code '***'" in record


def test_crashed_command_is_logged_with_a_failing_exit_code(monkeypatch):
    from agentg import cli as cli_module

    def crash():
        raise RuntimeError("boom")

    monkeypatch.setattr(cli_module, "cli", crash)
    monkeypatch.setattr("sys.argv", ["agentg", "whoami"])

    with pytest.raises(RuntimeError):
        cli_module.main()

    assert "event=end exit=1" in log.log_file().read_text()


def test_start_line_names_only_the_subcommand_before_the_command_hides_its_text():
    log.setup(["send", "@bot", "my secret"])

    log.note("start")
    log.reveal("my secret")
    log.note("sent", id=5)

    lines = log.log_file().read_text().splitlines()
    assert 'cmd="send" event=start' in lines[0]
    assert "my secret" not in "\n".join(lines)


def test_command_line_that_click_rejects_never_reaches_the_log(monkeypatch):
    from agentg import cli as cli_module

    monkeypatch.setattr("sys.argv", ["agentg", "send", "@bot", "my secret", "--expct", "Menu"])

    with pytest.raises(SystemExit) as exit:
        cli_module.main()

    content = log.log_file().read_text()
    assert exit.value.code == 2
    assert "my secret" not in content
    assert 'cmd="send" event=end exit=2' in content


def test_send_masks_its_text_before_anything_is_logged():
    from click.testing import CliRunner

    from agentg.cli import cli

    arguments = ["send", "@bot", "my secret", "--no-wait", "--expect-button", "Pay"]
    log.setup(arguments)

    result = CliRunner().invoke(cli, arguments)

    assert result.exit_code == 2
    arguments = ["send", "@bot", "my secret", "--timeout", "3"]
    log.setup(arguments)
    CliRunner().invoke(cli, arguments)

    content = log.log_file().read_text()
    assert "my secret" not in content
    assert "cmd=\"send @bot '***' --timeout 3\" event=error error=no_account" in content


def test_library_warnings_go_to_the_log_instead_of_stderr(capsys):
    log.setup(["send", "@bot", "--file", "voice.ogg"])

    warnings.warn("invalid character in URL-safe Base64", FutureWarning, stacklevel=1)

    assert capsys.readouterr().err == ""
    assert "invalid character in URL-safe Base64" in log.log_file().read_text()

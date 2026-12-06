import json
import os
import pty
import shutil
import stat
import sys
import time
from contextlib import asynccontextmanager

import pytest
from click.testing import CliRunner
from telethon import errors, utils
from telethon.tl import types

from agentg import accounts
from agentg import cli as cli_module
from agentg.accounts import Account
from agentg.cli import cli
from agentg.errors import AgentgError
from tests.conftest import AnswersByName, make_message, read_until


def invoke(*args: str, input: str | None = None):
    result = CliRunner().invoke(cli, list(args), input=input)
    return result.exit_code, result.stdout, result.stderr


def add_app(name: str = "main", api_id: str = "123"):
    return invoke("app", "add", name, "--api-id", api_id, "--api-hash", "abc")


def test_app_commands_add_list_and_switch_the_default():
    first = add_app("main", "123")
    second = add_app("second", "456")

    default = invoke("app", "default", "second")
    removed = invoke("app", "remove", "main")
    exit_code, stdout, _ = invoke("app", "list")

    assert json.loads(first[1]) == {"app": "main", "api_id": 123, "default": True}
    assert json.loads(second[1]) == {"app": "second", "api_id": 456, "default": False}
    assert json.loads(default[1]) == {"default_app": "second"}
    assert json.loads(removed[1]) == {"removed": "main"}
    assert exit_code == 0
    assert json.loads(stdout) == {
        "apps": [{"name": "second", "api_id": 456, "default": True, "accounts": []}]
    }


def test_login_through_another_app_than_the_accounts_own_is_refused_before_connecting():
    add_app("main", "123")
    add_app("second", "456")
    accounts.record_user(Account("alice"), types.User(id=1), "main")

    exit_code, _, stderr = invoke("login", "alice", "--app", "second", "--phone", "+10000000001")

    assert exit_code == 1
    assert json.loads(stderr)["error"] == "app_mismatch"
    assert accounts.list_accounts()[0]["app"] == "main"


def test_an_empty_password_from_stdin_is_refused_before_any_login_step():
    alone = invoke("login", "alice", "--password-stdin", input="")
    with_code = invoke("login", "alice", "--code", "12345", "--password-stdin", input="\n")

    assert alone[0] == with_code[0] == 1
    assert json.loads(alone[2])["error"] == json.loads(with_code[2])["error"] == "empty_password"


def test_command_without_any_account_explains_how_to_log_in():
    exit_code, stdout, stderr = invoke("whoami")

    assert exit_code == 1
    assert stdout == ""
    assert json.loads(stderr)["error"] == "no_account"


class CodeRefusingClient:
    async def __call__(self, request):
        raise errors.AuthKeyUnregisteredError(request=request)

    async def send_code_request(self, phone):
        raise errors.PhoneNumberInvalidError(request=None)


def test_failed_first_login_step_leaves_no_account_and_passes_on_the_requested_app(monkeypatch):
    apps_requested = []

    @asynccontextmanager
    async def fake_open_login(account, requested_app, **options):
        apps_requested.append(requested_app)
        yield CodeRefusingClient(), accounts.login_app(account, requested_app)

    monkeypatch.setattr(cli_module, "open_login", fake_open_login)
    add_app("main", "123")
    add_app("second", "456")

    failed = invoke("login", "alice", "--phone", "+10000000001")
    retried = invoke("login", "alice", "--app", "second", "--phone", "+10000000001")

    assert failed[0] == retried[0] == 1
    assert json.loads(failed[2])["error"] == json.loads(retried[2])["error"] == "phone_number_invalid"
    assert apps_requested == [None, "second"]
    assert accounts.list_accounts() == []
    assert invoke("account", "default", "alice")[0] == 1


def test_api_id_beyond_what_telegram_accepts_is_refused():
    exit_code, _, stderr = add_app("main", str(2**31))

    assert exit_code == 2
    assert "--api-id" in stderr
    assert accounts.list_apps() == []


@pytest.mark.parametrize(
    ("given", "missing"), [(["--api-hash", "abc"], "--api-id"), (["--api-id", "123"], "--api-hash")]
)
def test_app_add_without_terminal_needs_both_options(given, missing):
    exit_code, _, stderr = invoke("app", "add", "main", *given)

    assert exit_code == 2
    assert f"Missing option '{missing}'" in stderr
    assert accounts.list_apps() == []


def run_in_terminal(*args: str) -> tuple[int, int]:
    pid, terminal = pty.fork()
    if pid == 0:
        os.execv(sys.executable, [sys.executable, "-c", "from agentg.cli import main; main()", *args])
    return pid, terminal


def exit_code_of(pid: int) -> int:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        finished, status = os.waitpid(pid, os.WNOHANG)
        if finished:
            return os.waitstatus_to_exitcode(status)
        time.sleep(0.05)
    os.kill(pid, 9)
    os.waitpid(pid, 0)
    raise AssertionError("agentg did not exit")


def test_app_add_on_a_terminal_prompts_for_the_credentials_and_hides_the_hash():
    pid, terminal = run_in_terminal("app", "add", "main")

    assert b"api_id:" in read_until(terminal, b"api_id:", timeout=10)
    os.write(terminal, b"0\n")
    assert b"api_id:" in read_until(terminal, b"api_id:", timeout=5)
    os.write(terminal, b"123\n")
    assert b"api_hash:" in read_until(terminal, b"api_hash:", timeout=5)
    os.write(terminal, b"0123abcd\n")
    output = read_until(terminal, b"}", timeout=5)

    assert exit_code_of(pid) == 0
    assert b"0123abcd" not in output
    assert json.loads(output[output.index(b"{") :]) == {"app": "main", "api_id": 123, "default": True}
    assert accounts.app_credentials("main") == accounts.App(123, "0123abcd")


def test_app_add_on_a_terminal_refuses_a_taken_name_before_prompting():
    add_app("main")
    pid, terminal = run_in_terminal("app", "add", "main", "--api-id", "456")

    output = read_until(terminal, b"}", timeout=10)

    assert exit_code_of(pid) == 1
    assert b"api_hash:" not in output
    assert json.loads(output[output.index(b"{") :])["error"] == "app_exists"


def test_login_without_terminal_needs_a_phone():
    add_app()

    exit_code, _, stderr = invoke("login", "alice")

    assert exit_code == 1
    assert json.loads(stderr)["error"] == "phone_required"
    assert accounts.list_accounts() == []


def test_session_copied_from_another_machine_is_refused_before_connecting():
    add_app()
    account = Account("alice")
    accounts.record_phone(account, "+10000000001", "main")
    accounts.sessions_dir().mkdir(parents=True)
    account.session_file.write_text("session")
    account.binding_file.write_text(json.dumps({"machine_id": "other", "hostname": "macbook"}))

    exit_code, _, stderr = invoke("whoami", "-a", "alice")

    assert exit_code == 3
    assert json.loads(stderr)["error"] == "session_foreign"


def test_removing_a_foreign_session_deletes_it_without_logging_out():
    account = Account("alice")
    accounts.record_phone(account, "+10000000001", "main")
    accounts.sessions_dir().mkdir(parents=True)
    account.session_file.write_text("session")

    exit_code, stdout, _ = invoke("account", "remove", "alice")

    assert exit_code == 0
    assert json.loads(stdout) == {"removed": "alice", "logged_out": False}
    assert not account.session_file.exists()


def test_click_needs_exactly_one_button_selector():
    exit_code, _, stderr = invoke("click", "@bot", "5", "--text", "Yes", "--pos", "0", "0")

    assert exit_code == 2
    assert "exactly one" in stderr


def test_chats_refuses_a_limit_below_one():
    exit_code, _, stderr = invoke("chats", "--limit", "0")

    assert exit_code == 2
    assert "Invalid value for '--limit'" in stderr


def test_negative_chat_id_is_taken_as_the_peer_not_as_an_option():
    add_app()
    account = Account("alice")
    accounts.record_phone(account, "+10000000001", "main")
    accounts.sessions_dir().mkdir(parents=True)
    account.session_file.write_text("session")

    exit_code, _, stderr = invoke("history", "-1001234567890", "-a", "alice")

    assert exit_code == 3
    assert json.loads(stderr)["error"] == "session_foreign"


def test_skill_install_copies_the_bundled_skill(tmp_path):
    exit_code, stdout, _ = invoke("skill", "install", "--skills-dir", str(tmp_path / "skills"))

    installed = tmp_path / "skills" / "agentg" / "SKILL.md"
    assert exit_code == 0
    assert json.loads(stdout) == {"installed": str(installed.parent)}
    assert installed.read_text().startswith("---\nname: agentg\n")


def install_homebrew_formula(prefix, monkeypatch):
    keg = prefix / "Cellar" / "agentg" / "0.3.0"
    (keg / "libexec").mkdir(parents=True)
    (keg / "share" / "agentg" / "skill").mkdir(parents=True)
    (prefix / "opt").mkdir()
    (prefix / "opt" / "agentg").symlink_to(keg)
    monkeypatch.setattr(sys, "prefix", str(keg / "libexec"))
    return prefix / "opt" / "agentg" / "share" / "agentg" / "skill"


def test_skill_install_under_homebrew_replaces_a_copy_with_a_link_to_the_formula(tmp_path, monkeypatch):
    target = tmp_path / "skills" / "agentg"
    invoke("skill", "install", "--skills-dir", str(tmp_path / "skills"))
    formula_skill = install_homebrew_formula(tmp_path / "homebrew", monkeypatch)

    exit_code, stdout, _ = invoke("skill", "install", "--skills-dir", str(tmp_path / "skills"))

    assert exit_code == 0
    assert json.loads(stdout) == {"installed": str(target), "linked_to": str(formula_skill)}
    assert target.readlink() == formula_skill


def test_skill_install_without_homebrew_replaces_a_link_to_the_formula_with_a_copy(tmp_path):
    target = tmp_path / "skills" / "agentg"
    formula_skill = tmp_path / "homebrew" / "opt" / "agentg" / "share" / "agentg" / "skill"
    formula_skill.mkdir(parents=True)
    target.parent.mkdir()
    target.symlink_to(formula_skill)

    exit_code, stdout, _ = invoke("skill", "install", "--skills-dir", str(tmp_path / "skills"))

    assert exit_code == 0
    assert json.loads(stdout) == {"installed": str(target)}
    assert not target.is_symlink()
    assert (target / "SKILL.md").is_file()
    assert list(formula_skill.iterdir()) == []


def test_skill_install_without_homebrew_copies_into_a_folder_the_user_linked(tmp_path):
    linked = tmp_path / "dotfiles" / "agentg"
    linked.mkdir(parents=True)
    (tmp_path / "skills").mkdir()
    (tmp_path / "skills" / "agentg").symlink_to(linked)

    exit_code, stdout, _ = invoke("skill", "install", "--skills-dir", str(tmp_path / "skills"))

    assert exit_code == 0
    assert json.loads(stdout) == {"installed": str(linked)}
    assert (linked / "SKILL.md").is_file()


def test_skill_remove_deletes_the_copy_and_forgets_the_folder(tmp_path):
    target = tmp_path / "skills" / "agentg"
    invoke("skill", "install", "--skills-dir", str(tmp_path / "skills"))

    exit_code, stdout, _ = invoke("skill", "remove", "--skills-dir", str(tmp_path / "skills"))

    assert exit_code == 0
    assert json.loads(stdout) == {"removed": str(target)}
    assert not target.exists()
    assert accounts.skill_folders() == []


def test_skill_remove_under_homebrew_deletes_the_link_and_keeps_the_formula(tmp_path, monkeypatch):
    target = tmp_path / "skills" / "agentg"
    formula_skill = install_homebrew_formula(tmp_path / "homebrew", monkeypatch)
    invoke("skill", "install", "--skills-dir", str(tmp_path / "skills"))

    exit_code, stdout, _ = invoke("skill", "remove", "--skills-dir", str(tmp_path / "skills"))

    assert exit_code == 0
    assert json.loads(stdout) == {"removed": str(target)}
    assert not target.is_symlink()
    assert formula_skill.is_dir()


def test_skill_remove_leaves_a_folder_that_skill_install_did_not_write_to(tmp_path):
    foreign = tmp_path / "projects" / "agentg"
    foreign.mkdir(parents=True)

    exit_code, _, stderr = invoke("skill", "remove", "--skills-dir", str(tmp_path / "projects"))

    assert exit_code == 1
    assert json.loads(stderr)["error"] == "skill_not_installed"
    assert foreign.is_dir()


def test_skill_update_installs_the_skill_again_into_every_folder_skill_install_wrote_to(tmp_path):
    claude, other = tmp_path / "claude", tmp_path / "other"
    for skills_dir in (claude, other):
        invoke("skill", "install", "--skills-dir", str(skills_dir))
    (other / "agentg" / "SKILL.md").write_text("an older skill")

    exit_code, stdout, _ = invoke("skill", "update")

    assert exit_code == 0
    assert sorted(json.loads(stdout)["updated"]) == [str(claude / "agentg"), str(other / "agentg")]
    assert (other / "agentg" / "SKILL.md").read_text() == (claude / "agentg" / "SKILL.md").read_text()
    assert "skill_outdated" not in json.loads(invoke("account", "list")[1])


def test_skill_update_installs_nothing_when_skill_install_was_never_run():
    exit_code, stdout, _ = invoke("skill", "update")

    assert exit_code == 0
    assert json.loads(stdout) == {"updated": []}


def test_skill_update_skips_a_folder_whose_skill_was_deleted_by_hand(tmp_path):
    kept, deleted = tmp_path / "kept", tmp_path / "deleted"
    for skills_dir in (kept, deleted):
        invoke("skill", "install", "--skills-dir", str(skills_dir))
    shutil.rmtree(deleted / "agentg")

    exit_code, stdout, _ = invoke("skill", "update")

    assert exit_code == 0
    assert json.loads(stdout) == {"updated": [str(kept / "agentg")]}
    assert not (deleted / "agentg").exists()


def test_skill_update_under_homebrew_replaces_a_copy_with_a_link_to_the_formula(tmp_path, monkeypatch):
    target = tmp_path / "skills" / "agentg"
    invoke("skill", "install", "--skills-dir", str(tmp_path / "skills"))
    formula_skill = install_homebrew_formula(tmp_path / "homebrew", monkeypatch)

    exit_code, stdout, _ = invoke("skill", "update")

    assert exit_code == 0
    assert json.loads(stdout) == {"updated": [str(target)]}
    assert target.readlink() == formula_skill


def test_run_reports_a_malformed_scenario(tmp_path):
    source = tmp_path / "scenario.json"
    source.write_text("{not json")

    exit_code, _, stderr = invoke("run", str(source))

    assert exit_code == 1
    assert json.loads(stderr)["error"] == "invalid_scenario"


def test_unreadable_scenario_file_is_reported_as_json():
    exit_code, stdout, stderr = invoke("run", "missing.json")

    assert exit_code == 1
    assert stdout == ""
    assert json.loads(stderr)["error"] == "invalid_scenario"


def test_no_wait_refuses_an_expectation_it_could_not_check():
    exit_code, _, stderr = invoke("send", "@bot", "hi", "--no-wait", "--expect", "menu")

    assert exit_code == 2
    assert "--no-wait does not take --expect" in stderr


def test_send_refuses_a_topic_together_with_a_reply():
    exit_code, _, stderr = invoke("send", "@group", "hi", "--topic", "7", "--reply-to", "40")

    assert exit_code == 2
    assert "--topic does not go with --reply-to" in stderr


def test_add_member_refuses_a_start_parameter_telegram_would_not_take():
    exit_code, stdout, stderr = invoke("add-member", "@group", "@bot", "--start", "two words")

    assert exit_code == 2
    assert stdout == ""
    assert "--start" in stderr


class LogOutClient:
    def __init__(self, confirmed: bool):
        self.confirmed = confirmed

    async def __call__(self, request):
        return None

    async def log_out(self):
        return self.confirmed


def remove_with_log_out(monkeypatch, confirmed: bool):
    @asynccontextmanager
    async def fake_open_client(account, **options):
        assert options["take_lock"] is False
        yield LogOutClient(confirmed)

    monkeypatch.setattr(cli_module, "open_client", fake_open_client)
    account = Account("alice")
    accounts.record_user(account, types.User(id=1), "main")
    accounts.sessions_dir().mkdir(parents=True)
    account.session_file.write_text("session")
    accounts.bind_session(account)
    return account, invoke("account", "remove", "alice")


def test_failed_log_out_keeps_the_session_for_a_retry(monkeypatch):
    account, (exit_code, _, stderr) = remove_with_log_out(monkeypatch, confirmed=False)

    assert exit_code == 1
    assert json.loads(stderr)["error"] == "logout_failed"
    assert account.session_file.exists()
    assert accounts.list_accounts()[0]["name"] == "alice"


def test_confirmed_log_out_removes_the_account_but_keeps_its_lock_file(monkeypatch):
    account, (exit_code, stdout, _) = remove_with_log_out(monkeypatch, confirmed=True)

    assert exit_code == 0
    assert json.loads(stdout) == {"removed": "alice", "logged_out": True}
    assert not account.session_file.exists()
    assert account.lock_file.exists()
    assert accounts.list_accounts() == []


def test_session_telegram_does_not_recognize_is_removed_without_a_log_out(monkeypatch):
    @asynccontextmanager
    async def unrecognized(account, **options):
        raise errors.AuthKeyNotFound
        yield

    monkeypatch.setattr(cli_module, "open_client", unrecognized)
    account = Account("alice")
    accounts.record_user(account, types.User(id=1), "main")
    accounts.sessions_dir().mkdir(parents=True)
    account.session_file.write_text("session")
    accounts.bind_session(account)

    exit_code, stdout, _ = invoke("account", "remove", "alice")

    assert exit_code == 0
    assert json.loads(stdout) == {"removed": "alice", "logged_out": False}
    assert not account.session_file.exists()


def test_leave_refuses_an_expectation_without_a_chat_to_watch():
    exit_code, _, stderr = invoke("leave", "@club", "--expect", "Bye")

    assert exit_code == 2
    assert "--watch" in stderr


def test_no_wait_refuses_a_chat_to_watch():
    exit_code, _, stderr = invoke("send", "-100123", "/play", "--no-wait", "--watch", "@bot")

    assert exit_code == 2
    assert "--no-wait does not take" in stderr


def test_send_needs_exactly_one_message():
    nothing = invoke("send", "@bot")
    caption_on_dice = invoke("send", "@bot", "roll", "--dice", "🎲")
    option_without_poll = invoke("send", "@bot", "--option", "Yes")

    assert nothing[0] == caption_on_dice[0] == option_without_poll[0] == 2
    assert "nothing to send" in nothing[2]
    assert "takes no text" in caption_on_dice[2]
    assert "--option and --quiz go with --poll" in option_without_poll[2]


def test_wait_durations_must_be_positive_finite_seconds():
    for option, value in [("--timeout", "nan"), ("--timeout", "inf"), ("--timeout", "0"), ("--settle", "-1")]:
        exit_code, _, stderr = invoke("send", "@bot", "/start", "--expect-silence", option, value)

        assert exit_code == 2
        assert f"Invalid value for '{option}'" in stderr


def test_repeated_file_options_make_an_album_and_a_single_one_a_file(tmp_path, monkeypatch):
    sent = []

    async def send_message(client, peer, message, waiting, reply_to=None, watch=None):
        sent.append(message)
        return {"sent": {"id": 1}}

    @asynccontextmanager
    async def fake_open_client(account, **options):
        yield ScenarioClient()

    monkeypatch.setattr(cli_module, "open_client", fake_open_client)
    monkeypatch.setattr(cli_module, "send_message", send_message)
    accounts.record_user(Account("alice"), types.User(id=1), "main")
    first, second = tmp_path / "a.jpg", tmp_path / "b.jpg"
    first.write_bytes(b"jpeg")
    second.write_bytes(b"jpeg")

    album = invoke("send", "@bot", "trip", "--file", str(first), "--file", str(second), "--no-wait")
    single = invoke("send", "@bot", "--file", str(first), "--no-wait")
    voice_album = invoke("send", "@bot", "--file", str(first), "--file", str(second), "--kind", "voice")

    assert album[0] == single[0] == 0
    assert sent == [{"text": "trip", "file": [str(first), str(second)]}, {"file": str(first)}]
    assert voice_album[0] == 2
    assert "cannot go in an album" in voice_album[2]


def test_an_empty_expectation_is_refused_instead_of_matching_anything():
    text = invoke("send", "@bot", "/start", "--expect", "")
    button = invoke("wait", "@bot", "--after", "1", "--expect-button", "")

    assert text[0] == button[0] == 2
    assert "need a text to look for" in text[2]
    assert "need a text to look for" in button[2]


def test_silence_does_not_go_with_an_expected_text():
    exit_code, _, stderr = invoke("send", "@bot", "/admin", "--expect-silence", "--expect", "Denied")

    assert exit_code == 2
    assert "--expect-silence does not go with" in stderr


class ScenarioClient(AnswersByName):
    async def get_input_entity(self, peer):
        if isinstance(peer, int) and peer < 0:
            return utils.get_input_peer(types.Chat(utils.resolve_id(peer)[0], "Group", None, 2, None, 0))
        return types.InputPeerUser(user_id=500, access_hash=0)

    async def get_peer_id(self, peer):
        return utils.get_peer_id(peer)

    async def get_messages(self, peer, limit):
        return []

    async def send_message(self, *args, **kwargs):
        raise AssertionError("the test patches the send action")


class RecordingClient(ScenarioClient):
    def __init__(self):
        self.peers = []

    async def get_input_entity(self, peer):
        self.peers.append(peer)
        return await super().get_input_entity(peer)

    async def get_entity(self, peer):
        if isinstance(peer, str):
            return await super().get_entity(await ScenarioClient.get_input_entity(self, peer))
        return await super().get_entity(peer)


def sending_through(monkeypatch, client, outcome: dict) -> list[dict]:
    sent = []

    async def send_message(client, peer, message, waiting, reply_to=None, watch=None):
        sent.append(message)
        return outcome

    @asynccontextmanager
    async def fake_open_client(account, **options):
        yield client

    monkeypatch.setattr(cli_module, "open_client", fake_open_client)
    monkeypatch.setattr(cli_module, "send_message", send_message)
    accounts.record_user(Account("alice"), types.User(id=1), "main")
    return sent


def test_an_unknown_flag_is_refused_instead_of_being_sent_as_the_text(monkeypatch):
    sent = sending_through(monkeypatch, ScenarioClient(), {"sent": {"id": 1}})

    misspelled = invoke("send", "@bot", "--expect-silense")
    after_a_file = invoke("send", "@bot", "--file", "README.md", "--spoiler")
    short = invoke("history", "@bot", "-x")

    assert misspelled[0] == after_a_file[0] == short[0] == 2
    assert "No such option '--expect-silense'" in misspelled[2]
    assert "No such option '--spoiler'" in after_a_file[2]
    assert "No such option '-x'" in short[2]
    assert sent == []


def test_negative_numbers_stay_values_and_a_text_after_double_dash_may_start_with_a_dash(monkeypatch):
    client = RecordingClient()
    sent = sending_through(monkeypatch, client, {"sent": {"id": 1}})

    located = invoke("send", "-100123", "--location", "-33.8", "-151.2", "--no-wait")
    attached = invoke("send", "@bot", "--location=55.75", "-37.62", "--no-wait")
    negative_text = invoke("send", "@bot", "-1.5", "--no-wait")
    dashed = invoke("send", "@bot", "--no-wait", "--", "-1 point")

    assert located[0] == attached[0] == negative_text[0] == dashed[0] == 0
    assert client.peers == [-100123, "@bot", "@bot", "@bot"]
    assert sent == [
        {"location": [-33.8, -151.2]},
        {"location": [55.75, -37.62]},
        {"text": "-1.5"},
        {"text": "-1 point"},
    ]


@pytest.mark.parametrize(("status", "expected_code"), [("no_reaction", 4), ("expectation_failed", 7)])
def test_a_failed_outcome_goes_to_stdout_with_its_exit_code(monkeypatch, status, expected_code):
    outcome = {"sent": {"id": 1}, "status": status, "changes": [], "last_id": 1}
    sending_through(monkeypatch, ScenarioClient(), outcome)

    exit_code, stdout, stderr = invoke("send", "@bot", "/start", "--expect", "Main menu")

    assert exit_code == expected_code
    assert json.loads(stdout) == outcome
    assert stderr == ""


@pytest.mark.parametrize(
    ("failing", "status", "expected_code"), [("/quiet", "no_reaction", 4), ("/flood", "flood_wait", 5)]
)
def test_run_exits_with_the_code_of_the_step_that_failed(
    tmp_path, monkeypatch, failing, status, expected_code
):
    async def send_message(client, peer, message, waiting, reply_to=None, watch=None):
        if message["text"] == "/flood":
            raise errors.FloodWaitError(request=None, capture=30)
        return {"status": "no_reaction" if message["text"] == "/quiet" else "ok", "changes": [], "last_id": 1}

    @asynccontextmanager
    async def fake_open_client(account, **options):
        yield ScenarioClient()

    monkeypatch.setattr(cli_module, "open_client", fake_open_client)
    monkeypatch.setattr(cli_module.scenario.actions, "send_message", send_message)
    accounts.record_user(Account("alice"), types.User(id=1), "main")
    source = tmp_path / "scenario.json"
    source.write_text(
        json.dumps({"peer": "@bot", "steps": [{"send": "/ok"}, {"send": failing}, {"send": "/ok"}]})
    )

    exit_code, stdout, _ = invoke("run", str(source))

    assert exit_code == expected_code
    assert [step["status"] for step in json.loads(stdout)["steps"]] == ["ok", status]


def test_run_opens_each_account_of_the_scenario_once_in_name_order(tmp_path, monkeypatch):
    opened = []

    @asynccontextmanager
    async def fake_open_client(account, **options):
        opened.append(account.name)
        yield ScenarioClient()

    async def send_message(client, peer, message, waiting, reply_to=None, watch=None):
        return {"status": "ok", "changes": [], "last_id": 1}

    monkeypatch.setattr(cli_module, "open_client", fake_open_client)
    monkeypatch.setattr(cli_module.scenario.actions, "send_message", send_message)
    for name in ("alice", "bob", "carol"):
        accounts.record_user(Account(name), types.User(id=len(name)), "main")
    source = tmp_path / "scenario.json"
    source.write_text(
        json.dumps({"peer": "@bot", "steps": [{"send": "/a", "as": "carol"}, {"send": "/b", "as": "bob"}]})
    )

    exit_code, stdout, _ = invoke("run", str(source))

    assert exit_code == 0
    assert opened == ["bob", "carol"]
    assert [step["do"]["as"] for step in json.loads(stdout)["steps"]] == ["carol", "bob"]


@pytest.mark.parametrize(
    ("command", "opened_with"),
    [
        (["send", "@bot", "hi", "--timeout", "40"], {"hold_seconds": 40.0, "receive_updates": True}),
        (["send", "@bot", "hi", "--no-wait"], {"hold_seconds": 0, "receive_updates": False}),
        (
            ["wait", "@bot", "--after", "5", "--timeout", "70"],
            {"hold_seconds": 70.0, "receive_updates": True},
        ),
        (["download", "@bot", "5", "--timeout", "90"], {"hold_seconds": 90.0, "receive_updates": False}),
    ],
)
def test_command_holds_its_account_for_its_timeout_and_listens_only_when_it_waits(
    monkeypatch, command, opened_with
):
    opened = []

    @asynccontextmanager
    async def fake_open_client(account, **options):
        opened.append(options)
        raise AgentgError("stopped_by_the_test", "the test only looks at how the client is opened")
        yield

    monkeypatch.setattr(cli_module, "open_client", fake_open_client)
    accounts.record_user(Account("alice"), types.User(id=1), "main")

    invoke(*command)

    assert opened == [opened_with]


def test_run_holds_its_accounts_for_the_time_its_steps_may_take(tmp_path, monkeypatch):
    deadlines = []

    @asynccontextmanager
    async def fake_open_client(account, **options):
        deadlines.append(json.loads(account.lock_file.read_text())["deadline"] - time.time())
        yield ScenarioClient()

    async def send_message(client, peer, message, waiting, reply_to=None, watch=None):
        return {"status": "ok", "changes": [], "last_id": 1}

    monkeypatch.setattr(cli_module, "open_client", fake_open_client)
    monkeypatch.setattr(cli_module.scenario.actions, "send_message", send_message)
    monkeypatch.setattr(accounts, "HOLD_MARGIN_SECONDS", 0)
    accounts.record_user(Account("alice"), types.User(id=1), "main")
    source = tmp_path / "scenario.json"
    steps = [{"send": "/a", "timeout": 100}, {"send": "/b", "timeout": 50}]
    source.write_text(json.dumps({"peer": "@bot", "steps": steps}))

    exit_code, _, _ = invoke("run", str(source))

    assert exit_code == 0
    assert [round(deadline, -1) for deadline in deadlines] == [150]


def test_run_waits_for_the_lock_of_every_account_it_acts_as(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts, "HOLD_MARGIN_SECONDS", 0)

    @asynccontextmanager
    async def fake_open_client(account, **options):
        yield ScenarioClient()

    monkeypatch.setattr(cli_module, "open_client", fake_open_client)
    for name in ("alice", "bob"):
        accounts.record_user(Account(name), types.User(id=len(name)), "main")
    source = tmp_path / "scenario.json"
    steps = [{"member": "@user"}, {"member": "@user", "as": "bob"}]
    source.write_text(json.dumps({"peer": "@bot", "steps": steps}))

    with accounts.locked(Account("bob"), hold_seconds=0.3):
        exit_code, _, stderr = invoke("run", str(source), "-a", "alice")

    assert exit_code == 6
    assert json.loads(stderr)["error"] == "account_busy"


class FiftyMessages(AnswersByName):
    async def get_input_entity(self, peer):
        return types.InputPeerUser(user_id=500, access_hash=0)

    async def get_peer_id(self, peer):
        return utils.get_peer_id(peer)

    async def get_messages(
        self, entity, *, limit, offset_id=0, min_id=0, max_id=0, reverse=False, search=None, from_user=None
    ):
        assert from_user is None, "Telegram ignores the sender filter in a private chat"
        ids = [
            message_id
            for message_id in range(1, 51)
            if message_id > min_id
            and (not max_id or message_id < max_id)
            and (reverse or not offset_id or message_id < offset_id)
            and (search is None or search in f"m{message_id}")
        ]
        ordered = ids if reverse else list(reversed(ids))
        return [self.message(message_id) for message_id in ordered[:limit]]

    def message(self, message_id: int):
        from_the_bot = message_id % 2 == 0 and message_id <= 46
        if from_the_bot:
            return make_message(message_id, f"m{message_id}")
        return make_message(message_id, f"m{message_id}", out=True, from_id=types.PeerUser(1))


def history_page(monkeypatch, *options: str) -> tuple[list[int], bool]:
    @asynccontextmanager
    async def fake_open_client(account, **settings):
        yield FiftyMessages()

    monkeypatch.setattr(cli_module, "open_client", fake_open_client)
    accounts.record_user(Account("alice"), types.User(id=1), "main")
    exit_code, stdout, _ = invoke("history", "@bot", *options)
    assert exit_code == 0
    page = json.loads(stdout)
    return [message["id"] for message in page["messages"]], page["more"]


def test_history_pages_back_with_before_and_forward_with_after(monkeypatch):
    newest = history_page(monkeypatch)
    previous = history_page(monkeypatch, "--before", "31")
    first = history_page(monkeypatch, "--before", "11")
    forward = history_page(monkeypatch, "--after", "0")
    last = history_page(monkeypatch, "--after", "40")
    between = history_page(monkeypatch, "--after", "10", "--before", "15")

    assert newest == (list(range(31, 51)), True)
    assert previous == (list(range(11, 31)), True)
    assert first == (list(range(1, 11)), False)
    assert forward == (list(range(1, 21)), True)
    assert last == (list(range(41, 51)), False)
    assert between == ([11, 12, 13, 14], False)


def test_history_search_pages_like_plain_history(monkeypatch):
    newest = history_page(monkeypatch, "--query", "m1", "--limit", "5")
    older = history_page(monkeypatch, "--query", "m1", "--limit", "5", "--before", "15")

    assert newest == ([15, 16, 17, 18, 19], True)
    assert older == ([10, 11, 12, 13, 14], True)


def test_history_of_one_sender_in_a_private_chat_reads_past_the_messages_of_the_other(monkeypatch):
    monkeypatch.setattr(cli_module.messages, "SCAN_SIZE", 3)

    newest = history_page(monkeypatch, "--from", "@bot", "--limit", "1")
    previous = history_page(monkeypatch, "--from", "@bot", "--limit", "2", "--before", "46")
    forward = history_page(monkeypatch, "--from", "@bot", "--after", "40")
    oldest = history_page(monkeypatch, "--from", "@bot", "--limit", "2", "--before", "5")
    in_search = history_page(monkeypatch, "--from", "@bot", "--query", "m1", "--limit", "3")

    assert newest == ([46], True)
    assert previous == ([42, 44], True)
    assert forward == ([42, 44, 46], False)
    assert oldest == ([2, 4], False)
    assert in_search == ([14, 16, 18], True)


@pytest.mark.parametrize(
    "args",
    [
        ["vote", "@bot"],
        ["vote", "@bot", "--option", "0", "--retract"],
        ["react", "@bot"],
        ["react", "@bot", "--emoji", "👍", "--remove"],
    ],
)
def test_vote_and_react_take_exactly_one_way_to_act(args):
    result = CliRunner().invoke(cli, args)

    assert result.exit_code == 2


def test_account_list_names_an_installed_skill_that_fell_behind(tmp_path):
    folders = ("kept", "changed", "old_reference", "removed")
    kept, changed, old_reference, removed = (tmp_path / name for name in folders)
    for skills_dir in (kept, changed, old_reference, removed):
        invoke("skill", "install", "--skills-dir", str(skills_dir))
    up_to_date = json.loads(invoke("account", "list")[1])

    (changed / "agentg" / "SKILL.md").write_text("an older skill")
    (old_reference / "agentg" / "reference.md").write_text("the commands of an older version")
    (removed / "agentg" / "SKILL.md").unlink()
    behind = json.loads(invoke("account", "list")[1])

    assert "skill_outdated" not in up_to_date
    assert sorted(behind["skill_outdated"]) == [str(changed / "agentg"), str(old_reference / "agentg")]


def test_delete_asks_telegram_whose_username_it_is_before_deleting_by_it(monkeypatch):
    deleted_in = []

    class RenamedGroup:
        async def get_input_entity(self, peer):
            return types.InputPeerChannel(channel_id=1, access_hash=1)

        async def get_entity(self, peer):
            return types.Channel(id=2, title="New owner of the name", photo=None, date=None, access_hash=2)

    @asynccontextmanager
    async def fake_open_client(account, **settings):
        yield RenamedGroup()

    async def delete_messages(client, peer, message_ids):
        deleted_in.append(peer)
        return {"deleted": list(message_ids)}

    monkeypatch.setattr(cli_module, "open_client", fake_open_client)
    monkeypatch.setattr(cli_module.messages, "delete_messages", delete_messages)
    accounts.record_user(Account("alice"), types.User(id=1), "main")

    exit_code, stdout, _ = invoke("delete", "@group", "811")

    assert (exit_code, json.loads(stdout)) == (0, {"deleted": [811]})
    assert deleted_in == [types.InputPeerChannel(channel_id=2, access_hash=2)]


def test_ban_asks_telegram_whose_usernames_the_chat_and_the_member_have_now(monkeypatch):
    banned = []
    now = {"@group": types.Channel(id=2, title="New", photo=None, date=None, access_hash=2)}
    now["@bob"] = types.User(id=8, first_name="New Bob", access_hash=8)

    class Renamed:
        async def get_input_entity(self, peer):
            return types.InputPeerChannel(1, 1) if peer == "@group" else types.InputPeerUser(7, 7)

        async def get_entity(self, peer):
            if isinstance(peer, str):
                return now[peer]
            return types.User(id=7, first_name="Old Bob", username="robert", access_hash=7)

    @asynccontextmanager
    async def fake_open_client(account, **settings):
        yield Renamed()

    async def ban(client, group, member, waiting, watch):
        banned.append((group, member))
        return {"banned": True}

    monkeypatch.setattr(cli_module, "open_client", fake_open_client)
    monkeypatch.setattr(cli_module.membership, "ban", ban)
    accounts.record_user(Account("alice"), types.User(id=1), "main")

    exit_code, stdout, _ = invoke("ban", "@group", "@bob")

    assert (exit_code, json.loads(stdout)) == (0, {"banned": True})
    assert banned == [(types.InputPeerChannel(2, 2), types.InputPeerUser(8, 8))]


def test_files_and_folders_agentg_creates_are_closed_to_other_users(
    tmp_path, monkeypatch, detached_log_handlers
):
    monkeypatch.setattr(sys, "argv", ["agentg", "app", "add", "work", "--api-id", "1", "--api-hash", "abc"])
    umask_of_the_shell = os.umask(0o022)

    try:
        with pytest.raises(SystemExit):
            cli_module.main()
    finally:
        os.umask(umask_of_the_shell)

    created = list(tmp_path.rglob("*"))
    modes = {(path.is_dir(), stat.S_IMODE(path.stat().st_mode)) for path in created}
    assert {path.name for path in created} >= {"config.json", "agentg.log"}
    assert modes == {(True, 0o700), (False, 0o600)}

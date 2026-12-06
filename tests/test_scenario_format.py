import pytest

from agentg import scenario_format
from agentg.errors import AgentgError
from agentg.scenario_format import load_scenario
from agentg.watch import CLOSING_LOOK_SECONDS
from tests.test_scenario import write_scenario


@pytest.mark.parametrize(
    "data",
    [
        {"steps": [{"send": "/start"}]},
        {"peer": "@bot", "steps": []},
        {"peer": "@bot", "steps": [{"send": "/start", "click": "Pay"}]},
        {"peer": "@bot", "steps": [{"expect": "menu"}]},
    ],
)
def test_malformed_scenarios_are_rejected_before_connecting(tmp_path, data):
    with pytest.raises(AgentgError) as error:
        load_scenario(write_scenario(tmp_path, data))

    assert error.value.code == "invalid_scenario"


def test_hold_time_covers_every_step_with_its_last_read():
    loaded = {"peer": "@bot", "timeout": 10, "steps": [{"send": "/a"}, {"wait": True, "timeout": 30}]}

    assert scenario_format.hold_seconds(loaded) == 10 + 30 + 2 * CLOSING_LOOK_SECONDS


def test_hold_time_covers_a_pause():
    loaded = {"peer": "@bot", "timeout": 10, "steps": [{"send": "/a"}, {"pause": 2.5}]}

    assert scenario_format.hold_seconds(loaded) == 10 + CLOSING_LOOK_SECONDS + 2.5


def test_pause_needs_no_account():
    loaded = {"peer": "@bot", "steps": [{"send": "/a", "as": "bob"}, {"pause": 1}]}

    assert scenario_format.account_names(loaded, None) == {"bob"}


@pytest.mark.parametrize(
    "step",
    [
        {"click": {}},
        {"click": {"pos": [0]}},
        {"click": {"pos": [0, "1"]}},
        {"click": {"text": "Pay", "data": "pay"}},
        {"click": {"text": "Pay", "color": "red"}},
        {"send": ""},
        {"send": 42},
        {"wait": "yes"},
        {"pause": 0},
        {"pause": "2"},
        {"pause": True},
        {"pause": 2, "expect": "menu"},
        {"pause": 2, "as": "bob"},
        {"send": "/start", "expect": ""},
        {"send": "/start", "timeout": "30"},
        {"send": "/start", "timeout": float("nan")},
        {"send": "/start", "settle": 0},
        {"send": "/start", "expected": "menu"},
    ],
)
def test_malformed_steps_are_rejected_before_connecting(tmp_path, step):
    with pytest.raises(AgentgError) as error:
        load_scenario(write_scenario(tmp_path, {"peer": "@bot", "steps": [step]}))

    assert error.value.code == "invalid_scenario"


@pytest.mark.parametrize(
    "scenario_data",
    [{"peer": True, "steps": [{"wait": True}]}, {"peer": "@bot", "steps": [{"wait": True}], "retries": 2}],
)
def test_malformed_scenario_fields_are_rejected(tmp_path, scenario_data):
    with pytest.raises(AgentgError):
        load_scenario(write_scenario(tmp_path, scenario_data))


def test_missing_scenario_file_is_an_invalid_scenario(tmp_path):
    with pytest.raises(AgentgError) as error:
        load_scenario(str(tmp_path / "missing.json"))

    assert error.value.code == "invalid_scenario"


def test_repeated_keys_in_one_object_are_rejected(tmp_path):
    path = tmp_path / "scenario.json"
    path.write_text('{"peer": "@bot", "steps": [{"send": "/start", "send": "/help"}]}')

    with pytest.raises(AgentgError, match="repeats keys"):
        load_scenario(str(path))


@pytest.mark.parametrize(
    "steps",
    [
        [{"send": "/start"}],
        [{"leave": "@club", "expect": "Bye"}],
        [{"block": "@bot", "expect": "Bye"}],
        [{"join": "@club", "peer": "@bot"}],
        [{"wait": True, "peer": "@bot", "watch": "@other"}],
        [{"promote": "@bot", "peer": -1001, "rights": ["fly"]}],
        [{"promote": "@bot", "peer": -1001, "rights": [{}]}],
        [{"demote": "@bot", "peer": -1001, "start": "ref"}],
        [{"add_member": "@bot", "peer": -1001, "start": "ref 42"}],
        [{"add_member": "@bot", "peer": -1001, "start": "x" * 65}],
        [{"join": True}],
    ],
)
def test_steps_that_cannot_run_as_written_are_rejected(tmp_path, steps):
    with pytest.raises(AgentgError) as error:
        load_scenario(write_scenario(tmp_path, {"steps": steps}))

    assert error.value.code == "invalid_scenario"


def test_file_of_a_send_step_is_found_next_to_the_scenario(tmp_path, monkeypatch):
    (tmp_path / "voice.ogg").write_bytes(b"ogg")
    source = write_scenario(
        tmp_path, {"peer": "@bot", "steps": [{"send": {"file": "voice.ogg", "kind": "voice"}}]}
    )
    monkeypatch.chdir("/")

    loaded = load_scenario(source)

    assert loaded["steps"][0]["send"]["file"] == str(tmp_path / "voice.ogg")


def test_album_files_of_a_send_step_are_found_next_to_the_scenario(tmp_path, monkeypatch):
    for name in ("a.jpg", "b.jpg"):
        (tmp_path / name).write_bytes(b"jpeg")
    source = write_scenario(tmp_path, {"peer": "@bot", "steps": [{"send": {"file": ["a.jpg", "b.jpg"]}}]})
    monkeypatch.chdir("/")

    loaded = load_scenario(source)

    assert loaded["steps"][0]["send"]["file"] == [str(tmp_path / "a.jpg"), str(tmp_path / "b.jpg")]


@pytest.mark.parametrize(
    "step",
    [
        {"send": {"dice": "🎲", "text": "roll"}},
        {"send": {"file": "missing.pdf"}},
        {"send": {"file": ["missing.pdf", "other.pdf"]}},
        {"send": ["hi"]},
        {"click": {"text": "📱 Share phone", "share_phone": False}},
        {"click": {"text": "📍 Location", "location": [55.75]}},
    ],
)
def test_media_and_sharing_steps_are_checked_before_connecting(tmp_path, step):
    with pytest.raises(AgentgError) as error:
        load_scenario(write_scenario(tmp_path, {"peer": "@bot", "steps": [step]}))

    assert error.value.code == "invalid_scenario"


@pytest.mark.parametrize(
    "step",
    [
        {"send": "/admin", "expect_silence": False},
        {"send": "/admin", "expect_silence": True, "expect": "Denied"},
        {"send": "/admin", "as": "../bob"},
        {"leave": "@club", "expect_silence": True},
    ],
)
def test_silence_and_account_keys_are_checked(tmp_path, step):
    with pytest.raises(AgentgError) as error:
        load_scenario(write_scenario(tmp_path, {"peer": "@bot", "steps": [step]}))

    assert error.value.code == "invalid_scenario"


@pytest.mark.parametrize(
    "step",
    [
        {"member": "@user", "expect_status": "kicked"},
        {"member": "@user", "expect": "Banned"},
        {"download": False},
        {"download": 0},
        {"download": True, "out": ""},
        {"download": True, "expect": "Report"},
        {"inline": "@gif"},
        {"inline": {"bot": "@gif", "query": "cat"}},
        {"inline": {"bot": "@gif", "pick": -1}},
        {"inline": {"bot": "@gif", "pick": 0, "offset": "20"}},
        {"click": {"text": "Pick users", "choose": []}},
    ],
)
def test_member_and_download_steps_are_checked(tmp_path, step):
    with pytest.raises(AgentgError) as error:
        load_scenario(write_scenario(tmp_path, {"peer": "@bot", "steps": [step]}))

    assert error.value.code == "invalid_scenario"


@pytest.mark.parametrize(
    "steps",
    [
        [{"send": "/ban", "reply_to": {"step": 1}}],
        [{"send": "hi"}, {"send": "/ban", "reply_to": {"step": 3}}],
        [{"send": "hi", "reply_to": {"message": 1}}],
        [{"send": "hi", "topic": 1}],
        [{"send": "hi"}, {"send": "again", "topic": 7, "reply_to": {"step": 1}}],
        [{"vote": []}],
        [{"vote": {"options": [0], "retract": True}}],
        [{"react": ""}],
        [{"edit": {"message": 5}}],
        [{"edit": "new text"}],
        [{"forward": {"message": 5}}],
        [{"delete": []}],
        [{"delete": 5, "expect": "Gone"}],
    ],
)
def test_message_steps_that_cannot_run_as_written_are_rejected(tmp_path, steps):
    with pytest.raises(AgentgError) as error:
        load_scenario(write_scenario(tmp_path, {"peer": "@my_bot", "steps": steps}))

    assert error.value.code == "invalid_scenario"


@pytest.mark.parametrize(
    "step",
    [
        {"send": "hi", "reply_to": 2**31},
        {"send": "hi", "topic": 2**31},
        {"delete": [5, 2**31]},
        {"download": 2**31},
    ],
)
def test_an_id_past_what_telegram_takes_is_rejected_before_connecting(tmp_path, step):
    with pytest.raises(AgentgError) as error:
        load_scenario(write_scenario(tmp_path, {"peer": "@bot", "steps": [step]}))

    assert error.value.code == "invalid_scenario"


def test_a_topic_past_what_telegram_takes_is_refused_with_the_range_it_must_be_in(tmp_path):
    scenario = {"peer": "@bot", "steps": [{"send": "hi", "topic": 2**31}]}

    with pytest.raises(AgentgError, match="from 2 to 2147483647"):
        load_scenario(write_scenario(tmp_path, scenario))

import asyncio
import json

import pytest
from telethon import utils
from telethon.tl import types

from agentg import scenario
from agentg.actions import Waiting
from agentg.errors import AgentgError
from agentg.scenario import load_scenario, run_scenario

ME = "alice"


SELF_ID = 42


class FakeClient:
    async def get_input_entity(self, peer):
        if isinstance(peer, int):
            return types.InputPeerChannel(channel_id=-peer - 1000000000000, access_hash=0)
        if peer == "me":
            return types.InputPeerSelf()
        return types.InputPeerUser(user_id=sum(map(ord, peer)), access_hash=0)

    async def get_peer_id(self, peer):
        return SELF_ID if isinstance(peer, types.InputPeerSelf) else utils.get_peer_id(peer)

    async def get_messages(self, peer, limit):
        return [type("Message", (), {"id": 100})()]


@pytest.fixture
def calls(monkeypatch):
    recorded = []
    replies = iter(range(101, 200))

    def reply(status: str = "ok") -> dict:
        message_id = next(replies)
        return {"status": status, "changes": [{"change": "new", "id": message_id}], "last_id": message_id}

    async def send_message(client, peer, message, waiting, watch=None):
        text = message.get("text")
        recorded.append(("send", text, waiting))
        return reply("expectation_failed" if text == "/broken" else "ok")

    async def press_button(client, peer, message_id, waiting, *, text, position, data, **options):
        recorded.append(("click", text or position or data, waiting))
        return reply()

    async def wait_for(client, peer, after, waiting):
        recorded.append(("wait", after, waiting))
        return reply()

    monkeypatch.setattr(scenario.actions, "send_message", send_message)
    monkeypatch.setattr(scenario.actions, "press_button", press_button)
    monkeypatch.setattr(scenario.actions, "wait_for", wait_for)
    return recorded


def write_scenario(tmp_path, data) -> str:
    path = tmp_path / "scenario.json"
    path.write_text(json.dumps(data, ensure_ascii=False))
    return str(path)


def test_steps_run_in_order_with_defaults_and_overrides(tmp_path, calls):
    source = write_scenario(
        tmp_path,
        {
            "peer": "@bot",
            "settle": 0.5,
            "steps": [
                {"send": "/start", "expect": "Главное меню"},
                {"click": "🌎 Выберите язык", "timeout": 5, "expect_button": "English"},
                {"click": {"pos": [3, 0]}},
                {"wait": True},
            ],
        },
    )

    result = asyncio.run(run_scenario({ME: FakeClient()}, load_scenario(source), ME))

    assert result["status"] == "ok"
    assert [step["step"] for step in result["steps"]] == [1, 2, 3, 4]
    assert calls == [
        ("send", "/start", Waiting(15.0, 0.5, "Главное меню")),
        ("click", "🌎 Выберите язык", Waiting(5, 0.5, expect_button="English")),
        ("click", (3, 0), Waiting(15.0, 0.5)),
        ("wait", 103, Waiting(15.0, 0.5)),
    ]


def test_run_stops_at_the_first_step_that_fails(tmp_path, calls):
    source = write_scenario(tmp_path, {"peer": "@bot", "steps": [{"send": "/broken"}, {"send": "/next"}]})

    result = asyncio.run(run_scenario({ME: FakeClient()}, load_scenario(source), ME))

    assert result["status"] == "expectation_failed"
    assert len(result["steps"]) == 1
    assert [call[1] for call in calls] == ["/broken"]


def test_step_error_is_reported_in_the_step(tmp_path, monkeypatch):
    async def press_button(*args, **kwargs):
        raise AgentgError("button_not_found", "No button matches")

    monkeypatch.setattr(scenario.actions, "press_button", press_button)
    source = write_scenario(tmp_path, {"peer": "@bot", "steps": [{"click": "Pay"}]})

    result = asyncio.run(run_scenario({ME: FakeClient()}, load_scenario(source), ME))

    assert result["status"] == "error"
    assert result["steps"][0]["error"] == "button_not_found"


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


def test_hold_time_covers_every_step():
    loaded = {"peer": "@bot", "timeout": 10, "steps": [{"send": "/a"}, {"wait": True, "timeout": 30}]}

    assert scenario.hold_seconds(loaded) == 40


def test_telegram_error_in_a_step_keeps_earlier_results_and_its_exit_code(tmp_path, calls, monkeypatch):
    from telethon import errors

    async def press_button(*args, **kwargs):
        raise errors.MessageIdInvalidError(request=None)

    monkeypatch.setattr(scenario.actions, "press_button", press_button)
    source = write_scenario(tmp_path, {"peer": "@bot", "steps": [{"send": "/start"}, {"click": "Pay"}]})

    result = asyncio.run(run_scenario({ME: FakeClient()}, load_scenario(source), ME))

    assert [step["status"] for step in result["steps"]] == ["ok", "error"]
    assert result["steps"][1] | {"message": None} == {
        "step": 2,
        "do": {"click": "Pay"},
        "status": "error",
        "exit_code": 1,
        "error": "message_id_invalid",
        "message": None,
    }


def test_flood_wait_in_a_step_is_its_own_status(tmp_path, monkeypatch):
    from telethon import errors

    async def send_message(*args, **kwargs):
        raise errors.FloodWaitError(request=None, capture=30)

    monkeypatch.setattr(scenario.actions, "send_message", send_message)
    source = write_scenario(tmp_path, {"peer": "@bot", "steps": [{"send": "/start"}]})

    result = asyncio.run(run_scenario({ME: FakeClient()}, load_scenario(source), ME))

    assert result["steps"][0]["status"] == "flood_wait"
    assert result["steps"][0]["seconds"] == 30
    assert result["steps"][0]["exit_code"] == 5


def test_step_without_message_ids_keeps_the_cursor_for_a_later_wait(tmp_path, calls, monkeypatch):
    async def press_button(*args, **kwargs):
        return {"status": "ok", "callback": {"answered": True, "message": "Saved"}, "changes": []}

    monkeypatch.setattr(scenario.actions, "press_button", press_button)
    source = write_scenario(
        tmp_path, {"peer": "@bot", "steps": [{"send": "/start"}, {"click": "Save"}, {"wait": True}]}
    )

    asyncio.run(run_scenario({ME: FakeClient()}, load_scenario(source), ME))

    assert calls[-1][:2] == ("wait", 101)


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


def test_scenario_that_opens_with_a_step_without_ids_waits_after_the_newest_message(
    tmp_path, calls, monkeypatch
):
    async def press_button(*args, **kwargs):
        return {"status": "ok", "callback": {"answered": True, "message": "Saved"}, "changes": []}

    monkeypatch.setattr(scenario.actions, "press_button", press_button)
    source = write_scenario(tmp_path, {"peer": "@bot", "steps": [{"click": "Save"}, {"wait": True}]})

    asyncio.run(run_scenario({ME: FakeClient()}, load_scenario(source), ME))

    assert calls[-1][:2] == ("wait", 100)


def test_repeated_keys_in_one_object_are_rejected(tmp_path):
    path = tmp_path / "scenario.json"
    path.write_text('{"peer": "@bot", "steps": [{"send": "/start", "send": "/help"}]}')

    with pytest.raises(AgentgError, match="repeats keys"):
        load_scenario(str(path))


def test_each_chat_keeps_its_own_cursor_for_a_later_wait(tmp_path, calls):
    source = write_scenario(
        tmp_path,
        {
            "peer": "@bot",
            "steps": [{"send": "/start"}, {"send": "/start", "peer": "@other"}, {"wait": True}],
        },
    )

    asyncio.run(run_scenario({ME: FakeClient()}, load_scenario(source), ME))

    assert calls[-1][:2] == ("wait", 101)


def test_join_collects_a_reaction_only_when_asked(tmp_path, monkeypatch):
    joins = []

    async def join_chat(client, target, waiting, watch=None):
        joins.append((target, waiting, watch))
        return {"membership": "joined", "chat": {"id": -1000000000077}}

    monkeypatch.setattr(scenario.membership, "join_chat", join_chat)
    source = write_scenario(
        tmp_path,
        {
            "steps": [
                {"join": "@club"},
                {"join": "t.me/+AbCdEf", "watch": "@bot", "expect": "Solve the captcha"},
            ]
        },
    )

    result = asyncio.run(run_scenario({ME: FakeClient()}, load_scenario(source), ME))

    assert result["status"] == "ok"
    assert joins[0] == ("@club", None, None)
    assert joins[1][1] == Waiting(15.0, 1.0, "Solve the captcha")
    assert joins[1][2] == types.InputPeerUser(user_id=sum(map(ord, "@bot")), access_hash=0)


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


def test_click_step_passes_consent_and_location(tmp_path, monkeypatch):
    presses = []

    async def press_button(client, peer, message_id, waiting, **options):
        presses.append(options)
        return {"status": "ok", "changes": [], "last_id": 1}

    monkeypatch.setattr(scenario.actions, "press_button", press_button)
    source = write_scenario(
        tmp_path,
        {
            "peer": "@bot",
            "steps": [
                {"click": {"text": "📱 Share phone", "share_phone": True}},
                {"click": {"text": "📍 Location", "location": [55.75, 37.62]}},
            ],
        },
    )

    asyncio.run(run_scenario({ME: FakeClient()}, load_scenario(source), ME))

    assert (presses[0]["share_phone"], presses[0]["location"]) == (True, None)
    assert (presses[1]["share_phone"], presses[1]["location"]) == (False, (55.75, 37.62))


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


def test_steps_act_as_their_accounts_with_their_own_cursors(tmp_path, monkeypatch):
    seen = []

    async def send_message(client, peer, message, waiting, watch=None):
        seen.append((client.name, "send"))
        return {"status": "ok", "changes": [], "last_id": {"alice": 10, "bob": 20}[client.name]}

    async def wait_for(client, peer, after, waiting):
        seen.append((client.name, after))
        return {"status": "ok", "changes": [], "last_id": after}

    monkeypatch.setattr(scenario.actions, "send_message", send_message)
    monkeypatch.setattr(scenario.actions, "wait_for", wait_for)
    alice, bob = FakeClient(), FakeClient()
    alice.name, bob.name = "alice", "bob"
    source = write_scenario(
        tmp_path,
        {
            "peer": -1001234567890,
            "steps": [
                {"send": "/newgame"},
                {"send": "/join", "as": "bob"},
                {"wait": True},
                {"wait": True, "as": "bob"},
            ],
        },
    )
    loaded = load_scenario(source)

    asyncio.run(run_scenario({"alice": alice, "bob": bob}, loaded, "alice"))

    assert seen == [("alice", "send"), ("bob", "send"), ("alice", 10), ("bob", 20)]
    assert scenario.account_names(loaded, "alice") == {"alice", "bob"}


def test_silence_is_an_expectation_of_its_own(tmp_path, calls):
    source = write_scenario(
        tmp_path, {"peer": "@bot", "steps": [{"send": "/admin", "expect_silence": True, "timeout": 3}]}
    )

    asyncio.run(run_scenario({ME: FakeClient()}, load_scenario(source), ME))

    assert calls[0][2] == Waiting(3, 1.0, expect_silence=True)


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


def test_saved_messages_work_as_a_scenario_chat(tmp_path, calls):
    source = write_scenario(tmp_path, {"peer": "me", "steps": [{"send": "note"}, {"wait": True}]})

    result = asyncio.run(run_scenario({ME: FakeClient()}, load_scenario(source), ME))

    assert result["status"] == "ok"
    assert calls[-1][:2] == ("wait", 101)

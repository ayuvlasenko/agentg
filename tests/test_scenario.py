import asyncio
import json
import time

import pytest
from telethon import utils
from telethon.tl import types

from agentg import scenario
from agentg.errors import AgentgError
from agentg.reaction import Waiting
from agentg.scenario import load_scenario, run_scenario
from tests.conftest import AnswersByName

ME = "alice"


SELF_ID = 42


class FakeClient(AnswersByName):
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

    async def send_message(client, peer, message, waiting, reply_to=None, watch=None):
        text = message.get("text")
        recorded.append(("send", text, waiting))
        return reply("expectation_failed" if text == "/broken" else "ok")

    async def press_button(client, peer, message_id, selector, waiting, watch=None, requested=None):
        recorded.append(("click", selector.text or selector.position or selector.data, waiting))
        return reply()

    async def wait_for(client, peer, after, waiting, seen=None):
        recorded.append(("wait", after, waiting))
        return reply()

    monkeypatch.setattr(scenario.messages, "send_message", send_message)
    monkeypatch.setattr(scenario.clicks, "press_button", press_button)
    monkeypatch.setattr(scenario.reaction, "wait_for", wait_for)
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

    monkeypatch.setattr(scenario.clicks, "press_button", press_button)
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


def test_hold_time_covers_a_pause():
    loaded = {"peer": "@bot", "timeout": 10, "steps": [{"send": "/a"}, {"pause": 2.5}]}

    assert scenario.hold_seconds(loaded) == 12.5


def test_pause_waits_its_seconds_between_the_steps_around_it(tmp_path, calls):
    source = write_scenario(
        tmp_path, {"peer": "@bot", "steps": [{"send": "/pay"}, {"pause": 0.2}, {"click": "Receipt"}]}
    )
    started = time.monotonic()

    result = asyncio.run(run_scenario({ME: FakeClient()}, load_scenario(source), ME))

    assert time.monotonic() - started >= 0.2
    assert [step["status"] for step in result["steps"]] == ["ok", "ok", "ok"]
    assert result["steps"][1] == {"step": 2, "do": {"pause": 0.2}, "status": "ok"}


def test_pause_needs_no_account():
    loaded = {"peer": "@bot", "steps": [{"send": "/a", "as": "bob"}, {"pause": 1}]}

    assert scenario.account_names(loaded, None) == {"bob"}


def test_telegram_error_in_a_step_keeps_earlier_results_and_its_exit_code(tmp_path, calls, monkeypatch):
    from telethon import errors

    async def press_button(*args, **kwargs):
        raise errors.MessageIdInvalidError(request=None)

    monkeypatch.setattr(scenario.clicks, "press_button", press_button)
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

    monkeypatch.setattr(scenario.messages, "send_message", send_message)
    source = write_scenario(tmp_path, {"peer": "@bot", "steps": [{"send": "/start"}]})

    result = asyncio.run(run_scenario({ME: FakeClient()}, load_scenario(source), ME))

    assert result["steps"][0]["status"] == "flood_wait"
    assert result["steps"][0]["seconds"] == 30
    assert result["steps"][0]["exit_code"] == 5


def test_step_without_message_ids_keeps_the_cursor_for_a_later_wait(tmp_path, calls, monkeypatch):
    async def press_button(*args, **kwargs):
        return {"status": "ok", "callback": {"answered": True, "message": "Saved"}, "changes": []}

    monkeypatch.setattr(scenario.clicks, "press_button", press_button)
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


def test_scenario_that_opens_with_a_step_without_ids_waits_after_the_newest_message(
    tmp_path, calls, monkeypatch
):
    async def press_button(*args, **kwargs):
        return {"status": "ok", "callback": {"answered": True, "message": "Saved"}, "changes": []}

    monkeypatch.setattr(scenario.clicks, "press_button", press_button)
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
    joins, observed = [], []

    async def join(client, target, before_a_wait=False):
        joins.append(target)
        return scenario.membership.Joined({"membership": "joined", "chat": {"id": -1000000000077}})

    async def observe(client, watched, act, waiting):
        observed.append((watched, waiting))
        collected = {} if waiting is None else {"status": "ok", "changes": [], "last_id": 9}
        return await act() | collected

    monkeypatch.setattr(scenario.membership, "join", join)
    monkeypatch.setattr(scenario.reaction, "observe", observe)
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
    assert joins == ["@club", "t.me/+AbCdEf"]
    assert observed == [
        (None, None),
        (
            types.InputPeerUser(user_id=sum(map(ord, "@bot")), access_hash=0),
            Waiting(15.0, 1.0, "Solve the captcha"),
        ),
    ]


def test_wait_after_a_join_that_collects_nothing_in_the_joined_chat_starts_at_the_join(
    tmp_path, calls, monkeypatch
):
    club = types.InputPeerChannel(channel_id=77, access_hash=0)

    async def join(client, target, before_a_wait=False):
        return scenario.membership.Joined({"membership": "joined", "chat": {"id": -1000000000077}}, club, 41)

    monkeypatch.setattr(scenario.membership, "join", join)
    steps = [{"join": "@club"}, {"wait": True, "peer": -1000000000077, "expect": "Welcome"}]
    source = write_scenario(tmp_path, {"steps": steps})

    result = asyncio.run(run_scenario({ME: FakeClient()}, load_scenario(source), ME))

    assert result["status"] == "ok"
    assert [call[:2] for call in calls] == [("wait", 41)]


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

    async def press_button(client, peer, message_id, selector, waiting, watch=None, requested=None):
        presses.append(requested)
        return {"status": "ok", "changes": [], "last_id": 1}

    monkeypatch.setattr(scenario.clicks, "press_button", press_button)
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

    assert (presses[0].share_phone, presses[0].location) == (True, None)
    assert (presses[1].share_phone, presses[1].location) == (False, (55.75, 37.62))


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

    async def send_message(client, peer, message, waiting, reply_to=None, watch=None):
        seen.append((client.name, "send"))
        return {"status": "ok", "changes": [], "last_id": {"alice": 10, "bob": 20}[client.name]}

    async def wait_for(client, peer, after, waiting, earlier=None):
        seen.append((client.name, after))
        return {"status": "ok", "changes": [], "last_id": after}

    monkeypatch.setattr(scenario.messages, "send_message", send_message)
    monkeypatch.setattr(scenario.reaction, "wait_for", wait_for)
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


def test_wait_starts_from_what_earlier_steps_saw_in_its_chat(tmp_path, monkeypatch):
    baselines = []

    async def send_message(client, peer, message, waiting, reply_to=None, watch=None):
        return {
            "status": "ok",
            "sent": {"id": 811, "text": "/generate"},
            "changes": [{"change": "new", "id": 812, "text": "Processing"}, {"change": "deleted", "id": 800}],
            "last_id": 812,
        }

    async def wait_for(client, peer, after, waiting, seen=None):
        baselines.append((after, dict(seen)))
        return {"status": "ok", "changes": [{"change": "edited", "id": 812, "text": "Done"}], "last_id": 812}

    monkeypatch.setattr(scenario.messages, "send_message", send_message)
    monkeypatch.setattr(scenario.reaction, "wait_for", wait_for)
    steps = [{"send": "/generate"}, {"wait": True}, {"wait": True}]
    source = write_scenario(tmp_path, {"peer": "@my_bot", "steps": steps})

    asyncio.run(run_scenario({ME: FakeClient()}, load_scenario(source), ME))

    assert baselines[0] == (
        812,
        {811: {"id": 811, "text": "/generate"}, 812: {"id": 812, "text": "Processing"}},
    )
    assert baselines[1][1][812] == {"id": 812, "text": "Done"}


def test_wait_does_not_start_from_a_sent_message_the_bot_deleted_or_edited(tmp_path, monkeypatch):
    baselines = []
    replies = iter(
        [
            [{"change": "deleted", "id": 811}],
            [{"change": "edited", "id": 812, "text": "/menu@my_bot"}],
        ]
    )
    sent_ids = iter([811, 812])

    async def send_message(client, peer, message, waiting, reply_to=None, watch=None):
        sent_id = next(sent_ids)
        return {
            "status": "ok",
            "sent": {"id": sent_id, "text": message["text"]},
            "changes": next(replies),
            "last_id": sent_id,
        }

    async def wait_for(client, peer, after, waiting, seen=None):
        baselines.append(dict(seen))
        return {"status": "ok", "changes": [], "last_id": after}

    monkeypatch.setattr(scenario.messages, "send_message", send_message)
    monkeypatch.setattr(scenario.reaction, "wait_for", wait_for)
    steps = [{"send": "/secret"}, {"wait": True}, {"send": "/menu"}, {"wait": True}]
    source = write_scenario(tmp_path, {"peer": -1001234567890, "steps": steps})

    asyncio.run(run_scenario({ME: FakeClient()}, load_scenario(source), ME))

    assert baselines == [{}, {812: {"id": 812, "text": "/menu@my_bot"}}]


def test_wait_in_a_chat_starts_where_it_stood_before_a_send_there_that_watched_another_chat(
    tmp_path, monkeypatch
):
    cursors = []

    async def send_message(client, peer, message, waiting, reply_to=None, watch=None):
        return {"status": "ok", "sent": {"id": 811}, "changes": [], "last_id": 40}

    async def wait_for(client, peer, after, waiting, seen=None):
        cursors.append((after, dict(seen)))
        return {"status": "ok", "changes": [], "last_id": after}

    monkeypatch.setattr(scenario.messages, "send_message", send_message)
    monkeypatch.setattr(scenario.reaction, "wait_for", wait_for)
    steps = [{"send": "/report", "watch": "@my_bot"}, {"wait": True}, {"wait": True, "peer": "@my_bot"}]
    source = write_scenario(tmp_path, {"peer": -1001234567890, "steps": steps})

    asyncio.run(run_scenario({ME: FakeClient()}, load_scenario(source), ME))

    assert cursors == [(100, {811: {"id": 811}}), (40, {})]


def test_scenario_forgets_a_message_its_own_step_deleted(tmp_path, monkeypatch):
    baselines = []

    async def send_message(client, peer, message, waiting, reply_to=None, watch=None):
        return {"status": "ok", "sent": {"id": 811}, "changes": [], "last_id": 811}

    async def delete_messages(client, peer, message_ids):
        return {"deleted": message_ids}

    async def wait_for(client, peer, after, waiting, seen=None):
        baselines.append(dict(seen))
        return {"status": "ok", "changes": [], "last_id": after}

    monkeypatch.setattr(scenario.messages, "send_message", send_message)
    monkeypatch.setattr(scenario.messages, "delete_messages", delete_messages)
    monkeypatch.setattr(scenario.reaction, "wait_for", wait_for)

    run(tmp_path, [{"send": "/secret"}, {"wait": True}, {"delete": {"step": 1}}, {"wait": True}])

    assert baselines == [{811: {"id": 811}}, {}]


def test_wait_starts_from_the_text_the_scenario_itself_edited_in(tmp_path, message_calls, monkeypatch):
    baselines = []

    async def edit_message(client, peer, message_id, text, waiting, watch):
        return {"status": "ok", "edited": {"id": message_id, "text": text}, "changes": [], "last_id": 811}

    async def wait_for(client, peer, after, waiting, seen=None):
        baselines.append(dict(seen))
        return {"status": "ok", "changes": [], "last_id": after}

    monkeypatch.setattr(scenario.messages, "edit_message", edit_message)
    monkeypatch.setattr(scenario.reaction, "wait_for", wait_for)

    run(
        tmp_path, [{"send": "Draft"}, {"edit": {"message": {"step": 1}, "text": "Published"}}, {"wait": True}]
    )

    assert baselines == [{811: {"id": 811, "text": "Published"}}]


def test_saved_messages_work_as_a_scenario_chat(tmp_path, calls):
    source = write_scenario(tmp_path, {"peer": "me", "steps": [{"send": "note"}, {"wait": True}]})

    result = asyncio.run(run_scenario({ME: FakeClient()}, load_scenario(source), ME))

    assert result["status"] == "ok"
    assert calls[-1][:2] == ("wait", 101)


def test_member_step_fails_the_run_when_the_status_differs(tmp_path, monkeypatch):
    async def member_status(client, chat, user):
        return {"user": {"id": 7}, "status": "restricted"}

    monkeypatch.setattr(scenario.membership, "member_status", member_status)
    source = write_scenario(
        tmp_path,
        {
            "peer": -1001234567890,
            "steps": [
                {"member": "@spammer"},
                {"member": "@spammer", "expect_status": "restricted"},
                {"member": "@spammer", "expect_status": "banned"},
                {"member": "@spammer"},
            ],
        },
    )

    result = asyncio.run(run_scenario({ME: FakeClient()}, load_scenario(source), ME))

    assert [step["status"] for step in result["steps"]] == ["ok", "ok", "expectation_failed"]
    assert result["steps"][0]["member"]["status"] == "restricted"
    assert (result["steps"][1]["matched"], result["steps"][2]["matched"]) == (True, False)


def test_download_step_saves_next_to_the_scenario_and_holds_the_account_for_its_timeout(
    tmp_path, monkeypatch
):
    asked = []

    async def message_with_file(client, peer, message_id):
        asked.append(message_id)
        return type("Message", (), {"id": 815, "media": None})()

    async def save_file(client, message, out, timeout):
        return out

    monkeypatch.setattr(scenario, "message_with_file", message_with_file)
    monkeypatch.setattr(scenario, "save_file", save_file)
    source = write_scenario(
        tmp_path,
        {
            "peer": "@bot",
            "steps": [
                {"download": True, "out": "report.pdf", "timeout": 60},
                {"download": 815, "out": "files"},
            ],
        },
    )
    loaded = load_scenario(source)

    result = asyncio.run(run_scenario({ME: FakeClient()}, loaded, ME))

    assert asked == [None, 815]
    assert [step["path"] for step in result["steps"]] == [
        str(tmp_path / "report.pdf"),
        str(tmp_path / "files"),
    ]
    assert scenario.hold_seconds(loaded) == 60 + 300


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


def test_inline_step_sends_the_picked_result_and_collects_like_send(tmp_path, monkeypatch):
    sent = []

    async def send_inline_result(client, peer, bot, query, pick, waiting, watch=None):
        sent.append((bot.user_id, query, pick, waiting.expect))
        return {"sent": {"id": 5}, "status": "ok", "changes": [], "last_id": 5}

    monkeypatch.setattr(scenario.inline, "send_inline_result", send_inline_result)
    source = write_scenario(
        tmp_path,
        {
            "peer": "@chat",
            "steps": [{"inline": {"bot": "@b", "query": "lunch", "pick": 1}, "expect": "Ordered"}],
        },
    )

    result = asyncio.run(run_scenario({ME: FakeClient()}, load_scenario(source), ME))

    assert sent == [(sum(map(ord, "@b")), "lunch", 1, "Ordered")]
    assert result["status"] == "ok"


@pytest.fixture
def message_calls(monkeypatch):
    recorded = []
    sent_ids = iter(range(811, 900))

    async def send_message(client, peer, message, waiting, reply_to=None, watch=None):
        recorded.append(("send", message["text"], reply_to))
        return {"status": "ok", "sent": {"id": next(sent_ids)}, "changes": [], "last_id": 900}

    def acting(name: str):
        async def act(client, peer, *args):
            if name == "delete":
                recorded.append((name, *args))
                return {"deleted": args[0]}
            *told, waiting, watch = args
            recorded.append((name, *told))
            return {"status": "ok", "changes": [], "last_id": 900}

        return act

    monkeypatch.setattr(scenario.messages, "send_message", send_message)
    for name, function in {
        "vote": "vote",
        "react": "react",
        "edit": "edit_message",
        "forward": "forward",
        "delete": "delete_messages",
    }.items():
        monkeypatch.setattr(scenario.messages, function, acting(name))
    return recorded


def run(tmp_path, steps: list[dict], peer: str | int = -1001234567890, accounts=(ME,)) -> dict:
    source = write_scenario(tmp_path, {"peer": peer, "steps": steps})
    clients = {name: FakeClient() for name in accounts}
    return asyncio.run(run_scenario(clients, load_scenario(source), ME))


def test_reply_goes_to_the_message_an_earlier_step_sent_even_as_another_account(tmp_path, message_calls):
    steps = [
        {"send": "buy cheap watches"},
        {"send": "/ban", "reply_to": {"step": 1}, "as": "bob"},
        {"send": "into the topic", "topic": 7},
    ]

    result = run(tmp_path, steps, accounts=(ME, "bob"))

    assert result["status"] == "ok"
    assert message_calls == [
        ("send", "buy cheap watches", None),
        ("send", "/ban", 811),
        ("send", "into the topic", 7),
    ]


def test_message_of_another_account_cannot_be_named_where_each_account_numbers_its_own(
    tmp_path, message_calls
):
    steps = [{"send": "hello"}, {"send": "/ban", "reply_to": {"step": 1}, "as": "bob"}]

    result = run(tmp_path, steps, peer="@my_bot", accounts=(ME, "bob"))

    assert result["steps"][-1]["error"] == "invalid_reference"


@pytest.mark.parametrize(
    "later",
    [
        {"delete": {"step": 1}},
        {"edit": {"message": {"step": 1}, "text": "final"}},
        {"react": {"emoji": "🔥", "message": {"step": 1}}},
        {"vote": {"options": [0], "message": {"step": 1}}},
        {"send": "/ban", "reply_to": {"step": 1}},
        {"forward": {"from": -1009999999999, "message": {"step": 1}}},
        {"forward": {"from": -1001234567890, "message": [5, {"step": 1}]}, "peer": -1001234567890},
    ],
)
def test_message_sent_to_one_chat_cannot_be_named_in_another(tmp_path, message_calls, later):
    steps = [{"send": "draft", "peer": -1005555555555}, later]

    result = run(tmp_path, steps)

    assert result["steps"][-1]["error"] == "invalid_reference"
    assert [call[0] for call in message_calls] == ["send"]


def test_forward_takes_a_step_message_from_the_chat_it_was_sent_to(tmp_path, message_calls):
    steps = [
        {"send": "draft", "peer": -1005555555555},
        {"forward": {"from": -1005555555555, "message": {"step": 1}}},
    ]

    result = run(tmp_path, steps)

    assert result["status"] == "ok"
    assert message_calls[-1][2] == [811]


def test_click_that_sent_nothing_cannot_be_referred_to(tmp_path, message_calls, monkeypatch):
    async def press_button(*args, **kwargs):
        return {"status": "ok", "callback": {"answered": True}, "changes": [], "last_id": 900}

    monkeypatch.setattr(scenario.clicks, "press_button", press_button)
    steps = [{"click": "Menu"}, {"send": "/ban", "reply_to": {"step": 1}}]

    result = run(tmp_path, steps)

    assert result["steps"][-1]["error"] == "invalid_reference"


@pytest.mark.parametrize(
    "first",
    [
        {"react": "👍"},
        {"vote": 0},
        {"wait": True},
        {"delete": 5},
        {"download": True},
        {"member": "@user"},
        {"join": "@chat"},
        {"ban": "@user"},
    ],
)
def test_step_that_never_sends_a_message_cannot_be_referred_to(tmp_path, first):
    steps = [first, {"send": "/ban", "reply_to": {"step": 1}}]

    with pytest.raises(AgentgError) as error:
        load_scenario(write_scenario(tmp_path, {"peer": -1001234567890, "steps": steps}))

    assert error.value.code == "invalid_scenario"


def test_steps_act_on_messages_by_id_or_by_the_step_that_sent_them(tmp_path, message_calls):
    steps = [
        {"send": "draft"},
        {"vote": 1},
        {"vote": {"options": [0, 2], "message": 5}},
        {"react": "👍"},
        {"react": {"emoji": "🔥", "message": {"step": 1}}},
        {"edit": {"message": {"step": 1}, "text": "final"}},
        {"forward": {"from": "@news", "message": [3, 4]}},
        {"delete": {"step": 1}},
    ]

    result = run(tmp_path, steps)

    assert result["status"] == "ok"
    assert message_calls[1:] == [
        ("vote", None, [1]),
        ("vote", 5, [0, 2]),
        ("react", None, "👍"),
        ("react", 811, "🔥"),
        ("edit", 811, "final"),
        ("forward", types.InputPeerUser(user_id=sum(map(ord, "@news")), access_hash=0), [3, 4]),
        ("delete", [811]),
    ]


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


def test_removal_ban_and_unban_are_steps_that_act_in_the_steps_chat(tmp_path, monkeypatch):
    acted = []

    def acting(name: str):
        async def act(client, chat, user, waiting, watch):
            acted.append((name, chat.channel_id, user.user_id, waiting is not None))
            return {"status": "ok", "changes": [], "last_id": 5} if waiting else {name: True}

        return act

    for name in ("remove_member", "ban", "unban"):
        monkeypatch.setattr(scenario.membership, name, acting(name))
    spammer = sum(map(ord, "@spammer"))
    steps = [{"ban": "@spammer", "expect": "banned"}, {"unban": "@spammer"}, {"remove_member": "@spammer"}]

    result = run(tmp_path, steps, peer=-1001234567890)

    assert result["status"] == "ok"
    assert acted == [
        ("ban", 1234567890, spammer, True),
        ("unban", 1234567890, spammer, False),
        ("remove_member", 1234567890, spammer, False),
    ]


def test_delete_steps_ask_telegram_once_whose_username_their_chat_has(tmp_path, monkeypatch):
    deleted_in = []

    class RenamedGroup(FakeClient):
        def __init__(self):
            self.asked = []

        async def get_entity(self, peer):
            self.asked.append(peer)
            return types.Channel(id=2, title="New owner of the name", photo=None, date=None, access_hash=2)

    async def delete_messages(client, peer, message_ids):
        deleted_in.append(peer)
        return {"deleted": message_ids}

    monkeypatch.setattr(scenario.messages, "delete_messages", delete_messages)
    client = RenamedGroup()
    source = write_scenario(tmp_path, {"peer": "@group", "steps": [{"delete": 811}, {"delete": 812}]})

    result = asyncio.run(run_scenario({ME: client}, load_scenario(source), ME))

    assert result["status"] == "ok"
    assert [peer for peer in client.asked if isinstance(peer, str)] == ["@group"]
    assert deleted_in[0] == types.InputPeerChannel(channel_id=2, access_hash=2)


@pytest.mark.parametrize(
    "step",
    [
        {"add_member": "@bot", "start": "ref"},
        {"react": "👍", "watch": "@other_chat", "expect_silence": True},
        {"delete": 5},
    ],
)
def test_wait_after_a_step_that_collected_nothing_in_its_chat_starts_before_that_step(
    tmp_path, calls, monkeypatch, step
):
    newest = [100]

    class Group(FakeClient):
        async def get_messages(self, peer, limit):
            return [type("Message", (), {"id": newest[0]})()]

    def answered_at_once(outcome: dict):
        async def act(*told, **options):
            newest[0] = 102
            return outcome

        return act

    seen_elsewhere = {"status": "ok", "changes": [], "last_id": 7}
    monkeypatch.setattr(scenario.membership, "add_member", answered_at_once({"added": True}))
    monkeypatch.setattr(scenario.messages, "react", answered_at_once(seen_elsewhere))
    monkeypatch.setattr(scenario.messages, "delete_messages", answered_at_once({"deleted": [5]}))
    steps = [step, {"wait": True, "expect": "Welcome"}]
    source = write_scenario(tmp_path, {"peer": -1001234567890, "steps": steps})

    result = asyncio.run(run_scenario({ME: Group()}, load_scenario(source), ME))

    assert result["status"] == "ok"
    assert [call[:2] for call in calls] == [("wait", 100)]

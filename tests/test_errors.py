from telethon import errors

from agentg.errors import NotAuthorized, describe_error


def test_every_error_class_becomes_json_with_its_exit_code():
    cases = [
        (NotAuthorized("not_authorized", "log in"), {"error": "not_authorized", "message": "log in"}, 3),
        (errors.AuthKeyUnregisteredError(request=None), {"error": "session_revoked"}, 3),
        (errors.AuthKeyNotFound(), {"error": "session_not_recognized"}, 3),
        (errors.FloodWaitError(request=None, capture=17), {"error": "flood_wait", "seconds": 17}, 5),
        (errors.MessageIdInvalidError(request=None), {"error": "message_id_invalid"}, 1),
        (
            errors.SlowModeWaitError(request=None, capture=30),
            {"error": "flood_wait", "cause": "slowmode_wait", "seconds": 30},
            5,
        ),
        (errors.PhoneMigrateError(request=None, capture=2), {"error": "phone_migrate"}, 1),
        (errors.FilePartMissingError(request=None, capture=3), {"error": "file_part_missing"}, 1),
        (errors.RPCError(request=None, message="SOME_NEW_ERROR", code=400), {"error": "some_new_error"}, 1),
        (FileNotFoundError("flow.json"), {"error": "file_not_found_error", "message": "flow.json"}, 1),
        (OSError("unreachable"), {"error": "os_error", "message": "unreachable"}, 1),
        (ConnectionError("no network"), {"error": "connection_error", "message": "no network"}, 1),
    ]

    for error, expected, exit_code in cases:
        payload, code = describe_error(error)
        assert payload.items() >= expected.items(), error
        assert code == exit_code, error

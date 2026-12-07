import threading
import time

from telethon.tl import types

from agentg import accounts
from agentg.accounts import Account
from agentg.config import editing_config, load_config


def test_parallel_config_writers_keep_both_entries():
    alice, bob = Account("alice"), Account("bob")
    inside = threading.Event()

    def slow_writer():
        with editing_config() as config:
            inside.set()
            time.sleep(0.3)
            config["accounts"]["alice"] = {"user_id": 1}

    writer = threading.Thread(target=slow_writer)
    writer.start()
    inside.wait()
    accounts.record_user(bob, types.User(id=2), "main")
    writer.join()

    assert set(load_config()["accounts"]) == {alice.name, bob.name}

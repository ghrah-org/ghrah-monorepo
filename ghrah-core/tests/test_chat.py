import asyncio
import sqlite3
from contextlib import closing

import pytest
from ghrah.legacy.chat import open_chat
from ghrah.legacy.chat.actor import (
    ActorAgent,
    ModelError,
)
from ghrah.legacy.chat.store import open_store
from ghrah.legacy.communication.submission import (
    InputError,
    Submission,
)


async def state(chat, index, expected):
    async with asyncio.timeout(3):
        while (turn := chat.list()["turns"][index])["state"] != expected:
            await asyncio.sleep(0.01)
    return turn


class Model:
    def __init__(self, fail=False):
        self.inputs = []
        self.release = asyncio.Event()
        self.fail = fail

    async def generate(self, messages):
        self.inputs.append(messages)
        await self.release.wait()
        if self.fail:
            raise ModelError("MODEL_TIMEOUT")
        return f"回复：{messages[-1].text}"


async def test_acceptance_precedes_model_and_context_survives_reopen(tmp_path):
    database = tmp_path / "chat.sqlite3"
    model = Model()
    async with open_chat(ActorAgent("Agent", "简洁回答", model), database) as chat:
        first = chat.append(Submission("one", "苹果"))
        assert first.created and first.state == "queued"
        assert (await state(chat, 0, "running"))["message_id"] == first.message_id
        repeated = chat.append(Submission("one", "苹果"))
        assert repeated.turn_id == first.turn_id and not repeated.created
        with pytest.raises(InputError, match="另一条消息"):
            chat.append(Submission("one", "梨"))
        model.release.set()
        done = await state(chat, 0, "completed")
        assert done["reply_to"] == first.message_id and done["reply"] == "回复：苹果"

    later = Model()
    later.release.set()
    async with open_chat(ActorAgent("Agent", "简洁回答", later), database) as chat:
        assert chat.list()["turns"][0] == done
        chat.append(Submission("two", "上次说了什么"))
        await state(chat, 1, "completed")
        assert [(message.role, message.text) for message in later.inputs[0]] == [
            ("system", "简洁回答"),
            ("user", "苹果"),
            ("assistant", "回复：苹果"),
            ("user", "上次说了什么"),
        ]


async def test_restart_preserves_queued_input_and_interrupts_running_turn(tmp_path):
    database = tmp_path / "chat.sqlite3"
    with open_store(database) as store:
        store.accept(Submission("first", "在运行"))
        store.claim()
        store.accept(Submission("second", "还在排队"))
        with pytest.raises(ValueError, match="已有运行实例"):
            with open_store(database):
                pytest.fail("重复打开同一个数据根")

    model = Model(fail=True)
    model.release.set()
    async with open_chat(ActorAgent("Agent", "", model), database) as chat:
        assert (await state(chat, 0, "interrupted"))["error"] == "TURN_INTERRUPTED"
        failed = await state(chat, 1, "failed")
        assert failed["reply_id"] is None and failed["error"] == "MODEL_TIMEOUT"
        assert [message.text for message in model.inputs[0]] == ["还在排队"]


def test_database_ownership_and_input_bounds(tmp_path):
    database = tmp_path / "old.sqlite3"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("CREATE TABLE other_table (value TEXT)")
    with pytest.raises(ValueError, match="版本不兼容"):
        with open_store(database):
            pytest.fail("旧数据库被错误识别为聊天库")
    with pytest.raises(InputError, match="4096"):
        Submission("one", "汉" * 2000)
    with pytest.raises(InputError, match="编码"):
        Submission("one", chr(0xD800))


async def test_failed_reply_commit_never_appears_completed(tmp_path):
    database = tmp_path / "chat.sqlite3"
    model = Model()
    async with open_chat(ActorAgent("Agent", "", model), database) as chat:
        chat.append(Submission("one", "输入"))
        await state(chat, 0, "running")
        assert chat.status() == {"state": "busy", "running": 1, "queued": 0}
        with closing(sqlite3.connect(database)) as writer, writer:
            writer.execute("""
                CREATE TRIGGER fail_reply BEFORE UPDATE ON turns
                WHEN NEW.state = 'completed' BEGIN
                    SELECT RAISE(ABORT, 'reply commit denied');
                END
            """)
        model.release.set()
        with pytest.raises(sqlite3.IntegrityError, match="reply commit denied"):
            await chat.task
        row = chat.list()["turns"][0]
        assert row["state"] == "running" and row["reply_id"] is None
    with open_store(database) as store:
        assert store.recent()["turns"][0]["state"] == "interrupted"

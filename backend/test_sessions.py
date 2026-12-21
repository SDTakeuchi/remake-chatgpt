import json
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from ulid import ULID

import main
from sessions import SessionConflict, SessionStore


class SessionStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "chat.sqlite3"
        self.store = SessionStore(self.path)
        self.store.initialize()
        self.session = self.store.create()

    def test_reopens_file_with_ordered_isolated_sessions(self) -> None:
        other = self.store.create()
        self.assertLess(ULID.from_str(self.session.id), ULID.from_str(other.id))
        self.store.append_turn(
            self.session.id, 0, "一つ目", "回答１", title="会話の要約"
        )
        self.store.append_turn(self.session.id, 1, "二つ目", "回答２", title="別の題名")
        self.store.append_turn(other.id, 0, "別の話", "別の回答")

        reopened = SessionStore(self.path)
        reopened.initialize()
        session = reopened.get(self.session.id)
        self.assertIsNotNone(session)
        assert session is not None
        self.assertEqual(session.title, "会話の要約")
        self.assertEqual(session.version, 2)
        self.assertEqual(
            [message.content for message in session.messages],
            ["一つ目", "回答１", "二つ目", "回答２"],
        )
        self.assertEqual(len(reopened.list()), 2)

    def test_write_failure_rolls_back_both_messages_and_revision(self) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                """CREATE TRIGGER refuse_answer BEFORE INSERT ON messages
                   WHEN NEW.role = 'assistant'
                   BEGIN SELECT RAISE(ABORT, 'test write failure'); END"""
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.append_turn(
                self.session.id, 0, "question", "answer", title="Generated title"
            )
        session = self.store.get(self.session.id)
        assert session is not None
        self.assertEqual(session.messages, [])
        self.assertEqual(session.version, 0)
        self.assertEqual(session.title, self.session.title)

    def test_concurrent_writes_allow_only_one_commit_at_same_revision(self) -> None:
        def send(text: str) -> bool:
            try:
                self.store.append_turn(self.session.id, 0, text, "reply")
                return True
            except SessionConflict:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            accepted = list(pool.map(send, ["first", "second"]))
        self.assertEqual(sum(accepted), 1)
        session = self.store.get(self.session.id)
        assert session is not None
        self.assertEqual(session.version, 1)
        self.assertEqual(len(session.messages), 2)


class SessionHTTPTests(unittest.TestCase):
    def test_saved_history_is_used_and_failed_reply_is_provisional(self) -> None:
        seen: list[list[str]] = []
        generate = AsyncMock(return_value=AIMessage(content="  A short\n summary  "))

        async def fake_stream(_model, messages):
            seen.append([message.content for message in messages])
            yield "返答"
            if messages[-1].content == "fail":
                raise RuntimeError("provider down")
            yield "です。"

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict(
                os.environ, {"CHAT_DB_PATH": str(Path(directory) / "chat.sqlite3")}
            ),
            patch.object(main, "load_config", return_value={"llm": {}}),
            patch.object(main, "create_chat_model") as create_model,
            patch.object(main, "stream_chat", new=fake_stream),
            TestClient(main.app, base_url="http://localhost") as client,
        ):
            create_model.return_value.ainvoke = generate
            created = client.post("/sessions", json={})
            self.assertEqual(created.status_code, 201)
            session_url = "/sessions/" + created.json()["id"]
            for index, text in enumerate(["first", "second"]):
                reply = client.post(
                    f"{session_url}/messages",
                    json={"content": text, "expected_version": index},
                )
                self.assertIn("data: [DONE]", reply.text)
                titles = [
                    event["title"]
                    for line in reply.text.splitlines()
                    if line.startswith("data: {")
                    and "title" in (event := json.loads(line[6:]))
                ]
                self.assertEqual(titles, ["A short summary"] if index == 0 else [])
            self.assertEqual(seen[1], ["first", "返答です。", "second"])
            failed = client.post(
                f"{session_url}/messages",
                json={"content": "fail", "expected_version": 2},
            )
            self.assertIn('"error"', failed.text)
            self.assertNotIn("[DONE]", failed.text)
            stale = client.post(
                f"{session_url}/messages",
                json={"content": "duplicate", "expected_version": 1},
            )
            self.assertEqual(stale.status_code, 409)

            legacy = client.post(
                "/chat", json={"messages": [{"role": "user", "content": "legacy"}]}
            )
            self.assertIn("data: [DONE]", legacy.text)
            self.assertEqual(len(client.get("/sessions").json()), 1)
            saved = client.get(session_url).json()
            self.assertEqual(saved["version"], 2)
            self.assertEqual(saved["title"], "A short summary")
            self.assertEqual(
                [message["content"] for message in saved["messages"]],
                ["first", "返答です。", "second", "返答です。"],
            )
            generate.assert_awaited_once()
            self.assertEqual(generate.await_args.args[0][-1].content, "first")

            legacy_id = str(uuid4())
            empty = client.post("/sessions", json={}).json()
            with closing(sqlite3.connect(Path(directory) / "chat.sqlite3")) as db, db:
                db.execute(
                    """INSERT INTO sessions (id, title, version, created_at, updated_at)
                       SELECT ?, title, version, created_at, updated_at
                       FROM sessions WHERE id = ?""",
                    (legacy_id, empty["id"]),
                )

            legacy_url = f"/sessions/{legacy_id}"
            self.assertEqual(client.get(legacy_url).status_code, 422)
            body = {"content": "first", "expected_version": 0}
            self.assertEqual(
                client.post(f"{legacy_url}/messages", json=body).status_code, 422
            )
            self.assertEqual(
                {session["id"] for session in client.get("/sessions").json()},
                {created.json()["id"], empty["id"]},
            )

            generate.side_effect = RuntimeError("title provider down")
            empty_url = f"/sessions/{empty['id']}"
            reply = client.post(f"{empty_url}/messages", json=body)
            self.assertIn("data: [DONE]", reply.text)
            saved = client.get(empty_url).json()
            self.assertEqual(saved["title"], empty["title"])
            self.assertEqual(saved["version"], 1)

"""A file-backed SQLite store for the single-user chat app."""

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from ulid import ULID

from schemas import ChatMessage, SessionDetail, SessionSummary


class SessionConflict(Exception):
    """The session changed after the caller read its history."""


class SessionStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            db.execute("PRAGMA journal_mode = WAL").fetchone()
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 1:
                return
            if version != 0:
                raise RuntimeError(f"Unsupported chat database schema: {version}")
            db.executescript(
                """
                BEGIN;
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY NOT NULL,
                    title TEXT NOT NULL,
                    version INTEGER NOT NULL CHECK (version >= 0),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS sessions_recency
                    ON sessions (updated_at DESC, id DESC);
                CREATE TABLE IF NOT EXISTS messages (
                    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                    position INTEGER NOT NULL CHECK (position > 0),
                    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
                    content TEXT NOT NULL,
                    PRIMARY KEY (session_id, position)
                );
                PRAGMA user_version = 1;
                COMMIT;
                """
            )

    def create(self) -> SessionSummary:
        now = self._timestamp()
        session = SessionSummary(
            id=str(ULID()),
            title="新しい会話",
            version=0,
            created_at=now,
            updated_at=now,
        )
        with closing(self._connect()) as db, db:
            db.execute(
                """INSERT INTO sessions (id, title, version, created_at, updated_at)
                   VALUES (:id, :title, :version, :created_at, :updated_at)""",
                session.model_dump(),
            )
        return session

    def list(self) -> list[SessionSummary]:
        with closing(self._connect()) as db:
            # Earlier builds stored UUIDs with hyphens. Keep those rows off the list.
            rows = db.execute(
                """SELECT * FROM sessions WHERE length(id) = 26
                   ORDER BY updated_at DESC, id DESC"""
            )
            return [SessionSummary(**dict(row)) for row in rows]

    def get(self, session_id: str) -> SessionDetail | None:
        with closing(self._connect()) as db, db:
            db.execute("BEGIN")
            row = db.execute(
                "SELECT * FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
            if row is None:
                return None
            messages = db.execute(
                """SELECT role, content FROM messages
                   WHERE session_id = ? ORDER BY position""",
                (session_id,),
            )
            return SessionDetail(
                **dict(row),
                messages=[ChatMessage(**dict(message)) for message in messages],
            )

    def append_turn(
        self,
        session_id: str,
        expected_version: int,
        user: str,
        assistant: str,
        *,
        title: str | None = None,
    ) -> None:
        with closing(self._connect()) as db, db:
            updated = db.execute(
                """UPDATE sessions
                   SET version = version + 1, updated_at = ?,
                       title = CASE WHEN version = 0 THEN COALESCE(?, title)
                                    ELSE title END
                   WHERE id = ? AND version = ?""",
                (self._timestamp(), title, session_id, expected_version),
            )
            if updated.rowcount != 1:
                raise SessionConflict
            position = expected_version * 2 + 1
            db.executemany(
                """INSERT INTO messages (session_id, position, role, content)
                   VALUES (?, ?, ?, ?)""",
                (
                    (session_id, position, "user", user),
                    (session_id, position + 1, "assistant", assistant),
                ),
            )

    @staticmethod
    def _timestamp() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="milliseconds")

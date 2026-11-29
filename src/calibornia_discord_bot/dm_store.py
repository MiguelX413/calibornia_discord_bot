"""SQLite storage for DM notices, forwarded copies, and deletion requests."""

import asyncio
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import NamedTuple

from discord.utils import snowflake_time

RETENTION_SECONDS = 30 * 24 * 60 * 60


class StaffCopy(NamedTuple):
    channel_id: int
    message_id: int


class PendingDeletion(NamedTuple):
    message_id: int
    channel_id: int
    staff_channel_id: int
    staff_message_id: int


class DmStore:
    def __init__(self, path: str | Path) -> None:
        self.path = path

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        # Store snowflakes as TEXT to preserve unsigned IDs and match the Rust DB.
        with closing(sqlite3.connect(self.path, timeout=5)) as connection, connection:
            connection.row_factory = sqlite3.Row
            # Serialize schema upgrades, including concurrent first use after an update.
            connection.execute("BEGIN IMMEDIATE")
            self._prepare_schema(connection)
            yield connection

    def _prepare_schema(self, connection: sqlite3.Connection) -> None:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS dm_notices (user_id TEXT PRIMARY KEY NOT NULL)"
        )
        connection.execute(
            "CREATE TABLE IF NOT EXISTS dm_forwards ("
            "message_id TEXT PRIMARY KEY NOT NULL, "
            "user_id TEXT NOT NULL, channel_id TEXT NOT NULL, "
            "staff_channel_id TEXT NOT NULL, staff_message_id TEXT NOT NULL, "
            "forwarded_at INTEGER NOT NULL DEFAULT 0)"
        )
        columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(dm_forwards)")
        }
        if "forwarded_at" not in columns:
            connection.execute(
                "ALTER TABLE dm_forwards ADD COLUMN "
                "forwarded_at INTEGER NOT NULL DEFAULT 0"
            )
            # Existing staff-message snowflakes tell us when each copy was sent.
            for row in connection.execute(
                "SELECT message_id, staff_message_id FROM dm_forwards"
            ).fetchall():
                sent_at = int(snowflake_time(int(row["staff_message_id"])).timestamp())
                connection.execute(
                    "UPDATE dm_forwards SET forwarded_at = ? WHERE message_id = ?",
                    (sent_at, row["message_id"]),
                )
        connection.execute(
            "CREATE TABLE IF NOT EXISTS dm_deletions ("
            "message_id TEXT PRIMARY KEY NOT NULL, channel_id TEXT NOT NULL, "
            "deleted_at INTEGER NOT NULL)"
        )

    def _has_notice(self, user_id: int) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM dm_notices WHERE user_id = ?", (str(user_id),)
            ).fetchone()
            return row is not None

    def _record_notice(self, user_id: int) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO dm_notices (user_id) VALUES (?)",
                (str(user_id),),
            )

    async def has_notice(self, user_id: int) -> bool:
        return await asyncio.to_thread(self._has_notice, user_id)

    async def record_notice(self, user_id: int) -> None:
        await asyncio.to_thread(self._record_notice, user_id)

    def _record_forward(
        self,
        message_id: int,
        user_id: int,
        channel_id: int,
        staff_channel_id: int,
        staff_message_id: int,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO dm_forwards "
                "(message_id, user_id, channel_id, staff_channel_id, staff_message_id, "
                "forwarded_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    str(message_id),
                    str(user_id),
                    str(channel_id),
                    str(staff_channel_id),
                    str(staff_message_id),
                    int(time.time()),
                ),
            )

    async def record_forward(
        self,
        message_id: int,
        user_id: int,
        channel_id: int,
        staff_channel_id: int,
        staff_message_id: int,
    ) -> None:
        await asyncio.to_thread(
            self._record_forward,
            message_id,
            user_id,
            channel_id,
            staff_channel_id,
            staff_message_id,
        )

    def _staff_copy(
        self, message_id: int, user_id: int | None, channel_id: int
    ) -> StaffCopy | None:
        owner = str(user_id) if user_id is not None else None
        with self._connect() as connection:
            row = connection.execute(
                "SELECT staff_channel_id, staff_message_id FROM dm_forwards "
                "WHERE message_id = ? AND channel_id = ? AND forwarded_at > ? "
                "AND (? IS NULL OR user_id = ?)",
                (
                    str(message_id),
                    str(channel_id),
                    int(time.time()) - RETENTION_SECONDS,
                    owner,
                    owner,
                ),
            ).fetchone()
            if row is None:
                return None
            return StaffCopy(
                channel_id=int(row["staff_channel_id"]),
                message_id=int(row["staff_message_id"]),
            )

    async def staff_copy(
        self, message_id: int, user_id: int | None, channel_id: int
    ) -> StaffCopy | None:
        return await asyncio.to_thread(
            self._staff_copy, message_id, user_id, channel_id
        )

    def _record_deletion(self, message_id: int, channel_id: int) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO dm_deletions "
                "(message_id, channel_id, deleted_at) VALUES (?, ?, ?)",
                (str(message_id), str(channel_id), int(time.time())),
            )

    async def record_deletion(self, message_id: int, channel_id: int) -> None:
        await asyncio.to_thread(self._record_deletion, message_id, channel_id)

    def _deletion_requested(self, message_id: int, channel_id: int) -> bool:
        with self._connect() as connection:
            return (
                connection.execute(
                    "SELECT 1 FROM dm_deletions "
                    "WHERE message_id = ? AND channel_id = ? "
                    "AND deleted_at > ?",
                    (
                        str(message_id),
                        str(channel_id),
                        int(time.time()) - RETENTION_SECONDS,
                    ),
                ).fetchone()
                is not None
            )

    async def deletion_requested(self, message_id: int, channel_id: int) -> bool:
        return await asyncio.to_thread(self._deletion_requested, message_id, channel_id)

    def _clear_deletion(self, message_id: int, channel_id: int) -> None:
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM dm_deletions WHERE message_id = ? AND channel_id = ?",
                (str(message_id), str(channel_id)),
            )

    async def clear_deletion(self, message_id: int, channel_id: int) -> None:
        await asyncio.to_thread(self._clear_deletion, message_id, channel_id)

    def _pending_deletions(self) -> list[PendingDeletion]:
        with self._connect() as connection:
            cutoff = int(time.time()) - RETENTION_SECONDS
            rows = connection.execute(
                "SELECT f.message_id, f.channel_id, "
                "f.staff_channel_id, f.staff_message_id "
                "FROM dm_forwards f JOIN dm_deletions d "
                "ON f.message_id = d.message_id AND f.channel_id = d.channel_id "
                "WHERE f.forwarded_at > ? AND d.deleted_at > ?",
                (cutoff, cutoff),
            )
            return [
                PendingDeletion(
                    message_id=int(row["message_id"]),
                    channel_id=int(row["channel_id"]),
                    staff_channel_id=int(row["staff_channel_id"]),
                    staff_message_id=int(row["staff_message_id"]),
                )
                for row in rows
            ]

    async def pending_deletions(self) -> list[PendingDeletion]:
        return await asyncio.to_thread(self._pending_deletions)

    def _prune(self) -> None:
        with self._connect() as connection:
            cutoff = int(time.time()) - RETENTION_SECONDS
            connection.execute(
                "DELETE FROM dm_forwards WHERE forwarded_at <= ?", (cutoff,)
            )
            connection.execute(
                "DELETE FROM dm_deletions WHERE deleted_at <= ?", (cutoff,)
            )

    async def prune(self) -> None:
        await asyncio.to_thread(self._prune)

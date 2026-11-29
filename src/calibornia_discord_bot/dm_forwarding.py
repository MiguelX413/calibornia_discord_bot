"""DM forwarding notices and first-message undo."""

import asyncio
import os
import re
import sqlite3
from collections.abc import Awaitable, Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from weakref import WeakValueDictionary

import discord

NOTICE = (
    "Hey! Quick pesterlog heads-up: your DMs and attachments get forwarded to "
    "the Calibornia staff. You can use the button below to delete the staff "
    "copy of your first message, though someone may already have read or saved "
    "it. Anything you send after this still gets forwarded."
)
UNFORWARDED = (
    "All set! The staff copy of your first message is gone. "
    "Someone may already have read or saved it, though. "
    "Just a heads-up: any more DMs you send will still go to the Calibornia staff."
)


class DmNoticeStore:
    def __init__(self, path: str | Path) -> None:
        self.path = path

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        # Store snowflakes as TEXT to preserve unsigned IDs and match the Rust DB.
        with closing(sqlite3.connect(self.path, timeout=5)) as connection, connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS dm_notices "
                "(user_id TEXT PRIMARY KEY NOT NULL)"
            )
            yield connection

    def _contains(self, user_id: int) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM dm_notices WHERE user_id = ?", (str(user_id),)
            ).fetchone()
            return row is not None

    def _record(self, user_id: int) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO dm_notices (user_id) VALUES (?)",
                (str(user_id),),
            )

    async def contains(self, user_id: int) -> bool:
        return await asyncio.to_thread(self._contains, user_id)

    async def record(self, user_id: int) -> None:
        await asyncio.to_thread(self._record, user_id)


class DmForwarding:
    def __init__(self, staff_channel_id: int, path: str | Path | None = None) -> None:
        self.staff_channel_id = staff_channel_id
        if path is None:
            path = os.getenv("DM_NOTICE_DB_PATH", "dm-notices.sqlite3")
        self.store = DmNoticeStore(path)
        self._users: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()

    async def forward(
        self,
        message: discord.Message,
        forward: Callable[[], Awaitable[discord.Message]],
    ) -> None:
        if message.author.bot or message.guild is not None:
            return
        lock = self._users.setdefault(message.author.id, asyncio.Lock())
        async with lock:
            if await self.store.contains(message.author.id):
                await forward()
                return
            notice = await message.channel.send(NOTICE)
            forwarded = await forward()
            view = discord.ui.View(timeout=None)
            view.add_item(
                discord.ui.Button(
                    label="Unforward first message",
                    style=discord.ButtonStyle.danger,
                    custom_id=f"dm_unforward:{message.author.id}:{forwarded.id}",
                )
            )
            try:
                await notice.edit(view=view)
            except Exception:
                # Do not keep a first staff copy without the promised undo.
                await forwarded.delete()
                raise
            finally:
                # Interactions are handled by custom_id, not an in-memory view.
                view.stop()
            await self.store.record(message.author.id)

    async def handle_interaction(
        self, bot: discord.Bot, interaction: discord.Interaction
    ) -> bool:
        if interaction.type != discord.InteractionType.component:
            return False
        match = re.fullmatch(
            r"dm_unforward:([1-9][0-9]*):([1-9][0-9]*)", interaction.custom_id or ""
        )
        if match is None:
            return False
        owner, forwarded_id = map(int, match.groups())
        if (
            interaction.guild_id is not None
            or interaction.user is None
            or interaction.user.id != owner
            or interaction.message is None
            or bot.user is None
            or interaction.message.author.id != bot.user.id
        ):
            await interaction.response.send_message(
                "Oops! Only the person who sent this DM can use this button.",
                ephemeral=True,
            )
            return True
        await interaction.response.defer()
        forwarded = bot.get_partial_messageable(
            self.staff_channel_id
        ).get_partial_message(forwarded_id)
        try:
            # Pycord types this alias as Message.delete, even on PartialMessage.
            await forwarded.delete()  # type: ignore[misc]
        except discord.HTTPException as exc:
            if not (isinstance(exc, discord.NotFound) and exc.code == 10008):
                await interaction.edit_original_response(
                    content=f"{NOTICE}\n\nOops, I couldn't delete the staff copy. "
                    "Please try the button again."
                )
                raise
        await interaction.edit_original_response(content=UNFORWARDED, view=None)
        return True

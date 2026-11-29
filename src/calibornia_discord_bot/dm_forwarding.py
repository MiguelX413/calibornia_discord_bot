"""DM forwarding notices and removal of staff copies."""

import asyncio
import logging
import os
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from weakref import WeakValueDictionary

import discord

from .dm_store import DmStore

logger = logging.getLogger(__name__)

NOTICE = (
    "Hey! Pesterlog heads-up: your DMs and attachments go to Calibornia staff. "
    "The button below removes their copy of your first message, but someone "
    "may already have read or saved it.\n\n"
    "Later DMs get forwarded too. For 30 days after each DM, deleting it while "
    "I'm online removes its staff copy. Or use Apps → Remove staff copy in "
    "the DM's right-click or long-press menu."
)
UNFORWARDED = (
    "All set! The staff copy of your first message is gone. "
    "Someone may already have read or saved it, though. "
    "Just a heads-up: any more DMs you send will still go to the Calibornia staff."
)


async def _delete_staff_copy(
    bot: discord.Bot, channel_id: int, message_id: int
) -> None:
    message = bot.get_partial_messageable(channel_id).get_partial_message(message_id)
    await _delete_message(message)


async def _delete_message(message: discord.Message | discord.PartialMessage) -> None:
    try:
        # Pycord types this alias as Message.delete, even on PartialMessage.
        await message.delete()  # type: ignore[misc]
    except discord.NotFound as exc:
        if exc.code != 10008:  # Unknown Message means the copy is already gone.
            raise


class DmForwarding:
    def __init__(self, staff_channel_id: int, path: str | Path | None = None) -> None:
        self.staff_channel_id = staff_channel_id
        if path is None:
            path = os.getenv("DM_NOTICE_DB_PATH", "dm-notices.sqlite3")
        self.store = DmStore(path)
        self._user_locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()

    async def forward(
        self,
        message: discord.Message,
        send_to_staff: Callable[[], Awaitable[discord.Message]],
    ) -> None:
        if message.author.bot or message.guild is not None:
            return
        lock = self._user_locks.setdefault(message.author.id, asyncio.Lock())
        async with lock:
            if await self.store.deletion_requested(message.id, message.channel.id):
                return
            if await self.store.staff_copy(
                message.id, message.author.id, message.channel.id
            ):
                return
            notice = None
            if not await self.store.has_notice(message.author.id):
                notice = await message.channel.send(NOTICE)
            forwarded = await send_to_staff()
            try:
                await self.store.record_forward(
                    message.id,
                    message.author.id,
                    message.channel.id,
                    self.staff_channel_id,
                    forwarded.id,
                )
            except Exception:
                # Don't leave a copy that the sender cannot remove.
                await _delete_message(forwarded)
                raise
            if await self.store.deletion_requested(message.id, message.channel.id):
                try:
                    await _delete_message(forwarded)
                    await self.store.clear_deletion(message.id, message.channel.id)
                except discord.HTTPException as exc:
                    logger.warning(
                        "Couldn't remove deleted DM %s's staff copy: %s",
                        message.id,
                        exc,
                    )
            if notice is None:
                return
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
                await self.store.record_notice(message.author.id)
            except Exception:
                # Do not keep a first staff copy without the promised undo.
                await _delete_message(forwarded)
                raise
            finally:
                # Interactions are handled by custom_id, not an in-memory view.
                view.stop()

    async def message_deleted(
        self, bot: discord.Bot, event: discord.RawMessageDeleteEvent
    ) -> None:
        if event.guild_id is not None:
            return
        # Save the request first: forwarding may not have saved its mapping yet.
        await self.store.record_deletion(event.message_id, event.channel_id)
        staff_copy = await self.store.staff_copy(
            event.message_id, user_id=None, channel_id=event.channel_id
        )
        if staff_copy is not None:
            try:
                await _delete_staff_copy(
                    bot, staff_copy.channel_id, staff_copy.message_id
                )
            except discord.HTTPException as exc:
                logger.warning(
                    "Couldn't remove deleted DM %s's staff copy: %s",
                    event.message_id,
                    exc,
                )
                return
            await self.store.clear_deletion(event.message_id, event.channel_id)

    async def maintain(self, bot: discord.Bot) -> None:
        await self.store.prune()
        for deletion in await self.store.pending_deletions():
            try:
                await _delete_staff_copy(
                    bot, deletion.staff_channel_id, deletion.staff_message_id
                )
            except discord.HTTPException as exc:
                logger.warning(
                    "Couldn't retry staff-copy removal for DM %s: %s",
                    deletion.message_id,
                    exc,
                )
                continue
            await self.store.clear_deletion(deletion.message_id, deletion.channel_id)

    async def remove_staff_copy(
        self, ctx: discord.ApplicationContext, message: discord.Message
    ) -> None:
        if ctx.guild is not None or message.guild is not None:
            await ctx.respond("Use this on a DM you sent me!", ephemeral=True)
            return
        if message.author.id != ctx.user.id or message.channel.id != ctx.channel_id:
            await ctx.respond(
                "You can only remove staff copies of your own DMs to me.",
                ephemeral=True,
            )
            return
        await ctx.defer(ephemeral=True)
        lock = self._user_locks.setdefault(ctx.user.id, asyncio.Lock())
        async with lock:
            staff_copy = await self.store.staff_copy(
                message.id, ctx.user.id, ctx.channel_id
            )
            if staff_copy is None:
                await ctx.edit(
                    content=(
                        "I don't have a staff copy recorded for that one. "
                        "I only keep the links for 30 days. If it's an older DM, "
                        "try its first-message button if you have one."
                    )
                )
                return
            try:
                await _delete_staff_copy(
                    ctx.bot, staff_copy.channel_id, staff_copy.message_id
                )
            except discord.HTTPException as exc:
                logger.warning(
                    "Couldn't remove staff copy of DM %s: %s", message.id, exc
                )
                await ctx.edit(
                    content=(
                        "Oops, I couldn't remove the staff copy. "
                        "Please try again in a bit, or ask staff for a hand "
                        "if it keeps happening."
                    )
                )
                return
        await ctx.edit(
            content=(
                "Staff copy deleted! Someone may already have read or saved it, though."
            )
        )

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
        try:
            await _delete_staff_copy(bot, self.staff_channel_id, forwarded_id)
        except discord.HTTPException:
            await interaction.edit_original_response(
                content=f"{NOTICE}\n\nOops, I couldn't delete the staff copy. "
                "Please try the button again."
            )
            raise
        await interaction.edit_original_response(content=UNFORWARDED, view=None)
        return True

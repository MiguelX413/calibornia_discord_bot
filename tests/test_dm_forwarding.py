import asyncio
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord

from calibornia_discord_bot import bot
from calibornia_discord_bot.dm_forwarding import (
    NOTICE,
    UNFORWARDED,
    DmForwarding,
)
from calibornia_discord_bot.dm_store import RETENTION_SECONDS, DmStore


def http_error(cls=discord.Forbidden, code=50013, status=403):
    return cls(
        SimpleNamespace(status=status, reason="test error"),
        {"code": code, "message": "test error"},
    )


class DmForwardingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "notices.sqlite3"
        self.forwarding = DmForwarding(900, self.path)
        self.notice = SimpleNamespace(edit=AsyncMock())
        self.message = SimpleNamespace(
            id=111,
            author=SimpleNamespace(id=123, bot=False),
            guild=None,
            channel=SimpleNamespace(id=321, send=AsyncMock(return_value=self.notice)),
        )
        self.staff_copy = SimpleNamespace(id=456, delete=AsyncMock())
        self.forward = AsyncMock(return_value=self.staff_copy)
        self.client = Mock()
        self.client.user = SimpleNamespace(id=789)
        partial_channel = self.client.get_partial_messageable.return_value
        partial_channel.get_partial_message.return_value = self.staff_copy
        self.interaction = SimpleNamespace(
            type=discord.InteractionType.component,
            custom_id="dm_unforward:123:456",
            guild_id=None,
            user=self.message.author,
            message=SimpleNamespace(author=self.client.user),
            response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
            edit_original_response=AsyncMock(),
        )

        self.ctx = SimpleNamespace(
            guild=None,
            channel_id=321,
            user=self.message.author,
            bot=self.client,
            defer=AsyncMock(),
            edit=AsyncMock(),
            respond=AsyncMock(),
        )

    async def test_first_dm_discloses_before_forwarding_and_attaches_exact_copy(self):
        events = []

        async def send_notice(*args):
            events.append("notice")
            return self.notice

        async def forward():
            events.append("forward")
            return self.staff_copy

        self.message.channel.send.side_effect = send_notice
        await self.forwarding.forward(self.message, forward)
        self.assertEqual(events, ["notice", "forward"])
        self.message.channel.send.assert_awaited_once_with(NOTICE)
        view = self.notice.edit.await_args.kwargs["view"]
        self.assertEqual(view.children[0].custom_id, "dm_unforward:123:456")
        self.assertEqual(view.children[0].label, "Unforward first message")
        self.assertTrue(await self.forwarding.store.has_notice(123))

    async def test_later_dms_and_restart_do_not_repeat_disclosure(self):
        await self.forwarding.forward(self.message, self.forward)
        self.message.id += 1
        await DmForwarding(900, self.path).forward(self.message, self.forward)
        self.message.channel.send.assert_awaited_once()
        self.assertEqual(self.forward.await_count, 2)

    async def test_simultaneous_first_dms_only_disclose_once(self):
        messages = [
            SimpleNamespace(**(vars(self.message) | {"id": i})) for i in range(5)
        ]
        await asyncio.gather(
            *(self.forwarding.forward(message, self.forward) for message in messages)
        )
        self.message.channel.send.assert_awaited_once()
        self.assertEqual(self.forward.await_count, 5)

    async def test_guild_messages_and_bots_are_not_forwarded(self):
        self.message.guild = object()
        await self.forwarding.forward(self.message, self.forward)
        self.message.guild = None
        self.message.author.bot = True
        await self.forwarding.forward(self.message, self.forward)
        self.message.channel.send.assert_not_awaited()
        self.forward.assert_not_awaited()

    async def test_failed_disclosure_does_not_forward_or_record(self):
        self.message.channel.send.side_effect = http_error()
        with self.assertRaises(discord.Forbidden):
            await self.forwarding.forward(self.message, self.forward)
        self.forward.assert_not_awaited()
        self.assertFalse(await self.forwarding.store.has_notice(123))

    async def test_failed_forward_does_not_record_and_next_dm_retries(self):
        self.forward.side_effect = http_error()
        with self.assertRaises(discord.Forbidden):
            await self.forwarding.forward(self.message, self.forward)
        self.assertFalse(await self.forwarding.store.has_notice(123))
        self.forward.side_effect = None
        await self.forwarding.forward(self.message, self.forward)
        self.assertTrue(await self.forwarding.store.has_notice(123))

    async def test_button_failure_removes_staff_copy_and_does_not_record(self):
        self.notice.edit.side_effect = http_error()
        with self.assertRaises(discord.Forbidden):
            await self.forwarding.forward(self.message, self.forward)
        self.staff_copy.delete.assert_awaited_once()
        self.assertFalse(await self.forwarding.store.has_notice(123))

    async def test_rollback_keeps_original_error_if_auto_delete_already_removed_copy(
        self,
    ):
        error = http_error()

        async def edit(**kwargs):
            await self.forwarding.message_deleted(
                self.client,
                discord.RawMessageDeleteEvent({"id": "111", "channel_id": "321"}),
            )
            self.staff_copy.delete.side_effect = http_error(
                discord.NotFound, 10008, 404
            )
            raise error

        self.notice.edit.side_effect = edit
        with self.assertRaises(discord.Forbidden) as raised:
            await self.forwarding.forward(self.message, self.forward)
        self.assertIs(raised.exception, error)
        self.assertEqual(self.staff_copy.delete.await_count, 2)
        self.assertFalse(await self.forwarding.store.has_notice(123))

    async def test_unwritable_database_prevents_undisclosed_forwarding(self):
        forwarding = DmForwarding(
            900, Path(self.temp.name) / "missing" / "notices.sqlite3"
        )
        with self.assertRaises(sqlite3.OperationalError):
            await forwarding.forward(self.message, self.forward)
        self.forward.assert_not_awaited()
        self.message.channel.send.assert_not_awaited()

    async def test_unforward_works_after_restart_and_defers_before_deleting(self):
        async def delete():
            self.interaction.response.defer.assert_awaited_once()

        self.staff_copy.delete.side_effect = delete
        handled = await DmForwarding(900, self.path).handle_interaction(
            self.client, self.interaction
        )
        self.assertTrue(handled)
        self.client.get_partial_messageable.assert_called_once_with(900)
        self.client.get_partial_messageable.return_value.get_partial_message.assert_called_once_with(
            456
        )
        self.interaction.edit_original_response.assert_awaited_once_with(
            content=UNFORWARDED, view=None
        )

    async def test_unforward_does_not_disable_future_forwarding(self):
        await self.forwarding.forward(self.message, self.forward)
        await self.forwarding.handle_interaction(self.client, self.interaction)
        self.message.id += 1
        await self.forwarding.forward(self.message, self.forward)
        self.assertEqual(self.forward.await_count, 2)
        self.message.channel.send.assert_awaited_once()

    async def test_only_sender_in_dm_on_bot_message_can_unforward(self):
        invalid = [
            {"user": SimpleNamespace(id=999)},
            {"guild_id": 111},
            {"message": SimpleNamespace(author=SimpleNamespace(id=999))},
            {"message": None},
            {"user": None},
        ]
        for overrides in invalid:
            with self.subTest(overrides=overrides):
                interaction = SimpleNamespace(**(vars(self.interaction) | overrides))
                self.assertTrue(
                    await self.forwarding.handle_interaction(self.client, interaction)
                )
        self.staff_copy.delete.assert_not_awaited()
        self.assertEqual(
            self.interaction.response.send_message.await_count, len(invalid)
        )

    async def test_unrelated_or_malformed_interactions_are_ignored(self):
        for custom_id in [
            "verify_without_intro:123",
            "dm_unforward:0:456",
            "dm_unforward:123:0",
            "dm_unforward:123:456:789",
            "dm_unforward:abc:456",
            None,
        ]:
            self.interaction.custom_id = custom_id
            self.assertFalse(
                await self.forwarding.handle_interaction(self.client, self.interaction)
            )
        self.staff_copy.delete.assert_not_awaited()

    async def test_already_deleted_copy_is_success(self):
        self.staff_copy.delete.side_effect = http_error(discord.NotFound, 10008, 404)
        await self.forwarding.handle_interaction(self.client, self.interaction)
        self.interaction.edit_original_response.assert_awaited_once_with(
            content=UNFORWARDED, view=None
        )

    async def test_delete_failure_retains_button_for_retry(self):
        self.staff_copy.delete.side_effect = http_error()
        with self.assertRaises(discord.Forbidden):
            await self.forwarding.handle_interaction(self.client, self.interaction)
        edit = self.interaction.edit_original_response.await_args.kwargs
        self.assertIn("Please try the button again", edit["content"])
        self.assertNotIn("view", edit)
        self.staff_copy.delete.side_effect = None
        await self.forwarding.handle_interaction(self.client, self.interaction)
        self.assertEqual(
            self.interaction.edit_original_response.await_args.kwargs["content"],
            UNFORWARDED,
        )

    async def test_store_is_compatible_with_rust_and_full_unsigned_ids(self):
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.executescript(
                "CREATE TABLE dm_notices (user_id TEXT PRIMARY KEY NOT NULL);"
                "INSERT INTO dm_notices VALUES ('123');"
            )
        store = DmStore(self.path)
        self.assertTrue(await store.has_notice(123))
        await asyncio.gather(
            store.record_notice(2**64 - 1), store.record_notice(2**64 - 1)
        )
        self.assertTrue(await DmStore(self.path).has_notice(2**64 - 1))
        self.assertFalse(await store.has_notice(124))
        await store.record_forward(2**64 - 1, 123, 321, 900, 2**64 - 2)
        self.assertEqual(
            await DmStore(self.path).staff_copy(2**64 - 1, 123, 321),
            (900, 2**64 - 2),
        )

    async def test_each_dm_has_a_persistent_staff_copy_mapping(self):
        second = SimpleNamespace(**(vars(self.message) | {"id": 112}))
        self.forward.side_effect = [self.staff_copy, SimpleNamespace(id=457)]
        await self.forwarding.forward(self.message, self.forward)
        await self.forwarding.forward(second, self.forward)
        store = DmStore(self.path)
        self.assertEqual(await store.staff_copy(111, 123, 321), (900, 456))
        self.assertEqual(await store.staff_copy(112, 123, 321), (900, 457))
        self.assertIsNone(await store.staff_copy(111, 999, 321))
        self.assertIsNone(await store.staff_copy(111, 123, 999))
        self.message.channel.send.assert_awaited_once()

    async def test_duplicate_dm_event_is_not_forwarded_twice(self):
        await self.forwarding.forward(self.message, self.forward)
        await self.forwarding.forward(self.message, self.forward)
        self.forward.assert_awaited_once()
        self.message.channel.send.assert_awaited_once()

    async def test_mapping_save_failure_removes_untracked_staff_copy(self):
        with patch.object(
            self.forwarding.store,
            "record_forward",
            side_effect=sqlite3.OperationalError("disk full"),
        ):
            with self.assertRaises(sqlite3.OperationalError):
                await self.forwarding.forward(self.message, self.forward)
        self.staff_copy.delete.assert_awaited_once()
        self.assertIsNone(await self.forwarding.store.staff_copy(111, 123, 321))
        self.assertFalse(await self.forwarding.store.has_notice(123))

    async def test_context_menu_removes_copy_after_restart(self):
        await self.forwarding.forward(self.message, self.forward)

        async def delete():
            self.ctx.defer.assert_awaited_once_with(ephemeral=True)

        self.staff_copy.delete.side_effect = delete
        await DmForwarding(999, self.path).remove_staff_copy(self.ctx, self.message)
        # Use the saved staff channel, even if configuration changed after restart.
        self.client.get_partial_messageable.assert_called_once_with(900)
        self.staff_copy.delete.assert_awaited_once()
        self.ctx.edit.assert_awaited_once_with(
            content=(
                "Staff copy deleted! Someone may already have read or saved it, though."
            )
        )
        self.ctx.respond.assert_not_awaited()

    async def test_context_menu_rejects_other_senders_guilds_and_channels(self):
        await self.forwarding.forward(self.message, self.forward)
        invalid = [
            {"user": SimpleNamespace(id=999)},
            {"guild": object()},
            {"channel_id": 999},
        ]
        for overrides in invalid:
            with self.subTest(overrides=overrides):
                ctx = SimpleNamespace(**(vars(self.ctx) | overrides))
                await self.forwarding.remove_staff_copy(ctx, self.message)
        self.staff_copy.delete.assert_not_awaited()
        self.ctx.defer.assert_not_awaited()
        self.assertEqual(self.ctx.respond.await_count, len(invalid))
        self.assertTrue(self.ctx.respond.await_args.kwargs["ephemeral"])

    async def test_context_menu_checks_saved_owner_and_channel(self):
        for owner, channel in [(999, 321), (123, 999)]:
            with self.subTest(owner=owner, channel=channel):
                message = SimpleNamespace(
                    **(vars(self.message) | {"id": owner + channel})
                )
                await self.forwarding.store.record_forward(
                    message.id, owner, channel, 900, 456
                )
                await self.forwarding.remove_staff_copy(self.ctx, message)
                self.assertIn(
                    "don't have a staff copy recorded",
                    self.ctx.edit.await_args.kwargs["content"],
                )
        self.staff_copy.delete.assert_not_awaited()

    async def test_unrecorded_older_dm_gets_a_friendly_reply_without_deleting(self):
        await self.forwarding.remove_staff_copy(self.ctx, self.message)
        self.assertIn("older DM", self.ctx.edit.await_args.kwargs["content"])
        self.staff_copy.delete.assert_not_awaited()

    async def test_context_menu_and_first_message_button_can_both_be_used(self):
        await self.forwarding.forward(self.message, self.forward)
        await self.forwarding.remove_staff_copy(self.ctx, self.message)
        self.staff_copy.delete.side_effect = http_error(discord.NotFound, 10008, 404)
        await self.forwarding.handle_interaction(self.client, self.interaction)
        await self.forwarding.remove_staff_copy(self.ctx, self.message)
        self.assertEqual(self.staff_copy.delete.await_count, 3)
        self.assertTrue(
            self.ctx.edit.await_args.kwargs["content"].startswith("Staff copy deleted!")
        )
        self.interaction.edit_original_response.assert_awaited_once_with(
            content=UNFORWARDED, view=None
        )

    async def test_context_menu_delete_failure_can_be_retried(self):
        await self.forwarding.forward(self.message, self.forward)
        self.staff_copy.delete.side_effect = http_error()
        with self.assertLogs("calibornia_discord_bot.dm_forwarding", level="WARNING"):
            await self.forwarding.remove_staff_copy(self.ctx, self.message)
        self.assertIn("couldn't remove", self.ctx.edit.await_args.kwargs["content"])
        self.staff_copy.delete.side_effect = None
        await self.forwarding.remove_staff_copy(self.ctx, self.message)
        self.assertTrue(
            self.ctx.edit.await_args.kwargs["content"].startswith("Staff copy deleted!")
        )
        self.assertEqual(
            await self.forwarding.store.staff_copy(111, 123, 321), (900, 456)
        )

    async def test_removal_acknowledges_then_waits_for_in_progress_forward(self):
        started = asyncio.Event()
        release = asyncio.Event()
        acknowledged = asyncio.Event()

        async def forward():
            started.set()
            await release.wait()
            return self.staff_copy

        async def defer(**kwargs):
            acknowledged.set()

        self.ctx.defer.side_effect = defer
        forward_task = asyncio.create_task(
            self.forwarding.forward(self.message, forward)
        )
        await asyncio.wait_for(started.wait(), 1)
        remove_task = asyncio.create_task(
            self.forwarding.remove_staff_copy(self.ctx, self.message)
        )
        try:
            await asyncio.wait_for(acknowledged.wait(), 1)
            self.staff_copy.delete.assert_not_awaited()
        finally:
            release.set()
            await asyncio.wait_for(asyncio.gather(forward_task, remove_task), 1)
        self.staff_copy.delete.assert_awaited_once()

    async def test_context_menu_registration_and_callback(self):
        command = bot.remove_staff_copy
        payload = command.to_dict()
        self.assertEqual(payload["name"], "Remove staff copy")
        self.assertEqual(payload["type"], 3)
        self.assertEqual(payload["contexts"], [1])  # BOT_DM only.
        self.assertEqual(payload["integration_types"], [0])  # Existing guild install.
        self.assertIsNone(command.guild_ids)
        self.assertEqual(command.checks, [])  # DMers don't need a staff role.
        with patch.object(bot.dave_bot, "dm_forwarding", self.forwarding):
            await self.forwarding.forward(self.message, self.forward)
            await command.callback(self.ctx, self.message)
        self.staff_copy.delete.assert_awaited_once()

    async def test_raw_dm_delete_removes_copy_without_a_cached_message(self):
        await self.forwarding.forward(self.message, self.forward)
        event = discord.RawMessageDeleteEvent({"id": "111", "channel_id": "321"})
        self.assertIsNone(event.cached_message)
        self.client.dm_forwarding = self.forwarding
        await bot.DaveBot.on_raw_message_delete(self.client, event)
        self.staff_copy.delete.assert_awaited_once()
        self.assertFalse(await self.forwarding.store.deletion_requested(111, 321))

    async def test_guild_or_wrong_channel_delete_does_not_remove_dm_copy(self):
        await self.forwarding.forward(self.message, self.forward)
        for data in [
            {"id": "111", "channel_id": "321", "guild_id": "888"},
            {"id": "111", "channel_id": "999"},
            {"id": "456", "channel_id": "900", "guild_id": "888"},
        ]:
            await self.forwarding.message_deleted(
                self.client, discord.RawMessageDeleteEvent(data)
            )
        self.staff_copy.delete.assert_not_awaited()

    async def test_delete_before_forwarding_prevents_a_staff_copy(self):
        event = discord.RawMessageDeleteEvent({"id": "111", "channel_id": "321"})
        await self.forwarding.message_deleted(self.client, event)
        await self.forwarding.forward(self.message, self.forward)
        self.forward.assert_not_awaited()
        self.message.channel.send.assert_not_awaited()

    async def test_delete_during_forwarding_removes_copy_once_mapping_is_saved(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def forward():
            started.set()
            await release.wait()
            return self.staff_copy

        task = asyncio.create_task(self.forwarding.forward(self.message, forward))
        try:
            await asyncio.wait_for(started.wait(), 1)
            await self.forwarding.message_deleted(
                self.client,
                discord.RawMessageDeleteEvent({"id": "111", "channel_id": "321"}),
            )
            self.staff_copy.delete.assert_not_awaited()
        finally:
            release.set()
            await asyncio.wait_for(task, 1)
        self.staff_copy.delete.assert_awaited_once()
        self.assertFalse(await self.forwarding.store.deletion_requested(111, 321))

    async def test_failed_auto_delete_is_retried_after_restart(self):
        await self.forwarding.forward(self.message, self.forward)
        self.staff_copy.delete.side_effect = http_error()
        with self.assertLogs("calibornia_discord_bot.dm_forwarding", level="WARNING"):
            await self.forwarding.message_deleted(
                self.client,
                discord.RawMessageDeleteEvent({"id": "111", "channel_id": "321"}),
            )
        self.assertTrue(await self.forwarding.store.deletion_requested(111, 321))
        self.staff_copy.delete.side_effect = None
        restarted = DmForwarding(900, self.path)
        await restarted.maintain(self.client)
        self.assertEqual(self.staff_copy.delete.await_count, 2)
        self.assertFalse(await restarted.store.deletion_requested(111, 321))
        await restarted.maintain(self.client)
        self.assertEqual(self.staff_copy.delete.await_count, 2)

    async def test_auto_delete_is_idempotent_when_copy_is_already_gone(self):
        await self.forwarding.forward(self.message, self.forward)
        self.staff_copy.delete.side_effect = http_error(discord.NotFound, 10008, 404)
        event = discord.RawMessageDeleteEvent({"id": "111", "channel_id": "321"})
        await self.forwarding.message_deleted(self.client, event)
        await self.forwarding.message_deleted(self.client, event)
        self.assertFalse(await self.forwarding.store.deletion_requested(111, 321))
        self.assertEqual(self.staff_copy.delete.await_count, 2)

    async def test_mapping_expiry_and_cleanup_leave_notice_recipients_alone(self):
        start = 2_000_000_000
        with patch("calibornia_discord_bot.dm_store.time.time", return_value=start):
            await self.forwarding.forward(self.message, self.forward)
            await self.forwarding.store.record_deletion(777, 321)
        with patch(
            "calibornia_discord_bot.dm_store.time.time",
            return_value=start + RETENTION_SECONDS - 1,
        ):
            self.assertEqual(
                await self.forwarding.store.staff_copy(111, 123, 321), (900, 456)
            )
        with patch(
            "calibornia_discord_bot.dm_store.time.time",
            return_value=start + RETENTION_SECONDS,
        ):
            self.assertIsNone(await self.forwarding.store.staff_copy(111, 123, 321))
            self.assertFalse(await self.forwarding.store.deletion_requested(777, 321))
            await self.forwarding.store.record_forward(112, 123, 321, 900, 457)
            await self.forwarding.store.prune()
            self.assertTrue(await self.forwarding.store.has_notice(123))
            self.assertEqual(
                await self.forwarding.store.staff_copy(112, 123, 321), (900, 457)
            )
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(
                connection.execute("SELECT message_id FROM dm_forwards").fetchall(),
                [("112",)],
            )
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM dm_deletions").fetchone()[0], 0
            )
        self.staff_copy.delete.assert_not_awaited()

    async def test_30_day_limit_applies_to_context_menu_but_not_legacy_button(self):
        start = 2_000_000_000
        with patch("calibornia_discord_bot.dm_store.time.time", return_value=start):
            await self.forwarding.forward(self.message, self.forward)
        with patch(
            "calibornia_discord_bot.dm_store.time.time",
            return_value=start + RETENTION_SECONDS,
        ):
            await self.forwarding.remove_staff_copy(self.ctx, self.message)
            self.assertIn("30 days", self.ctx.edit.await_args.kwargs["content"])
            self.staff_copy.delete.assert_not_awaited()
            await self.forwarding.handle_interaction(self.client, self.interaction)
            self.staff_copy.delete.assert_awaited_once()

    async def test_legacy_mapping_schema_gets_timestamps_from_staff_message_ids(self):
        now = int(time.time())
        recent = discord.utils.time_snowflake(datetime.fromtimestamp(now - 60, UTC))
        old = discord.utils.time_snowflake(
            datetime.fromtimestamp(now - RETENTION_SECONDS - 60, UTC)
        )
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute(
                "CREATE TABLE dm_forwards (message_id TEXT PRIMARY KEY NOT NULL, "
                "user_id TEXT NOT NULL, channel_id TEXT NOT NULL, "
                "staff_channel_id TEXT NOT NULL, staff_message_id TEXT NOT NULL)"
            )
            connection.executemany(
                "INSERT INTO dm_forwards VALUES (?, ?, ?, ?, ?)",
                [
                    ("111", "123", "321", "900", str(recent)),
                    ("112", "123", "321", "900", str(old)),
                ],
            )
        # Concurrent first use must not race the additive schema upgrade.
        await asyncio.gather(
            self.forwarding.store.prune(), self.forwarding.store.has_notice(123)
        )
        self.assertEqual(
            await self.forwarding.store.staff_copy(111, 123, 321), (900, recent)
        )
        self.assertIsNone(await self.forwarding.store.staff_copy(112, 123, 321))

    async def test_cleanup_loop_starts_once_and_stops_when_bot_closes(self):
        client = bot.DaveBot(intents=discord.Intents.none())
        client.dm_forwarding = self.forwarding
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def maintain(_bot):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        try:
            with patch.object(
                self.forwarding, "maintain", new=AsyncMock(side_effect=maintain)
            ) as cleanup:
                await client.on_ready()
                await asyncio.wait_for(started.wait(), 1)
                task = client._dm_maintenance.get_task()
                await client.on_ready()
                self.assertIs(client._dm_maintenance.get_task(), task)
                cleanup.assert_awaited_once_with(client)
                await client.close()
                self.assertTrue(stopped.is_set())
                self.assertTrue(task.done())
        finally:
            await client.close()

    async def test_bot_preserves_application_command_routing(self):
        client = bot.DaveBot(intents=discord.Intents.none())
        try:
            for handled in (False, True):
                with (
                    self.subTest(handled=handled),
                    patch.object(
                        client.dm_forwarding,
                        "handle_interaction",
                        new=AsyncMock(return_value=handled),
                    ),
                    patch.object(
                        client, "process_application_commands", new=AsyncMock()
                    ) as process,
                ):
                    await client.on_interaction(self.interaction)
                    if handled:
                        process.assert_not_awaited()
                    else:
                        process.assert_awaited_once_with(self.interaction)
        finally:
            await client.close()

    async def test_real_pycord_interaction_deletes_exact_staff_copy_after_restart(self):
        client = bot.DaveBot(intents=discord.Intents.none())
        client.dm_forwarding = DmForwarding(900, self.path)
        bot_user = {
            "id": "789",
            "username": "DaveBot",
            "discriminator": "0",
            "avatar": None,
            "bot": True,
        }
        client._connection.user = discord.ClientUser(
            state=client._connection, data=bot_user
        )
        interaction = discord.Interaction(
            state=client._connection,
            data={
                "id": "1000000000000000000",
                "application_id": "789",
                "type": 3,
                "token": "offline-test",
                "version": 1,
                "channel_id": "321",
                "user": {
                    "id": "123",
                    "username": "Sender",
                    "discriminator": "0",
                    "avatar": None,
                },
                "data": {"custom_id": "dm_unforward:123:456", "component_type": 2},
                "message": {
                    "id": "999",
                    "channel_id": "321",
                    "author": bot_user,
                    "content": NOTICE,
                    "timestamp": "2026-11-29T00:00:00+00:00",
                    "edited_timestamp": None,
                    "tts": False,
                    "mention_everyone": False,
                    "mentions": [],
                    "mention_roles": [],
                    "attachments": [],
                    "embeds": [],
                    "pinned": False,
                    "type": 0,
                },
            },
        )
        try:
            with (
                patch.object(client.http, "delete_message", new=AsyncMock()) as delete,
                patch.object(discord.InteractionResponse, "defer", new=AsyncMock()),
                patch.object(
                    discord.Interaction, "edit_original_response", new=AsyncMock()
                ) as edit,
            ):
                await client.on_interaction(interaction)
                delete.assert_awaited_once_with(900, 456, reason=None)
                edit.assert_awaited_once_with(content=UNFORWARDED, view=None)
        finally:
            await client.close()

    async def test_real_pycord_context_menu_resolves_dm_and_deletes_exact_copy(self):
        from discord.webhook.async_ import async_context

        await self.forwarding.forward(self.message, self.forward)
        client = bot.DaveBot(intents=discord.Intents.none())
        bot_user = {
            "id": "789",
            "username": "DaveBot",
            "discriminator": "0",
            "avatar": None,
            "bot": True,
        }
        sender = {
            "id": "123",
            "username": "Sender",
            "discriminator": "0",
            "avatar": None,
        }
        client._connection.user = discord.ClientUser(
            state=client._connection, data=bot_user
        )
        message = {
            "id": "111",
            "channel_id": "321",
            "author": sender,
            "content": "hello",
            "timestamp": "2026-11-29T00:00:00+00:00",
            "edited_timestamp": None,
            "tts": False,
            "mention_everyone": False,
            "mentions": [],
            "mention_roles": [],
            "attachments": [],
            "embeds": [],
            "pinned": False,
            "type": 0,
        }
        interaction = discord.Interaction(
            state=client._connection,
            data={
                "id": "1000000000000000000",
                "application_id": "789",
                "type": 2,
                "token": "offline-test",
                "version": 1,
                "context": 1,
                "channel_id": "321",
                "user": sender,
                "channel": {"id": "321", "type": 1, "recipients": [sender]},
                "data": {
                    "id": "999",
                    "name": "Remove staff copy",
                    "type": 3,
                    "target_id": "111",
                    "resolved": {"messages": {"111": message}},
                },
            },
        )
        adapter = SimpleNamespace(
            create_interaction_response=AsyncMock(return_value={"interaction": {}}),
            edit_original_interaction_response=AsyncMock(
                return_value=(message | {"id": "888", "author": bot_user, "flags": 64})
            ),
        )
        token = async_context.set(adapter)
        try:

            async def delete(*args, **kwargs):
                self.assertTrue(interaction.response.is_done())
                acknowledgement = adapter.create_interaction_response.await_args.kwargs
                self.assertEqual(acknowledgement["type"], 5)
                self.assertEqual(acknowledgement["data"]["flags"], 64)

            with (
                patch.object(
                    client.http, "delete_message", new=AsyncMock(side_effect=delete)
                ) as remove,
                patch.object(
                    bot.dave_bot, "dm_forwarding", DmForwarding(900, self.path)
                ),
            ):
                ctx = discord.ApplicationContext(client, interaction)
                await bot.remove_staff_copy.invoke(ctx)
                remove.assert_awaited_once_with(900, 456, reason=None)
            payload = adapter.edit_original_interaction_response.await_args.kwargs[
                "payload"
            ]
            self.assertTrue(payload["content"].startswith("Staff copy deleted!"))
        finally:
            async_context.reset(token)
            await client.close()

    async def test_forward_helper_preserves_attachments_and_sticker_fallback(self):
        attachment = SimpleNamespace(to_file=AsyncMock(return_value="file"))
        self.message.attachments = [attachment]
        self.message.stickers = ["sticker"]
        staff = SimpleNamespace(send=AsyncMock(return_value=self.staff_copy))
        staff.send.side_effect = [http_error(), self.staff_copy]
        with (
            patch.object(bot, "_new_message_embed", return_value="embed"),
            patch.object(bot, "_text_channel", return_value=staff),
        ):
            result = await bot._forward_dm(self.client, self.message)
        self.assertIs(result, self.staff_copy)
        attachment.to_file.assert_awaited_once_with(use_cached=True)
        self.assertEqual(staff.send.await_args_list[0].kwargs["stickers"], ["sticker"])
        self.assertEqual(staff.send.await_args.kwargs["files"], ["file"])


def tearDownModule():
    # Importing the existing global bot creates a loop outside the isolated tests.
    if not bot.dave_bot.loop.is_closed():
        bot.dave_bot.loop.close()


if __name__ == "__main__":
    unittest.main()

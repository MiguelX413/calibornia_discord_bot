import asyncio
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord

from calibornia_discord_bot import bot
from calibornia_discord_bot.dm_forwarding import (
    NOTICE,
    UNFORWARDED,
    DmForwarding,
    DmNoticeStore,
)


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
            author=SimpleNamespace(id=123, bot=False),
            guild=None,
            channel=SimpleNamespace(send=AsyncMock(return_value=self.notice)),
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
        self.assertTrue(await self.forwarding.store.contains(123))

    async def test_later_dms_and_restart_do_not_repeat_disclosure(self):
        await self.forwarding.forward(self.message, self.forward)
        await DmForwarding(900, self.path).forward(self.message, self.forward)
        self.message.channel.send.assert_awaited_once()
        self.assertEqual(self.forward.await_count, 2)

    async def test_simultaneous_first_dms_only_disclose_once(self):
        await asyncio.gather(
            *(self.forwarding.forward(self.message, self.forward) for _ in range(5))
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
        self.assertFalse(await self.forwarding.store.contains(123))

    async def test_failed_forward_does_not_record_and_next_dm_retries(self):
        self.forward.side_effect = http_error()
        with self.assertRaises(discord.Forbidden):
            await self.forwarding.forward(self.message, self.forward)
        self.assertFalse(await self.forwarding.store.contains(123))
        self.forward.side_effect = None
        await self.forwarding.forward(self.message, self.forward)
        self.assertTrue(await self.forwarding.store.contains(123))

    async def test_button_failure_removes_staff_copy_and_does_not_record(self):
        self.notice.edit.side_effect = http_error()
        with self.assertRaises(discord.Forbidden):
            await self.forwarding.forward(self.message, self.forward)
        self.staff_copy.delete.assert_awaited_once()
        self.assertFalse(await self.forwarding.store.contains(123))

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
        store = DmNoticeStore(self.path)
        self.assertTrue(await store.contains(123))
        await asyncio.gather(store.record(2**64 - 1), store.record(2**64 - 1))
        self.assertTrue(await DmNoticeStore(self.path).contains(2**64 - 1))
        self.assertFalse(await store.contains(124))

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

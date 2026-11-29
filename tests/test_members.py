import unittest
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord

from calibornia_discord_bot import bot


class MemberJoinTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.roles = {
            bot.ROLES[name]: SimpleNamespace(id=bot.ROLES[name])
            for name in bot.DEFAULT_JOIN_ROLE_NAMES
        }
        self.member = SimpleNamespace(
            id=123,
            bot=False,
            mention="<@123>",
            add_roles=AsyncMock(),
            send=AsyncMock(),
        )
        self.member.guild = SimpleNamespace(
            members=[self.member], get_role=self.roles.get
        )
        self.channel = SimpleNamespace(send=AsyncMock())

    async def welcome(self):
        with patch.object(bot, "_text_channel", return_value=self.channel):
            await bot.DaveBot.on_member_join(Mock(), self.member)

    async def test_existing_roles_are_assigned_and_member_is_welcomed(self):
        await self.welcome()
        self.member.add_roles.assert_awaited_once_with(*self.roles.values())
        self.channel.send.assert_awaited_once()
        self.member.send.assert_awaited_once()
        self.assertIn("We now number 1!", self.channel.send.await_args.args[0])

    async def test_deleted_role_is_skipped_and_remaining_roles_are_assigned(self):
        del self.roles[bot.ROLES["color_divider"]]
        with self.assertLogs(bot.logger, level="WARNING") as logs:
            await self.welcome()
        self.member.add_roles.assert_awaited_once_with(*self.roles.values())
        self.assertIn("color_divider", logs.output[0])
        self.channel.send.assert_awaited_once()
        self.member.send.assert_awaited_once()

    async def test_no_remaining_roles_still_welcomes_member(self):
        self.roles.clear()
        with self.assertLogs(bot.logger, level="WARNING"):
            await self.welcome()
        self.member.add_roles.assert_not_awaited()
        self.channel.send.assert_awaited_once()
        self.member.send.assert_awaited_once()

    async def test_role_assignment_failure_does_not_stop_welcome_messages(self):
        for error_type, status in [(discord.Forbidden, 403), (discord.NotFound, 404)]:
            with self.subTest(error=error_type):
                self.member.add_roles.side_effect = error_type(
                    SimpleNamespace(status=status, reason="test error"),
                    {"code": 50013, "message": "test error"},
                )
                self.channel.send.reset_mock()
                self.member.send.reset_mock()
                with self.assertLogs(bot.logger, level="WARNING") as logs:
                    await self.welcome()
                self.assertIn("Failed to add default roles for 123", logs.output[0])
                self.channel.send.assert_awaited_once()
                self.member.send.assert_awaited_once()

    async def test_special_413th_member_welcome_is_preserved(self):
        self.member.guild.members = [self.member] * 413
        await self.welcome()
        self.channel.send.assert_awaited_once_with(
            "<@123> is number 413... the holy number..."
        )
        self.assertIn("We now number 413!", self.member.send.await_args.args[0])


class ListUnverifiedTests(unittest.IsolatedAsyncioTestCase):
    async def test_empty_list_gets_a_private_response(self):
        verified = SimpleNamespace(
            bot=False,
            joined_at=datetime(2026, 1, 1, tzinfo=UTC),
            roles=[SimpleNamespace(id=bot.ROLES["member"])],
        )
        bot_member = SimpleNamespace(bot=True)
        unknown_join_date = SimpleNamespace(bot=False, joined_at=None, roles=[])
        for members in ([], [verified, bot_member, unknown_join_date]):
            with self.subTest(members=members):
                ctx = SimpleNamespace(
                    guild=SimpleNamespace(members=members), respond=AsyncMock()
                )
                await bot.list_unverified.callback(ctx)
                ctx.respond.assert_awaited_once_with(
                    "All clear! No unverified members to list. :)", ephemeral=True
                )

    async def test_nonempty_list_keeps_join_order_and_private_response(self):
        older = SimpleNamespace(
            bot=False,
            roles=[],
            mention="<@123>",
            joined_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
        newer = SimpleNamespace(
            bot=False,
            roles=[],
            mention="<@456>",
            joined_at=datetime(2026, 1, 2, tzinfo=UTC),
        )
        ctx = SimpleNamespace(
            guild=SimpleNamespace(members=[newer, older]), respond=AsyncMock()
        )
        await bot.list_unverified.callback(ctx)
        ctx.respond.assert_awaited_once_with(
            "<@123>: <t:1767225600>\n<@456>: <t:1767312000>", ephemeral=True
        )


if __name__ == "__main__":
    unittest.main()

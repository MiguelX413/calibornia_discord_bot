import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord

from calibornia_discord_bot import bot


class VerificationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.roles = {
            bot.ROLES[name]: SimpleNamespace(id=bot.ROLES[name])
            for name in ("member", "unverified")
        }
        self.guild = SimpleNamespace(get_role=self.roles.get)
        self.member = Mock(spec=discord.Member, id=123, mention="<@123>", roles=[])
        self.member.add_roles = AsyncMock()
        self.member.remove_roles = AsyncMock()
        self.member.send = AsyncMock()
        self.modlog = SimpleNamespace(send=AsyncMock())
        self.staff = SimpleNamespace(mention="<@456>")
        self.message = SimpleNamespace(id=999, add_reaction=AsyncMock())
        self.ctx = SimpleNamespace(
            guild=self.guild,
            user=self.staff,
            respond=AsyncMock(),
            defer=AsyncMock(),
            edit=AsyncMock(),
        )
        self.interaction = SimpleNamespace(
            guild=self.guild,
            user=self.staff,
            response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
            edit_original_response=AsyncMock(),
        )
        self.channel_patch = patch.object(
            bot, "_text_channel", return_value=self.modlog
        )
        self.channel_patch.start()
        self.addCleanup(self.channel_patch.stop)
        self.emoji_patch = patch.object(bot, "_emoji", return_value="👍")
        self.emoji_patch.start()
        self.addCleanup(self.emoji_patch.stop)

    async def assert_welcome_after_roles(self, content):
        self.member.add_roles.assert_awaited_once_with(self.roles[bot.ROLES["member"]])
        self.member.remove_roles.assert_awaited_once_with(
            self.roles[bot.ROLES["unverified"]]
        )

    async def test_intro_verification_keeps_roles_welcome_log_and_reaction(self):
        async def add_roles(*roles):
            self.ctx.defer.assert_awaited_once_with(ephemeral=True)

        self.member.add_roles.side_effect = add_roles
        self.member.send.side_effect = self.assert_welcome_after_roles
        with patch.object(bot, "_new_message_embed", return_value="intro embed"):
            await bot._verify(self.ctx, self.member, self.message)
        self.member.send.assert_awaited_once_with(
            "You're verified! Welcome to Calibornia! :)"
        )
        self.ctx.defer.assert_awaited_once_with(ephemeral=True)
        self.ctx.edit.assert_awaited_once_with(content="Verified! :)")
        self.modlog.send.assert_awaited_once_with(
            "<@456> verified <@123>", embed="intro embed"
        )
        self.message.add_reaction.assert_awaited_once_with("👍")

    async def test_button_verification_keeps_roles_welcome_and_log(self):
        async def add_roles(*roles):
            self.interaction.response.defer.assert_awaited_once_with(
                ephemeral=True, invisible=False
            )

        self.member.add_roles.side_effect = add_roles
        self.member.send.side_effect = self.assert_welcome_after_roles
        view = bot.VerificationView(self.member)
        try:
            await view.children[0].callback(self.interaction)
        finally:
            view.stop()
        self.member.send.assert_awaited_once_with(
            "You're verified! Welcome to Calibornia! :)"
        )
        self.interaction.response.defer.assert_awaited_once_with(
            ephemeral=True, invisible=False
        )
        self.interaction.edit_original_response.assert_awaited_once_with(
            content="Verified! :)"
        )
        self.modlog.send.assert_awaited_once_with(
            "<@456> verified <@123> without an intro"
        )

    async def test_role_failure_does_not_announce_success(self):
        self.member.add_roles.side_effect = discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"),
            {"code": 50013, "message": "Missing Permissions"},
        )
        with self.assertRaises(discord.Forbidden):
            await bot._verify(self.ctx, self.member, self.message)
        self.ctx.defer.assert_awaited_once_with(ephemeral=True)
        self.member.send.assert_not_awaited()
        self.ctx.edit.assert_not_awaited()
        self.modlog.send.assert_not_awaited()
        self.message.add_reaction.assert_not_awaited()

    async def test_optional_followup_failures_still_confirm_verification(self):
        error = discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"),
            {"code": 50013, "message": "Missing Permissions"},
        )
        self.member.send.side_effect = error
        self.modlog.send.side_effect = error
        self.message.add_reaction.side_effect = error
        with (
            patch.object(bot, "_new_message_embed", return_value="intro embed"),
            self.assertLogs(bot.logger, level="WARNING"),
        ):
            await bot._verify(self.ctx, self.member, self.message)
        result = self.ctx.edit.await_args.kwargs["content"]
        self.assertTrue(result.startswith("Verified! :)"))
        self.assertIn("couldn't DM them", result)
        self.assertIn("couldn't write the mod log", result)
        self.assertIn("couldn't add the reaction", result)
        self.modlog.send.assert_awaited_once()
        self.message.add_reaction.assert_awaited_once()

    async def test_slow_welcome_dm_does_not_hold_up_log_or_reaction(self):
        logged = asyncio.Event()
        reacted = asyncio.Event()

        async def dm(content):
            await logged.wait()
            await reacted.wait()

        async def log(*args, **kwargs):
            logged.set()

        async def react(emoji):
            reacted.set()

        self.member.send.side_effect = dm
        self.modlog.send.side_effect = log
        self.message.add_reaction.side_effect = react
        with patch.object(bot, "_new_message_embed", return_value="intro embed"):
            await asyncio.wait_for(bot._verify(self.ctx, self.member, self.message), 1)
        self.ctx.edit.assert_awaited_once_with(content="Verified! :)")

    async def test_confirmation_prompt_does_not_defer_or_change_roles(self):
        await bot._verify(self.ctx, self.member)
        self.ctx.defer.assert_not_awaited()
        self.member.add_roles.assert_not_awaited()
        self.ctx.respond.assert_awaited_once()
        self.ctx.respond.await_args.kwargs["view"].stop()

    async def test_missing_role_does_not_start_a_partial_update(self):
        del self.roles[bot.ROLES["unverified"]]
        with self.assertRaises(RuntimeError):
            await bot._verify(self.ctx, self.member, self.message)
        self.member.add_roles.assert_not_awaited()
        self.member.remove_roles.assert_not_awaited()
        self.member.send.assert_not_awaited()


class ChunkLinesTests(unittest.TestCase):
    def test_chunk_boundaries_and_newlines(self):
        cases = [
            ([], 5, []),
            (["abc", "d"], 5, ["abc\nd"]),
            (["abc", "de"], 5, ["abc", "de"]),
            (["abc", "de", "fg"], 5, ["abc", "de\nfg"]),
            (["", "", "x"], 2, ["\n", "x"]),
            (["👍", "❤️"], 4, ["👍\n❤️"]),
            (["long line", "x"], 5, ["long line", "x"]),
        ]
        for lines, limit, expected in cases:
            with self.subTest(lines=lines, limit=limit):
                self.assertEqual(bot._chunk_lines(lines, limit), expected)

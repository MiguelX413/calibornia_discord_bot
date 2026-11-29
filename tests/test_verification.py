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
        self.message = SimpleNamespace(add_reaction=AsyncMock())
        self.ctx = SimpleNamespace(
            guild=self.guild, user=self.staff, respond=AsyncMock()
        )
        self.interaction = SimpleNamespace(
            guild=self.guild,
            user=self.staff,
            response=SimpleNamespace(send_message=AsyncMock()),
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
        self.member.send.side_effect = self.assert_welcome_after_roles
        with patch.object(bot, "_new_message_embed", return_value="intro embed"):
            await bot._verify(self.ctx, self.member, self.message)
        self.member.send.assert_awaited_once_with(
            "You're verified! Welcome to Calibornia! :)"
        )
        self.ctx.respond.assert_awaited_once_with("👍", ephemeral=True)
        self.modlog.send.assert_awaited_once_with(
            "<@456> verified <@123>", embed="intro embed"
        )
        self.message.add_reaction.assert_awaited_once_with("👍")

    async def test_button_verification_keeps_roles_welcome_and_log(self):
        self.member.send.side_effect = self.assert_welcome_after_roles
        view = bot.VerificationView(self.member)
        try:
            await view.children[0].callback(self.interaction)
        finally:
            view.stop()
        self.member.send.assert_awaited_once_with(
            "You're verified! Welcome to Calibornia! :)"
        )
        self.interaction.response.send_message.assert_awaited_once_with(
            "👍", ephemeral=True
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
        self.member.send.assert_not_awaited()
        self.ctx.respond.assert_not_awaited()
        self.modlog.send.assert_not_awaited()
        self.message.add_reaction.assert_not_awaited()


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

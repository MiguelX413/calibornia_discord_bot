import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

import discord

from calibornia_discord_bot import bot


class EmojiTests(unittest.IsolatedAsyncioTestCase):
    def test_triggers_follow_message_order_and_do_not_repeat(self):
        self.assertEqual(
            bot._triggered_emojis("HARLEY, egbert, jade, ſerket and JOHN"),
            ["jadedab", "johndab", "vriska"],
        )
        self.assertEqual(bot._triggered_emojis("nothing to react to"), [])

    def test_named_lookup_uses_discord_cache(self):
        emoji = discord.PartialEmoji(name="vriska", id=1017263376361062490)
        with patch.object(bot.dave_bot, "get_emoji", return_value=emoji) as lookup:
            self.assertIs(bot._emoji("vriska"), emoji)
        lookup.assert_called_once_with(1017263376361062490)

    def test_missing_emoji_has_a_clear_error(self):
        with patch.object(bot.dave_bot, "get_emoji", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "Emoji vriska is not available"):
                bot._emoji("vriska")

    async def test_reactions_and_spam_reply_keep_trigger_order(self):
        jade = discord.PartialEmoji(name="jadedab", id=1023722987834331156)
        john = discord.PartialEmoji(name="johndab", id=1023722986332749834)
        cached = {jade.id: jade, john.id: john}
        client = Mock(application_id=789)
        for channel in ("general", "spam"):
            with self.subTest(channel=channel):
                message = SimpleNamespace(
                    author=SimpleNamespace(id=123),
                    content="JADE and john and jade",
                    channel=SimpleNamespace(id=bot.CHANNELS[channel]),
                    reply=AsyncMock(),
                    add_reaction=AsyncMock(),
                )
                with patch.object(bot.dave_bot, "get_emoji", side_effect=cached.get):
                    await bot._on_message_react(client, message)
                if channel == "spam":
                    message.reply.assert_awaited_once_with(f"{jade}{john}")
                    message.add_reaction.assert_not_awaited()
                else:
                    self.assertEqual(
                        message.add_reaction.await_args_list, [call(jade), call(john)]
                    )
                    message.reply.assert_not_awaited()

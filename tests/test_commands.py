import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord
from discord.ext import commands

from calibornia_discord_bot import bot


def http_error(cls=discord.Forbidden, status=403):
    return cls(
        SimpleNamespace(status=status, reason="test error"),
        {"code": 50013, "message": "test error"},
    )


class MessageCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ctx = SimpleNamespace(
            channel_id=bot.CHANNELS["davebot"],
            user=SimpleNamespace(),
            respond=AsyncMock(),
            defer=AsyncMock(),
            edit=AsyncMock(),
        )
        self.target = SimpleNamespace(send=AsyncMock(return_value="sent message"))
        self.log = SimpleNamespace(send=AsyncMock())
        self.enterContext(
            patch.object(bot, "_sent_message_embed", return_value="embed")
        )
        self.enterContext(patch.object(bot, "_target_label", return_value="target"))
        self.enterContext(patch.object(bot, "_text_channel", return_value=self.log))

    async def test_send_is_acknowledged_before_network_work(self):
        async def send(content):
            self.ctx.defer.assert_awaited_once_with(ephemeral=True)
            return "sent message"

        self.target.send.side_effect = send
        await bot.msg(self.ctx, self.target, "hello")
        self.target.send.assert_awaited_once_with("hello")
        self.log.send.assert_awaited_once_with(embed="embed")
        self.ctx.edit.assert_awaited_once_with(content="Sent! :)")
        self.ctx.respond.assert_not_awaited()

    async def test_send_errors_give_specific_private_replies_without_retrying(self):
        for cls, status, phrase in [
            (discord.Forbidden, 403, "DMs may be closed"),
            (discord.NotFound, 404, "couldn't find that destination"),
            (discord.HTTPException, 500, "check the destination"),
        ]:
            with self.subTest(error=cls):
                self.target.send.reset_mock()
                self.target.send.side_effect = http_error(cls, status)
                with self.assertLogs(bot.logger, level="WARNING"):
                    await bot.msg(self.ctx, self.target, "hello")
                self.assertIn(phrase, self.ctx.edit.await_args.kwargs["content"])
                self.target.send.assert_awaited_once()
                self.log.send.assert_not_awaited()

    async def test_logging_failure_does_not_report_a_failed_send(self):
        self.log.send.side_effect = http_error()
        with self.assertLogs(bot.logger, level="WARNING"):
            await bot.msg(self.ctx, self.target, "hello")
        self.target.send.assert_awaited_once()
        self.ctx.edit.assert_awaited_once_with(
            content="Sent! I couldn't add it to the staff log, though."
        )

    async def test_wrong_channel_replies_immediately_without_sending(self):
        self.ctx.channel_id = bot.CHANNELS["general"]
        await bot.msg(self.ctx, self.target, "hello")
        self.ctx.respond.assert_awaited_once()
        self.assertTrue(self.ctx.respond.await_args.kwargs["ephemeral"])
        self.ctx.defer.assert_not_awaited()
        self.target.send.assert_not_awaited()


class CommandErrorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.interaction = SimpleNamespace(
            id=123,
            response=SimpleNamespace(
                is_done=Mock(return_value=False), send_message=AsyncMock()
            ),
            edit_original_response=AsyncMock(),
        )
        self.ctx = SimpleNamespace(interaction=self.interaction)

    async def test_check_errors_get_friendly_private_responses(self):
        for error, phrase in [
            (commands.NoPrivateMessage(), "Try it in Calibornia"),
            (commands.MissingAnyRole([bot.ROLES["mod"]]), "Calibornia staff"),
            (discord.CheckFailure(), "can't use that command here"),
            (commands.BadArgument(), "Double-check"),
        ]:
            with (
                self.subTest(error=type(error)),
                self.assertLogs(bot.logger, level="WARNING"),
            ):
                await bot.DaveBot.on_application_command_error(Mock(), self.ctx, error)
                args = self.interaction.response.send_message.await_args
                self.assertIn(phrase, args.args[0])
                self.assertTrue(args.kwargs["ephemeral"])
        self.interaction.edit_original_response.assert_not_awaited()

    async def test_wrapped_error_edits_existing_private_progress_message(self):
        self.interaction.response.is_done.return_value = True
        error = discord.ApplicationCommandInvokeError(http_error())
        with self.assertLogs(bot.logger, level="WARNING"):
            await bot.DaveBot.on_application_command_error(Mock(), self.ctx, error)
        args = self.interaction.edit_original_response.await_args.kwargs
        self.assertIn("permission", args["content"])
        self.assertIn("check what went through", args["content"])
        self.assertIsNone(args["view"])
        self.interaction.response.send_message.assert_not_awaited()

    async def test_unknown_errors_are_logged_without_exposing_details(self):
        error = RuntimeError("private internal detail")
        with self.assertLogs(bot.logger, level="ERROR") as logs:
            await bot.DaveBot.on_view_error(Mock(), error, Mock(), self.interaction)
        self.assertIn("private internal detail", "\n".join(logs.output))
        reply = self.interaction.response.send_message.await_args.args[0]
        self.assertNotIn("private internal detail", reply)
        self.assertIn("Oops", reply)

    async def test_failure_to_send_error_response_is_logged(self):
        self.interaction.response.send_message.side_effect = http_error()
        with self.assertLogs(bot.logger, level="WARNING") as logs:
            await bot._report_command_error(self.interaction, http_error())
        self.assertIn("Couldn't send the command error response", logs.output[-1])

    async def test_poll_failure_replaces_progress_with_friendly_error(self):
        ctx = SimpleNamespace(respond=AsyncMock(), interaction=self.interaction)
        with patch.object(bot, "_clear_bot_reactions", side_effect=http_error()):
            with self.assertRaises(discord.Forbidden) as raised:
                await bot.poll.callback(ctx, Mock())
        ctx.respond.assert_awaited_once_with("Removing reactions...", ephemeral=True)
        self.interaction.response.is_done.return_value = True
        with self.assertLogs(bot.logger, level="WARNING"):
            await bot.DaveBot.on_application_command_error(
                Mock(), ctx, raised.exception
            )
        self.interaction.edit_original_response.assert_awaited_once()
        self.assertIn(
            "permission",
            self.interaction.edit_original_response.await_args.kwargs["content"],
        )


class PycordResponseTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_context_uses_private_deferral_and_edits_original_response(self):
        from discord.webhook.async_ import async_context

        client = bot.DaveBot(intents=discord.Intents.none())
        user = {"id": "123", "username": "Staff", "discriminator": "0", "avatar": None}
        interaction = discord.Interaction(
            state=client._connection,
            data={
                "id": "1000000000000000000",
                "application_id": "789",
                "type": 2,
                "token": "offline-test",
                "version": 1,
                "channel_id": str(bot.CHANNELS["davebot"]),
                "user": user,
                "data": {"id": "999", "name": "message", "type": 1},
            },
        )
        response_message = {
            "id": "888",
            "channel_id": str(bot.CHANNELS["davebot"]),
            "author": user,
            "content": "Sent! :)",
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
            "flags": 64,
        }
        adapter = SimpleNamespace(
            create_interaction_response=AsyncMock(return_value={"interaction": {}}),
            edit_original_interaction_response=AsyncMock(return_value=response_message),
        )
        token = async_context.set(adapter)
        try:

            async def send(content):
                self.assertTrue(interaction.response.is_done())
                acknowledgement = adapter.create_interaction_response.await_args.kwargs
                self.assertEqual(acknowledgement["type"], 5)
                self.assertEqual(acknowledgement["data"]["flags"], 64)
                return Mock()

            target = SimpleNamespace(send=AsyncMock(side_effect=send))
            ctx = discord.ApplicationContext(client, interaction)
            with (
                patch.object(bot, "_sent_message_embed", return_value="embed"),
                patch.object(
                    bot, "_text_channel", return_value=SimpleNamespace(send=AsyncMock())
                ),
            ):
                await bot.msg(ctx, target, "hello")
            payload = adapter.edit_original_interaction_response.await_args.kwargs[
                "payload"
            ]
            self.assertEqual(payload["content"], "Sent! :)")
            with self.assertLogs(bot.logger, level="WARNING"):
                await client.on_application_command_error(ctx, http_error())
            payload = adapter.edit_original_interaction_response.await_args.kwargs[
                "payload"
            ]
            self.assertIn("permission", payload["content"])
            adapter.create_interaction_response.assert_awaited_once()
        finally:
            async_context.reset(token)
            await client.close()

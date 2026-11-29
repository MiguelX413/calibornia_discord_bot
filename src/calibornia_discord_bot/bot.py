#!/usr/bin/env python3
import asyncio
import logging
import sqlite3
from collections.abc import Iterable, Sequence
from typing import Any

import discord
from discord.ext import commands, tasks
from discord.utils import format_dt
from emoji import emoji_list

from .config import load_config
from .dm_forwarding import DmForwarding

logger = logging.getLogger(__name__)

GUILD = 980962249550213170

CHANNELS = {
    "intros": 980968056245354596,
    "welcome-and-rules": 980962249550213172,
    "roles": 981413078556086312,
    "general": 980962249550213176,
    "spam": 981995926883287142,
    "modlog": 981416669706608650,
    "davebot": 1089751694352584725,
}

ROLES = {
    "admin": 980964927164518470,
    "member": 982177726691700736,
    "mod": 1027089314405957685,
    "color_divider": 1027311103014862888,
    "location_divider": 1027310335314628708,
    "ping_divider": 1027095201262616607,
    "pronoun_divider": 1027094772848005160,
    "classpect_divider": 1027309033373310987,
    "misc_divider": 1027309906807750676,
    "unverified": 1098091859743612948,
}

JOIN_LEAVE_MSG_CHANNEL = CHANNELS["general"]
VERIFICATION_WELCOME = "You're verified! Welcome to Calibornia! :)"

type MessageTarget = discord.abc.Messageable
type EmbedAuthor = discord.User | discord.Member
type PollEmoji = str | discord.Emoji | discord.AppEmoji


def _guild(bot: discord.Bot) -> discord.Guild:
    guild = bot.get_guild(GUILD)
    if guild is None:
        raise RuntimeError(f"Bot is not connected to guild {GUILD}")
    return guild


def _text_channel(bot: discord.Bot, channel_id: int) -> discord.TextChannel:
    channel = _guild(bot).get_channel(channel_id)
    if not isinstance(channel, discord.TextChannel):
        raise RuntimeError(f"Channel {channel_id} is not an available text channel")
    return channel


def _role(guild: discord.Guild, role_id: int) -> discord.Role:
    role = guild.get_role(role_id)
    if role is None:
        raise RuntimeError(f"Role {role_id} is not available")
    return role


def _emoji(name: str) -> discord.Emoji | discord.PartialEmoji | discord.AppEmoji:
    emoji = dave_bot.get_emoji(EMOJI_IDS[name])
    if emoji is None:
        raise RuntimeError(f"Emoji {name} is not available")
    return emoji


def _has_role(member: discord.Member, role_id: int) -> bool:
    return any(role.id == role_id for role in member.roles)


async def _add_default_roles(member: discord.Member) -> None:
    roles = []
    for name in DEFAULT_JOIN_ROLE_NAMES:
        role = member.guild.get_role(ROLES[name])
        if role is None:
            logger.warning("Default role %s (%s) no longer exists", name, ROLES[name])
        else:
            roles.append(role)

    if roles:
        try:
            await member.add_roles(*roles)
        except discord.HTTPException as exc:
            logger.warning("Failed to add default roles for %s: %s", member.id, exc)


def _set_embed_author(embed: discord.Embed, user: EmbedAuthor) -> None:
    embed.set_author(
        name=f"{user} ({user.mention})",
        url=f"https://discordapp.com/users/{user.id}",
        icon_url=user.display_avatar.url,
    )


def _message_reference_id(message: discord.Message) -> int | None:
    return message.reference.message_id if message.reference else None


def _message_author_color(message: discord.Message) -> discord.Colour:
    author = message.author
    if isinstance(author, discord.Member):
        return author.color
    return discord.Colour.default()


def _new_message_embed(message: discord.Message) -> discord.Embed:
    embed = discord.Embed(
        description=message.content,
        color=_message_author_color(message),
        timestamp=message.created_at,
    )
    embed.add_field(name="Message ID", value=str(message.id))
    embed.add_field(name="Channel ID", value=str(message.channel.id))
    if (reference_id := _message_reference_id(message)) is not None:
        embed.add_field(name="Reference", value=str(reference_id))
    _set_embed_author(embed, message.author)
    return embed


async def _forward_dm(bot: discord.Bot, message: discord.Message) -> discord.Message:
    embed = _new_message_embed(message)
    files = [
        await attachment.to_file(use_cached=True) for attachment in message.attachments
    ]
    channel = _text_channel(bot, CHANNELS["davebot"])
    try:
        return await channel.send(embed=embed, files=files, stickers=message.stickers)
    except discord.errors.Forbidden:
        return await channel.send(
            content=(
                "Couldn't forward this sticker, but here's the rest of the message.\n"
                f"Stickers: {message.stickers}"
            ),
            embed=embed,
            files=files,
        )


async def _on_message_react(bot: discord.Bot, message: discord.Message) -> None:
    if bot.application_id == message.author.id:
        return

    triggered_emojis = _triggered_emojis(message.content)
    if message.channel.id == CHANNELS["spam"]:
        reply = "".join(str(_emoji(emoji)) for emoji in triggered_emojis)
        if reply:
            await message.reply(reply)
        return

    for emoji in triggered_emojis:
        await message.add_reaction(_emoji(emoji))


async def _report_command_error(
    interaction: discord.Interaction, error: Exception
) -> None:
    if isinstance(error, discord.ApplicationCommandInvokeError):
        error = error.original
    if isinstance(error, commands.NoPrivateMessage):
        text = "This one's for the server! Try it in Calibornia."
    elif isinstance(error, commands.MissingAnyRole):
        text = "This one's for the Calibornia staff! Ask a mod if you need a hand."
    elif isinstance(error, (commands.CheckFailure, discord.CheckFailure)):
        text = "You can't use that command here. Ask a mod if you need a hand!"
    elif isinstance(error, commands.UserInputError):
        text = "I couldn't use those options. Double-check them and give it another go!"
    elif isinstance(error, discord.Forbidden):
        text = (
            "I'm missing permission to finish that. "
            "Please check what went through before trying again."
        )
    elif isinstance(error, discord.NotFound):
        text = (
            "I couldn't find that user, message, or channel. It may be gone now. "
            "Please check what went through before trying again."
        )
    else:
        text = (
            "Oops, something went sideways! Please check what went through "
            "before trying again. Ask staff for a hand if it keeps happening."
        )
    if isinstance(
        error, (discord.HTTPException, discord.CheckFailure, commands.CommandError)
    ):
        logger.warning("Interaction %s failed: %s", interaction.id, error)
    else:
        logger.error("Interaction %s failed", interaction.id, exc_info=error)
    try:
        if interaction.response.is_done():
            await interaction.edit_original_response(content=text, view=None)
        else:
            await interaction.response.send_message(text, ephemeral=True)
    except discord.HTTPException as exc:
        logger.warning("Couldn't send the command error response: %s", exc)


class DaveBot(discord.Bot):
    def __init__(self, **options: Any) -> None:
        super().__init__(**options)
        self.dm_forwarding = DmForwarding(CHANNELS["davebot"])

    async def on_interaction(self, interaction: discord.Interaction) -> None:
        if not await self.dm_forwarding.handle_interaction(self, interaction):
            await super().on_interaction(interaction)

    async def on_raw_message_delete(self, event: discord.RawMessageDeleteEvent) -> None:
        await self.dm_forwarding.message_deleted(self, event)

    async def on_ready(self) -> None:
        if not self._dm_maintenance.is_running():
            self._dm_maintenance.start()

    @tasks.loop(hours=1)
    async def _dm_maintenance(self) -> None:
        try:
            await self.dm_forwarding.maintain(self)
        except (sqlite3.Error, discord.HTTPException) as exc:
            logger.warning("Couldn't clean up DM mappings: %s", exc)

    async def close(self) -> None:
        self._dm_maintenance.cancel()
        task = self._dm_maintenance.get_task()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
        await super().close()

    async def on_application_command_error(
        self, ctx: discord.ApplicationContext, error: Exception
    ) -> None:
        await _report_command_error(ctx.interaction, error)

    async def on_view_error(
        self, error: Exception, item: Any, interaction: discord.Interaction
    ) -> None:
        await _report_command_error(interaction, error)

    async def on_message(self, message: discord.Message) -> None:
        await asyncio.gather(
            self.dm_forwarding.forward(message, lambda: _forward_dm(self, message)),
            _on_message_react(self, message),
        )

    async def on_member_join(self, member: discord.Member) -> None:
        current_member_count = non_bot_member_count(member.guild.members)
        welcome_msg = (
            f"Welcome to hell, {member.mention}! We now number {current_member_count}!"
            f" Check out <#{CHANNELS['welcome-and-rules']}>"
            f" and <#{CHANNELS['intros']}> to get verified and"
            f" check out <id:customize> to get roles!"
        )
        await asyncio.gather(
            _text_channel(self, JOIN_LEAVE_MSG_CHANNEL).send(
                f"{member.mention} is number 413... the holy number..."
                if current_member_count == 413
                else welcome_msg
            ),
            member.send(welcome_msg),
            _add_default_roles(member),
        )

    async def on_member_remove(self, member: discord.Member) -> None:
        await _text_channel(self, JOIN_LEAVE_MSG_CHANNEL).send(
            f"{_emoji('vriska')} {member.mention} couldn't bear the torture. "
            "Our population lowers to "
            f"{non_bot_member_count(member.guild.members)}. They'll be back."
        )


dave_bot = DaveBot(intents=discord.Intents.all())

EMOJI_IDS = {
    "vriska": 1017263376361062490,
    "thumbsupdirk": 1016921360674598944,
    "johndab": 1023722986332749834,
    "rosedab": 1023722984680214528,
    "davedab": 1023722989298122824,
    "jadedab": 1023722987834331156,
}

DEFAULT_JOIN_ROLE_NAMES = (
    "color_divider",
    "location_divider",
    "ping_divider",
    "pronoun_divider",
    "classpect_divider",
    "misc_divider",
    "unverified",
)

EMOJI_TRIGGERS = {
    "vriska": ("vriska", "serket"),
    "johndab": ("john", "egbert"),
    "rosedab": ("rose", "lalonde"),
    "davedab": ("dave", "strider"),
    "jadedab": ("jade", "harley"),
}


def non_bot_member_count(members: Iterable[discord.Member]) -> int:
    return sum(not member.bot for member in members)


def _first_trigger_position(message: str, triggers: Iterable[str]) -> int | None:
    matches = [
        position for trigger in triggers if (position := message.find(trigger)) != -1
    ]
    return min(matches, default=None)


def _triggered_emojis(message: str) -> list[str]:
    casefolded_message = message.casefold()
    matches = [
        (emoji, position)
        for emoji, triggers in EMOJI_TRIGGERS.items()
        if (position := _first_trigger_position(casefolded_message, triggers))
        is not None
    ]
    return [emoji for emoji, _ in sorted(matches, key=lambda item: item[1])]


def _ordered_poll_emojis(
    message: str,
    custom_emojis: Iterable[discord.Emoji | discord.AppEmoji],
) -> list[PollEmoji]:
    emoji_positions: dict[PollEmoji, int] = {}

    for emoji in custom_emojis:
        if (position := message.find(str(emoji))) != -1:
            emoji_positions[emoji] = position

    for match in emoji_list(message):
        emoji_positions.setdefault(match["emoji"], match["match_start"])

    return [
        emoji for emoji, _ in sorted(emoji_positions.items(), key=lambda item: item[1])
    ]


async def _clear_bot_reactions(
    ctx: discord.ApplicationContext,
    message: discord.Message,
) -> None:
    if ctx.bot.user is None:
        raise RuntimeError("Bot user is not available")
    await asyncio.gather(
        *(reaction.remove(ctx.bot.user) for reaction in message.reactions)
    )


def _chunk_lines(lines: Iterable[str], limit: int = 2000) -> list[str]:
    chunks: list[str] = []
    pending_lines: list[str] = []
    pending_length = 0

    for line in lines:
        line_length = len(line)
        added_length = line_length + bool(pending_lines)
        if pending_lines and pending_length + added_length > limit:
            chunks.append("\n".join(pending_lines))
            pending_lines = []
            pending_length = 0
            added_length = line_length

        pending_lines.append(line)
        pending_length += added_length

    if pending_lines:
        chunks.append("\n".join(pending_lines))

    return chunks


def _target_label(messageable: MessageTarget) -> str:
    if isinstance(messageable, discord.TextChannel | discord.User):
        return f"{messageable} ({messageable.mention})"
    return str(messageable)


def _sent_message_embed(
    message: discord.Message,
    *,
    author: EmbedAuthor,
    target: str,
) -> discord.Embed:
    embed = discord.Embed(
        title=f"To {target}",
        description=message.content,
        color=author.color if isinstance(author, discord.Member) else None,
        timestamp=message.created_at,
    )
    embed.add_field(name="Message ID", value=str(message.id))
    embed.add_field(name="Channel ID", value=str(message.channel.id))
    _set_embed_author(embed, author)
    return embed


staff_only = commands.has_any_role(ROLES["mod"], ROLES["admin"])


async def msg(
    ctx: discord.ApplicationContext,
    messageable: MessageTarget,
    message: str,
) -> None:
    if ctx.channel_id != CHANNELS["davebot"]:
        await ctx.respond(
            f"U gotta run this command in <#{CHANNELS['davebot']}>",
            ephemeral=True,
        )
        return
    if messageable == dave_bot.user:
        await ctx.respond("Lmao why did u try to message me", ephemeral=True)
        return

    await ctx.defer(ephemeral=True)
    try:
        sent = await messageable.send(message)
    except discord.HTTPException as exc:
        logger.warning("Couldn't send a staff message: %s", exc)
        if isinstance(exc, discord.Forbidden):
            text = (
                "I couldn't send that. Their DMs may be closed, "
                "or I may be missing permission to post there."
            )
        elif isinstance(exc, discord.NotFound):
            text = "I couldn't find that destination. It may be gone now."
        else:
            text = (
                "Discord didn't confirm the send. Please check the destination "
                "before trying again so we don't send it twice!"
            )
        await ctx.edit(content=text)
        return

    try:
        embed = _sent_message_embed(
            sent, author=ctx.user, target=_target_label(messageable)
        )
        await _text_channel(dave_bot, CHANNELS["davebot"]).send(embed=embed)
    except (discord.HTTPException, RuntimeError) as exc:
        logger.warning("Staff message was sent, but logging failed: %s", exc)
        await ctx.edit(content="Sent! I couldn't add it to the staff log, though.")
        return
    await ctx.edit(content="Sent! :)")


message_cmds = dave_bot.create_group("message", "Sends messages as bot")


@message_cmds.command()
@staff_only
async def user(
    ctx: discord.ApplicationContext,
    user: discord.User,
    message: str,
) -> None:
    await msg(ctx, user, message)


@message_cmds.command()
@staff_only
async def channel(
    ctx: discord.ApplicationContext,
    channel: discord.TextChannel,
    message: str,
) -> None:
    await msg(ctx, channel, message)


async def _set_verified_roles(member: discord.Member, guild: discord.Guild) -> None:
    verified = _role(guild, ROLES["member"])
    unverified = _role(guild, ROLES["unverified"])
    await asyncio.gather(member.add_roles(verified), member.remove_roles(unverified))


async def _verification_followups(
    member: discord.Member,
    staff: EmbedAuthor,
    message: discord.Message | None = None,
) -> str:
    async def log() -> None:
        channel = _text_channel(dave_bot, CHANNELS["modlog"])
        if message is None:
            await channel.send(
                f"{staff.mention} verified {member.mention} without an intro"
            )
        else:
            await channel.send(
                f"{staff.mention} verified {member.mention}",
                embed=_new_message_embed(message),
            )

    async def react() -> None:
        if message is not None:
            await message.add_reaction(_emoji("thumbsupdirk"))

    results = await asyncio.gather(
        member.send(VERIFICATION_WELCOME), log(), react(), return_exceptions=True
    )
    notes = ["Verified! :)"]
    failures = (
        "I couldn't DM them, though.",
        "I couldn't write the mod log; please let the other staff know.",
        "I couldn't add the reaction to their intro.",
    )
    for result, note in zip(results, failures, strict=True):
        if isinstance(result, asyncio.CancelledError):
            raise result
        if isinstance(result, Exception):
            logger.warning("Verification of %s: %s (%s)", member.id, note, result)
            if not isinstance(result, (discord.HTTPException, RuntimeError)):
                logger.error("Unexpected verification follow-up error", exc_info=result)
            notes.append(note)
    return "\n".join(notes)


class VerificationView(discord.ui.View):
    member: discord.Member

    def __init__(self, member: discord.Member) -> None:
        super().__init__()
        self.member = member

    @discord.ui.button(label="Verify without intro")
    async def button_callback(
        self,
        button: discord.ui.Button[Any],
        interaction: discord.Interaction,
    ) -> None:
        del button
        if interaction.guild is None:
            raise RuntimeError("Verification interaction must happen in a guild")
        if interaction.user is None:
            raise RuntimeError("Verification interaction must have a user")
        if _has_role(self.member, ROLES["member"]):
            await interaction.response.send_message(
                "They're already verified! :)",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True, invisible=False)
        await _set_verified_roles(self.member, interaction.guild)
        result = await _verification_followups(self.member, interaction.user)
        await interaction.edit_original_response(content=result)


async def _verify(
    ctx: discord.ApplicationContext,
    member: discord.Member | discord.User,
    message: discord.Message | None = None,
) -> None:
    if ctx.guild is None:
        await ctx.respond(
            "This one's for the server! Try it in Calibornia.", ephemeral=True
        )
        return
    if member.id == dave_bot.application_id:
        await ctx.respond("You can't verify me!", ephemeral=True)
        return
    if not isinstance(member, discord.Member):
        await ctx.respond("Looks like they've left the server.", ephemeral=True)
        return
    if _has_role(member, ROLES["member"]):
        await ctx.respond("They're already verified! :)", ephemeral=True)
        return
    if message is None:
        await ctx.respond(
            "Verify them without an intro?",
            ephemeral=True,
            view=VerificationView(member),
        )
        return

    await ctx.defer(ephemeral=True)
    await _set_verified_roles(member, ctx.guild)
    result = await _verification_followups(member, ctx.user, message)
    await ctx.edit(content=result)


@dave_bot.user_command(name="Verify without intro", guild_ids=[GUILD])
@staff_only
async def user_verify(
    ctx: discord.ApplicationContext,
    user: discord.Member | discord.User,
) -> None:
    await _verify(ctx, user)


@dave_bot.message_command(name="Verify", guild_ids=[GUILD])
@staff_only
async def msg_verify(ctx: discord.ApplicationContext, message: discord.Message) -> None:
    await _verify(ctx, message.author, message)


@dave_bot.slash_command(name="list_unverified", description="Lists unverified members")
@staff_only
async def list_unverified(ctx: discord.ApplicationContext) -> None:
    if ctx.guild is None:
        await ctx.respond(
            "This one's for the server! Try it in Calibornia.", ephemeral=True
        )
        return

    unverified_members = sorted(
        (
            (joined_at, member)
            for member in ctx.guild.members
            if not member.bot
            and (joined_at := member.joined_at) is not None
            and not _has_role(member, ROLES["member"])
        ),
        key=lambda entry: entry[0],
    )
    if not unverified_members:
        await ctx.respond(
            "All clear! No unverified members to list. :)", ephemeral=True
        )
        return

    entries = (
        f"{member.mention}: {format_dt(joined_at)}"
        for joined_at, member in unverified_members
    )
    for chunk in _chunk_lines(entries):
        await ctx.respond(chunk, ephemeral=True)


@dave_bot.slash_command(
    name="member_count",
    description="Counts Calibornia’s non-robotic residents.",
)
async def member_count(ctx: discord.ApplicationContext) -> None:
    if ctx.guild is None:
        await ctx.respond(
            "This one's for the server! Try it in Calibornia.", ephemeral=True
        )
        return
    await ctx.respond(
        f"There are currently {non_bot_member_count(ctx.guild.members)}"
        f" non-bot members out of {len(ctx.guild.members)}"
        " in the server.",
        ephemeral=True,
    )


async def _add_reactions_in_order(
    message: discord.Message,
    emojis: Sequence[PollEmoji],
) -> None:
    for emoji in emojis:
        await message.add_reaction(emoji)


@dave_bot.message_command(
    name="Remove staff copy",
    contexts={discord.InteractionContextType.bot_dm},
    integration_types={discord.IntegrationType.guild_install},
)
async def remove_staff_copy(
    ctx: discord.ApplicationContext, message: discord.Message
) -> None:
    await dave_bot.dm_forwarding.remove_staff_copy(ctx, message)


@dave_bot.message_command(name="Poll", guild_ids=[GUILD])
async def poll(ctx: discord.ApplicationContext, message: discord.Message) -> None:
    await ctx.respond("Removing reactions...", ephemeral=True)
    await _clear_bot_reactions(ctx, message)
    await ctx.edit(content="Reacting...")
    await _add_reactions_in_order(
        message,
        _ordered_poll_emojis(message.content, ctx.bot.emojis),
    )
    await ctx.edit(content=f"Done {_emoji('thumbsupdirk')}")


@dave_bot.message_command(name="Unreact", guild_ids=[GUILD])
async def unreact(ctx: discord.ApplicationContext, message: discord.Message) -> None:
    await ctx.respond("Removing reactions...", ephemeral=True)
    await _clear_bot_reactions(ctx, message)
    await ctx.edit(content=f"Done {_emoji('thumbsupdirk')}")


def run_bot(token: str) -> None:
    dave_bot.run(token)


def main() -> None:
    config = load_config()
    logging.basicConfig(level=logging.INFO)
    run_bot(config.token)


if __name__ == "__main__":
    main()

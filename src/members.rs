use anyhow::{Context as _, Result, anyhow};
use serenity::all::{Context, Member, Mentionable, User};
use serenity::futures::StreamExt as _;
use tracing::warn;

use crate::{
    emoji::VRISKA_EMOJI,
    ids::{DEFAULT_JOIN_ROLES, GENERAL, GUILD, INTROS, WELCOME_AND_RULES},
};

pub(crate) async fn member_joined(ctx: &Context, member: Member) -> Result<()> {
    let member_count = member_counts(ctx).await?.non_bot;
    let welcome_msg = format!(
        "Welcome to hell, {}! We now number {member_count}! Check out <#{}> and <#{}> to get verified and check out <id:customize> to get roles!",
        member.mention(),
        WELCOME_AND_RULES.get(),
        INTROS.get(),
    );
    let channel_msg = if member_count == 413 {
        format!("{} is number 413... the holy number...", member.mention())
    } else {
        welcome_msg.clone()
    };

    add_default_roles(ctx, &member).await;

    let (channel_result, dm_result) = tokio::join!(
        GENERAL.say(&ctx.http, channel_msg),
        member.user.direct_message(
            &ctx.http,
            serenity::all::CreateMessage::new().content(welcome_msg),
        )
    );
    channel_result.context("sending welcome message")?;
    if let Err(err) = dm_result {
        warn!(?err, user = %member.user.id, "failed to send welcome DM");
    }

    Ok(())
}

async fn add_default_roles(ctx: &Context, member: &Member) {
    let (available_roles, missing_roles): (Vec<_>, Vec<_>) = {
        let Some(guild) = GUILD.to_guild_cached(&ctx.cache) else {
            warn!(user = %member.user.id, "guild is not cached; skipping default roles");
            return;
        };

        DEFAULT_JOIN_ROLES
            .iter()
            .copied()
            .partition(|role| guild.roles.contains_key(role))
    };

    if !missing_roles.is_empty() {
        warn!(
            user = %member.user.id,
            roles = ?missing_roles,
            "configured default roles no longer exist"
        );
    }

    if available_roles.is_empty() {
        return;
    }

    if let Err(err) = member.add_roles(&ctx.http, &available_roles).await {
        warn!(?err, user = %member.user.id, "failed to add default roles");
    }
}

pub(crate) async fn member_left(
    ctx: &Context,
    user: User,
    _member_data_if_available: Option<Member>,
) -> Result<()> {
    let count = member_counts(ctx).await?.non_bot;

    GENERAL
        .say(
            &ctx.http,
            format!(
                "{} {} couldn't bear the torture. Our population lowers to {count}. They'll be back.",
                VRISKA_EMOJI.mention(),
                user.mention()
            ),
        )
        .await
        .context("sending leave message")?;
    Ok(())
}

async fn fetch_member_counts(ctx: &Context) -> Result<MemberCounts> {
    let mut members = GUILD.members_iter(&ctx.http).boxed();

    let mut counts = MemberCounts {
        non_bot: 0,
        total: 0,
    };
    while let Some(member) = members.next().await {
        let member = member.context("fetching guild members")?;
        counts.total += 1;
        if !member.user.bot {
            counts.non_bot += 1;
        }
    }

    Ok(counts)
}

pub(crate) struct MemberCounts {
    pub(crate) non_bot: usize,
    pub(crate) total: usize,
}

pub(crate) async fn member_counts(ctx: &Context) -> Result<MemberCounts> {
    match fetch_member_counts(ctx).await {
        Ok(counts) => Ok(counts),
        Err(err) => {
            warn!(?err, "failed to fetch current member count; using cache");
            cached_member_counts(ctx)
        }
    }
}

fn cached_member_counts(ctx: &Context) -> Result<MemberCounts> {
    let guild = GUILD
        .to_guild_cached(&ctx.cache)
        .ok_or_else(|| anyhow!("guild is not cached"))?;
    let total = guild.members.len();
    let non_bot = guild
        .members
        .values()
        .filter(|member| !member.user.bot)
        .count();
    Ok(MemberCounts { non_bot, total })
}

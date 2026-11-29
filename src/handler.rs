use anyhow::Result;
use serenity::all::{
    Context, EventHandler, GuildId, Interaction, Member, Message, Ready, User, async_trait,
};
use tracing::{error, info};

use crate::{
    commands::{handle_command, handle_component, register_commands},
    dm_consent::DmConsent,
    members::{member_joined, member_left},
    messaging::react_to_triggers,
};

pub(crate) struct Handler {
    dm_consent: DmConsent,
}

impl Handler {
    pub(crate) async fn new() -> Result<Self> {
        Ok(Self {
            dm_consent: DmConsent::load().await?,
        })
    }
}

#[async_trait]
impl EventHandler for Handler {
    async fn ready(&self, ctx: Context, ready: Ready) {
        info!("connected as {}", ready.user.tag());

        log_error(
            register_commands(&ctx).await,
            "failed to register guild commands",
        );
    }

    async fn message(&self, ctx: Context, message: Message) {
        let forward = self.dm_consent.forward(&ctx, &message);
        let react = react_to_triggers(&ctx, &message);

        let (forward_result, react_result) = tokio::join!(forward, react);
        log_error(forward_result, "failed to forward message");
        log_error(react_result, "failed to react to message");
    }

    async fn guild_member_addition(&self, ctx: Context, member: Member) {
        log_error(
            member_joined(&ctx, member).await,
            "failed to handle member join",
        );
    }

    async fn guild_member_removal(
        &self,
        ctx: Context,
        _guild_id: GuildId,
        user: User,
        member_data_if_available: Option<Member>,
    ) {
        log_error(
            member_left(&ctx, user, member_data_if_available).await,
            "failed to handle member removal",
        );
    }

    async fn interaction_create(&self, ctx: Context, interaction: Interaction) {
        let result: Result<()> = match interaction {
            Interaction::Command(command) => handle_command(&ctx, command).await,
            Interaction::Component(component)
                if component.data.custom_id.starts_with("dm_unforward:") =>
            {
                self.dm_consent.unforward(&ctx, component).await
            }
            Interaction::Component(component) => handle_component(&ctx, component).await,
            _ => Ok(()),
        };

        log_error(result, "failed to handle interaction");
    }
}

fn log_error(result: Result<()>, message: &str) {
    if let Err(err) = result {
        error!(?err, "{message}");
    }
}

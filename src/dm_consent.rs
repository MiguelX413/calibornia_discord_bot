use std::{collections::HashMap, sync::Arc};

use anyhow::{Context as _, Result};
use serenity::all::{
    ButtonStyle, ComponentInteraction, Context, CreateActionRow, CreateButton,
    CreateInteractionResponse, CreateMessage, EditInteractionResponse, EditMessage, Message,
    MessageId, UserId,
};
use tokio::sync::Mutex;

use crate::{
    dm_notice_store::DmNoticeStore, ids::DAVEBOT, messaging::forward_dm,
    responses::respond_component_ephemeral,
};

const NOTICE: &str = "Heads up: DMs you send me, including attachments, are forwarded to server staff. Your first message was forwarded, but you can use the button below to delete its staff copy. Staff may already have seen or saved it. By sending further messages, you agree to have them forwarded to staff.";

pub(crate) struct DmConsent {
    store: DmNoticeStore,
    users: Mutex<HashMap<UserId, Arc<Mutex<()>>>>,
}

impl DmConsent {
    pub(crate) async fn load() -> Result<Self> {
        let path =
            std::env::var("DM_NOTICE_DB_PATH").unwrap_or_else(|_| "dm-notices.sqlite3".into());
        Ok(Self {
            store: DmNoticeStore::open(path.into()).await?,
            users: Mutex::new(HashMap::new()),
        })
    }

    pub(crate) async fn forward(&self, ctx: &Context, message: &Message) -> Result<()> {
        if message.author.bot || message.guild_id.is_some() {
            return Ok(());
        }
        let user_lock = self
            .users
            .lock()
            .await
            .entry(message.author.id)
            .or_default()
            .clone();
        let _guard = user_lock.lock().await;
        if self.store.contains(message.author.id).await? {
            forward_dm(ctx, message).await?;
            return Ok(());
        }

        let mut notice = message
            .channel_id
            .send_message(&ctx.http, CreateMessage::new().content(NOTICE))
            .await
            .context("sending first-DM disclosure")?;
        let forwarded = forward_dm(ctx, message).await?;
        let button = CreateButton::new(format!("dm_unforward:{}:{forwarded}", message.author.id))
            .label("Unforward first message")
            .style(ButtonStyle::Danger);
        let edit = EditMessage::new().components(vec![CreateActionRow::Buttons(vec![button])]);
        if let Err(err) = notice.edit(&ctx.http, edit).await {
            // Do not leave a staff copy if we cannot provide the promised undo.
            DAVEBOT
                .delete_message(&ctx.http, forwarded)
                .await
                .context("removing first DM after disclosure button failed")?;
            return Err(err).context("adding first-DM unforward button");
        }
        self.store.record(message.author.id).await
    }

    pub(crate) async fn unforward(
        &self,
        ctx: &Context,
        component: ComponentInteraction,
    ) -> Result<()> {
        let Some((owner, forwarded)) = parse_unforward_id(&component.data.custom_id) else {
            return Ok(());
        };
        if component.guild_id.is_some()
            || component.user.id != owner
            || component.message.author.id != ctx.cache.current_user().id
        {
            return respond_component_ephemeral(
                ctx,
                &component,
                "Only the original sender can unforward this message.",
            )
            .await;
        }
        component
            .create_response(&ctx.http, CreateInteractionResponse::Acknowledge)
            .await?;
        if let Err(err) = DAVEBOT.delete_message(&ctx.http, forwarded).await {
            // A previously deleted copy is already successfully unforwarded.
            let already_deleted = matches!(&err, serenity::Error::Http(http)
                if matches!(http, serenity::http::HttpError::UnsuccessfulRequest(response)
                    if response.error.code == 10008));
            if !already_deleted {
                component.edit_response(&ctx.http, EditInteractionResponse::new()
                    .content(format!("{NOTICE}\n\nI couldn't delete the staff copy. Please try the button again."))).await?;
                return Err(err).context("unforwarding first DM");
            }
        }
        component.edit_response(&ctx.http, EditInteractionResponse::new()
            .content("The staff copy of your first message has been deleted. Staff may already have seen or saved it. Any further DMs you send me will still be forwarded to staff.")
            .components(vec![])).await?;
        Ok(())
    }
}

fn parse_unforward_id(id: &str) -> Option<(UserId, MessageId)> {
    let (owner, message) = id.strip_prefix("dm_unforward:")?.split_once(':')?;
    Some((owner.parse().ok()?, message.parse().ok()?))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unforward_ids_preserve_owner_and_exact_staff_copy() {
        assert_eq!(
            parse_unforward_id("dm_unforward:123:456"),
            Some((UserId::new(123), MessageId::new(456)))
        );
        for invalid in [
            "verify_without_intro:123",
            "dm_unforward:0:456",
            "dm_unforward:123:0",
            "dm_unforward:123:456:789",
            "dm_unforward:abc:456",
        ] {
            assert_eq!(parse_unforward_id(invalid), None);
        }
    }
}

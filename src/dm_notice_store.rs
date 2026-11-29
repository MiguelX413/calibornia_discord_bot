use std::{path::PathBuf, sync::Arc};

use anyhow::{Context as _, Result};
use rusqlite::Connection;
use serenity::all::UserId;
use tokio::sync::Mutex;

pub(crate) struct DmNoticeStore(Arc<Mutex<Connection>>);

impl DmNoticeStore {
    pub(crate) async fn open(path: PathBuf) -> Result<Self> {
        tokio::task::spawn_blocking(move || {
            let connection = Connection::open(path).context("opening DM notice database")?;
            connection.busy_timeout(std::time::Duration::from_secs(5))?;
            connection.execute_batch(
                "CREATE TABLE IF NOT EXISTS dm_notices (
                    user_id TEXT PRIMARY KEY NOT NULL
                );",
            )?;
            Ok(Self(Arc::new(Mutex::new(connection))))
        })
        .await
        .context("joining DM notice database initialization")?
    }

    async fn run<T: Send + 'static>(
        &self,
        operation: impl FnOnce(&Connection) -> Result<T> + Send + 'static,
    ) -> Result<T> {
        let connection = Arc::clone(&self.0).lock_owned().await;
        tokio::task::spawn_blocking(move || operation(&connection)).await?
    }

    pub(crate) async fn contains(&self, user: UserId) -> Result<bool> {
        self.run(move |connection| {
            connection
                .query_row(
                    "SELECT EXISTS(SELECT 1 FROM dm_notices WHERE user_id = ?1)",
                    [user.to_string()],
                    |row| row.get(0),
                )
                .context("looking up DM notice recipient")
        })
        .await
    }

    pub(crate) async fn record(&self, user: UserId) -> Result<()> {
        self.run(move |connection| {
            connection
                .execute(
                    "INSERT OR IGNORE INTO dm_notices (user_id) VALUES (?1)",
                    [user.to_string()],
                )
                .context("saving DM notice recipient")?;
            Ok(())
        })
        .await
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    async fn exercise_store(directory: &std::path::Path) -> Result<()> {
        let database = directory.join("notices.sqlite3");
        let store = DmNoticeStore::open(database.clone()).await?;
        assert!(!store.contains(UserId::new(123)).await?);
        store.record(UserId::new(123)).await?;
        assert!(store.contains(UserId::new(123)).await?);
        // Discord IDs are unsigned; preserve the full range using TEXT.
        let user = UserId::new(u64::MAX);
        let (a, b) = tokio::join!(store.record(user), store.record(user));
        a?;
        b?;
        drop(store);
        let store = DmNoticeStore::open(database).await?;
        assert!(store.contains(user).await?);
        assert!(store.contains(UserId::new(123)).await?);
        assert!(!store.contains(UserId::new(789)).await?);
        Ok(())
    }

    #[tokio::test]
    async fn recipients_persist_and_duplicate_inserts_succeed() {
        let directory = std::env::temp_dir().join(format!(
            "dm-sqlite-test-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir(&directory).unwrap();
        let result = exercise_store(&directory).await;
        std::fs::remove_dir_all(directory).unwrap();
        result.unwrap();
    }
}

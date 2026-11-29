# calibornia_discord_bot

Discord bot for the Calibornia Discord.

This repository is now a Rust Cargo project using `serenity`.

Current runtime:

- Rust 2024 edition
- `serenity`
- `tokio`

Setup:

- Install a current Rust toolchain.
- Set `DISCORD_TOKEN` in the environment.

Basic commands:

- `cargo fmt --check`
- `cargo check`
- `cargo run`

Run:

- `export DISCORD_TOKEN=...`
- `cargo run`

Notes:

- Runtime code lives in `src/main.rs`.
- The bot reads `DISCORD_TOKEN`, with `TOKEN` kept as a compatibility fallback.
- On a user's first DM, the bot discloses that DMs and attachments are forwarded
  to staff. An **Unforward first message** button deletes that first staff copy;
  sending additional DMs indicates agreement to continued forwarding. Deleting
  the copy cannot undo staff having already read or saved it.
- Disclosure recipients are persisted in SQLite at `dm-notices.sqlite3`. Set
  `DM_NOTICE_DB_PATH` to use another writable database file (with an existing
  parent directory). Preserve this database across deployments to avoid repeating notices.
  Existing users receive the disclosure on their next DM after this feature is
  deployed. Unforward buttons continue working after bot restarts.

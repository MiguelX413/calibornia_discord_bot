# Calibornia Discord bot

A Discord bot for Calibornia, the Californian Homestuck community.

## Run it

You'll need Python 3.14 and [uv](https://docs.astral.sh/uv/).

```sh
uv sync --group dev
export TOKEN="your-bot-token"
uv run python -m calibornia_discord_bot
```

Lowercase `token` and a local `secrets.py` containing `TOKEN` also work.

## Working on the bot

The code lives in `src/calibornia_discord_bot/`. Run these before pushing:

```sh
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run python -m unittest discover -s tests -v
uv run python -m compileall src/calibornia_discord_bot
```

When changing dependencies, update and commit `uv.lock` too.

## DMs and staff copies

DMs and attachments get forwarded to staff. If you haven't received a forwarding
notice yet, your next DM comes with a heads-up and an **Unforward first message**
button. Use it to remove that message's staff copy. Later DMs still get forwarded.

For 30 days after a DM is forwarded, you can remove its staff copy by:

- Deleting your original DM while the bot is online.
- Right-clicking or long-pressing your DM and choosing **Apps → Remove staff copy**.
  This leaves your original DM alone. Only the sender can use it.

Staff may already have read or saved the message before you remove it. The bot
may miss deletions while it's offline. Failed automatic removals are retried
hourly and after restarts, within the 30-day window.

Older DMs without a saved link can't be removed through the menu. Existing
first-message buttons still work, including after restarts.

## Keep the database

Keep `dm-notices.sqlite3` when moving or redeploying the bot. It remembers who
has received the notice and links DMs to their staff copies. It stores IDs,
not message contents. Set `DM_NOTICE_DB_PATH` to put it somewhere else; the
parent directory must already exist and be writable.

Forwarding links expire after 30 days. Pending deletion requests expire 30 days
after the deletion event. Cleanup runs at startup and hourly, even when nobody
is sending DMs. This removes database records, not staff posts.

Existing databases are updated automatically. The Rust branch's `dm_notices`
table stays unchanged.

# calibornia_discord_bot

Discord bot for Calibornia, the Californian Homestuck community.

Requires Python 3.14 and [uv](https://docs.astral.sh/uv/).

Setup and run:

```sh
uv sync --group dev
export TOKEN=...
uv run python -m calibornia_discord_bot
```

The bot also accepts lowercase `token` or a local `secrets.py` containing `TOKEN`.
Source code is in `src/calibornia_discord_bot/`. Commit `uv.lock` when changing
dependencies so installs stay reproducible.

Checks:

```sh
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run python -m unittest discover -s tests -v
uv run python -m compileall src/calibornia_discord_bot
```

DM forwarding:

- The first DM gets a notice that messages and attachments go to staff, with an
  **Unforward first message** button to delete that first staff copy. Staff may
  already have read or saved it. Later DMs still get forwarded.
- For 30 days after a DM is forwarded, right-click or long-press your original
  message and choose **Apps → Remove staff copy**. Only its sender can use this.
  The original DM stays in your conversation.
- Deleting your original DM normally also removes its staff copy when the bot
  receives Discord's deletion event, including for uncached messages. Deletions
  while the bot is offline may be missed. Failed removals are retried hourly and
  after restarts while their mappings are still within the 30-day window.
- Older DMs without a saved mapping can't be removed through the context menu.
  Existing first-message buttons still work.
- Keep `dm-notices.sqlite3` across deployments so users don't get repeated notices.
  Set `DM_NOTICE_DB_PATH` to use another writable file with an existing parent
  directory. The database stores notice recipients and message IDs, not message
  content. Forwarding links expire after 30 days, and pending deletion requests
  expire 30 days after the deletion event. Cleanup runs at startup and hourly,
  even when nobody sends a DM. Expiry removes records, not staff messages.
  Tables and timestamps are added automatically to existing databases; the Rust
  branch's `dm_notices` table stays unchanged.
- Existing users get the notice on their next DM after deployment. Unforward
  buttons work after bot restarts.

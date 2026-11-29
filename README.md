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
- Keep `dm-notices.sqlite3` across deployments so users don't get repeated notices.
  Set `DM_NOTICE_DB_PATH` to use another writable file with an existing parent
  directory. The schema is compatible with the Rust branch.
- Existing users get the notice on their next DM after deployment. Unforward
  buttons work after bot restarts.

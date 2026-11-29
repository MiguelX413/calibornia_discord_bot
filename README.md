# calibornia_discord_bot

Discord bot for the Calibornia Discord.

This repository now uses `uv` for dependency management.

The `uv.lock` file should be committed for reproducible installs.

Current runtime:

- Python 3.14
- `py-cord`
- `emoji`

Setup:

- `uv sync --group dev`

Basic commands:

- `uv run python -m py_compile src/calibornia_discord_bot/*.py`
- `uv run ruff check .`
- `uv run ruff format --check .`
- `uv run mypy`
- `uv run python -m calibornia_discord_bot`

Run:

- `export TOKEN=...`
- `uv run python -m calibornia_discord_bot`

Notes:

- Runtime code now lives under `src/calibornia_discord_bot/`.
- The bot accepts `TOKEN` and still falls back to the older lowercase `token` environment variable.
- `pyproject.toml` and `uv.lock` are the source of truth for dependencies.

DM forwarding:

- On a user's first DM, the bot discloses that messages and attachments are
  forwarded to staff and offers an **Unforward first message** button.
- The button deletes that first staff copy, including its attachments. Staff may
  already have read or saved it. Further DMs continue to be forwarded.
- Notice recipients are saved in `dm-notices.sqlite3`. Set `DM_NOTICE_DB_PATH`
  to use another writable file with an existing parent directory. Preserve this
  database across deployments to avoid repeating notices. Existing users receive
  the notice on their next DM after deployment; buttons work after bot restarts.

Run the offline feature tests with `uv run python -m unittest discover -s tests -v`.

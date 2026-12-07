# AGENTS.md — hermes-slackbot

Guide for AI coding agents (Claude Code, Codex, Hermes, agy) working in this repo. Human docs: `README.md`, `docs/ko.md`.

## What this is

A kit of **Hermes Agent user plugins + stdlib scripts** for running a personal Hermes as a Slack bot in a shared workspace. It is not a fork of Hermes — never patch Hermes core from here; if something needs a core change, say so and stop.

| Path | Notes |
|---|---|
| `plugins/slack-namespace` | `/hermes-<id>` → built-in `/hermes`. Must be a **platform handler** (`register_platform_handler`): the Slack adapter only acks its own command names, so a `pre_gateway_dispatch` rewrite never sees `/hermes-<id>` (tried, failed live). |
| `plugins/fallback-alert` | `post_api_request` hook. Posts on a **non-daemon** thread so one-shot CLI/cron processes don't drop the alert. |
| `plugins/slack-tools` | Optional `sapi` user-token tools. Posts appear as the **human**, not the bot. Default `per_call` requires human confirmation; owner opt-in `explicit_request` accepts model-mediated direct-user consent for `post`/`send_dm` only (see `docs/slack-tools.md`). Never change Hermes core approvals. Member PCs run the bundled stdlib `sapi.py` (list `executable`); `setup_pc.py` turns it on only when it receives the **owner's own** user token (`auth.test` user must equal `--user` — an admin-authorized token would expose the admin's DMs to someone else's bot), always with `per_call`. |
| `plugins/slack-forwarded` | Optional; restores Slack "Forward message" attachments as bounded, untrusted quotes. |
| `scripts/make_manifest.py` | Derives the manifest from the installed Hermes; only renames, keeps one command and adds `KIT_BOT_SCOPES` (`groups:write` for the owner's private channel, `chat:write.customize` for slack-model-display). Member apps get **no user scopes**: members' user tokens come from one shared OAuth app (`oauth_app_manifest`, `KIT_USER_SCOPES` + jaix callback, no bot). `provision_app.py rename` deliberately does *not* add scopes. Slash-command description is a fixed string (Slack caps it at 75 chars). |
| `scripts/provision_app.py` | Admin-side App Manifest API client. Rotates the config token and **stores the new refresh token before using the access token** (a rotation consumes the old one). Registry lives in `~/.config/hermes-slackbot/`, never in the repo, and never holds secrets. `create-oauth-app` (once) makes the shared OAuth app and writes `{app_id, client_id, client_secret}` to `APP_SECRETS` (default `~/.local/share/jaix-secrets/slack-apps.json`, 0600, atomic); it is kept out of the registry so `update-all` never touches it. Tests keep `HERMES_SLACKBOT_CONF` set so that path moves into the temp dir. |
| `scripts/onboard_batch.py` | Admin walk-through for many new apps: opens Install/App-Level Token pages, runs `jaix hermes handoff` with stdin/stderr on the terminal (tokens never pass through this script), collects JX codes into a 0600 file, resumable via `onboard-progress.json`. Roster path is an argument — never commit a roster. |
| `scripts/setup_pc.py` | Teammate-side one-shot for an admin-created app; reuses `install.py`. Never prints token values. Also makes the owner's private `hermes-<id>` channel with the **bot** token and invites the owner (idempotent, non-fatal, never prints channel IDs) — on both the full and the user-token-only path. |
| `scripts/remind.py` | One-shot reminder from the owner's own bot: writes a print-only script under `<hermes home>/scripts/remind/` and registers `hermes cron create <when> --no-agent --deliver slack`. No LLM, no admin/user token; the bot DMs its home channel. Only one-time moments (`ISO` / `in 30m`). |
| `scripts/heartbeat.py` | Admin visibility: `install` registers a Hermes cron job (`every 30m`, `--no-agent`, `--deliver local`) running `heartbeat_beat.py`, which edits **one** message of this bot in `#hermes-health` (found by name; no channel ID in the repo) with the time and versions. Slack's `always_online` makes presence useless; a stalled time = gateway down. Reads the bot token from the Hermes `.env` itself (cron scrubs token env vars), never prints it, exits 0 on every problem so nothing reaches the owner. Idempotent; re-run after updates. |
| `scripts/install.py` | Default plugins: slack-namespace, fallback-alert, slack-forwarded, slack-model-display (sets its `base_name` to `Hermes-<id>`). **Never add slack-tools to the defaults** — it acts with the owner's user token. Resolves paths via `hermes config env-path` — never hardcode `~/.hermes` (Windows uses `%LOCALAPPDATA%\hermes`). |

## Tests

```sh
python3 -m unittest discover -s tests                     # stdlib only; Hermes-dependent cases skip
HERMES_AGENT_DIR=~/.hermes/hermes-agent ~/.hermes/hermes-agent/venv/bin/python -m unittest discover -s tests
```

- **Run the second form too** before claiming done — it exercises real Hermes plugin discovery and the Slack adapter round-trip.
- **Pitfall:** inside a cmux terminal `HERMES_PYTHON` points at a bash wrapper (`cmux-hermes-python-wrapper`), and `tests/test_hermes_compat.py` honours `HERMES_PYTHON`, so `python -c` gets run by bash and two compat tests fail with `import: command not found`. Prefix with `env -u HERMES_PYTHON` (or set it to the real venv python). This is an environment issue, not a code failure.
- A new test for a bug fix should **fail on the old code** first; say so in the PR.

## Live system — be careful

On the maintainer's Mac, `~/.hermes/plugins/<name>` are **symlinks into this checkout** (`install.py <id> --link`), and the gateway (`ai.hermes.gateway`, launchd) loads them. So:

- **Do not switch branches in `~/dev/hermes-slackbot`** — that changes the running bot's code. Work in a `git worktree` (e.g. under `~/.hermes/cache/scratch/`) and leave the main checkout on `main`.
- After a merge: `git -C ~/dev/hermes-slackbot pull`, then `hermes gateway restart`, then check `~/.hermes/logs/gateway.log` for `slack-namespace: /hermes-namun -> /hermes handler registered` and `slack connected`.
- Never print `xoxb-` / `xapp-` / user tokens; `.env` and `auth.json` stay unread except for presence checks.

## Changes

- **Branch → PR, always.** No direct pushes to `main`. The maintainer merges unless they explicitly say "merge it".
- Codex review runs on every PR — check inline comments (`gh api repos/z0nam/hermes-slackbot/pulls/<n>/comments`) and reply with what you changed.
- PR body ends with a signature line: `작성: 조남운 · <agent>/<session> · <YYYY-MM-DD>`.
- This repo is **public**: no member/channel IDs, workspace names, personal emails or tokens in code, tests or docs. Personal values go in the user's Hermes `.env` (e.g. `FALLBACK_ALERT_ACCOUNT_NAMES`).
- Teammates are on **Windows**. Anything user-facing (docs, prompts in `docs/hermes-prompt.ko.md`) must work in PowerShell; keep scripts stdlib-only.

"""One heartbeat: refresh this bot's own line in the admin channel (default #hermes-health).

Copied by heartbeat.py into <hermes home>/scripts/heartbeat/beat.py and run by Hermes cron
(`--no-agent`), so it only runs while the gateway is up — a line that stops updating means the bot
is down. Stdlib only. Reads the bot token from the Hermes .env itself (cron scrubs token-like env
vars) and never prints it. Posts once, then edits the same message, so the channel stays quiet.
Prints nothing on success (cron delivers stdout); problems go to stderr with exit 0, so a missing
channel or a network blip never turns into a DM to the owner.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://slack.com/api/"
HERE = Path(__file__).resolve().parent
REPOST = {"message_not_found", "channel_not_found", "cant_update_message", "edit_window_closed",
          "is_archived", "not_in_channel"}


def env_value(env_path: Path, key: str) -> str:
    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    for line in lines:
        k, sep, v = line.partition("=")
        if sep and k.strip() == key:
            return v.strip().strip('"').strip("'")
    return ""


def slack(method: str, token: str, **params: str) -> dict:
    req = urllib.request.Request(API + method, data=urllib.parse.urlencode(params).encode("utf-8"),
                                 headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:  # network, HTTP, JSON — never let a traceback carry request details
        return {"ok": False, "error": type(e).__name__}


def find_channel(token: str, name: str) -> str:
    """The channel called `name` this bot is in (bots only list channels they belong to)."""
    cursor = ""
    for _ in range(50):
        r = slack("conversations.list", token, types="private_channel,public_channel",
                  exclude_archived="true", limit="200", **({"cursor": cursor} if cursor else {}))
        if not r.get("ok"):
            return ""
        for ch in r.get("channels") or []:
            if ch.get("name") == name and ch.get("is_member", True):
                return ch.get("id") or ""
        cursor = (r.get("response_metadata") or {}).get("next_cursor") or ""
        if not cursor:
            return ""
    return ""


def bot_label(env_path: Path) -> str:
    slash = env_value(env_path, "HERMES_SLACK_SLASH")  # hermes-<id>, set by install.py
    return "Hermes-" + slash[len("hermes-"):] if slash.startswith("hermes-") else "Hermes"


def line_text(name: str, now: int, versions: str) -> str:
    """Slack renders <!date…> in each reader's own timezone. (pure — for tests)"""
    iso = time.strftime("%Y-%m-%d %H:%M", time.localtime(now))
    tail = f" · {versions}" if versions else ""
    return f"*{name}* · 마지막 신호 <!date^{now}^{{date_short_pretty}} {{time}}|{iso}>{tail}"


def load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def beat(conf: dict, state_path: Path, now: int | None = None) -> str:
    """Returns a short status word; never raises."""
    env_path = Path(conf.get("env_path") or "")
    token = env_value(env_path, "SLACK_BOT_TOKEN")
    if not token:
        return "no-token"
    name = conf.get("channel_name") or "hermes-health"
    state = load(state_path)
    if state.get("name", "hermes-health") != name:  # install --channel changed the target
        state = {}
    channel = state.get("channel") or find_channel(token, name)
    if not channel:
        return "no-channel"
    text = line_text(bot_label(env_path), int(now or time.time()), conf.get("versions") or "")
    ts = state.get("ts") if state.get("channel") == channel else ""
    if ts:
        r = slack("chat.update", token, channel=channel, ts=ts, text=text)
        if r.get("ok"):
            return "updated"
        if r.get("error") not in REPOST:
            return "error:" + str(r.get("error"))
        if r.get("error") in {"channel_not_found", "not_in_channel", "is_archived"}:
            state_path.unlink(missing_ok=True)  # look the channel up again next time
            return "error:" + str(r.get("error"))
    r = slack("chat.postMessage", token, channel=channel, text=text, unfurl_links="false")
    if not r.get("ok"):
        return "error:" + str(r.get("error"))
    try:
        state_path.write_text(json.dumps({"name": name, "channel": channel, "ts": r.get("ts")}), encoding="utf-8")
    except OSError:
        pass
    return "posted"


def main() -> None:
    status = beat(load(HERE / "config.json"), HERE / "state.json")
    if status not in ("updated", "posted"):
        print(f"heartbeat: {status}", file=sys.stderr)
    if "--verbose" in sys.argv:
        print(status)


if __name__ == "__main__":
    main()

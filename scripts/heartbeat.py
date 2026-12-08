#!/usr/bin/env python3
"""Heartbeat: let the admin see which Hermes bots are actually up.

    python heartbeat.py install [--every 30m] [--kit <sha>]   # idempotent; re-run after updates
    python heartbeat.py uninstall
    python heartbeat.py status

Slack shows every kit bot as online (`always_online`), so presence says nothing. This registers a
Hermes cron job (`--no-agent`, no LLM) that runs heartbeat_beat.py every 30 minutes inside the
gateway. Each run edits one message of this bot in the admin channel `#hermes-health` (name only —
no channel ID in this public repo): "Hermes-<id> · 마지막 신호 <time> · Hermes vX · kit <sha>".
A line whose time stops moving is a bot whose gateway is down.

What leaves the PC: the bot name, the time and two version strings. No conversation, no token.
The bot must be a member of the channel (the admin invites it); until then each run is a no-op.
Output is delivered nowhere (`--deliver local`), so nothing ever reaches the owner's DM.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import install  # noqa: E402

JOB_NAME = "hermes-health heartbeat"
CHANNEL = "hermes-health"
REL_SCRIPT = "heartbeat/beat.py"


def job_ids(listing: str, name: str = JOB_NAME) -> list[str]:
    """Ids of jobs called `name` in `hermes cron list --all` output. (pure — for tests)"""
    ids, current = [], None
    for line in listing.splitlines():
        m = re.match(r"^\s{0,4}([0-9a-f]{8,})\s+\[", line)
        if m:
            current = m.group(1)
            continue
        n = re.match(r"^\s+Name:\s+(.*)$", line)
        if n and current and n.group(1).strip() == name:
            ids.append(current)
    return ids


def hermes_version(text: str) -> str:
    """'Hermes Agent v0.23.6+1227.g2ce45c3 (…)' → 'Hermes v0.23.6'. (pure — for tests)"""
    m = re.search(r"\bv(\d+\.\d+\.\d+)", text)
    return f"Hermes v{m.group(1)}" if m else ""


def kit_version(explicit: str | None) -> str:
    if explicit:
        return f"kit {explicit[:7]}"
    git = shutil.which("git")
    if git and (HERE.parent / ".git").exists():
        r = subprocess.run([git, "-C", str(HERE.parent), "rev-parse", "--short=7", "HEAD"],
                           capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            return f"kit {r.stdout.strip()}"
    return ""


def remove_jobs() -> int:
    ids = job_ids(install.run("cron", "list", "--all"))
    for job in ids:
        install.run("cron", "remove", job)
    return len(ids)


def cmd_install(a: argparse.Namespace) -> None:
    env_path = Path(install.run("config", "env-path"))
    dest = env_path.parent / "scripts" / "heartbeat"
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(HERE / "heartbeat_beat.py", dest / "beat.py")
    versions = " · ".join(v for v in (hermes_version(install.run("--version")), kit_version(a.kit)) if v)
    conf = {"env_path": str(env_path), "channel_name": a.channel, "versions": versions}
    (dest / "config.json").write_text(json.dumps(conf, ensure_ascii=False, indent=1), encoding="utf-8")
    removed = remove_jobs()
    install.run("cron", "create", f"every {a.every}", "--name", JOB_NAME, "--deliver", "local",
                "--failure-deliver", "local", "--catch-up", "off", "--no-agent", "--script", REL_SCRIPT)
    print(f"heartbeat job {'replaced' if removed else 'created'}: every {a.every} → #{a.channel}")
    # One beat now, so the line shows up (or the reason it can't) without waiting for the schedule.
    r = subprocess.run([sys.executable, str(dest / "beat.py"), "--verbose"], capture_output=True, text=True,
                       encoding="utf-8", timeout=120)
    status = (r.stdout.strip() or r.stderr.strip() or "unknown").splitlines()[-1]
    hint = {"no-channel": f" (invite this bot to #{a.channel}; it starts on the next run)",
            "no-token": " (no SLACK_BOT_TOKEN in the Hermes .env)"}.get(status, "")
    print(f"first beat: {status}{hint}")


def cmd_uninstall(_: argparse.Namespace) -> None:
    n = remove_jobs()
    home = Path(install.run("config", "env-path")).parent
    shutil.rmtree(home / "scripts" / "heartbeat", ignore_errors=True)
    print(f"removed {n} heartbeat job(s)")


def cmd_status(_: argparse.Namespace) -> None:
    ids = job_ids(install.run("cron", "list", "--all"))
    print(f"heartbeat jobs: {len(ids)}" + (f" ({', '.join(ids)})" if ids else ""))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("install", help="register (or refresh) the heartbeat job")
    i.add_argument("--every", default="30m", help="interval like 30m or 1h (default 30m)")
    i.add_argument("--channel", default=CHANNEL, help=f"channel name (default {CHANNEL})")
    i.add_argument("--kit", help="kit commit to report (default: git HEAD of this checkout)")
    i.set_defaults(fn=cmd_install)
    sub.add_parser("uninstall", help="remove the job and its files").set_defaults(fn=cmd_uninstall)
    sub.add_parser("status", help="show whether the job is registered").set_defaults(fn=cmd_status)
    a = ap.parse_args()
    if getattr(a, "every", None) and not re.fullmatch(r"\d+[mh]", a.every):
        sys.exit("--every must look like 30m or 1h")
    a.fn(a)


if __name__ == "__main__":
    main()

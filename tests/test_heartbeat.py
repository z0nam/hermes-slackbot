"""heartbeat.py / heartbeat_beat.py — offline (Slack calls are stubbed)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import heartbeat  # noqa: E402
import heartbeat_beat as hb  # noqa: E402

LISTING = """
  124566bd59cc [active]
    Name:      remind: 서류 확인
    Schedule:  once at 2026-12-09 10:00

  0a1b2c3d4e5f [active]
    Name:      hermes-health heartbeat
    Schedule:  every 30m

  ffeeddccbbaa [paused]
    Name:      hermes-health heartbeat
"""


class Pure(unittest.TestCase):
    def test_job_ids_only_heartbeat(self):
        self.assertEqual(heartbeat.job_ids(LISTING), ["0a1b2c3d4e5f", "ffeeddccbbaa"])
        self.assertEqual(heartbeat.job_ids("No scheduled jobs."), [])

    def test_hermes_version(self):
        self.assertEqual(heartbeat.hermes_version("Hermes Agent v0.23.6+1227.g2ce45c3 (2026.9.24) · stable"),
                         "Hermes v0.23.6")
        self.assertEqual(heartbeat.hermes_version("garbage"), "")

    def test_line_text_uses_slack_date(self):
        t = hb.line_text("Hermes-alice", 1796616974, "Hermes v0.23.6 · kit abc1234")
        self.assertTrue(t.startswith("*Hermes-alice* · 마지막 신호 <!date^1796616974^{date_short_pretty} {time}|"))
        self.assertTrue(t.endswith(" · Hermes v0.23.6 · kit abc1234"))


class Beat(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.env = self.tmp / ".env"
        self.env.write_text("SLACK_BOT_TOKEN=xoxb-secret\nHERMES_SLACK_SLASH=hermes-alice\n", encoding="utf-8")
        self.state = self.tmp / "state.json"
        self.conf = {"env_path": str(self.env), "channel_name": "hermes-health", "versions": "Hermes v1.2.3"}
        self.calls = []

    def run_beat(self, responses):
        def fake(method, token, **params):
            self.calls.append((method, params))
            self.assertEqual(token, "xoxb-secret")
            return responses[method].pop(0) if isinstance(responses[method], list) else responses[method]
        with mock.patch.object(hb, "slack", side_effect=fake):
            return hb.beat(self.conf, self.state, now=1796616974)

    def test_first_beat_finds_channel_posts_and_saves_ts(self):
        out = self.run_beat({"conversations.list": {"ok": True, "channels": [
                                 {"id": "C_OTHER", "name": "general", "is_member": False},
                                 {"id": "G_HEALTH", "name": "hermes-health"}]},
                             "chat.postMessage": {"ok": True, "ts": "111.222"}})
        self.assertEqual(out, "posted")
        self.assertEqual(json.loads(self.state.read_text()),
                         {"name": "hermes-health", "channel": "G_HEALTH", "ts": "111.222"})
        self.assertIn("*Hermes-alice*", self.calls[-1][1]["text"])

    def test_next_beat_edits_same_message(self):
        self.state.write_text(json.dumps({"channel": "G_HEALTH", "ts": "111.222"}))
        out = self.run_beat({"chat.update": {"ok": True}})
        self.assertEqual(out, "updated")
        self.assertEqual([c[0] for c in self.calls], ["chat.update"])
        self.assertEqual(self.calls[0][1]["ts"], "111.222")

    def test_deleted_message_is_reposted(self):
        self.state.write_text(json.dumps({"channel": "G_HEALTH", "ts": "111.222"}))
        out = self.run_beat({"chat.update": {"ok": False, "error": "message_not_found"},
                             "chat.postMessage": {"ok": True, "ts": "333.444"}})
        self.assertEqual(out, "posted")
        self.assertEqual(json.loads(self.state.read_text())["ts"], "333.444")

    def test_removed_from_channel_forgets_state(self):
        self.state.write_text(json.dumps({"channel": "G_HEALTH", "ts": "111.222"}))
        out = self.run_beat({"chat.update": {"ok": False, "error": "not_in_channel"}})
        self.assertEqual(out, "error:not_in_channel")
        self.assertFalse(self.state.exists())

    def test_changed_channel_name_drops_cached_target(self):
        self.state.write_text(json.dumps({"name": "hermes-health", "channel": "G_OLD", "ts": "111.222"}))
        self.conf["channel_name"] = "new-health"
        out = self.run_beat({"conversations.list": {"ok": True, "channels": [{"id": "G_NEW", "name": "new-health"}]},
                             "chat.postMessage": {"ok": True, "ts": "555.666"}})
        self.assertEqual(out, "posted")
        self.assertNotIn("chat.update", [c[0] for c in self.calls])
        self.assertEqual(json.loads(self.state.read_text())["channel"], "G_NEW")

    def test_not_invited_is_quiet_noop(self):
        out = self.run_beat({"conversations.list": {"ok": True, "channels": []}})
        self.assertEqual(out, "no-channel")
        self.assertFalse(self.state.exists())

    def test_no_token(self):
        self.env.write_text("HERMES_SLACK_SLASH=hermes-alice\n", encoding="utf-8")
        self.assertEqual(self.run_beat({}), "no-token")

    def test_errors_never_carry_the_token(self):
        with mock.patch.object(hb.urllib.request, "urlopen", side_effect=OSError("xoxb-secret boom")):
            r = hb.slack("auth.test", "xoxb-secret")
        self.assertEqual(r, {"ok": False, "error": "OSError"})


if __name__ == "__main__":
    unittest.main()

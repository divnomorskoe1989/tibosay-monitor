import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from datetime import datetime, timezone

import monitor

SAMPLE = json.loads((Path(__file__).parent / "api_sample.json").read_text())
NOW = datetime(2026, 12, 27, 20, 20, tzinfo=timezone.utc)


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name) / "state.json"
        self.payload = copy.deepcopy(SAMPLE)
        self.messages = []

    def run_monitor(self, sender=None, dry_run=False):
        return monitor.run(self.payload, self.state, NOW,
                           sender=sender or self.messages.append, dry_run=dry_run)

    def test_real_schema_first_run_and_dedup(self):
        self.assertEqual(self.run_monitor(), 1)
        self.assertIn("28.12.2026 03:00 МСК", self.messages[0])
        self.assertIn("анонсирован", self.messages[0])
        self.assertEqual(self.run_monitor(), 0)
        self.payload["data"]["oracle"]["chance24h"] = 99
        self.payload["data"]["scheduled_reset"]["id"] = "new-post-same-deadline"
        self.assertEqual(self.run_monitor(), 0)

    def test_changed_deadline(self):
        self.run_monitor()
        self.payload["data"]["scheduled_reset"]["scheduled_for"] = "2026-12-28T01:00:00Z"
        self.assertEqual(self.run_monitor(), 1)
        self.assertIn("04:00 МСК", self.messages[-1])

    def test_new_execution_same_cycle_dedup(self):
        self.run_monitor()
        d = self.payload["data"]
        d["scheduled_reset"] = None
        d["oracle"]["mode"] = "scheduled"
        d["latest_reset"]["cycle_id"] = "new-cycle"
        d["latest_reset"]["announced_at"] = "2026-12-27T20:19:00Z"
        self.assertEqual(self.run_monitor(), 1)
        self.assertIn("зафиксирован", self.messages[-1])
        d["latest_reset"]["id"] = "new-post-same-cycle"
        self.assertEqual(self.run_monitor(), 0)

    def test_forecast_threshold_and_dedup(self):
        d = self.payload["data"]
        d["scheduled_reset"] = None
        d["active_watch"] = None
        d["oracle"]["mode"] = "forecast"
        d["oracle"]["chance24h"] = 79
        self.assertEqual(self.run_monitor(), 0)
        d["oracle"]["chance24h"] = 80
        self.assertEqual(self.run_monitor(), 1)
        self.assertIn("не подтверждение", self.messages[-1])
        d["oracle"]["chance24h"] = 99
        self.assertEqual(self.run_monitor(), 0)
        d["oracle"]["chance24h"] = 50
        self.assertEqual(self.run_monitor(), 0)
        d["oracle"]["chance24h"] = 90
        self.assertEqual(self.run_monitor(), 0)

    def test_banked_excluded(self):
        d = self.payload["data"]
        d["latest_reset"]["reset_type"] = "banked"
        d["scheduled_reset"]["reset_type"] = "banked"
        self.assertEqual(self.run_monitor(), 0)

    def test_overdue_ignored(self):
        self.payload["data"]["oracle"]["scheduledOverdue"] = True
        self.assertEqual(self.run_monitor(), 0)

    def test_stale_forecast_ignored(self):
        d = self.payload["data"]
        d["scheduled_reset"] = None
        d["active_watch"] = None
        d["oracle"]["mode"] = "forecast"
        d["oracle"]["updatedAt"] = "2026-12-25T00:00:00Z"
        self.assertEqual(self.run_monitor(), 0)

    def test_failed_delivery_retried(self):
        def fail(_):
            raise RuntimeError("delivery error")
        with self.assertRaises(RuntimeError):
            self.run_monitor(sender=fail)
        self.assertEqual(self.run_monitor(), 1)
        self.assertEqual(self.run_monitor(), 0)

    def test_dry_run_no_side_effects(self):
        self.assertEqual(self.run_monitor(dry_run=True), 1)
        self.assertFalse(self.state.exists())
        self.assertEqual(self.messages, [])

    def test_bad_schema_does_not_initialize(self):
        self.payload = {"data": {}}
        with self.assertRaises(ValueError):
            self.run_monitor()
        self.assertFalse(self.state.exists())

    def test_telegram_payload_and_error(self):
        with patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "123:dummy_token",
                                      "TELEGRAM_CHAT_ID": "456"}):
            with patch("monitor.json_request", return_value={"ok": True}) as request:
                monitor.send_telegram("hello")
                req = request.call_args.args[0]
                self.assertEqual(json.loads(req.data)["chat_id"], "456")
                self.assertEqual(json.loads(req.data)["text"], "hello")
            with patch("monitor.json_request", return_value={"ok": False}):
                with self.assertRaises(RuntimeError):
                    monitor.send_telegram("hello")


if __name__ == "__main__":
    unittest.main()

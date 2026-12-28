"""Regression cases for delayed first runs, downtime and delivery retries."""
import contextlib
import io
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import monitor


NOW = monitor.utc("2026-12-28T02:47:37Z")


def event(cycle="A", age=1, kind="regular", when=None):
    return {"cycle_id": cycle, "id": "post-" + cycle,
            "reset_type": kind, "status": "executed",
            "announced_at": when or (NOW - timedelta(hours=age)).isoformat()}


def payload(latest):
    return {"data": {"latest_reset": latest, "scheduled_reset": None, "oracle": {}}}


def page(records, cursor=None):
    return {"data": records, "pagination": {"has_more": bool(cursor), "next_cursor": cursor}}


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "state.json"
        self.messages = []

    def check(self, latest, history=(), now=NOW, sender=None):
        return monitor.run(payload(latest), self.path, now,
                           sender=sender or self.messages.append, history=history)

    def test_december_28_delayed_first_run_and_duplicate(self):
        record = event(when="2026-12-28T00:04:56Z")
        self.assertEqual(self.check(record, [record, event("old", 26)]), 1)
        self.assertIn("28.12.2026 03:04 МСК", self.messages[0])
        self.assertIn("с задержкой", self.messages[0])
        self.assertEqual(self.check(record, [record]), 0)
        self.assertEqual(monitor.load_state(self.path)["seen"], ["executed:A"])

    def test_start_excludes_old_history_and_future_records(self):
        self.assertEqual(self.check(event(age=48)), 0)
        self.assertEqual(monitor.load_state(self.path)["seen"], [])
        with self.assertRaises(ValueError):
            self.check(event(age=-1))

    def test_existing_v1_state_keeps_confirmed_deliveries(self):
        old = {"initialized": True, "seen": ["executed:A", "forecast:A"],
               "last_regular": "A", "version": 1}
        self.path.write_text(json.dumps(old))
        self.assertEqual(self.check(event(), [event(), event("old", 48)]), 0)
        self.assertEqual(monitor.load_state(self.path)["seen"], old["seen"])

    def test_gap_longer_than_first_window_and_banked_latest(self):
        self.check(event("old", 72))
        next_day = NOW + timedelta(days=3)
        records = [event("bank", -65, "banked"), event("B", -55),
                   event("A", -1), event("old", 72)]
        self.assertEqual(self.check(records[0], records, next_day), 2)
        state = monitor.load_state(self.path)
        self.assertEqual(state["seen"], ["executed:A", "executed:B"])
        self.assertEqual(state["last_regular"], "B")
        self.assertEqual(self.check(records[0], records, next_day), 0)

    def test_retry_after_partial_failure_does_not_repeat_confirmed(self):
        def unreliable(message):
            if self.messages:
                raise RuntimeError("offline")
            self.messages.append(message)

        a, b = event("A", 2), event("B")
        with self.assertRaises(RuntimeError):
            self.check(b, [b, a], sender=unreliable)
        state = monitor.load_state(self.path)
        self.assertEqual(state["seen"], ["executed:A"])
        self.assertNotIn("history_from", state)
        self.assertEqual(self.check(b, [b, a], NOW + timedelta(days=1)), 1)
        self.assertEqual(self.check(b, [b, a], NOW + timedelta(days=1)), 0)
        self.assertEqual(len(self.messages), 2)

    def test_history_unavailable_still_delivers_status_and_retries_gap(self):
        with patch("monitor.fetch", side_effect=[payload(event("B")), RuntimeError("down")]):
            with self.assertRaises(RuntimeError), contextlib.redirect_stderr(io.StringIO()):
                monitor.poll(self.path, NOW, self.messages.append)
        self.assertNotIn("history_from", monitor.load_state(self.path))
        self.assertEqual(self.check(event("B"), [event("B"), event("A", 2)]), 1)
        self.assertEqual(monitor.load_state(self.path)["seen"], ["executed:B", "executed:A"])

    def test_history_pagination_and_dry_run(self):
        pages = [payload(None), page([event("B")], "more &"), page([event("A", 3)])]
        with patch("monitor.fetch", side_effect=pages) as get:
            with contextlib.redirect_stdout(io.StringIO()):
                n = monitor.poll(self.path, NOW, self.messages.append, dry_run=True)
            self.assertIn("cursor=more+%26", get.call_args.args[0])
        self.assertEqual(n, 2)
        self.assertEqual(self.messages, [])
        self.assertFalse(self.path.exists())

    def test_repeated_history_cursor_fails_closed(self):
        with patch("monitor.fetch", return_value=page([event()], "loop")):
            with self.assertRaises(ValueError):
                monitor.fetch_history(NOW - timedelta(days=1))

    def test_get_retry_does_not_retry_post(self):
        with patch("monitor.time.sleep"), patch("monitor.json_request",
                side_effect=[RuntimeError("down"), {"data": []}]) as get:
            self.assertEqual(monitor.fetch(), {"data": []})
            self.assertEqual(get.call_count, 2)
        with patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "123:dummy",
                                      "TELEGRAM_CHAT_ID": "456"}):
            with patch("monitor.json_request", side_effect=RuntimeError("down")) as post:
                with self.assertRaises(RuntimeError):
                    monitor.send_telegram("offline")
                self.assertEqual(post.call_count, 1)


if __name__ == "__main__":
    unittest.main()

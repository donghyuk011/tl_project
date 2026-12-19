import tempfile
import unittest
from unittest.mock import patch, Mock

import actions
from app import create_app, Inbox


class PolicyTests(unittest.TestCase):
    def test_only_known_pair_can_act(self):
        with patch("actions.faulty") as faulty:
            for alert, service in [("ServiceDown", "prometheus"), ("AppSlow", "db"),
                                   ("AppCpuHigh", "web-app"), ("HealthFailed", "web-app")]:
                self.assertEqual(actions.recover(alert, service, True), "notify")
            self.assertEqual(actions.recover("ServiceDown", "db", False), "dry_run")
            faulty.assert_not_called()

    @patch("actions.restart")
    @patch("actions.faulty", return_value=False)
    def test_recheck_before_acting(self, faulty, restart):
        self.assertEqual(actions.recover("ServiceDown", "db", True), "skipped")
        restart.assert_not_called()

    @patch("actions.time.sleep")
    @patch("actions.restart")
    @patch("actions.reachable", return_value=False)
    def test_limit_restart_attempts(self, reachable, restart, sleep):
        self.assertEqual(actions.recover("ServiceDown", "web", True), "escalated")
        self.assertEqual(restart.call_count, 2)

    @patch("actions.time.sleep")
    @patch("actions.restart")
    @patch("actions.reachable", return_value=True)
    @patch("actions.faulty", side_effect=[True, True, False])
    def test_recheck_original_symptom(self, faulty, reachable, restart, sleep):
        self.assertEqual(actions.recover("AppMemoryHigh", "web-app", True), "restarted")
        restart.assert_called_once_with("web-app")
        self.assertEqual(faulty.call_count, 3)

    @patch("actions.requests.post")
    @patch("actions.requests.get")
    def test_full_after_clean_escalates(self, get, post):
        get.return_value = Mock(status_code=503)
        get.return_value.json.return_value = {"disk_used_pct": 100}
        self.assertEqual(actions.recover("StorageFull", "file", True), "escalated")
        post.assert_called_once_with("http://file:5000/debug/reset", timeout=5)

    @patch("actions.requests.get")
    def test_failed_storage_check_is_not_success(self, get):
        get.return_value.status_code = 500
        with self.assertRaises(RuntimeError):
            actions.faulty("StorageFull", "file")


class InboxTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = tmp.name + "/test.db"
        self.client = create_app(self.path, start_worker=False).test_client()
        self.inbox = Inbox(self.path, True)
        self.item = {"labels": {"alertname": "ServiceDown", "service": "file"},
                     "status": "firing", "fingerprint": "abc", "startsAt": "time1"}

    def events(self):
        return self.client.get("/events").get_json()["incidents"]

    def send(self, *items):
        return self.client.post("/alerts", json={"alerts": items}).status_code

    def test_bad_batch_rolls_back(self):
        self.assertEqual(self.send(self.item, {}), 400)
        self.assertEqual(self.events(), [])

    @patch("app.recover", return_value="restarted")
    def test_dedup_and_persistent_cooldown(self, recover):
        self.assertEqual(self.send(self.item, self.item), 202)
        self.assertTrue(self.inbox.process_one())
        self.send(self.item, dict(self.item, startsAt="time2"))
        reopened = Inbox(self.path, True)
        self.assertTrue(reopened.process_one())
        self.assertFalse(reopened.process_one())
        recover.assert_called_once()
        self.assertEqual([r["result"] for r in self.events()], ["cooldown", "restarted"])

    def test_resolved_cancels_pending_and_ignores_late_firing(self):
        self.send(self.item, dict(self.item, status="resolved"), self.item)
        self.assertFalse(self.inbox.process_one())
        self.assertIsNotNone(self.events()[0]["resolved"])

    def test_dry_run_and_resolution_metrics(self):
        self.send(self.item)
        Inbox(self.path, False).process_one()
        metric = 'noshut_recovery_open{result="dry_run"} 1'
        self.assertIn(metric, self.client.get("/metrics").text)
        self.send(dict(self.item, status="resolved"))
        self.assertNotIn(metric, self.client.get("/metrics").text)
        self.assertEqual(self.events()[0]["result"], "dry_run")

    @patch("app.recover", side_effect=RuntimeError("docker offline"))
    def test_failure_is_recorded(self, recover):
        self.send(self.item)
        with self.assertLogs("gunicorn.error", level="ERROR"):
            self.inbox.process_one()
        self.assertEqual(self.events()[0]["result"], "escalated")

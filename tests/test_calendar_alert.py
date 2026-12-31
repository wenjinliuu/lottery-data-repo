"""告警测试只模拟 GitHub，不创建真实 Issue。"""
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import calendar_alert as alert


class AlertTests(unittest.TestCase):
    def setUp(self):
        self.run = dict(path=alert.SYNC, conclusion="failure", display_title="Sync draw calendar to CloudBase",
                        id=456, run_attempt=1)
        self.steps = [{"name": alert.DISCOVERY, "conclusion": "failure"}]
        self.issues = []
        self.writes = []
        mocked = patch.object(alert, "api", side_effect=self.github)
        mocked.start()
        self.addCleanup(mocked.stop)

    def github(self, path, method="GET", **data):
        if method == "GET":
            if path.endswith("/jobs"):
                return {"jobs": [{"steps": self.steps}]}
            return [i for i in self.issues if i.get("state") != "closed"]
        self.writes.append((path, method, data))
        if method == "POST":
            self.assertEqual(path, "repos/maintainer/repo/issues")
            self.assertEqual(data["assignees"], ["maintainer"])
            issue = {**data, "user": {"login": "github-actions[bot]"}, "number": len(self.issues) + 1,
                     "assignees": [{"login": "maintainer"}]}
            self.issues.append(issue)
            return issue
        self.assertEqual(method, "PATCH")
        self.issues[int(path.split("/")[-1]) - 1].update(data)

    def notify(self):
        return alert.notify("maintainer/repo", self.run)

    def test_open_deduplicate_skip_wait_and_close_after_api_check(self):
        self.assertEqual(self.notify(), "opened")
        body = self.issues[0]["body"]
        self.assertIn("@maintainer", body)
        self.assertIn("财政部公告", body)
        self.assertIn("未发布正式全年日历", body)
        self.assertIn("/456/attempts/1", body)
        self.assertEqual(self.notify(), "updated")
        self.assertEqual(len(self.writes), 1)
        self.run["run_attempt"] = 2
        self.assertEqual(self.notify(), "updated")
        self.assertIn("/456/attempts/2", self.issues[0]["body"])
        self.assertEqual(len(self.issues), 1)
        self.run["conclusion"] = "success"
        self.steps = [{"name": alert.API_CHECK, "conclusion": "skipped"}]
        self.assertEqual(self.notify(), "waiting")
        self.assertEqual(len(self.writes), 2)
        self.steps[0]["conclusion"] = "success"
        self.assertEqual(self.notify(), "closed")
        self.assertEqual(self.issues[0]["state"], "closed")
        self.assertEqual(self.notify(), "healthy")
        self.assertEqual(len(self.writes), 3)

    def test_forecast_and_safety_window_outcomes_never_mask_failure_or_close_alert(self):
        self.steps.insert(0, {"name": alert.SAFETY_CHECK, "conclusion": "success"})
        self.steps.insert(1, {"name": alert.FORECAST_COMMIT, "conclusion": "success"})
        self.assertEqual(self.notify(), "opened")
        body = self.issues[0]["body"]
        self.assertIn("1 月 1 日–15 日安全期日历", body)
        self.assertIn("未同步到腾讯云", body)
        self.steps[0]["conclusion"] = "failure"
        self.steps[1]["conclusion"] = "failure"
        self.assertEqual(self.notify(), "updated")
        body = self.issues[0]["body"]
        self.assertIn("安全期日历同步未完成", body)
        self.assertIn("预测也未完成", body)
        self.assertIn("财政部公告", body)
        self.assertEqual(len(self.issues), 1)
        # 即使安全期核对通过，也绝不能关闭正式发布告警
        self.run["conclusion"] = "success"
        self.steps = [{"name": alert.SAFETY_CHECK, "conclusion": "success"}]
        self.assertEqual(self.notify(), "waiting")
        self.assertNotIn("state", self.issues[0])

    def test_forecast_job_failure_without_steps_is_reported(self):
        jobs = {"jobs": [{"name": "sync", "conclusion": "failure", "steps": self.steps},
                         {"name": "forecast / forecast", "conclusion": "cancelled", "steps": []}]}
        with patch.object(alert, "api", side_effect=[[], jobs, {"assignees": [{"login": "maintainer"}]}]) as mocked:
            self.assertEqual(self.notify(), "opened")
            body = mocked.call_args_list[-1].kwargs["body"]
        self.assertIn("预测也未完成", body)
        self.assertIn("财政部公告", body)

    def test_manual_success_does_not_clear_official_failure(self):
        self.assertEqual(self.notify(), "opened")
        self.run.update(conclusion="success", display_title="Resync calendar 2026")
        self.assertEqual(self.notify(), "healthy")
        self.run.update(conclusion="timed_out")
        self.assertEqual(self.notify(), "opened")
        self.assertNotIn("预测", self.issues[1]["body"])
        self.steps = [{"name": alert.API_CHECK, "conclusion": "success"}]
        self.run.update(conclusion="success")
        self.assertEqual(self.notify(), "closed")
        self.assertEqual(len(self.issues), 2)
        self.assertNotIn("state", self.issues[0])

    def test_ignores_user_issue_with_same_marker_and_does_not_copy_free_text(self):
        self.issues.append({"user": {"login": "maintainer"}, "body": "<!-- lottery-calendar:official -->"})
        self.steps = [{"name": "PRIVATE FAILURE DETAILS", "conclusion": "failure"}]
        self.assertEqual(self.notify(), "opened")
        self.assertNotIn("PRIVATE", self.issues[-1]["body"])
        self.assertEqual(len(self.issues), 2)

    def test_send_alert_even_without_job_details(self):
        with patch.object(alert, "api", side_effect=[[], subprocess.CalledProcessError(1, "gh"),
                                                     {"assignees": [{"login": "maintainer"}]}]):
            self.assertEqual(self.notify(), "opened")

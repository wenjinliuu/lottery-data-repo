"""年初首开及休市配置的防错测试。"""
import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_draw_calendar as calendar


class RolloverTests(unittest.TestCase):
    def test_2027_first_draws(self):
        first = {}
        for row in calendar.build(2027)["entries"]:
            first.setdefault(row["lottery_type"], (row["date"], row["issue"]))
        self.assertEqual(first, {
            "fc3d": ("2027-01-01", "2027001"), "kl8": ("2027-01-01", "2027001"),
            "qlc": ("2027-01-01", "2027001"), "qxc": ("2027-01-01", "27001"),
            "pl3": ("2027-01-01", "27001"), "pl5": ("2027-01-01", "27001"),
            "dlt": ("2027-01-02", "27001"), "ssq": ("2027-01-03", "2027001"),
        })

    def test_every_new_year_weekday_and_leap_year(self):
        # 仅测试周历和闰年计算，模拟全年无休市，不生成预测文件。
        weekdays = {"ssq": {2, 4, 7}, "dlt": {1, 3, 6}, "qlc": {1, 3, 5}, "qxc": {2, 5, 7}}
        seen = set()
        for year in range(2027, 2035):
            start = dt.date(year, 1, 1)
            seen.add(start.isoweekday())
            with patch.object(calendar, "load_closures", return_value=[]):
                rows = calendar.build(year)["entries"]
            for key, days in weekdays.items():
                first = next(r for r in rows if r["lottery_type"] == key)
                offset = min((day - start.isoweekday()) % 7 for day in days)
                self.assertEqual(first["date"], (start + dt.timedelta(days=offset)).isoformat())
                self.assertEqual(first["issue"], calendar.format_issue(key, year, 1))
            self.assertEqual(sum(r["lottery_type"] == "fc3d" for r in rows),
                             (dt.date(year + 1, 1, 1) - start).days)
        self.assertEqual(seen, set(range(1, 8)))

    def test_detects_wrong_issue_in_legacy_mirror_even_at_same_count(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(calendar, "ROOT", Path(tmp)):
            data = calendar.build(2027)
            for prefix in ("v2", "v2/v2"):
                path = Path(tmp) / f"public_data/{prefix}/calendar/2027.json"
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps(data))
            self.assertEqual(calendar.check_published(2027), (2007, 0))
            data["entries"][0]["issue"] = "2027002"
            path.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "entries"):
                calendar.check_published(2027)

    def test_incomplete_or_invalid_closures_stop_generation(self):
        spring, october = json.loads(calendar.CLOSURES.read_text())["years"]["2027"]
        for items in ([spring], [october, october], [spring, spring, october],
                      [dict(spring, days=9), october], [dict(spring, verified=False), october],
                      [spring, dict(spring, id="national_day")],
                      [dict(spring, start="2026-02-04", end="2026-02-13"), october]):
            with self.subTest(items=items), patch.object(calendar, "CLOSURES") as source:
                source.read_text.return_value = json.dumps({"years": {"2027": items}})
                with self.assertRaises(SystemExit):
                    calendar.build(2027)

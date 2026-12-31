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
import validate_public_data as validator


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

    def test_safety_window_matches_official_prefix_and_deactivates_once_confirmed(self):
        # 2026、2027 正式日历中 1 月 1–15 日必须与安全期逐条一致
        for year in (2026, 2027):
            safe = calendar.safety_window_entries(year)
            official = calendar.build(year)["entries"]
            self.assertEqual(official[:len(safe)], safe)
            self.assertEqual(safe[0]["date"], f"{year}-01-01")
            self.assertLessEqual(safe[-1]["date"], f"{year}-01-15")
            # 已配置正式年份时，安全期彻底失效
            self.assertFalse(calendar.safety_window_active(year, dt.date(year, 1, 1)))
            self.assertFalse(calendar.safety_window_active(year, dt.date(year, 1, 15)))
            with self.assertRaisesRegex(ValueError, "不再生效"):
                calendar.write_safety_window(year)

    def test_safety_window_write_idempotency_boundaries_and_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "closures.json"
            config.write_text('{"years":{}}', encoding="utf-8")
            with patch.multiple(calendar, ROOT=root, CLOSURES=config):
                count, changed, checked = calendar.write_safety_window(2028)
                self.assertGreater(count, 0)
                self.assertTrue(changed)
                self.assertEqual(checked, 0)
                v2_path = root / "public_data/v2/calendar/2028.json"
                legacy_path = root / "public_data/v2/v2/calendar/2028.json"
                first_bytes = v2_path.read_bytes()
                self.assertEqual(legacy_path.read_bytes(), first_bytes)
                # 重复运行不改写时间戳，避免产生无意义提交
                self.assertEqual(calendar.write_safety_window(2028), (count, False, 0))
                self.assertEqual(v2_path.read_bytes(), first_bytes)

                # 安全期时间窗边界：仅 1 月 1–15 日激活，12 月 31 日与 1 月 16 日均不激活
                self.assertFalse(calendar.safety_window_active(2028, dt.date(2027, 12, 31)))
                self.assertTrue(calendar.safety_window_active(2028, dt.date(2028, 1, 1)))
                self.assertTrue(calendar.safety_window_active(2028, dt.date(2028, 1, 15)))
                self.assertFalse(calendar.safety_window_active(2028, dt.date(2028, 1, 16)))

                # validate_public_data 在 1 月 1–15 日放行有效安全期，超期或被篡改则失败
                payload = json.loads(v2_path.read_text(encoding="utf-8"))
                validator.validate_calendar(payload, 2028, dt.date(2028, 1, 2))
                validator.validate_calendar(payload, 2028, dt.date(2028, 1, 15))
                with self.assertRaises(AssertionError):
                    validator.validate_calendar({**payload, "entries": payload["entries"][:-1]}, 2028, dt.date(2028, 1, 2))
                with self.assertRaises(SystemExit):
                    validator.validate_calendar(payload, 2028, dt.date(2028, 1, 16))

                # 拒绝覆盖非安全期文件
                v2_path.write_text(json.dumps({**payload, "entries": payload["entries"][:-1]}), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "拒绝覆盖"):
                    calendar.write_safety_window(2028)

                # 恢复有效安全期，测试日常镜像 preserve_safety_window 在 1 月 1–15 日与超期后的行为
                v2_path.write_bytes(first_bytes)
                with patch.object(calendar, "OUT_DIR", root / "public_data/v2/calendar"):
                    self.assertEqual(calendar.preserve_safety_window(2028, dt.date(2028, 1, 2)), (count, 0))
                    # 超过 1 月 15 日不再保留，交由常规 build 强制报错
                    self.assertIsNone(calendar.preserve_safety_window(2028, dt.date(2028, 1, 16)))
                    # 若已有实际开奖记录，安全期同样校验期号一致
                    by_year = root / "public_data/v2/by-year/fc3d/2028.json"
                    by_year.parent.mkdir(parents=True)
                    by_year.write_text(json.dumps({"draws": [{"date": "2028-01-01", "issue": "2028001"}]}), encoding="utf-8")
                    self.assertEqual(calendar.preserve_safety_window(2028, dt.date(2028, 1, 2)), (count, 1))
                    by_year.write_text(json.dumps({"draws": [{"date": "2028-01-01", "issue": "2028999"}]}), encoding="utf-8")
                    with self.assertRaises(SystemExit):
                        calendar.preserve_safety_window(2028, dt.date(2028, 1, 2))

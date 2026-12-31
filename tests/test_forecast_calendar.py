"""预测不依赖联网测试，也不能绕过正式发布的确认条件。"""
import datetime as dt
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import forecast_draw_calendar as fc


def holiday_files(days):
    body = json.dumps({"schemaVersion": 1, "year": 2027, "days": days}).encode()
    index = {"schemaVersion": 1, "source": "NateScarlet/holiday-cn",
             "years": {"2027": {"sha256": hashlib.sha256(body).hexdigest()}}}
    return json.dumps(index).encode(), body


class ForecastTests(unittest.TestCase):
    def test_spring_closures_against_annual_announcements(self):
        # 初一、国务院放假起止、财政部休市起止。2024 年春节假期未含除夕。
        for year, first, start, end, expected_start, expected_end in (
            (2021, "02-12", "02-11", "02-17", "02-09", "02-18"),
            (2022, "02-01", "01-31", "02-06", "01-29", "02-07"),
            (2023, "01-22", "01-21", "01-27", "01-19", "01-28"),
            (2024, "02-10", "02-10", "02-17", "02-08", "02-17"),
            (2025, "01-29", "01-28", "02-04", "01-27", "02-05"),
            (2026, "02-17", "02-15", "02-23", "02-14", "02-23"),
            (2027, "02-06", "02-05", "02-13", "02-04", "02-13"),
        ):
            def date(value):
                return dt.date.fromisoformat(f"{year}-{value}")

            with self.subTest(year=year):
                spans = fc.closure_spans(date(first), (date(start), date(end)))
                self.assertEqual(spans[0][:2], (date(expected_start), date(expected_end)))
                self.assertEqual(spans[1][:2], (date("10-01"), date("10-04")))

    def test_forecast_with_holiday_and_makeup_days(self):
        rows = [{"name": "春节", "type": "off", "date": f"2027-02-{i:02d}"} for i in range(5, 14)]
        rows.append({"name": "春节", "type": "work", "date": "2027-02-14"})
        table = "2027年2月6日   正月   星期六\r\n".encode("utf-8-sig")
        with patch.object(fc, "fetch", side_effect=[table, *holiday_files(rows)]):
            data = fc.forecast(2027)
        self.assertEqual(data["basis"], "holiday_api")
        self.assertFalse(data["verified"])
        self.assertEqual(len(data["entries"]), 2007)
        self.assertTrue(any(e["date"] == "2027-02-14" for e in data["entries"]))
        with self.assertRaises(ValueError):
            fc.save_prediction(data)

    def test_bad_data_cannot_turn_into_a_weekend_estimate(self):
        rows = [{"name": "春节", "type": "off", "date": f"2027-02-{i:02d}"} for i in range(5, 14)]
        index, body = holiday_files(rows)
        for files in [(index, body + b" "), holiday_files(rows[:2] + rows[3:]),
                      holiday_files(rows + [dict(rows[0], type="work")]), holiday_files([])]:
            with patch.object(fc, "fetch", side_effect=files), self.assertRaises(ValueError):
                fc.holiday_break(2027)
        with patch.object(fc, "fetch", return_value=b"invalid"), self.assertRaises(ValueError):
            fc.lunar_new_year(2028)

    def test_unlisted_year_is_provisional_and_can_only_upgrade(self):
        index, _ = holiday_files([])
        table = "2028年1月26日   正月   星期三".encode()
        with patch.object(fc, "fetch", side_effect=[table, index]):
            data = fc.forecast(2028)
        self.assertEqual(data["basis"], "weekend_estimate")
        self.assertEqual(data["closures"][0]["start"], "2028-01-24")
        self.assertEqual(data["closures"][0]["end"], "2028-02-02")
        self.assertTrue(all(c["verified"] is False for c in data["closures"]))
        self.assertEqual(len(data["entries"]), 2009)
        self.assertEqual(data["counts"]["fc3d"], 352)
        self.assertEqual(len({(e["lottery_type"], e["issue"]) for e in data["entries"]}), 2009)
        with tempfile.TemporaryDirectory() as tmp, patch.object(fc, "OUT", Path(tmp)), \
                patch.object(fc, "CLOSURES") as config:
            config.read_text.return_value = '{"years": {}}'
            self.assertTrue(fc.save_prediction(data))
            self.assertFalse(fc.save_prediction(data))
            self.assertTrue(fc.save_prediction(dict(data, basis="holiday_api")))
            with self.assertRaises(ValueError):
                fc.save_prediction(data)
            saved = json.loads((Path(tmp) / "2028.json").read_text())
            self.assertEqual(saved["basis"], "holiday_api")

    def test_weekend_extensions_and_year_selection(self):
        for year, expected in [(2026, ("02-15", "02-23")), (2027, ("02-05", "02-13"))]:
            first = dt.date(year, 2, 17 if year == 2026 else 6)
            self.assertEqual(tuple(d.strftime("%m-%d") for d in fc.estimate_break(first)), expected)
        self.assertEqual(fc.target_year(dt.date(2026, 12, 31), {"2027"}), 2028)
        self.assertEqual(fc.target_year(dt.date(2027, 1, 1), {"2027"}), 2028)
        self.assertIsNone(fc.target_year(dt.date(2027, 1, 1), {"2028", "2029"}))

"""离线验证财政部公告识别、发布边界和重试。"""
import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import mof_calendar as mof

TITLE = "关于2027年彩票市场休市安排的公告"
LINK = "./202612/t20261210_4006271.htm"
URL = mof.LISTS[0] + LINK[2:]
LIST = f'<a href="{LINK}" title="{TITLE}">关于2027年…</a>'
OTHER = LIST.replace("2027年", "2025年")
PAGE = f"""<title>{TITLE}</title>
<b>中华人民共和国财政部公告2026年第30号</b>
现将2027年彩票市场休市安排公告如下：
一、休市时间。春节<span>10天</span>，休市时间为2027年2月4日0：00至2月13日24:00。
国庆节4天，休市时间为2027年10月1日0:00至10月4日24:00。
二、休市期间……<title>无标题文档</title>"""


class NoticeTests(unittest.TestCase):
    def setUp(self):
        # 预期的冲突样例不应混入生产任务的公告日志。
        for stream in ("sys.stdout", "sys.stderr"):
            capture = patch(stream)
            capture.start()
            self.addCleanup(capture.stop)

    def test_relative_absolute_and_information_disclosure_links(self):
        self.assertEqual(mof.candidates(LIST, mof.LISTS[0], 2027), {URL})
        self.assertEqual(mof.candidates(LIST.replace(LINK, URL), mof.LISTS[1], 2027), {URL})
        script = f'<a href="{LINK}"><script>var str = "财政部{TITLE}";</script></a>'
        self.assertEqual(mof.candidates(script, mof.LISTS[2], 2027), {mof.LISTS[2] + LINK[2:]})
        self.assertEqual(mof.candidates(OTHER, mof.LISTS[0], 2027), set())

    def test_refuse_untrusted_links_unrecognizable_lists_and_amendments(self):
        for html in ("service unavailable", LIST.replace(LINK, "https://example.org/" + LINK),
                     LIST + LIST.replace("关于", "关于延长")):
            with self.assertRaises(ValueError):
                mof.candidates(html, mof.LISTS[0], 2027)
        with self.assertRaises(ValueError):
            mof.fetch("https://zhs.mof.gov.cn.example.org/" + LINK)

    def test_parse_valid_dates_and_reject_inconsistencies(self):
        number, spans = mof.parse_notice(PAGE, 2027)
        self.assertEqual(number, ("2026", "30"))
        self.assertEqual([s["days"] for s in spans], [10, 4])
        self.assertEqual(spans[0]["start"], "2027-02-04")
        for old, new in [(TITLE, TITLE.replace("2027", "2028")), ("现将2027", "现将2026"),
                         ("第30号", ""), ("2027年2月", "2028年2月"), ("10天", "9天"),
                         ("2月13日", "2月30日"), ("24:00", "23:00"), ("国庆节", "劳动节"),
                         ("二、", "其他1天，休市时间为……二、")]:
            with self.subTest(old=old), self.assertRaises(ValueError):
                mof.parse_notice(PAGE.replace(old, new), 2027)

    def test_conflict_between_sources_never_selects_one_silently(self):
        other_url = mof.LISTS[2] + LINK[2:]
        pages = dict(zip(mof.LISTS, [LIST, OTHER, LIST]))
        pages.update({URL: PAGE, other_url: PAGE.replace("第30号", "第31号")})
        with patch.object(mof, "fetch", side_effect=pages.__getitem__), self.assertRaises(ValueError):
            mof.discover(2027)

    def test_missing_or_invalid_notice_fails_immediately_and_requests_same_year_only(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(mof, "prepare") as publish:
            output = Path(tmp) / "output"
            config = Path(tmp) / "config"
            config.write_text('{"years":{}}')
            with patch.dict(os.environ, GITHUB_OUTPUT=str(output)), patch.object(mof.calendar, "CLOSURES", config):
                for today, result in [(dt.date(2026, 12, 29), None), (dt.date(2026, 12, 30), URLError("offline")),
                                      (dt.date(2027, 1, 1), ValueError("invalid notice"))]:
                    output.write_text("")
                    with patch.object(mof, "discover", side_effect=[result]) as discover:
                        with self.assertRaises((RuntimeError, URLError, ValueError)):
                            mof.run(today)
                        discover.assert_called_once_with(2027)
                    self.assertEqual(output.read_text(), "fallback_year=2027\n")
            publish.assert_not_called()

    def test_no_prediction_for_confirmed_manual_or_prepare_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output"
            with patch.dict(os.environ, GITHUB_OUTPUT=str(output)), patch.object(mof, "discover", return_value=None):
                with self.assertRaisesRegex(RuntimeError, "2027"):
                    mof.run(dt.date(2026, 12, 29))
                with self.assertRaises(SystemExit):
                    mof.run(dt.date(2026, 12, 29), 2099)
            with patch.dict(os.environ, GITHUB_OUTPUT=str(output)), patch.object(mof, "discover", return_value=[]), \
                    patch.object(mof, "prepare", side_effect=ValueError("conflict")):
                with self.assertRaisesRegex(ValueError, "conflict"):
                    mof.run(dt.date(2027, 12, 29))
            self.assertFalse(output.exists())

    def test_new_year_then_retry_and_conflict(self):
        pages = dict(zip(mof.LISTS, [LIST, LIST.replace(LINK, URL), OTHER]))
        pages[URL] = PAGE
        with tempfile.TemporaryDirectory() as tmp, patch.object(mof, "fetch", side_effect=pages.__getitem__):
            root = Path(tmp)
            config = root / "closures.json"
            config.write_text('{"years":{}}')
            with patch.multiple(mof.calendar, ROOT=root, CLOSURES=config):
                with patch.object(mof.calendar, "verify", return_value=(1, ["conflict"])):
                    with self.assertRaisesRegex(ValueError, "实际开奖"):
                        mof.run(dt.date(2026, 12, 15))
                self.assertEqual(json.loads(config.read_text())["years"], {})
                self.assertEqual(mof.run(dt.date(2026, 12, 15)), 2027)
                items = json.loads(config.read_text())["years"]["2027"]
                self.assertTrue(all(i["verified"] and i["source"] == URL for i in items))
                self.assertEqual(mof.calendar.check_published(2027), (2007, 0))
                def snapshot():
                    return {p: p.read_bytes() for p in root.rglob("*.json")}
                before = snapshot()
                self.assertEqual(len(before), 3)
                self.assertEqual(mof.run(dt.date(2027, 1, 2)), 2027)
                pages[URL] = PAGE.replace("2月4日", "2月3日").replace("2月13日", "2月12日")
                with self.assertRaisesRegex(ValueError, "冲突"):
                    mof.run(dt.date(2027, 1, 3))
                self.assertEqual(snapshot(), before)

    def test_manual_resync_requires_existing_calendar(self):
        with patch.object(mof, "fetch") as fetch:
            self.assertEqual(mof.run(dt.date(2027, 1, 1), 2027), 2027)
            with self.assertRaises(SystemExit):
                mof.run(dt.date(2027, 1, 1), 2099)
            fetch.assert_not_called()

    def test_official_notice_seamlessly_replaces_safety_window_and_deactivates_it(self):
        pages = dict(zip(mof.LISTS, [LIST, LIST.replace(LINK, URL), OTHER]))
        pages[URL] = PAGE
        with tempfile.TemporaryDirectory() as tmp, patch.object(mof, "fetch", side_effect=pages.__getitem__):
            root = Path(tmp)
            config = root / "closures.json"
            config.write_text('{"years":{}}', encoding="utf-8")
            with patch.multiple(mof.calendar, ROOT=root, CLOSURES=config):
                safe_count, changed, _ = mof.calendar.write_safety_window(2027)
                self.assertTrue(changed)
                self.assertLess(safe_count, 200)
                # 正式公告到达后自动替换安全期双镜像为全年 2007 期
                self.assertEqual(mof.run(dt.date(2027, 1, 3)), 2027)
                self.assertEqual(mof.calendar.check_published(2027), (2007, 0))
                # 正式发布后，安全期彻底失效
                self.assertFalse(mof.calendar.safety_window_active(2027, dt.date(2027, 1, 3)))
                with self.assertRaisesRegex(ValueError, "不再生效"):
                    mof.calendar.write_safety_window(2027)

    def test_official_publish_still_rejects_unknown_unconfigured_calendar(self):
        pages = dict(zip(mof.LISTS, [LIST, LIST.replace(LINK, URL), OTHER]))
        pages[URL] = PAGE
        with tempfile.TemporaryDirectory() as tmp, patch.object(mof, "fetch", side_effect=pages.__getitem__):
            root = Path(tmp)
            config = root / "closures.json"
            config.write_text('{"years":{}}', encoding="utf-8")
            bogus = root / "public_data/v2/calendar/2027.json"
            bogus.parent.mkdir(parents=True)
            bogus.write_text('{"schema":"duigehao.lottery.calendar","version":2,"year":2027,"generated_at":"2027-01-01","entries":[]}', encoding="utf-8")
            with patch.multiple(mof.calendar, ROOT=root, CLOSURES=config):
                with self.assertRaisesRegex(ValueError, "未纳入休市配置"):
                    mof.run(dt.date(2027, 1, 3))

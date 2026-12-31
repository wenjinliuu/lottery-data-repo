#!/usr/bin/env python3
"""从财政部年度公告生成正式日历。预测数据不参与发布。"""
import argparse
import datetime as dt
import json
import os
import re
import sys
import time
import unicodedata
from html.parser import HTMLParser
from http.client import HTTPException
from urllib.error import URLError
from urllib.parse import urljoin
from urllib.request import HTTPRedirectHandler, build_opener

import build_draw_calendar as calendar

LISTS = (
    "https://zhs.mof.gov.cn/zhengcefabu/",
    "https://www.mof.gov.cn/gkml/bulinggonggao/czbgg/",
    "https://www.mof.gov.cn/gp/xxgkml/zhs/",
)
ARTICLE = re.compile(
    r"https://(?:zhs\.mof\.gov\.cn/zhengcefabu|www\.mof\.gov\.cn/(?:gp/xxgkml/zhs|gkml/bulinggonggao/czbgg))"
    r"/[0-9]{6}/t[0-9]{8}_[0-9]+\.htm"
)
PERIOD = (r"(\d{1,2})天,休市时间为(\d{4})年(\d{1,2})月(\d{1,2})日00?:00"
          r"至(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日24:00。")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(url):
    if url not in LISTS and not ARTICLE.fullmatch(url):
        raise ValueError("拒绝非财政部公告地址")
    for attempt in range(3):
        try:
            with build_opener(NoRedirect).open(url, timeout=15) as response:
                raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise ValueError("公告页面过大")
            try:
                return raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                return raw.decode("gb18030")
        except (URLError, TimeoutError, HTTPException, ConnectionError):
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def compact(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


class Page(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.title = ""
        self.text = []
        self.links = []
        self.anchor = None
        self.section = None
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag in ("title", "script", "style"):
            # 旧版移动页在页脚又嵌入了一个无标题文档。
            self.section = "footer_title" if tag == "title" and self.title else tag
        if tag == "a":
            attrs = dict(attrs)
            self.anchor = [attrs.get("href") or "", attrs.get("title") or "", ""]

    def handle_data(self, data):
        if self.section == "title":
            self.title += data
        elif self.section is None:
            self.text.append(data)
        if self.anchor is not None:
            # 信息公开栏目用 document.write 展示标题，只读取字符串字面量。
            if self.section == "script":
                m = re.search(r'var\s+str\s*=\s*"([^"]+)"', data)
                if m:
                    self.anchor[1] = m[1]
            elif self.section is None:
                self.anchor[2] += data

    def handle_endtag(self, tag):
        if tag == self.section or tag == "title":
            self.section = None
        if tag == "a" and self.anchor is not None:
            href, title, text = self.anchor
            self.links.append((href, compact(title or text)))
            self.anchor = None


def annual_title(title, year):
    return compact(title).removeprefix("财政部") == f"关于{year}年彩票市场休市安排的公告"


def candidates(html, base, year):
    links = Page(html).links
    if not any(re.search(r"/t[0-9]{8}_\d+\.htm", href) for href, _ in links):
        raise ValueError("未识别到财政部栏目中的文章链接")
    found = set()
    for href, title in links:
        if annual_title(title, year):
            url = urljoin(base, href).replace("http://", "https://", 1)
            if not ARTICLE.fullmatch(url):
                raise ValueError("公告链接不在财政部允许的栏目内")
            found.add(url)
        elif f"{year}年" in title and "彩票" in title and "休市" in title:
            raise ValueError("存在其他休市公告或标题变更，请人工核实")
    return found


def parse_notice(html, year):
    page = Page(html)
    text = compact("".join(page.text))
    if not annual_title(page.title, year) or f"现将{year}年彩票市场休市安排公告如下" not in text:
        raise ValueError("公告标题或正文年份不符")
    numbers = set(re.findall(r"中华人民共和国财政部公告(\d{4})年第(\d+)号", text))
    if len(numbers) != 1 or int(next(iter(numbers))[0]) not in (year - 1, year):
        raise ValueError("财政部公告文号缺失或不一致")
    section = re.findall(r"一、休市时间[。:](.*?)二、休市期间", text)
    if len(section) != 1 or text.count("休市时间为") != 2:
        raise ValueError("无法唯一确认两个休市区间")
    match = re.fullmatch("春节" + PERIOD + "国庆节?" + PERIOD, section[0])
    if not match:
        raise ValueError("公告的休市区间格式异常")
    spans = []
    for key, name, offset in (("spring_festival", "春节", 0), ("national_day", "国庆", 7)):
        days, y, m, d, ey, em, ed = match.groups()[offset:offset + 7]
        start = dt.date(int(y), int(m), int(d))
        end = dt.date(int(ey or y), int(em), int(ed))
        if (start.year != year or end.year != year or end < start
                or (end - start).days + 1 != int(days)
                or (offset == 0 and (start.month > 2 or end.month > 2))
                or (offset == 7 and not start <= dt.date(year, 10, 1) <= end)):
            raise ValueError(f"{name}年份、月份或天数不一致")
        spans.append(dict(id=key, name=name, start=str(start), end=str(end), days=int(days)))
    return next(iter(numbers)), spans


def discover(year):
    urls = set()
    successes = 0
    for base in LISTS:
        try:
            html = fetch(base)
        except (URLError, TimeoutError, HTTPException, ConnectionError) as exc:
            print(f"栏目暂不可用 {base} ({type(exc).__name__})", file=sys.stderr)
            continue
        urls.update(candidates(html, base, year))
        successes += 1
    if not successes:
        raise RuntimeError("财政部栏目均不可达")
    if not urls:
        return None
    notices = [(url, parse_notice(fetch(url), year)) for url in sorted(urls)]
    source, notice = notices[0]
    if any(other != notice for _, other in notices[1:]):
        raise ValueError("多个财政部来源的公告不一致")
    (issued, number), spans = notice
    print(f"财政部公告 {issued} 年第 {number} 号 {source}")
    return [dict(item, source=source, verified=True, note=f"财政部公告 {issued} 年第 {number} 号。")
            for item in spans]


def prepare(year, spans):
    """不覆盖已有配置或镜像。云端同步失败后可从已提交的数据继续。"""
    config = json.loads(calendar.CLOSURES.read_text(encoding="utf-8"))
    previous = config["years"].get(str(year))
    if previous is not None:
        if [(i["id"], i["start"], i["end"]) for i in previous] != [
                (i["id"], i["start"], i["end"]) for i in spans]:
            raise ValueError("公告与已发布休市日期冲突，停止自动同步")
        calendar.check_published(year)
        return False
    paths = [calendar.ROOT / f"public_data/{prefix}/calendar/{year}.json"
             for prefix in ("v2", "v2/v2")]
    upgrading_safety_window = False
    for path in paths:
        if path.exists():
            existing = json.loads(path.read_text(encoding="utf-8"))
            if not calendar.is_safety_window(year, existing):
                raise ValueError("存在未纳入休市配置的日历，请检查后再发布")
            upgrading_safety_window = True
    ranges = [(dt.date.fromisoformat(i["start"]), dt.date.fromisoformat(i["end"]), i["name"])
              for i in spans]
    entries = calendar.draw_entries(year, ranges)
    if upgrading_safety_window:
        safe = calendar.safety_window_entries(year)
        if entries[:len(safe)] != safe:
            raise ValueError("正式公告与已发布安全期日历冲突，停止自动同步")
    if calendar.verify(year, {"entries": entries})[1]:
        raise ValueError("推演结果与实际开奖不符")
    config["years"][str(year)] = spans
    calendar.CLOSURES.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    data = calendar.build(year)
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n"
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    calendar.check_published(year)
    return True


def automatic_year(today):
    return today.year if today.month == 1 else today.year + 1


def run(today, manual_year=None):
    year = manual_year if manual_year is not None else automatic_year(today)
    if not 2000 <= year <= 2100:
        raise ValueError("年份超出日历服务范围")
    if manual_year is not None:
        # 保留原工作流按年份手动补同步已提交正式数据的入口。
        calendar.check_published(year)
        return year
    try:
        spans = discover(year)
        if spans is None:
            raise RuntimeError(f"未找到 {year} 年财政部公告")
    except (OSError, HTTPException, ValueError, RuntimeError):
        # 只有公告不可用才请求预测。正式日历校验、提交或云端出错不能用预测兜底。
        output = os.environ.get("GITHUB_OUTPUT")
        if output and str(year) not in json.loads(calendar.CLOSURES.read_text(encoding="utf-8"))["years"]:
            with open(output, "a", encoding="utf-8") as f:
                print(f"fallback_year={year}", file=f)
        raise
    for item in spans:
        print(item["name"], item["start"], item["end"], item["days"], "天")
    print("已生成正式日历" if prepare(year, spans) else "正式日历与公告一致")
    return year


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--year", type=int, help="仅补同步已有正式年份，省略则自动查询财政部公告")
    args = parser.parse_args()
    year = run(dt.datetime.now(calendar.BEIJING).date(), args.year)
    if year and os.environ.get("GITHUB_ENV"):
        with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as output:
            print(f"CALENDAR_YEAR={year}", file=output)

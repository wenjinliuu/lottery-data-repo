#!/usr/bin/env python3
"""预测待确认年份。只写 forecasts/，不发布到 V2 或 CloudBase。"""
import argparse
import datetime as dt
import hashlib
import json
import re
import time
from collections import Counter
from urllib.error import URLError
from urllib.request import urlopen

from build_draw_calendar import BEIJING, CLOSURES, ROOT, draw_entries, load_closures
from mof_calendar import automatic_year

HKO = "https://www.hko.gov.hk/tc/gts/time/calendar/text/files/T{}c.txt"
HOLIDAYS = "https://wenjin-cloudbase-d1empq882391ac1-1311287495.ap-shanghai.app.tcloudbase.com/holidays/v1"
OUT = ROOT / "forecasts"
DAY = dt.timedelta(days=1)


def fetch(url):
    for attempt in range(3):
        try:
            with urlopen(url, timeout=20) as response:
                return response.read()
        except (URLError, TimeoutError):
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def lunar_new_year(year):
    text = fetch(HKO.format(year)).decode("utf-8-sig")
    matches = re.findall(rf"^{year}年(\d+)月(\d+)日\s+正月\s+星期", text, re.M)
    if len(matches) != 1:
        raise ValueError("天文台对照表未能唯一定位正月初一")
    day = dt.date(year, *map(int, matches[0]))
    if not dt.date(year, 1, 21) <= day <= dt.date(year, 2, 20):
        raise ValueError("正月初一超出预期范围")
    return day


def holiday_break(year):
    """仅当索引尚未收录未来年份时允许预估，读取或校验出错则停止。"""
    index = json.loads(fetch(f"{HOLIDAYS}/index.json"))
    if index["schemaVersion"] != 1 or index["source"] != "NateScarlet/holiday-cn":
        raise ValueError("未知节假日数据源")
    years = index["years"]
    if year > max(map(int, years)):
        return None
    raw = fetch(f"{HOLIDAYS}/{year}.json")
    if hashlib.sha256(raw).hexdigest() != years[str(year)]["sha256"]:
        raise ValueError("节假日文件与索引校验值不一致")
    data = json.loads(raw)
    if data["year"] != year or data["schemaVersion"] != 1:
        raise ValueError("节假日文件年份或版本错误")
    spring = [item for item in data["days"] if item["name"] == "春节"]
    off = sorted(dt.date.fromisoformat(i["date"]) for i in spring if i["type"] == "off")
    if (not 7 <= len(off) <= 9 or off[0].year != year or off[-1].year != year
            or any(b - a != DAY for a, b in zip(off, off[1:]))
            or any(i["type"] not in ("off", "work") for i in spring)
            or any(i["type"] == "work" and dt.date.fromisoformat(i["date"]) in off
                   for i in data["days"])):
        raise ValueError("春节连休不连续、天数异常或与补班冲突")
    return off[0], off[-1]


def estimate_break(first):
    # 初稿假设除夕起连休 8 天，周一或周五起假时多接相邻的一个周末日。
    eve = first - DAY
    start = eve - DAY if eve.weekday() == 0 else eve
    end = eve + (8 if eve.weekday() == 4 else 7) * DAY
    return start, end


def closure_spans(first, holiday):
    start, end = holiday
    if not start <= first <= end:
        raise ValueError("春节假期未包含正月初一")
    start = min(start, first - DAY)
    extra = 10 - ((end - start).days + 1)
    if not 0 <= extra <= 3:
        raise ValueError("假期长度超出预测模型范围")
    return [
        (start - ((extra + 1) // 2) * DAY, end + (extra // 2) * DAY, "春节"),
        (dt.date(first.year, 10, 1), dt.date(first.year, 10, 4), "国庆"),
    ]


def forecast(year):
    first = lunar_new_year(year)
    published = holiday_break(year)
    holiday = published or estimate_break(first)
    spans = closure_spans(first, holiday)
    entries = draw_entries(year, spans)
    return {
        "schema": "duigehao.lottery.calendar.forecast",
        "year": year,
        "verified": False,
        "basis": "holiday_api" if published else "weekend_estimate",
        "lunar_new_year": first.isoformat(),
        "lunar_source": HKO.format(year),
        "holiday_source": f"{HOLIDAYS}/{year}.json" if published else None,
        "spring_break": [d.isoformat() for d in holiday],
        "closures": [
            {"name": name, "start": a.isoformat(), "end": b.isoformat(),
             "days": (b - a).days + 1, "verified": False}
            for a, b, name in spans
        ],
        "counts": dict(sorted(Counter(i["lottery_type"] for i in entries).items())),
        "entries": entries,
    }


def target_year(today, configured):
    year = automatic_year(today)
    return None if str(year) in configured else year


def save_prediction(data):
    year = data["year"]
    if str(year) in json.loads(CLOSURES.read_text(encoding="utf-8"))["years"]:
        raise ValueError("已配置正式日历，拒绝写入预测")
    path = OUT / f"{year}.json"
    if path.exists():
        old = json.loads(path.read_text(encoding="utf-8"))
        if old["basis"] == "holiday_api" and data["basis"] != "holiday_api":
            raise ValueError("拒绝用周末估算覆盖已有的节假日数据")
        if old == data:
            return False
    OUT.mkdir(exist_ok=True)
    # 每期一行，GitHub 上可直接查看日期变更。
    header = json.dumps({k: v for k, v in data.items() if k != "entries"}, ensure_ascii=False, indent=2)
    rows = (json.dumps(row, ensure_ascii=False) for row in data["entries"])
    body = header[:-2] + ',\n  "entries": [\n    ' + ",\n    ".join(rows) + "\n  ]\n}\n"
    path.write_text(body, encoding="utf-8")
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--year", type=int, help="指定年份，已配置年份仅回测")
    args = parser.parse_args()
    configured = json.loads(CLOSURES.read_text(encoding="utf-8"))["years"]
    today = dt.datetime.now(BEIJING).date()
    year = args.year if args.year is not None else target_year(today, configured)
    if year is None:
        raise SystemExit(0)
    data = forecast(year)
    print(f"### {year} 年开奖预测（未确认）")
    print("依据：" + ("春节连休数据" if data["basis"] == "holiday_api" else "农历和周末估算"))
    for item in data["closures"]:
        print(f"- {item['name']} {item['start']} 至 {item['end']}（{item['days']} 天）")
    print(f"- {len(data['counts'])} 个彩种，共 {len(data['entries'])} 期\n")
    if str(year) in configured:
        expected = [(a.isoformat(), b.isoformat()) for a, b, _ in load_closures(year)]
        if expected != [(i["start"], i["end"]) for i in data["closures"]]:
            raise SystemExit("预测与已确认安排不同，以正式配置为准")
        print("回测吻合，未写入任何文件。")
    elif year < automatic_year(today):
        raise SystemExit("只允许预测下一年或在一月补预测当年")
    else:
        print("已更新预测" if save_prediction(data) else "预测无变化")

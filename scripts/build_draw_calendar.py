#!/usr/bin/env python3
"""按年推演全部彩种的「期号 ↔ 开奖日期」绑定表。

客户端原来只能靠 API 返回的 `next_issue` 拿到下一期，跨期或补录旧票时无从选起。
这个脚本把一整年的期次一次性算出来，写进 `public_data/v2/calendar/{year}.json`。

推演规则（每次生成时与已收录的当年开奖逐条比对）：

1. 每个彩种有固定的开奖星期（`config/lotteries.json` 的 `draw_weekdays`，0 = 周日）。
2. 期号每年从 001 重新开始，按开奖日顺序递增。
3. 休市日（`config/closures.json`）**不开奖也不发期号，期号顺延**——
   不是跳号。福彩3D 2026-04-28 的真实期号是 2026108，而那天是年内第 118 天，
   差的正好是春节休市的 10 天，这条规则由此确证。
4. 期号格式分两系：
   - 福彩（ssq / fc3d / qlc / kl8）：7 位 `YYYYNNN`
   - 体彩（dlt / qxc / pl3 / pl5）：5 位 `YYNNN`
"""
import argparse
import datetime as dt
import json
from pathlib import Path

BEIJING = dt.timezone(dt.timedelta(hours=8))
ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config/lotteries.json"
CLOSURES = ROOT / "config/closures.json"
OUT_DIR = ROOT / "public_data/v2/calendar"

# 期号 7 位（含完整年份）的彩种，其余为 5 位（年份取后两位）
WIDE_ISSUE = {"ssq", "fc3d", "qlc", "kl8"}


def load_closures(year):
    data = json.loads(CLOSURES.read_text(encoding="utf-8"))
    items = data.get("years", {}).get(str(year), [])
    # 少填一个休市段就会导致后续期号错位，不能按默认天数补齐。
    ids = [item["id"] for item in items]
    if not {"spring_festival", "national_day"}.issubset(ids) or len(ids) != len(set(ids)):
        raise SystemExit(f"{year} 年休市配置缺失或重复，请核实财政部年度公告")
    spans = []
    for item in items:
        start = dt.date.fromisoformat(item["start"])
        end = dt.date.fromisoformat(item["end"])
        if (item.get("verified") is not True or start.year != year or end.year != year
                or end < start or (end - start).days + 1 != item["days"]
                or any(start <= b and end >= a for a, b, _ in spans)):
            raise SystemExit(f"{year} 年休市配置未经确认或区间有误：{item['id']}")
        spans.append((start, end, item["name"]))
    return spans


def is_closed(day, spans):
    return any(start <= day <= end for start, end, _ in spans)


def format_issue(key, year, seq):
    return f"{year}{seq:03d}" if key in WIDE_ISSUE else f"{year % 100:02d}{seq:03d}"


def draw_entries(year, spans):
    """共用排期算法，正式日历和预测各自提供休市区间。"""
    lotteries = json.loads(CONFIG.read_text(encoding="utf-8"))["lotteries"]
    entries = []
    for key, conf in lotteries.items():
        weekdays = set(conf["draw_weekdays"])
        seq = 0
        day = dt.date(year, 1, 1)
        end = dt.date(year, 12, 31)
        while day <= end:
            # config 用 0 = 周日；Python 的 weekday() 是周一 = 0
            weekday = (day.weekday() + 1) % 7
            if weekday in weekdays and not is_closed(day, spans):
                seq += 1
                entries.append({
                    "lottery_type": key,
                    "issue": format_issue(key, year, seq),
                    "date": day.isoformat(),
                    "draw_time": f"{conf['draw_time']}:00",
                    "sale_close_time": f"{conf['sale_close_time']}:00",
                })
            day += dt.timedelta(days=1)
    entries.sort(key=lambda item: (item["date"], item["lottery_type"]))

    return entries


def build(year):
    entries = draw_entries(year, load_closures(year))
    return {
        "schema": "duigehao.lottery.calendar",
        "version": 2,
        "year": year,
        "generated_at": dt.datetime.now(BEIJING).isoformat(timespec="seconds"),
        "entries": entries,
    }


def verify(year, payload):
    """拿 by-year 的真实开奖记录逐条比对推演结果。"""
    problems = []
    checked = 0
    by_type = {}
    for item in payload["entries"]:
        by_type.setdefault(item["lottery_type"], []).append(item)
    for key, entries in by_type.items():
        path = ROOT / f"public_data/v2/by-year/{key}/{year}.json"
        if not path.exists():
            continue
        real = json.loads(path.read_text(encoding="utf-8"))
        rows = real if isinstance(real, list) else real["draws"]
        table = {item["date"]: item["issue"] for item in entries}
        for row in rows:
            date, issue = row.get("date"), str(row.get("issue") or "")
            if not date or not issue:
                problems.append(f"{key} {year} 年开奖记录缺少日期或期号")
                continue
            checked += 1
            if table.get(date) != issue:
                problems.append(f"{key} {date}: 实际 {issue}，推演 {table.get(date)}")
    return checked, problems


def check_published(year):
    """逐条核对两条镜像路径和已收录开奖，忽略每次导出产生的时间戳。"""
    expected = build(year)
    checked, problems = verify(year, expected)
    if problems:
        raise ValueError(f"{year} 年 {len(problems)} 处开奖不符，首处为 {problems[0]}")
    for prefix in ("v2", "v2/v2"):
        path = ROOT / f"public_data/{prefix}/calendar/{year}.json"
        actual = json.loads(path.read_text(encoding="utf-8"))
        for key, value in expected.items():
            if key != "generated_at" and actual.get(key) != value:
                raise ValueError(f"{path} 的 {key} 与生成结果不一致")
        if not actual.get("generated_at"):
            raise ValueError(f"{path} 缺少 generated_at")
    return len(expected["entries"]), checked


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--year", type=int)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--no-verify", action="store_true")
    mode.add_argument("--check", action="store_true", help="只读核对指定年，省略年份时检查所有配置年份")
    args = parser.parse_args()

    if args.check:
        if args.year is None:
            config = json.loads(CLOSURES.read_text(encoding="utf-8"))
            years = sorted(map(int, config["years"]))
        else:
            years = [args.year]
        if not years:
            raise SystemExit("没有已配置的年份")
        for year in years:
            total, checked = check_published(year)
            result = f"已比对 {checked} 期实际开奖" if checked else "暂无实际开奖可比对"
            print(f"{year} 年两份日历一致，共 {total} 期，{result}")
        raise SystemExit(0)

    year = args.year if args.year is not None else dt.datetime.now(BEIJING).year
    payload = build(year)
    if not args.no_verify:
        checked, problems = verify(year, payload)
        if problems:
            print(f"⚠ 与真实数据比对 {checked} 期，发现 {len(problems)} 处不符：")
            for line in problems[:20]:
                print("   ", line)
            raise SystemExit(1)
        if checked:
            print(f"✓ 与真实数据比对 {checked} 期，全部一致")
        else:
            print(f"{year} 年暂无实际开奖可比对。")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    target = OUT_DIR / f"{year}.json"
    target.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )

    total = len(payload["entries"])
    lottery_count = len({item["lottery_type"] for item in payload["entries"]})
    print(f"已写出 {target}（{lottery_count} 个彩种，共 {total} 期）")

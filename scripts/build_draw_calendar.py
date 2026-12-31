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
# 历史上正月初一最早为 1 月 21 日，春节休市绝不会早于 1 月 16 日；
# 1 月 1–15 日安全期 100% 不受春节休市影响，可在年底未拿到公告时保障跨年不断档。
SAFETY_WINDOW_END = (1, 15)


def configured_years():
    return json.loads(CLOSURES.read_text(encoding="utf-8")).get("years", {})


def safety_window_entries(year):
    """生成 1 月 1 日至 1 月 15 日的安全期期次，不依赖外部网络和休市公告。"""
    end = dt.date(year, *SAFETY_WINDOW_END).isoformat()
    return [item for item in draw_entries(year, []) if item["date"] <= end]


def is_safety_window(year, payload):
    return (
        isinstance(payload, dict)
        and payload.get("schema") == "duigehao.lottery.calendar"
        and payload.get("version") == 2
        and payload.get("year") == year
        and bool(payload.get("generated_at"))
        and payload.get("entries") == safety_window_entries(year)
    )


def safety_window_active(year, today):
    """仅当目标年尚无正式配置且北京时间在 1 月 1–15 日内生效；一旦配置正式休市立即失效。"""
    if str(year) in configured_years():
        return False
    return dt.date(year, 1, 1) <= today <= dt.date(year, *SAFETY_WINDOW_END)


def preserve_safety_window(year, today):
    """在 1 月 1–15 日且尚无正式休市配置时核验现有安全期日历；正式配置到位或超期后返回 None。"""
    if not safety_window_active(year, today):
        return None
    target = OUT_DIR / f"{year}.json"
    if not target.exists():
        raise SystemExit(f"{year} 年未配置正式休市，且缺少安全期日历 {target}")
    existing = json.loads(target.read_text(encoding="utf-8"))
    if not is_safety_window(year, existing):
        raise SystemExit(f"{year} 年未配置正式休市，且 {target} 不是有效的 1 月 1–15 日安全期日历")
    checked, problems = verify(year, existing)
    if problems:
        raise SystemExit(f"{year} 年安全期日历与真实开奖不符：{problems[0]}")
    return len(existing["entries"]), checked


def write_safety_window(year):
    """写入 1 月 1–15 日安全期双镜像；已配置正式年份或已有非安全期文件时拒绝写入。"""
    if not 2000 <= year <= 2100:
        raise ValueError("年份超出日历服务范围")
    if str(year) in configured_years():
        raise ValueError(f"{year} 年已配置正式休市日历，安全期不再生效")
    paths = [ROOT / f"public_data/{prefix}/calendar/{year}.json" for prefix in ("v2", "v2/v2")]
    existing_valid = []
    for path in paths:
        if not path.exists():
            existing_valid.append(False)
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        if not is_safety_window(year, data):
            raise ValueError(f"{path} 存在非安全期日历，拒绝覆盖")
        existing_valid.append(True)
    entries = safety_window_entries(year)
    checked, problems = verify(year, {"entries": entries})
    if problems:
        raise ValueError(f"{year} 年安全期日历与实际开奖不符，首处为 {problems[0]}")
    if all(existing_valid):
        return len(entries), False, checked
    payload = {
        "schema": "duigehao.lottery.calendar",
        "version": 2,
        "year": year,
        "generated_at": dt.datetime.now(BEIJING).isoformat(timespec="seconds"),
        "entries": entries,
    }
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return len(entries), True, checked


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
    mode.add_argument("--safety-window", action="store_true",
                      help="仅为尚未配置正式休市的年份生成 1 月 1–15 日安全期双镜像")
    mode.add_argument("--allow-safety-window", action="store_true",
                      help="供日常镜像同步在 1 月 1–15 日未配置正式休市时保留并核验已发布安全期")
    args = parser.parse_args()

    if args.check:
        if args.year is None:
            years = sorted(map(int, configured_years()))
        else:
            years = [args.year]
        if not years:
            raise SystemExit("没有已配置的年份")
        for year in years:
            total, checked = check_published(year)
            result = f"已比对 {checked} 期实际开奖" if checked else "暂无实际开奖可比对"
            print(f"{year} 年两份日历一致，共 {total} 期，{result}")
        raise SystemExit(0)

    today = dt.datetime.now(BEIJING).date()
    year = args.year if args.year is not None else today.year

    if args.safety_window:
        total, changed, checked = write_safety_window(year)
        action = "已写入安全期双镜像" if changed else "安全期双镜像已是最新"
        print(f"### {year} 年春节前安全期日历（01-01 至 01-15）")
        print(f"- {action}，共 {total} 期（已比对 {checked} 期实际开奖）")
        print("- 仅用于防止跨年 1 月初断档；正式公告发布并写入休市配置后自动替换并失效。")
        raise SystemExit(0)

    if args.allow_safety_window:
        preserved = preserve_safety_window(year, today)
        if preserved is not None:
            total, checked = preserved
            print(f"⚠ {year} 年尚无正式休市配置，保留 01-01 至 01-15 安全期日历（{total} 期，已比对 {checked} 期实际开奖）")
            raise SystemExit(0)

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

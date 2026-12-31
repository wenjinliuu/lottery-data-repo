import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { LotteryApiService } from "../src/api-handler.mjs";
import { createCloudBaseDatabase } from "../src/repository.mjs";

const ALLOWED_SOURCES = new Set(["github_v2_calendar", "pre_spring_safety_window"]);

// Only fill gaps. A changed or extra issue requires review before touching production.
export function missingCalendarRows({ year, entries }, existing, source = "github_v2_calendar") {
  assert.ok(Number.isInteger(year) && year >= 2000 && year <= 2100);
  assert.ok(ALLOWED_SOURCES.has(source), "Unknown calendar sync source: " + source);
  assert.ok(entries.length > 0);
  const safetyCutoff = `${year}-01-15`;
  const pending = new Map();
  const dates = new Set();
  for (const entry of entries) {
    const key = entry.lottery_type + "/" + entry.issue;
    const dateKey = entry.lottery_type + "/" + entry.date;
    assert.equal(entry.date.slice(0, 4), String(year));
    if (source === "pre_spring_safety_window") {
      assert.ok(entry.date <= safetyCutoff, "Safety window entry exceeds Jan 15: " + entry.date);
    }
    assert.ok(!pending.has(key) && !dates.has(dateKey), "Duplicate calendar entry " + key);
    pending.set(key, entry);
    dates.add(dateKey);
  }
  for (const entry of existing) {
    const key = entry.lottery_type + "/" + entry.issue;
    assert.deepEqual(entry, pending.get(key), "CloudBase calendar conflict at " + key);
    pending.delete(key);
  }
  return Array.from(pending.values(), ({ date, ...entry }) => ({
    ...entry, draw_date: date, source,
  }));
}

async function syncCalendar(year, preflight, source = "github_v2_calendar") {
  assert.ok(process.env.CLOUDBASE_API_KEY && process.env.CLOUDBASE_ENV_ID);
  const file = new URL("../../public_data/v2/calendar/" + year + ".json", import.meta.url);
  const calendar = JSON.parse(await readFile(file, "utf8"));
  assert.equal(calendar.year, year);
  const db = createCloudBaseDatabase();
  const service = new LotteryApiService(db);
  const before = await service.calendar(year);
  const rows = missingCalendarRows(calendar, before.entries, source);
  console.log({ year, source, existing: before.entries.length, missing: rows.length });
  if (preflight) return;
  if (rows.length) {
    // One insert keeps the year's new rows in a single PostgreSQL transaction.
    const { error } = await db.from("lottery_calendar").insert(rows);
    if (error) throw new Error("Calendar insert failed: " + error.message);
  }
  const after = await service.calendar(year);
  assert.deepEqual(after.entries, calendar.entries, "Database calendar differs from GitHub");
  console.log("CloudBase calendar verified:", after.entries.length);
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const args = process.argv.slice(3);
  let preflight = false;
  let source = "github_v2_calendar";
  for (let i = 0; i < args.length; i += 1) {
    if (args[i] === "--preflight") {
      preflight = true;
    } else if (args[i] === "--source" && args[i + 1]) {
      source = args[i + 1];
      i += 1;
    } else {
      throw new Error("Unknown calendar sync argument: " + args[i]);
    }
  }
  await syncCalendar(Number(process.argv[2]), preflight, source);
}

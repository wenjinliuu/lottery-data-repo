import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { LotteryApiService } from "../src/api-handler.mjs";
import { createCloudBaseDatabase } from "../src/repository.mjs";

// Only fill gaps. A changed or extra issue requires review before touching production.
export function missingCalendarRows({ year, entries }, existing) {
  assert.ok(Number.isInteger(year) && year >= 2000 && year <= 2100);
  assert.ok(entries.length > 0);
  const pending = new Map();
  const dates = new Set();
  for (const entry of entries) {
    const key = entry.lottery_type + "/" + entry.issue;
    const dateKey = entry.lottery_type + "/" + entry.date;
    assert.equal(entry.date.slice(0, 4), String(year));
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
    ...entry, draw_date: date, source: "github_v2_calendar",
  }));
}

async function syncCalendar(year, preflight) {
  assert.ok(process.env.CLOUDBASE_API_KEY && process.env.CLOUDBASE_ENV_ID);
  const file = new URL("../../public_data/v2/calendar/" + year + ".json", import.meta.url);
  const calendar = JSON.parse(await readFile(file, "utf8"));
  assert.equal(calendar.year, year);
  const db = createCloudBaseDatabase();
  const service = new LotteryApiService(db);
  const before = await service.calendar(year);
  const rows = missingCalendarRows(calendar, before.entries);
  console.log({ year, existing: before.entries.length, missing: rows.length });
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
  const mode = process.argv[3];
  assert.ok(mode === undefined || mode === "--preflight", "Unknown calendar sync mode");
  await syncCalendar(Number(process.argv[2]), mode === "--preflight");
}

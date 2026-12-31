import test from "node:test";
import assert from "node:assert/strict";
import { missingCalendarRows } from "../scripts/sync-calendar.mjs";
import { materializeCalendarEntry } from "../src/api-contract.mjs";
import { createCloudBaseDatabase } from "../src/repository.mjs";

const first = {
  lottery_type: "pl3", issue: "27001", date: "2027-01-01",
  draw_time: "20:30:00", sale_close_time: "20:00:00",
};
const second = { ...first, issue: "27002", date: "2027-01-02" };
const calendar = { year: 2027, entries: [first, second] };

test("calendar sync only inserts missing issues and is safe to repeat", () => {
  const table = createCloudBaseDatabase("test").from("lottery_calendar");
  assert.equal(typeof table.insert, "function");
  const rows = missingCalendarRows(calendar, [first]);
  assert.deepEqual(rows.map(materializeCalendarEntry), [second]);
  assert.deepEqual(missingCalendarRows(calendar, calendar.entries), []);
});

test("calendar sync rejects conflicts, duplicates and other years before writing", () => {
  assert.throws(() => missingCalendarRows(calendar, [{ ...first, date: second.date }]), /conflict/);
  assert.throws(() => missingCalendarRows(calendar, [{ ...first, issue: "27003" }]), /conflict/);
  assert.throws(() => missingCalendarRows({ ...calendar, entries: [first, first] }, []), /Duplicate/);
  assert.throws(() => missingCalendarRows({ ...calendar, year: 2028 }, []));
});

test("safety-window sync enforces Jan 15 cutoff and upgrades cleanly to full year", () => {
  const jan15 = { ...first, issue: "27015", date: "2027-01-15" };
  const jan16 = { ...first, issue: "27016", date: "2027-01-16" };
  const safeCal = { year: 2027, entries: [first, jan15] };
  const fullCal = { year: 2027, entries: [first, jan15, jan16] };

  const safeRows = missingCalendarRows(safeCal, [], "pre_spring_safety_window");
  assert.equal(safeRows.length, 2);
  assert.ok(safeRows.every((row) => row.source === "pre_spring_safety_window"));
  assert.throws(
    () => missingCalendarRows(fullCal, [], "pre_spring_safety_window"),
    /exceeds Jan 15/,
  );

  // 正式全年日历到达后，只补齐 1 月 16 日之后的缺失期次
  const upgradeRows = missingCalendarRows(fullCal, safeCal.entries);
  assert.deepEqual(upgradeRows.map(materializeCalendarEntry), [jan16]);
  assert.equal(upgradeRows[0].source, "github_v2_calendar");
});

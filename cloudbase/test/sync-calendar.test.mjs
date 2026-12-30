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

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const source = fs.readFileSync("src/expense_splitter/web/app.js", "utf8");
const helpers = source.slice(source.indexOf("  function localDateValue("), source.indexOf("  function updateExpenseDateDay("));
const { localDateValue, formatExpenseDate } = vm.runInNewContext(helpers + "\n({ localDateValue, formatExpenseDate })");

test("expense dates use the device's local calendar day", () => {
  assert.equal(localDateValue(new Date(2026, 11, 15, 23, 59)), "2026-12-15");
  assert.equal(localDateValue(new Date(2027, 0, 1, 0, 1)), "2027-01-01");
});

test("expense dates include the weekday and year", () => {
  const expected = new Date(2026, 11, 15, 12).toLocaleDateString(undefined, {
    weekday: "short", month: "short", day: "numeric", year: "numeric"
  });
  assert.equal(formatExpenseDate("2026-12-15"), expected);
  assert.equal(formatExpenseDate("2026-02-30"), "");
  assert.equal(formatExpenseDate(""), "");
});

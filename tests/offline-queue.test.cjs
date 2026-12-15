const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function harness(fetchHandler) {
  const source = fs.readFileSync(path.join(__dirname, "../src/expense_splitter/web/app.js"), "utf8");
  // Exercise the production queue and API functions with an isolated browser context.
  const end = source.indexOf("  const demoTripId");
  assert.ok(end > 0);
  const storage = new Map();
  const localStorage = {
    getItem: key => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, String(value)),
    removeItem: key => storage.delete(key),
  };
  const element = { classList: { toggle() {}, add() {}, remove() {} }, style: {} };
  const context = {
    location: { origin: "https://example.com", search: "", hash: "", pathname: "/" },
    navigator: { language: "en", onLine: true },
    sessionStorage: { getItem: () => null, removeItem() {} },
    localStorage, document: { querySelector: () => element },
    URLSearchParams, Intl, setTimeout: () => 0, clearTimeout() {},
    fetch: fetchHandler,
  };
  vm.runInNewContext(source.slice(0, end) +
    "globalThis.queueTest = { state, syncOfflineExpenses, pendingExpenses, outboxKey }; })();", context);
  return { ...context.queueTest, localStorage };
}

const ok = () => ({ ok: true, headers: { get: () => "application/json" }, json: async () => ({}) });
const entry = (id, owner) => ({
  queue_id: id, owner_id: owner, trip_id: "trip", body: { client_request_id: id },
});

test("syncs only the signed-in account and preserves failures and newly queued entries", async () => {
  const requests = [];
  let app;
  app = harness(async (url, options) => {
    requests.push(JSON.parse(options.body).client_request_id);
    if (requests.length === 1) {
      const queue = app.pendingExpenses();
      queue.push(entry("new", "alice"));
      app.localStorage.setItem(app.outboxKey, JSON.stringify(queue));
      return ok();
    }
    throw new Error("offline");
  });
  app.state.user = { id: "alice" };
  app.state.token = "session";
  app.localStorage.setItem(app.outboxKey, JSON.stringify([
    entry("first", "alice"), entry("retry", "alice"), entry("other", "bob"),
    { queue_id: "legacy", trip_id: "trip", body: {} },
  ]));
  await app.syncOfflineExpenses();
  assert.deepEqual(requests, ["first", "retry"]);
  assert.deepEqual(JSON.parse(JSON.stringify(app.pendingExpenses())).map(item => item.queue_id),
    ["retry", "other", "legacy", "new"]);
});

test("stops syncing when the account changes", async () => {
  const requests = [];
  let app;
  app = harness(async (url, options) => {
    requests.push(JSON.parse(options.body).client_request_id);
    app.state.user = null;
    app.state.token = "";
    return ok();
  });
  app.state.user = { id: "alice" };
  app.state.token = "session";
  app.localStorage.setItem(app.outboxKey, JSON.stringify([entry("first", "alice"), entry("second", "alice")]));
  await app.syncOfflineExpenses();
  assert.deepEqual(requests, ["first"]);
  assert.equal(app.pendingExpenses()[0].queue_id, "second");
});

test("syncs a restored cookie session with an account guard", async () => {
  let headers;
  const app = harness(async (url, options) => {
    headers = options.headers;
    return ok();
  });
  app.state.user = { id: "alice" };
  app.localStorage.setItem(app.outboxKey, JSON.stringify([entry("first", "alice")]));
  await app.syncOfflineExpenses();
  assert.equal(headers["X-Account-Id"], "alice");
  assert.equal(headers.Authorization, undefined);
  assert.equal(app.pendingExpenses().length, 0);
});

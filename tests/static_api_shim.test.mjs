import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const SHIM = readFileSync(new URL("../build/static-api-shim.js", import.meta.url), "utf8");
const PAGE_URL = "https://example.test/a-stock-dashboard/";

function response(payload, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function createHarness(payloads) {
  const requests = [];
  const window = { location: { href: PAGE_URL } };
  window.fetch = async function (input) {
    const raw = typeof input === "string" ? input : input.url;
    const url = new URL(raw, PAGE_URL);
    requests.push(url.href);
    if (url.pathname.endsWith("/static-api/manifest.json")) {
      return response({ keys: Object.keys(payloads), public: true });
    }
    const prefix = "/a-stock-dashboard/static-api/";
    if (url.pathname.startsWith(prefix)) {
      const key = url.pathname.slice(prefix.length).replace(/\.json$/, "");
      if (Object.hasOwn(payloads, key)) return response(payloads[key]);
    }
    return response({ ok: false }, 404);
  };
  const document = { currentScript: { src: `${PAGE_URL}static-api-shim.js` } };
  const context = vm.createContext({
    window,
    document,
    URL,
    Response,
    Map,
    Date,
    Promise,
    console,
  });
  vm.runInContext(SHIM, context);
  return { window, requests };
}

test("quotes load directly as public JSON and reuse the JSON cache", async () => {
  const quotes = {
    ok: true,
    portfolio: { cash: 12345.67, debt: 890.0 },
    positions: [{ code: "000001", quantity: 100, broker_cost: 10.5, daily_pnl: 150.0 }],
  };
  const { window, requests } = createHarness({ quotes });

  const first = await window.fetch("/api/quotes");
  const payload = await first.json();

  assert.equal(first.status, 200);
  assert.deepEqual(payload, quotes);
  assert.equal(payload.positions[0].quantity, 100);
  assert.equal(payload.portfolio.cash, 12345.67);
  assert.equal(requests.length, 2);
  assert.match(requests[0], /static-api\/manifest\.json\?v=/);
  assert.match(requests[1], /static-api\/quotes\.json\?v=/);
  assert.doesNotMatch(requests[1], /\.enc/);

  await window.fetch("/api/quotes");
  assert.equal(requests.length, 2, "cached quotes must not trigger another request");
});

test("mutating API calls stay read-only without loading snapshots", async () => {
  const { window, requests } = createHarness({ quotes: { ok: true } });

  const result = await window.fetch("/api/portfolios", { method: "POST" });
  const payload = await result.json();

  assert.equal(result.status, 403);
  assert.equal(payload.error_code, "READ_ONLY_STATIC_DEPLOY");
  assert.equal(requests.length, 0);
});

test("a missing public snapshot returns an explicit status without a password gate", async () => {
  const { window, requests } = createHarness({ quotes: { ok: true, positions: [] } });

  const result = await window.fetch("/api/risk");
  const payload = await result.json();

  assert.equal(result.status, 200);
  assert.equal(payload.error_code, "STATIC_DATA_MISSING");
  assert.equal(requests.length, 1, "only the manifest should be requested");
});

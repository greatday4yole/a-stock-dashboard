import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const htmlSource = readFileSync(new URL("../dashboard/index.html", import.meta.url), "utf8");
const autopilotHtmlSource = readFileSync(new URL("../dashboard/autopilot.html", import.meta.url), "utf8");
const autopilotSource = readFileSync(new URL("../dashboard/autopilot.js", import.meta.url), "utf8");
const stylesSource = readFileSync(new URL("../dashboard/styles.css", import.meta.url), "utf8");

function idsIn(source) {
  return Array.from(source.matchAll(/\bid="([^"]+)"/g), (match) => match[1]);
}

test("embedded autopilot markup keeps every id unique on both pages", () => {
  for (const [name, source] of [["index.html", htmlSource], ["autopilot.html", autopilotHtmlSource]]) {
    const ids = idsIn(source);
    const duplicates = ids.filter((id, index) => ids.indexOf(id) !== index);
    assert.deepEqual([...new Set(duplicates)], [], `${name} has duplicate ids`);
  }
});

test("autopilot.js direct element lookups exist on the main page and the standalone page", () => {
  const directLookups = Array.from(
    autopilotSource.matchAll(/\$\("(ap-[a-z-]+)"\)/g),
    (match) => match[1],
  );
  assert.ok(directLookups.length >= 8, "expected the direct lookups to be discovered");
  const mainIds = new Set(idsIn(htmlSource));
  const standaloneIds = new Set(idsIn(autopilotHtmlSource));
  for (const id of directLookups) {
    assert.ok(mainIds.has(id), `index.html is missing #${id} that autopilot.js dereferences`);
    assert.ok(standaloneIds.has(id), `autopilot.html is missing #${id}`);
  }
});

test("main page embeds the full autopilot comparison after real positions", () => {
  const panelAt = htmlSource.indexOf('id="autopilot-panel"');
  const positionsAt = htmlSource.indexOf('id="positions-heading"');
  const personalAt = htmlSource.indexOf('id="personal-index-heading"');
  assert.ok(panelAt > 0, "embedded autopilot panel missing");
  assert.ok(positionsAt < panelAt, "autopilot comparison must follow the real positions table");
  assert.ok(panelAt < personalAt, "autopilot comparison must come before the personal index panel");

  const panel = htmlSource.slice(panelAt, personalAt);
  for (const heading of [
    "与真实持仓对比",
    "净值对比：自动模拟 vs 实盘",
    "最近一次自动决策",
    "持仓对照：模拟 vs 实盘",
    "自动化操作记录",
    "决策规则",
  ]) {
    assert.ok(panel.includes(heading), `embedded panel is missing section: ${heading}`);
  }
  for (const id of [
    "ap-total", "ap-return", "ap-real-return", "ap-excess", "ap-nav-chart",
    "ap-plans-body", "ap-positions-body", "ap-journal-body", "ap-rules-list",
  ]) {
    assert.ok(panel.includes(`id="${id}"`), `embedded panel is missing #${id}`);
  }
  assert.ok(panel.includes('href="/autopilot.html"'), "embedded panel must link to the standalone page");

  const navAt = htmlSource.indexOf('href="#autopilot-panel"');
  assert.ok(navAt > 0 && navAt < panelAt, "section navigation must link to the embedded panel");
  assert.ok(panelAt < htmlSource.indexOf('id="t-center-panel"'), "paper-t decision centre stays after the autopilot panel");
});

test("autopilot.js loads after echarts and app.js exactly once on the main page", () => {
  const echartsTags = htmlSource.match(/src="\/vendor\/echarts\.min\.js"/g) || [];
  const autopilotTags = htmlSource.match(/src="\/autopilot\.js(\?[^"]*)?"/g) || [];
  assert.equal(echartsTags.length, 1, "echarts must only be loaded once");
  assert.equal(autopilotTags.length, 1, "autopilot.js must only be loaded once");
  const echartsAt = htmlSource.indexOf('src="/vendor/echarts.min.js"');
  const appAt = htmlSource.search(/src="\/app\.js(\?[^"]*)?"/);
  const autopilotAt = htmlSource.search(/src="\/autopilot\.js(\?[^"]*)?"/);
  assert.ok(echartsAt < appAt && appAt < autopilotAt, "script order must be echarts, app.js, autopilot.js");
});

test("embedded autopilot panel spans the wide grid and its tables escape the 17-column sizing", () => {
  assert.match(stylesSource, /#portfolio-view > \.autopilot-embedded,\s*#portfolio-view > \.section-nav\s*\{/);
  assert.match(stylesSource, /\.positions-table\.autopilot-table\s*\{[^}]*min-width:\s*880px/s);
  assert.match(stylesSource, /\.positions-table\.autopilot-table\s*\{[^}]*table-layout:\s*auto/s);
  assert.match(stylesSource, /\.positions-table\.autopilot-table th\s*\{\s*width:\s*auto;/s);
});

/* ---------------- 渲染流程（真实 autopilot.js + 极简 DOM） ---------------- */

class FakeElement {
  constructor(id) {
    this.id = id;
    this.textContent = "";
    this.innerHTML = "";
    this.classList = { _set: new Set(), add(...names) { names.forEach((n) => this._set.add(n)); }, remove(...names) { names.forEach((n) => this._set.delete(n)); }, contains(n) { return this._set.has(n); } };
    this.listeners = {};
  }
  addEventListener(type, handler) { (this.listeners[type] ||= []).push(handler); }
  click() { (this.listeners.click || []).forEach((handler) => handler()); }
}

function createAutopilotHarness(payload, indexPayload = null) {
  const elements = new Map();
  const requests = [];
  const intervals = [];
  const document = {
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, new FakeElement(id));
      return elements.get(id);
    },
    addEventListener() {},
  };
  const chartState = { option: null, resizeCalls: 0 };
  const echarts = {
    init(el) {
      assert.equal(el.id, "ap-nav-chart");
      return { setOption(option) { chartState.option = option; }, resize() { chartState.resizeCalls += 1; } };
    },
  };
  const sandbox = {
    console,
    document,
    echarts,
    setInterval(handler, ms) { intervals.push(ms); return 1; },
    addEventListener() {},
    fetch(url) {
      requests.push(url);
      const body = url === "/api/autopilot" ? payload : indexPayload;
      if (!body) return Promise.reject(new Error("HTTP 503"));
      return Promise.resolve({ ok: true, json: () => Promise.resolve(body) });
    },
  };
  sandbox.window = sandbox;
  sandbox.window.addEventListener = sandbox.addEventListener;
  vm.createContext(sandbox);
  vm.runInContext(autopilotSource, sandbox, { filename: "dashboard/autopilot.js" });
  return { elements, requests, intervals, chartState, sandbox };
}

function samplePayload() {
  return {
    ok: true,
    initialized: true,
    trade_day: true,
    generated_at: "2026-12-31T19:49:00+08:00",
    decision_window: "14:45-14:55",
    rules: ["规则一", "规则二"],
    account: { cash: 915190.49, exposure_pct: 43.6, total_value: 1623124.49, realized_pnl: 64286.28, total_fees: 668.72, trade_count: 5 },
    base: { date: "2026-10-23", base_value: 1620319.2 },
    performance: { return_pct: 0.17, real_return_pct: -9.82, excess_pct: 9.99 },
    nav_days: [
      { date: "2026-11-10", nav: 1051.45, real_return_pct: 3.65 },
      { date: "2026-12-31", nav: 1001.7, real_return_pct: 901.8 },
    ],
    last_decision: { date: "2026-12-31", regime: "RISK_ON", regime_label: "风险偏好", score: 3, confidence: 0.8, trades: 2, exposure_after_pct: 43.6, ceiling_pct: 60 },
    positions: [
      { symbol: "688825.SH", name: "长鑫科技", shares: 900, real_shares: 800, price: 36.4, value: 32760, weight_pct: 2.02, base_weight_pct: 1.8, pnl_pct: 12.5 },
    ],
    recent_journal: [{ type: "trade", side: "buy", symbol: "688825.SH", shares: 100, price: 36.1, amount: 3610, fee: 5.4, reason: "加仓" }],
    journal_count: 1,
  };
}

test("autopilot renders summary, excess, chart, decision, position diff and journal on load", async () => {
  const harness = createAutopilotHarness(samplePayload(), { kline: [{ date: "2026-10-23", close: 1000 }, { date: "2026-11-10", close: 1010 }, { date: "2026-12-31", close: 1005 }] });
  await new Promise((resolve) => setTimeout(resolve, 0));

  assert.deepEqual(harness.requests.sort(), ["/api/autopilot", "/api/personal-index"]);
  assert.deepEqual(harness.intervals, [30000], "autopilot polls every 30 seconds");
  assert.equal(harness.elements.get("ap-status").textContent, "运行中");
  assert.equal(harness.elements.get("ap-return").textContent, "+0.17%");
  assert.equal(harness.elements.get("ap-real-return").textContent, "-9.82%");
  assert.equal(harness.elements.get("ap-excess").textContent, "+9.99%");
  assert.equal(harness.elements.get("ap-excess").classList.contains("up"), true);
  assert.equal(harness.elements.get("ap-total").textContent, "162.31万");
  assert.equal(harness.elements.get("ap-trades").textContent, "5 笔 / 669");
  assert.equal(harness.elements.get("ap-nav-meta").textContent, "2 个交易日 · 基点 1000");

  const option = harness.chartState.option;
  assert.ok(option, "chart option should be captured");
  assert.equal(option.series.length, 3, "sim, real and personal index series");
  // 实盘线按 (1 + real_return_pct / 100) × 1000 归一：3.65% → 1036.5，901.8% → 10018。
  assert.ok(Math.abs(option.series[1].data[0] - 1036.5) < 1e-9);
  assert.ok(Math.abs(option.series[1].data[1] - 10018) < 1e-9);
  // 个人指数按基点日收盘归一：1010/1000 → 1010，1005/1000 → 1005。
  assert.ok(Math.abs(option.series[2].data[0] - 1010) < 1e-9);
  assert.ok(Math.abs(option.series[2].data[1] - 1005) < 1e-9);

  assert.equal(harness.elements.get("ap-regime-badge").textContent, "风险偏好 · 上限 60%");
  assert.match(harness.elements.get("ap-positions-body").innerHTML, /688825\.SH/);
  assert.match(harness.elements.get("ap-positions-body").innerHTML, /\+100/);
  assert.match(harness.elements.get("ap-journal-body").innerHTML, /买入/);
  assert.equal(harness.elements.get("ap-rules-list").innerHTML, "<li>规则一</li><li>规则二</li>");
});

test("manual refresh re-requests data and an API failure shows a connection error without throwing", async () => {
  let fail = false;
  const payload = samplePayload();
  const harness = createAutopilotHarness(payload);
  harness.sandbox.fetch = (url) => {
    harness.requests.push(url);
    if (fail) return Promise.reject(new Error("HTTP 503"));
    return Promise.resolve({ ok: true, json: () => Promise.resolve(payload) });
  };
  const refreshButton = harness.elements.get("ap-refresh");
  assert.ok(refreshButton, "ap-refresh must be wired before first refresh");
  await new Promise((resolve) => setTimeout(resolve, 0));
  const requestsAfterLoad = harness.requests.length;
  refreshButton.click();
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.ok(harness.requests.length > requestsAfterLoad, "clicking refresh fetches again");

  fail = true;
  refreshButton.click();
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(harness.elements.get("ap-status").textContent, "连接失败");
});

test("uninitialized autopilot account only reports the pending message", async () => {
  const payload = { ok: true, initialized: false, trade_day: false, generated_at: "x", rules: ["规则一"], message: "尚未初始化" };
  const harness = createAutopilotHarness(payload);
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(harness.elements.get("ap-status").textContent, "待初始化");
  assert.equal(harness.elements.get("ap-decision-meta").textContent, "尚未初始化");
  assert.equal(harness.sandbox.document.getElementById("ap-total").textContent, "", "summary stays untouched before initialization");
});

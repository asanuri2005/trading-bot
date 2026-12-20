import test, { after } from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";
import * as m from "./metrics.js";

// Compile the actual JSX with the existing Vite stack, without opening a port.
const vite = await createServer({
  root: fileURLToPath(new URL("../", import.meta.url)),
  configFile: false, server: { middlewareMode: true, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
});
after(() => vite.close());
const ui = await vite.ssrLoadModule("/src/App.jsx");
const sample = JSON.parse(await readFile(new URL("../public/sample-data.json", import.meta.url)));
const render = (data, props = {}) => renderToStaticMarkup(React.createElement(ui.Ledger, { data, ...props }));

test("unavailable inputs never tie a known return or compute a spread", () => {
  const first = { name: "A", cum_ret: 0.1 };
  assert.equal(m.leaderGap([first, { name: "B" }]).gap, null);
  const unknown = { series: [{ date: "2026-08-10", cum_ret: null }] };
  assert.deepEqual(m.identicalBooks([{ name: "A", ...unknown }, { name: "B", ...unknown }]), {});
  assert.equal(m.percentagePoints(null), "—");
});

test("cash, benchmark gap and drawdown use common initial capital", () => {
  const book = { cum_ret: -.1, cash: 90, equity: 900, series: [{ cum_ret: -.1 }] };
  const stats = m.bookStats(book, { cum_ret: -.15 });
  assert.equal(stats.cash, .1);
  assert.ok(Math.abs(stats.drawdown + .1) < 1e-10);
  assert.ok(Math.abs(stats.gap - .05) < 1e-10);
  assert.equal(m.bookStats({}).gap, null);
  assert.equal(m.bookStats({}).cash, null);
  assert.equal(m.bookStats({}).drawdown, null);
  assert.ok(Math.abs(m.bookStats({ ...book, series: [{ cum_ret: .2 }, { cum_ret: -.1 }] }).drawdown + .25) < 1e-10);
});

test("sample requires explicit opt-in and live errors propagate without fallback", async () => {
  const calls = [];
  const fail = async (path) => { calls.push(path); return { ok: false }; };
  await assert.rejects(m.readSnapshot("?sample=0", fail));
  await assert.rejects(m.readSnapshot("", fail));
  assert.deepEqual(calls, ["data.json", "data.json"]);
  const fixture = await m.readSnapshot("?sample=1", async (path) => {
    assert.equal(path, "sample-data.json");
    return { ok: true, json: async () => sample };
  });
  assert.equal(fixture.sample, true);
  assert.deepEqual(fixture.data, sample);
  await assert.rejects(m.readSnapshot("", async () => ({ ok: true, json: async () => sample })));
});

test("changed includes exits, active excludes flats, filters combine and paging clamps", () => {
  const rows = [
    { strategy: "a", symbol: "ONE", weight: 0, previous_weight: .1 },
    { strategy: "a", symbol: "TWO", weight: .2, previous_weight: .2 },
    { strategy: "b", symbol: "TWO", weight: .3, previous_weight: 0 },
  ];
  assert.equal(m.defaultView(rows), "changed");
  assert.equal(m.defaultView([{ weight: 0 }]), "active");
  assert.deepEqual(m.filterTargets(rows, "changed"), [rows[0], rows[2]]);
  assert.deepEqual(m.filterTargets(rows, "active"), rows.slice(1));
  assert.deepEqual(m.filterTargets(rows, "all", " tw ", "a"), [rows[1]]);
  assert.equal(m.filterTargets(rows, "all").length, 3);
  assert.deepEqual(m.pageOf(rows, 9, 2).rows, [rows[2]]);
  assert.deepEqual(m.pageOf(rows, -1, 2).rows, rows.slice(0, 2));
});

test("publication and broker refresh freshness are separate from fetch time", () => {
  const deadline = "2026-08-10T17:45:00-04:00";
  const input = { next_publication_due_at: deadline, orders_refreshed: false };
  assert.equal(m.freshness(input, Date.parse(deadline) - 1).publication, false);
  assert.equal(m.freshness(input, Date.parse(deadline)).publication, true);
  assert.equal(m.freshness(input, 0).orders, true);
  assert.equal(m.freshness({}, 0).publication, null);
  assert.equal(m.freshness({}, 0).orders, null);
  const oldRefresh = { as_of: "2026-08-10", orders_refreshed: true,
    orders_refreshed_at: "2026-08-07T19:50:00Z", next_publication_due_at: deadline };
  assert.equal(m.freshness(oldRefresh, Date.parse(deadline) - 1).orders, true);
  assert.equal(m.freshness({ ...oldRefresh, orders_refreshed_at: "2026-08-10T21:20:00Z" },
    Date.parse(deadline) - 1).orders, false);
});

test("the fictional comparison has eight books and consistent combined exposure", () => {
  assert.equal(sample.schema_version, 3);
  assert.equal(sample.strategies.length, 8);
  assert.equal(sample.targets.length, 400);
  const symbols = sample.execution.symbols;
  assert.equal(symbols.length, 50);
  for (const state of ["blocked", "deferred", "partially_filled"]) {
    assert.ok(symbols.some(row => row.status === state));
  }
  for (const row of symbols) {
    assert.equal(Object.keys(row.contributions).length, 7);
    assert.equal(row.contributions.buy_and_hold, undefined);
    if (row.target_qty == null) continue;
    assert.ok(Math.abs(Object.values(row.contributions).reduce((a,b) => a+b, 0) - row.target_qty) < 1e-8);
    assert.ok(Math.abs(row.proposed_qty - row.filled_qty - row.residual_qty) < 1e-8);
  }
});

test("v2 stays cash inclusive and missing fields stay unavailable on legacy snapshots", () => {
  const partial = [{ name: "a", cum_ret: .1, series: [{ date: "2026-08-10", cum_ret: .1 }] },
    { name: "b", series: [{ date: "2026-08-10" }] }];
  const v2 = render({ schema_version: 2, strategies: partial });
  assert.match(v2, /\+10\.00%/);
  assert.match(v2, /Active targets/);
  assert.doesNotMatch(v2, /Legacy comparison|NaN|undefined/);
  const legacy = render({ strategies: partial });
  assert.match(legacy, /Legacy comparison/);
  assert.doesNotMatch(legacy, /NaN|undefined|all books identical/);
});

test("keyboard controls expose chart metric, disclosure and quick navigation", () => {
  const html = render(sample, { sample: true });
  assert.match(html, /Sample data/);
  assert.match(html, /href="#orders"/);
  assert.match(html, /<summary[^>]*>/);
  assert.match(html, /<input[^>]+type="search"/);
  assert.match(html, /Changed targets/);
  assert.match(html, /data-label="Average fill"/);
  assert.match(html, /data-label="Previous"/);
  assert.doesNotMatch(html, /class="[^"]*undefined[^"]*"/);
  assert.ok(html.indexOf('id="orders"') < html.indexOf('id="targets"'));
  assert.doesNotMatch(html, /uses whole shares|every day so far/);
  let active = "ret", focused = false;
  const toggle = ui.ChartMetric({ metric: active, onChange: (value) => { active = value; } });
  const buttons = toggle.props.children;
  assert.equal(buttons[0].props["aria-pressed"], true);
  buttons[1].props.onClick();
  assert.equal(active, "usd");
  buttons[1].props.onKeyDown({ key: "ArrowLeft", preventDefault() {},
    currentTarget: { previousElementSibling: { focus() { focused = true; } } } });
  assert.equal(active, "ret");
  assert.equal(focused, true);
});

test("the masthead identifies paper trading and snapshot age uses publication time", () => {
  const fetched = Date.now();
  const generated_at = new Date(fetched - 50 * 3600000).toISOString();
  const html = render({ ...sample, generated_at }, { fetched });
  assert.match(html, /Paper trading/);
  assert.doesNotMatch(html, /Sample data|Fictional prices/);
  assert.match(html, /Published 2 days ago/);
  assert.match(html, /Fetched .* ET/);
  assert.match(html, /href="#comparison" aria-current="location"/);
  for (const id of ["comparison", "account", "orders", "targets"]) {
    assert.ok(html.includes('href="#' + id + '"') && html.includes('id="' + id + '"'));
  }
  const missing = render({ strategies: [] }, { fetched });
  assert.match(missing, /Published —/);
  assert.doesNotMatch(missing, / ago|NaN|Invalid Date/);
});

const summary = strategies => render({ ...sample, strategies }, { sample: true })
  .match(/aria-label="Daily summary">([\s\S]*?)<\/section>/)[1].replace(/<[^>]*>/g, " ");

test("the first render compares the active leader with the reference", () => {
  const text = summary(sample.strategies);
  assert.match(text, /Day 20.*Oct 28, 2026/);
  assert.match(text, /ML LogReg.*\+5\.19%.*3\.86 pp ahead of buy &amp; hold \(\+1\.33%\)/);
  assert.match(render(sample), /ML LogReg ahead of ML Trees \(GBT\) by 0\.83 pp/);
  const ahead = sample.strategies.map(b => b.name === "buy_and_hold" ? { ...b, cum_ret: .1 } : b);
  assert.match(summary(ahead), /ML LogReg.*4\.81 pp behind buy &amp; hold \(\+10\.00%\)/);
  assert.match(summary(ahead.filter(b => b.name !== "buy_and_hold")), /— vs\. buy &amp; hold \(—\)/);
});

test("the summary is in the main landmark and the skyline is decorative", () => {
  const html = render(sample, { sample: true });
  assert.match(html, /<main>.*aria-label="Daily summary".*class="sky" aria-hidden="true".*<canvas/);
  assert.match(html, /<\/canvas>.*<h2>ML LogReg.*Published.*<\/main>/);
});

test("the headline handles tied strategies, unavailable returns and short histories", () => {
  const same = sample.strategies.map(b => ({ ...b, cum_ret: -.01 }));
  assert.match(summary(same), /7 strategies tied.*-1\.00%.*Co-leaders.*Tied with/);
  const pair = same.filter(b => b.name === "ml_logreg" || b.name === "ml_gbt");
  assert.match(summary(pair), /ML Trees.*&amp; ML LogReg.*Co-leaders/);
  assert.match(summary(same.map(b => ({ ...b, cum_ret: null }))), /No ranking/);
  assert.match(summary([]), /No ranking/);
  assert.match(render({ strategies: [] }), /Awaiting first close/);
  const first = summary(same.map(b => ({ ...b, series: b.series.slice(0, 1) })));
  assert.match(first, /Day 1.*First close/);
  assert.doesNotMatch(first, /Leader|ahead of|behind/);
});

test("history opens at the latest close with one focusable day and signed strategy gaps", () => {
  const html = render(sample);
  assert.match(html, /href="#record">History/);
  const grid = html.match(/id="record"(.*?)<\/section>/)[1];
  assert.equal((grid.match(/class="window-day"/g) || []).length, 20);
  assert.equal((grid.match(/tabindex="0"/gi) || []).length, 1);
  assert.match(grid, /Oct 28, 2026" aria-pressed="true"/);
  assert.match(grid, /aria-pressed="true" aria-describedby="window-results"/);
  assert.match(grid, /aria-label="View standings for Oct 28, 2026"/);
  assert.match(grid, /\+3\.86 pp.*-1\.17 pp/);
  assert.match(grid, /2 of 7 ahead/);
});

test("history waits for two closes and doesn't count unavailable comparisons as defeats", () => {
  const books = sample.strategies.filter(b => b.name !== "buy_and_hold");
  const view = n => render({ ...sample, strategies: books.map(b => ({ ...b, series: b.series.slice(0, n) })) });
  for (const n of [0, 1]) {
    assert.match(view(n), /Benchmark comparisons appear after two closes/);
    assert.doesNotMatch(view(n), /class="window-day"/);
    assert.doesNotMatch(view(n), /View standings/);
  }
  assert.match(view(2), /class="unknown">—.*No comparable returns/);
});

test("chart readout labels each mark even when one book has no point", () => {
  const props = {
    active: true, label: "2026-10-28",
    books: [{ name: "ml_logreg", display: "ML LogReg" }, { name: "buy_and_hold", display: "Buy & hold" }],
    payload: [{ dataKey: "ml_logreg", value: .25 }],
  };
  const tooltip = options => renderToStaticMarkup(React.createElement(ui.ChartReadout, { ...props, ...options }));
  assert.match(tooltip({ metric: "ret" }), /2026-10-28.*<svg.*ML LogReg.*\+25\.00%.*<svg.*Buy &amp; hold.*—/);
  assert.match(tooltip({ metric: "usd" }), /ML LogReg.*\+\$0\.25/);
  assert.equal(tooltip({ active: false }), "");
});

test("the first close shows published costs, including zero and unavailable values", () => {
  const opening = strategies => render({ ...sample, strategies }, { sample: true })
    .match(/class="graph">([\s\S]*?)class="standings"/)[1];
  const book = sample.strategies[0];
  const first = { ...book, series: book.series.slice(0, 1) };
  assert.match(opening([{ ...book, series: [] }]), /Starting equity.*\$12,000\.00/);
  assert.match(opening([{ ...first, costs: 2.88 }]), /Opening costs.*<strong>\$2\.88/);
  assert.match(opening([{ ...first, costs: 0 }]), /<strong>\$0\.00/);
  assert.match(opening([{ ...first, costs: null }]), /<strong>—/);
  assert.doesNotMatch(opening([first]), /class="trace"|NaN|Infinity/);
});

test("replay starts at the latest published close and waits for two trading days", () => {
  const html = render(sample);
  assert.match(html, /type="range" min="0" max="19".*aria-label="Replay day" aria-valuetext="Oct 28, 2026" value="19"/);
  assert.match(html, /class="play".*Replay<\/button>/);
  assert.doesNotMatch(html, /Pause<\/button>|Resume<\/button>/);
  assert.doesNotMatch(html, /Replay ·|<clipPath/);
  for (const count of [0, 1]) {
    const strategies = sample.strategies.map(b => ({ ...b, series: b.series.slice(0, count) }));
    assert.doesNotMatch(render({ ...sample, strategies }), /Replay day/);
  }
});

test("coincident lines keep the dashed benchmark visible and disclose the overlap", () => {
  const strategies = sample.strategies.map(b => ({ ...b, cum_ret: 0,
    series: b.series.map(p => ({ ...p, cum_ret: 0 })) }));
  const html = render({ ...sample, strategies }, { sample: true });
  const layers = [...html.matchAll(/data-series="([^"]+)"/g)].map(match => match[1]);
  assert.equal(layers.at(-1), "buy_and_hold");
  assert.match(html, /All 8 books share one line/);
  assert.doesNotMatch(render(sample), /share one line/);
});

test("tied books share rank, excluding the benchmark and unknown returns", () => {
  const strategies = sample.strategies.map(b => ({ ...b, cum_ret: null }));
  strategies.find(b => b.name === "buy_and_hold").cum_ret = .25;
  const active = strategies.filter(b => b.name !== "buy_and_hold");
  active[0].cum_ret = active[1].cum_ret = .1;
  active[2].cum_ret = -.1;
  const html = render({ ...sample, strategies }, { sample: true });
  const ranks = [...html.matchAll(/<small>(.*?)<\/small>/g)].map(match => match[1]);
  assert.deepEqual(ranks, ["", "1", "1", "3", "—", "—", "—", "—"]);
  assert.match(html, /Daily.*Cash.*Drawdown.*vs\. benchmark.*Simulated units/);
  assert.match(html, /stroke-dasharray="7 5"/);
});

test("book colors and shapes are distinct and stay put when rankings change", () => {
  const marks = strategies => {
    const html = render({ ...sample, strategies }, { sample: true });
    const keys = html.matchAll(/class="book-title">.*?fill="([^"]+)" d="([^"]+)".*?<\/svg>([^<]+)/g);
    return new Map(Array.from(keys, ([, color, path, name]) => [name, { color, path }]));
  };
  const original = marks(sample.strategies);
  assert.equal(original.size, 8);
  for (const key of ["color", "path"]) {
    assert.equal(new Set(Array.from(original.values(), mark => mark[key])).size, 8);
  }
  const reversed = sample.strategies.map(book => ({ ...book, cum_ret: -book.cum_ret }));
  assert.deepEqual(marks(reversed), original);
});

test("fetch errors, stale orders, dry-run and skipped execution are visible together", () => {
  const html = render({ ...sample, stale_publication: true, orders_refreshed: false,
    missing_inputs: ["SIM01"], execution: { dry_run: true, status: "skipped", reason: "open orders" } },
    { error: true });
  for (const phrase of ["Refresh failed", "Publication overdue", "Order refresh stale",
    "Dry run", "Execution skipped", "open orders", "SIM01"]) assert.ok(html.includes(phrase), phrase);
});

test("refresh and execution warnings precede dry-run and valuation notes", () => {
  const data = { ...sample, execution: { ...sample.execution, dry_run: true },
    verified_closes: { "2026-10-27": ["SIM03"] } };
  const notesOnly = render(data, { sample: true });
  assert.match(notesOnly, /Notes.*Dry run.*Verified valuation close/);
  assert.doesNotMatch(notesOnly, /Needs attention/);
  const mixed = render({ ...data, execution: { ...data.execution, blocked_exits: ["SIM09"] } },
    { sample: true, error: true });
  assert.match(mixed, /Needs attention.*Refresh failed.*Blocked exits · SIM09.*Notes.*Dry run/);
  assert.doesNotMatch(render(sample, { sample: true }), /Needs attention|Notes/);
});

test("unknown broker state and later attempts cannot look like an empty order history", () => {
  const outage = render({ ...sample, trades: null, orders_refreshed: false,
    execution: { status: "unavailable", blocked_exits: null, unresolved_submissions: null } });
  assert.match(outage, /Order history unavailable/);
  assert.match(outage, /Blocked exit status unavailable/);
  assert.doesNotMatch(outage, /No broker orders recorded/);
  const valid = render({ ...sample, trades: [], execution: { ...sample.execution,
    latest_attempt: { status: "skipped", reason: "open orders", dry_run: false } } });
  assert.match(valid, /No broker orders recorded/);
  assert.match(valid, /Later attempt skipped/);
  assert.match(valid, /open orders/);
  assert.doesNotMatch(valid, /Blocked exit status unavailable/);
});

test("held targets identify the original decision without claiming a new price", () => {
  const prior = { ...sample, prior_close_symbols: ["SIM01"], late_symbols: ["SIM01"] };
  const held = render({ ...prior, held_from: "2026-09-14", held_decision_at: "2026-09-14T15:41:00-04:00" });
  assert.match(held, /Weights and signal prices carried from 2026-09-14/);
  assert.match(held, /15:41/);
  assert.match(held, /Late bars · SIM01/);
  assert.doesNotMatch(held, /Using prior close/);
  assert.match(render(prior), /Using prior close for 1 symbol/);
});

test("common omissions in signal history are visible with dates and symbols", () => {
  const html = render({ ...sample, dropped_history_dates: { "2026-09-14": ["SIM02", "SIM03"] } });
  assert.match(html, /Signal history omitted/);
  assert.ok(html.includes("2026-09-14"));
  assert.ok(html.includes("SIM02, SIM03"));
  assert.doesNotMatch(render(sample), /Signal history omitted/);
});

test("skipped paper run and refused symbols are visible without implying a fill", () => {
  const skipped = render({ ...sample, execution: { status: "skipped", dry_run: false, reason: "market closed",
    latest_attempt: { status: "preview", dry_run: true } } });
  assert.match(skipped, /Execution skipped/);
  assert.match(skipped, /Later dry run/);
  assert.doesNotMatch(skipped, /Showing the paper execution/);
  const refused = render({ ...sample, execution: { ...sample.execution,
    symbols: sample.execution.symbols.map(r => r.symbol === "SIM01" ? { ...r, status: "rejected" } : r) } });
  assert.match(refused, /Rejected orders · SIM01/);
});

test("history omissions disclose cross-stock effects and verified valuations remain distinct", () => {
  const html = render({ ...sample, dropped_history_dates: { "2026-09-14": ["SIM02"] },
    verified_closes: { "2026-09-15": ["SIM03"] } });
  assert.match(html, /can change signals for other stocks/i);
  assert.match(html, /Verified valuation close/);
  assert.match(html, /2026-09-15/);
  assert.doesNotMatch(render(sample), /Verified valuation close|can change signals for other stocks/i);
});

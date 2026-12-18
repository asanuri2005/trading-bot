import test from "node:test";
import assert from "node:assert/strict";
import { benchmarkHistory, buildPlot, markerAt, replayLead, replayProgress, signedGap, standingsAt, tradingDates } from "./race.js";

function book(name, points) {
  return { name, series: points.map(([day, cum_ret, cum_pnl]) => ({
    date: "2026-10-0" + day, cum_ret, cum_pnl,
  })) };
}

const plot = (books, metric = "ret") => buildPlot(books, tradingDates(books), metric, 320);

test("replay uses the selected close's ranks even if the leaders diverge later", () => {
  const books = [book("A", [[1, .03], [2, -.01]]), book("B", [[1, .03], [2, .02]]),
    book("C", [[1, .01], [2, .03]]), book("D", [[2, .02]])];
  const first = standingsAt(books, "2026-10-01");
  const { leaders, gap } = replayLead(first);
  assert.deepEqual(leaders.map(b => b.name), ["A", "B"]);
  assert.ok(Math.abs(gap - .02) < 1e-10);
  assert.equal(replayLead(first.filter(b => b.name !== "C")).gap, null);
  assert.equal(replayLead(standingsAt(books, "2026-09-30")).gap, null);
  assert.deepEqual(replayLead(standingsAt(books, "2026-10-02")).leaders.map(b => b.name), ["C"]);
});

test("history compares only shared closes and keeps the latest strategy order", () => {
  const books = [
    book("B", [[2, .25], [3, .5], [4, 0]]),
    book("buy_and_hold", [[4, 0], [2, .125], [1, -.125]]),
    book("A", [[1, -.25], [2, null], [4, 1e-15]]),
  ];
  const dates = tradingDates(books);
  const rows = benchmarkHistory(books, dates);
  assert.deepEqual(rows.map(r => r.book.name), ["B", "A"]);
  assert.deepEqual(rows[0].gaps, [null, .125, null, 0]);
  assert.deepEqual(rows[1].gaps, [-.125, null, null, 0]);
  assert.deepEqual(benchmarkHistory([books[0]], dates)[0].gaps, [null, null, null, null]);
});

test("signed percentage point gaps distinguish small differences, ties and missing values", () => {
  assert.deepEqual([.01, -.005, .000001, -.000001, 0, null].map(signedGap),
    ["+1.00 pp", "-0.50 pp", "+<0.01 pp", "-<0.01 pp", "0.00 pp", "—"]);
});

test("playback moves steadily between closes and reduced motion only steps whole days", () => {
  for (const duration of [150, 615]) {
    let previous = 0;
    for (let ms = 1; ms < duration; ms++) {
      const next = replayProgress(ms, duration, false);
      assert.ok(next > previous && next < 1);
      previous = next;
    }
    assert.equal(replayProgress(duration, duration, false), 1);
    assert.equal(replayProgress(649, duration, true), 0);
    assert.equal(replayProgress(650, duration, true), 1);
    assert.equal(replayProgress(60000, duration, false), 1);
  }
});

test("only draw moving markers on contiguous line segments", () => {
  const ys = [null, 4, 0, null, 2];
  assert.equal(markerAt(ys, .75), null);
  assert.deepEqual(markerAt(ys, 1.25), { index: 1.25, y: 3 });
  assert.deepEqual(markerAt(ys, 2.5), { index: 2, y: 0 });
  assert.equal(markerAt(ys, 3), null);
  assert.deepEqual(markerAt(ys, 4), { index: 4, y: 2 });
});

test("replay ranks a common trading date without leaking future peaks or today's balances", () => {
  const books = [
    { ...book("A", [[1, .01, 10], [2, .05, 50]]), cash: 90, positions: { SIM01: 4 }, cum_ret: .05 },
    book("B", [[1, .02, 20], [2, .01, 10]]),
  ];
  const first = standingsAt(books, "2026-10-01");
  assert.deepEqual(first.map(b => [b.name, b.cum_ret, b.cum_pnl]), [["B", .02, 20], ["A", .01, 10]]);
  assert.deepEqual(first[1].series, [books[0].series[0]]);
  assert.equal(first[1].cash, undefined);
  assert.equal(first[1].positions, undefined);
  assert.equal(standingsAt(books, null), books);
  assert.equal(books[0].series.length, 2);
});

test("replay keeps true zeroes and ties separate from gaps and later starts", () => {
  const books = [book("A", [[1, .1, 10], [3, .2, 20]]), book("B", [[3, -.2, -20]]),
    book("D", [[2, 0, null]]), book("C", [[2, 0, 0]]), book("E", [[2, null, 3]])];
  const day = standingsAt(books, "2026-10-02");
  assert.deepEqual(day.map(b => [b.name, b.cum_ret, b.cum_pnl]), [
    ["C", 0, 0], ["D", 0, null], ["A", undefined, undefined], ["B", undefined, undefined], ["E", null, 3],
  ]);
});

test("flat returns use a bounded scale around zero", () => {
  const flat = book("A", [[1, 0, 0], [2, 0, 0]]);
  for (const metric of ["ret", "usd"]) {
    const { ticks, lines, height } = plot([flat], metric);
    assert.deepEqual(ticks, [-1, 0, 1]);
    assert.equal(lines[0].ys[0], height / 2);
  }
});

test("late starts and missing points make gaps, including in just one metric", () => {
  const books = [
    book("A", [[4, .04, 40], [1, .01, 10], [2, .02, 20], [3, .03, 30]]),
    book("B", [[2, .01, 12], [3, null, 15], [4, .02, 25]]),
  ];
  const { lines, dates } = plot(books);
  assert.equal(dates.length, 4);
  assert.deepEqual(lines[1].values, [null, .01, null, .02]);
  assert.deepEqual(lines[1].markers, [1, 3]);
  assert.doesNotMatch(lines[1].path, /L|NaN/);
  assert.match(plot(books, "usd").lines[1].path, /^M[^L]*L[^L]*L/);
  assert.equal(books[0].series[0].date, "2026-10-04");
});

test("the scale covers losses and tiny gains without inventing missing data", () => {
  for (const value of [-.176, .00001, 2.34]) {
    const { ticks } = plot([book("A", [[1, value], [2, value]])]);
    assert.ok(ticks.includes(0) && ticks[0] <= value * 100 && ticks.at(-1) >= value * 100);
    assert.ok(ticks.length <= 6);
  }
  assert.equal(plot([book("A", [[1, null], [2, null]])]).empty, true);
});

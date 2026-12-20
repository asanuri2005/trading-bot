import test from "node:test";
import assert from "node:assert/strict";
import { buildPlot, tradingDates } from "./race.js";

function book(name, points) {
  return { name, series: points.map(([day, cum_ret, cum_pnl]) => ({
    date: "2026-10-0" + day, cum_ret, cum_pnl,
  })) };
}

const plot = (books, metric = "ret") => buildPlot(books, tradingDates(books), metric, 320);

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

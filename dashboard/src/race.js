import { bookStats, byReturn, leaderGap, percentagePoints } from "./metrics.js";

// Align by trading date, never by a book's index into its own series.
export function tradingDates(books) {
  return [...new Set(books.flatMap(b => (b.series || []).map(p => p.date)).filter(Boolean))].sort();
}

// Today's positions, cash and costs aren't part of the daily series. Only
// expose the history through the selected close, including for drawdown.
export function standingsAt(books, date) {
  if (!date) return books;
  return byReturn(books.map(({ name, display, series }) => {
    const history = (series || []).filter(point => point.date <= date);
    const point = history.findLast(p => p.date === date);
    return { name, display, series: history, cum_ret: point?.cum_ret, cum_pnl: point?.cum_pnl };
  }));
}

// Past closes have no holdings to compare. Use the standings' shared rank
// for the lead text without claiming that these books held the same stocks.
export function replayLead(standings) {
  const [first, ...rest] = standings;
  if (!Number.isFinite(first?.cum_ret)) return { leaders: [], gap: null };
  const tied = rest.filter(b => Number.isFinite(b.cum_ret) && Math.abs(first.cum_ret - b.cum_ret) < 1e-10);
  return leaderGap(standings, { [first.name]: tied.map(b => b.name) });
}

// Use the same comparison as the expanded standings, matching by close.
// A day before a book launched or without a reference is not a loss.
export function benchmarkHistory(books, dates) {
  const points = book => new Map((book?.series || []).map(p => [p.date, p]));
  const reference = points(books.find(b => b.name === "buy_and_hold"));
  return books.filter(b => b.name !== "buy_and_hold").map(book => {
    const series = points(book);
    const gaps = dates.map(date => {
      const { gap } = bookStats(series.get(date) || {}, reference.get(date));
      return gap != null && Math.abs(gap) < 1e-10 ? 0 : gap;
    });
    return { book, gaps };
  });
}

export function signedGap(gap) {
  if (!Number.isFinite(gap)) return "—";
  if (!gap) return percentagePoints(0);
  const amount = Math.abs(gap);
  return (gap > 0 ? "+" : "-") + (amount < .00005 ? "<0.01 pp" : percentagePoints(amount));
}

// Slow slightly at each close without stopping. Reduced motion advances
// in whole days. Only the drawing uses fractions, never the reported values.
export function replayProgress(elapsed, duration, reduced) {
  const t = Math.min(1, elapsed / (reduced ? 650 : duration));
  return reduced ? Math.floor(t) : t - .04 * Math.sin(2 * Math.PI * t);
}

// A gap ends the line. Don't slide a marker across missing dates.
export function markerAt(ys, cursor) {
  const i = Math.floor(cursor);
  if (ys[i] == null) return null;
  if (ys[i + 1] == null) return { index: i, y: ys[i] };
  return { index: cursor, y: ys[i] + (ys[i + 1] - ys[i]) * (cursor - i) };
}

const shortDate = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
const fullDate = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });
export function dayLabel(date, withYear = false) {
  const time = Date.parse(date);
  return Number.isFinite(time) ? (withYear ? fullDate : shortDate).format(time) : "—";
}

// Tick units are dollars or percentage points. Include the zero baseline in both.
function axisTicks(low, high) {
  if (low === high) return [-1, 0, 1];
  const target = (high - low) / 4;
  const unit = 10 ** Math.floor(Math.log10(target));
  const step = [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find(n => n * unit >= target) * unit;
  const first = Math.floor(low / step), last = Math.ceil(high / step);
  return Array.from({ length: last - first + 1 }, (_, i) => Number(((first + i) * step).toPrecision(10)));
}

export function buildPlot(books, dates, metric, width) {
  const dollars = metric === "usd";
  const key = dollars ? "cum_pnl" : "cum_ret", factor = dollars ? 1 : 100;
  let low = 0, high = 0, empty = true;
  const series = books.map(book => {
    const points = new Map((book.series || []).map(point => [point.date, point[key]]));
    const values = dates.map(date => {
      const v = points.get(date);
      if (!Number.isFinite(v)) return null;
      empty = false;
      low = Math.min(low, v * factor);
      high = Math.max(high, v * factor);
      return v;
    });
    return { name: book.name, values };
  });
  const ticks = axisTicks(low, high);
  const label = n => dollars ? (n < 0 ? "-$" : "$") + Math.abs(n) : n + "%";
  const left = Math.max(38, 14 + 7 * Math.max(...ticks.map(n => label(n).length)));
  const right = width - 14, height = width < 440 ? 198 : 272;
  const x = i => left + i * (right - left) / Math.max(1, dates.length - 1);
  const y = n => height * (ticks.at(-1) - n) / (ticks.at(-1) - ticks[0]);
  const lines = series.map(({ name, values }) => {
    const ys = values.map(v => v === null ? null : y(v * factor));
    const markers = [];
    const path = ys.map((py, i) => {
      if (py === null) return "";
      // Mark the actual end of each run, including isolated one-day readings.
      if (ys[i + 1] == null) markers.push(i);
      return (ys[i - 1] == null ? "M" : "L") + x(i).toFixed(2) + " " + py.toFixed(2);
    }).join("");
    return { name, values, ys, markers, path };
  });
  const count = Math.min(dates.length, Math.max(2, Math.min(6, Math.floor((right - left) / 72))));
  const labels = Array.from({ length: count }, (_, i) =>
    Math.round(i * (dates.length - 1) / Math.max(count - 1, 1)));
  return { dates, lines, ticks, left, right, height, labels, x, y, label, empty };
}

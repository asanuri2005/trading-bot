export const byReturn = (books) => [...books].sort((a, b) => {
  const x = Number.isFinite(a.cum_ret) ? a.cum_ret : -Infinity;
  const y = Number.isFinite(b.cum_ret) ? b.cum_ret : -Infinity;
  return Math.abs(y - x) < 1e-10 || y === x ? String(a.name).localeCompare(String(b.name)) : y - x;
});

export function percentagePoints(gap) {
  if (!Number.isFinite(gap)) return "—";
  return `${(gap * 100).toFixed(2)} pp`;
}

const close = (a, b) => Number.isFinite(a) && Number.isFinite(b)
  && Math.abs(a - b) <= 1e-9 * Math.max(1, Math.abs(a), Math.abs(b));

function sameBook(a, b) {
  const pa = a.positions;
  const pb = b.positions;
  if (!pa || !pb || !close(a.cum_ret, b.cum_ret)) return false;
  const symbols = Object.keys(pa);
  if (symbols.length !== Object.keys(pb).length) return false;
  if (symbols.some((s) => !(s in pb) || !close(pa[s], pb[s]))) return false;
  const sa = a.series || [];
  const sb = b.series || [];
  return sa.length > 0 && sa.length === sb.length
    && sa.every((p, i) => p.date === sb[i].date && close(p.cum_ret, sb[i].cum_ret));
}

// Only current positions and the published return histories are observable.
export function identicalBooks(books) {
  const twins = {};
  for (const a of books) {
    for (const b of books) {
      if (a !== b && sameBook(a, b)) (twins[a.name] ||= []).push(b.name);
    }
  }
  return twins;
}

// The leading group (the best book plus any twins) and its lead over the
// best book outside that group. `gap` is null when every book is identical.
export function leaderGap(books, twins = identicalBooks(books)) {
  const ranked = byReturn(books).filter(b => Number.isFinite(b.cum_ret));
  if (!ranked.length) return { leaders: [], gap: null };
  const group = new Set([ranked[0].name, ...(twins[ranked[0].name] || [])]);
  const leaders = ranked.filter((b) => group.has(b.name));
  const runnerUp = ranked.find((b) => !group.has(b.name));
  return { leaders, gap: runnerUp ? leaders[0].cum_ret - runnerUp.cum_ret : null };
}

export function bookStats(book, benchmark) {
  const series = book.series || [];
  const comparable = Number.isFinite(benchmark?.cum_ret) && Number.isFinite(book.cum_ret);
  const valid = series.length && series.every(p => Number.isFinite(p.cum_ret));
  // A book can lose money on day one. Include the initial dollar in its peak.
  const peak = valid ? series.reduce((p, r) => Math.max(p, 1 + r.cum_ret), 1) : null;
  return {
    cash: book.equity > 0 && Number.isFinite(book.cash) ? book.cash / book.equity : null,
    drawdown: peak && Number.isFinite(book.cum_ret) ? (1 + book.cum_ret) / peak - 1 : null,
    gap: comparable ? book.cum_ret - benchmark.cum_ret : null,
  };
}

export function defaultView(rows) {
  return rows.some(r => Number.isFinite(r.previous_weight)) ? "changed" : "active";
}

export function filterTargets(rows, view, ticker = "", book = "") {
  const term = ticker.trim().toUpperCase();
  return rows.filter(r => (!book || r.strategy === book)
    && String(r.symbol).toUpperCase().includes(term)
    && (view === "all" || (view === "active" && r.weight > 0)
      || (view === "changed" && Number.isFinite(r.previous_weight)
        && Number.isFinite(r.weight) && !close(r.weight, r.previous_weight))));
}

export function pageOf(rows, requested, size = 10) {
  const pages = Math.max(1, Math.ceil(rows.length / size));
  const page = Math.min(pages, Math.max(1, requested));
  return { page, pages, count: rows.length, rows: rows.slice((page - 1) * size, page * size) };
}

export function freshness(data, now) {
  const due = Date.parse(data.next_publication_due_at);
  const publication = data.stale_publication === true || (Number.isFinite(due) ? now >= due : null);
  const stamp = Date.parse(data.orders_refreshed_at);
  const refreshDay = Number.isFinite(stamp) && new Intl.DateTimeFormat("sv-SE", {
    timeZone: "America/New_York",
  }).format(stamp);
  const earlier = Boolean(refreshDay && data.as_of && refreshDay < data.as_of);
  const orders = earlier || data.orders_refreshed === false || publication === true
    || (data.orders_refreshed === true ? false : null);
  return { publication, orders };
}

export async function readSnapshot(search, request = fetch, signal) {
  const sample = new URLSearchParams(search).get("sample") === "1";
  const res = await request(sample ? "sample-data.json" : "data.json", { cache: "no-store", signal });
  if (!res.ok) throw new Error("Data unavailable");
  const data = await res.json();
  if (!Array.isArray(data?.strategies) || (!sample && data.sample)) throw new Error("Invalid ledger");
  return { sample, data };
}

import React, { useEffect, useMemo, useRef, useState } from "react";
import { Skyline } from "./Skyline";
import { History } from "./History";
import { byReturn, identicalBooks, leaderGap, percentagePoints, bookStats,
  readSnapshot, defaultView, filterTargets, pageOf, freshness } from "./metrics";
import { buildPlot, dayLabel, markerAt, replayLead, standingsAt, tradingDates } from "./race";
import { ReplayNotice, Timeline, usePlayhead, useReplay } from "./Replay";

// Keys stay fixed across rankings, holdings, targets and chart tooltips.
// Keep the neutral dash exclusive to the benchmark.
const MARKS = {
  tsmom_126: { color: "#6db1f5", path: "M-4 -4h8v8h-8Z" },
  rsi2_lt10_r200: { color: "#f67f34", path: "M0 -5 5 4H-5Z" },
  ml_logreg: { color: "#56f2c9", path: "M0 -5a5 5 0 1 0 0 10a5 5 0 1 0 0 -10" },
  xsmom_126_top5_keep10: { color: "#fbd176", path: "M-5 -4H5L0 5Z" },
  breadth_all_sma200_gt50: { color: "#f83e72", path: "M-5 -2H-2V-5H2V-2H5V2H2V5H-2V2H-5Z" },
  ens_2of3: { color: "#d090b6", path: "M-5 -2.5 0 -5 5 -2.5 5 2.5 0 5 -5 2.5Z" },
  ml_gbt: { color: "#9676ff", path: "M0 -6 6 0 0 6 -6 0Z" },
};
const STRATEGY_MARKS = Object.values(MARKS);
const REFERENCE = { color: "#e2e5f1", path: "M-7 -1.3h5v2.6h-5ZM1 -1.3H6v2.6H1Z" };

function markFor(name) {
  if (name === "buy_and_hold") return REFERENCE;
  if (Object.hasOwn(MARKS, name)) return MARKS[name];
  // Unknown books may collide, but still keep their mark across refreshes.
  let h = 0;
  for (const char of String(name)) h = (h * 31 + char.charCodeAt(0)) | 0;
  return STRATEGY_MARKS[Math.abs(h) % STRATEGY_MARKS.length];
}

const usd = (v, signed = false) => {
  if (v == null || !Number.isFinite(Number(v))) return "—";
  const sign = v > 0 && signed ? "+" : "";
  return (
    sign +
    Number(v).toLocaleString("en-US", {
      style: "currency",
      currency: "USD",
      maximumFractionDigits: 2,
    })
  );
};

// Takes a fraction (0.0123), renders a percentage ("+1.23%"). Anything that
// rounds to zero is snapped to exactly zero first: rebasing divides compounded
// returns, which leaves float residue that would otherwise render "-0.00%".
const pct = (v, signed = false) => {
  if (v == null || !Number.isFinite(Number(v))) return "—";
  let n = Number(v || 0) * 100;
  if (Math.abs(n) < 0.005) n = 0;
  return `${n > 0 && signed ? "+" : ""}${n.toFixed(2)}%`;
};

export function ChartReadout({ active, label, payload, books, metric }) {
  if (!active || !payload?.length) return null;
  const fmt = metric === "usd" ? usd : pct;
  return <div className="readout">
    <strong>{label}</strong>
    {books.map(({ name, display }) => {
      const value = payload.find(point => point.dataKey === name)?.value;
      return <div key={name}>
        <span><Dot name={name} />{display || name}</span>
        <b>{fmt(value, true)}</b>
      </div>;
    })}
  </div>;
}

function RaceGraph(props) {
  const cursor = usePlayhead(props.replay);
  return <>
    <RaceChart {...props} cursor={cursor} />
    <Timeline replay={props.replay} cursor={cursor} />
  </>;
}

function RaceChart({ books, metric, dates, highlighted, highlight, replay, cursor }) {
  const area = useRef(null);
  const clip = React.useId();
  const [width, setWidth] = useState(640);
  const [inspected, inspect] = useState(null);
  const plot = useMemo(() => buildPlot(books, dates, metric, width), [books, dates, metric, width]);
  const { height, left, right, x, y, lines } = plot;
  const { day, last, past } = replay;
  const index = Math.min(day, dates.indexOf(inspected));
  // Draw the dashed reference over coincident paths unless a reader picks a book.
  const foreground = highlighted || "buy_and_hold";
  const layers = [...lines].sort((a, b) => (a.name === foreground) - (b.name === foreground));
  const overlap = lines.length > 1 && lines.every(line => line.path === lines[0].path);
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => setWidth(Math.max(200, entry.contentRect.width)));
    observer.observe(area.current);
    return () => observer.disconnect();
  }, []);

  const clear = React.useCallback(() => {
    inspect(null);
    highlight(null);
  }, [highlight]);
  const showing = index >= 0;
  useEffect(() => {
    if (!showing) return;
    function dismiss(event) {
      if (!area.current?.contains(event.target)) clear();
    }
    document.addEventListener("pointerdown", dismiss, true);
    return () => document.removeEventListener("pointerdown", dismiss, true);
  }, [showing, clear]);

  function probe(event) {
    const box = event.currentTarget.getBoundingClientRect();
    const px = (event.clientX - box.left) * width / box.width;
    const py = (event.clientY - box.top) * (height + 50) / box.height - 12;
    const i = Math.max(0, Math.min(day, Math.round(last * (px - left) / (right - left))));
    // Touch capture can keep targeting the original point through an entire drag.
    const touch = event.pointerType === "touch";
    const target = touch ? document.elementFromPoint(event.clientX, event.clientY) : event.target;
    if (!event.currentTarget.contains(target)) return clear();
    // Prefer the path under the pointer between dates, then the nearest mark.
    const hit = target.closest("[data-series]");
    const distance = line => line.ys[i] == null ? Infinity : Math.abs(py - line.ys[i]);
    const nearest = lines.reduce((a, b) => distance(b) < distance(a) ? b : a);
    const name = hit?.dataset.series || (distance(nearest) < 12 ? nearest.name : null);
    if (touch && showing && !name && event.type === "pointerdown") return clear();
    inspect(dates[i]);
    highlight(name);
  }
  function navigate(event) {
    if (event.key === "Escape") return clear();
    const i = index < 0 ? day : index;
    const next = { ArrowLeft: i - 1, ArrowDown: i - 1, ArrowRight: i + 1, ArrowUp: i + 1, Home: 0, End: day };
    if (!Object.hasOwn(next, event.key)) return;
    event.preventDefault();
    highlight(null);
    inspect(dates[Math.max(0, Math.min(next[event.key], day))]);
  }

  return <div className="chart" ref={area}
    aria-label={metric === "ret" ? "Cumulative return" : "Cumulative profit and loss"}>
    {plot.empty ? <div className="empty">No values available for this metric.</div> : <>
      <svg viewBox={`0 -12 ${width} ${height + 50}`} tabIndex={0} role="slider"
        aria-label="Inspect trading day" aria-valuemin={1} aria-valuemax={day + 1}
        aria-valuenow={index < 0 ? day + 1 : index + 1} aria-valuetext={dates[index] || dates[day]}
        onFocus={e => { if (e.target.matches(":focus-visible")) inspect(dates[day]); }}
        onBlur={clear} onKeyDown={navigate} onPointerMove={probe} onPointerDown={probe}
        onPointerCancel={clear} onPointerLeave={e => { if (e.pointerType !== "touch") clear(); }}>
        {plot.ticks.map(tick => <g key={tick} transform={`translate(0 ${y(tick)})`}>
          <text x={left - 10} y={4} textAnchor="end">{plot.label(tick)}</text>
          <path d={`M${left} 0H${right}`} stroke={tick ? "var(--line)" : "#626d81"}
            strokeDasharray={tick ? "3 5" : undefined} />
        </g>)}
        {plot.labels.map(i => <text key={i} x={x(i)} y={height + 30}
          textAnchor={!i ? "start" : i === last ? "end" : "middle"}>{dayLabel(dates[i])}</text>)}
        {past && <>
          <clipPath id={clip}><rect y={-12} width={x(cursor)} height={height + 24} /></clipPath>
          <path stroke="var(--muted)" strokeDasharray="2 5" d={`M${x(cursor)} 0v${height}`} />
        </>}
        {layers.map(line => {
          const mark = markFor(line.name);
          const markers = line.markers.filter(i => i < day).map(i => ({ index: i, y: line.ys[i] }));
          const head = markerAt(line.ys, cursor);
          if (head) markers.push(head);
          return <g key={line.name} data-series={line.name}
            className={!highlighted ? "" : highlighted === line.name ? "picked" : "muted"}>
            <path className="trace" d={line.path} fill="none" stroke={mark.color}
              clipPath={past ? `url(#${clip})` : undefined}
              strokeWidth={dates.length > 80 ? 1.8 : 2.5} strokeLinejoin="round"
              strokeDasharray={line.name === "buy_and_hold" ? "7 5" : undefined} />
            {markers.map(point => <path key={dates[Math.floor(point.index)]} className="point" d={mark.path}
              fill={mark.color} stroke="var(--ink)" strokeWidth={3} paintOrder="stroke"
              style={{ transform: `translate(${x(point.index)}px, ${point.y}px)` }} />)}
          </g>;
        })}
        {index >= 0 && <path pointerEvents="none" stroke="var(--muted)" strokeDasharray="3 4" d={`M${x(index)} 0v${height}`} />}
      </svg>
      {overlap && <p>All {lines.length} books share one line.</p>}
      {index >= 0 && <div className="probe" role="status" style={index > last / 2 ? { left: 0 } : { right: 0 }}>
        <ChartReadout active label={dates[index]} metric={metric} books={books}
          payload={lines.map(line => ({ dataKey: line.name, value: line.values[index] }))} />
      </div>}
    </>}
  </div>;
}

// A strategy added to the lineup later starts at zero while its rivals keep
// P&L they earned before it existed, so the raw cum_pnl ranking is unfair to
// the newcomer. Measure every book from the latest date they all share:
// subtract each book's cum_pnl at that date and drop earlier points. Nothing
// is mutated in DynamoDB — the stored record keeps each book's true history
// since its own inception, and this only changes how the race is displayed.
function rebaseToCommonStart(raw) {
  const withSeries = raw.filter((b) => (b.series || []).length);
  if (withSeries.length < 2) return { books: raw, start: null, rebased: false };

  const start = withSeries.reduce(
    (latest, b) => (b.series[0].date > latest ? b.series[0].date : latest),
    withSeries[0].series[0].date,
  );

  // Dollars rebase by subtraction. Returns compound, so they rebase by
  // division — (1+r)/(1+r_start) - 1 — never by subtracting one percentage
  // from another, which would quietly overstate the gap on long runs.
  const books = raw.map((book) => {
    const series = book.series || [];
    const upToStart = series.filter((p) => p.date <= start);
    if (!upToStart.length) return book;
    const anchor = upToStart[upToStart.length - 1];
    const pnl = v => Number.isFinite(v) && Number.isFinite(anchor.cum_pnl) ? v - anchor.cum_pnl : null;
    const reret = r => Number.isFinite(r) && Number.isFinite(anchor.cum_ret) && anchor.cum_ret > -1
      ? (1 + r) / (1 + anchor.cum_ret) - 1 : null;
    return {
      ...book,
      cum_pnl: pnl(book.cum_pnl),
      cum_ret: reret(book.cum_ret),
      series: series
        .filter((p) => p.date >= start)
        .map((p) => ({
          ...p,
          cum_pnl: pnl(p.cum_pnl),
          cum_ret: reret(p.cum_ret),
        })),
    };
  });

  return {
    books,
    start,
    rebased: books.some((b, i) => b.cum_pnl !== raw[i].cum_pnl),
  };
}

const qty = (value) => Number.isFinite(value)
  ? value.toLocaleString("en-US", { maximumFractionDigits: 9 }) : "—";
const tone = (value) => value > 0 ? "pos" : value < 0 ? "neg" : "";
const label = (s) => s?.replaceAll("_", " ") || "Unavailable";
function timeET(stamp) {
  if (!Number.isFinite(Date.parse(stamp))) return "—";
  return new Date(stamp).toLocaleString("en-US", {
    timeZone: "America/New_York", month: "short", day: "numeric",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
  });
}

function useData() {
  const [state, setState] = useState({ loading: true });
  useEffect(() => {
    const controller = new AbortController();
    let timer;
    async function refresh() {
      try {
        const snapshot = await readSnapshot(window.location.search, fetch, controller.signal);
        if (!controller.signal.aborted) setState({ ...snapshot, fetched: Date.now() });
      } catch {
        if (!controller.signal.aborted) setState(s => ({ ...s, loading: false, error: true }));
      }
      if (!controller.signal.aborted) timer = setTimeout(refresh, 60000);
    }
    refresh();
    return () => { controller.abort(); clearTimeout(timer); };
  }, []);
  return state;
}

export function ChartMetric({ metric, onChange }) {
  function arrow(event) {
    if (!["ArrowLeft", "ArrowRight"].includes(event.key)) return;
    const left = event.key === "ArrowLeft";
    const next = left ? event.currentTarget.previousElementSibling : event.currentTarget.nextElementSibling;
    if (!next) return;
    event.preventDefault();
    next.focus();
    onChange(left ? "ret" : "usd");
  }
  return <div className="switch" role="group" aria-label="Chart metric">
    <button aria-pressed={metric === "ret"} onClick={() => onChange("ret")} onKeyDown={arrow}>Return %</button>
    <button aria-pressed={metric === "usd"} onClick={() => onChange("usd")} onKeyDown={arrow}>P&amp;L $</button>
  </div>;
}

function Dot({ name }) {
  const { color, path } = markFor(name);
  return <svg className="dot" viewBox="-7 -7 14 14" aria-hidden="true">
    <path fill={color} d={path} />
  </svg>;
}

function Opening({ books, firstClose, display, spot }) {
  const amount = b => firstClose ? b.costs : b.initial_budget;
  const values = books.map(amount).filter(Number.isFinite);
  const max = Math.max(0, ...values);
  return <div className="opening">
    {books.map(b => {
      const value = amount(b);
      const bar = Number.isFinite(value) && max > 0 ? Math.max(0, value / max) : null;
      return <div key={b.name} {...spot(b.name)}>
        <span><Dot name={b.name} />{display(b.name)}</span>
        <i aria-hidden="true">{bar !== null && <i style={{ width: bar * 100 + "%",
          "--mark": markFor(b.name).color }} className={b.name === "buy_and_hold" ? "dashed" : undefined} />}</i>
        <strong>{usd(value)}</strong>
      </div>;
    })}
    <p>The reporter adds one point per market day. The chart and replay open after two closes.</p>
  </div>;
}

// Capture offsets just before React moves the keyed rows. Open details and
// changing warning heights make measurements from a previous render unreliable.
class RankedList extends React.Component {
  board = React.createRef();

  getSnapshotBeforeUpdate(previous) {
    const { books } = this.props;
    if (previous.books.length === books.length &&
        books.every((b, i) => previous.books[i].name === b.name)) return null;
    const rows = this.board.current.querySelectorAll("details");
    const focus = this.board.current.contains(document.activeElement) ? document.activeElement : null;
    const origin = this.board.current.getBoundingClientRect().top;
    return { focus, offsets: new Map(Array.from(rows, row => [row, row.getBoundingClientRect().top - origin])) };
  }

  componentDidUpdate(previous, state, snapshot) {
    if (!snapshot) return;
    if (snapshot.focus?.isConnected) snapshot.focus.focus({ preventScroll: true });
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    for (const [row, top] of snapshot.offsets) {
      // If a scrub interrupts a slide, start at the row's visible position.
      const delta = top - row.offsetTop;
      for (const animation of row.getAnimations()) {
        if (animation.id === "rank") animation.cancel();
      }
      if (Math.abs(delta) >= 1 && row.isConnected) {
        row.animate([{ transform: `translateY(${delta}px)` }, { transform: "none" }],
          { id: "rank", duration: this.props.duration, easing: "cubic-bezier(.2,.7,.3,1)" });
      }
    }
  }

  render() {
    return <div ref={this.board} className="standings">{this.props.children}</div>;
  }
}

function Standings({ books, benchmark, display, twins, ranked, spot, replay }) {
  const active = books.filter(b => b !== benchmark && Number.isFinite(b.cum_ret));
  return <RankedList books={books} duration={replay.playing ? Math.min(320, replay.duration * .85) : 320}>
    <ReplayNotice replay={replay} />
    <div className="book-row labels">
      <h2>{ranked ? "Standings" : "Books"}</h2><span title="Cumulative return">Total</span><span>P&amp;L</span>
    </div>
    {books.map(b => {
      const { cash, drawdown, gap } = bookStats(b, benchmark);
      const positions = Object.entries(b.positions || {});
      const rank = active.findIndex(other => Math.abs(other.cum_ret - b.cum_ret) < 1e-10) + 1;
      return <details key={b.name} className="book" data-reference={b === benchmark} {...spot(b.name)}>
        <summary className="book-row">
          <span className="who">
            {ranked && <small>{b === benchmark ? null : Number.isFinite(b.cum_ret) ? rank : "—"}</small>}
            <span className="book-title"><Dot name={b.name} />{display(b.name)}</span>
          </span>
          <strong className={tone(b.cum_ret)}>{pct(b.cum_ret, true)}</strong>
          <span>{usd(b.cum_pnl, true)}</span>
          <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true">
            <path d="M3 6l5 5 5-5" fill="none" stroke="currentColor" strokeWidth="1.6" />
          </svg>
        </summary>
        <div className="expanded">
          <dl>
            <div><dt>Daily</dt><dd className={tone(b.day_ret)}>{pct(b.day_ret, true)}</dd></div>
            <div><dt>Cash</dt><dd>{pct(cash)}</dd></div>
            <div><dt>Drawdown</dt><dd>{pct(drawdown)}</dd></div>
            <div><dt>vs. benchmark</dt><dd>{percentagePoints(gap)}</dd></div>
          </dl>
          {replay.past ? <p>Daily return, balances, costs and holdings are available only at the latest close.</p> : <>
            <p>Equity {usd(b.equity)} · Cash {usd(b.cash)} · Invested {usd(b.capital)} · P&amp;L {usd(b.cum_pnl, true)} · Daily costs {usd(b.costs)}</p>
            {twins[b.name] && <p>Matching current holdings and published return history with {twins[b.name].map(display).join(", ")}.</p>}
            <h3>Simulated units</h3>
            {positions.length ? <div className="tiles">{positions.map(([symbol, amount]) =>
              <div key={symbol}><b>{symbol}</b> {qty(amount)}</div>)}</div>
              : <p>{b.positions ? "No open positions" : "Holdings unavailable"}</p>}
          </>}
        </div>
      </details>;
    })}
    {!books.length && <p>No simulated books available.</p>}
  </RankedList>;
}

function Comparison({ books, start, budget, display }) {
  const [metric, setMetric] = useState("ret");
  const [switching, setSwitching] = useState(false);
  const [pointer, highlight] = useState(null);
  const [focused, focus] = useState(null);
  const selected = pointer || focused;
  const highlighted = books.some(b => b.name === selected) ? selected : null;
  const spot = name => ({
    "data-highlighted": name === highlighted,
    onPointerEnter: () => highlight(name),
    onPointerLeave: () => highlight(null),
    onFocus: () => { highlight(null); focus(name); },
    onBlur: () => focus(null),
  });
  function switchMetric(next) {
    if (next === metric) return;
    setSwitching(true);
    setMetric(next);
  }
  useEffect(() => {
    if (!switching) return;
    const timer = setTimeout(() => setSwitching(false), 500);
    return () => clearTimeout(timer);
  }, [metric, switching]);
  const dates = useMemo(() => tradingDates(books), [books]);
  const ranked = dates.length > 1, firstClose = dates.length === 1;
  const replay = useReplay(dates);
  const selectedDate = replay.past ? replay.date : null;
  const standings = useMemo(() => standingsAt(books, selectedDate), [books, selectedDate]);
  const twins = useMemo(() => identicalBooks(standings), [standings]);
  const benchmark = standings.find(b => b.name === "buy_and_hold");
  const { leaders, gap } = replay.past ? replayLead(standings) : leaderGap(standings, twins);
  const runnerUp = standings.find(b => Number.isFinite(b.cum_ret) && !leaders.includes(b));
  function viewStandings(day) {
    replay.seek(day);
    const slider = replay.slider.current;
    slider.focus({ preventScroll: true });
    // In the single column layout the standings follow the timeline.
    // In two columns they start beside the top of the chart.
    const stacked = window.matchMedia("(max-width: 940px)").matches;
    slider.closest(stacked ? ".timeline" : "#comparison").scrollIntoView();
  }
  return <>
    <section className="panel" id="comparison" aria-label="Simulated books">
      <div className={switching ? "race switching" : "race"} data-playing={replay.playing}>
        <div className="graph">
          <div className="head">
            <h2>{ranked ? "Strategy race" : firstClose ? "Opening costs" : "Starting equity"}</h2>
            {ranked && <ChartMetric metric={metric} onChange={switchMetric} />}
          </div>
          <p>{usd(budget)} starting equity per book · <span className="since">Since {start || "—"}</span></p>
          {ranked ? <RaceGraph books={books} metric={metric} dates={dates} replay={replay}
            highlighted={highlighted} highlight={highlight} />
            : <Opening books={books} firstClose={firstClose} display={display} spot={spot} />}
        </div>
        <Standings books={standings} benchmark={benchmark} display={display} twins={twins}
          ranked={ranked} spot={spot} replay={replay} />
      </div>
      <div className="lead">
        {benchmark && <span><Dot name="buy_and_hold" />Buy &amp; hold · Reference only</span>}
        {gap != null && gap > 0 && <span>{replay.past && dayLabel(replay.date) + " · "}{leaders.map(b => display(b.name)).join(" & ")} ahead
          of {display(runnerUp.name)} by {percentagePoints(gap)}</span>}
      </div>
    </section>
    <History books={books} dates={dates} Mark={Dot} onView={viewStandings} />
  </>;
}

function Pager({ page, setPage, name }) {
  return <div className="pager">
    <span aria-live="polite">{page.count} {page.count === 1 ? name.slice(0, -1) : name} · Page {page.page} of {page.pages}</span>
    <button disabled={page.page === 1} onClick={() => setPage(page.page - 1)}>Previous</button>
    <button disabled={page.page === page.pages} onClick={() => setPage(page.page + 1)}>Next</button>
  </div>;
}

function Exposure({ data, display }) {
  const e = data.execution || {};
  const [query, setQuery] = useState("");
  const [index, setPage] = useState(1);
  const rows = (e.symbols || []).filter(r => r.symbol.includes(query.trim().toUpperCase()));
  const priority = { blocked: 1, deferred: 2, pending: 3, partially_filled: 3, unchanged: 8, filled: 7 };
  rows.sort((a, b) => (priority[a.status] || 4) - (priority[b.status] || 4));
  const page = pageOf(rows, index, 6);
  return <section className="panel" id="account">
    <div className="head">
      <div><h2>Combined paper account</h2>
        <p>Equity <strong>{usd(data.account?.equity)}</strong> · {label(e.status)} · {timeET(e.ts)} ET</p></div>
      <input type="search" aria-label="Search exposure" placeholder="Find a ticker" value={query}
        onChange={ev => { setQuery(ev.target.value); setPage(1); }} />
    </div>
    <p>Signed shares · Positive quantities are buys, negative quantities are sells. Expand a ticker to trace its allocation.</p>
    <div className="exposure-row labels"><span>Symbol</span><span>Held</span><span>Target</span>
      <span>Change</span><span>Filled</span><span>Residual</span><span>Status</span></div>
    {page.rows.map(r => <details className="exposure" key={r.symbol}>
      <summary className="exposure-row">
        <b>{r.symbol}</b><span data-label="Held">{qty(r.held_qty)}</span>
        <span data-label="Target">{qty(r.target_qty)}</span><span data-label="Change">{qty(r.proposed_qty)}</span>
        <span data-label="Filled">{qty(r.filled_qty)}</span><span data-label="Residual">{qty(r.residual_qty)}</span>
        <span className={"tag " + (r.status || "unknown")}>{label(r.status)}</span>
      </summary>
      <div className="expanded">
        <strong>{r.reason || "Reason unavailable"}</strong>
        <p>Input {timeET(data.input_at?.[r.symbol])} ET · Decision price {usd(r.decision_price)} · Buffered order {usd(r.buffered_usd)}
          {r.risk_reducing && " · Risk reduction"}</p>
        {r.lookup_attempts != null && <p>{r.lookup_attempts} lookups · {qty(r.age_seconds)} seconds since submission</p>}
        <h3>Active books · Target weight and planned shares</h3>
        <div className="tiles">{Object.entries(r.contributions || {}).map(([name, shares]) => {
          const target = (data.targets || []).find(t => t.symbol === r.symbol && t.strategy === name);
          return <div key={name}><span><Dot name={name} />{display(name)}</span>
            <b>{pct(target?.weight)} · {qty(shares)}</b></div>;
        })}</div>
      </div>
    </details>)}
    {!rows.length && <p className="empty">{query ? "No matching exposure" : e.reason || "Exposure unavailable"}</p>}
    {!!rows.length && <Pager page={page} setPage={setPage} name="symbols" />}
  </section>;
}

function Orders({ trades, refreshed }) {
  const [index, setPage] = useState(1);
  const page = pageOf(trades || [], index);
  return <section className="panel" id="orders">
    <h2>Broker orders</h2><p>Order refresh {timeET(refreshed)} ET · Combined paper account</p>
    <div className="scroll" tabIndex={0} role="region" aria-label="Paper order history">
      <table><thead><tr><th>Symbol</th><th>Side</th><th>Status</th><th>Filled / ordered</th>
        <th>Average fill</th><th>Decision price</th><th>Submitted ET</th></tr></thead>
        <tbody>{page.rows.map((t, i) => <tr key={i}><td data-label="Symbol">{t.symbol}</td><td data-label="Side">{t.side}</td>
          <td data-label="Status">{label(t.status)}</td>
          <td data-label="Filled / ordered">{qty(t.filled_qty)} / {qty(t.qty)}</td>
          <td data-label="Average fill">{usd(t.price)}</td>
          <td data-label="Decision price">{usd(t.decision_price)}</td>
          <td data-label="Submitted ET">{timeET(t.ts)}</td></tr>)}</tbody>
      </table>
    </div>
    {!page.count && <p className="empty">{trades ? "No broker orders recorded" : "Order history unavailable"}</p>}
    {page.pages > 1 && <Pager page={page} setPage={setPage} name="orders" />}
  </section>;
}

function Targets({ data, books, display }) {
  const rows = data.targets || [];
  const [view, setView] = useState(defaultView(rows));
  const [query, setQuery] = useState("");
  const [book, setBook] = useState("");
  const [index, setPage] = useState(1);
  const apply = setter => ev => { setter(ev.target.value); setPage(1); };
  const page = pageOf(filterTargets(rows, view, query, book), index);
  return <section className="panel" id="targets">
    <div className="head"><div><h2>{view[0].toUpperCase() + view.slice(1)} targets</h2>
      <p>Decision weights · {data.prior_target_date ? "Compared with " + data.prior_target_date : "Prior weights unavailable"}</p></div>
      <div className="filters">
        <input type="search" aria-label="Search targets" placeholder="Find a ticker" value={query} onChange={apply(setQuery)} />
        <select aria-label="Filter by book" value={book} onChange={apply(setBook)}>
          <option value="">All books</option>
          {books.map(b => <option key={b.name} value={b.name}>{display(b.name)}</option>)}
        </select>
        <select aria-label="Target view" value={view} onChange={apply(setView)}>
          {defaultView(rows) === "changed" && <option value="changed">Changed</option>}
          <option value="active">Active</option>
          <option value="all">All targets</option>
        </select>
      </div>
    </div>
    <div className="scroll" tabIndex={0} role="region" aria-label="Decision weights">
      <table><thead><tr><th>Symbol</th><th>Book</th><th>Weight</th><th>Previous</th><th>Signal price</th></tr></thead>
        <tbody>{page.rows.map(t => <tr key={t.strategy + t.symbol}>
          <td data-label="Symbol">{t.symbol}</td><td data-label="Book"><Dot name={t.strategy} />{display(t.strategy)}</td>
          <td data-label="Weight">{pct(t.weight)}</td>
          <td data-label="Previous">{pct(t.previous_weight)}</td>
          <td data-label="Signal price">{usd(t.price)}</td>
        </tr>)}</tbody>
      </table>
    </div>
    {!page.count && <p className="empty">{data.no_trade ? "No decision for this session" : "No matching targets"}</p>}
    <Pager page={page} setPage={setPage} name="targets" />
  </section>;
}

function NoticeGroup({ title, items, warning = false }) {
  if (!items.length) return null;
  return <section className={warning ? "notice warning" : "notice"} aria-label={title}>
    <h2><span aria-hidden="true">{warning ? "!" : "i"}</span>{title}</h2>
    <ul>{items.map(item => <li key={item}>{item}</li>)}</ul>
  </section>;
}

function Notices({ data, sample, error }) {
  const e = data.execution || {};
  const stale = freshness(data, sample ? Date.parse(data.generated_at) : Date.now());
  const rejected = (e.symbols || []).filter(row => row.status === "rejected").map(row => row.symbol);
  const warnings = [
    error && "Refresh failed · Showing the last available snapshot",
    stale.publication && "Publication overdue",
    stale.orders && "Order refresh stale",
    stale.publication == null && "Publication deadline unavailable",
    stale.orders == null && "Order freshness unavailable",
    data.missing_batch && "Missing signal batch",
    data.no_trade && "No trade · Prior holdings revalued",
    data.missing_sessions?.length > 0 && "Missed decisions · " + data.missing_sessions.join(", "),
    data.missing_inputs?.length > 0 && "Missing inputs · " + data.missing_inputs.join(", "),
    data.held_from && "Weights and signal prices carried from " + data.held_from +
      (data.held_decision_at ? " · Original decision " + timeET(data.held_decision_at) + " ET" : ""),
    !data.held_from && data.prior_close_symbols?.length > 0 &&
      "Using prior close for " + data.prior_close_symbols.length + " symbols",
    Object.keys(data.dropped_history_dates || {}).length > 0 &&
      "Omitted sessions can change signals for other stocks, including RSI and ML rankings",
    ...Object.entries(data.dropped_history_dates || {}).map(([day, symbols]) =>
      "Signal history omitted " + day + " for all books · Missing bars for " + symbols.join(", ")),
    data.late_symbols?.length > 0 && "Late bars · " + data.late_symbols.join(", "),
    e.status === "unavailable" && "Execution record unavailable",
    e.status === "skipped" && "Execution skipped · " + (e.reason || "Reason unavailable"),
    e.latest_attempt?.status === "skipped" && "Later attempt skipped · " + (e.latest_attempt.reason || "Reason unavailable"),
    rejected.length > 0 && "Rejected orders · " + rejected.join(", "),
    e.blocked_exits === null && "Blocked exit status unavailable",
    e.blocked_exits?.length > 0 && "Blocked exits · " + e.blocked_exits.join(", "),
    e.unresolved_submissions > 0 && "Unconfirmed submissions · " + e.unresolved_submissions,
  ].filter(Boolean);
  const notes = [
    e.dry_run && "Dry run · No submissions",
    e.latest_attempt?.status === "preview" && "Later dry run · Showing the paper attempt",
    ...Object.entries(data.verified_closes || {}).map(([day, symbols]) =>
      "Verified valuation close · " + day + " · " + symbols.join(", ")),
  ].filter(Boolean);
  return <div role="status">
    <NoticeGroup title="Needs attention" items={warnings} warning />
    <NoticeGroup title="Notes" items={notes} />
  </div>;
}

const SECTIONS = [
  ["comparison", "Comparison"], ["record", "History"], ["account", "Exposure"], ["orders", "Orders"], ["targets", "Targets"],
];

function Wordmark() {
  return <a className="wordmark" href="#top">
    <svg width="36" height="32" viewBox="0 0 36 32" fill="currentColor" aria-hidden="true">
      <path d="M1 17a17 17 0 0 1 34 0zM0 19h36v3H0zm4 5h28v2.5H4zm5 5h18v2H9z" />
    </svg>Paper Ledger
  </a>;
}

function Navigation() {
  const [active, setActive] = useState("comparison");
  useEffect(() => {
    const header = document.querySelector(".mast");
    const snapshot = document.querySelector(".snapshot");
    const root = document.documentElement;
    let frame, lastProgress;
    function update() {
      frame = null;
      const headerBottom = Math.max(0, header.getBoundingClientRect().bottom);
      const progress = Math.min(1, Math.max(0, window.scrollY / snapshot.offsetHeight));
      const current = SECTIONS.findLast(([id]) => document.getElementById(id).getBoundingClientRect().top <= headerBottom + 24);
      const bottom = window.scrollY > 0 && window.scrollY + window.innerHeight >= root.scrollHeight - 2;
      header.classList.toggle("scrolled", window.scrollY > 12);
      if (progress !== lastProgress) {
        snapshot.style.setProperty("--progress", progress);
        lastProgress = progress;
      }
      // Several anchors can share the final scroll position on a tall screen.
      // Honor the requested section while its heading is still in view.
      const anchor = bottom && SECTIONS.find(([id]) => window.location.hash === "#" + id);
      const anchored = anchor && document.getElementById(anchor[0]).getBoundingClientRect().top >= headerBottom;
      setActive(anchored ? anchor[0] : bottom ? "targets" : current?.[0] || "comparison");
    }
    function schedule() {
      frame ??= requestAnimationFrame(update);
    }
    // Disclosures, filters and refreshes can move a section without scrolling.
    const observer = new ResizeObserver(schedule);
    observer.observe(document.querySelector("main"));
    observer.observe(snapshot);
    window.addEventListener("scroll", schedule, { passive: true });
    window.addEventListener("hashchange", schedule);
    window.addEventListener("resize", schedule);
    update();
    return () => {
      observer.disconnect();
      window.removeEventListener("scroll", schedule);
      window.removeEventListener("hashchange", schedule);
      window.removeEventListener("resize", schedule);
      cancelAnimationFrame(frame);
    };
  }, []);
  return <nav aria-label="Ledger sections">
    {SECTIONS.map(([id, title]) => <a key={id} href={"#" + id}
      aria-current={id === active ? "location" : undefined}>{title}</a>)}
  </nav>;
}

function Masthead({ sample, ready }) {
  return <header className={ready ? "mast over-sky" : "mast"}>
    <div className="wrap">
      <h1><Wordmark /></h1>
      {ready && <Navigation />}
      <span className="badge">
        <svg width="17" height="17" viewBox="0 0 24 24" stroke="currentColor" strokeWidth="1.6" fill="none" aria-hidden="true">
          <path d="m12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5" />
        </svg>{sample ? "Sample data" : "Paper trading"}
      </span>
    </div>
  </header>;
}

// Use the publication timestamp even after a successful re-fetch of old data.
function publicationAge(stamp) {
  const minutes = Math.floor((Date.now() - Date.parse(stamp)) / 60000);
  if (!Number.isFinite(minutes) || minutes < 0) return null;
  if (!minutes) return "less than a minute ago";
  const [count, unit] = minutes >= 1440 ? [Math.floor(minutes / 1440), "day"]
    : minutes >= 60 ? [Math.floor(minutes / 60), "hour"] : [minutes, "minute"];
  return count + " " + unit + (count === 1 ? "" : "s") + " ago";
}

function benchmarkComparison(leader, reference) {
  const { gap } = bookStats(leader, reference);
  if (gap == null) return "— vs.";
  if (Math.abs(gap) < 1e-10) return "Tied with";
  const margin = Math.abs(gap) < .00005 ? "<0.01 pp" : percentagePoints(Math.abs(gap));
  return margin + (gap > 0 ? " ahead of" : " behind");
}

function Snapshot({ books, data }) {
  const days = tradingDates(books).length;
  const date = data.as_of && new Date(data.as_of + "T12:00:00Z");
  const stamp = date && Number.isFinite(date.getTime())
    ? date.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" }) : "—";
  const age = publicationAge(data.generated_at);
  const published = timeET(data.generated_at);

  // Books already use the table's return ordering and legacy comparison period.
  const reference = books.find(b => b.name === "buy_and_hold");
  const ranked = books.filter(b => b !== reference && Number.isFinite(b.cum_ret));
  const leader = days >= 2 ? ranked[0] : null;
  const waiting = !days && !data.as_of;
  let title = "No ranking";
  let detail = "Strategy returns are unavailable.";
  if (waiting) {
    title = "Awaiting first close";
    detail = "The first results appear after market close.";
  } else if (days === 1) {
    title = "First close";
    detail = "The chart starts after the next close.";
  } else if (leader) {
    const tied = ranked.filter(b => Math.abs(b.cum_ret - leader.cum_ret) < 1e-10);
    title = tied.length > 2 ? tied.length + " strategies tied" : tied.map(b => b.display || b.name).join(" & ");
    detail = <><b>{tied.length > 1 ? "Co-leaders" : "Leader"}</b> · {benchmarkComparison(leader, reference)}
      {" "}buy &amp; hold ({pct(reference?.cum_ret, true)})</>;
  }

  return <section className="snapshot" aria-label="Daily summary">
    <Skyline />
    <div className="wrap"><div className="intro">
      <div className="stamp"><b>Paper trading</b>{waiting ? "Pre-launch" : "Day " + (days || "—") + " / " + stamp}</div>
      <h2 className={title.length > 12 ? "long" : undefined}>
        {title}{leader && <strong>{pct(leader.cum_ret, true)}</strong>}
      </h2>
      <div className="comparison-note">{detail}</div>
      <div className="dates">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
          <circle cx="12" cy="12" r="9" /><path d="M12 6v6l4 2" />
        </svg>
        Published {age && age + " · "}{published === "—" ? "—" : published + " ET"}
      </div>
    </div></div>
  </section>;
}

export function Ledger({ data, sample = false, error = false, fetched }) {
  const legacy = !(data.schema_version >= 2);
  const raw = data.strategies || [];
  const common = legacy ? rebaseToCommonStart(raw) : { books: raw, start: data.start_date };
  const books = byReturn(common.books);
  const display = name => books.find(b => b.name === name)?.display || name || "Unknown";
  const experiment = legacy ? "Legacy comparison" : data.experiment_id || "—";
  const published = timeET(data.generated_at);
  const received = timeET(fetched ? new Date(fetched).toISOString() : null);
  return <div id="top">
    <Masthead ready sample={sample} />
    <main>
      <Snapshot books={books} data={data} />
      <div className="wrap">
        <Notices data={data} sample={sample} error={error} />
        <Comparison key={experiment} books={books} display={display} start={common.start} budget={data.book_budget} />
        <div className="timing">{[["Latest input", data.latest_input_at], ["Cutoff", data.cutoff],
          [data.held_from ? "Hold recorded" : "Decision", data.decision_at], ["Earliest fill", data.earliest_fill]].map(([title, time]) =>
          <div key={title}><span>{title} · ET</span><strong>{timeET(time)}</strong></div>)}</div>
        <Exposure key={"exposure" + data.as_of} data={data} display={display} />
        <Orders trades={data.trades} refreshed={data.orders_refreshed_at} />
        <Targets key={"targets" + data.as_of} data={data} books={books} display={display} />
      </div>
    </main>
    <footer className="wrap">
      <Wordmark />
      <p className="metadata">{experiment} · Snapshot {data.as_of || "—"}<br />
        Published {published} ET<br />Fetched {received} ET
        {sample && <><br />Fictional prices, allocations and fills</>}</p>
      <p>Simulated books use fractional units, adjusted closes and modeled costs. Seven active books contribute to one paper account.
        Buy &amp; hold is a reference only. Broker orders use fractional shares where permitted. A dash indicates unavailable data.</p>
    </footer>
  </div>;
}

export default function App() {
  const state = useData();
  return state.data ? <Ledger {...state} /> : <div id="top">
    <Masthead />
    <main className="wrap">
      <p role="status">{state.loading ? "Loading snapshot…" : "Refresh failed. No snapshot available. Retrying in one minute."}</p>
    </main>
  </div>;
}

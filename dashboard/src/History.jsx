import React, { useEffect, useMemo, useRef, useState } from "react";
import { benchmarkHistory, dayLabel, signedGap } from "./race";

function useCloseWindow(dates) {
  const grid = useRef(null);
  const [capacity, setCapacity] = useState(20);
  const [selection, setSelection] = useState(null);
  const focusDay = useRef(false);
  const last = dates.length - 1;
  const index = dates.indexOf(selection?.date);
  const day = index < 0 ? last : index;
  const count = Math.min(capacity, dates.length);
  // Keep the selected close visible through a resize or a new publication.
  // Fill the last page even if there's just one new day.
  const origin = index < 0 ? last : dates.indexOf(selection.start);
  const start = Math.max(0, day - count + 1, Math.min(origin, day, dates.length - count));
  const end = start + count;

  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => {
      const width = entry.contentRect.width;
      // Reserve room for strategy names and signed gaps before sizing day buttons.
      const slots = width < 570 ? (width - 180) / 27 : (width - 290) / 34;
      setCapacity(Math.min(20, Math.max(2, Math.floor(slots))));
    });
    observer.observe(grid.current);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    if (index < 0) setSelection(null);
    if (focusDay.current || grid.current.contains(document.activeElement)) {
      // Only keyboard navigation should scroll. A publication may move
      // focus to the newest close while the reader is down at Orders.
      grid.current.querySelector('[aria-pressed="true"]').focus({ preventScroll: !focusDay.current });
      focusDay.current = false;
    }
  }, [index, dates[day]]);

  function pick(i, from = start) {
    if (i < 0 || i > last || i === day) return;
    setSelection(i === last ? null : { date: dates[i], start: dates[Math.max(0, from)] });
  }
  function navigate(event) {
    const keys = { ArrowLeft: day - 1, ArrowRight: day + 1, Home: 0, End: last };
    if (!Object.hasOwn(keys, event.key)) return;
    event.preventDefault();
    const next = keys[event.key];
    if (next < 0 || next > last || next === day) return;
    focusDay.current = true;
    pick(next);
  }
  return { grid, day, start, end, count, pick, navigate };
}

function WindowGrid({ rows, dates, Mark, onView }) {
  const { grid, day, start, end, count, pick, navigate } = useCloseWindow(dates);
  const current = rows.map(row => row.gaps[day]);
  const known = current.filter(Number.isFinite).length;
  const ahead = current.filter(gap => gap > 0).length;
  const selected = dayLabel(dates[day], true);

  // Clicking a button doesn't focus it in every browser. Keep hover from
  // changing the selection on the way out of the grid to View standings.
  const pinned = useRef(false);
  function preview(event, i) {
    if (!pinned.current && event.pointerType === "mouse" && !event.buttons && (event.movementX || event.movementY)
        && !grid.current.contains(document.activeElement)) pick(i);
  }

  function page(earlier) {
    return <button aria-label={earlier ? "Earlier closes" : "Later closes"}
      aria-disabled={earlier ? start === 0 : end === dates.length}
      onClick={() => earlier ? pick(start - 1, start - count) : pick(end, end)}>
      <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
        <path d={earlier ? "M10 3 5 8l5 5" : "M6 3l5 5-5 5"} fill="none" stroke="currentColor" strokeWidth="1.6" />
      </svg>
    </button>;
  }

  return <div className={dates.length <= 8 ? "short-history" : undefined}>
    <div className="head">
      <div>
        <h2 id="history-title">Against buy &amp; hold</h2>
        <p>Lit windows show when a strategy’s cumulative return beat buy &amp; hold. Select a day to see the gaps.</p>
      </div>
      <div className="history-pages">
        {page(true)}<time dateTime={dates[day]}>{selected}</time>{page(false)}
      </div>
    </div>
    <div className="windows" role="group" ref={grid} aria-label="Trading days" onKeyDown={navigate}
      onPointerLeave={() => { pinned.current = false; }}
      style={{ "--days": count, "--books": rows.length, "--column": day - start }}>
      <div className="window-names" id="window-results">
        <span>Strategy</span>
        {rows.map(({ book }, i) => <div key={book.name}>
          <Mark name={book.name} /><span>{book.display || book.name}</span>
          <span className="visually-hidden"> {signedGap(current[i])}</span>
        </div>)}
      </div>
      {dates.slice(start, end).map((date, offset) => {
        const i = start + offset;
        return <button key={date} className="window-day" aria-label={dayLabel(date, true)}
          aria-pressed={day === i} aria-describedby={day === i ? "window-results" : undefined}
          tabIndex={day === i ? 0 : -1} onPointerMove={e => preview(e, i)}
          onClick={() => { pinned.current = true; pick(i); }}>
          <time dateTime={date}>{Number(date.slice(-2)) || "—"}</time>
          {rows.map(({ book, gaps }, row) => {
            const gap = gaps[i];
            return <span key={book.name} className={gap == null ? "unknown" : gap > 0 ? "lit" : "unlit"}
              style={gap > 0 ? { "--delay": (offset + row) / (count + rows.length) } : undefined}>
              {gap == null ? "—" : gap === 0 ? "=" : null}
            </span>;
          })}
        </button>;
      })}
      <div className="window-gaps" aria-hidden="true">
        <span>Gap</span>
        {rows.map(({ book, gaps }) => <div key={book.name}>{signedGap(gaps[day])}</div>)}
      </div>
    </div>
    <div className="head history-foot">
      <span role="status">{known ? `${ahead} of ${known} ahead` : "No comparable returns"} · {dayLabel(dates[day])}</span>
      <button aria-label={"View standings for " + selected} onClick={() => onView(day)}>
        View standings
        <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
          <path d="M8 14V2M2 8l6-6 6 6" fill="none" stroke="currentColor" strokeWidth="1.6" />
        </svg>
      </button>
    </div>
  </div>;
}

export function History({ books, dates, Mark, onView }) {
  const rows = useMemo(() => benchmarkHistory(books, dates), [books, dates]);
  return <section id="record" aria-labelledby="history-title">
    {dates.length > 1 && rows.length ? <WindowGrid rows={rows} dates={dates} Mark={Mark} onView={onView} /> : <>
      <h2 id="history-title">Close history</h2>
      <p>{dates.length < 2 ? "Benchmark comparisons appear after two closes." : "No strategies to compare."}</p>
    </>}
  </section>;
}

import React, { useEffect, useRef, useState } from "react";
import { dayLabel } from "./race";

const fullDate = new Intl.DateTimeFormat("en-US", {
  month: "short", day: "numeric", year: "numeric", timeZone: "UTC",
});

export function useReplay(dates) {
  const slider = useRef(null);
  // Anchor a historical selection to its date across refreshes. A null
  // selection follows the latest publication as the history grows.
  const [selected, select] = useState(null);
  const last = dates.length - 1;
  const index = dates.indexOf(selected);
  const day = index < 0 ? last : index;
  const past = day < last;
  useEffect(() => {
    if (!past) select(null);
  }, [past]);

  function seek(i) {
    if (i >= 0 && i <= last) select(i === last ? null : dates[i]);
  }
  const date = dates[day];
  const label = Number.isFinite(Date.parse(date)) ? fullDate.format(Date.parse(date)) : "—";
  return { slider, day, last, past, date, label, seek };
}

export function Timeline({ replay }) {
  const { slider, day, last, date, label, seek } = replay;
  function step(delta) {
    const previous = delta < 0;
    return <button aria-label={previous ? "Previous trading day" : "Next trading day"}
      aria-disabled={previous ? day === 0 : day === last} onClick={() => seek(day + delta)}>
      <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
        <path d={previous ? "M10 3 5 8l5 5" : "M6 3l5 5-5 5"} fill="none" stroke="currentColor" strokeWidth="1.6" />
      </svg>
    </button>;
  }
  return <div className="timeline" role="group" aria-label="Strategy race replay">
    <div className="track" style={{ "--played": day / last * 100 + "%" }}>
      <input ref={slider} type="range" min={0} max={last} value={day}
        aria-label="Replay day" aria-valuetext={label} onChange={e => seek(e.target.valueAsNumber)} />
    </div>
    {step(-1)}<time dateTime={date}>{dayLabel(date)}</time>{step(1)}
  </div>;
}

export function ReplayNotice({ replay }) {
  if (!replay.past) return null;
  return <div className="replay-note">
    <span>Replay · {replay.label}</span>
    <button onClick={() => {
      replay.seek(replay.last);
      replay.slider.current.focus({ preventScroll: true });
    }}>Latest close <span aria-hidden="true">↗</span></button>
  </div>;
}

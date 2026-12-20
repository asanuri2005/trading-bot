import React, { useEffect, useRef, useState } from "react";
import { dayLabel, replayProgress } from "./race";

export function useReplay(dates) {
  const slider = useRef(null);
  // Anchor a historical selection to its date across refreshes. A null
  // selection follows the latest publication as the history grows.
  const [selected, select] = useState(null);
  const [running, run] = useState(false);
  const last = dates.length - 1;
  const index = dates.indexOf(selected);
  const day = index < 0 ? last : index;
  const past = day < last;
  useEffect(() => {
    if (!past) {
      select(null);
      run(false);
    }
  }, [past]);

  function seek(i) {
    if (i < 0 || i > last) return;
    run(false);
    select(i === last ? null : dates[i]);
  }
  const playing = running && past;
  function toggle(cursor) {
    // Pause on an actual close so the markers agree with the table.
    if (playing) return seek(Math.round(cursor));
    if (!past) select(dates[0]);
    run(true);
  }
  const date = dates[day];
  const label = dayLabel(date, true);
  const duration = Math.min(615, Math.max(150, 15500 / dates.length));
  return { slider, day, last, past, date, label, seek, playing, toggle, duration,
    select, next: dates[day + 1] };
}

// Keep animation frames local to the graph. Publish just one state change
// to the standings per close, even if the tab was hidden for a while.
export function usePlayhead({ playing, day, date, next, select, duration }) {
  const [frame, setFrame] = useState(null);
  const clock = useRef(null);
  useEffect(() => {
    if (!playing) {
      clock.current = null;
      setFrame(null);
      return;
    }
    const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
    // A refresh can change the pace as dates are appended. Complete the
    // current interval at its original pace before adopting the new one.
    if (clock.current?.date !== date) clock.current = { date, duration, elapsed: 0 };
    const interval = clock.current;
    let id, before = performance.now();
    function tick(now) {
      interval.elapsed += Math.min(64, Math.max(0, now - before));
      before = now;
      const progress = replayProgress(interval.elapsed, interval.duration, motion.matches);
      if (progress >= 1) {
        select(next);
        return;
      }
      if (progress) setFrame({ date, progress });
      else if (motion.matches) setFrame(null);
      id = requestAnimationFrame(tick);
    }
    id = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(id);
  }, [playing, date, next, select, duration]);
  return playing && frame?.date === date ? day + frame.progress : day;
}

export function Timeline({ replay, cursor }) {
  const { slider, day, last, date, label, seek, past, playing, toggle } = replay;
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
    <button className="play" onClick={() => toggle(cursor)}>
      <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
        <path fill="currentColor" d={playing ? "M3 2h4v12H3zM9 2h4v12H9z" : "M3 1l12 7-12 7Z"} />
      </svg>
      {playing ? "Pause" : past ? "Resume" : "Replay"}
    </button>
    <div className="track" style={{ "--played": cursor / last * 100 + "%" }}>
      <input ref={slider} type="range" min={0} max={last} value={day}
        onPointerDown={() => seek(day)}
        aria-label="Replay day" aria-valuetext={label} onChange={e => seek(e.target.valueAsNumber)} />
    </div>
    {step(-1)}<time dateTime={date}>{dayLabel(date)}</time>{step(1)}
  </div>;
}

export function ReplayNotice({ replay }) {
  const { slider } = replay;
  const button = useRef(null);
  // React detaches this ref before removing the button. Only restore focus
  // if the reader is still on Latest close when playback finishes.
  const trackButton = React.useCallback(node => {
    if (!node && button.current === document.activeElement) {
      slider.current?.focus({ preventScroll: true });
    }
    button.current = node;
  }, [slider]);
  if (!replay.past) return null;
  return <div className="replay-note">
    <span>Replay · {replay.label}</span>
    <button ref={trackButton} onClick={() => {
      replay.seek(replay.last);
      replay.slider.current.focus({ preventScroll: true });
    }}>Latest close <span aria-hidden="true">↗</span></button>
  </div>;
}

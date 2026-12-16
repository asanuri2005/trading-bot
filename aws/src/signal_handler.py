"""Immutable signal batch at the calendar close minus twenty minutes.

Use one aligned universe. When even a single print is missing after a
bounded lookup, all strategies fall back to the last common completed bar.
If that bar is no newer than the last decision, every book keeps its weights.
"""
import datetime as dt
import json

import pandas as pd

from shared import experiment as exp, portfolio, runtime

MIN_BARS = 210  # the 200-day trend filters, plus a buffer
# Seed the first RSI decision from history. Later decisions use the saved state.
HISTORY_SESSIONS = 260
MAX_DROPPED_DATES = 5  # at most one trading week across the common signal history
HISTORY_DAYS = 640  # covers the 320-bar daily request, including exchange holidays
PRINT_AGE = dt.timedelta(minutes=15)


def lambda_handler(event, context):
    date = exp.today()
    alpaca, table = runtime.get_alpaca(), runtime.get_table()
    window_start = (dt.date.fromisoformat(date) - dt.timedelta(days=HISTORY_DAYS)).isoformat()
    calendar = {s["date"]: exp.session(s) for s in alpaca.calendar(window_start, date)}
    if date not in calendar:
        return {"skipped": "not a trading session"}
    session = calendar[date]
    if not session.deciding(exp.now()):
        return {"skipped": "outside decision window"}
    existing = exp.get(table, "RUN", date)
    if existing:
        if existing.get("no_trade"):
            return {"skipped": "no-trade session already recorded"}
        return {"run_id": existing["run_id"], "reused": True, "targets": existing["targets"]}

    earlier = sorted(s for s in calendar if s < date)
    if len(earlier) < MIN_BARS:
        raise ValueError("incomplete session calendar")
    previous_date, fallback_date = earlier[-1], earlier[-2]

    symbols = sorted(set(runtime.get_watchlist()))
    if not symbols:
        raise ValueError("empty watchlist")
    todays, input_at = _prices_today(alpaca, symbols, session)
    missing = sorted(set(symbols) - todays.keys())
    frames, late = {}, []
    for symbol in symbols:
        frame, through = _frame(alpaca.daily_bars(symbol), symbol, previous_date)
        if through != previous_date:
            if through != fallback_date:
                raise ValueError(f"{symbol}: incomplete history for {previous_date}; "
                                 "no batch published")
            late.append(symbol)
        frames[symbol] = frame

    fallback = bool(missing or late)
    through = fallback_date if late else previous_date
    frames, dropped = _align_history(frames, earlier, through)
    if fallback:
        input_at = {symbol: calendar[through].close.isoformat() for symbol in symbols}
    else:
        for symbol, frame in frames.items():
            today = pd.DataFrame({"close": [todays[symbol]]}, index=pd.to_datetime([date]))
            frames[symbol] = pd.concat([frame, today])

    lineup = runtime.get_lineup()
    budget = float(runtime.env("BOOK_BUDGET_USD", "12000"))
    cost_bps = float(runtime.env("COST_BPS", "5"))
    if not portfolio.positive(budget) or not 0 <= cost_bps < 10000:
        raise ValueError("invalid budget or cost")

    # The settings that define the experiment, frozen on its first run.
    # Changing any of them needs a new EXPERIMENT_ID so results stay comparable.
    # model_hash fingerprints every model the lineup loaded, so swapping or
    # retraining one also demands a new experiment.
    models = {s.name: s.meta for s in lineup if hasattr(s, "meta")}
    config = dict(universe=symbols, budget=budget, cost_bps=cost_bps,
                  strategies=[s.name for s in lineup],
                  model_hash=exp.digest(models), accounting_version=4,
                  timing="calendar_close_minus_20_aligned_v7",
                  history_sessions=HISTORY_SESSIONS, min_history_sessions=MIN_BARS,
                  max_dropped_history_dates=MAX_DROPPED_DATES)
    if exp.put_once(table, "CONFIG", "settings", config) != config:
        raise ValueError("Experiment settings changed. Use a new EXPERIMENT_ID.")

    # A missed decision has no books and cannot supersede a saved vote.
    prior = exp.previous(table, "RUN", date, required="books")
    # A late bar may move the common endpoint behind the last decision. Every
    # book then keeps its saved weights: older prices cannot revise newer ones.
    latest_input_at = max(input_at.values())
    hold = bool(prior and fallback) and (
        dt.datetime.fromisoformat(latest_input_at) <= dt.datetime.fromisoformat(prior["latest_input_at"]))
    if hold:
        books, targets = prior["books"], prior["targets"]
    else:
        books, targets = _decide(lineup, frames, prior)

    decided = exp.now()
    if not session.deciding(decided):
        return {"skipped": "decision completed too late"}
    payload = dict(date=date, signal_date=through, dropped_history_dates=dropped,
                   signal_timing="prior_close" if fallback else "near_close",
                   config=config, books=books, targets=targets, ts=decided.isoformat(),
                   cutoff=session.cutoff.isoformat(), earliest_fill=session.execution.isoformat(),
                   latest_input_at=latest_input_at, input_at=input_at,
                   missing_inputs=missing)
    if late:
        payload["late_symbols"] = late
    if fallback:
        payload["prior_close_symbols"] = symbols
    if hold:
        # Keep the rejected fallback endpoint for audit, separate from the
        # inputs that actually produced the saved targets, even across holds.
        payload.update(signal_timing="held", fallback_input_at=latest_input_at,
                       held_from=prior.get("held_from", prior["date"]),
                       held_decision_at=prior.get("held_decision_at", prior["ts"]),
                       input_at=prior["input_at"], latest_input_at=prior["latest_input_at"])
    payload["run_id"] = exp.digest({k: v for k, v in payload.items() if k != "ts"})[:24]
    saved = exp.put_once(table, "RUN", date, payload)
    if saved.get("no_trade"):
        return {"skipped": "no-trade session already recorded"}
    print(json.dumps({"date": date, "run_id": saved["run_id"], "targets": len(saved["targets"]),
                      "dropped_history_dates": saved.get("dropped_history_dates", {}),
                      "late_symbols": saved.get("late_symbols", []),
                      "prior_close_symbols": saved.get("prior_close_symbols", []),
                      "held_from": saved.get("held_from")}))
    return {"run_id": saved["run_id"], "targets": saved["targets"]}


def _decide(lineup, frames, prior):
    books, targets = {}, []
    prior_signals = None
    if prior:
        prior_signals = {s: {name: book["weights"][s] > 0 for name, book in prior["books"].items()}
                         for s in frames}
    for strategy in lineup:
        held = member_votes = None
        if prior_signals is not None and getattr(strategy, "stateful", False):
            held = {s for s, votes in prior_signals.items() if votes[strategy.name]}
        if hasattr(strategy, "decision_votes"):
            # The majority alone cannot reconstruct a member's position.
            saved = prior["books"][strategy.name]["member_votes"] if prior else None
            member_votes = {s: strategy.decision_votes(frame, saved[s] if prior else None)
                            for s, frame in frames.items()}
        weights = portfolio.weights_for(strategy, frames, previous=held, prior_signals=prior_signals,
                                        member_votes=member_votes)
        book = dict(weights=weights, buy_and_hold=getattr(strategy, "buy_and_hold", False))
        if member_votes is not None:
            book["member_votes"] = member_votes
        books[strategy.name] = book
        for symbol, weight in weights.items():
            targets.append(dict(strategy=strategy.name, symbol=symbol, signal=int(weight > 0),
                                weight=weight, price=float(frames[symbol]["close"].iloc[-1])))
    return books, targets


def _align_history(frames, sessions, through):
    """Omit isolated interior gaps uniformly, never a required endpoint or mark."""
    first = max(frame.index[0] for frame in frames.values())
    end = pd.Timestamp(through)
    dates = pd.DatetimeIndex(sessions)
    dates = dates[(dates >= first) & (dates <= end)]
    missing = {}
    for symbol, frame in frames.items():
        if end not in frame.index:
            raise ValueError("no common fallback session")
        for day in dates.difference(frame.index):
            missing.setdefault(day, []).append(symbol)
    # Read back from the endpoint and stop before one omission too many. An
    # older gap then shortens the history, and blocks only below MIN_BARS.
    absent = dates.isin(list(missing))
    within_budget = absent[::-1].cumsum()[::-1] <= MAX_DROPPED_DATES
    common = dates[within_budget & ~absent][-HISTORY_SESSIONS:]
    if len(common) < MIN_BARS:
        if not within_budget.all():
            raise ValueError(f"too many missing daily sessions (over {MAX_DROPPED_DATES}), "
                             "no batch published")
        raise ValueError("insufficient common history, no batch published")
    dropped = {str(day.date()): sorted(missing[day]) for day in sorted(missing)
               if day >= common[0]}
    return {s: frame.loc[common] for s, frame in frames.items()}, dropped


def print_window(session):
    return max(session.opening, session.cutoff - PRINT_AGE), session.cutoff


def _prices_today(alpaca, symbols, session):
    """Only prints in [cutoff - 15 minutes, cutoff] are eligible."""
    start, cutoff = print_window(session)
    try:
        trades = alpaca.latest_trades(symbols)
    except Exception as exc:
        print(json.dumps({"event": "no_prices_today", "error_type": type(exc).__name__}))
        return {}, {}
    prices, timestamps = {}, {}
    for symbol in symbols:
        trade = trades.get(symbol)
        if not trade:
            continue
        try:
            stamp = exp.print_time(trade)
            if stamp > cutoff:
                # The latest print may have changed while the scheduler started.
                trade = alpaca.trade_at(symbol, start.isoformat(), cutoff.isoformat())
                stamp = exp.print_time(trade)
            if start <= stamp <= cutoff and portfolio.positive(trade["p"]):
                prices[symbol] = float(trade["p"])
                timestamps[symbol] = stamp.isoformat()
        except (ValueError, TypeError, KeyError, OSError, RuntimeError):
            continue
    return prices, timestamps


def _frame(bars, symbol, through):
    """Validated closes up to `through` (inclusive), and the date of the last one."""
    usable = [b for b in bars if str(b["t"])[:10] <= through]
    if len(usable) < MIN_BARS:
        raise ValueError(f"{symbol}: incomplete history for {through}; no batch published")
    frame = pd.DataFrame({"close": [float(b["c"]) for b in usable]},
                         index=pd.to_datetime([str(b["t"])[:10] for b in usable]))
    if (not frame.index.is_unique or not frame.index.is_monotonic_increasing
            or not frame["close"].map(portfolio.positive).all()):
        raise ValueError(f"{symbol}: invalid bars")
    return frame, str(usable[-1]["t"])[:10]


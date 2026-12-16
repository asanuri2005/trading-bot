"""Cash-inclusive shadow books. No broker fills are inferred from targets.

A new experiment namespace preserves old SNAP rows. One atomic daily ledger
contains all books; reruns republish it without changing recorded decisions.
"""
import datetime as dt
import json
import math

from shared import execution, experiment as exp, portfolio, runtime, state, verified_close

REPORTER_KEY = {"pk": "LOCK#paper-reporter", "sk": "latest"}

DISPLAY = {"tsmom_126": "TSMOM 6mo", "rsi2_lt10_r200": "RSI-2 + 200d",
           "ml_logreg": "ML LogReg", "ml_gbt": "ML Trees (GBT)",
           "xsmom_126_top5_keep10": "Rotation top-5 (buffered)",
           "breadth_all_sma200_gt50": "Hold all, breadth filter",
           "xsmom_126_top3": "Rotation top-3", "dualmom_126_top3": "Dual momentum",
           "ens_2of3": "Ensemble 2-of-3",
           "buy_and_hold": "Buy & hold"}

BOOK_FIELDS = ("cash", "capital", "equity", "initial_budget", "day_pnl", "cum_pnl",
               "day_ret", "cum_ret", "costs", "turnover")


def _number(value):
    """A public numeric field is finite or explicitly unavailable."""
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if math.isfinite(n) else None


def _timestamp(value):
    try:
        stamp = dt.datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return value if stamp.tzinfo else None


def _public_trade(order):
    status = order.get("status")
    return dict(ts=_timestamp(order.get("submitted_at")), symbol=order["symbol"],
                side=order["side"], qty=_number(order.get("qty")),
                price=_number(order.get("filled_avg_price")),
                decision_price=_number(order.get("price")),
                filled_qty=_number(order.get("filled_qty")),
                status=status if status in state.ORDER_STATUSES else "unknown")


def _valid_date(day):
    try:
        return dt.date.fromisoformat(day).isoformat() == day
    except (ValueError, TypeError):
        return False


def _decision(table, run):
    """Allow-list public decision fields and compare to the last real batch."""
    prior = exp.previous(table, "RUN", run["date"], required="targets") or {}
    old = {(t["strategy"], t["symbol"]): t["weight"] for t in prior.get("targets", [])}
    targets = [dict(strategy=t["strategy"], symbol=t["symbol"], signal=t["signal"],
                    weight=t["weight"], price=t.get("price"),
                    previous_weight=old.get((t["strategy"], t["symbol"])))
               for t in run.get("targets", [])]
    universe = set(run.get("config", {}).get("universe", []))
    flags = {key: [s for s in run.get(key, []) if s in universe]
             for key in ("missing_inputs", "prior_close_symbols", "late_symbols")}
    dropped = {day: [s for s in symbols if s in universe]
               for day, symbols in run.get("dropped_history_dates", {}).items()
               if _valid_date(day)}
    held_from = run.get("held_from")
    if run.get("signal_timing") == "held" and _valid_date(held_from) and held_from < run["date"]:
        flags.update(held_from=held_from, held_decision_at=_timestamp(run.get("held_decision_at")),
                     fallback_input_at=_timestamp(run.get("fallback_input_at")))
    return dict(targets=targets, prior_target_date=prior.get("date"), dropped_history_dates=dropped,
                signal_timing=run.get("signal_timing"), cutoff=_timestamp(run.get("cutoff")),
                decision_at=None if run.get("no_trade") else _timestamp(run.get("ts")),
                latest_input_at=_timestamp(run.get("latest_input_at")),
                earliest_fill=_timestamp(run.get("earliest_fill")),
                input_at={s: _timestamp(t) for s, t in run.get("input_at", {}).items()
                          if s in universe}, **flags)


def lambda_handler(event, context):
    date = (event or {}).get("as_of_date", exp.today())
    alpaca, table = runtime.get_alpaca(), runtime.get_table()
    # Serialize through the S3 write. An older replay cannot finish publishing
    # after a newer session, even if both reporters read the same initial ledger.
    remaining = context.get_remaining_time_in_millis()/1000 if context else 180
    duration = max(300, int(remaining) + 61)
    owner = exp.acquire_executor(table, duration, key=REPORTER_KEY)
    if not owner:
        # A timed-out predecessor can hold the lease through the first
        # asynchronous retry. A success here would consume that retry.
        raise RuntimeError("reporter lease busy, retry after expiry")
    try:
        return _report(alpaca, table, date, duration)
    finally:
        exp.release_executor(table, owner, key=REPORTER_KEY)


def _replay(alpaca, table, records, dates, start):
    """Advance one immutable day at a time using one set of adjusted closes."""
    span = (dt.date.fromisoformat(exp.today()) - dt.date.fromisoformat(start)).days + 25
    bars = {}

    for date in dates:
        prev = records[-1] if records else None
        run = exp.get(table, "RUN", date)
        if not run:
            if not prev:
                raise ValueError("missing initial decision")
            # Claim the same immutable key as the signal function. If a timely
            # RUN won the race, put_once returns it and we value that decision.
            run = exp.put_once(table, "RUN", date, dict(
                date=date, no_trade=True, missing_batch=True,
                reason="no timely decision", ts=exp.now().isoformat()))
        no_trade = bool(run.get("no_trade"))
        config = prev["config"] if no_trade else run["config"]
        verified = {}

        def mark(symbol, day):
            # Evidence covers absent bars only. A present but invalid bar
            # must still block valuation until repaired by the provider.
            if symbol not in bars:
                bars[symbol] = {str(b["t"])[:10]: float(b["c"])
                                for b in alpaca.daily_bars(symbol, limit=span)}
            if day in bars[symbol]:
                return bars[symbol][day]
            price = verified_close.lookup(table, config, symbol, day, date, previous=prev)
            if price is not None:
                verified.setdefault(day, []).append(symbol)
            return price

        prices = {symbol: mark(symbol, date) for symbol in config["universe"]}
        absent = [s for s, price in prices.items() if price is None or not portfolio.positive(price)]
        if absent:
            raise ValueError(f"missing current-session close for {date} {absent}, valuation blocked")
        if prev:
            held = {s for book in prev["books"].values() for s in book["positions"]}
            previous_prices = {s: mark(s, prev["date"]) for s in sorted(held)}
            missing = [s for s, price in previous_prices.items()
                       if price is None or not portfolio.positive(price)]
            if missing:
                raise ValueError(f"missing prior adjusted close for {prev['date']} {missing}, valuation blocked")
        books = {}
        for name in (prev if no_trade else run)["books"]:
            decision = None if no_trade else run["books"][name]
            books[name] = portfolio.advance(
                prev["books"][name] if prev else None, prices, {} if no_trade else decision["weights"],
                budget=config["budget"], cost_bps=config["cost_bps"],
                hold=no_trade or decision["buy_and_hold"],
                previous_prices=previous_prices if prev else None)
        records.append(exp.put_once(table, "LEDGER", date, dict(
            date=date, books=books, run_id=None if no_trade else run["run_id"],
            config=config, no_trade=no_trade, missing_batch=no_trade, verified_closes=verified)))


def _report(alpaca, table, date, duration):
    records = exp.history(table, "LEDGER")
    # A missed first *decision* never starts the comparison. A missed first
    # *valuation* still starts at the earliest stored decision, even on replay.
    anchor = records[-1] if records else exp.first(table, "RUN", required="books")
    start = anchor["date"] if anchor else None
    end = (dt.date.fromisoformat(max(date, start or date)) + dt.timedelta(days=15)).isoformat()
    sessions = {s["date"]: s for s in alpaca.calendar(min(date, start or date), end)}
    if date not in sessions:
        return {"skipped": "not a trading session"}
    if exp.now() < exp.session(sessions[date]).close:
        return {"skipped": "session has not closed"}
    if not start or (not records and date < start):
        return {"skipped": "awaiting first timely decision", "missing_batch": True}
    if start not in sessions:
        raise ValueError("calendar missing the replay anchor")
    if date < start and not any(r["date"] == date for r in records):
        raise ValueError("cannot insert into existing history")
    dates = sorted(d for d in sessions if start <= d <= date and (not records or d > start))
    _replay(alpaca, table, records, dates, start)
    # Backfills never roll the public dashboard backwards.
    latest = records[-1]
    latest_run = exp.get(table, "RUN", latest["date"])
    reports = []
    for name, book in latest["books"].items():
        public = {key: book.get(key) for key in BOOK_FIELDS}
        for key in ("positions", "prices"):
            public[key] = {s: q for s, q in book[key].items() if s in latest["config"]["universe"]}
        reports.append(dict(public, name=name, display=DISPLAY.get(name, name),
                            series=[dict(date=r["date"], cum_ret=r["books"][name]["cum_ret"],
                                         cum_pnl=r["books"][name]["cum_pnl"]) for r in records]))
    scope = None
    try:
        raw_account = alpaca.account()
        scope = state.scope(raw_account)
        equity = _number(raw_account.get("equity"))
    except Exception:
        equity = None
    account = {"equity": equity, "unavailable": equity is None}
    # Orders may finish after the 15:45 executor returns. Refresh their
    # confirmed fills before publishing, including recovered HTTP responses.
    # The shared lease protects order records; no orders are submitted here.
    orders_refreshed = False
    owner = exp.acquire_executor(table, duration=duration) if scope else None
    if owner:
        try:
            state.refresh_orders(alpaca, table, scope)
            orders_refreshed = True
        except Exception as exc:
            print(json.dumps({"event": "order_refresh_failed", "error_type": type(exc).__name__}))
        finally:
            exp.release_executor(table, owner)
    trades = [_public_trade(t) for t in state.get_trades(table, scope=scope, limit=50)] if scope else None
    outcomes = execution.summary(table, scope, latest_run, orders_refreshed)
    generated = exp.now().astimezone(dt.timezone.utc)
    next_date = min((d for d in sessions if d > latest["date"]), default=None)
    deadline = (dt.datetime.fromisoformat(next_date + "T17:45").replace(tzinfo=exp.NY)
                if next_date else None)
    verified = {}
    for record in records:
        for day, symbols in record.get("verified_closes", {}).items():
            if _valid_date(day):
                verified.setdefault(day, set()).update(s for s in symbols if s in record["config"]["universe"])
    data = dict(schema_version=3, experiment_id=exp.experiment_id(),
                verified_closes={day: sorted(symbols) for day, symbols in verified.items()},
                start_date=records[0]["date"], as_of=latest["date"],
                generated_at=generated.isoformat(),
                next_publication_due_at=deadline.isoformat() if deadline else None,
                stale_publication=generated >= deadline if deadline else None,
                no_trade=bool(latest.get("no_trade")),
                no_trade_reason="no timely decision" if latest.get("no_trade") else None,
                missing_batch=bool(latest.get("missing_batch")),
                missing_sessions=[r["date"] for r in records if r.get("missing_batch")],
                accounting="shadow_cash_inclusive", cost_bps=latest["config"]["cost_bps"],
                book_budget=latest["config"]["budget"], model_hash=latest["config"]["model_hash"],
                account=account, orders_refreshed=orders_refreshed,
                orders_refreshed_at=generated.isoformat() if orders_refreshed else None,
                strategies=reports, execution=outcomes, trades=trades, **_decision(table, latest_run))
    bucket = runtime.env("DASHBOARD_BUCKET", "")
    if bucket:
        runtime.get_s3().put_object(Bucket=bucket, Key="data.json",
                                    Body=json.dumps(data, allow_nan=False),
                                    ContentType="application/json", CacheControl="no-store")
        exp.put_once(table, "PUBLISHED", latest["date"], dict(
            date=latest["date"], generated_at=data["generated_at"], no_trade=data["no_trade"]))
    return {"as_of": latest["date"], "strategies": len(reports), "published": bool(bucket),
            "missing_batch": data["missing_batch"], "stale_publication": data["stale_publication"]}

"""Paper execution of a complete daily signal batch.

This is separate from the shadow ledger: the ledger models fractional units
at the close, while this places fractional market orders at about 15:45 New
York time. Checks, in the order they run:

  * paper endpoint only, and one invocation at a time (DynamoDB lease)
  * market open, a fresh complete RUN, and the watchlist it was built from
  * no open orders awaiting reconciliation, an active unblocked account,
    and no holdings the bot did not place (the account must be dedicated)
  * per symbol: a tradable asset with a recent price, otherwise that symbol
    waits for the next run while the others trade
  * per order: under MAX_ORDER_USD, and buys within cash not yet reserved

A saved plan and deterministic client order IDs make a retry reuse earlier
orders instead of duplicating them, including after an HTTP response is lost.
Only confirmed fills and audited adjustments establish ownership.

Lots are fractional for every asset that allows fractional orders, so a
$12,000 book can hold a few hundred dollars of a $900 stock. An asset that
does not allow them is held in whole shares, and any fraction left there by
a corporate action (a stock dividend paid in shares, as SCCO did in November
2026) is kept and reported. Adjustments under MIN_ORDER_USD are skipped.
Unexplained quantities, including fractions, block execution.
"""
import datetime as dt
import json
import math
import time
from decimal import ROUND_DOWN, Decimal

from shared import execution, experiment as exp, portfolio, runtime, state
from shared.alpaca import AlpacaError

PAPER_ENDPOINT = "https://paper-api.alpaca.markets"

# Assumed fill premium for sizing and order caps, so a buy still fits in cash
# if the price rises before the market order fills. An estimate, not a limit.
PRICE_BUFFER = 1.02

# A book keeps its share count in a name until the position's value drifts
# more than this fraction from the book's dollar target for it. Re-sizing
# from scratch every day turned ordinary price moves into 1-share buys and
# sells whenever whole-share rounding flipped across a boundary.
REBALANCE_BAND = 0.20

# A last trade older than this is not a usable execution price.
MAX_PRICE_AGE_S = 900
MAX_CLOCK_WAIT_S = 5

# Fractional lots are sized to this many decimal places (Alpaca accepts up to 9).
QTY_STEP = Decimal("0.0001")

# Adjustments worth less than this are skipped as noise; closing a whole
# position is always sent, whatever its size.
MIN_ORDER_USD = 5.0


def lambda_handler(event, context):
    table = runtime.get_table()
    remaining_s = context.get_remaining_time_in_millis() / 1000 if context else 180
    # The lease outlives this invocation, so a retry cannot overlap a run
    # that timed out but has not actually stopped.
    owner = exp.acquire_executor(table, duration=max(300, math.ceil(remaining_s) + 60))
    if owner is None:
        result = {"skipped": "another executor invocation holds the lease"}
        execution.Attempt(table, exp.today(), _dry_run()).save(result)
        return _log(result)
    try:
        return _log(_execute())
    finally:
        exp.release_executor(table, owner)


def _log(result):
    print(json.dumps(dict(event="execution_result", **result)))
    return result


def _qty(value):
    """A quantity for logs and JSON: an int for whole shares, else a float."""
    return int(value) if value == int(value) else float(value)


def reconcile(alpaca, table, scope):
    """Refresh fill evidence before comparing it to independent broker balances."""
    state.refresh_orders(alpaca, table, scope)
    return broker_positions(alpaca)


def broker_positions(alpaca):
    """Read validated long quantities without changing order evidence."""
    held = {}
    for position in alpaca.positions():
        symbol, qty = position["symbol"], Decimal(str(position["qty"]))
        if symbol in held or not qty.is_finite() or qty < 0:
            raise ValueError("invalid broker holdings")
        if qty:
            held[symbol] = qty
    return held


def plan_kind(scope, dry_run):
    return ("PREVIEW#" if dry_run else "PLAN#") + scope


def _valid_books(run):
    """Missing symbols defer individually. Missing books invalidate the whole batch."""
    books, config = run.get("books"), run.get("config")
    if not isinstance(books, dict) or not books or not isinstance(config, dict):
        return False
    names = config.get("strategies", list(books))
    if not isinstance(names, list) or len(names) != len(books) or set(names) != set(books):
        return False
    for name, book in books.items():
        if not isinstance(book, dict) or not isinstance(book.get("buy_and_hold"), bool):
            return False
        if "buy_and_hold" in books and book["buy_and_hold"] != (name == "buy_and_hold"):
            return False
        weights = book.get("weights")
        if not isinstance(weights, dict) or not set(weights) <= set(config.get("universe", [])):
            return False
        if any(type(w) not in (int, float) or not 0 <= w <= 1 for w in weights.values()):
            return False
        if sum(weights.values()) > 1 + 1e-9:
            return False
    return any(not book["buy_and_hold"] for book in books.values())


class _ExpiredBeforeSend(Exception):
    """Raised by the local preflight only, before any POST is attempted."""


def _check_submission(session, trade):
    now = exp.now()
    if not session.executing(now):
        raise _ExpiredBeforeSend("execution window elapsed")
    if not 0 <= (now - exp.print_time(trade)).total_seconds() <= MAX_PRICE_AGE_S:
        raise _ExpiredBeforeSend("missing/stale execution price")


def make_plan(run, date, prices, waiting, previous, fractional):
    """Absence of any required lot invalidates the entire symbol's target."""
    prior = {k: dict(v) for k, v in previous.get("carried", {}).items()}
    for book, lots in previous.get("lots", {}).items():
        prior.setdefault(book, {}).update(lots)
    lots = size_lots(run, prices, prior, fractional)
    active = {b: d["weights"] for b, d in run["books"].items() if not d["buy_and_hold"]}
    deferred, desired = dict(waiting), {}
    for symbol in run["config"]["universe"]:
        if symbol in deferred:
            continue
        if any(symbol not in weights or (weights[symbol] > 0 and symbol not in lots.get(b, {}))
               for b, weights in active.items()):
            deferred[symbol] = "incomplete book inputs"
            continue
        shares = sum(Decimal(str(lots.get(b, {}).get(symbol, {}).get("shares", 0))) for b in active)
        if not shares and any(w[symbol] > 0 for w in active.values()):
            deferred[symbol] = "positive allocation below sizing increment"
            continue
        desired[symbol] = _qty(shares)
    carried = {b: {s: lot for s, lot in old.items() if s in deferred} for b, old in prior.items()}
    for book_lots in lots.values():
        for symbol in deferred:
            book_lots.pop(symbol, None)
    return dict(date=date, run_id=run["run_id"], desired=desired, deferred=deferred,
                lots=lots, carried=carried, prices=prices)


def _dry_run():
    return str(runtime.env("DRY_RUN", "true")).lower() != "false"


def _execute():
    attempt = execution.Attempt(runtime.get_table(), exp.today(), _dry_run())
    try:
        result = _process(attempt)
    except Exception:
        attempt.save({"skipped": "execution interrupted, reconcile before retry"})
        raise
    attempt.save(result)
    return result


def _process(attempt):
    alpaca, table = runtime.get_alpaca(), attempt.table
    date, dry_run = attempt.date, attempt.dry_run

    def skip(reason):
        return {"skipped": reason, "dry_run": dry_run}

    if alpaca.trading_base != PAPER_ENDPOINT:
        raise ValueError("executor is paper-only")
    session = next((exp.session(s) for s in alpaca.calendar(date, date) if s["date"] == date), None)
    if not session or not session.executing(exp.now()):
        return skip("outside execution window")
    account = alpaca.account()
    scope = attempt.scope = state.scope(account)
    if not alpaca.clock().get("is_open", False):
        return skip("market closed")
    held = reconcile(alpaca, table, scope)
    if state.unresolved_intents(table, scope):
        return skip("uncertain submission requires reconciliation")
    run = exp.get(table, "RUN", date)
    if not run or run.get("no_trade"):
        return skip("no complete batch")
    if not _valid_books(run):
        return skip("incomplete or invalid book batch")
    decided = dt.datetime.fromisoformat(run["ts"])
    age_min = (exp.now() - decided).total_seconds() / 60
    if (not session.deciding(decided) or run.get("cutoff") != session.cutoff.isoformat()
            or run.get("earliest_fill") != session.execution.isoformat()
            or not 0 <= age_min <= float(runtime.env("MAX_SIGNAL_AGE_MIN", "360"))):
        return skip("stale batch or incompatible decision window")
    symbols = run["config"]["universe"]
    if sorted(set(runtime.get_watchlist())) != symbols:
        return skip("watchlist changed since batch")
    if alpaca.open_orders() or state.pending_trades(table, scope):
        return skip("open orders awaiting reconciliation")
    # A prior order can fill during reconciliation. Recheck identity and cash,
    # without making proceeds of a just-completed sale available to this batch.
    refreshed = alpaca.account()
    if state.scope(refreshed) != scope:
        return skip("account changed during reconciliation")
    balances = []
    for snapshot in (account, refreshed):
        if (snapshot.get("status") != "ACTIVE" or snapshot.get("trading_blocked")
                or snapshot.get("account_blocked") or snapshot.get("trade_suspended_by_user")):
            return skip("account not available for trading")
        if "cash" not in snapshot:
            raise ValueError("invalid available cash")
        balances.extend(Decimal(str(snapshot[k])) for k in ("cash", "non_marginable_buying_power")
                        if k in snapshot)
    if held != state.positions(table, scope):
        return skip("unmanaged or mismatched broker positions require reconciliation")
    attempt.held = held
    if set(held).difference(symbols):
        return skip("removed symbol requires reviewed disposition")
    if any(not b.is_finite() or b < 0 for b in balances):
        raise ValueError("invalid available cash")
    cash = min(balances)
    max_order = Decimal(runtime.env("MAX_ORDER_USD", "5000"))
    if not portfolio.positive(max_order):
        raise ValueError("invalid order cap")

    try:
        trades = alpaca.latest_trades(symbols)
    except (OSError, RuntimeError):
        trades = {}
    # Absorb small clock differences once for the entire batch. Never
    # accept a future timestamp, even if sleep returns early.
    now = exp.now()
    delay = 0
    for trade in trades.values():
        try:
            ahead = (exp.print_time(trade) - now).total_seconds()
        except (ValueError, TypeError, KeyError):
            continue
        if delay < ahead <= MAX_CLOCK_WAIT_S:
            delay = ahead
    if delay:
        time.sleep(delay)
        if not session.executing(exp.now()):
            return skip("execution window elapsed")
    prices, waiting, fractionable = {}, {}, {}
    for symbol in symbols:
        asset = alpaca.asset(symbol)
        fractionable[symbol] = bool(asset.get("fractionable"))
        price, problem = _execution_price(asset, trades.get(symbol))
        if problem:
            waiting[symbol] = problem
        else:
            prices[symbol] = price

    kind = plan_kind(scope, dry_run)
    plan = exp.get(table, kind, date)
    legacy = exp.get(table, "PREVIEW" if dry_run else "PLAN", date)
    if not plan and legacy:
        if legacy["run_id"] != run["run_id"]:
            raise ValueError("saved plan does not match today's signal batch")
        return dict(dry_run=dry_run, run_id=run["run_id"], skipped="ambiguous legacy plan",
                    actions=[{"symbol": s, "waiting": "ambiguous legacy plan"} for s in symbols])
    if not plan:
        previous = _previous_plan(table, kind, date) or {}
        fractional = {symbol for symbol, ok in fractionable.items() if ok}
        proposed = make_plan(run, date, prices, waiting, previous, fractional)
        proposed["held"] = {symbol: str(qty) for symbol, qty in held.items()}
        plan = exp.put_once(table, kind, date, proposed)
    if plan["run_id"] != run["run_id"]:
        raise ValueError("saved plan does not match today's signal batch")
    if "deferred" not in plan:
        return skip("ambiguous legacy plan")
    attempt.plan = plan
    waiting.update(plan["deferred"])
    if not prices:
        return skip("no symbol can trade today: "
                    + "; ".join(f"{s} {why}" for s, why in waiting.items()))

    actions = attempt.actions = [{"symbol": s, "waiting": why} for s, why in waiting.items()]
    orders = []  # (symbol, side, qty)
    for symbol, qty in plan["desired"].items():
        if symbol in waiting or symbol not in prices:
            continue
        current = held.get(symbol, Decimal(0))
        target = Decimal(str(qty))
        if fractionable[symbol]:
            # Closing a position sells exactly what is held, fraction included.
            delta = -current if target == 0 else (target - current).quantize(QTY_STEP)
        else:
            if target != int(target):
                actions.append({"symbol": symbol, "blocked": "fractional target no longer tradable"})
                continue
            delta = Decimal(int(target) - int(current))
            remainder = current - int(current)
            if remainder:
                actions.append({"symbol": symbol, "waiting": f"fractional remainder "
                                f"{_qty(remainder)} kept: asset does not allow fractional orders"})
        price = Decimal(str(prices[symbol]))
        if (current > target > 0 and (current - target) * price < MIN_ORDER_USD
                and (fractionable[symbol] or delta) and abs(delta) * price < MIN_ORDER_USD):
            attempt.small_trims.add(symbol)
        if not delta:
            if fractionable[symbol] and target != current:
                actions.append({"symbol": symbol, "waiting": "below quantity increment"})
            continue
        if target != 0 and abs(delta) * price < MIN_ORDER_USD:
            actions.append({"symbol": symbol, "waiting": "below minimum adjustment"})
            continue
        orders.append((symbol, "buy" if delta > 0 else "sell", abs(delta)))

    # Sells go first. Their proceeds are not spent in this invocation: the
    # broker reports that cash on a later run, so buys draw only on `cash`.
    for symbol, side, qty in sorted(orders, key=lambda order: (order[1] == "buy", order[0])):
        notional = qty * Decimal(str(prices[symbol])) * Decimal(str(PRICE_BUFFER))
        attempt.buffered[symbol] = float(notional)
        client_id = "bot-" + exp.digest([scope, plan["run_id"], symbol, side])[:36]
        order = None if dry_run else state.find_order(table, scope, date, client_id)
        if order:
            actions.append({"symbol": symbol, "status": order["status"], "reused": True})
            continue
        if notional > max_order:
            actions.append({"symbol": symbol, "blocked": "exceeds MAX_ORDER_USD"})
            continue
        if side == "buy" and notional > cash:
            actions.append({"symbol": symbol, "blocked": "insufficient unreserved cash"})
            continue
        if not dry_run and alpaca.order_by_client_id(client_id):
            actions.append({"symbol": symbol, "blocked": "broker order without scoped evidence"})
            continue
        intent = None
        try:
            _check_submission(session, trades[symbol])
            if dry_run:
                if side == "buy":
                    cash -= notional
                actions.append({"symbol": symbol, "side": side, "qty": _qty(qty), "dry_run": True})
                continue
            intent = state.put_intent(table, scope, client_id, symbol, side, qty,
                                      plan["prices"][symbol], run["run_id"], date)
            order = alpaca.submit_order(symbol, qty, side, client_order_id=client_id,
                                        before_send=lambda: _check_submission(session, trades[symbol]))
        except AlpacaError as exc:
            # Never reserve cash or retry this client ID after a definite refusal.
            # Preserve WORK on timeouts, ambiguous IDs and server failures.
            if not intent or not exc.definite_refusal:
                raise
            state.close_unaccepted(table, scope, intent, http_status=exc.status,
                                   broker_code=exc.broker_code)
            actions.append({"symbol": symbol, "status": "rejected", "http_status": exc.status})
            continue
        except _ExpiredBeforeSend as exc:
            # Local preflight failed before any request was sent.
            if intent:
                table.delete_item(Key={"pk": intent["pk"], "sk": intent["sk"]})
            actions.append({"symbol": symbol, "blocked": str(exc)})
            continue
        if side == "buy":
            cash -= notional
        state.observe(table, scope, intent, order)
        actions.append({"symbol": symbol, "side": side, "qty": _qty(qty),
                        "status": order.get("status")})
    if not dry_run:
        observed = reconcile(alpaca, table, scope)
        if observed == state.positions(table, scope):
            attempt.verified_after = observed
    return {"dry_run": dry_run, "run_id": run["run_id"], "actions": actions}


def _execution_price(asset, trade):
    """(price, None) for a tradable symbol, or (None, reason) if it must wait."""
    if asset.get("status") != "active" or not asset.get("tradable"):
        return None, "asset unavailable for trading"
    if not trade:
        return None, "missing/stale execution price"
    try:
        traded_at = exp.print_time(trade)
        age_s = (exp.now() - traded_at).total_seconds()
        if not portfolio.positive(trade["p"]) or not 0 <= age_s <= MAX_PRICE_AGE_S:
            return None, "missing/stale execution price"
    except (ValueError, TypeError, KeyError):
        return None, "missing/stale execution price"
    return float(trade["p"]), None


def _previous_plan(table, kind, date):
    """The latest saved plan before `date` that recorded per-book lots.

    Plans saved before lots were introduced have neither a date nor lots and
    are ignored; the first plan after the change sizes every lot fresh.
    """
    return exp.previous(table, kind, date, required="lots")


def size_lots(run, prices, previous_lots, fractional=frozenset()):
    """Shares per (book, symbol) for the broker plan.

    Each active book targets budget x weight dollars in every name it holds.
    Symbols in `fractional` are sized exactly, to QTY_STEP; the rest in whole
    shares, with the price buffer so a buy still fits in cash. A lot carried
    over from the previous plan keeps its share count while the book still
    holds the name at the same weight and the lot's value stays within
    REBALANCE_BAND of that target; otherwise it is re-sized at today's price.
    A symbol with no usable price keeps any lot it already had and is sized
    once it trades. Buy & hold is a shadow benchmark and has no lots.
    """
    budget = float(run["config"]["budget"])
    lots = {}
    for book, decision in run["books"].items():
        if decision["buy_and_hold"]:
            continue
        carried_lots = previous_lots.get(book, {})
        book_lots = {}
        for symbol, weight in decision["weights"].items():
            if weight <= 0:
                continue
            target = budget * weight
            carried = carried_lots.get(symbol)
            still_held = carried is not None and abs(carried["weight"] - weight) < 1e-9
            price = prices.get(symbol)
            if price is None:
                if still_held:
                    book_lots[symbol] = carried
                continue
            within_band = (still_held and carried["shares"] > 0
                           and abs(carried["shares"] * price - target) <= REBALANCE_BAND * target)
            if within_band:
                book_lots[symbol] = carried
            elif symbol in fractional:
                exact = Decimal(str(budget)) * Decimal(str(weight)) / Decimal(str(price))
                shares = exact.quantize(QTY_STEP, rounding=ROUND_DOWN)
                book_lots[symbol] = {"weight": weight, "shares": float(shares)}
            else:
                book_lots[symbol] = {"weight": weight,
                                     "shares": int(target / (price * PRICE_BUFFER))}
        lots[book] = book_lots
    return lots

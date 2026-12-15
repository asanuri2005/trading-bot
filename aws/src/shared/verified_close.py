"""Private, experiment-scoped evidence for absent valuation bars only."""
import datetime as dt
from decimal import Decimal
import re

from shared import experiment as exp, portfolio

OPTIONAL = {"valuation_date", "corrects", "large_move_reason"}

# How far a price may sit outside the closes either side of it before the
# operator must document why. Catches a slipped decimal point or wrong ticker.
MAX_UNEXPLAINED_MOVE = Decimal("0.10")


def kind(symbol):
    return f"VERIFIED_CLOSE#{symbol}"


def replaced_kind(symbol):
    return f"VERIFIED_CLOSE_REPLACED#{symbol}"


def validate(details):
    fields = {"experiment_id", "date", "symbol", "adjusted_close", "adjustment",
              "source", "reference", "operator"}
    if (not isinstance(details, dict) or not fields <= set(details) <= fields | OPTIONAL
            or not all(isinstance(v, str) and 0 < len(v) <= 256 and v.strip() == v
                       for v in details.values())
            or not re.fullmatch(r"[A-Z][A-Z0-9.-]*", details["symbol"])
            or details["adjustment"] != "all"
            or not re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,16})?", details["adjusted_close"])
            or Decimal(details["adjusted_close"]) <= 0):
        raise ValueError("positive all-adjusted close and complete review evidence required")
    date, valuation = details["date"], details.get("valuation_date", details["date"])
    if (any(dt.date.fromisoformat(d).isoformat() != d for d in (date, valuation))
            or valuation < date):
        raise ValueError("invalid price or valuation date")


def nearby_closes(bars, date, price, reason=None):
    """The provider closes either side of `date`, refusing an unexplained outlier."""
    closes = {str(b["t"])[:10]: b["c"] for b in bars}
    days = (max((d for d in closes if d < date), default=None),
            min((d for d in closes if d > date), default=None))
    nearby = {d: closes[d] for d in days if d}
    if not nearby or not all(portfolio.positive(c) for c in nearby.values()):
        raise ValueError("no usable neighbouring close, review provider data")
    values = [Decimal(str(c)) for c in nearby.values()]
    low, high = min(values) * (1 - MAX_UNEXPLAINED_MOVE), max(values) * (1 + MAX_UNEXPLAINED_MOVE)
    if not low <= Decimal(price) <= high and not reason:
        shown = ", ".join(f"{d} {c}" for d, c in nearby.items())
        raise ValueError(f"{price} is over {MAX_UNEXPLAINED_MOVE:.0%} outside the nearby closes ({shown}). "
                         "Check the price, or document the move in large_move_reason")
    return {d: str(c) for d, c in nearby.items()}


def used_for_close(ledger, symbol, day):
    """Only the frozen mark for this day can establish use as a current price."""
    return (ledger is not None and ledger["date"] == day
            and symbol in ledger.get("verified_closes", {}).get(day, []))


def lookup(table, config, symbol, day, valuation, previous=None):
    """The reporter calls this only when its exact-date provider bar is absent."""
    record = exp.get(table, kind(symbol), day)
    if not record:
        return None
    details = record["evidence"]
    validate(details)
    if (details["experiment_id"] != exp.experiment_id() or details["date"] != day
            or details["symbol"] != symbol or record["config_hash"] != exp.digest(config)
            or not record["recorded_at"] or details.get("valuation_date", day) > valuation):
        raise ValueError("mismatched verified close evidence")
    if details.get("valuation_date", day) != valuation:
        # If a provider bar won on its own day, an unused review has no
        # authority as the next day's prior basis. Require a new review.
        if not used_for_close(previous, symbol, day):
            return None
    return float(details["adjusted_close"])

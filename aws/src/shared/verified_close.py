"""Private, experiment-scoped evidence for absent valuation bars only."""
import datetime as dt
from decimal import Decimal
import re

from shared import experiment as exp


def kind(symbol):
    return f"VERIFIED_CLOSE#{symbol}"


def validate(details):
    fields = {"experiment_id", "date", "symbol", "adjusted_close", "adjustment",
              "source", "reference", "operator"}
    if (not isinstance(details, dict) or not fields <= set(details) <= fields | {"valuation_date"}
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


def lookup(table, config, symbol, day, valuation):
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
    return float(details["adjusted_close"])

"""Operator review of a missing historical adjusted close. No submission or publication."""
import argparse
import datetime as dt
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from reporter_handler import REPORTER_KEY
from shared import experiment as exp, runtime, verified_close
from shared.alpaca import TRADING_PAPER


def verify_close(table, broker, details, *, apply=False, confirmation=None):
    verified_close.validate(details)
    if broker.trading_base != TRADING_PAPER or details["experiment_id"] != exp.experiment_id():
        raise ValueError("paper source and matching experiment required")
    symbol, date = details["symbol"], details["date"]
    valuation = details.get("valuation_date", date)
    kind = verified_close.kind(symbol)
    owner = exp.acquire_executor(table, key=REPORTER_KEY) if apply else None
    if apply and not owner:
        raise RuntimeError("reporter lease busy")
    try:
        config = exp.get(table, "CONFIG", "settings")
        if not config or symbol not in config["universe"]:
            raise ValueError("unknown experiment or symbol")
        token = exp.digest([table.name, config, details])
        if apply and confirmation != token:
            raise ValueError("review the exact evidence with --check first")
        result = dict(symbol=symbol, date=date, valuation_date=valuation,
                      adjusted_close=details["adjusted_close"], confirmation=token)
        previous = exp.get(table, kind, date)
        if previous:
            if previous["evidence"] != details or previous["config_hash"] != exp.digest(config):
                raise ValueError("conflicting verified close already recorded")
            return dict(result, status="recorded")
        first = exp.first(table, "RUN", required="books")
        if not first or date < first["date"] or valuation > exp.today():
            raise ValueError("date outside started experiment")
        if exp.get(table, "LEDGER", valuation):
            raise ValueError("valuation already frozen")
        sessions = {r["date"]: exp.session(r) for r in broker.calendar(date, valuation)}
        if sorted(sessions) != sorted({date, valuation}) or exp.now() < sessions[valuation].close:
            raise ValueError("require a closed session and at most one adjacent prior close")
        if valuation != date and not exp.get(table, "LEDGER", date):
            raise ValueError("prior-only review requires a previously valued session")
        span = (dt.date.fromisoformat(exp.today()) - dt.date.fromisoformat(date)).days + 25
        bars = broker.daily_bars(symbol, limit=span, adjustment="all", feed="iex")
        if not bars or any(str(b["t"])[:10] == date for b in bars):
            raise ValueError("empty source history or existing bar, review provider data")
        if not apply:
            return dict(result, status="preview")
        record = dict(evidence=details, config_hash=exp.digest(config),
                      recorded_at=exp.now().isoformat())
        item = dict(exp._key(kind, date), payload=json.dumps(record, sort_keys=True))
        # A lost lease or concurrent valuation invalidates the reviewed insert.
        table.meta.client.transact_write_items(TransactItems=[
            {"ConditionCheck": dict(TableName=table.name, Key=REPORTER_KEY,
                                    ConditionExpression="#owner = :owner AND #expires > :now",
                                    ExpressionAttributeNames={"#owner": "owner", "#expires": "expires"},
                                    ExpressionAttributeValues={":owner": owner, ":now": int(time.time()) + 30})},
            {"ConditionCheck": dict(TableName=table.name, Key=exp._key("LEDGER", valuation),
                                    ConditionExpression="attribute_not_exists(pk)")},
            {"Put": dict(TableName=table.name, Item=item, ConditionExpression="attribute_not_exists(pk)")},
        ])
        return dict(result, status="recorded")
    finally:
        if owner:
            exp.release_executor(table, owner, key=REPORTER_KEY)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path, help="private verified close JSON")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="read the calendar, price source and state")
    mode.add_argument("--apply", metavar="CONFIRMATION", help="save the reviewed evidence under lease")
    args = parser.parse_args()
    details = json.loads(args.evidence.read_text(encoding="utf-8"))
    verified_close.validate(details)
    if not args.check and args.apply is None:
        print("Valid close format only. No services contacted.")
        return
    if not all((runtime.env(k) or "").strip() for k in ("TABLE_NAME", "EXPERIMENT_ID")):
        parser.error("explicit TABLE_NAME and EXPERIMENT_ID required")
    print(json.dumps(verify_close(runtime.get_table(), runtime.get_alpaca(), details,
                                  apply=args.apply is not None, confirmation=args.apply)))


if __name__ == "__main__":
    main()

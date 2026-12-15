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


def _check_correction(old, details, valuation):
    """An unused entry may be replaced by a new one that names it."""
    if (details.get("corrects") != old["reference"] or details["reference"] == old["reference"]
            or old.get("valuation_date", old["date"]) != valuation):
        raise ValueError("conflicting verified close already recorded. To replace an unused entry, "
                         "use a new reference and name the recorded one in corrects")


def verify_close(table, broker, details, *, apply=False, confirmation=None):
    """Review or record one absent close. Corrections are possible until it is valued."""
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
        stored = table.get_item(Key=exp._key(kind, date), ConsistentRead=True).get("Item")
        previous = json.loads(stored["payload"]) if stored else None
        if previous:
            if previous["config_hash"] != exp.digest(config):
                raise ValueError("conflicting verified close already recorded")
            if previous["evidence"] == details:
                return dict(result, status="recorded")
            _check_correction(previous["evidence"], details, valuation)
            result["replaces"] = previous["evidence"]["adjusted_close"]
        elif "corrects" in details:
            raise ValueError("no recorded close to correct")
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
        result["nearby_closes"] = verified_close.nearby_closes(
            bars, date, details["adjusted_close"], details.get("large_move_reason"))
        if not apply:
            return dict(result, status="preview")
        record = dict(evidence=details, config_hash=exp.digest(config),
                      recorded_at=exp.now().isoformat())
        item = dict(exp._key(kind, date), payload=json.dumps(record, sort_keys=True))
        evidence = [{"Put": dict(TableName=table.name, Item=item,
                                 ConditionExpression="attribute_not_exists(pk)")}]
        if previous:
            # Swap in the correction only if the reviewed entry is still the
            # stored one, and keep that entry as a separate audit record.
            evidence[0]["Put"].update(ConditionExpression="#payload = :old",
                                      ExpressionAttributeNames={"#payload": "payload"},
                                      ExpressionAttributeValues={":old": stored["payload"]})
            archive = exp._key(verified_close.replaced_kind(symbol), f"{date}#{exp.digest(previous)}")
            evidence.append({"Put": dict(TableName=table.name, Item=dict(archive, payload=stored["payload"]),
                                         ConditionExpression="attribute_not_exists(pk)")})
        # A lost lease or concurrent valuation invalidates the reviewed write.
        table.meta.client.transact_write_items(TransactItems=[
            {"ConditionCheck": dict(TableName=table.name, Key=REPORTER_KEY,
                                    ConditionExpression="#owner = :owner AND #expires > :now",
                                    ExpressionAttributeNames={"#owner": "owner", "#expires": "expires"},
                                    ExpressionAttributeValues={":owner": owner, ":now": int(time.time()) + 30})},
            {"ConditionCheck": dict(TableName=table.name, Key=exp._key("LEDGER", valuation),
                                    ConditionExpression="attribute_not_exists(pk)")},
            *evidence,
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

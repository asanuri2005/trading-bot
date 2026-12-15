"""Review or record an independently documented paper share adjustment."""
import argparse
from decimal import Decimal
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from executor_handler import PAPER_ENDPOINT, broker_positions
from shared import experiment as exp, runtime, state


def validate(details):
    rows = details if isinstance(details, list) else [details]
    if not 1 <= len(rows) <= 98:
        raise ValueError("supply one to 98 related entries")
    for row in rows:
        _validate_entry(row)
        if any(row[k] != rows[0][k] for k in ("symbol", "experiment_id", "operator")):
            raise ValueError("adjustments must share the symbol, experiment and reviewer")
    return rows


def _validate_entry(details):
    fields = {"experiment_id", "symbol", "delta", "before", "reason", "operator", "reference"}
    if not isinstance(details, dict):
        raise ValueError("expected one adjustment record")
    if details.get("reason") == "reversal":
        fields.add("reverses")
    if (set(details) != fields
            or not all(isinstance(v, str) and 0 < len(v) <= 256 and v.strip() == v
                       for v in details.values())
            or not re.fullmatch(r"[A-Z][A-Z0-9.-]*", details["symbol"])
            or details["reason"] not in {"corporate_action", "transfer", "reversal"}):
        raise ValueError("invalid adjustment or missing evidence")
    for key in ("before", "delta"):
        if not re.fullmatch(r"-?(?:[0-9]{1,16}(?:\.[0-9]{1,9})?|\.[0-9]{1,9})", details[key]):
            raise ValueError("use decimal strings with up to nine fractional digits")
    before, delta = Decimal(details["before"]), Decimal(details["delta"])
    if not delta or before < 0 or before + delta < 0:
        raise ValueError("zero change or negative position")


def adjust_position(table, broker, details, *, apply=False, confirmation=None):
    """Bind a private preview to the exact table, account, experiment and proposed change."""
    rows = validate(details)
    if broker.trading_base != PAPER_ENDPOINT or rows[0]["experiment_id"] != exp.experiment_id():
        raise ValueError("paper endpoint and matching experiment required")
    owner = exp.acquire_executor(table) if apply else None
    if apply and not owner:
        raise RuntimeError("executor lease busy")
    try:
        scope = state.scope(broker.account())
        symbol = rows[0]["symbol"]
        if broker.open_orders() != []:
            raise ValueError("reconcile open orders first")
        quantity = broker_positions(broker).get(symbol, Decimal(0))
        if state.scope(broker.account()) != scope:
            raise ValueError("account changed during review")
        token = exp.digest([table.name, scope, details, str(quantity.normalize())])
        if apply and confirmation != token:
            raise ValueError("review the exact adjustment with --check before applying")
        entries = state.adjust_many(table, scope, rows, broker_qty=quantity, owner=owner, preview=not apply)
        return dict(status="recorded" if "created_at" in entries[0] else "preview",
                    symbol=symbol, entries=len(entries), before=str(entries[0]["before"]),
                    after=str(entries[-1]["before"] + entries[-1]["delta"]),
                    broker_qty=str(quantity), confirmation=token)
    finally:
        if owner:
            exp.release_executor(table, owner)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path, help="private local adjustment JSON")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="read paper broker and table, then preview")
    mode.add_argument("--apply", metavar="CONFIRMATION", help="record the exact reviewed preview under lease")
    args = parser.parse_args()
    details = json.loads(args.evidence.read_text(encoding="utf-8"))
    validate(details)
    if not args.check and args.apply is None:
        print("Valid adjustment format only. No services contacted.")
        return
    if not all((runtime.env(k) or "").strip() for k in ("TABLE_NAME", "EXPERIMENT_ID")):
        parser.error("explicit TABLE_NAME and EXPERIMENT_ID required")
    result = adjust_position(runtime.get_table(), runtime.get_alpaca(), details,
                             apply=args.apply is not None, confirmation=args.apply)
    print(json.dumps(result))


if __name__ == "__main__":
    main()

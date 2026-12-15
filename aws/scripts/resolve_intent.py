"""Operator-only paper intent recovery. See docs/OWNERSHIP.md before use."""
import argparse
import datetime as dt
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from executor_handler import PAPER_ENDPOINT, broker_positions
from shared import experiment as exp, runtime, state


def validate(details):
    required = {"symbol", "date", "client_order_id", "operator", "reference"}
    if (not isinstance(details, dict) or set(details) != required
            or not all(isinstance(v, str) and 0 < len(v) <= 256 and v.strip() == v
                       for v in details.values())):
        raise ValueError("supply exact intent details, reviewer and evidence reference")
    if dt.date.fromisoformat(details["date"]).isoformat() != details["date"]:
        raise ValueError("invalid session date")


def resolve(table, broker, details, *, apply=False):
    """A lookup miss alone never constitutes evidence of nonacceptance."""
    validate(details)
    if broker.trading_base != PAPER_ENDPOINT:
        raise ValueError("paper endpoint required")
    owner = exp.acquire_executor(table) if apply else None
    if apply and not owner:
        raise RuntimeError("executor lease busy")
    try:
        scope = state.scope(broker.account())
        date, symbol, client = (details[k] for k in ("date", "symbol", "client_order_id"))
        existing = state.find_order(table, scope, date, client)
        if existing:
            if (existing["status"] != "not_accepted"
                    or any(existing.get(k) != v for k, v in details.items())):
                raise ValueError("existing order or conflicting evidence")
        else:
            work = state._get(table, f"WORK#{scope}", symbol)
            if (not work or work.get("order_id") or work["date"] != date
                    or work["client_order_id"] != client):
                raise ValueError("no matching unresolved intent")
        if broker.order_by_client_id(client) is not None or broker.open_orders() != []:
            raise ValueError("broker order found or unavailable, use normal reconciliation")
        if broker_positions(broker).get(symbol, 0) != state.positions(table, scope).get(symbol, 0):
            raise ValueError("broker quantity differs from confirmed holdings")
        if state.scope(broker.account()) != scope:
            raise ValueError("account changed during reconciliation")
        if not apply:
            return "preview"
        lease = table.get_item(Key=exp.LEASE_KEY, ConsistentRead=True).get("Item", {})
        if lease.get("owner") != owner or lease.get("expires", 0) <= time.time() + 30:
            raise RuntimeError("lease expired or too close to expiry")
        return state.close_unaccepted(table, scope, details, operator=details["operator"],
                                      reference=details["reference"])["status"]
    finally:
        if owner:
            exp.release_executor(table, owner)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path, help="private, independently verified JSON record")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="read paper broker and state without changes")
    mode.add_argument("--apply", action="store_true",
                      help="attest independent confirmation and record nonacceptance under lease")
    args = parser.parse_args()
    details = json.loads(args.evidence.read_text(encoding="utf-8"))
    validate(details)
    if not (args.apply or args.check):
        print("Valid evidence format only. No services contacted.")
        return
    if not all((runtime.env(k) or "").strip() for k in ("TABLE_NAME", "EXPERIMENT_ID")):
        parser.error("explicit TABLE_NAME and EXPERIMENT_ID required")
    print(resolve(runtime.get_table(), runtime.get_alpaca(), details, apply=args.apply))


if __name__ == "__main__":
    main()

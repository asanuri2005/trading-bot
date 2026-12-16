"""Immutable attempt snapshots. Later order evidence is joined only by scoped run.

Do not expose account keys, client IDs, broker IDs or exception bodies here.
A signed residual always refers to the original plan, including after a retry.
"""
from decimal import Decimal
import json
import time
import uuid

from shared import experiment as exp, state


def session_attempts(table, scope, date, run_id):
    """Return the effective result and newest attempt for this exact run.

    Query only the requested session, newest first. Preserve the latest
    paper execution even when followed by a duplicate or a dry preview.
    """
    latest = interrupted = skipped_paper = preview = None
    partition = f"EXEC#{scope}#{exp.experiment_id()}"
    for item in state._query(table, partition, prefix=date + "#"):
        row = json.loads(item["payload"])
        if row.get("run_id") != run_id or row["date"] != date:
            continue
        latest = latest or row
        if row["status"] == "executed" and row.get("dry_run") is False:
            return row, latest
        if row["status"] == "preview" and row.get("dry_run") is True:
            preview = preview or row
        if row.get("dry_run") is False:
            # A preview cannot satisfy a real paper invocation. Prefer an
            # interrupted batch with order evidence over an empty skip.
            skipped_paper = skipped_paper or row
            if any(r["status"] in state.ORDER_STATUSES or r["status"] == "pending"
                   for r in row.get("symbols", [])):
                interrupted = interrupted or row
    return interrupted or skipped_paper or preview or latest, latest


def _evidence(table, scope, date, run_id):
    orders = {o["symbol"]: o for o in state.day_orders(table, scope, date)
              if o["run_id"] == run_id}
    uncertain = {i["symbol"]: i for i in state.unresolved_intents(table, scope)
                 if i["run_id"] == run_id and i["date"] == date}
    return orders, uncertain


def _refresh(row, orders, uncertain):
    symbol = row["symbol"]
    if symbol in uncertain:
        intent = uncertain[symbol]
        row.update(status="pending", reason="submission unconfirmed" if not intent["escalated"]
                   else "unconfirmed submission requires operator review",
                   lookup_attempts=int(intent["attempts"]), age_seconds=int(intent["age_seconds"]),
                   filled_qty=None, residual_qty=None)
    elif symbol in orders:
        order = orders[symbol]
        filled = order["filled_qty"] * (1 if order["side"] == "buy" else -1)
        difference = row["proposed_qty"]
        residual = Decimal(str(difference)) - filled if difference is not None else None
        status = order["status"] if order["status"] in state.ORDER_STATUSES else "unknown"
        reason = ("operator confirmed order was not accepted" if status == "not_accepted"
                  else f"broker {status}")
        row.update(status=status, filled_qty=float(filled),
                   residual_qty=float(residual) if residual is not None else None,
                   fill_updated_at=order["updated_at"], decision_price=float(order["price"]),
                   reason=reason + (" with remaining difference" if residual else ""))


def blocked_exits(table, scope):
    return sorted(item["sk"] for item in state._query(table, f"EXIT#{scope}"))


class Attempt:
    """Collect local decisions even for skipped or interrupted executions."""

    def __init__(self, table, date, dry_run):
        self.table, self.date, self.dry_run = table, date, dry_run
        self.scope = self.plan = self.held = self.verified_after = None
        self.actions, self.buffered, self.small_trims = [], {}, set()

    def _rows(self, run, reason):
        plan = self.plan or {}
        dry = self.dry_run
        orders, uncertain = ({}, {}) if dry else _evidence(
            self.table, self.scope, self.date, run["run_id"])
        actions = {a["symbol"]: a for a in self.actions}
        active = {name: b for name, b in run.get("books", {}).items() if not b.get("buy_and_hold")}
        rows = []
        for symbol in run["config"]["universe"]:
            action = actions.get(symbol, {})
            target = plan.get("desired", {}).get(symbol)
            held = plan.get("held", self.held)
            initial = float(held.get(symbol, 0)) if held is not None else None
            delta = None if target is None or initial is None else float(
                Decimal(str(target)) - Decimal(str(initial)))
            deferred = plan.get("deferred", {}).get(symbol) or action.get("waiting")
            if "blocked" in action:
                status, why = "blocked", action["blocked"]
            elif deferred:
                status, why = "deferred", deferred
            elif action.get("dry_run"):
                status, why = "preview", "dry run only"
            elif reason:
                status, why = "skipped", reason
            elif delta:
                status, why = "unchanged", "below minimum adjustment or share increment"
            else:
                status, why = "unchanged", "already at target"
            contributions = {}
            for book, decision in active.items():
                lot = plan.get("lots", {}).get(book, {}).get(symbol)
                weight = decision.get("weights", {}).get(symbol)
                contributions[book] = lot["shares"] if lot else 0 if weight == 0 else None
            row = dict(symbol=symbol, contributions=contributions, target_qty=target,
                       held_qty=initial, proposed_qty=delta, risk_reducing=delta < 0 if delta is not None else None,
                       decision_price=plan.get("prices", {}).get(symbol),
                       buffered_usd=self.buffered.get(symbol), filled_qty=None if dry or not plan else 0,
                       residual_qty=delta, status=status, reason=why, ts=exp.now().isoformat())
            _refresh(row, orders, uncertain)
            rows.append(row)
        return rows

    def save(self, result):
        reason = result.get("skipped")
        run = exp.get(self.table, "RUN", self.date)
        stamp = exp.now().isoformat()
        key = f"{self.date}#{time.time_ns():020d}#{uuid.uuid4().hex}"
        record = dict(date=self.date, run_id=(run or {}).get("run_id"), dry_run=self.dry_run,
                      ts=stamp, reason=reason, symbols=[], blocked_exits=[],
                      status="skipped" if reason else "preview" if self.dry_run else "executed")
        if not self.scope:
            # Out-of-window schedule candidates and lock contention must not
            # displace the real, account-scoped result.
            exp.put_once(self.table, "SKIP", key, record)
            return
        if run and run.get("run_id"):
            _, previous = session_attempts(self.table, self.scope, self.date, run["run_id"])
            same = previous and previous["dry_run"] == self.dry_run
            if same and not self.plan and previous["symbols"]:
                record["symbols"] = previous["symbols"]
                if not self.dry_run:
                    evidence = _evidence(self.table, self.scope, self.date, run["run_id"])
                    for row in record["symbols"]:
                        _refresh(row, *evidence)
            else:
                record["symbols"] = self._rows(run, reason)
        exits = [r["symbol"] for r in record["symbols"]
                 if r["risk_reducing"] and r["reason"] == "exceeds MAX_ORDER_USD"]
        if exits:
            print(json.dumps(dict(event="blocked_exit", symbols=exits, dry_run=self.dry_run)))
        if not self.dry_run:
            for symbol in exits:
                self.table.put_item(Item=dict(pk=f"EXIT#{self.scope}", sk=symbol, ts=stamp))
            # A skipped or unpriced retry cannot clear an outstanding alert.
            if self.plan and self.verified_after is not None:
                for symbol in blocked_exits(self.table, self.scope):
                    target = self.plan["desired"].get(symbol)
                    if target is None:
                        continue
                    actual = self.verified_after.get(symbol, 0)
                    # A fresh, deliberate minimum-size skip retires an older
                    # trim alert only if holdings still match the preflight.
                    below_minimum = (symbol in self.small_trims and target > 0
                                     and actual == self.held.get(symbol))
                    if actual <= Decimal(str(target)) or below_minimum:
                        self.table.delete_item(Key=dict(pk=f"EXIT#{self.scope}", sk=symbol))
            exits = blocked_exits(self.table, self.scope)
        record["blocked_exits"] = exits
        exp.put_once(self.table, f"EXEC#{self.scope}", key, record)


def summary(table, scope, run, refreshed):
    """Safe snapshot plus current scoped fills, never a rewrite of the plan."""
    empty = dict(dry_run=None, status="unavailable", reason="no verified execution record",
                 ts=None, symbols=[], blocked_exits=None, unresolved_submissions=None)
    if scope:
        empty.update(blocked_exits=blocked_exits(table, scope),
                     unresolved_submissions=len(state.unresolved_intents(table, scope)))
    if run.get("no_trade"):
        return dict(empty, status="no_trade", reason="no timely decision")
    if not scope:
        return empty
    effective, latest = session_attempts(table, scope, run["date"], run.get("run_id"))
    if not effective:
        return empty
    fields = ("dry_run", "status", "reason", "ts")
    result = {k: effective[k] for k in (*fields, "symbols", "blocked_exits")}
    if latest is not effective:
        result["latest_attempt"] = {k: latest.get(k) for k in fields}
    result["unresolved_submissions"] = empty["unresolved_submissions"]
    result["blocked_exits"] = sorted(set(result["blocked_exits"] + empty["blocked_exits"]))
    if not effective["dry_run"]:
        orders, uncertain = _evidence(table, scope, run["date"], run["run_id"])
        for row in result["symbols"]:
            _refresh(row, orders, uncertain)
            row["stale"] = not refreshed
    return result

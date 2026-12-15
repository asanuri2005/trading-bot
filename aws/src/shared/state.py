"""Paper broker evidence. All active writers hold the shared executor lease.

Within an account/experiment scope, WORK contains at most one outstanding
intent per symbol, ORDERS contains broker observations by day and client ID,
and HOLD contains signed net fills per symbol plus immutable adjustments.
Legacy unscoped rows have no authority over this state.
"""
from __future__ import annotations

import datetime as dt
import time
from decimal import Decimal

from shared import experiment as exp
from shared.alpaca import REFUSAL_STATUSES, numeric_code

TERMINAL_ORDER_STATUSES = {"filled", "canceled", "expired", "rejected", "replaced", "not_accepted"}
ORDER_STATUSES = TERMINAL_ORDER_STATUSES | {
    "new", "partially_filled", "done_for_day", "pending_cancel", "pending_replace",
    "accepted", "pending_new", "accepted_for_bidding", "stopped", "suspended", "calculated",
}


def scope(account):
    """Key from the authenticated paper account. Never publish the key or the ID."""
    account_id = account.get("id")
    if not isinstance(account_id, str) or not account_id.strip():
        raise ValueError("paper account identity unavailable")
    return exp.digest(["paper", account_id, exp.experiment_id()])


def _get(table, pk, sk):
    return table.get_item(Key={"pk": pk, "sk": sk}, ConsistentRead=True).get("Item")


def _query(table, pk, limit=None, *, prefix=None):
    """Read an active partition or a bounded slice of recent order history."""
    from boto3.dynamodb.conditions import Key

    args = dict(KeyConditionExpression=Key("pk").eq(pk), ConsistentRead=True,
                ScanIndexForward=False)
    if prefix:
        args["KeyConditionExpression"] &= Key("sk").begins_with(prefix)
    while limit is None or limit > 0:
        if limit is not None:
            args["Limit"] = limit
        page = table.query(**args)
        for item in page.get("Items", []):
            yield item
            if limit is not None:
                limit -= 1
                if not limit:
                    return
        if not page.get("LastEvaluatedKey"):
            return
        args["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def positions(table, scope):
    """Signed broker fills plus explicitly documented transfers or adjustments."""
    totals = {}
    for item in _query(table, f"HOLD#{scope}"):
        symbol = item["symbol"]
        totals[symbol] = totals.get(symbol, Decimal(0)) + item["delta"]
    return {s: q for s, q in totals.items() if q}


def migration_preview(table, scope, broker_positions, approved_symbols):
    """Read-only comparison against a supplied holdings export. No broker I/O."""
    return compare_positions(positions(table, scope), broker_positions, approved_symbols)


def compare_positions(confirmed, broker_positions, approved_symbols):
    """Compare two offline quantity mappings without assigning ownership."""
    rows = []
    for symbol in sorted(set(confirmed) | set(broker_positions)):
        broker = Decimal(str(broker_positions.get(symbol, 0)))
        managed = Decimal(str(confirmed.get(symbol, 0)))
        if not managed.is_finite() or not broker.is_finite() or managed < 0:
            raise ValueError("invalid position quantity")
        rows.append(dict(symbol=symbol, broker=str(broker), confirmed=str(managed),
                         difference=str(broker-managed), approved=symbol in approved_symbols,
                         status="matched" if broker == managed else "quarantine"))
    return rows


def _commit_adjustment(table, scope, owner, entry, *related):
    """Commit all evidence or none, fenced against lease loss or new work."""
    checks = [
        {"ConditionCheck": dict(TableName=table.name, Key=exp.LEASE_KEY,
                                ConditionExpression="#owner = :owner AND #expires > :now",
                                ExpressionAttributeNames={"#owner": "owner", "#expires": "expires"},
                                ExpressionAttributeValues={":owner": owner, ":now": int(time.time()) + 30})},
        {"ConditionCheck": dict(TableName=table.name, Key=dict(pk=f"WORK#{scope}", sk=entry["symbol"]),
                                ConditionExpression="attribute_not_exists(pk)")},
    ]
    puts = [{"Put": dict(TableName=table.name, Item=row, ConditionExpression="attribute_not_exists(pk)")}
            for row in (entry, *related)]
    table.meta.client.transact_write_items(TransactItems=checks + puts)


def adjust(table, scope, symbol, delta, reference, *, reason="transfer", operator=None,
           owner=None, before=None, broker_qty=None, reverses=None, preview=False):
    """Single-entry form of the same reviewed, leased correction procedure."""
    change = dict(symbol=symbol, delta=delta, reference=reference, reason=reason,
                  operator=operator, before=before, reverses=reverses)
    return adjust_many(table, scope, [change], broker_qty=broker_qty, owner=owner, preview=preview)[0]


def adjust_many(table, scope, changes, *, broker_qty, owner=None, preview=False):
    """Validate a sequence for one symbol against one final broker observation."""
    if not preview:
        lease = table.get_item(Key=exp.LEASE_KEY, ConsistentRead=True).get("Item", {})
        if not owner or lease.get("owner") != owner or lease.get("expires", 0) <= time.time() + 30:
            raise RuntimeError("executor lease missing, expired or too close to expiry")
    if not 1 <= len(changes) <= 98 or broker_qty is None:
        raise ValueError("invalid adjustment count or missing broker quantity")
    symbol, operator = changes[0]["symbol"], changes[0]["operator"]
    observed = Decimal(str(broker_qty))
    if not observed.is_finite() or observed < 0:
        raise ValueError("invalid broker quantity")
    entries, references, reversed_refs = [], set(), set()
    after = None
    retire_transfer = False
    for change in changes:
        reference, reason = change["reference"], change["reason"]
        reverses = change.get("reverses")
        if (not all(isinstance(v, str) and v.strip() for v in (reference, operator, symbol))
                or change["symbol"] != symbol or change["operator"] != operator
                or reason not in {"transfer", "corporate_action", "reversal"}
                or (reason == "reversal") != bool(reverses) or change.get("before") is None
                or reference in references):
            raise ValueError("conflicting adjustments or missing evidence")
        references.add(reference)
        before, delta = (Decimal(str(change[k])) for k in ("before", "delta"))
        if (not before.is_finite() or not delta.is_finite() or not delta
                or min(before, before + delta) < 0 or (after is not None and before != after)):
            raise ValueError("invalid or discontinuous adjustment quantity")
        after = before + delta
        entry = dict(pk=f"HOLD#{scope}", sk=f"ADJUST#{reference}", delta=delta, before=before,
                     symbol=symbol, reason=reason, reference=reference, operator=operator,
                     broker_qty=observed)
        if len(changes) == 1 and reason == "transfer":
            retire_transfer = True
        if reverses:
            original = _get(table, entry["pk"], f"ADJUST#{reverses}")
            if (not original or original["symbol"] != symbol or original["delta"] != -delta
                    or reverses in reversed_refs):
                raise ValueError("reversal must offset one existing adjustment")
            retire_transfer = len(changes) == 1 and original["reason"] == "transfer"
            reversed_refs.add(reverses)
            entry["reverses"] = reverses
        entries.append(entry)

    # A single transfer out may retire attribution while shares remain at
    # the broker. Every multi-entry correction must reconcile in full.
    if observed != after and not (retire_transfer and after == 0 and observed == entries[0]["before"]):
        raise ValueError("adjustment does not reconcile to broker quantity")
    if len(entries) > 1:
        group = exp.digest(entries)
        for index, entry in enumerate(entries):
            entry.update(adjustment_group=group, sequence=index)
    existing = [_get(table, row["pk"], row["sk"]) for row in entries]
    if any(existing):
        if not all(old and all(old.get(k) == v for k, v in row.items())
                   for old, row in zip(existing, entries)):
            raise ValueError("adjustment reference already used")
        return existing
    if next(_query(table, f"WORK#{scope}", limit=1), None):
        raise ValueError("resolve outstanding orders before adjusting holdings")
    if positions(table, scope).get(symbol, 0) != entries[0]["before"]:
        raise ValueError("confirmed quantity changed")
    if reversed_refs and any(i.get("reverses") in reversed_refs for i in _query(table, f"HOLD#{scope}")):
        raise ValueError("adjustment already reversed")
    if not preview:
        stamp = dt.datetime.now(dt.timezone.utc).isoformat()
        for entry in entries:
            entry["created_at"] = stamp
        _commit_adjustment(table, scope, owner, *entries)
    return entries


def day_orders(table, scope, date):
    return _query(table, f"ORDERS#{scope}", prefix=date + "#")


def find_order(table, scope, date, client_id):
    return _get(table, f"ORDERS#{scope}", f"{date}#{client_id}")


def put_intent(table, scope, client_id, symbol, side, qty, price, run_id, date):
    """Reserve the symbol before POST. A missing response never permits another POST."""
    qty, price = Decimal(str(qty)), Decimal(str(price))
    if (side not in {"buy", "sell"} or not qty.is_finite() or qty <= 0
            or not price.is_finite() or price <= 0 or not client_id):
        raise ValueError("invalid order intent")
    if find_order(table, scope, date, client_id):
        raise ValueError("existing order for client ID")
    if side == "sell" and qty > positions(table, scope).get(symbol, 0):
        raise ValueError("cannot sell an unconfirmed quantity")
    net = _get(table, f"HOLD#{scope}", f"FILLS#{symbol}")
    intent = dict(pk=f"WORK#{scope}", sk=symbol, client_order_id=client_id,
                  symbol=symbol, side=side, qty=qty, price=price, run_id=run_id, date=date,
                  prior_net=net["delta"] if net else Decimal(0),
                  created_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                  attempts=0, age_seconds=0, escalated=False)
    try:
        table.put_item(Item=intent, ConditionExpression="attribute_not_exists(pk)")
    except Exception as exc:
        if not exp._condition_failed(exc):
            raise
        raise ValueError("outstanding order for symbol") from exc
    return intent


def unresolved_intents(table, scope):
    return [i for i in _query(table, f"WORK#{scope}") if not i.get("order_id")]


def close_unaccepted(table, scope, intent, *, http_status=None, broker_code=None,
                     operator=None, reference=None):
    """Seal an exact client ID under the lease without manufacturing a broker fill.

    Record the reason first. If cleanup fails, refresh_orders resumes from
    this terminal record. A later invocation cannot reuse this client ID.
    """
    if http_status is None:
        if not all(isinstance(v, str) and v.strip() for v in (operator, reference)):
            raise ValueError("operator and independent evidence required")
        evidence = dict(status="not_accepted", operator=operator, reference=reference)
    else:
        if http_status not in REFUSAL_STATUSES:
            raise ValueError("ambiguous submission response")
        evidence = dict(status="rejected", http_status=http_status)
        if (code := numeric_code(broker_code)) is not None:
            evidence["broker_code"] = code
    symbol, client_id, date = intent["symbol"], intent["client_order_id"], intent["date"]
    active = _get(table, f"WORK#{scope}", symbol)
    existing = find_order(table, scope, date, client_id)
    if existing:
        if (existing.get("order_id") or existing["symbol"] != symbol
                or any(existing.get(k) != v for k, v in evidence.items())):
            raise ValueError("conflicting order or resolution evidence")
        if active and active["client_order_id"] == client_id:
            _apply_observation(table, scope, active, existing)
        return existing
    if (not active or active["client_order_id"] != client_id or active["date"] != date
            or active.get("order_id") or active.get("filled_qty")):
        raise ValueError("no matching unconfirmed intent")
    record = dict(active, pk=f"ORDERS#{scope}", sk=f"{date}#{client_id}",
                  submitted_at=active["created_at"], updated_at=exp.now().isoformat(),
                  filled_qty=Decimal(0), **evidence)
    table.put_item(Item=record, ConditionExpression="attribute_not_exists(pk)")
    _apply_observation(table, scope, active, record)
    return record


def observe(table, scope, intent, order):
    """Validate the observation before applying its cumulative filled quantity.

    Write evidence first, then the absolute net fill balance, and close WORK
    last. On interruption, replay from the saved pre-order balance is safe.
    A completed order can never reapply its balance over a later order.
    """
    symbol, client_id = intent["symbol"], intent["client_order_id"]
    previous = find_order(table, scope, intent["date"], client_id)
    active = _get(table, f"WORK#{scope}", symbol)
    if not active or active["client_order_id"] != client_id:
        if previous and previous["status"] in TERMINAL_ORDER_STATUSES:
            return previous
        raise ValueError("no scoped order intent")
    if previous and previous["status"] in TERMINAL_ORDER_STATUSES:
        _apply_observation(table, scope, active, previous)
        return previous
    if (active["date"] != intent["date"] or not order.get("id") or not order.get("status")
            or any(active[k] != order.get(k) for k in ("client_order_id", "symbol", "side"))
            or active["qty"] != Decimal(str(order["qty"]))):
        raise ValueError("broker order does not match scoped intent")
    filled = Decimal(str(order["filled_qty"]))
    if (not filled.is_finite() or not 0 <= filled <= active["qty"]
            or (order["status"] == "filled" and filled != active["qty"])
            or (previous and (previous["order_id"] != order["id"]
                              or previous["filled_qty"] > filled))):
        raise ValueError("inconsistent broker fill")
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    record = dict(active, pk=f"ORDERS#{scope}", sk=f"{active['date']}#{client_id}",
                  order_id=order["id"], status=order["status"], updated_at=now,
                  submitted_at=str(order.get("submitted_at") or active["created_at"]),
                  filled_qty=filled)
    if order.get("filled_avg_price") is not None:
        record["filled_avg_price"] = Decimal(str(order["filled_avg_price"]))
    table.put_item(Item=record)
    _apply_observation(table, scope, active, record)
    return record


def _apply_observation(table, scope, active, record):
    """Resume an interrupted write using durable evidence, including terminal orders."""
    symbol, filled = active["symbol"], record["filled_qty"]
    if filled:
        signed = filled if active["side"] == "buy" else -filled
        table.put_item(Item=dict(pk=f"HOLD#{scope}", sk=f"FILLS#{symbol}", symbol=symbol,
                                 delta=active["prior_net"] + signed,
                                 updated_at=record["updated_at"],
                                 client_order_id=active["client_order_id"]))
    # Persist unfinished reductions before retiring WORK, including a
    # partial fill whose remainder expired or was canceled during refresh.
    if (active["side"] == "sell" and filled < active["qty"]
            and record["status"] in {"rejected", "expired", "canceled", "not_accepted"}):
        table.put_item(Item=dict(pk=f"EXIT#{scope}", sk=symbol, reason=record["status"],
                                 ts=record["updated_at"]))
    if record["status"] in TERMINAL_ORDER_STATUSES:
        table.delete_item(Key={"pk": active["pk"], "sk": active["sk"]},
                          ConditionExpression="client_order_id = :client",
                          ExpressionAttributeValues={":client": active["client_order_id"]})
    else:
        active.update(order_id=record["order_id"], status=record["status"], filled_qty=filled)
        table.put_item(Item=active)


def refresh_orders(alpaca, table, scope):
    """Look up active work only. Escalate after 3 attempts or 15 minutes."""
    # Take the small active set before deleting terminal work during iteration.
    for intent in list(_query(table, f"WORK#{scope}")):
        saved = find_order(table, scope, intent["date"], intent["client_order_id"])
        if saved and saved["status"] in TERMINAL_ORDER_STATUSES:
            _apply_observation(table, scope, intent, saved)
            continue
        if saved and intent.get("filled_qty") != saved["filled_qty"]:
            _apply_observation(table, scope, intent, saved)
        if intent.get("order_id"):
            order = alpaca.order(intent["order_id"])
        else:
            now = dt.datetime.now(dt.timezone.utc)
            age = max(0, int((now - dt.datetime.fromisoformat(intent["created_at"])).total_seconds()))
            attempts = int(intent["attempts"]) + 1
            intent.update(last_lookup_at=now.isoformat(), attempts=attempts, age_seconds=age,
                          escalated=attempts >= 3 or age >= 900)
            table.put_item(Item=intent)
            order = alpaca.order_by_client_id(intent["client_order_id"])
        if order:
            observe(table, scope, intent, order)


# Legacy records are retained for offline history and compatibility fixtures.
def _scan_all(table) -> list[dict]:
    items, kwargs = [], {"ConsistentRead": True}
    while True:
        resp = table.scan(**kwargs)
        items += resp.get("Items", [])
        last = resp.get("LastEvaluatedKey")
        if not last:
            return items
        kwargs["ExclusiveStartKey"] = last


def _trade_records(table):
    """One observation per broker order, including older timestamp-keyed rows.

    Alpaca can revise submitted_at after acceptance, so the broker order ID,
    not that timestamp, is the stable identity. Legacy rows are kept but not
    published as additional fills.
    """
    def priority(item):
        return (item["sk"] == "latest", float(item.get("filled_qty", 0)),
                str(item.get("status", "")) in TERMINAL_ORDER_STATUSES,
                str(item.get("updated_at", item["sk"])))

    records = {}
    for item in _scan_all(table):
        if not str(item.get("pk", "")).startswith(("TRADE#", "ORDER#")):
            continue
        if item.get("order_id"):
            identity = str(item["order_id"])
        elif str(item["pk"]).startswith("ORDER#"):
            identity = str(item["pk"])
        else:  # a legacy TRADE# row with no order ID is its own record
            identity = str((item["pk"], item["sk"]))
        previous = records.get(identity)
        if previous is None or priority(item) > priority(previous):
            records[identity] = item
    return [dict(i, sk=str(i.get("submitted_at", i["sk"]))) for i in records.values()]


def get_trades(table, limit: int = 50, *, scope=None) -> list[dict]:
    if scope is None:
        trades = _trade_records(table)
    else:
        recent = list(_query(table, f"ORDERS#{scope}", limit))
        if recent and len(recent) == limit:
            # Within a session the key is a stable client ID, not submission time.
            # Finish just the boundary day before selecting the newest records.
            boundary = recent[-1]["date"]
            recent = [i for i in recent if i["date"] != boundary]
            recent.extend(day_orders(table, scope, boundary))
        trades = [dict(i, sk=i["submitted_at"]) for i in recent]
    return sorted(trades, key=lambda i: str(i["sk"]), reverse=True)[:limit]


def pending_trades(table, scope=None):
    if scope is not None:
        return [i for i in _query(table, f"WORK#{scope}") if i.get("order_id")]
    return [i for i in _trade_records(table)
            if str(i.get("status", "")) not in TERMINAL_ORDER_STATUSES and i.get("order_id")]


# --------------------------------------------------------- legacy snapshots
def get_snaps(table, strategy: str) -> list[dict]:
    return sorted(_query(table, f"SNAP#{strategy}"), key=lambda i: str(i["sk"]))

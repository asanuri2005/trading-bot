"""Explicit target decisions, scoped evidence and retry invariants."""
from decimal import Decimal
import os
import unittest
from unittest.mock import patch

import test_pipeline as pipeline
from shared import experiment as exp, state
import executor_handler as executor


class ExecutionCase(unittest.TestCase):
    def setUp(self):
        case = pipeline.PipelineTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.table, self.broker = case.table, case.broker
        assets = patch.object(self.broker, "asset", side_effect=lambda s: dict(
            symbol=s, status="active", tradable=True, fractionable=True))
        clock = patch.object(exp, "now", side_effect=lambda: pipeline.local("15:45"))
        clock.start()
        self.addCleanup(clock.stop)
        assets.start()
        self.addCleanup(assets.stop)

    @property
    def scope(self):
        return state.scope(self.broker.account())

    def batch(self, *weights):
        run = dict(run_id=exp.today(), ts=pipeline.local("15:40").isoformat(),
                   cutoff=pipeline.local("15:40").isoformat(), earliest_fill=pipeline.local("15:45").isoformat(),
                   config=dict(universe=list("ABCD"), budget=12000),
                   books={str(i): dict(weights={s: w.get(s, 0) for s in "ABCD"},
                                       buy_and_hold=False) for i, w in enumerate(weights)})
        return exp.put_once(self.table, "RUN", exp.today(), run)

    def hold(self, symbol, shares):
        self.broker.pos[symbol] = Decimal(str(shares))
        pipeline.seed_position(self.table, self.scope, symbol, shares, "initial-" + symbol)


class DecisionTests(ExecutionCase):
    def test_outage_saves_deferrals_even_if_nothing_can_trade(self):
        self.batch({"A": .2})
        self.hold("A", 5)
        with patch.object(self.broker, "latest_trades", side_effect=TimeoutError):
            self.assertIn("skipped", executor._execute())
        self.assertFalse(any(a.get("side") for a in executor._execute()["actions"]))

    def test_changed_weight_with_no_price_preserves_carried_lot_only(self):
        run = self.batch({"A": .2}, {"A": .1})
        old = {"0": {"A": {"weight": .1, "shares": 50}}}
        plan = executor.make_plan(run, exp.today(), {"B": 20}, {"A": "missing"},
                                  {"lots": old}, {"A"})
        self.assertEqual(plan["carried"], old)
        self.assertNotIn("A", plan["desired"])
        self.assertTrue(all("A" not in lots for lots in plan["lots"].values()))

    def deferred(self, dry):
        self.batch({"A": .2, "B": .1})
        self.hold("A", 110)
        with patch.dict(os.environ, DRY_RUN=str(dry)):
            with patch.object(self.broker, "latest_trades", return_value={"B": self.broker.latest_trade("B")}):
                first = executor._execute()
            self.assertTrue(any(a["symbol"] == "B" and a.get("side") == "buy" for a in first["actions"]))
            retry = executor._execute()
            self.assertFalse(any(a["symbol"] == "A" and a.get("side") for a in retry["actions"]))
            plan = exp.get(self.table, executor.plan_kind(self.scope, dry), exp.today())
            self.assertEqual(plan["deferred"]["A"], "missing/stale execution price")
            self.assertNotIn("A", plan["desired"])
            with patch.object(exp, "today", return_value="2026-08-11"):
                self.batch({"A": .2, "B": .1})
                action = next(a for a in executor._execute()["actions"] if a["symbol"] == "A")
                self.assertEqual((action["side"], action["qty"]), ("buy", 10))
                executor._execute()
        self.assertEqual(len(self.broker.orders), 0 if dry else 2)

    def test_preview_retry_does_not_exit_110(self):
        self.deferred(True)

    def test_partial_batch_retry_does_not_exit_110(self):
        self.deferred(False)

    def test_changed_and_missing_contributor_freeze_whole_symbol(self):
        self.batch({"A": .2}, {"A": .1})
        self.hold("A", 110)
        old = {"0": {"A": {"weight": .1, "shares": 50}}}
        exp.put_once(self.table, executor.plan_kind(self.scope, True), "2026-08-07", dict(date="2026-08-07", lots=old))
        with patch.object(executor, "size_lots", return_value={"0": {"A": {"weight": .2, "shares": 120}}}):
            executor._execute()
        plan = exp.get(self.table, executor.plan_kind(self.scope, True), exp.today())
        self.assertIn("A", plan["deferred"])
        self.assertNotIn("A", plan["desired"])
        self.assertEqual(plan["carried"]["0"]["A"]["shares"], 50)
        self.assertFalse(any(a.get("side") for a in executor._execute()["actions"]))

    def test_legacy_zero_ambiguous_but_explicit_exit_exact(self):
        run = self.batch({"A": .2, "B": 0})
        self.hold("A", 110)
        self.hold("B", ".123456789")
        old = exp.put_once(self.table, "PREVIEW", exp.today(),
                           dict(run_id=run["run_id"], desired={"A": 0, "B": 0}))
        actions = executor._execute()["actions"]
        self.assertTrue(any(a["symbol"] == "A" and a.get("waiting") for a in actions))
        self.assertEqual(exp.get(self.table, "PREVIEW", exp.today()), old)
        with patch.dict(os.environ, DRY_RUN="false"):
            executor._execute()
        self.assertEqual(self.broker.pos["B"], Decimal(0))


class OwnershipTests(ExecutionCase):
    def test_removed_verified_ticker_requires_disposition(self):
        self.batch({})
        self.hold("OLD", 3)
        self.assertIn("removed", executor._execute()["skipped"])

    def test_offline_migration_report(self):
        from migration_preview import preview
        rows = preview({"broker": {"A": "3", "B": ".4"}, "confirmed": {"A": "2"}}, ["A"])
        self.assertEqual([row["status"] for row in rows], ["quarantine", "quarantine"])
        self.assertEqual(Decimal(rows[0]["difference"]), 1)
        self.assertFalse(rows[1]["approved"])

    def test_legacy_unrelated_holding_not_adopted(self):
        self.batch({})
        self.table.put_item(Item=dict(pk="INTENT#old", sk="latest", reconciled=True, symbol="OLD"))
        self.broker.pos = {"OLD": 3}
        self.assertIn("unmanaged", executor._execute()["skipped"])

    def test_mismatch_or_fraction_never_authorizes_exit(self):
        self.batch({})
        self.hold("A", 10)
        for qty in ("10.00001", "11", "0", ".1"):
            self.broker.pos["A"] = Decimal(qty)
            self.assertIn("unmanaged", executor._execute()["skipped"])

    def test_same_day_different_experiment_or_account(self):
        self.batch({})
        self.hold("A", 10)
        with patch.dict(os.environ, EXPERIMENT_ID="second"):
            self.batch({})
            self.assertIn("unmanaged", executor._execute()["skipped"])
        with patch.object(self.broker, "account", return_value=dict(self.broker.account(), id="other")):
            self.assertIn("unmanaged", executor._execute()["skipped"])

    def test_timeout_before_acceptance_requires_reconciliation(self):
        self.batch({"A": .2})
        with patch.dict(os.environ, DRY_RUN="false"):
            with patch.object(self.broker, "submit_order", side_effect=TimeoutError):
                with self.assertRaises(TimeoutError):
                    executor._execute()
            for _ in range(3):
                self.assertIn("uncertain", executor._execute()["skipped"])
        self.assertFalse(self.broker.orders)

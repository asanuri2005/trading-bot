"""Public snapshot contract. All source services here are in-memory fakes."""
import json
import unittest
from unittest.mock import patch

import test_pipeline as pipeline
from test_pipeline import exp, reporter_handler, state


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.case = pipeline.PipelineTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.table = self.case.table
        self.broker = self.case.broker

    def report(self):
        reporter_handler.lambda_handler({}, None)
        return json.loads(self.case.objects["data.json"])

    def test_v3_retains_books_and_signals_and_exposes_fallback_timing(self):
        with patch.object(self.broker, "latest_trades", return_value={
                s: {"p": 20, "t": "2026-08-10T19:39:00Z"} for s in "ABC"}):
            self.case.signal()
        run = exp.get(self.table, "RUN", exp.today())
        self.case.execute()
        data = self.report()
        self.assertEqual(data["schema_version"], 3)
        self.assertEqual(len(data["strategies"]), self.case.books)
        self.assertEqual(data["missing_inputs"], ["D"])
        self.assertEqual(data["prior_close_symbols"], list("ABCD"))
        self.assertEqual(data["late_symbols"], [])
        self.assertEqual(data["decision_at"], run["ts"])
        for field in ("cutoff", "earliest_fill", "input_at", "latest_input_at", "signal_timing"):
            self.assertEqual(data[field], run[field])
        self.assertTrue(data["execution"]["dry_run"])
        row = next(r for r in data["execution"]["symbols"] if r["symbol"] == "D")
        self.assertEqual(len(row["contributions"]), self.case.books - 1)
        self.assertNotIn("buy_and_hold", row["contributions"])
        self.assertIsNone(row["filled_qty"])
        self.assertFalse(data["trades"])
        self.assertNotIn(self.case.scope, json.dumps(data))
        self.assertIsNone(data["prior_target_date"])
        self.assertTrue(all(t["previous_weight"] is None for t in data["targets"]))
        self.assertEqual(run, exp.get(self.table, "RUN", exp.today()))

    def test_held_decision_reports_original_prices_and_input_times(self):
        with patch.object(self.broker, "latest_trade", return_value=dict(
                p=19.30, t=pipeline.local("15:39").isoformat())):
            self.case.signal()
        first = exp.get(self.table, "RUN", exp.today())
        self.report()
        with patch.object(exp, "today", return_value="2026-08-11"):
            missing = self.broker.bars["B"].pop(-2)
            self.case.signal()
            self.broker.bars["B"].insert(-1, missing)
            held = exp.get(self.table, "RUN", exp.today())
            data = self.report()
        self.assertEqual(held["targets"], first["targets"])
        for record in (held, data):
            self.assertEqual(record["held_from"], first["date"])
            self.assertEqual(record["held_decision_at"], first["ts"])
            self.assertEqual(record["input_at"], first["input_at"])
            self.assertEqual(record["latest_input_at"], first["latest_input_at"])
            self.assertEqual(record["signal_timing"], "held")
        self.assertEqual(data["decision_at"], held["ts"])
        self.assertEqual(data["late_symbols"], ["B"])
        self.assertEqual({t["price"] for t in data["targets"]}, {19.30})
        self.assertNotIn("member_votes", json.dumps(data))

    def test_previous_weight_is_keyed_by_book_and_symbol_across_a_gap(self):
        with patch.object(exp, "today", return_value="2026-08-07"):
            first = self.case.signal()["targets"]
        data = self.report()
        self.assertTrue(data["no_trade"])
        self.assertIsNone(data["decision_at"])
        self.assertFalse(data["targets"])
        with patch.object(exp, "today", return_value="2026-08-11"):
            self.case.signal()
            data = self.report()
        self.assertEqual(data["prior_target_date"], "2026-08-07")
        original = {(t["strategy"], t["symbol"]): t["weight"] for t in first}
        self.assertIn(0, original.values())
        self.assertEqual(original, {(t["strategy"], t["symbol"]): t["previous_weight"]
                                    for t in data["targets"]})

    def test_invalid_equity_and_account_outage_do_not_break_valuation(self):
        self.case.signal()
        for equity in ("NaN", "Infinity", None, "unavailable"):
            with self.subTest(equity=equity), patch.object(self.broker, "account",
                    return_value={"id": "private-account", "equity": equity}):
                data = self.report()
                self.assertIsNone(data["account"]["equity"])
                self.assertTrue(data["account"]["unavailable"])
                self.assertNotIn("private-account", json.dumps(data))
        self.table.put_item(Item=dict(pk=f"EXIT#{self.case.scope}", sk="A"))
        self.assertEqual(self.report()["execution"]["blocked_exits"], ["A"])
        with patch.object(self.broker, "account", side_effect=TimeoutError("secret body")):
            data = self.report()
        self.assertIsNone(data["orders_refreshed_at"])
        self.assertFalse(data["orders_refreshed"])
        self.assertIsNone(data["trades"])
        self.assertIsNone(data["execution"]["blocked_exits"])
        self.assertIsNone(data["execution"]["unresolved_submissions"])
        self.assertEqual(self.report()["execution"]["blocked_exits"], ["A"])
        self.assertNotIn("secret body", json.dumps(data))
        self.assertEqual(len(data["strategies"]), self.case.books)

    def test_pending_trade_keeps_decision_price_without_inventing_a_fill(self):
        self.case.signal()
        run = exp.get(self.table, "RUN", exp.today())
        intent = state.put_intent(self.table, self.case.scope, "private-client", "A", "buy",
                                  "2.125", "19.95", run["run_id"], exp.today())
        order = dict(id="private-order", client_order_id="private-client", symbol="A",
                     side="buy", qty="2.125", filled_qty="0", status="new",
                     filled_avg_price=None, submitted_at=run["earliest_fill"])
        self.broker.orders.append(order)
        state.observe(self.table, self.case.scope, intent, order)
        data = self.report()
        trade, = data["trades"]
        self.assertEqual(trade["filled_qty"], 0)
        self.assertIsNone(trade["price"])
        self.assertEqual(trade["decision_price"], 19.95)
        order.update(filled_qty="0.125", status="partially_filled", filled_avg_price="20.05")
        later = self.report()
        trade, = later["trades"]
        self.assertEqual((trade["filled_qty"], trade["price"], trade["decision_price"]),
                         (0.125, 20.05, 19.95))
        for private in ("private-order", "private-client", "paper-fixture", self.case.scope):
            self.assertNotIn(private, json.dumps(later))

    def test_internal_fields_in_decisions_and_ledger_are_not_published(self):
        self.case.signal()
        self.report()
        # Simulate future, non-public metadata on internal records.
        for kind in ("RUN", "LEDGER"):
            record = exp.get(self.table, kind, exp.today())
            if kind == "RUN":
                record["targets"][0]["debug"] = "private-target"
                record["input_at"]["private-symbol"] = "private-input"
            else:
                next(iter(record["books"].values()))["internal"] = "private-book"
            self.table.items[(kind + "#test", exp.today())]["payload"] = json.dumps(record)
        self.assertNotIn("private-", json.dumps(self.report()))

    def test_signal_omissions_are_public_and_never_excuse_a_missing_mark(self):
        missing = self.broker.bars["B"].pop(-10)["t"][:10]
        self.case.signal()
        self.broker.bars["A"].pop(-2)
        with self.assertRaisesRegex(ValueError, "valuation blocked"):
            self.report()
        self.assertIsNone(exp.get(self.table, "LEDGER", exp.today()))
        self.broker.bars["A"] = self.broker.bars["D"]
        self.assertEqual(self.report()["dropped_history_dates"], {missing: ["B"]})

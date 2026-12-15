"""From eight simulated decisions to one combined paper account."""
from decimal import Decimal
import os
from unittest.mock import patch

from test_execution import ExecutionCase
import test_pipeline as pipeline
from shared import experiment as exp, runtime, state
import executor_handler as executor


class OutcomeTests(ExecutionCase):
    def test_in_window_market_halt_is_visible_in_scoped_summary(self):
        self.day()
        self.broker.open = False
        executor._execute()
        self.assertEqual(self.summary()["reason"], "market closed")
        self.assertEqual(self.summary()["status"], "skipped")

    def test_no_trade_still_reports_previous_unresolved_work(self):
        self.day()
        state.put_intent(self.table, self.scope, "private", "A", "buy", 1, 20,
                         "prior", "2026-08-07")
        self.table.put_item(Item=dict(pk=f"EXIT#{self.scope}", sk="EXIT"))
        self.run_record = dict(date=exp.today(), no_trade=True)
        summary = self.summary()
        self.assertEqual(summary["unresolved_submissions"], 1)
        self.assertEqual(summary["blocked_exits"], ["EXIT"])
        self.assertFalse(summary["symbols"])

    def test_resolved_exit_clears_alert_only_after_verified_fill(self):
        self.day()
        with patch.dict(os.environ, DRY_RUN="false"):
            executor._execute()
            self.assertEqual(self.summary()["blocked_exits"], ["EXIT"])
            # The price fell far enough to fit the unchanged limit.
            latest = self.broker.latest_trade
            with patch.object(self.broker, "latest_trade", side_effect=lambda s:
                              dict(latest(s), p=15 if s == "EXIT" else 20)):
                executor._execute()
        result = self.summary()
        row = next(r for r in result["symbols"] if r["symbol"] == "EXIT")
        self.assertEqual(row["filled_qty"], -300)
        self.assertEqual(row["residual_qty"], 0)
        self.assertFalse(result["blocked_exits"])

    def test_unrecognized_broker_status_cannot_be_public_copy(self):
        self.day()
        self.broker.fill = "unexpected private response"
        with patch.dict(os.environ, DRY_RUN="false"):
            executor._execute()
        self.assertNotIn("private response", str(self.summary()))

    def test_skip_before_plan_preserves_unknown_exposure(self):
        self.day()
        with patch.object(self.broker, "open_orders", return_value=[{}]):
            executor._execute()
        result = self.summary()
        self.assertIn("open orders", result["reason"])
        for row in result["symbols"]:
            self.assertIsNone(row["target_qty"])
            self.assertIsNone(row["filled_qty"])
            self.assertEqual(row["status"], "skipped")

    def day(self):
        symbols = ["A", "EXIT", "LATE", "FILL", "CASH"] + [f"X{i:02}" for i in range(45)]
        approved = patch.object(runtime, "get_watchlist", return_value=sorted(symbols))
        approved.start()
        self.addCleanup(approved.stop)
        settings = patch.dict(os.environ, MAX_ORDER_USD="5000")
        settings.start()
        self.addCleanup(settings.stop)
        self.hold("EXIT", 300)
        self.broker.cash = 1000
        weights = [
            {s: .2 for s in ["A", *symbols[5:9]]}, {s: .2 for s in ["A", *symbols[9:13]]},
            {s: .02 for s in symbols}, {"CASH": .1}, {}, {}, {}, {s: .02 for s in symbols}]
        books = {str(i): dict(weights={s: w.get(s, 0) for s in symbols}, buy_and_hold=i == 7)
                 for i, w in enumerate(weights)}
        # The exit example has a genuine zero target across all active books.
        books["2"]["weights"]["EXIT"] = 0
        batch = dict(date=exp.today(), run_id="day", config=dict(universe=sorted(symbols),
                     strategies=list(books), budget=12000), books=books,
                     cutoff=pipeline.local("15:40").isoformat(), ts=pipeline.local("15:40").isoformat(),
                     earliest_fill=pipeline.local("15:45").isoformat())
        self.run_record = exp.put_once(self.table, "RUN", exp.today(), batch)

    def summary(self):
        from shared import execution
        return execution.summary(self.table, self.scope, self.run_record, True)

    def test_overlap_caps_cash_deferred_and_immutable_preview(self):
        self.day()
        trade = self.broker.latest_trade
        with patch.object(self.broker, "latest_trade", side_effect=lambda s: (
                {"p": 20, "t": pipeline.local("15:00").isoformat()} if s == "LATE" else trade(s))):
            executor._execute()
        result = self.summary()
        self.assertTrue(result["dry_run"])
        rows = {r["symbol"]: r for r in result["symbols"]}
        self.assertEqual(len(rows), 50)
        self.assertEqual(rows["A"]["target_qty"], 252)
        self.assertEqual(rows["A"]["buffered_usd"], 5140.8)
        self.assertEqual(sum(rows["A"]["contributions"].values()), 252)
        self.assertNotIn("7", rows["A"]["contributions"])
        self.assertEqual(rows["A"]["status"], "blocked")
        self.assertEqual(rows["EXIT"]["buffered_usd"], 6120)
        self.assertEqual(rows["EXIT"]["proposed_qty"], -300)
        self.assertTrue(rows["EXIT"]["risk_reducing"])
        self.assertEqual(result["blocked_exits"], ["EXIT"])
        self.assertIn("cash", rows["CASH"]["reason"])
        self.assertEqual(rows["LATE"]["status"], "deferred")
        self.assertIsNone(rows["LATE"]["target_qty"])
        self.assertEqual(rows["FILL"]["status"], "preview")
        self.assertIsNone(rows["FILL"]["filled_qty"])
        self.assertTrue(all(r["ts"] and r["reason"] for r in rows.values()))
        executor._execute()
        self.assertEqual(self.summary()["symbols"], result["symbols"])
        self.assertFalse(self.broker.orders)

    def test_partial_then_completed_preserves_decision_even_after_skipped_retry(self):
        self.day()
        self.broker.fill = "partially_filled"
        with patch.dict(os.environ, DRY_RUN="false"):
            executor._execute()
            order = next(o for o in self.broker.orders if o["symbol"] == "FILL")
            self.assertIn("open orders", executor._execute()["skipped"])
            result = self.summary()
            self.assertEqual(result["status"], "executed")
            self.assertEqual(result["latest_attempt"]["status"], "skipped")
            self.assertIn("open orders", result["latest_attempt"]["reason"])
            row = next(r for r in result["symbols"] if r["symbol"] == "FILL")
            self.assertEqual(row["held_qty"], 0)
            self.assertEqual(row["filled_qty"], 1)
            self.assertEqual(row["residual_qty"], 11)
            self.assertEqual(row["status"], "partially_filled")
            self.assertEqual(result["blocked_exits"], ["EXIT"])
            order.update(status="filled", filled_qty=Decimal("12"), filled_avg_price="20.2")
            state.refresh_orders(self.broker, self.table, self.scope)
            row = next(r for r in self.summary()["symbols"] if r["symbol"] == "FILL")
            self.assertEqual(row["filled_qty"], 12)
            self.assertEqual(row["residual_qty"], 0)
            self.assertEqual(row["decision_price"], 20)
            self.assertEqual(row["status"], "filled")
            self.assertEqual(len([o for o in self.broker.orders if o["symbol"] == "FILL"]), 1)

    def test_failed_acceptance_unavailable_fills_and_no_trade(self):
        self.day()
        with patch.dict(os.environ, DRY_RUN="false"), patch.object(
                self.broker, "submit_order", side_effect=TimeoutError("private payload")):
            with self.assertRaises(TimeoutError):
                executor._execute()
            result = self.summary()
            self.assertEqual(result["unresolved_submissions"], 1)
            self.assertNotIn("private payload", str(result))
            self.assertTrue(any(r["status"] == "pending" and r["filled_qty"] is None
                                for r in result["symbols"]))
        self.run_record = dict(date=exp.today(), no_trade=True)
        self.assertEqual(self.summary()["status"], "no_trade")

    def test_preview_and_duplicate_do_not_hide_executed_paper_evidence(self):
        self.day()
        self.table.page_size = 1
        with patch.dict(os.environ, DRY_RUN="false"):
            executor._execute()
        original = self.summary()
        self.assertEqual(original["status"], "executed")
        self.assertTrue(any(row["filled_qty"] for row in original["symbols"]))
        executor._execute()
        summary = self.summary()
        self.assertFalse(summary["dry_run"])
        self.assertEqual(summary["status"], "executed")
        self.assertEqual(summary["latest_attempt"]["status"], "preview")
        self.assertEqual(summary["symbols"], original["symbols"])
        self.broker.open = False
        executor._execute()
        self.assertEqual(self.summary()["symbols"], original["symbols"])
        self.assertEqual(self.summary()["latest_attempt"]["reason"], "market closed")

    def test_preview_does_not_conceal_paper_attempt_with_uncertain_acceptance(self):
        self.day()
        with patch.dict(os.environ, DRY_RUN="false"), patch.object(
                self.broker, "submit_order", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                executor._execute()
        executor._execute()
        result = self.summary()
        self.assertFalse(result["dry_run"])
        self.assertTrue(any(r["status"] == "pending" for r in result["symbols"]))

    def test_expired_and_canceled_reductions_keep_unfilled_residual_alerted(self):
        from shared import execution
        for status, fill in (("expired", "0"), ("canceled", "0"), ("canceled", "1.25")):
            with self.subTest(status=status, fill=fill), patch.dict(
                    os.environ, EXPERIMENT_ID=f"sale-{status}-{fill}"):
                self.hold("A", 4)
                intent = state.put_intent(self.table, self.scope, "x", "A", "sell", 4, 20, "run", exp.today())
                order = dict(id="oid", client_order_id="x", symbol="A", side="sell", qty="4",
                             filled_qty=fill, status=status)
                state.observe(self.table, self.scope, intent, order)
                self.assertEqual(execution.blocked_exits(self.table, self.scope), ["A"])
                self.assertEqual(state.positions(self.table, self.scope)["A"], 4 - Decimal(fill))
                buy = state.put_intent(self.table, self.scope, "y", "B", "buy", 4, 20, "run", exp.today())
                state.observe(self.table, self.scope, buy, dict(order, id="other", side="buy",
                              symbol="B", client_order_id="y", filled_qty=0))
                self.assertEqual(execution.blocked_exits(self.table, self.scope), ["A"])

    def test_refused_trim_clears_only_on_verified_below_minimum_paper_decision(self):
        from shared import execution
        self.hold("A", 6)
        self.batch({"A": .005})  # three shares
        self.broker.fill = "rejected"
        with patch.dict(os.environ, DRY_RUN="false"):
            executor._execute()
        self.assertEqual(execution.blocked_exits(self.table, self.scope), ["A"])
        with patch.object(exp, "today", return_value="2026-08-11"):
            self.batch({"A": .0098})  # 5.88 shares, a $2.40 reduction
            executor._execute()
            self.assertEqual(execution.blocked_exits(self.table, self.scope), ["A"])
            with patch.dict(os.environ, DRY_RUN="false"):
                result = executor._execute()
            self.assertIn("minimum", result["actions"][0]["waiting"])
            self.assertEqual(execution.blocked_exits(self.table, self.scope), [])
            self.assertEqual(state.positions(self.table, self.scope)["A"], 6)
            self.assertEqual(len(self.broker.orders), 1)

    def test_small_full_exit_and_missing_quotes_do_not_clear_alerts(self):
        from shared import execution
        self.hold("A", ".12")
        self.batch({})
        self.broker.fill = "expired"
        with patch.dict(os.environ, DRY_RUN="false"):
            executor._execute()
            with patch.object(self.broker, "latest_trades", return_value={}):
                executor._execute()
        self.assertEqual(execution.blocked_exits(self.table, self.scope), ["A"])

    def test_verified_fractional_trim_below_quantity_step_also_retires_old_alert(self):
        from shared import execution
        self.hold("A", "3.00001")
        self.batch({"A": .005})
        self.table.put_item(Item=dict(pk=f"EXIT#{self.scope}", sk="A", reason="rejected"))
        with patch.dict(os.environ, DRY_RUN="false"):
            result = executor._execute()
        self.assertIn("increment", result["actions"][0]["waiting"])
        self.assertEqual(execution.blocked_exits(self.table, self.scope), [])
        self.assertEqual(state.positions(self.table, self.scope)["A"], Decimal("3.00001"))
        self.assertFalse(self.broker.orders)

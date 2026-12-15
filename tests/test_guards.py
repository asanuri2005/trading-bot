"""Guard changes in account state, eligibility and time before simulated POST."""
from decimal import Decimal
import json
import os
from unittest.mock import patch

from test_execution import ExecutionCase, exp, executor, pipeline, state
from shared.alpaca import Alpaca


class GuardTests(ExecutionCase):
    def test_prior_fill_consumes_cash_during_reconciliation(self):
        self.batch({"A": .005, "B": .005})
        self.broker.cash = 100
        self.broker.fill = "new"
        intent = state.put_intent(self.table, self.scope, "old", "A", "buy",
                                  3, 20, "old-run", "2026-08-07")
        order = self.broker.submit_order("A", Decimal(3), "buy", "old")
        state.observe(self.table, self.scope, intent, order)

        def delayed_fill(order_id):
            order.update(status="filled", filled_qty=3, filled_avg_price=20)
            self.broker.pos["A"] = 3
            self.broker.cash = 40
            return order

        with patch.object(self.broker, "order", side_effect=delayed_fill):
            result = executor._execute()
        self.assertIn("cash", result["actions"][0]["blocked"])

    def test_account_identity_change_and_cash_increase(self):
        self.batch({"A": .005})
        account = self.broker.account()
        with patch.object(self.broker, "account", side_effect=[account, dict(account, id="other")]):
            self.assertIn("account", executor._execute()["skipped"])
        with patch.object(self.broker, "account", side_effect=[dict(account, cash=1), account]):
            self.assertIn("cash", executor._execute()["actions"][0]["blocked"])

    def test_fractional_target_never_rounded_to_exit_on_retry(self):
        self.batch({"A": .0005})
        self.hold("A", 1)
        self.assertEqual(executor._execute()["actions"][0]["qty"], .7)
        with patch.object(self.broker, "asset", return_value=dict(
                status="active", tradable=True, fractionable=False)):
            action = executor._execute()["actions"][0]
        self.assertIn("fractional", action["blocked"])
        self.assertNotIn("side", action)

    def test_quote_expires_during_client_order_lookup(self):
        self.batch({"A": .005})
        now = [pipeline.local("15:45")]

        def wait(client_id):
            now[0] = pipeline.local("15:45:02")

        with patch.dict(os.environ, DRY_RUN="false"), patch.object(
                exp, "now", side_effect=lambda: now[0]), patch.object(
                self.broker, "latest_trade", return_value=dict(
                    p=20, t=pipeline.local("15:30:01").isoformat())), patch.object(
                self.broker, "order_by_client_id", side_effect=wait):
            result = executor._execute()
        self.assertIn("stale", result["actions"][0]["blocked"])
        self.assertFalse(self.broker.orders)
        self.assertFalse(state.unresolved_intents(self.table, self.scope))

    def test_no_http_request_if_window_closes_during_pacing(self):
        self.batch({"A": .005})
        now = [pipeline.local("15:59:59")]
        client = Alpaca("fake", "fake")
        with patch.dict(os.environ, DRY_RUN="false"), patch.object(
                exp, "now", side_effect=lambda: now[0]), patch.object(
                client, "_pace", side_effect=lambda: now.__setitem__(0, pipeline.local("16:00"))), \
                patch.object(self.broker, "submit_order", client.submit_order), \
                patch("shared.alpaca.urllib.request.urlopen", side_effect=AssertionError("POST")) as send:
            result = executor._execute()
        send.assert_not_called()
        self.assertIn("window", result["actions"][0]["blocked"])
        self.assertFalse(state.unresolved_intents(self.table, self.scope))

    def test_incomplete_book_or_invalid_weight_never_becomes_an_exit(self):
        run = self.batch({}, {})
        run["config"]["strategies"] = ["0", "1"]
        self.hold("A", 10)
        for books in ({"0": run["books"]["0"]},
                      dict(run["books"], **{"1": dict(weights={"A": -.1}, buy_and_hold=False)}),
                      dict(run["books"], **{"0": {}})):
            self.table.items[("RUN#test", exp.today())]["payload"] = json.dumps(dict(run, books=books))
            with self.subTest(books=books), patch.dict(os.environ, DRY_RUN="false"):
                self.assertIn("batch", executor._execute()["skipped"])
                self.assertFalse(self.broker.orders)

    def test_small_residual_has_reason(self):
        self.batch({"A": .005})
        self.hold("A", "2.9")
        self.assertIn("minimum", executor._execute()["actions"][0]["waiting"])

    def test_small_clock_skew_waits_once_and_rechecks_before_planning(self):
        self.batch({"A": .005})
        now = [pipeline.local("15:45")]
        stamp = pipeline.local("15:45:00.050")

        def advance(seconds):
            self.assertAlmostEqual(seconds, .05)
            now[0] = stamp

        with patch.object(exp, "now", side_effect=lambda: now[0]), patch.object(
                self.broker, "latest_trade", return_value=dict(p=20, t=stamp.isoformat())), patch(
                "time.sleep", side_effect=advance) as pause:
            result = executor._execute()
        pause.assert_called_once()
        self.assertEqual(result["actions"][0]["qty"], 3)

    def test_sub_share_allocation_is_not_an_explicit_exit(self):
        self.batch({"A": .001})
        self.hold("A", 3)
        with patch.object(self.broker, "asset", return_value=dict(
                status="active", tradable=True, fractionable=False)), patch.dict(os.environ, DRY_RUN="false"):
            result = executor._execute()
            action, = result["actions"]
            self.assertIn("below sizing increment", action["waiting"])
            self.assertFalse(self.broker.orders)
            self.assertEqual(self.broker.pos["A"], 3)

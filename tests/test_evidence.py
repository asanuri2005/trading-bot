"""Offline execution evidence, failure recovery and opt-in migration."""
import copy
import datetime as dt
from decimal import Decimal
import os
import unittest
from unittest.mock import patch

import test_pipeline as pipeline
from shared import state


class EvidenceTests(unittest.TestCase):
    day = "2026-08-10"

    def setUp(self):
        self.table = pipeline.Table()
        self.broker = pipeline.Broker()
        self.scope = state.scope({"id": "private-paper-account"})

    def intent(self, client="client", side="buy", qty="2.123456789"):
        return state.put_intent(self.table, self.scope, client, "A", side, qty,
                                "20.123456", "run", self.day)

    def order(self, intent, filled="0.123456789", status="partially_filled"):
        return dict(id="order-" + intent["client_order_id"], status=status, symbol="A",
                    client_order_id=intent["client_order_id"], side=intent["side"],
                    qty=str(intent["qty"]), filled_qty=filled, filled_avg_price="19.98765",
                    submitted_at="2026-08-10T19:45:00Z")

    def test_partial_terminal_sell_and_recovered_price(self):
        intent = self.intent()
        order = self.order(intent)
        self.broker.orders.append(order)
        for _ in range(2):
            state.refresh_orders(self.broker, self.table, self.scope)
            self.assertEqual(state.positions(self.table, self.scope), {"A": Decimal(".123456789")})
            self.assertEqual(state.unresolved_intents(self.table, self.scope), [])
            self.assertEqual(len(state.pending_trades(self.table, self.scope)), 1)
        order.update(status="canceled", filled_qty="1.123456789")
        state.refresh_orders(self.broker, self.table, self.scope)
        self.assertFalse(state.pending_trades(self.table, self.scope))
        saved = state.find_order(self.table, self.scope, self.day, "client")
        self.assertEqual(saved["filled_qty"], Decimal("1.123456789"))
        self.assertEqual(saved["price"], Decimal("20.123456"))
        self.assertEqual(saved["filled_avg_price"], Decimal("19.98765"))
        sell = self.intent("exit", "sell", "1.123456789")
        state.observe(self.table, self.scope, sell, self.order(sell, "1.123456789", "filled"))
        state.observe(self.table, self.scope, intent, order)  # old terminal replay
        self.assertEqual(state.positions(self.table, self.scope), {})
        self.assertEqual(len(state.get_trades(self.table, scope=self.scope)), 2)
        with self.assertRaises(ValueError):
            self.intent()  # completed client id cannot reopen

    def test_interrupted_fill_recovery_is_exactly_once(self):
        intent = self.intent()
        order = self.order(intent, "2.123456789", "filled")
        self.broker.orders.append(order)
        with patch.object(self.table, "delete_item", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                state.observe(self.table, self.scope, intent, order)
        for _ in range(2):
            state.refresh_orders(self.broker, self.table, self.scope)
            self.assertEqual(state.positions(self.table, self.scope), {"A": Decimal("2.123456789")})
        self.assertFalse(state.unresolved_intents(self.table, self.scope))
        self.assertFalse(state.pending_trades(self.table, self.scope))

    def test_interrupted_position_write_recovers_terminal_evidence_without_lookup(self):
        intent = self.intent()
        order = self.order(intent, "2.123456789", "filled")
        write = self.table.put_item

        def crash(Item, **kwargs):
            if Item["pk"].startswith("HOLD#"):
                raise TimeoutError()
            return write(Item=Item, **kwargs)

        with patch.object(self.table, "put_item", side_effect=crash), self.assertRaises(TimeoutError):
            state.observe(self.table, self.scope, intent, order)
        self.assertEqual(state.positions(self.table, self.scope), {})
        with patch.object(self.broker, "order_by_client_id", side_effect=TimeoutError):
            state.refresh_orders(self.broker, self.table, self.scope)
        self.assertEqual(state.positions(self.table, self.scope), {"A": Decimal("2.123456789")})
        self.assertFalse(state.unresolved_intents(self.table, self.scope))

    def test_misses_escalate_without_ownership(self):
        intent = self.intent()
        with self.assertRaises(ValueError):
            self.intent()
        with patch.object(self.broker, "submit_order") as submit:
            for _ in range(3):
                state.refresh_orders(self.broker, self.table, self.scope)
            submit.assert_not_called()
        missing, = state.unresolved_intents(self.table, self.scope)
        self.assertEqual(missing["attempts"], 3)
        self.assertGreaterEqual(missing["age_seconds"], 0)
        self.assertGreaterEqual(dt.datetime.fromisoformat(missing["last_lookup_at"]),
                                dt.datetime.fromisoformat(intent["created_at"]))
        self.assertTrue(missing["escalated"])
        self.assertEqual(state.positions(self.table, self.scope), {})
        self.assertFalse(state.get_trades(self.table, scope=self.scope))

    def test_rejects_foreign_orders_and_regressing_fills(self):
        intent = self.intent()
        initial = self.order(intent)
        for change in ({"symbol": "B"}, {"client_order_id": "alien"}, {"side": "sell"},
                       {"qty": "99"}, {"filled_qty": "4"}, {"status": "filled"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                state.observe(self.table, self.scope, intent, dict(initial, **change))
        self.assertEqual(state.positions(self.table, self.scope), {})
        state.observe(self.table, self.scope, intent, initial)
        for change in ({"id": "foreign"}, {"filled_qty": "0.01"}):
            with self.assertRaises(ValueError):
                state.observe(self.table, self.scope, intent, dict(initial, **change))
        self.assertEqual(state.positions(self.table, self.scope), {"A": Decimal(".123456789")})

    def test_migration_preview_and_reversible_audit(self):
        self.table.put_item(Item=dict(pk="BOTPOS#A", sk="latest", symbol="A", shares=10))
        self.table.put_item(Item=dict(pk="INTENT#legacy", sk="latest", symbol="A"))
        before = copy.deepcopy(self.table.items)
        preview = state.migration_preview(self.table, self.scope, {"A": 10, "OLD": ".4"}, ["A"])
        self.assertEqual([p["status"] for p in preview], ["quarantine", "quarantine"])
        self.assertEqual([p["approved"] for p in preview], [True, False])
        self.assertEqual(before, self.table.items)
        self.assertEqual(state.positions(self.table, self.scope), {})
        for _ in range(2):
            pipeline.seed_position(self.table, self.scope, "A", 10, "verified-transfer")
        with self.assertRaises(ValueError):
            pipeline.seed_position(self.table, self.scope, "A", 9, "verified-transfer")
        with self.assertRaises(ValueError):
            pipeline.seed_position(self.table, self.scope, "A", ".106", "")
        pipeline.seed_position(self.table, self.scope, "A", ".106", "dividend", reason="corporate_action")
        self.assertEqual(state.positions(self.table, self.scope), {"A": Decimal("10.106")})
        pipeline.seed_position(self.table, self.scope, "A", "-.106", "reverse-dividend", reason="reversal", reverses="dividend")
        pipeline.seed_position(self.table, self.scope, "A", -10, "undo-transfer", reason="reversal", reverses="verified-transfer")
        self.assertFalse(state.positions(self.table, self.scope))
        self.assertEqual(len(self.table.items), len(before) + 4)

    def test_scoped_queries_only_and_no_raw_identifiers(self):
        with self.assertRaises(ValueError):
            state.scope({})
        intent = self.intent()
        self.assertNotIn("private-paper-account", str(self.table.items))
        with patch.dict(os.environ, EXPERIMENT_ID="other"):
            second = state.scope({"id": "private-paper-account"})
        with patch.object(self.table, "scan", side_effect=AssertionError("scan")), \
                patch.object(self.broker, "order_by_client_id") as lookup:
            for scope in (second, state.scope({"id": "other"})):
                state.refresh_orders(self.broker, self.table, scope)
                with self.assertRaises(ValueError):
                    state.observe(self.table, scope, intent, self.order(intent))
                self.assertFalse(state.get_trades(self.table, scope=scope))
                self.assertFalse(state.positions(self.table, scope))
                self.assertFalse(state.unresolved_intents(self.table, scope))
            lookup.assert_not_called()

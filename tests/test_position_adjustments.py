"""Operator corrections are isolated, evidence-based and independent of broker orders."""
import copy
from decimal import Decimal
import json
import os
from unittest.mock import patch

import test_pipeline
from test_execution import ExecutionCase, exp, executor, state


class PositionAdjustmentTests(ExecutionCase):
    def setUp(self):
        super().setUp()
        self.broker.pos["A"] = Decimal("0.106")
        self.details = dict(symbol="A", delta="0.106", before="0", experiment_id="test",
                            reason="corporate_action", operator="reviewer", reference="notice-1")

    def run_tool(self, confirmation=None, details=None):
        from aws.scripts.adjust_position import adjust_position
        return adjust_position(self.table, self.broker, details or self.details,
                               apply=confirmation is not None, confirmation=confirmation)

    def test_direct_write_without_lease_is_forbidden(self):
        with self.assertRaisesRegex(RuntimeError, "lease"):
            state.adjust(self.table, self.scope, "A", ".106", "no-lease")
        self.assertEqual(state.positions(self.table, self.scope), {})

    def test_read_only_preview_and_exact_idempotent_dividend(self):
        self.batch({"A": .01})
        self.assertIn("unmanaged", executor._execute()["skipped"])
        before = copy.deepcopy(self.table.items)
        preview = self.run_tool()
        self.assertEqual(preview["after"], "0.106")
        self.assertEqual(self.table.items, before)
        with patch.object(self.broker, "submit_order", side_effect=AssertionError):
            for _ in range(2):
                applied = self.run_tool(preview["confirmation"])
                self.assertEqual(applied["status"], "recorded")
        self.assertEqual(state.positions(self.table, self.scope), {"A": Decimal(".106")})
        entry, = state._query(self.table, f"HOLD#{self.scope}")
        self.assertEqual(entry["operator"], "reviewer")
        self.assertEqual(entry["reference"], "notice-1")
        self.assertEqual(entry["reason"], "corporate_action")
        self.assertEqual(entry["before"], 0)
        self.assertEqual(entry["broker_qty"], Decimal(".106"))
        self.assertNotIn("paper-fixture", str(entry))
        self.assertNotIn("skipped", executor._execute())
        self.assertFalse(self.broker.orders)
        self.assertFalse(self.table.get_item(Key=exp.LEASE_KEY))

    def test_adjustment_fails_closed_on_unsafe_or_stale_evidence(self):
        preview = self.run_tool()
        code = preview["confirmation"]
        for change in ({"reference": ""}, {"operator": " "}, {"reason": "manual"},
                       {"delta": ".105"}, {"delta": "NaN"}, {"delta": .106},
                       {"symbol": "B"}, {"experiment_id": "other"}, {"before": "1"},
                       {"operator": "another"}, {"reason": "reversal"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.run_tool(code, dict(self.details, **change))
        with patch.object(self.broker, "trading_base", "https://elsewhere"), self.assertRaises(ValueError):
            self.run_tool(code)
        with patch.object(self.broker, "open_orders", return_value=[{"symbol": "B"}]), self.assertRaises(ValueError):
            self.run_tool(code)
        actual = self.broker.account()
        with patch.object(self.broker, "account", side_effect=[actual, dict(actual, id="different")]):
            with self.assertRaises(ValueError):
                self.run_tool(code)
        with patch.object(self.broker, "account", return_value=dict(actual, id="different")):
            with self.assertRaises(ValueError):
                self.run_tool(code)
        with self.assertRaises(ValueError):
            self.run_tool("")
        self.broker.pos["A"] = Decimal("0.105")
        with self.assertRaises(ValueError):
            self.run_tool(code)
        self.assertEqual(state.positions(self.table, self.scope), {})
        self.assertFalse(self.table.get_item(Key=exp.LEASE_KEY))

    def test_lease_contention_and_pending_work_cannot_be_bypassed(self):
        code = self.run_tool()["confirmation"]
        owner = exp.acquire_executor(self.table)
        with self.assertRaises(RuntimeError):
            self.run_tool(code)
        self.assertEqual(self.table.get_item(Key=exp.LEASE_KEY)["Item"]["owner"], owner)
        exp.release_executor(self.table, owner)
        state.put_intent(self.table, self.scope, "pending", "B", "buy", 1, 20, "old", exp.today())
        with self.assertRaises(ValueError):
            self.run_tool(code)
        self.assertFalse(state.positions(self.table, self.scope))

    def test_lease_lost_at_commit_cannot_write_or_release_new_owner(self):
        code = self.run_tool()["confirmation"]
        commit = self.table.meta.client.transact_write_items

        def replace_lease(**kwargs):
            self.table.items[("LOCK#paper-executor", "latest")]["owner"] = "other"
            return commit(**kwargs)

        with patch.object(self.table.meta.client, "transact_write_items", side_effect=replace_lease):
            with self.assertRaises(RuntimeError):
                self.run_tool(code)
        self.assertFalse(state.positions(self.table, self.scope))
        self.assertEqual(self.table.get_item(Key=exp.LEASE_KEY)["Item"]["owner"], "other")

    def test_reversal_links_original_and_never_erases_it(self):
        self.run_tool(self.run_tool()["confirmation"])
        self.broker.pos.clear()
        reverse = dict(self.details, reason="reversal", before=".106", delta="-.106",
                       reference="correction-1", reverses="notice-1")
        with self.assertRaises(ValueError):
            self.run_tool(details=dict(reverse, reverses="wrong"))
        self.run_tool(self.run_tool(details=reverse)["confirmation"], reverse)
        self.assertFalse(state.positions(self.table, self.scope))
        rows = list(state._query(self.table, f"HOLD#{self.scope}"))
        self.assertEqual(len(rows), 2)
        self.assertIn("notice-1", [row.get("reverses") for row in rows])
        with self.assertRaises(ValueError):
            self.run_tool(details=dict(self.details, operator="conflicting"))

    def test_transaction_serializes_lease_conditions_and_decimal_evidence(self):
        import boto3
        from botocore.config import Config
        from botocore import UNSIGNED
        from shared import state as records

        table = boto3.resource("dynamodb", region_name="us-east-1", config=Config(signature_version=UNSIGNED),
                               endpoint_url="http://127.0.0.1:9").Table("fixture")
        # Intercept the serialized request inside botocore. No HTTP is allowed.
        with patch.object(table.meta.client._endpoint, "make_request", side_effect=RuntimeError("captured")) as request:
            with self.assertRaisesRegex(RuntimeError, "captured"):
                records._commit_adjustment(table, self.scope, "lease-holder",
                    dict(pk="HOLD#x", sk="ADJUST#notice", symbol="A", delta=Decimal(".106")))
        payload = json.loads(request.call_args.args[1]["body"])
        lease, work, put = payload["TransactItems"]
        values = lease["ConditionCheck"]["ExpressionAttributeValues"]
        self.assertEqual(values[":owner"], {"S": "lease-holder"})
        self.assertIn("N", values[":now"])
        self.assertIn("attribute_not_exists", work["ConditionCheck"]["ConditionExpression"])
        self.assertEqual(put["Put"]["Item"]["delta"], {"N": "0.106"})
        self.assertIn("attribute_not_exists", put["Put"]["ConditionExpression"])

    def test_dividend_on_verified_holding_and_expiring_lease(self):
        test_pipeline.seed_position(self.table, self.scope, "A", 10, "migration")
        self.broker.pos["A"] = Decimal("10.106")
        change = dict(self.details, before="10")
        code = self.run_tool(details=change)["confirmation"]
        with patch.object(exp.time, "time", side_effect=[100, 380]):
            with self.assertRaisesRegex(RuntimeError, "lease"):
                self.run_tool(code, change)
        self.assertEqual(state.positions(self.table, self.scope), {"A": Decimal("10")})
        self.run_tool(code, change)
        self.assertEqual(state.positions(self.table, self.scope), {"A": Decimal("10.106")})
        self.assertEqual(self.broker.orders, [])

    def test_retire_transfer_and_undo_with_broker_unchanged(self):
        test_pipeline.seed_position(self.table, self.scope, "A", ".106", "original")
        old_scope = self.scope
        outgoing = dict(self.details, reason="transfer", before=".106", delta="-.106", reference="out")
        self.run_tool(self.run_tool(details=outgoing)["confirmation"], outgoing)
        self.assertFalse(state.positions(self.table, old_scope))
        with patch.dict(os.environ, EXPERIMENT_ID="destination"):
            incoming = dict(self.details, reason="transfer", experiment_id="destination", reference="in")
            self.run_tool(self.run_tool(details=incoming)["confirmation"], incoming)
            self.assertEqual(state.positions(self.table, self.scope), self.broker.pos)
            undo = dict(incoming, reason="reversal", before=".106", delta="-.106",
                        reference="undo-in", reverses="in")
            self.run_tool(self.run_tool(details=undo)["confirmation"], undo)
            self.assertFalse(state.positions(self.table, self.scope))
        restore = dict(self.details, reason="reversal", reference="undo-out", reverses="out")
        self.run_tool(self.run_tool(details=restore)["confirmation"], restore)
        self.assertEqual(state.positions(self.table, old_scope), self.broker.pos)
        self.assertEqual(self.broker.orders, [])

    def test_dividend_reference_correction_reverses_and_rebooks_atomically(self):
        self.run_tool(self.run_tool()["confirmation"])
        reverse = dict(self.details, reason="reversal", reverses="notice-1", reference="undo-1",
                       delta="-.106", before=".106")
        replace = dict(self.details, reference="correct-notice")
        with self.assertRaises(ValueError):
            self.run_tool(details=reverse)  # no unsupported balance changes
        changes = [reverse, replace]
        before = copy.deepcopy(self.table.items)
        check = self.run_tool(details=changes)
        self.assertEqual(self.table.items, before)
        for _ in range(2):
            self.run_tool(check["confirmation"], changes)
        rows = list(state._query(self.table, f"HOLD#{self.scope}"))
        self.assertEqual(len(rows), 3)
        self.assertEqual({row["reference"] for row in rows}, {"notice-1", "undo-1", "correct-notice"})
        self.assertEqual(state.positions(self.table, self.scope), self.broker.pos)
        with self.assertRaises(ValueError):
            self.run_tool(details=[dict(reverse, reference="undo-2"), dict(replace, reference="other")])

    def test_split_transfer_and_dividend_share_a_verified_final_balance(self):
        self.broker.pos["A"] = Decimal("10.106")
        transfer = dict(self.details, reason="transfer", reference="migration", delta="10")
        dividend = dict(self.details, before="10")
        changes = [transfer, dividend]
        for bad in ({"before": "0"}, {"symbol": "B"}, {"operator": "other"},
                    {"delta": ".105"}, {"reference": "migration"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.run_tool(details=[transfer, dict(dividend, **bad)])
        code = self.run_tool(details=changes)["confirmation"]
        with patch.object(self.table.meta.client, "transact_write_items", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                self.run_tool(code, changes)
        self.assertFalse(state.positions(self.table, self.scope))
        with patch.object(self.table, "transact_write_items", wraps=self.table.transact_write_items) as tx:
            applied = self.run_tool(code, changes)
            self.assertEqual(tx.call_count, 1)
        self.assertEqual(applied["after"], "10.106")
        self.assertEqual(len(list(state._query(self.table, f"HOLD#{self.scope}"))), 2)
        self.assertEqual(state.positions(self.table, self.scope), self.broker.pos)

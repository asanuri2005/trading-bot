"""Offline regressions for broker refusals and operator-confirmed nonacceptance."""
import json
import os
from unittest.mock import patch

from test_execution import ExecutionCase, executor, exp
from shared import execution, state
from shared.alpaca import AlpacaError


class RecoveryTests(ExecutionCase):
    def setUp(self):
        super().setUp()
        self.run_record = dict(self.batch({"A": .1, "B": .1, "C": .1}), date=exp.today())
        self.enterContext(patch.dict(os.environ, DRY_RUN="false"))

    def summary(self):
        return execution.summary(self.table, self.scope, self.run_record, True)

    def test_clear_refusal_continues_batch_and_seals_original_client_id(self):
        original = self.broker.submit_order
        self.broker.cash = 2448  # exactly two buffered buys

        for status in (403, 422, 429):
            with self.subTest(status=status), patch.dict(os.environ, EXPERIMENT_ID=f"case-{status}"):
                self.broker.pos.clear()
                self.broker.orders.clear()
                self.batch({"A": .1, "B": .1, "C": .1})

                def submit(symbol, *args, **kwargs):
                    if symbol == "A":
                        raise AlpacaError("private rejection body", status)
                    return original(symbol, *args, **kwargs)

                with patch.object(self.broker, "submit_order", side_effect=submit) as send:
                    result = executor._execute()
                    self.assertEqual(result["actions"][0]["status"], "rejected")
                    self.assertNotIn("skipped", executor._execute())
                    self.assertEqual(send.call_count, 3)
                self.assertFalse(state.unresolved_intents(self.table, self.scope))
                self.assertEqual([o["symbol"] for o in self.broker.orders], ["B", "C"])
                record, = [o for o in state.day_orders(self.table, self.scope, exp.today())
                           if o["symbol"] == "A"]
                self.assertEqual(record["http_status"], status)
                self.assertEqual(record["status"], "rejected")
                self.assertNotIn("order_id", record)
                self.assertNotIn("private rejection", str(self.table.items))
                row, = [r for r in self.summary()["symbols"] if r["symbol"] == "A"]
                self.assertEqual((row["status"], row["filled_qty"], row["residual_qty"]),
                                 ("rejected", 0, 60))
                with patch.object(exp, "today", return_value="2026-08-11"):
                    self.batch({"A": .1, "B": .1, "C": .1})
                    self.assertNotIn("skipped", executor._execute())
                    self.assertEqual(len(self.broker.orders), 3)

    def test_ambiguous_submission_never_unlocks_or_blindly_retries(self):
        for n, error in enumerate((TimeoutError(), AlpacaError("unknown", 503),
                                   AlpacaError("timed out", 408), AlpacaError("conflict", 409),
                                   AlpacaError("client_order_id must be unique", 422),
                                   json.JSONDecodeError("invalid", "", 0))):
            with self.subTest(error=error), patch.dict(os.environ, EXPERIMENT_ID=f"error-{n}"):
                self.batch({"A": .1, "B": .1})
                with patch.object(self.broker, "submit_order", side_effect=error) as send:
                    with self.assertRaises(type(error)):
                        executor._execute()
                    self.assertIn("uncertain", executor._execute()["skipped"])
                    self.assertEqual(send.call_count, 1)
                self.assertEqual(len(state.unresolved_intents(self.table, self.scope)), 1)
                self.assertFalse(state.get_trades(self.table, scope=self.scope))

    def timeout(self):
        with patch.object(self.broker, "submit_order", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                executor._execute()
        for _ in range(3):
            self.assertIn("uncertain", executor._execute()["skipped"])
        intent, = state.unresolved_intents(self.table, self.scope)
        return dict(symbol="A", date=exp.today(), client_order_id=intent["client_order_id"],
                    operator="reviewer-1", reference="private-evidence-7")

    def resolve(self, details, apply=True):
        from aws.scripts.resolve_intent import resolve
        return resolve(self.table, self.broker, details, apply=apply)

    def test_confirmed_absence_is_audited_idempotent_and_never_resubmitted(self):
        details = self.timeout()
        with patch.object(self.broker, "submit_order") as send:
            self.assertEqual(self.resolve(details, apply=False), "preview")
            self.assertEqual(len(state.unresolved_intents(self.table, self.scope)), 1)
            self.assertEqual(self.resolve(details), "not_accepted")
            self.assertEqual(self.resolve(details), "not_accepted")
            with self.assertRaises(ValueError):
                self.resolve(dict(details, reference="changed"))
            send.assert_not_called()
        self.assertFalse(state.unresolved_intents(self.table, self.scope))
        record, = state.get_trades(self.table, scope=self.scope)
        self.assertEqual(record["attempts"], 3)
        for field, value in details.items():
            self.assertEqual(record[field], value)
        self.assertTrue(record["updated_at"])
        self.assertEqual(record["filled_qty"], 0)
        self.assertFalse(state.positions(self.table, self.scope))
        self.assertNotIn("skipped", executor._execute())
        self.assertEqual([o["symbol"] for o in self.broker.orders], ["B", "C"])
        self.assertNotIn(details["reference"], str(self.summary()))
        self.assertNotIn(details["operator"], str(self.summary()))
        self.assertEqual(self.summary()["symbols"][0]["status"], "not_accepted")

    def test_operator_requires_exact_scope_evidence_clean_broker_and_lease(self):
        details = self.timeout()
        for change in ({"date": "2026-08-07"}, {"symbol": "B"}, {"operator": " "},
                       {"client_order_id": "wrong"}, {"reference": ""}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.resolve(dict(details, **change))
        with patch.dict(os.environ, EXPERIMENT_ID="other"), self.assertRaises(ValueError):
            self.resolve(details)
        with patch.object(self.broker, "trading_base", "https://other"), self.assertRaises(ValueError):
            self.resolve(details)
        owner = exp.acquire_executor(self.table)
        with self.assertRaises(RuntimeError):
            self.resolve(details)
        exp.release_executor(self.table, owner)
        for method, value in (("order_by_client_id", {"id": "broker-order"}),
                              ("order_by_client_id", {}), ("open_orders", [{"symbol": "A"}]),
                              ("positions", [{"symbol": "A", "qty": "0.106"}])):
            with self.subTest(method=method), patch.object(self.broker, method, return_value=value):
                with self.assertRaises(ValueError):
                    self.resolve(details)
        with patch.object(self.broker, "order_by_client_id", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                self.resolve(details)
        self.assertNotIn(("LOCK#paper-executor", "latest"), self.table.items)
        self.assertEqual(len(state.unresolved_intents(self.table, self.scope)), 1)
        self.assertFalse(state.get_trades(self.table, scope=self.scope))

    def test_interrupted_refusal_closes_from_evidence_without_another_post(self):
        delete = self.table.delete_item

        def interrupt(Key, **kwargs):
            if Key["pk"].startswith("WORK#"):
                raise TimeoutError
            return delete(Key=Key, **kwargs)

        with patch.object(self.table, "delete_item", side_effect=interrupt), patch.object(
                self.broker, "submit_order", side_effect=AlpacaError("denied", 403)):
            with self.assertRaises(TimeoutError):
                executor._execute()
        state.refresh_orders(self.broker, self.table, self.scope)
        self.assertFalse(state.unresolved_intents(self.table, self.scope))
        self.assertEqual(self.summary()["symbols"][0]["status"], "rejected")
        executor._execute()
        self.assertEqual([o["symbol"] for o in self.broker.orders], ["B", "C"])

    def test_unproven_http_status_cannot_clear_a_timeout(self):
        details = self.timeout()
        for status in (None, 408, 409, 500, 503):
            with self.subTest(status=status), self.assertRaises(ValueError):
                state.close_unaccepted(self.table, self.scope, details, http_status=status)
        self.assertEqual(len(state.unresolved_intents(self.table, self.scope)), 1)

    def test_operator_losing_lease_or_account_cannot_apply(self):
        details = self.timeout()
        original = self.broker.account()
        with patch.object(self.broker, "account", side_effect=[original, dict(original, id="elsewhere")]):
            with self.assertRaises(ValueError):
                self.resolve(details)
        with patch.object(exp.time, "time", side_effect=[100, 401]):
            with self.assertRaises(RuntimeError):
                self.resolve(details)
        self.assertEqual(len(state.unresolved_intents(self.table, self.scope)), 1)
        self.assertFalse(state.get_trades(self.table, scope=self.scope))

    def test_refusal_code_stays_on_private_order_only(self):
        from shared.alpaca import Alpaca
        from reporter_handler import _public_trade
        import io
        import urllib.error

        body = b'{"code":40310042, "message":"private broker detail"}'
        broker = Alpaca("fake", "fake")

        def denied(*args, **kwargs):
            raise urllib.error.HTTPError("https://x", 403, "error", {}, io.BytesIO(body))

        with patch.object(self.broker, "submit_order", broker.submit_order), patch(
                "shared.alpaca.urllib.request.urlopen", side_effect=denied):
            result = executor._execute()
        records = state.get_trades(self.table, scope=self.scope)
        self.assertEqual(len(records), 3)
        for row in records:
            self.assertEqual(row["http_status"], 403)
            self.assertEqual(row["broker_code"], 40310042)
        public = json.dumps([result, self.summary(), [_public_trade(row) for row in records]])
        self.assertNotIn("40310042", public)
        self.assertNotIn("private broker detail", str(self.table.items))

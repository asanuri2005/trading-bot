"""Active DynamoDB reads use consistent bounded partitions, including on retries."""
import datetime as dt
from unittest.mock import patch

from test_execution import ExecutionCase, exp, executor, state


class QueryTests(ExecutionCase):
    def setUp(self):
        super().setUp()
        self.table.page_size = 1
        scans = patch.object(self.table, "scan", side_effect=AssertionError("active scan"))
        scans.start()
        self.addCleanup(scans.stop)

    def test_prior_plan_descends_to_last_eligible_and_stops(self):
        for day in (1, 4, 5, 6, 7, 10, 11):
            date = f"2026-08-{day:02d}"
            row = {"date": date}
            if day != 7:
                row["lots"] = {}
            exp.put_once(self.table, "PREVIEW", date, row)
        with patch.object(self.table, "query", wraps=self.table.query) as query:
            result = executor._previous_plan(self.table, "PREVIEW", exp.today())
        self.assertEqual(result["date"], "2026-08-06")
        self.assertEqual(query.call_count, 2)
        for call in query.call_args_list:
            self.assertTrue(call.kwargs["ConsistentRead"])
            self.assertFalse(call.kwargs["ScanIndexForward"])
            self.assertEqual(call.kwargs["Limit"], 1)

    def test_page_boundary_deleted_during_refresh_and_latest_trades(self):
        for index, symbol in enumerate("ABCD"):
            client_id = "client-" + str(4 - index)
            state.put_intent(self.table, self.scope, client_id, symbol, "buy", 1, 20, "test", exp.today())
            order = self.broker.submit_order(symbol, 1, "buy", client_id)
            order["submitted_at"] = dt.datetime(2026, 8, 10, 19, 45, index, tzinfo=dt.timezone.utc).isoformat()
        state.refresh_orders(self.broker, self.table, self.scope)
        self.assertFalse(state.unresolved_intents(self.table, self.scope))
        self.assertEqual(state.positions(self.table, self.scope), {s: 1 for s in "ABCD"})
        self.assertEqual(len(list(state.day_orders(self.table, self.scope, exp.today()))), 4)
        self.assertEqual([o["symbol"] for o in state.get_trades(self.table, limit=2, scope=self.scope)],
                         ["D", "C"])

    def test_recent_orders_sort_by_submission_instead_of_client_hash(self):
        for index, symbol in enumerate("ABCD"):
            client_id = "z" if index == 0 else symbol
            intent = state.put_intent(self.table, self.scope, client_id, symbol, "buy", 1, 20, "run", exp.today())
            order = self.broker.submit_order(symbol, 1, "buy", client_id)
            order["submitted_at"] = dt.datetime(2026, 8, 10, 19, 45, index, tzinfo=dt.timezone.utc).isoformat()
            state.observe(self.table, self.scope, intent, order)
        newest, = state.get_trades(self.table, limit=1, scope=self.scope)
        self.assertEqual(newest["symbol"], "D")

    def test_first_decision_skips_markers_and_uses_only_required_pages(self):
        exp.put_once(self.table, "RUN", "2026-08-06", {"no_trade": True})
        for day in (7, 10, 11):
            date = f"2026-08-{day:02d}"
            exp.put_once(self.table, "RUN", date, {"date": date, "books": {"book": {}}})
        with patch.object(self.table, "query", wraps=self.table.query) as query:
            self.assertEqual(exp.first(self.table, "RUN", "books")["date"], "2026-08-07")
        self.assertEqual(query.call_count, 2)
        for call in query.call_args_list:
            self.assertTrue(call.kwargs["ConsistentRead"])
            self.assertTrue(call.kwargs["ScanIndexForward"])
            self.assertEqual(call.kwargs["Limit"], 1)

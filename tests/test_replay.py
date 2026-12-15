"""Post-close replay, using the same memory-only broker and table as the pipeline."""
import datetime as dt
import json
import unittest
from unittest.mock import patch

import test_pipeline as pipeline
from test_pipeline import exp, reporter_handler, runtime


FIRST, MIDDLE, LAST = "2026-08-07", "2026-08-10", "2026-08-11"


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.case = pipeline.PipelineTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.table = self.case.table
        self.broker = self.case.broker

    def signal(self, date):
        with patch.object(exp, "today", return_value=date):
            self.case.signal()
        return exp.get(self.table, "RUN", date)

    def report(self, date, as_of=None):
        with patch.object(exp, "today", return_value=date):
            return reporter_handler.lambda_handler({"as_of_date": as_of or date}, None)

    def snapshot(self):
        return json.loads(self.case.objects["data.json"])

    def test_missing_first_session_does_not_start_experiment(self):
        result = self.report(FIRST)
        self.assertTrue(result["missing_batch"])
        self.assertIn("skipped", result)
        self.assertFalse(self.case.objects)
        self.assertIsNone(exp.get(self.table, "RUN", FIRST))
        self.signal(MIDDLE)
        self.report(MIDDLE)
        self.assertEqual(self.snapshot()["start_date"], MIDDLE)

    def test_three_sessions_replay_from_first_decision_through_gap(self):
        # Neither of the first two reporter invocations happened.
        self.signal(FIRST)
        self.signal(LAST)
        self.report(LAST)
        records = exp.history(self.table, "LEDGER")
        self.assertEqual([r["date"] for r in records], [FIRST, MIDDLE, LAST])
        first, middle, last = records
        self.assertTrue(middle["no_trade"])
        self.assertIsNone(middle["run_id"])
        marker = exp.get(self.table, "RUN", MIDDLE)
        self.assertNotIn("books", marker)
        self.assertNotIn("targets", marker)
        self.assertTrue(marker["no_trade"])
        self.assertFalse(last.get("no_trade"))
        self.assertEqual(len(middle["books"]), self.case.books)
        for name, book in middle["books"].items():
            before = first["books"][name]
            self.assertEqual(book["positions"], before["positions"])
            self.assertEqual(book["cash"], before["cash"])
            self.assertEqual(book["costs"], 0)
        benchmark = middle["books"]["buy_and_hold"]
        self.assertGreater(benchmark["day_ret"], 0)
        self.assertEqual(self.snapshot()["missing_sessions"], [MIDDLE])
        self.assertFalse(self.snapshot()["missing_batch"])
        self.assertEqual(self.report(LAST, as_of=FIRST)["as_of"], LAST)
        self.assertEqual(self.snapshot()["as_of"], LAST)
        self.assertEqual(records, exp.history(self.table, "LEDGER"))

    def test_no_trade_is_immutable_and_distinct_from_stale_publication(self):
        self.signal(FIRST)
        self.report(FIRST)
        self.report(MIDDLE)
        marker = exp.get(self.table, "RUN", MIDDLE)
        self.assertEqual(exp.put_once(self.table, "RUN", MIDDLE, {"run_id": "late"}), marker)
        self.report(MIDDLE)
        data = self.snapshot()
        self.assertTrue(data["no_trade"])
        self.assertTrue(data["missing_batch"])
        self.assertEqual(data["targets"], [])
        self.assertFalse(data["stale_publication"])
        self.assertEqual(data["next_publication_due_at"], LAST + "T17:45:00-04:00")
        self.assertTrue(exp.get(self.table, "PUBLISHED", MIDDLE)["no_trade"])

    def test_backfill_refresh_does_not_disguise_stale_date_or_count_holiday(self):
        self.signal(FIRST)
        calendar = self.broker.calendar
        with patch.object(self.broker, "calendar", side_effect=lambda start, end: [
                s for s in calendar(start, end) if s["date"] != MIDDLE]):
            self.report(MIDDLE, as_of=FIRST)
            self.assertFalse(self.snapshot()["stale_publication"])
            self.assertEqual(self.snapshot()["next_publication_due_at"], LAST + "T17:45:00-04:00")
        with patch.object(exp, "now", create=True,
                          return_value=dt.datetime.fromisoformat(LAST + "T18:00:00-04:00")):
            self.report(LAST, as_of=FIRST)
        self.assertTrue(self.snapshot()["stale_publication"])
        self.assertFalse(self.snapshot()["missing_batch"])

    def test_missing_mark_blocks_gap_and_later_valuations_until_repaired(self):
        self.signal(FIRST)
        self.report(FIRST)
        self.signal(LAST)
        bars = self.broker.bars["A"]
        with patch.dict(self.broker.bars, {"A": [b for b in bars if b["t"][:10] != MIDDLE]}):
            with self.assertRaisesRegex(ValueError, "close"):
                self.report(LAST)
        self.assertEqual(self.snapshot()["as_of"], FIRST)
        self.assertIsNone(exp.get(self.table, "LEDGER", MIDDLE))
        self.assertIsNone(exp.get(self.table, "LEDGER", LAST))
        self.report(LAST)
        self.assertEqual(self.snapshot()["as_of"], LAST)

    def test_concurrent_signal_winner_is_used_instead_of_no_trade(self):
        self.signal(FIRST)
        self.report(FIRST)
        winner = self.signal(MIDDLE)
        self.table.items.pop(("RUN#test", MIDDLE))
        put = exp.put_once

        def race(table, kind, date, payload):
            if kind == "RUN" and date == MIDDLE:
                put(table, kind, date, winner)
            return put(table, kind, date, payload)

        with patch.object(exp, "put_once", side_effect=race):
            self.report(MIDDLE)
        self.assertEqual(exp.get(self.table, "LEDGER", MIDDLE)["run_id"], winner["run_id"])
        self.assertEqual([{k: v for k, v in t.items() if k != "previous_weight"}
                          for t in self.snapshot()["targets"]], winner["targets"])

    def test_open_session_is_not_replayed(self):
        self.signal(FIRST)
        with patch.object(exp, "now", create=True,
                          return_value=dt.datetime.fromisoformat(FIRST + "T15:59:59-04:00")):
            self.assertIn("not closed", self.report(FIRST)["skipped"])
        self.assertFalse(self.case.objects)
        self.assertIsNone(exp.get(self.table, "LEDGER", FIRST))

    def test_publication_serialized_and_success_only_after_upload(self):
        self.signal(FIRST)
        key = ("LOCK#paper-reporter", "latest")
        self.table.items[key] = {"owner": "concurrent", "expires": 10**12}
        with self.assertRaisesRegex(RuntimeError, "reporter.*lease"):
            self.report(FIRST)
        self.assertFalse(self.case.objects)
        self.table.items.pop(key)
        with patch.object(runtime.get_s3(), "put_object", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                self.report(FIRST)
        self.assertIsNone(exp.get(self.table, "PUBLISHED", FIRST))
        self.assertNotIn(key, self.table.items)
        self.report(FIRST)
        self.assertEqual(exp.get(self.table, "PUBLISHED", FIRST)["date"], FIRST)

    def test_reporter_interrupted_lease_retries_and_eventually_publishes(self):
        self.signal(FIRST)
        with patch.object(exp.time, "time", return_value=1000):
            exp.acquire_executor(self.table, duration=300, key=reporter_handler.REPORTER_KEY)
        with patch.object(exp.time, "time", return_value=1240):
            with self.assertRaisesRegex(RuntimeError, "reporter.*lease"):
                self.report(FIRST)
        self.assertFalse(self.case.objects)
        with patch.object(exp.time, "time", return_value=1360):
            self.assertTrue(self.report(FIRST)["published"])
        self.assertEqual(self.snapshot()["as_of"], FIRST)

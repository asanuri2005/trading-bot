"""Recover a missing adjusted close without guessing, rewriting or trading."""
import copy
import json
import os
import unittest
from unittest.mock import patch

import test_pipeline as fixture
from test_replay import FIRST, MIDDLE, LAST
from test_pipeline import exp, reporter_handler as reporter


class VerifiedCloseTests(unittest.TestCase):
    def setUp(self):
        self.case = fixture.PipelineTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.table, self.broker = self.case.table, self.case.broker
        self.details = dict(experiment_id="test", date=MIDDLE, symbol="A", adjusted_close="19.875",
                            adjustment="all", source="private-source", reference="private-ticket",
                            operator="private-reviewer")
        with patch.object(exp, "today", return_value=FIRST):
            self.case.signal()
            reporter.lambda_handler({}, None)
        self.missing = self.broker.bars["A"].pop(-2)
        self.assertEqual(self.missing["t"][:10], MIDDLE)
        self.enterContext(patch.object(exp, "today", return_value=LAST))

    def tool(self, confirmation=None, **change):
        from aws.scripts.verify_close import verify_close
        return verify_close(self.table, self.broker, dict(self.details, **change),
                            apply=confirmation is not None, confirmation=confirmation)

    def report(self, date=LAST):
        reporter.lambda_handler({"as_of_date": date}, None)
        return json.loads(self.case.objects["data.json"])

    def test_verified_mark_repairs_gap_and_next_basis_without_rewriting_run(self):
        self.case.signal()
        runs = exp.history(self.table, "RUN")
        first = exp.get(self.table, "LEDGER", FIRST)
        for day in (MIDDLE, LAST):
            with self.assertRaisesRegex(ValueError, "valuation blocked"):
                self.report(day)
            self.assertIsNone(exp.get(self.table, "LEDGER", day))
        self.assertEqual(json.loads(self.case.objects["data.json"])["as_of"], FIRST)
        before = copy.deepcopy(self.table.items)
        preview = self.tool()
        self.assertEqual(preview["status"], "preview")
        self.assertEqual(self.table.items, before)
        with patch.object(self.broker, "submit_order", side_effect=AssertionError):
            for _ in range(2):
                self.assertEqual(self.tool(preview["confirmation"])["status"], "recorded")
            evidence = exp.get(self.table, "VERIFIED_CLOSE#A", MIDDLE)
            for key, value in self.details.items():
                self.assertEqual(evidence["evidence"][key], value)
            self.assertTrue(evidence["recorded_at"])
            self.assertEqual(self.report(MIDDLE)["as_of"], MIDDLE)
            data = self.report()
            self.assertEqual(self.report(FIRST)["as_of"], LAST)
        self.assertEqual(data["verified_closes"], {MIDDLE: ["A"]})
        self.assertEqual(data["missing_sessions"], [MIDDLE])
        self.assertNotIn("private-", json.dumps(data))
        self.assertTrue(exp.get(self.table, "PUBLISHED", LAST))
        self.assertEqual(exp.get(self.table, "LEDGER", FIRST), first)
        self.assertEqual([r for r in exp.history(self.table, "RUN") if r.get("run_id")], runs)
        middle = exp.get(self.table, "LEDGER", MIDDLE)
        self.assertTrue(middle["no_trade"])
        previous = first["books"]["buy_and_hold"]
        mark = middle["books"]["buy_and_hold"]
        self.assertEqual(mark["prices"]["A"], 19.875)
        self.assertEqual(mark["positions"], previous["positions"])
        self.assertEqual(mark["costs"], 0)
        self.assertAlmostEqual(mark["equity"], previous["cash"] + sum(
            q * mark["prices"][s] for s, q in previous["positions"].items()))
        self.assertEqual(len(data["strategies"]), 8)
        self.assertTrue(all(len(b["series"]) == 3 for b in data["strategies"]))
        self.assertEqual(exp.get(self.table, "LEDGER", LAST)["books"]["buy_and_hold"]["positions"],
                         mark["positions"])
        self.assertFalse(self.broker.orders)

    def test_verified_close_consumed_on_real_decision_and_no_other_symbol(self):
        with patch.object(exp, "today", return_value=MIDDLE):
            self.case.signal()
        run = exp.get(self.table, "RUN", MIDDLE)
        self.broker.bars["B"].pop(-2)
        self.tool(self.tool()["confirmation"])
        with self.assertRaisesRegex(ValueError, "valuation blocked"):
            self.report()
        self.assertIsNone(exp.get(self.table, "LEDGER", MIDDLE))
        self.tool(self.tool(symbol="B")["confirmation"], symbol="B")
        self.assertEqual(self.report()["verified_closes"], {MIDDLE: ["A", "B"]})
        self.assertEqual(exp.get(self.table, "LEDGER", MIDDLE)["run_id"], run["run_id"])
        self.assertEqual(exp.get(self.table, "RUN", MIDDLE), run)

    def test_source_restoration_wins_and_evidence_never_reaches_signal_or_overrides_bar(self):
        self.tool(self.tool()["confirmation"])
        self.case.signal()
        self.assertEqual(exp.get(self.table, "RUN", LAST)["late_symbols"], ["A"])
        self.broker.bars["A"].insert(-1, self.missing)
        self.assertEqual(self.report()["verified_closes"], {})
        self.assertEqual(exp.get(self.table, "LEDGER", MIDDLE)["books"]["buy_and_hold"]["prices"]["A"],
                         self.missing["c"])

    def test_no_correction_for_wrong_identity_open_session_or_existing_close(self):
        for change in ({"date": FIRST}, {"date": "2026-08-08"}, {"date": "2026-08-12"},
                       {"symbol": "B"}, {"symbol": "ZZZ"}, {"adjustment": "raw"},
                       {"date": "2026-08-06"}, {"experiment_id": "other"}, {"source": " "},
                       {"operator": ""}, {"reference": ""}, {"adjusted_close": "0"},
                       {"adjusted_close": "-1"}, {"adjusted_close": "NaN"}, {"adjusted_close": 1}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.tool(**change)
        with patch.object(self.broker, "trading_base", "other"), self.assertRaises(ValueError):
            self.tool()
        with patch.dict(os.environ, EXPERIMENT_ID="elsewhere"), self.assertRaises(ValueError):
            self.tool(experiment_id="elsewhere")
        with patch.object(exp, "today", return_value=MIDDLE), patch.object(
                exp, "now", return_value=fixture.local("12:00")), self.assertRaises(ValueError):
            self.tool()

    def test_stale_confirmation_conflict_and_change_during_lease(self):
        code = self.tool()["confirmation"]
        with self.assertRaises(ValueError):
            self.tool(code, adjusted_close="19.5")
        self.broker.bars["A"].insert(-1, self.missing)
        with self.assertRaises(ValueError):
            self.tool(code)
        self.broker.bars["A"].pop(-2)
        owner = exp.acquire_executor(self.table, key=reporter.REPORTER_KEY)
        with self.assertRaises(RuntimeError):
            self.tool(code)
        exp.release_executor(self.table, owner, key=reporter.REPORTER_KEY)
        commit = self.table.transact_write_items

        def lose(**kwargs):
            self.table.items[("LOCK#paper-reporter", "latest")]["owner"] = "other"
            return commit(**kwargs)

        with patch.object(self.table, "transact_write_items", side_effect=lose), self.assertRaises(RuntimeError):
            self.tool(code)
        self.assertIsNone(exp.get(self.table, "VERIFIED_CLOSE#A", MIDDLE))
        exp.release_executor(self.table, "other", key=reporter.REPORTER_KEY)
        self.tool(code)
        with self.assertRaises(ValueError):
            self.tool(adjusted_close="19.5")

    def test_recovery_of_missing_prior_basis_never_edits_valued_day(self):
        self.broker.bars["A"].insert(-1, self.missing)
        self.report(MIDDLE)
        frozen = exp.get(self.table, "LEDGER", MIDDLE)
        self.broker.bars["A"].pop(-2)
        with self.assertRaisesRegex(ValueError, "prior adjusted close"):
            self.report()
        with self.assertRaises(ValueError):
            self.tool()
        evidence = dict(valuation_date=LAST, adjusted_close=str(self.missing["c"]))
        self.tool(self.tool(**evidence)["confirmation"], **evidence)
        self.assertEqual(self.report()["as_of"], LAST)
        self.assertEqual(exp.get(self.table, "LEDGER", MIDDLE), frozen)

    def test_competing_ledger_wins_before_verified_close_commit(self):
        code = self.tool()["confirmation"]
        commit = self.table.transact_write_items

        def race(**kwargs):
            exp.put_once(self.table, "LEDGER", MIDDLE, {"date": MIDDLE})
            return commit(**kwargs)

        with patch.object(self.table, "transact_write_items", side_effect=race):
            with self.assertRaisesRegex(RuntimeError, "transaction canceled"):
                self.tool(code)
        self.assertIsNone(exp.get(self.table, "VERIFIED_CLOSE#A", MIDDLE))
        self.assertEqual(exp.get(self.table, "LEDGER", MIDDLE), {"date": MIDDLE})

    def test_different_config_or_nonpositive_provider_close_still_blocks(self):
        self.tool(self.tool()["confirmation"])
        self.broker.bars["A"].insert(-1, dict(self.missing, c=0))
        with self.assertRaisesRegex(ValueError, "valuation blocked"):
            self.report()
        self.broker.bars["A"].pop(-2)
        item = self.table.items[("VERIFIED_CLOSE#A#test", MIDDLE)]
        item["payload"] = json.dumps(dict(json.loads(item["payload"]), config_hash="wrong"))
        with self.assertRaisesRegex(ValueError, "mismatched"):
            self.report()
        self.assertIsNone(exp.get(self.table, "LEDGER", MIDDLE))

    def test_thirty_blocked_reports_catch_up_all_books_in_one_publication(self):
        dates = [row["date"] for row in self.broker.calendar(MIDDLE, "2026-10-01")][:30]
        for day in dates:
            if day > LAST:
                for bars in self.broker.bars.values():
                    bars.append(dict(t=day + "T04:00:00Z", c=bars[-1]["c"] + .03))
            with patch.object(exp, "today", return_value=day):
                self.case.signal()
                with self.assertRaisesRegex(ValueError, "valuation blocked"):
                    self.report(day)
                self.assertEqual(json.loads(self.case.objects["data.json"])["as_of"], FIRST)
        runs = exp.history(self.table, "RUN")
        self.assertEqual([r["date"] for r in runs], [FIRST] + dates)
        self.assertEqual(len(exp.history(self.table, "LEDGER")), 1)
        with patch.object(exp, "today", return_value=dates[-1]):
            self.tool(self.tool()["confirmation"])
            latest = self.report(dates[-1])
        self.assertEqual(latest["as_of"], dates[-1])
        self.assertEqual(latest["verified_closes"], {MIDDLE: ["A"]})
        self.assertEqual(len(latest["strategies"]), 8)
        for book in latest["strategies"]:
            self.assertEqual([point["date"] for point in book["series"]], [FIRST] + dates)
        self.assertEqual(exp.history(self.table, "RUN"), runs)
        self.assertEqual([p["date"] for p in exp.history(self.table, "PUBLISHED")], [FIRST, dates[-1]])
        self.assertFalse(self.broker.orders)

    def test_preview_shows_neighbours_and_mistyped_price_needs_a_reason(self):
        bars = {b["t"][:10]: b["c"] for b in self.broker.bars["A"]}
        preview = self.tool()
        self.assertEqual({d: float(p) for d, p in preview["nearby_closes"].items()},
                         {FIRST: bars[FIRST], LAST: bars[LAST]})
        before = copy.deepcopy(self.table.items)
        for typo in ("198.75", "1.9875", "22.5", "17"):
            with self.subTest(typo=typo), self.assertRaisesRegex(ValueError, f"{FIRST} .*{LAST} .*large_move_reason"):
                self.tool(adjusted_close=typo)
        self.assertEqual(self.table.items, before)
        change = dict(adjusted_close="22.5", large_move_reason="private-filing")
        self.tool(self.tool(**change)["confirmation"], **change)
        self.assertEqual(exp.get(self.table, "VERIFIED_CLOSE#A", MIDDLE)["evidence"]["large_move_reason"],
                         "private-filing")
        self.assertNotIn("private-", json.dumps(self.report()))

    def test_price_between_distant_neighbours_is_not_questioned(self):
        self.broker.bars["A"][-1]["c"] = 12.0
        self.assertEqual(self.tool(adjusted_close="15.5")["status"], "preview")
        with self.assertRaisesRegex(ValueError, "large_move_reason"):
            self.tool(adjusted_close="10.5")

    def test_unused_close_is_replaced_atomically_and_both_versions_are_kept(self):
        self.tool(self.tool(adjusted_close="18.975")["confirmation"], adjusted_close="18.975")
        wrong = exp.get(self.table, "VERIFIED_CLOSE#A", MIDDLE)
        fix = dict(reference="private-ticket-2", corrects="private-ticket")
        for change in (dict(reference="private-ticket-2"), dict(fix, corrects="other"),
                       dict(fix, reference="private-ticket"), dict(fix, valuation_date=LAST)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.tool(**change)
        preview = self.tool(**fix)
        self.assertEqual(preview["replaces"], "18.975")
        for _ in range(2):
            self.assertEqual(self.tool(preview["confirmation"], **fix)["status"], "recorded")
        replaced = exp.history(self.table, "VERIFIED_CLOSE_REPLACED#A")
        self.assertEqual(replaced, [wrong])
        data = self.report()
        self.assertEqual(data["verified_closes"], {MIDDLE: ["A"]})
        self.assertNotIn("private-", json.dumps(data))
        self.assertEqual(exp.get(self.table, "LEDGER", MIDDLE)["books"]["buy_and_hold"]["prices"]["A"], 19.875)

    def test_used_close_cannot_be_replaced(self):
        self.tool(self.tool()["confirmation"])
        fix = dict(adjusted_close="19.5", reference="private-ticket-2", corrects="private-ticket")
        code = self.tool(**fix)["confirmation"]
        self.report()
        ledger = exp.history(self.table, "LEDGER")
        for confirmation in (None, code):
            with self.assertRaisesRegex(ValueError, "already frozen"):
                self.tool(confirmation, **fix)
        self.assertEqual(exp.history(self.table, "LEDGER"), ledger)
        self.assertFalse(exp.history(self.table, "VERIFIED_CLOSE_REPLACED#A"))

    def test_correction_needs_an_entry_and_loses_to_a_concurrent_change(self):
        fix = dict(adjusted_close="19.5", reference="private-ticket-2", corrects="private-ticket")
        with self.assertRaisesRegex(ValueError, "no recorded close"):
            self.tool(**fix)
        self.tool(self.tool()["confirmation"])
        code = self.tool(**fix)["confirmation"]
        commit = self.table.transact_write_items
        for race in ("evidence", "valuation"):
            items = copy.deepcopy(self.table.items)

            def change(**kwargs):
                if race == "evidence":
                    self.table.items[("VERIFIED_CLOSE#A#test", MIDDLE)]["payload"] = "{}"
                else:
                    exp.put_once(self.table, "LEDGER", MIDDLE, {"date": MIDDLE})
                return commit(**kwargs)

            with self.subTest(race=race), patch.object(
                    self.table, "transact_write_items", side_effect=change), self.assertRaises(RuntimeError):
                self.tool(code, **fix)
            self.assertFalse(exp.history(self.table, "VERIFIED_CLOSE_REPLACED#A"))
            self.table.items = items

    def test_unused_price_cannot_rescale_a_restored_close_without_fresh_review(self):
        old = dict(adjusted_close="18.975")
        self.tool(self.tool(**old)["confirmation"], **old)
        self.broker.bars["A"].insert(-1, self.missing)
        self.assertEqual(self.report(MIDDLE)["verified_closes"], {})
        frozen = exp.get(self.table, "LEDGER", MIDDLE)
        self.broker.bars["A"].pop(-2)
        with self.assertRaisesRegex(ValueError, "prior adjusted close"):
            self.report()
        self.assertIsNone(exp.get(self.table, "LEDGER", LAST))
        fresh = dict(valuation_date=LAST, reference="fresh-basis", corrects="private-ticket",
                     adjusted_close=str(self.missing["c"]))
        token = self.tool(**fresh)["confirmation"]
        self.tool(token, **fresh)
        self.assertEqual(self.report()["verified_closes"], {MIDDLE: ["A"]})
        self.assertEqual(exp.get(self.table, "LEDGER", MIDDLE), frozen)
        latest = exp.get(self.table, "LEDGER", LAST)
        self.assertEqual(latest["books"]["buy_and_hold"]["positions"],
                         frozen["books"]["buy_and_hold"]["positions"])
        self.assertEqual(len(exp.history(self.table, "VERIFIED_CLOSE_REPLACED#A")), 1)

    def test_used_price_cannot_be_reassigned_to_next_valuation(self):
        self.tool(self.tool()["confirmation"])
        self.report(MIDDLE)
        with self.assertRaises(ValueError):
            self.tool(valuation_date=LAST, reference="new", corrects="private-ticket")

    def test_change_in_nearby_closes_invalidates_preview(self):
        code = self.tool()["confirmation"]
        self.broker.bars["A"][-1]["c"] = 21.4
        with self.assertRaises(ValueError):
            self.tool(code)
        self.assertIsNone(exp.get(self.table, "VERIFIED_CLOSE#A", MIDDLE))
        self.assertNotEqual(self.tool()["confirmation"], code)

    def test_correction_confirmation_binds_exact_prior_record(self):
        self.tool(self.tool()["confirmation"])
        change = dict(reference="fresh", corrects="private-ticket", adjusted_close="19.4")
        token = self.tool(**change)["confirmation"]
        # Simulate a replacement between --check and --apply retaining the reference.
        item = self.table.items[("VERIFIED_CLOSE#A#test", MIDDLE)]
        payload = json.loads(item["payload"])
        payload["evidence"]["adjusted_close"] = "18.7"
        item["payload"] = json.dumps(payload)
        with self.assertRaises(ValueError):
            self.tool(token, **change)
        self.assertFalse(exp.history(self.table, "VERIFIED_CLOSE_REPLACED#A"))

    def test_archived_close_references_cannot_be_recycled(self):
        self.tool(self.tool()["confirmation"])
        for old, new in [("private-ticket", "second"), ("second", "third")]:
            correction = dict(reference=new, corrects=old)
            self.tool(self.tool(**correction)["confirmation"], **correction)
        self.table.page_size = 1
        for reference in ("private-ticket", "second"):
            with self.subTest(reference=reference), self.assertRaises(ValueError):
                self.tool(reference=reference, corrects="third")

    def test_non_session_bar_cannot_widen_range_or_expire_confirmation(self):
        with patch.object(exp, "now", return_value=fixture.local("10:30")):
            preview = self.tool()
            self.broker.bars["A"].insert(-1, {"t": "2026-08-09T04:00:00Z", "c": 26})
            with self.assertRaisesRegex(ValueError, "outside the nearby closes"):
                self.tool(adjusted_close="26")
            self.assertEqual(self.tool(preview["confirmation"])["status"], "recorded")

    def test_weekday_absent_from_exchange_calendar_is_not_a_neighbour(self):
        calendar = self.broker.calendar
        with patch.object(self.broker, "calendar", side_effect=lambda a, b: [
                s for s in calendar(a, b) if s["date"] != FIRST]):
            self.assertEqual(list(self.tool()["nearby_closes"]), ["2026-08-06", LAST])

    def test_unfinished_bar_neither_expires_a_preview_nor_widens_the_range(self):
        today = self.broker.bars["A"][-1]
        self.assertEqual(today["t"][:10], LAST)
        with patch.object(exp, "now", return_value=fixture.local("10:30")):
            preview = self.tool()
            self.assertEqual(list(preview["nearby_closes"]), [FIRST])
            today["c"] = 40
            with self.assertRaisesRegex(ValueError, "outside the nearby closes"):
                self.tool(adjusted_close="26")
            self.assertEqual(self.tool(preview["confirmation"])["status"], "recorded")

    def test_finished_bar_counts_as_a_neighbour_from_the_close(self):
        for hm, dates in (("15:59", [FIRST]), ("16:00", [FIRST, LAST])):
            with self.subTest(hm=hm), patch.object(exp, "now", return_value=fixture.local(hm)):
                self.assertEqual(list(self.tool()["nearby_closes"]), dates)

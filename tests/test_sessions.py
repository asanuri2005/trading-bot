import datetime as dt
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import test_pipeline as pipeline
from shared import experiment as exp
import signal_handler
import executor_handler


def at(hm):
    return dt.datetime.fromisoformat(f"{exp.today()}T{hm}").replace(tzinfo=ZoneInfo("America/New_York"))


class WindowTests(unittest.TestCase):
    def setUp(self):
        self.case = pipeline.PipelineTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.broker, self.table = self.case.broker, self.case.table

    def clock(self, value):
        return patch.object(exp, "now", return_value=at(value), create=True)

    def half_day(self):
        calendar = self.broker.calendar
        return patch.object(self.broker, "calendar", side_effect=lambda a, b: [
            dict(s, close="13:00") for s in calendar(a, b)])

    def test_half_day_accepts_only_its_own_windows(self):
        with self.half_day(), self.clock("12:40"):
            with patch.object(self.broker, "latest_trade", return_value=dict(p=42, t=at("15:39").isoformat())):
                signal_handler.lambda_handler({}, None)
            run = exp.get(self.table, "RUN", exp.today())
            self.assertNotIn(42, [t["price"] for t in run["targets"]])
            self.assertEqual(run["cutoff"], at("12:40").isoformat())
            self.assertEqual(run["earliest_fill"], at("12:45").isoformat())
        with self.half_day(), self.clock("12:45"):
            self.assertTrue(executor_handler._execute()["actions"])
        with self.half_day(), self.clock("15:45"):
            self.assertIn("skipped", executor_handler._execute())

    def test_late_holiday_and_early_candidates_do_nothing(self):
        for hm in ("12:40", "15:45", "16:10"):
            with self.clock(hm):
                self.assertIn("skipped", signal_handler.lambda_handler({}, None))
        with patch.object(self.broker, "calendar", return_value=[]), self.clock("15:40"):
            self.assertIn("skipped", signal_handler.lambda_handler({}, None))
            self.assertIn("skipped", executor_handler._execute())
        self.assertIsNone(exp.get(self.table, "RUN", exp.today()))

    def test_future_stale_and_missing_use_a_common_panel(self):
        trades = {s: dict(p=42, t=at(hm).isoformat()) for s, hm in
                  zip("ABC", ("15:39", "15:40:01", "15:24"))}
        with self.clock("15:40:30"), patch.object(self.broker, "latest_trades", return_value=trades):
            signal_handler.lambda_handler({}, None)
        run = exp.get(self.table, "RUN", exp.today())
        self.assertEqual(run["prior_close_symbols"], list("ABCD"))
        self.assertEqual(run["missing_inputs"], ["B", "C", "D"])
        self.assertTrue(all(t["price"] != 42 for t in run["targets"]))
        self.assertEqual(run["ts"], at("15:40:30").isoformat())
        self.assertLess(dt.datetime.fromisoformat(run["latest_input_at"]), at("15:40"))

    def test_normal_decision_auditable_and_future_execution_rejected(self):
        with self.clock("15:40:10"), patch.object(self.broker, "latest_trade",
                return_value=dict(p=42, t=at("15:39").isoformat())):
            signal_handler.lambda_handler({}, None)
        run = exp.get(self.table, "RUN", exp.today())
        self.assertEqual(run["input_at"]["A"], at("15:39").isoformat())
        with self.clock("15:44"):
            self.assertIn("skipped", executor_handler._execute())
        with self.clock("15:45"), patch.object(self.broker, "latest_trade",
                return_value=dict(p=42, t=at("15:45:01").isoformat())):
            self.assertIn("stale", executor_handler._execute()["skipped"])

    def test_dst_offset_and_early_schedules(self):
        for day, hour in (("2026-03-06", 20), ("2026-03-09", 19)):
            with patch.object(exp, "today", return_value=day):
                session = exp.session(dict(date=day, open="09:30", close="16:00"))
                self.assertEqual(session.cutoff.astimezone(dt.timezone.utc).hour, hour)
        template = (Path(pipeline.ROOT) / "aws/template.yaml").read_text(encoding="utf8")
        for minute in (40, 45):
            self.assertIn(f"cron({minute} 12 ? * MON-FRI *)", template)

    def test_late_worker_loses_to_no_trade_marker(self):
        original = exp.put_once
        def raced(table, kind, date, payload):
            if kind == "RUN":
                original(table, kind, date, dict(date=date, no_trade=True))
            return original(table, kind, date, payload)
        with patch.object(exp, "put_once", side_effect=raced), self.clock("15:40"):
            self.assertIn("skipped", signal_handler.lambda_handler({}, None))
        with self.clock("15:45"), patch.dict(os.environ, DRY_RUN="false"):
            self.assertIn("skipped", executor_handler._execute())
        self.assertFalse(self.broker.orders)

    def test_buffered_rotation_skips_missing_and_no_trade_records(self):
        from strategies import BufferedRotation
        with patch.object(exp, "today", return_value="2026-08-07"):
            self.case.signal()
        exp.put_once(self.table, "RUN", "2026-08-10", {"no_trade": True})
        previous = []
        original = BufferedRotation.universe_signals

        def capture(strategy, frames, **kwargs):
            previous.append(kwargs.get("previous"))
            return original(strategy, frames, **kwargs)

        with patch.object(BufferedRotation, "universe_signals", capture), \
                patch.object(exp, "today", return_value="2026-08-11"):
            self.case.signal()
        self.assertEqual(previous, [set("ABCD")])

    def test_scheduler_jitter_recovers_last_pre_cutoff_print(self):
        with self.clock("15:40:25"), patch.object(self.broker, "latest_trade",
                return_value=dict(p=42, t=at("15:40:22").isoformat())), patch.object(
                    self.broker, "trade_at",
                    return_value=dict(p=25, t=at("15:39:59").isoformat())):
            self.assertTrue(all(t["price"] == 25 for t in signal_handler.lambda_handler({}, None)["targets"]))

    def test_late_bar_cannot_create_a_gap_before_todays_print(self):
        self.broker.bars["B"] = [b for b in self.broker.bars["B"] if b["t"][:10] != "2026-08-07"]
        self.case.signal()
        run = exp.get(self.table, "RUN", exp.today())
        self.assertEqual(run["signal_timing"], "prior_close")
        self.assertEqual(run["signal_date"], "2026-08-06")
        self.assertEqual(run["missing_inputs"], [])
        self.assertEqual(run["late_symbols"], ["B"])
        self.assertEqual(run["prior_close_symbols"], list("ABCD"))
        self.assertTrue(all(t.startswith("2026-08-06") for t in run["input_at"].values()))
        self.assertTrue(all(t["price"] != 20 for t in run["targets"]))

    def test_one_gap_excludes_the_date_from_every_book_and_records_it(self):
        missing = self.broker.bars["B"].pop(-10)["t"][:10]
        weights = signal_handler.portfolio.weights_for
        indices = []

        def capture(strategy, frames, **kwargs):
            indices.append({s: tuple(px.index.strftime("%Y-%m-%d")) for s, px in frames.items()})
            return weights(strategy, frames, **kwargs)

        with patch.object(signal_handler.portfolio, "weights_for", side_effect=capture):
            first = self.case.signal()
            self.assertEqual(first["run_id"], self.case.signal()["run_id"])
        self.assertEqual(len(indices), 8)
        self.assertEqual(len({dates for book in indices for dates in book.values()}), 1)
        dates = indices[0]["A"]
        self.assertNotIn(missing, dates)
        self.assertEqual(dates[-1], exp.today())
        run = exp.get(self.table, "RUN", exp.today())
        self.assertEqual(run["dropped_history_dates"], {missing: ["B"]})
        self.assertEqual(run["config"]["max_dropped_history_dates"], 5)
        self.assertEqual(run["signal_timing"], "near_close")
        self.assertEqual(len(run["targets"]), 32)

    def test_gap_budget_counts_dates_and_preserves_late_bar_fallback(self):
        first = self.broker.bars["B"].pop(-18)["t"][:10]
        self.broker.bars["C"].pop(-18)
        second = self.broker.bars["D"].pop(-12)["t"][:10]
        self.broker.bars["A"].pop(-3)
        self.case.signal()
        run = exp.get(self.table, "RUN", exp.today())
        self.assertEqual(run["dropped_history_dates"], {first: ["B", "C"], second: ["D"]})
        self.assertEqual(run["signal_date"], "2026-08-06")
        self.assertEqual(run["prior_close_symbols"], list("ABCD"))

    def test_three_day_halt_restarts_after_completed_bar_returns(self):
        lost = {b["t"][:10] for b in self.broker.bars["B"][-6:-3]}
        del self.broker.bars["B"][-6:-3]
        with patch.object(exp, "today", return_value="2026-08-07"), self.assertRaisesRegex(
                ValueError, "incomplete history"):
            self.case.signal()
        self.case.signal()
        run = exp.get(self.table, "RUN", exp.today())
        self.assertEqual(run["dropped_history_dates"], {day: ["B"] for day in lost})
        self.assertEqual(run["config"]["history_sessions"], 260)
        self.assertEqual(run["config"]["min_history_sessions"], 210)

    def test_position_opened_weeks_ago_is_remembered(self):
        # A dip above the 200-day average opens the RSI-2 position. The slide
        # then never closes above its 5-day average and soon drops below the
        # 200-day average, so only the original entry can explain the holding.
        bars = self.broker.bars["A"]
        for n, bar in enumerate(bars):
            bar["c"] = 30 + n * .03
        peak = bars[-31]["c"]
        for n, bar in enumerate(bars[-30:]):
            bar["c"] = peak - .5 - .3 * n
        with patch.object(self.broker, "latest_trade", return_value=dict(
                p=bars[-2]["c"], t=pipeline.local("15:39").isoformat())):
            self.case.signal()
        weights = exp.get(self.table, "RUN", exp.today())["books"]["rsi2_lt10_r200"]["weights"]
        self.assertGreater(weights["A"], 0)

    def test_older_gaps_shorten_the_history_instead_of_blocking(self):
        lengths = set()
        weights = signal_handler.portfolio.weights_for

        def capture(strategy, frames, **kwargs):
            lengths.update(len(px) for px in frames.values())
            return weights(strategy, frames, **kwargs)

        with patch.object(signal_handler.portfolio, "weights_for", side_effect=capture):
            self.case.signal()
            self.assertEqual(lengths, {261})  # 260 completed sessions and today's print
            lengths.clear()
            self.table.items.clear()
            del self.broker.bars["B"][-236:-230]
            self.case.signal()
        self.assertEqual(lengths, {229})
        self.assertEqual(exp.get(self.table, "RUN", exp.today())["dropped_history_dates"], {})

    def test_three_scattered_gaps_and_old_omissions_do_not_block(self):
        dates = {}
        for n, symbol in enumerate("ABC"):
            self.broker.bars[symbol].pop(-270 - n)
            dates[self.broker.bars[symbol].pop(-10 - n)["t"][:10]] = [symbol]
        self.case.signal()
        self.assertEqual(exp.get(self.table, "RUN", exp.today())["dropped_history_dates"], dates)

    def test_six_recent_gaps_block_before_config_or_decision(self):
        for n in range(6):
            self.broker.bars["B"].pop(-10)
        with self.assertRaisesRegex(ValueError, "too many missing"):
            self.case.signal()
        self.assertIsNone(exp.get(self.table, "RUN", exp.today()))
        self.assertIsNone(exp.get(self.table, "CONFIG", "settings"))

    def test_market_wide_absent_bar_is_counted_once_from_calendar(self):
        for bars in self.broker.bars.values():
            missing = bars.pop(-95)["t"][:10]
        self.case.signal()
        run = exp.get(self.table, "RUN", exp.today())
        self.assertEqual(run["dropped_history_dates"], {missing: list("ABCD")})

    def test_common_warmup_cannot_count_today_or_fill_a_missing_bar(self):
        for symbol in "ABCD":
            self.broker.bars[symbol] = self.broker.bars[symbol][-213:]
        self.broker.bars["B"].pop(-10)
        self.broker.bars["C"].pop(-12)
        with self.assertRaisesRegex(ValueError, "common history"):
            self.case.signal()
        self.assertIsNone(exp.get(self.table, "RUN", exp.today()))

    def test_gaps_before_last_required_observation_have_no_effect(self):
        for symbol in "ABCD":
            del self.broker.bars[symbol][-255:-247]
        self.case.signal()
        run = exp.get(self.table, "RUN", exp.today())
        self.assertEqual(run["dropped_history_dates"], {})

    def test_five_recent_omissions_are_the_last_accepted_case(self):
        bars = self.broker.bars["B"]
        gaps = {row["t"][:10]: ["B"] for row in bars[-90:-85]}
        del bars[-90:-85]
        self.case.signal()
        self.assertEqual(exp.get(self.table, "RUN", exp.today())["dropped_history_dates"], gaps)

    def test_six_day_gap_ages_out_at_210_complete_sessions(self):
        # Anchor both decisions to the fixture's final two dates.
        del self.broker.bars["B"][-217:-211]
        after_209, after_210 = [b["t"][:10] for b in self.broker.bars["A"][-2:]]
        with patch.object(exp, "today", return_value=after_209), self.assertRaisesRegex(
                ValueError, "too many missing"):
            self.case.signal()
        with patch.object(exp, "today", return_value=after_210):
            self.case.signal()
        self.assertEqual(exp.get(self.table, "RUN", after_210)["dropped_history_dates"], {})

    def decide_rsi(self, date, price):
        with patch.object(exp, "today", return_value=date), patch.object(
                self.broker, "latest_trade", side_effect=lambda symbol: dict(
                    p=price if symbol == "A" else 20, t=at("15:39").isoformat())):
            self.case.signal()
            return exp.get(self.table, "RUN", date)["books"]

    def breakout_history(self):
        # Friday's 55-session high is 19.80. Monday closes below that high
        # even when its near-close decision crossed it.
        bars = self.broker.bars["A"]
        for n, bar in enumerate(bars):
            bar["c"] = 18 if n < 286 else 19 + .02 * (n - 286)
        bars[284]["c"], bars[285]["c"] = 19.80, 17.99
        return bars

    def test_saved_breakout_survives_final_close_until_lower_channel_exit(self):
        self.breakout_history()
        name = "ens_2of3"
        first = self.decide_rsi("2026-08-10", 19.81)
        self.assertEqual(first[name]["weights"]["A"], .25)
        retained = self.decide_rsi("2026-08-11", 19.79)
        self.assertEqual(retained[name]["weights"]["A"], .25)
        exited = self.decide_rsi("2026-08-12", 19.10)
        self.assertEqual(exited[name]["member_votes"]["A"]["donchian_55_20"], 0)

    def test_breakout_vote_survives_flat_ensemble_and_missing_decision(self):
        bars = self.breakout_history()
        bars[-3-126]["c"] = 21  # Momentum votes no on Friday only.
        first = self.decide_rsi("2026-08-07", 19.81)
        self.assertEqual(first["ens_2of3"]["weights"]["A"], 0)
        exp.put_once(self.table, "RUN", "2026-08-10", dict(date="2026-08-10", no_trade=True))
        later = self.decide_rsi("2026-08-11", 19.79)
        self.assertEqual(later["ens_2of3"]["weights"]["A"], .25)

    def test_final_bar_cannot_invent_an_ensemble_breakout(self):
        self.breakout_history()[-2]["c"] = 20
        for date in ("2026-08-10", "2026-08-11"):
            books = self.decide_rsi(date, 19.79)
            self.assertEqual(books["ens_2of3"]["weights"]["A"], 0)

    def test_saved_near_close_rsi_entry_survives_daily_revision_and_votes_in_ensemble(self):
        bars = self.broker.bars["A"]
        # A prior high keeps Donchian flat. Momentum and RSI must both vote yes.
        for bar in bars[-50:-24]:
            bar["c"] = 20.8
        bars[-2]["c"] = 19.56
        entry = self.decide_rsi("2026-08-10", 19.30)
        retained = self.decide_rsi("2026-08-11", 19.52)
        for book in ("rsi2_lt10_r200", "ens_2of3"):
            with self.subTest(book=book):
                self.assertEqual(entry[book]["weights"]["A"], .25)
                self.assertEqual(retained[book]["weights"]["A"], .25)
        self.assertEqual(self.decide_rsi("2026-08-11", 23), retained)

    def test_rsi_hold_outlives_window_and_exits_on_real_bounce(self):
        bars = self.broker.bars["A"]
        for n, bar in enumerate(bars):
            bar["c"] = 30 + n * .03 if n < 250 else 37 - .3 * (n - 250)
        name = "rsi2_lt10_r200"
        first = self.decide_rsi(bars[250]["t"][:10], 37)
        self.assertEqual(first[name]["weights"]["A"], .25)
        exp.put_once(self.table, "RUN", "2026-08-07", dict(date="2026-08-07", no_trade=True))
        held = self.decide_rsi("2026-08-10", bars[-2]["c"])
        self.assertEqual(held[name]["weights"]["A"], .25)
        self.assertEqual(self.decide_rsi("2026-08-11", 18)[name]["weights"]["A"], 0)

    def test_daily_close_cannot_invent_an_rsi_entry_between_decisions(self):
        self.broker.bars["A"][-2]["c"] = 19.30
        name = "rsi2_lt10_r200"
        self.assertEqual(self.decide_rsi("2026-08-10", 19.70)[name]["weights"]["A"], 0)
        # A modest recovery puts RSI above 10 but price still below the exit average.
        self.assertEqual(self.decide_rsi("2026-08-11", 19.40)[name]["weights"]["A"], 0)

    def test_late_bar_fallback_cannot_exit_rsi_using_price_before_entry(self):
        name = "rsi2_lt10_r200"
        first = self.decide_rsi("2026-08-10", 19.30)
        self.assertEqual(first[name]["weights"]["A"], .25)
        self.broker.bars["B"].pop(-2)
        fallback = self.decide_rsi("2026-08-11", 24)
        run = exp.get(self.table, "RUN", "2026-08-11")
        self.assertEqual(run["signal_date"], "2026-08-07")
        self.assertEqual(fallback[name]["weights"]["A"], .25)

    def test_fresh_completed_bar_fallback_can_exit_rsi(self):
        name = "rsi2_lt10_r200"
        self.assertEqual(self.decide_rsi("2026-08-10", 19.30)[name]["weights"]["A"], .25)
        with patch.object(self.broker, "latest_trades", return_value={}):
            fallback = self.decide_rsi("2026-08-11", 19.30)
        self.assertEqual(fallback[name]["weights"]["A"], 0)

    def test_late_bar_fallback_keeps_every_book_decided_on_newer_prices(self):
        first = self.decide_rsi("2026-08-10", 5)
        self.assertEqual(first["tsmom_126"]["weights"]["A"], 0)
        self.broker.bars["B"].pop(-2)
        fallback = self.decide_rsi("2026-08-11", 5)
        run = exp.get(self.table, "RUN", "2026-08-11")
        self.assertEqual(run["signal_date"], "2026-08-07")
        self.assertEqual(fallback, first)
        self.assertEqual(run["held_from"], "2026-08-10")
        for target in run["targets"]:
            self.assertEqual(target["weight"], first[target["strategy"]]["weights"][target["symbol"]])
            self.assertEqual(target["signal"], int(target["weight"] > 0))

    def test_late_bar_after_a_missed_day_still_decides_on_the_newer_close(self):
        first = self.decide_rsi("2026-08-07", 5)
        self.assertEqual(first["tsmom_126"]["weights"]["A"], 0)
        self.broker.bars["B"].pop(-2)
        later = self.decide_rsi("2026-08-11", 5)
        run = exp.get(self.table, "RUN", "2026-08-11")
        self.assertEqual(run["signal_date"], "2026-08-07")
        self.assertNotIn("held_from", run)
        self.assertEqual(later["tsmom_126"]["weights"]["A"], .25)

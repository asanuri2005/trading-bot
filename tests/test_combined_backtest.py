from pathlib import Path
import sys
import unittest

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import combined_backtest as combined
from portfolio_backtest import weights_for
from strategies import (BreadthFilter, BufferedRotation, Ensemble, MLRanker, RSIMeanReversion,
                        TimeSeriesMomentum)


def closes(symbols=12, days=300, seed=3):
    steps = np.random.default_rng(seed).normal(.0003, .02, (days, symbols))
    return pd.DataFrame(50 * np.exp(steps.cumsum(axis=0)), pd.bdate_range("2020-01-01", periods=days),
                        [f"S{i:02}" for i in range(symbols)])


class CombinedBacktestTests(unittest.TestCase):
    def test_decisions_match_the_live_strategy_classes(self):
        close = closes()
        ranker = MLRanker("ml_logreg_v2.json", name="ml_logreg")
        p = ranker.probabilities({s: close[[s]].set_axis(["close"], axis=1) for s in close})
        ours = combined.decide(close, pd.DataFrame({"p_logreg": p, "p_gbt": p}))
        held = None
        for i in range(combined.MIN_BARS, len(close) + 1):
            frames = {s: close[[s]].iloc[:i].set_axis(["close"], axis=1) for s in close}
            strategies = [BufferedRotation(top_n=5, keep_until=10)]
            if i % 15 == 0:
                strategies += [TimeSeriesMomentum(126), RSIMeanReversion(), Ensemble(), BreadthFilter(), ranker]
            for strategy in strategies:
                live = weights_for(strategy, frames, previous=held)
                if strategy.name.startswith("xsmom"):
                    held = {s for s, w in live.items() if w > 0}
                np.testing.assert_allclose(ours[strategy.name].iloc[i - 1], [live[s] for s in close],
                                           atol=1e-12, err_msg=f"{strategy.name} {i}")

    def test_new_listing_waits_for_history_and_decisions_ignore_the_future(self):
        close = closes()
        close.iloc[:50, 0] = np.nan
        scores = pd.DataFrame({"p_logreg": .5, "p_gbt": .5}, close.stack().index.set_names(["date", "symbol"]))
        full = combined.decide(close, scores)
        early = combined.decide(close.iloc[:280], scores)
        for name, weights in full.items():
            self.assertFalse(weights.iloc[:50 + combined.MIN_BARS - 1, 0].any(), name)
            self.assertLessEqual(weights.sum(axis=1).max(), 1 + 1e-9)
            pd.testing.assert_frame_equal(weights.iloc[:280], early[name], check_freq=False)

    def test_books_net_before_trading(self):
        close = pd.DataFrame({"A": [10., 10.], "B": [10., 10.]}, pd.bdate_range("2020-01-01", periods=2))
        def book(first, second):
            return pd.DataFrame([first, second], close.index, ["A", "B"], dtype=float)
        # The books swap holdings, so the account as a whole has nothing to trade.
        swap = combined.simulate(close, {"x": book([1, 0], [0, 1]), "y": book([0, 1], [1, 0])}, cost_bps=0)
        self.assertAlmostEqual(swap.turnover.iloc[0], 1)
        self.assertAlmostEqual(swap.turnover.iloc[1], 0)
        alone = combined.simulate(close, {"x": book([1, 0], [0, 1])}, cost_bps=0)
        self.assertAlmostEqual(alone.turnover.iloc[1], 2)

    def test_constant_book_matches_buy_and_hold_inside_the_band(self):
        close = pd.DataFrame({"A": [10., 10.5, 11.], "B": [20., 20., 19.]}, pd.bdate_range("2020-01-01", periods=3))
        weights = pd.DataFrame(.5, close.index, close.columns)
        ours, benchmark = combined.simulate(close, {"x": weights}, 0), combined.hold(close, 0)
        np.testing.assert_allclose(ours.day_ret, benchmark.day_ret, atol=1e-6)
        self.assertAlmostEqual(combined.hold(close, 5).costs.sum(), combined.BUDGET * .0005 / 1.0005, places=6)

    def test_holding_without_a_price_stops_the_run(self):
        close = pd.DataFrame({"A": [10., np.nan], "B": [10., 10.]}, pd.bdate_range("2020-01-01", periods=2))
        with self.assertRaisesRegex(ValueError, "missing price"):
            combined.simulate(close, {"x": pd.DataFrame(.5, close.index, close.columns)})

    def test_verdict_needs_a_reliable_lead(self):
        rng = np.random.default_rng(1)
        base = pd.Series(rng.normal(.0004, .01, 1500), pd.bdate_range("2015-01-01", periods=1500))
        def runs(ours):
            names = [*combined.HOLDS, *(f"{n}, 10 bps" for n in combined.HOLDS), "Index"]
            return {n: pd.DataFrame({"day_ret": base}) for n in names} | {
                n: pd.DataFrame({"day_ret": ours}) for n in ("Combined", "Combined, 10 bps")}
        self.assertTrue(all(combined.verdict(runs(base + .001))["checks"].values()))
        noise = combined.verdict(runs(base + rng.normal(.00001, .01, 1500)))
        self.assertFalse(noise["checks"]["95% interval above zero against both holds"])
        self.assertFalse(any(combined.verdict(runs(base - .001))["checks"].values()))


if __name__ == "__main__":
    unittest.main()

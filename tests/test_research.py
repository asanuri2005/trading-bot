import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backtest import _trade_stats, run_backtest, _max_drawdown
from ml_train import build_rows, evaluate_oos, walk_forward
from portfolio_backtest import main as portfolio_main, run_portfolio
from strategies import BuyAndHold, CrossSectionalMomentum, TimeSeriesMomentum


class ResearchTests(unittest.TestCase):
    def test_lagged_entry_and_buy_once_share_cost_basis(self):
        prices = pd.DataFrame({"close": [10., 100., 90., 90.9]})
        result = run_backtest(prices, BuyAndHold(), cost_bps=5)
        self.assertAlmostEqual(result.equity.iloc[1], 1 / 1.0005)
        self.assertAlmostEqual(result.equity.iloc[2], .9 / 1.0005)
        np.testing.assert_allclose(result.bh_equity, result.equity)
        self.assertAlmostEqual(result.turnover.sum(), 1 / 1.0005)
        self.assertAlmostEqual(_max_drawdown(pd.Series([.9, .909])), -.1)

    def test_absent_close_cannot_compress_a_held_session(self):
        prices = self.prices.copy()
        missing = prices.index[-5]
        with self.assertRaisesRegex(ValueError, "price|close"):
            run_portfolio({"A": prices, "B": prices.drop(missing)}, BuyAndHold())
        prices.loc[missing, "close"] = np.nan
        with self.assertRaisesRegex(ValueError, "price|close"):
            run_backtest(prices, BuyAndHold())

    def test_single_and_portfolio_equity_agree_after_the_same_entry(self):
        portfolio = run_portfolio({"A": self.prices}, BuyAndHold(), budget=1, cost_bps=5)
        single = run_backtest(self.prices.iloc[209:], BuyAndHold(), 5).iloc[1:]
        self.assertTrue(single.index.equals(portfolio.index))
        for key in ("equity", "costs", "turnover"):
            np.testing.assert_allclose(single[key], portfolio[key], atol=1e-12)

    def test_fractional_signal_keeps_unused_cash(self):
        class Small:
            def signals(self, prices):
                return pd.Series(.25, index=prices.index)
        prices = pd.DataFrame({"close": [10., 100., 200.]})
        result = run_backtest(prices, Small(), cost_bps=0)
        self.assertEqual(result.equity.iloc[-1], 1.25)
        self.assertAlmostEqual(result.turnover.iloc[-1], .15)


    def test_csv_loader_does_not_erase_invalid_session(self):
        from data_loader import _normalize
        prices = self.prices.copy()
        prices.loc[prices.index[230], "close"] = np.nan
        with self.assertRaisesRegex(ValueError, "close"):
            _normalize(prices)

    def test_portfolio_manifest_reports_the_frozen_models_feature_version(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(sys, "argv", ["portfolio_backtest", "--strategy", "ml", "--csv", "A.csv",
                                          "--outdir", directory]), \
                patch("portfolio_backtest.load_prices", return_value=self.prices):
            portfolio_main()
            record = json.loads(Path(directory, "manifest.json").read_text())
            self.assertEqual(record["comparisons"]["ml_logreg"]["settings"]["feature_version"], "rsi-v1")
            self.assertEqual(record["feature_version"], "rsi-v1")

    def test_manifest_captures_inputs_and_evaluation_policy(self):
        from research_manifest import write_manifest
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            data = write_manifest(out, {"A": self.prices}, 5, {"lookback": 126})
            self.assertEqual(data, json.loads((out / "manifest.json").read_text()))
            self.assertEqual(data["universe"], ["A"])
            self.assertEqual(data["cost_bps"], 5)
            self.assertIn("next", data["execution_timing"])
            self.assertEqual(data["parameters"]["lookback"], 126)
            for key in ("calendar_policy", "data_window", "feature_version", "code_revision", "data_sha256"):
                self.assertTrue(data[key])
            after = write_manifest(out, {"A": self.prices * 2}, 5, {})
            self.assertNotEqual(after["data_sha256"], data["data_sha256"])

    def setUp(self):
        self.prices = pd.DataFrame({"close": np.linspace(10, 30, 450)}, index=pd.bdate_range("2020-01-01", periods=450))

    def test_tsmom_has_warmup_and_ml_has_no_unscored_tail(self):
        index = self.prices.index[250:400]
        predictions = pd.Series(.6, index=index)
        ml, ts = evaluate_oos(self.prices, predictions, cost_bps=0)
        self.assertEqual(ml.index[-1], index[-1])
        self.assertTrue(ml.index.equals(ts.index))
        self.assertTrue((ts.position.iloc[1:] == 1).all())
        np.testing.assert_allclose(ml.equity, ts.equity)

    def test_prediction_gap_is_not_silently_cash(self):
        p = pd.Series(.6, index=self.prices.index[250:400]).drop(self.prices.index[300])
        with self.assertRaisesRegex(ValueError, "Missing OOS"):
            evaluate_oos(self.prices, p)

    def test_directional_training_requires_a_future_endpoint(self):
        for horizon in (-1, 0):
            with self.subTest(horizon=horizon), self.assertRaisesRegex(ValueError, "horizon"):
                build_rows(self.prices, "A", horizon)

    def test_unresolved_labels_excluded_from_training(self):
        rows = build_rows(self.prices, "A", 5)
        calls = []
        def fit(X, y, **kw):
            calls.append(len(y))
            return np.zeros(X.shape[1]), 0
        cutoffs = pd.date_range("2021-01-01", rows.date.max(), freq="QS")
        with patch("ml_train.fit_logreg", side_effect=fit):
            result = walk_forward(rows, "2021-01-01", 1, 1)
        expected = [int((rows.label_date < cut).sum()) for cut in cutoffs]
        self.assertEqual(calls, expected)
        self.assertGreater(len(result), 0)

    def test_no_training_window_gives_actionable_error(self):
        rows = build_rows(self.prices, "A", 5)
        with self.assertRaisesRegex(ValueError, "No eligible"):
            walk_forward(rows, "2021-01-01", 1, 100000)

    def test_exit_cost_and_open_trade_count(self):
        frame = pd.DataFrame({"position": [0, 1, 1, 0, 1], "strat_ret": [0, .001, .001, -.01, .5]})
        count, win = _trade_stats(frame)
        self.assertEqual(count, 1)
        self.assertEqual(win, 0)

    def test_rotation_backtest_uses_only_prior_history(self):
        assets = {"A": self.prices.copy(), "B": self.prices.copy()*1.5}
        strategy = CrossSectionalMomentum(top_n=1)
        original = run_portfolio(assets, strategy, cost_bps=0)
        cutoff = self.prices.index[400]
        assets["B"].loc[assets["B"].index > cutoff, "close"] *= 100
        changed = run_portfolio(assets, strategy, cost_bps=0)
        np.testing.assert_allclose(original.loc[:cutoff, "equity"], changed.loc[:cutoff, "equity"])
        self.assertGreaterEqual(changed.cash.min(), 0)

    def test_portfolio_entry_does_not_earn_prior_move(self):
        result = run_portfolio({"A": self.prices}, BuyAndHold(), cost_bps=0)
        self.assertEqual(result.day_ret.iloc[0], 0)
        expected = self.prices.close.iloc[-1]/self.prices.close.loc[result.index[0]]-1
        self.assertAlmostEqual(result.cum_ret.iloc[-1], expected)


if __name__ == "__main__":
    unittest.main()

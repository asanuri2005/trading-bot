"""Version-2 ML books: panel features, the numpy tree evaluator, and MLRanker."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ml_rank
from strategies import PANEL_FEATURES, MLRanker, MLStrategy, TreeEnsembleModel, _rsi, compute_panel_features

try:
    import lightgbm  # noqa: F401  (training-only dependency)
    HAVE_LIGHTGBM = True
except ImportError:
    HAVE_LIGHTGBM = False


def random_walks(n_symbols=8, n_days=420, seed=3):
    rng = np.random.default_rng(seed)
    index = pd.bdate_range("2020-01-01", periods=n_days)
    return {f"S{i}": pd.DataFrame({"close": 50 * np.exp(np.cumsum(rng.normal(0.0003, 0.02, n_days)))},
                                  index=index) for i in range(n_symbols)}


class PanelFeatureTests(unittest.TestCase):
    def test_rsi_limits_and_unversioned_artifact_predictions(self):
        for close, expected in ((range(30), 100), (range(30, 0, -1), 0), ([1] * 30, 50)):
            with self.subTest(expected=expected):
                self.assertEqual(_rsi(pd.Series(close), 2).iloc[-1], expected)
        n = np.arange(220)
        prices = {"A": pd.DataFrame({"close": 100 + n + n % 4 * .15},
                                    index=pd.bdate_range("2020-01-01", periods=len(n)))}
        row = compute_panel_features(prices).iloc[-1]
        np.testing.assert_allclose(row[["rsi2", "rsi14", "rsi2_x_trend"]], [100, 100, .4538627830242348])
        # Recorded from the unmodified model files and feature code at 22c3a43.
        for filename, expected in (("ml_logreg_v2.json", .3088771093849816), ("ml_gbt.json", .542852626363066)):
            model = MLRanker(filename, "fixture")
            self.assertAlmostEqual(model.probabilities(prices).iloc[-1], expected, places=10)
        self.assertAlmostEqual(MLStrategy().probabilities(prices["A"]).iloc[-1], .7860471204415506, places=10)

    def test_peer_gap_cannot_leak_prices_from_the_next_quarter(self):
        dates = pd.bdate_range(end="2025-04-01", periods=230)
        cutoff, origin, endpoint = dates[-1], dates[-7], dates[-2]
        prices = random_walks(n_symbols=3, n_days=len(dates))
        for px in prices.values():
            px.index = dates
        prices["S2"] = prices["S2"].drop(dates[-4])
        for s, change in zip(prices, [.01, 0, -.02]):
            px = prices[s]
            px.loc[endpoint, "close"] = px.loc[origin, "close"] * (1 + change)
        prices["S2"].loc[cutoff, "close"] = prices["S2"].loc[origin, "close"] * .98

        def fit_rows():
            data = ml_rank.build_dataset(prices, 5).dropna(subset=["y"])
            return data.loc[data.label_date < cutoff]

        before = fit_rows()
        for px in prices.values():
            px.loc[px.index >= cutoff, "close"] *= 3
        pd.testing.assert_frame_equal(before, fit_rows())
        self.assertEqual(before.loc[(origin, "S2"), "label_date"], endpoint)
        self.assertAlmostEqual(before.loc[(origin, "S2"), "fwd"], -.02)

    def test_missing_endpoint_and_insufficient_coverage_leave_labels_unresolved(self):
        prices = random_walks(n_symbols=6)
        origin, endpoint = prices["S0"].index[250::5][:2]
        prices["S0"] = prices["S0"].drop(endpoint)
        day = ml_rank.build_dataset(prices, 5).loc[origin]
        self.assertTrue(pd.isna(day.loc["S0", "y"]))
        self.assertEqual(day.y.count(), 5)
        for s in ("S1", "S2", "S3"):
            prices[s] = prices[s].drop(endpoint)
        self.assertTrue(ml_rank.build_dataset(prices, 5).loc[origin, "y"].isna().all())

    def test_features_use_no_future_prices(self):
        prices = random_walks()
        cutoff = prices["S0"].index[350]
        original = compute_panel_features(prices)
        changed = {s: px.copy() for s, px in prices.items()}
        for px in changed.values():
            px.loc[px.index > cutoff, "close"] *= 3  # rewrite the future only
        after = compute_panel_features(changed)
        dates = original.index.get_level_values("date")
        pd.testing.assert_frame_equal(original[dates <= cutoff], after[after.index.get_level_values("date") <= cutoff])

    def test_late_listing_joins_once_it_has_history(self):
        prices = random_walks()
        prices["NEW"] = prices["S1"].iloc[150:].copy()  # lists 150 sessions late
        panel = compute_panel_features(prices)
        first = panel.xs("NEW", level="symbol").index.min()
        # The 200-day average first exists on the 200th bar, so 199 bars come before it.
        self.assertEqual((prices["NEW"].index < first).sum(), 199)
        self.assertTrue(np.isfinite(panel.to_numpy()).all())

    def test_relative_label_splits_each_day_near_half(self):
        data = ml_rank.build_dataset(random_walks(), horizon=5)
        share = data.dropna(subset=["y"]).groupby(level="date")["y"].mean()
        self.assertTrue(share.between(0.3, 0.7).all())  # 8 stocks: 3, 4 or 5 beat the median


class TreeEvaluatorTests(unittest.TestCase):
    @unittest.skipUnless(HAVE_LIGHTGBM, "lightgbm not installed")
    def test_numpy_trees_reproduce_lightgbm(self):
        rng = np.random.default_rng(0)
        X = rng.normal(size=(4000, len(PANEL_FEATURES)))
        y = (X[:, 0] + 0.5 * X[:, 3] * X[:, 5] + rng.normal(size=4000) > 0).astype(float)
        exported, fitted = ml_rank.fit_trees(X, y)
        ours = TreeEnsembleModel(exported).predict(X)
        np.testing.assert_allclose(ours, fitted.predict_proba(X)[:, 1], atol=1e-9)

    def test_hand_built_tree(self):
        # Root splits on feature 0 at 1.0; left leaf +2, right leaf -2.
        model = TreeEnsembleModel({"trees": [dict(feature=[0, -1, -1], threshold=[1.0, 0, 0],
                                                  left=[1, -1, -1], right=[2, -1, -1], value=[0, 2.0, -2.0])]})
        p = model.predict(np.array([[0.5] + [0] * 19, [1.0] + [0] * 19, [1.5] + [0] * 19]))
        np.testing.assert_allclose(p, 1 / (1 + np.exp(-np.array([2.0, 2.0, -2.0]))))  # 1.0 <= 1.0 goes left


class RankerTests(unittest.TestCase):
    def ranker(self, top_n=3, smooth=5):
        # A logistic model that only looks at a stock's 21-day return rank.
        coef = [0.0] * len(PANEL_FEATURES)
        coef[PANEL_FEATURES.index("xs_r21")] = 5.0
        model = dict(type="logistic_regression", features=PANEL_FEATURES, mu=[0.0] * len(coef),
                     sigma=[1.0] * len(coef), coef=coef, intercept=0.0)
        directory = tempfile.mkdtemp()
        Path(directory, "m.json").write_text(json.dumps(model))
        return MLRanker("m.json", "ml_test", top_n=top_n, smooth=smooth, model_dir=directory)

    def test_holds_exactly_top_n_by_recent_strength(self):
        prices = random_walks()
        ranker = self.ranker()
        signals = ranker.universe_signals(prices)
        self.assertEqual(sum(signals.values()), 3)
        best = ranker.scores(prices).sort_values(ascending=False).index[:3]
        self.assertEqual({s for s, v in signals.items() if v}, set(best))

    def test_stock_without_todays_features_is_not_eligible(self):
        prices = random_walks()
        prices["S0"] = prices["S0"].iloc[:-1]  # no bar for the latest session
        self.assertEqual(self.ranker(top_n=8).universe_signals(prices)["S0"], 0)

    def test_mismatched_feature_list_is_refused(self):
        directory = tempfile.mkdtemp()
        Path(directory, "old.json").write_text(json.dumps({"type": "logistic_regression", "features": ["r1"]}))
        with self.assertRaisesRegex(ValueError, "retrain"):
            MLRanker("old.json", "x", model_dir=directory)


class WalkForwardTests(unittest.TestCase):
    @unittest.skipUnless(HAVE_LIGHTGBM, "lightgbm not installed")
    def test_cli_manifest_and_exclusive_candidate_export(self):
        prices = random_walks(6, 350)
        model = dict(type="logistic_regression", mu=[0.] * 20, sigma=[1.] * 20, coef=[0.] * 20, intercept=0.)
        trees = dict(type="gradient_boosted_trees", trees=[])

        class FlatModel:
            def predict_proba(self, X):
                return np.full((len(X), 2), .5)

        with tempfile.TemporaryDirectory() as output, \
                patch.object(sys, "argv", ["ml_rank", "--symbols", *prices, "--export", "--outdir", output,
                                          "--oos-start", "2021-01-01", "--min-train", "1"]), \
                patch.object(ml_rank, "load_universe", return_value=prices), \
                patch.object(ml_rank, "fit_trees", return_value=(trees, FlatModel())), \
                patch.object(ml_rank, "fit_logistic", return_value=model):
            ml_rank.main()
            manifest = json.loads(Path(output, "manifest.json").read_text())
            self.assertEqual(manifest["feature_version"], "rsi-v2")
            self.assertEqual(manifest["universe"], sorted(prices))
            self.assertEqual(manifest["ic_block"], 10)
            for file in ["ml_logreg_v2.json", "ml_gbt.json"]:
                candidate = MLRanker(file, "fixture", model_dir=str(Path(output, "candidates")))
                self.assertEqual(candidate.meta["manifest"], manifest)
                self.assertAlmostEqual(candidate.probabilities(prices).iloc[-1], .5)
            with self.assertRaises(FileExistsError):
                ml_rank.main()

    def test_incomplete_export_stops_before_training(self):
        with tempfile.TemporaryDirectory() as output, \
                patch.object(sys, "argv", ["ml_rank", "--symbols", *[f"S{i}" for i in range(6)],
                                           "--export", "--outdir", output]), \
                patch.object(ml_rank, "load_universe", return_value=random_walks(5)), \
                patch.object(ml_rank, "build_dataset", side_effect=AssertionError("training reached")):
            with self.assertRaisesRegex(ValueError, "S5"):
                ml_rank.main()

    def test_opening_cost_drawdown_and_missing_return(self):
        def evaluate(moves, cost):
            frame = pd.DataFrame({"S": moves}, index=pd.bdate_range("2025-01-02", periods=len(moves)))
            return ml_rank.portfolio(None, frame, frame.fillna(0) * 0 + 1, cost)

        flat = evaluate([0, 0, 0], 5)
        self.assertAlmostEqual(flat["daily"].iloc[0], 1 / 1.0005 - 1)
        self.assertAlmostEqual(flat["turnover_per_year"], (1 / 1.0005) * 252 / 3)
        self.assertAlmostEqual(evaluate([0, -.10, .01], 0)["max_drawdown"], -.10)
        with self.assertRaisesRegex(ValueError, "missing"):
            evaluate([0, np.nan, .01], 0)

    def test_lagged_common_dates_warmup_slot_sizing_and_benchmarks(self):
        dates = pd.bdate_range("2023-01-02", periods=230)
        prices = {s: pd.DataFrame({"close": 100.}, index=dates) for s in "ABCDEF"}
        prices["A"].loc[dates[-5]:, "close"] = [101, 202, 404, 808, 808]
        index = pd.MultiIndex.from_product([dates[-5:], list(prices)], names=["date", "symbol"])
        oos = pd.DataFrame({"p_logreg": np.tile([.9, .8, .7, .6, .5, .4], 5),
                            "p_gbt": np.tile([.8, .9, .7, .6, .5, .4], 5),
                            "fwd": np.tile([.1, .2, .4, .3, .5, .6], 5)}, index=index)
        table, books = ml_rank.evaluate(oos, prices, 1, 1, 0)
        for book in books.values():
            self.assertTrue(book["daily"].index.equals(dates[-4:]))
            self.assertAlmostEqual(book["daily"].iloc[0], 0)
        self.assertAlmostEqual(books["ML logreg"]["daily"].iloc[1], 1)
        self.assertAlmostEqual(books["Rotation top-3 (no ML)"]["daily"].iloc[1], 1/3)
        hold, equal = books["Buy and hold (once)"], books["Daily equal weight"]
        self.assertAlmostEqual(hold["daily"].iloc[2], 2/7)
        self.assertAlmostEqual(equal["daily"].iloc[2], 1/6)
        self.assertGreater(equal["turnover_per_year"], hold["turnover_per_year"])
        self.assertEqual(table.loc["ML logreg", "overlap_with_other_ml"], 0)
        self.assertEqual(table.loc["ML logreg", "costs_usd"], 0)
        sparse = oos.loc[(slice(None), ["A", "B"]), :]
        _, books = ml_rank.evaluate(sparse, prices, 5, 1, 0)
        self.assertAlmostEqual(books["ML logreg"]["daily"].iloc[1], 1/5)

    def test_rotation_keeps_warmup_but_uses_same_daily_eligibility_as_ml(self):
        dates = pd.bdate_range("2024-01-02", periods=250)
        prices = {s: pd.DataFrame({"close": 100.}, index=dates) for s in "ABCDEF"}
        prices["F"] = prices["F"].iloc[-165:].copy()
        prices["F"].loc[dates[-5]:, "close"] = [200, 300, 600, 1200, 1200]
        index = pd.MultiIndex.from_product([dates[-5:], list("ABCDE")], names=["date", "symbol"])
        oos = pd.DataFrame(dict(p_logreg=.5, p_gbt=.5, fwd=.1), index=index)
        oos.loc[(dates[-1], "F"), :] = [.9, .9, .1]
        _, books = ml_rank.evaluate(oos, prices, 3, 1, 0)
        np.testing.assert_allclose(books["Rotation top-3 (no ML)"]["daily"], 0)
        self.assertGreater(books["Buy and hold (once)"]["daily"].iloc[1], 0)

    def test_missing_mark_preserves_predictions_without_exporting_candidates(self):
        prices = random_walks(6, 350)
        dates = prices["S0"].index[-5:]
        prices["S0"] = prices["S0"].drop(dates[-2])
        index = pd.MultiIndex.from_product([dates, list(prices)], names=["date", "symbol"])
        oos = pd.DataFrame(dict(p_logreg=.5, p_gbt=.5, fwd=.1), index=index)
        with tempfile.TemporaryDirectory() as output, patch.object(
                sys, "argv", ["ml_rank", "--symbols", *prices, "--export", "--outdir", output]), patch.object(
                ml_rank, "load_universe", return_value=prices), patch.object(
                ml_rank, "walk_forward", return_value=oos):
            with self.assertRaisesRegex(ValueError, "missing held"):
                ml_rank.main()
            path, = Path(output).glob("incomplete-*/oos_predictions.csv")
            self.assertEqual(len(pd.read_csv(path)), len(oos))
            self.assertEqual(json.loads(path.with_name("manifest.json").read_text())["evaluation_status"],
                             "invalid")
            self.assertFalse((Path(output) / "candidates").exists())
            self.assertFalse((Path(output) / "evaluation.csv").exists())

    def test_ic_block_bootstrap_repeatability_and_disjoint_sensitivity(self):
        rng = np.random.default_rng(7)
        index = pd.MultiIndex.from_product([pd.bdate_range("2025-01-02", periods=90), list("ABCDEF")],
                                           names=["date", "symbol"])
        frame = pd.DataFrame(rng.normal(size=(len(index), 2)), index=index, columns=["p", "fwd"])
        first = ml_rank.rank_skill(frame, "p")
        self.assertEqual(first, ml_rank.rank_skill(frame, "p"))
        self.assertEqual(first["ic_non_overlapping_days"], 18)
        self.assertLess(first["ic_ci_low"], first["ic_mean"])
        self.assertGreater(first["ic_ci_high"], first["ic_mean"])

    def test_each_fit_sees_only_labels_resolved_before_its_quarter(self):
        data = ml_rank.build_dataset(random_walks(n_days=700), horizon=5)
        sizes = []

        def fake_fit(X, y):
            sizes.append(len(y))
            return dict(type="logistic_regression", mu=[0.0] * X.shape[1], sigma=[1.0] * X.shape[1],
                        coef=[0.0] * X.shape[1], intercept=0.0)

        with patch.object(ml_rank, "fit_logistic", side_effect=fake_fit), \
                patch.object(ml_rank, "fit_trees", side_effect=lambda X, y: (fake_fit(X, y), None)):
            ml_rank.walk_forward(data, "2021-07-01", min_train=1)
        labeled = data.dropna(subset=["y", "label_date"])
        dates = data.index.get_level_values("date")
        cutoffs = pd.date_range("2021-07-01", dates.max(), freq="QS")
        expected = [int((labeled["label_date"] < c).sum()) for c in cutoffs]
        self.assertEqual(sizes[0::2], expected)  # logistic fits; trees fit on the same rows
        self.assertEqual(sizes[1::2], expected)


if __name__ == "__main__":
    unittest.main()

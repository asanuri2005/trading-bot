"""Walk-forward training and evaluation for the version-2 ML books.

Both models answer the same question: will this stock beat the median
watchlist stock over the next `horizon` sessions? Both use the same
PANEL_FEATURES (strategies.py) and the same walk-forward referee:

  * quarterly refits, each trained only on rows whose label had fully
    resolved before the quarter began, then scored on that quarter
  * logistic regression standardizes with the training window's statistics
  * LightGBM hyperparameters are fixed below before any result is seen;
    tuning them on these results would turn the evaluation into a fit

Logistic regression is the baseline. The trees are worth keeping only if
they beat it out of sample, and both are worth something only if they beat
holding the whole watchlist.

Daily research averages each stock's probability over the last `smooth`
sessions. Finalized prices at close t decide a rebalance at close t+1.
The near-close paper workflow uses earlier inputs and a different clock.

Usage:
  python ml_rank.py --symbols TSM COP SCCO ... --start 2005-01-01
  python ml_rank.py --watchlist watchlist.txt --start 2005-01-01 --export
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

from aws.src.shared.portfolio import advance
from data_loader import load_prices
from ml_train import fit_logreg
from research_manifest import write_manifest
from strategies import FEATURE_VERSION, PANEL_FEATURES, LogisticModel, TreeEnsembleModel, compute_panel_features

MIN_PEERS = 3
MIN_COVERAGE = .8
BOOTSTRAP_SEED = 7
BOOTSTRAP_DRAWS = 1000
BOOK_BUDGET = 12000

# Fixed in advance. Shallow trees, many samples per leaf, slow learning and
# row/column subsampling: financial data is small and noisy, so the trees
# must be kept from memorizing it.
GBT_PARAMS = dict(n_estimators=300, learning_rate=0.03, num_leaves=7, max_depth=3,
                  min_child_samples=500, subsample=0.8, subsample_freq=1,
                  colsample_bytree=0.8, reg_lambda=1.0, random_state=7, verbose=-1)


# ------------------------------------------------------------------ data
def load_universe(symbols: list[str], start: str) -> dict[str, pd.DataFrame]:
    prices = {}
    for symbol in symbols:
        try:
            prices[symbol] = load_prices(symbol, start)
        except Exception as exc:  # report and continue; the universe shrinks visibly
            print(f"  skipped {symbol}: {exc}")
    return prices


def _closes(prices):
    for symbol, px in prices.items():
        if (px.empty or not px.index.is_unique or not px.index.is_monotonic_increasing
                or (px.close <= 0).any() or not np.isfinite(px.close).all()):
            raise ValueError(f"invalid close history for {symbol}")
    return pd.concat({s: prices[s]["close"] for s in sorted(prices)}, axis=1, sort=True)


def build_dataset(prices: dict[str, pd.DataFrame], horizon: int) -> pd.DataFrame:
    """Resolve on the exact Nth subsequent session in the observed market union.

    The peer set contains stocks with complete features at the origin and
    valid prices at that common endpoint. Require at least three (including
    the stock itself) and 80% of the origin's feature-complete universe.
    """
    if horizon < 1:
        raise ValueError("horizon must be positive")
    close = _closes(prices)
    data = compute_panel_features(prices)
    fwd = close.shift(-horizon) / close - 1
    data["fwd"] = fwd.rename_axis(index="date", columns="symbol").stack().reindex(data.index)
    peers = data.groupby(level="date")["fwd"]
    count = peers.transform("count")
    valid = (count >= MIN_PEERS) & (count >= MIN_COVERAGE * peers.transform("size")) & data.fwd.notna()
    data["y"] = (data.fwd > peers.transform("median")).astype(float).where(valid)
    resolved = close.index.to_series().shift(-horizon)
    data["label_date"] = data.index.get_level_values("date").map(resolved).where(valid)
    return data


# ---------------------------------------------------------------- models
def fit_logistic(X: np.ndarray, y: np.ndarray) -> dict:
    mu, sd = X.mean(axis=0), X.std(axis=0)
    sd[sd == 0] = 1.0
    w, b = fit_logreg((X - mu) / sd, y, l2=1.0)
    return dict(type="logistic_regression", mu=mu.tolist(), sigma=sd.tolist(),
                coef=w.tolist(), intercept=float(b))


def fit_trees(X: np.ndarray, y: np.ndarray) -> tuple[dict, object]:
    import lightgbm as lgb

    model = lgb.LGBMClassifier(**GBT_PARAMS).fit(X, y)
    return export_trees(model.booster_), model


def export_trees(booster) -> dict:
    """Flatten LightGBM's tree dump into the node arrays TreeEnsembleModel reads."""
    trees = []
    for info in booster.dump_model()["tree_info"]:
        nodes = dict(feature=[], threshold=[], left=[], right=[], value=[])

        def visit(node):
            i = len(nodes["feature"])
            for k in nodes:
                nodes[k].append(None)
            if "leaf_value" in node:
                nodes["feature"][i], nodes["threshold"][i] = -1, 0.0
                nodes["left"][i] = nodes["right"][i] = -1
                nodes["value"][i] = float(node["leaf_value"])
                return i
            if node.get("decision_type") != "<=" or node.get("missing_type") == "Zero":
                raise ValueError(f"unsupported split {node.get('decision_type')}/{node.get('missing_type')}")
            nodes["feature"][i] = int(node["split_feature"])
            nodes["threshold"][i] = float(node["threshold"])
            nodes["value"][i] = 0.0
            nodes["left"][i] = visit(node["left_child"])
            nodes["right"][i] = visit(node["right_child"])
            return i

        visit(info["tree_structure"])
        trees.append(nodes)
    return dict(type="gradient_boosted_trees", trees=trees)


def predict(model: dict, X: np.ndarray) -> np.ndarray:
    return (TreeEnsembleModel if model["type"] == "gradient_boosted_trees" else LogisticModel)(model).predict(X)


# ----------------------------------------------------------- walk-forward
def walk_forward(data: pd.DataFrame, oos_start: str, min_train: int) -> pd.DataFrame:
    """Out-of-sample probabilities from both models, refit every quarter."""
    dates = data.index.get_level_values("date")
    cutoffs = list(pd.date_range(oos_start, dates.max(), freq="QS"))
    labeled = data.dropna(subset=["y", "label_date"])
    chunks = []
    for i, cut in enumerate(cutoffs):
        nxt = cutoffs[i + 1] if i + 1 < len(cutoffs) else dates.max() + pd.Timedelta(days=1)
        train = labeled[labeled["label_date"] < cut]
        test = data[(dates >= cut) & (dates < nxt)]
        if len(train) < min_train or test.empty:
            continue
        Xtr, ytr = train[PANEL_FEATURES].to_numpy(float), train["y"].to_numpy(float)
        Xte = test[PANEL_FEATURES].to_numpy(float)
        logistic = fit_logistic(Xtr, ytr)
        trees, _ = fit_trees(Xtr, ytr)
        chunk = test[["fwd", "y"]].copy()
        chunk["p_logreg"] = predict(logistic, Xte)
        chunk["p_gbt"] = predict(trees, Xte)
        chunks.append(chunk)
        print(f"  fit {len(chunks):>2}: train rows {len(train):>7,} -> {cut:%Y-%m-%d} scored {len(test):>5,}")
    if not chunks:
        raise ValueError("No eligible walk-forward windows; lower --min-train or start earlier")
    return pd.concat(chunks).sort_index()


# ------------------------------------------------------------- evaluation
def rank_skill(oos: pd.DataFrame, column: str, horizon: int = 5) -> dict:
    """95% circular block bootstrap of mean daily IC, plus disjoint observations."""
    scored = oos.dropna(subset=["fwd", column] + (["y"] if "y" in oos else []))
    ranks = scored.groupby(level="date")[[column, "fwd"]].rank()
    scores, outcomes = ranks[column].unstack("symbol"), ranks["fwd"].unstack("symbol")
    valid = (scores.count(axis=1) >= 5) & (scores.std(axis=1) > 0) & (outcomes.std(axis=1) > 0)
    ic = scores[valid].corrwith(outcomes[valid], axis=1).dropna().sort_index()
    block = 2 * horizon
    low = high = np.nan
    if len(ic) >= 2 * block:
        rng = np.random.default_rng(BOOTSTRAP_SEED)
        starts = rng.integers(len(ic), size=(BOOTSTRAP_DRAWS, int(np.ceil(len(ic) / block))))
        indices = (starts[:, :, None] + np.arange(block)) % len(ic)
        means = ic.to_numpy()[indices.reshape(BOOTSTRAP_DRAWS, -1)[:, :len(ic)]].mean(axis=1)
        low, high = np.quantile(means, [.025, .975])
    disjoint = ic.iloc[::horizon]
    return dict(ic_mean=float(ic.mean()), ic_days=len(ic), ic_ci_low=float(low), ic_ci_high=float(high),
                ic_non_overlapping=float(disjoint.mean()), ic_non_overlapping_days=len(disjoint),
                ic_positive_days=float((ic > 0).mean()))


def _value(close: pd.DataFrame, weights: pd.DataFrame, cost_bps: float, hold=False) -> dict:
    """Value targets already known before each execution close using the shared book."""
    if close.empty or not close.index.equals(weights.index) or not np.isfinite(weights).all().all():
        raise ValueError("missing execution dates or weights")
    state, daily = None, []
    turnover = costs = 0.
    for prices, targets in zip(close.to_dict("records"), weights.to_dict("records")):
        wanted = {s: w for s, w in targets.items() if w}
        marks = {s: p for s, p in prices.items() if pd.notna(p)}
        state = advance(state, marks, wanted, BOOK_BUDGET, cost_bps, hold=hold)
        daily.append(state["day_ret"])
        turnover += state["turnover"]
        costs += state["costs"]
    daily = pd.Series(daily, index=close.index)
    equity = (1 + daily).cumprod()
    years = len(daily) / 252
    sd = daily.std()
    return dict(cagr=float(equity.iloc[-1] ** (1 / years) - 1),
                sharpe=float(daily.mean() / sd * np.sqrt(252)) if sd > 0 else np.nan,
                max_drawdown=float((equity / equity.cummax().clip(lower=1) - 1).min()),
                turnover_per_year=turnover / years, costs_usd=costs, sessions=len(daily), daily=daily)


def portfolio(oos, returns: pd.DataFrame, picks: pd.DataFrame, cost_bps: float) -> dict:
    """Compatibility adapter for pre-scheduled picks and close-to-close returns.

    Row zero opens at a unit price. The evaluator below uses dated closes
    directly and lags decisions before passing them to the same engine.
    """
    if returns.empty or not returns.index.equals(picks.index) or returns.iloc[1:].isna().any().any():
        raise ValueError("missing session return")
    close = 1 + returns
    close.iloc[0] = 1
    weights = picks.div(picks.sum(axis=1).clip(lower=1), axis=0)
    return _value(close.cumprod(), weights, cost_bps)


def evaluate(oos: pd.DataFrame, prices: dict[str, pd.DataFrame], top_n: int, smooth: int,
             cost_bps: float, horizon: int = 5) -> tuple[pd.DataFrame, dict]:
    close = _closes(prices)
    dates = oos.index.get_level_values("date")
    window = close.loc[dates.min():dates.max()]
    if (len(window) < 2 or not window.index.isin(dates).all() or
            not np.isfinite(oos[["p_logreg", "p_gbt"]]).all().all()):
        raise ValueError("missing OOS predictions or execution dates")

    def top(scores, slots):
        ranked = scores.rank(axis=1, ascending=False, method="first")
        return (ranked <= slots).astype(float) / min(slots, len(prices))

    def replay(weights, hold=False):
        return _value(window.iloc[1:], weights.shift(1).iloc[1:], cost_bps, hold)

    results, allocations = {}, []
    for name, column in (("ML logreg", "p_logreg"), ("ML trees (GBT)", "p_gbt")):
        p = oos[column].unstack("symbol").reindex_like(window)
        weights = top(p.rolling(smooth, min_periods=1).mean().where(p.notna()), top_n)
        allocations.append(weights.iloc[:-1])
        results[name] = dict(**replay(weights), **rank_skill(oos, column, horizon))
    overlap = np.minimum(*allocations).sum(axis=1).mean()
    for result in results.values():
        result["overlap_with_other_ml"] = float(overlap)
    momentum = close.pct_change(126, fill_method=None).loc[window.index]
    # Use full pre-window history for momentum but only rank stocks that
    # both models could score on the decision date.
    eligible = oos["p_logreg"].unstack("symbol").reindex_like(window).notna()
    results["Rotation top-3 (no ML)"] = replay(top(momentum.where(eligible), 3))
    # Same cohort for both benchmarks, fixed at the first decision.
    cohort = window.iloc[0].notna().astype(float)
    equal = pd.DataFrame([cohort / cohort.sum()] * len(window), index=window.index)
    results["Buy and hold (once)"] = replay(equal, hold=True)
    results["Daily equal weight"] = replay(equal)
    table = pd.DataFrame({k: {m: v for m, v in r.items() if m != "daily"} for k, r in results.items()}).T
    return table, results


# ------------------------------------------------------------------ main
def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols", nargs="*", default=[])
    ap.add_argument("--watchlist", help="file with one ticker per line; '#' comments allowed")
    ap.add_argument("--start", default="2005-01-01")
    ap.add_argument("--oos-start", default="2012-01-01")
    ap.add_argument("--horizon", type=int, default=5)
    ap.add_argument("--top-n", type=int, default=5)
    ap.add_argument("--smooth", type=int, default=5)
    ap.add_argument("--min-train", type=int, default=20000)
    ap.add_argument("--cost-bps", type=float, default=5.0)
    ap.add_argument("--outdir", default="output/ml_rank")
    ap.add_argument("--export", action="store_true", help="write new candidates under OUTDIR/candidates")
    args = ap.parse_args()

    symbols = [s.upper() for s in args.symbols]
    if args.watchlist:
        for line in Path(args.watchlist).read_text().splitlines():
            line = line.split("#")[0].strip().upper()
            if line:
                symbols.append(line)
    symbols = sorted(set(symbols))
    if len(symbols) < 6:
        ap.error("need at least 6 symbols for a cross-sectional ranking")
    out = Path(args.outdir)
    out.mkdir(parents=True, exist_ok=True)

    print(f"loading {len(symbols)} symbols from {args.start}...")
    prices = load_universe(symbols, args.start)
    if missing := set(symbols) - set(prices):
        raise ValueError(f"missing required symbols: {sorted(missing)}")
    if min(args.horizon, args.top_n, args.smooth, args.min_train) < 1:
        ap.error("horizon, top-n, smooth and min-train must be positive")
    candidates = out / "candidates"
    if args.export and candidates.exists():
        raise FileExistsError(f"choose a fresh --outdir to preserve {candidates}")
    data = build_dataset(prices, args.horizon)
    labeled = data.dropna(subset=["y", "label_date"])
    if args.export and (missing := set(symbols) - set(labeled.index.get_level_values("symbol"))):
        raise ValueError(f"no eligible training rows for {sorted(missing)}")
    print(f"dataset: {len(data):,} rows, {data['y'].notna().sum():,} labeled, "
          f"{data.index.get_level_values('date').min():%Y-%m-%d} to {data.index.get_level_values('date').max():%Y-%m-%d}")

    print("walk-forward:")
    oos = walk_forward(data, args.oos_start, args.min_train)
    try:
        table, results = evaluate(oos, prices, args.top_n, args.smooth, args.cost_bps, args.horizon)
    except ValueError as exc:
        # Preserve training work separately from any prior successful evaluation.
        incomplete = Path(tempfile.mkdtemp(prefix="incomplete-", dir=out))
        oos.to_csv(incomplete / "oos_predictions.csv")
        write_manifest(incomplete, prices, args.cost_bps, vars(args), evaluation_status="invalid",
                       calendar_policy="union of observed sessions, exact horizon endpoint, no forward fill",
                       failure=str(exc), gbt=GBT_PARAMS, logistic=dict(l2=1., lr=.5, iters=800))
        raise ValueError(f"{exc}. Unevaluated predictions saved in {incomplete}") from exc
    pretty = table.copy()
    for c in ("cagr", "max_drawdown", "ic_positive_days"):
        pretty[c] = pretty[c].map(lambda v: f"{v:.1%}" if pd.notna(v) else "")
    for c in ("sharpe", "turnover_per_year", "costs_usd"):
        pretty[c] = pretty[c].map(lambda v: f"{v:.2f}" if pd.notna(v) else "")
    pretty["ic_mean"] = pretty["ic_mean"].map(lambda v: f"{v:.4f}" if pd.notna(v) else "")
    span = oos.index.get_level_values("date")
    print(f"\nout-of-sample {span.min():%Y-%m-%d} to {span.max():%Y-%m-%d}, top {args.top_n}, "
          f"smooth {args.smooth}, {args.cost_bps:g} bps per side:\n{pretty.to_string()}")
    table.to_csv(out / "evaluation.csv")
    oos.to_csv(out / "oos_predictions.csv")
    daily = pd.DataFrame({name: result["daily"] for name, result in results.items()})
    daily.to_csv(out / "daily_returns.csv")
    import lightgbm
    manifest = write_manifest(
        out, prices, args.cost_bps, vars(args), budget=BOOK_BUDGET,
        calendar_policy="union of observed sessions, exact horizon endpoint, no forward fill",
        minimum_peers=MIN_PEERS, minimum_coverage=MIN_COVERAGE, peer_pool="complete features at origin",
        first_fill=str(daily.index.min()), last_valuation=str(daily.index.max()),
        rotation_eligibility="same-day ML score availability, with pre-window momentum history",
        benchmark_cohort=sorted(s for s, px in prices.items() if span.min() in px.index),
        overlap="mean sum of smaller target weights for the two ML books on executable decisions",
        ic_method="95% circular block bootstrap, disjoint IC sampled at horizon intervals",
        ic_block=2 * args.horizon, ic_seed=BOOTSTRAP_SEED, ic_draws=BOOTSTRAP_DRAWS,
        gbt=GBT_PARAMS, lightgbm_version=lightgbm.__version__, logistic=dict(l2=1., lr=.5, iters=800))

    if not args.export:
        return
    X, y = labeled[PANEL_FEATURES].to_numpy(float), labeled["y"].to_numpy(float)
    trees, fitted = fit_trees(X, y)
    # The numpy evaluator must reproduce LightGBM exactly, or the live book
    # would trade a different model from the one evaluated here.
    gap = np.abs(predict(trees, X[:5000]) - fitted.predict_proba(X[:5000])[:, 1]).max()
    if gap > 1e-9:
        raise ValueError(f"numpy tree evaluation differs from LightGBM by {gap}")
    common = dict(features=PANEL_FEATURES, feature_version=FEATURE_VERSION, manifest=manifest,
                  label=f"beats_peer_median_fwd_{args.horizon}d",
                  trained_on=sorted(prices), trained_through=str(labeled.index.get_level_values("date").max().date()),
                  labels_resolved_through=str(labeled["label_date"].max().date()),
                  training_args=vars(args), exported_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                  feature_code_sha256=manifest["source_sha256"]["strategies.py"])
    candidates.mkdir()
    for filename, model, label in (("ml_logreg_v2.json", fit_logistic(X, y), "ML logreg"),
                                   ("ml_gbt.json", trees, "ML trees (GBT)")):
        metrics = {k: (v if np.isfinite(v) else None) for k, v in results[label].items() if k != "daily"}
        model.update(common, walk_forward_result=metrics)
        if model["type"] == "gradient_boosted_trees":
            model.update(params=GBT_PARAMS, lightgbm_version=lightgbm.__version__)
        path = candidates / filename
        with path.open("x", encoding="utf-8") as fp:
            json.dump(model, fp, allow_nan=False, separators=(",", ":"))
        print(f"exported {path} ({path.stat().st_size / 1024:.0f} KB)")
    print("Only the walk-forward numbers above are evidence; the exported models have seen all of it.")


if __name__ == "__main__":
    main()

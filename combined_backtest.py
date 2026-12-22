"""Backtest the portfolio the broker actually holds: seven books netted together.

Every active book gets an equal share of account equity. The executor's own
size_lots() turns weights into lots, including its 20% rebalance band, and the
shared cash book trades the net change with costs. A decision at one close
fills at the next close, as in the other research tools.

Differences from the paper account: budgets grow with equity (the account
keeps $12,000 per book and leaves $16,000 idle), orders below $5 are not
skipped, and fills are daily closes. The ML books are refitted quarterly on
labels resolved before each quarter; the frozen models are never used.

The pass mark is fixed in docs/RESEARCH_PROTOCOL.md.

  python combined_backtest.py --prices closes.csv --index spy.csv --outdir output/combined/watchlist
"""
import argparse
import concurrent.futures as futures
import contextlib
import io
import json
import os
from pathlib import Path

import numpy as np
import pandas as pd

import ml_rank
from portfolio_backtest import advance  # also puts aws/src on the path
from executor_handler import size_lots
from research_manifest import write_manifest
from strategies import (BreadthFilter, BufferedRotation, Ensemble, RSIMeanReversion,
                        TimeSeriesMomentum)

MIN_BARS = 210  # the live signal function's minimum history
BUDGET = 84000
BLOCK, DRAWS, SEED = 21, 2000, 7
HOLDS = ("Buy and hold", "Hold all, rebalanced")


# ------------------------------------------------------------- decisions
def _score_quarter(data, start, end):
    with contextlib.redirect_stdout(io.StringIO()):
        return ml_rank.walk_forward(data[data.index.get_level_values("date") < end], start, 20000)


def predictions(close, start, jobs):
    """ml_rank's walk-forward scores, one process per quarter."""
    data = ml_rank.build_dataset({s: close[[s]].dropna().set_axis(["close"], axis=1) for s in close}, 5)
    quarters = list(pd.date_range(start, close.index[-1], freq="QS"))
    ends = quarters[1:] + [close.index[-1] + pd.Timedelta(days=1)]
    with futures.ProcessPoolExecutor(jobs) as pool:
        return pd.concat(pool.map(_score_quarter, [data] * len(quarters), quarters, ends)).sort_index()


def decide(close, scores):
    """Each active book's target weights at every close, using data up to that close."""
    close = close[sorted(close)]
    live = close.notna() & (close.notna().cumsum() >= MIN_BARS)
    count = live.sum(axis=1).replace(0, np.nan)
    books = {}
    for strategy in (TimeSeriesMomentum(126), RSIMeanReversion(), Ensemble()):
        signals = pd.DataFrame({s: strategy.signals(close[[s]].dropna().set_axis(["close"], axis=1))
                                for s in close}).reindex(close.index)
        books[strategy.name] = signals.where(live, 0).div(count, axis=0)

    breadth = BreadthFilter()
    above = ((close > close.rolling(breadth.window).mean()) & live).sum(axis=1) / count
    books[breadth.name] = live.astype(float).mul(above > breadth.threshold, axis=0).div(count, axis=0)

    rotation = BufferedRotation(top_n=5, keep_until=10)
    rank = close.pct_change(rotation.lookback, fill_method=None).where(live).rank(
        axis=1, ascending=False, method="first").fillna(np.inf).to_numpy()
    picks, held = np.zeros_like(rank), np.array([], dtype=int)
    for i, row in enumerate(rank):
        kept = sorted((j for j in held if row[j] <= rotation.keep_until), key=lambda j: row[j])
        kept = kept[:rotation.top_n]
        fresh = [j for j in np.argsort(row, kind="stable") if np.isfinite(row[j]) and j not in kept]
        held = np.array(kept + fresh[:rotation.top_n - len(kept)], dtype=int)
        picks[i, held] = 1 / rotation.top_n
    books[rotation.name] = pd.DataFrame(picks, close.index, close.columns)

    for name, column in (("ml_logreg", "p_logreg"), ("ml_gbt", "p_gbt")):
        p = scores[column].unstack("symbol").reindex(index=close.index, columns=close.columns)
        mean = p.rolling(5, min_periods=1).mean().where(p.notna() & live)
        books[name] = (mean.rank(axis=1, ascending=False, method="first") <= 5) / 5
    return {name: weights.fillna(0) for name, weights in books.items()}


# ------------------------------------------------------------- valuation
def simulate(close, books, cost_bps=5):
    """Net the books' lots into one account. `books` holds the weights to fill at each close."""
    state, lots, rows = None, {}, []
    records = {name: weights.to_dict("records") for name, weights in books.items()}
    for i, (date, row) in enumerate(close.iterrows()):
        prices = row.dropna().to_dict()
        cash, held = (state["cash"], state["positions"]) if state else (BUDGET, {})
        if not set(held) <= set(prices):
            raise ValueError(f"missing price for a holding on {date:%Y-%m-%d}")
        equity = cash + sum(q * prices[s] for s, q in held.items())
        run = dict(config=dict(budget=equity / len(books)), books={
            name: dict(buy_and_hold=False, weights=daily[i]) for name, daily in records.items()})
        lots = size_lots(run, prices, lots, frozenset(prices))
        target = {}
        for book in lots.values():
            for symbol, lot in book.items():
                target[symbol] = target.get(symbol, 0) + lot["shares"] * prices[symbol] / equity
        # Lots inside the band can add up to slightly more than the account.
        excess = max(1, sum(target.values()))
        state = advance(state, prices, {s: w / excess for s, w in target.items()}, BUDGET, cost_bps)
        rows.append({k: state[k] for k in ("day_ret", "turnover", "costs")}
                    | {"exposure": state["capital"] / state["equity"]})
    return pd.DataFrame(rows, index=close.index)


def hold(close, cost_bps=5):
    """Buy every stock priced on the first day, then never trade."""
    close = close.loc[:, close.iloc[0].notna()]
    state, rows = None, []
    for prices in close.to_dict("records"):
        state = advance(state, prices, dict.fromkeys(prices, 1 / len(prices)), BUDGET, cost_bps, hold=True)
        rows.append({k: state[k] for k in ("day_ret", "turnover", "costs")} | {"exposure": 1.})
    return pd.DataFrame(rows, index=close.index)


def sharpe(returns, axis=0):
    return np.mean(returns, axis) / np.std(returns, axis, ddof=1) * 252**.5


def measure(frame):
    equity, years = (1 + frame.day_ret).cumprod(), len(frame) / 252
    return dict(cagr=equity.iloc[-1] ** (1 / years) - 1, sharpe=sharpe(frame.day_ret),
                max_drawdown=(equity / equity.cummax().clip(lower=1) - 1).min(),
                exposure=frame.exposure.mean(), turnover_per_year=frame.turnover.sum() / years,
                end_of_100=100 * equity.iloc[-1])


def sharpe_gap(ours, theirs):
    """Observed Sharpe difference with a paired circular block bootstrap 95% interval."""
    pair = np.column_stack([ours, theirs])
    starts = np.random.default_rng(SEED).integers(len(pair), size=(DRAWS, -(-len(pair) // BLOCK)))
    index = ((starts[:, :, None] + np.arange(BLOCK)) % len(pair)).reshape(DRAWS, -1)[:, :len(pair)]
    draws = np.array([np.subtract(*sharpe(pair[i])) for i in index])
    low, high = np.quantile(draws, [.025, .975])
    return dict(gap=float(np.subtract(*sharpe(pair))), low=float(low), high=float(high))


def evaluate(close, scores, index):
    decisions = decide(close, scores)
    window = close.loc[scores.index.get_level_values("date").min():]
    filled = {b: w.shift(1).loc[window.index[1]:] for b, w in decisions.items()}
    window = window.iloc[1:]
    live = close.notna() & (close.notna().cumsum() >= MIN_BARS)
    everything = {"all": live.astype(float).div(live.sum(axis=1), axis=0).shift(1).loc[window.index[0]:]}
    cohort = window.loc[:, everything["all"].iloc[0] > 0]
    runs = {"Combined": simulate(window, filled), "Buy and hold": hold(cohort),
            "Hold all, rebalanced": simulate(window, everything),
            "Index": hold(index.reindex(window.index)),
            "Combined, 10 bps": simulate(window, filled, 10),
            "Hold all, rebalanced, 10 bps": simulate(window, everything, 10),
            "Buy and hold, 10 bps": hold(cohort, 10),
            "Combined, same-close fill": simulate(
                window, {b: w.loc[window.index[0]:] for b, w in decisions.items()})}
    runs.update({f"Book: {b}": simulate(window, {b: w}) for b, w in filled.items()})
    return runs


def verdict(runs):
    """The four checks for one stock list. All must hold on every list."""
    ours, half = runs["Combined"].day_ret, len(runs["Combined"]) // 2
    gaps = {name: sharpe_gap(ours, runs[name].day_ret) for name in (*HOLDS, "Index")}
    return dict(gaps=gaps, checks={
        "higher Sharpe than both holds and the index": all(g["gap"] > 0 for g in gaps.values()),
        "95% interval above zero against both holds": all(gaps[n]["low"] > 0 for n in HOLDS),
        "still ahead of both holds at 10 bps": all(
            sharpe(runs["Combined, 10 bps"].day_ret) > sharpe(runs[f"{n}, 10 bps"].day_ret) for n in HOLDS),
        "ahead of both holds in each half": all(
            sharpe(ours.iloc[part]) > sharpe(runs[n].day_ret.iloc[part])
            for n in HOLDS for part in (slice(half), slice(half, None)))})


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--prices", required=True, help="CSV of adjusted closes: date, then one column per stock")
    parser.add_argument("--index", required=True, help="same format with one broad-market fund")
    parser.add_argument("--start", default="2012-01-01")
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--outdir", required=True)
    args = parser.parse_args()
    os.environ.setdefault("OMP_NUM_THREADS", "2")  # inherited by the worker processes
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "2")
    out = Path(args.outdir)
    out.mkdir(parents=True, exist_ok=True)
    close, index = (pd.read_csv(p, index_col=0, parse_dates=True) for p in (args.prices, args.index))
    scores = predictions(close, args.start, args.jobs)
    scores.to_csv(out / "scores.csv")
    runs = evaluate(close, scores, index)
    table, result = pd.DataFrame({k: measure(v) for k, v in runs.items()}).T, verdict(runs)
    table.to_csv(out / "summary.csv")
    pd.DataFrame({k: v.day_ret for k, v in runs.items()}).to_csv(out / "daily_returns.csv")
    (out / "verdict.json").write_text(json.dumps(result, indent=2, default=bool) + "\n")
    write_manifest(out, {s: close[[s]].dropna().set_axis(["close"], axis=1) for s in close}, 5, vars(args),
                   bootstrap=dict(block=BLOCK, draws=DRAWS, seed=SEED), gbt=ml_rank.GBT_PARAMS)
    window = runs["Combined"].index
    print(f"{window[0]:%Y-%m-%d} to {window[-1]:%Y-%m-%d}\n{table.round(3).to_string()}\n{json.dumps(result, indent=2, default=bool)}")


if __name__ == "__main__":
    main()

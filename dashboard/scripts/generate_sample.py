"""Build the fictional dashboard locally with the production accounting engine."""
import datetime as dt
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'aws/src'))
from shared.portfolio import advance

BOOKS = {
    'tsmom_126': 'TSMOM 6mo',
    'rsi2_lt10_r200': 'RSI-2 + 200d',
    'ml_logreg': 'ML LogReg',
    'xsmom_126_top5_keep10': 'Rotation top-5 (buffered)',
    'breadth_all_sma200_gt50': 'Hold all, breadth filter',
    'ens_2of3': 'Ensemble 2-of-3',
    'ml_gbt': 'ML Trees (GBT)',
    'buy_and_hold': 'Buy & hold',
}
SYMBOLS = [f"SIM{i:02}" for i in range(1, 51)]
BUDGET = 12000
HOLD = 'buy_and_hold'


def weights_for(book, day):
    # Illustrative allocations. The final session contains an overlapping pick.
    if book == HOLD:
        active = range(50)
    elif book == 'breadth_all_sma200_gt50':
        active = range(50) if day >= 6 else []
    elif book.startswith(('ml_', 'xsmom')):
        offset = {'ml_gbt': 23, 'ml_logreg': 7, 'xsmom_126_top5_keep10': 14}[book]
        first = offset + (day + 1) // 5
        active = [2 if book == 'ml_gbt' else 0, *range(first, first + 4)]
    else:
        period = {'tsmom_126': 2, 'rsi2_lt10_r200': 7, 'ens_2of3': 3}[book]
        active = [j for j in range(1, 50) if (j + day // 4) % period == 0]
    slots = 5 if book.startswith(('ml_', 'xsmom')) else 50
    return {s: 1 / slots if j in active else 0 for j, s in enumerate(SYMBOLS)}


def execution(allocations, quotes, date):
    """Signed paper quantities, with decisions and fills kept separate."""
    rows, trades = [], []
    stamp = date + 'T15:45:00-04:00'
    for i, symbol in enumerate(SYMBOLS):
        price = quotes[symbol] if i != 1 else None
        contributions = {}
        for book, weights in allocations.items():
            if book != HOLD:
                value = BUDGET * weights[symbol]
                contributions[book] = (math.floor(value / price * 1e4) / 1e4
                                       if price else None if value else 0)
        target = round(sum(contributions.values()), 4) if price else None
        held = 0 if i < 4 else target
        proposed = target if i < 4 else 0
        filled, status, reason = 0, "unchanged", "Already at target"
        if i == 0:
            status, reason = "blocked", "Above the $5,000 order limit"
        elif i == 1:
            status, reason = "deferred", "Execution quote expired"
        elif i == 2:
            filled, status, reason = 6.25, "partially_filled", "Awaiting the remaining shares"
        elif i == 3:
            filled, status, reason = proposed, "filled", "Paper order filled"
        if filled:
            trades.append(dict(ts=stamp, symbol=symbol, side="buy", qty=proposed,
                               decision_price=price, filled_qty=filled, price=round(price + .02, 2),
                               status=status))
        rows.append(dict(symbol=symbol, ts=stamp, contributions=contributions,
                         held_qty=held, target_qty=target, proposed_qty=proposed,
                         filled_qty=filled, residual_qty=round(proposed - filled, 4) if price else None,
                         status=status, reason=reason, decision_price=price,
                         buffered_usd=round(proposed * price * 1.02, 2) if price else None,
                         risk_reducing=False if price else None))
    return dict(ts=stamp, dry_run=False, status="executed", reason=None, symbols=rows,
                blocked_exits=[], unresolved_submissions=0), trades


def generate():
    dates = []
    day = dt.date(2026, 10, 1)
    while len(dates) < 20:
        if day.weekday() < 5:
            dates.append(day.isoformat())
        day += dt.timedelta(days=1)
    states, history = {}, {name: [] for name in BOOKS}
    for i, date in enumerate(dates):
        prices = {s: round(20 + 1.3*j + (i-19)*(.03 + .06*math.cos(j/2))
                           + 1.3*math.sin((i-19)/3 + j/2) + .35*math.cos(i+j), 2)
                  for j, s in enumerate(SYMBOLS)}
        if i == 19:
            prices[SYMBOLS[0]] = 20
        weights = {name: weights_for(name, i) for name in BOOKS}
        for name in BOOKS:
            state = states[name] = advance(states.get(name), prices, weights[name],
                                           budget=BUDGET, hold=name == HOLD)
            history[name].append(dict(date=date, cum_ret=state['cum_ret'], cum_pnl=state['cum_pnl']))
    reports = [dict(states[name], name=name, display=display, series=history[name])
               for name, display in BOOKS.items()]
    targets = []
    for name, values in weights.items():
        prior = weights_for(name, len(dates) - 2)
        targets.extend(dict(strategy=name, symbol=s, signal=int(w > 0),
                            weight=w, previous_weight=prior[s], price=prices[s])
                       for s, w in values.items())
    summary, trades = execution(weights, prices, date)
    generated = date + 'T21:15:00+00:00'
    latest = date + 'T15:39:48-04:00'
    return dict(
        schema_version=3, sample=True,
        sample_note='All prices, allocations, orders and balances are fictional.',
        experiment_id='illustrative-sample', start_date=dates[0], as_of=date,
        generated_at=generated, accounting='shadow_cash_inclusive', cost_bps=5,
        book_budget=BUDGET, model_hash='sample-only', account={'equity': 100124.82},
        orders_refreshed=True, orders_refreshed_at=generated,
        stale_publication=False, next_publication_due_at='2026-10-29T17:45:00-04:00',
        missing_batch=False, missing_sessions=[], no_trade=False, no_trade_reason=None,
        signal_timing='near_close', cutoff=date + 'T15:40:00-04:00',
        decision_at=date + 'T15:40:09-04:00', earliest_fill=date + 'T15:45:00-04:00',
        latest_input_at=latest, input_at={s: latest for s in SYMBOLS},
        late_symbols=[], missing_inputs=[], prior_close_symbols=[],
        prior_target_date=dates[-2], strategies=reports, targets=targets,
        trades=trades, execution=summary,
    )


if __name__ == '__main__':
    target = ROOT / 'dashboard/public/sample-data.json'
    target.write_text(json.dumps(generate(), indent=2, allow_nan=False) + '\n',
                      encoding='utf-8', newline='\n')
    print('Generated eight fictional books in dashboard/public/sample-data.json')

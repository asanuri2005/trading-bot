# Changelog

Notable changes to the trading bot. A release that changes the trading rules
starts a new experiment, so its results are compared only against books that
ran under the same rules.

## Unreleased

### Research
- Add `combined_backtest.py`, which tests the seven active books as the one
  netted portfolio the broker holds. It failed its preset pass mark on both the
  current stocks and the January 2012 Dow. See the
  [result](docs/RESEARCH_PROTOCOL.md#result-december-21-2026).

## v3.1.0 — 2026-12-20

A dashboard release. Trading rules, models, the stock list and the data format
are unchanged, so it continues experiment `paper-v7-20261216-01`.

### Dashboard
- Open with the leading strategy, its gap to buy and hold and the publication
  age, in front of a skyline that darkens on scroll.
- Replace the Recharts chart with a strategy race beside expandable standings
  that include opening costs. The compressed script fell from 163 to 63 kB.
- Replay the race one trading day at a time from published closes only.
- Show which strategies were ahead of buy and hold at each close in a daily
  history grid, and open that day's standings from it.
- Keep warnings that need attention apart from ordinary notes.
- Support keyboard use, phone layouts and reduced motion throughout.

### Operations
- Optional email delivery for all 11 alarms through Amazon SNS. See
  [Alarm delivery](GUIDE.md#alarm-delivery).
- Contributor guidelines that limit the size of commits and pull requests.

### Tests
- 252 Python tests and 43 dashboard tests. The dashboard was checked in Chrome
  only, not in Firefox, Safari, on a physical phone or with a screen reader.

## v3.0.0 — 2026-12-15

Experiment `paper-v7-20261216-01`, in a new Alpaca paper account starting at
$100,000. The [release notes](https://github.com/asanuri2005/trading-bot/releases/tag/v3.0.0)
give an overview. The entries below follow the two reviews before the release.

### December 15 review

- Preserve the last saved RSI-2 position in both standalone and ensemble decisions, including across missed sessions and late inputs. Save each ensemble vote so a later daily close cannot create or erase a near-close breakout. Use a fresh experiment ID for timing policy v7.
- Require fresh approval for a prior price when a returned provider bar superseded an unused review. Bind previews to previous evidence and nearby prices. Refuse archived reference reuse.
- Keep every book's last weights when a late bar leaves only prices older than that decision. The RUN and dashboard preserve the original signal prices, input times and decision date.
- Ignore non-session dates and unfinished bars on either side of a reviewed close. A preview made during trading hours no longer expires as that bar moves.
- Use a fresh experiment for up to 260 aligned sessions, at least 210, with at most five omitted dates. Disclose affected tickers and the effect on other stocks.
- Keep missing valuations blocked until provider recovery or an independently verified close. Add a leased review command, replay checks and dashboard disclosures. The command shows the closes either side, asks for a documented reason when a price is over 10% outside them, and can replace an entry until a valuation uses it.
- Alert on expired and canceled reductions with unfilled shares. Clear obsolete trim alerts after verified small adjustments. Support atomic attribution corrections and separate references for related transfers and dividends.
- Alert on rejected orders, retain blocked exits after refused sales and preserve numeric broker error codes privately. Keep skipped paper runs visible through same-session previews.
- Add a share adjustment command with offline validation, read-only preview, lease checks, transactional audit records and compensating reversals.

### December 14 review

- Record definitive submission refusals without blocking other symbols. Add leased operator recovery for independently verified nonacceptance.
- Keep effective paper attempts visible across retries, distinguish unavailable broker data, and let reporter lease contention trigger retry.
- Align late daily bars, wait briefly for clock skew, and add an offline quote coverage check. Restore daily eligibility for rotation and save diagnostic predictions on failed valuations.

- Require a fresh experiment and reviewed universe. Quarantine unexplained balances, including fractions. Record transfers and corporate adjustments explicitly. Keep deferred targets frozen and use cumulative fill evidence for retries.
- Add calendar-gated half-days, timestamped inputs, aligned quote fallback and chronological no-trade marks. Missing valuation prices still block replay.
- Resolve rank labels on common dates, version RSI, preserve legacy prediction semantics, use lagged cash accounting and save evaluation manifests. Historical performance and significance figures below predate these checks.
- Record each execution attempt and publish schema v3 with signed differences, fill status, stale data and prior weights. Keep the order cap unchanged and flag oversized exits.
- Put comparisons first, add book drill-down, combined exposure and searchable targets. Refresh the explicit synthetic sample and frontend test discovery.
- Bound active reads, restrict service permissions, retain the state table with point-in-time recovery and add session monitoring. Review the [rollout and rollback procedure](GUIDE.md) before applying any changes.

## v2.0.0 — 2026-11-23

Experiment `v2-20261123`, in a new Alpaca paper account starting at $100,000.
Design notes and backtest evidence: [docs/ACCOUNTING_AND_EXECUTION.md](docs/ACCOUNTING_AND_EXECUTION.md#version-2--november-23-2026-experiment-v2-20261123).

### Universe
- Expanded from 12 to 50 halal-screened stocks across nine sectors, chosen
  from the halal.sh triple-screened list. Only plainly "Compliant" stocks are
  included; those flagged Near Limit or Borderline are left out.
- Removed MU and WELL, which no longer pass the screen, and FCX and CEG,
  which are flagged Near Limit.

### Strategies
- **New: ML Trees (GBT).** Gradient-boosted trees trained with LightGBM and
  run in pure NumPy on Lambda, so the deployment gains no ML dependency.
- **Rebuilt: ML LogReg.** Now ranks stocks by the probability of beating
  their peers over 5 sessions and holds the top 5, instead of predicting
  whether each stock rises (which held nearly everything). It is the baseline
  the trees are measured against.
- **New: Hold all, breadth filter.** Holds every stock while most are above
  their 200-day average, otherwise cash.
- **Changed: Rotation** is now top 5 with a buffer: a holding is kept until it
  falls below 10th, which cut backtest turnover from 48x to 9x a year.
- **Removed: Dual momentum,** which matched Rotation on 99.9% of days.
- New walk-forward trainer, `ml_rank.py`, for the two ML books.

### Execution
- Fractional-share orders, so every stock fits a $12,000 book.
- Signals now use each stock's 15:40 price, acting the same session instead
  of a day later.
- Stock dividends paid in shares no longer stop the executor (this caused a
  missed session on November 20, 2026).
- Latest prices are fetched in one batch request, and the Alpaca client paces
  itself under the API rate limit.

### Dashboard
- Eight books, with a validated eighth series color.
- The order table shows only the current experiment's orders.

### Tests
- 77 Python tests (up from 51) and 6 dashboard tests. New coverage includes
  no-lookahead feature checks, numpy-versus-LightGBM equivalence, fractional
  sizing, the rotation buffer and the stock-dividend regression.

## v1 — 2026-09-11 to 2026-11-20

Experiment `cash-v2-20260911`: seven books over a 12-stock universe, with
whole-share paper execution from September 24. See
[docs/PAPER_LAUNCH_2026-09.md](docs/PAPER_LAUNCH_2026-09.md).

# Interpreting research outputs

Treat earlier performance and significance claims, including numbers in older design notes, source comments and exported model metadata, as historical until independently rerun. These corrections establish no performance change. The screened list has hindsight and survivorship biases. Calendar gaps affecting every feed cannot be detected from an observed union alone.

## Timing and cash

The daily research CLIs use signals known at a finalized close, place simulated changes at the **next** close, and give the intervening return to the old holdings. Only later changes accrue to newly bought units. This differs from the scheduled near-close decision and same-session simulated closing valuation. A true near-close replay requires timestamped pre-cutoff inputs. The close-only files cannot supply them.

Use the shared cash book for both strategy and reference. Turnover is gross executed buy plus sell notional divided by marked pretrade equity. A 5 basis point cost applies on each side, including entry. Cash limits scale purchases, idle cash earns zero, and the initial budget is a drawdown peak. Multi-asset CSV evaluation starts after common inception and 210 prior observations, rejects gaps, and retains the warm-up when restricting the comparison window. The single-stock strategy matrix uses each asset's own calendar. Compare only common dates within a column.

## Models and labels

The panel uses the sorted union of observed session dates. At an origin, require complete features and a price at the exact fifth subsequent session for the standard five-session horizon. Require at least three contributors including the focal stock and 80% coverage of feature-eligible stocks. Compare with the median of those same-endpoint returns. The endpoint must precede the fit quarter. Gaps never move a label to a later observation. The original single-stock trainer uses that asset's dates and directional labels separately.

New features use `rsi-v2`. Rising, falling and constant series converge to 100, 0 and 50. Existing unversioned artifacts continue to use the legacy `rsi-v1` path, including the original zero-loss behavior. Numeric inference fixtures check the three archived models. Changes to source hashes alone are insufficient to infer a change in predictions.

Report rank correlation (IC) on dates with at least five scores and nonconstant ranks. The 95% interval uses 1,000 circular block bootstrap draws with seed 7 and blocks twice the horizon. It is unavailable with fewer than two blocks. The secondary estimate samples every horizon-th usable observation to avoid overlapping labels. Interpret these as sensitivity checks, especially on short histories.

The two ML books smooth probabilities and reserve a fixed slot per pick. Unfilled slots remain cash. Overlap is the mean sum of common portfolio weights across shared decision dates. The rotation comparator uses pre-evaluation momentum history and ranks only symbols with ML scores on that decision date. A shorter history cannot enter the comparison early on momentum alone. Buy once and daily equal weight use the same initial cohort and are separate comparisons. A required holding or target without a valuation price blocks the result.

## Combined portfolio pass mark

Fixed on December 21, 2026, before the first run of `combined_backtest.py`. The paper account holds seven books netted together, so that portfolio is tested as a whole from January 2012, at 5 basis points per side, with fills one close after each decision.

Two stock lists are used. The 50 current stocks are flattered by hindsight. The second list is the Dow Jones Industrial Average as it stood in January 2012, chosen before the test window begins. Alcoa and United Technologies use their successor tickers (AA, RTX) and Kraft uses MDLZ. DuPont is left out because its ticker now carries Dow Chemical's history. The second list is for research only and has not been screened for trading.

The combined portfolio passes only if all four hold on both lists:

1. Its Sharpe ratio is higher than buying the same stocks once, holding them all with rebalancing, and SPY.
2. The 95% interval for its Sharpe lead over both ways of holding the stocks stays above zero (paired circular block bootstrap, 21-session blocks, 2,000 draws, seed 7).
3. It still leads both at 10 basis points per side.
4. It leads both in each half of the period.

Idle cash earns nothing, and the Sharpe ratio uses no risk-free rate. Return, drawdown and exposure are reported beside the result and do not change it. A failure is not a reason to adjust the rules and test again on the same data.

### Result, December 21, 2026

The combined portfolio failed all four checks on both lists. Fills run from January 4, 2012 to December 18, 2026.

| | Return a year | Sharpe | Worst drop | Average invested |
|---|---:|---:|---:|---:|
| **Current 50 stocks:** combined | 16.9% | 1.11 | -24.5% | 73% |
| Buy once and hold | 19.5% | 1.01 | -32.2% | 100% |
| Hold all, rebalanced | 20.5% | 1.15 | -35.7% | 99% |
| **Dow, January 2012:** combined | 9.1% | 0.79 | -27.3% | 73% |
| Buy once and hold | 12.8% | 0.83 | -35.8% | 100% |
| Hold all, rebalanced | 14.0% | 0.90 | -36.3% | 99% |
| **SPY** | 14.3% | 0.89 | -33.7% | 100% |

- Against holding all with rebalancing, the Sharpe gap was -0.04 on the current stocks (95% interval -0.34 to 0.23) and -0.11 on the Dow (-0.33 to 0.07). The intervals include zero, so this shows no reliable lead rather than a proven shortfall.
- Drawdowns were smaller, with about a quarter of the account in cash on average.
- The portfolio turned over about 28 to 30 times a year. At 10 basis points per side its yearly return fell by about 1.6 points.
- Filling at the decision close, which is optimistic, raised the Sharpe ratio on the current stocks to 1.17, just above holding all (1.15). On the Dow it fell to 0.78, so the portfolio still fails.
- An independent calculation without the lot sizing or cash book matched daily returns with a correlation above 0.999.

## Reproduction

Keep the input files with the output manifest, configuration, daily results and model candidates. If the ranking evaluator rejects a valuation after walk-forward training, it saves predictions and an invalid manifest in a separate `incomplete-*` directory. These files are for diagnosis only. Correct the input and rerun in a fresh directory before evaluating or exporting candidates. Manifests capture the checked-out revision, source and dated close fingerprints, windows, policy, parameters and execution convention. File hashes distinguish working-tree changes at the same commit. Downloaded data can be revised. For exact reproduction, retain the original data privately. Do not infer readiness for model promotion from fixture results.

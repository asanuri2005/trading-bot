# Paper Ledger · Serverless Trading Bot

[![CI](https://github.com/asanuri2005/trading-bot/actions/workflows/ci.yml/badge.svg)](https://github.com/asanuri2005/trading-bot/actions/workflows/ci.yml)

A Python research and paper-trading system with a React dashboard. It compares eight strategy books across a 50-stock universe, runs scheduled workloads on AWS, and reconciles a combined portfolio with Alpaca's paper brokerage.

**[View the deployed dashboard](https://d3vpu1cg2par0x.cloudfront.net/)** · [How it works](GUIDE.md) · [Accounting and execution design](docs/ACCOUNTING_AND_EXECUTION.md) · [Changelog](CHANGELOG.md)

The engineering focus is reproducible comparisons and reliable execution: cash-inclusive returns, immutable daily records, retry-safe order submission, and a clear separation between simulated performance and broker fills. This is a personal research project; the results do not establish an advantage over buy-and-hold.

## Try it without accounts

The local dashboard includes an explicitly labeled, synthetic sample. No AWS or Alpaca credentials are needed.

```bash
git clone https://github.com/asanuri2005/trading-bot.git
cd trading-bot
npm ci --prefix dashboard
npm run dev --prefix dashboard
```

Open **http://localhost:5173/?sample=1** (or the port Vite prints). Sample prices, allocations, and balances are fictional; the chart is not a strategy backtest. The deployed dashboard uses daily published snapshots, not a streaming market feed.

## Architecture

```mermaid
flowchart LR
    Schedule[EventBridge Scheduler] --> Signal[Signal Lambda]
    Schedule --> Executor[Executor Lambda]
    Schedule --> Reporter[Reporter Lambda]
    Market[Alpaca market data] --> Signal
    Market --> Reporter
    Secrets[SSM parameters] --> Signal
    Secrets --> Executor
    Secrets --> Reporter
    Signal --> State[(DynamoDB: runs, ledger, orders)]
    State --> Executor
    Executor <--> Paper[Alpaca paper account]
    Executor --> State
    State --> Reporter
    Paper --> Reporter
    Reporter --> State
    Reporter --> S3[S3: dashboard and data.json]
    S3 --> CDN[CloudFront]
    CDN --> UI[React dashboard]
```

**Stack:** Python 3.12 on Lambda, pandas/NumPy, DynamoDB, SSM Parameter Store, EventBridge Scheduler, S3/CloudFront, AWS SAM, React, Vite, and SVG charts. Research tools also run on Python 3.11. CI tests both Python versions and builds the dashboard with Node.js 22.

New York session times come from the broker calendar. Decisions start 20 minutes before close and the executor opens 15 minutes before close (15:40/15:45 normally, 12:40/12:45 on a 13:00 close). Both schedules run weekday candidates. Calendar and clock gates suppress holidays and the wrong window. The reporter runs at 17:15. The health check follows the 17:45 publication deadline.

**Upgrade requires a new experiment ID.** Read the [operator guide](GUIDE.md) and [ownership migration](docs/OWNERSHIP.md) before deploying. Dry run is the default. No legacy holding is automatically assigned. This checkout does not attest to the current hosted configuration.

## Strategy comparison

Each simulated book starts with **$12,000**, includes idle cash in equity, and models **5 basis points per side** in transaction costs. All eight use the same experiment universe and start date. The universe is 50 halal-screened US-listed stocks across nine sectors ([watchlist.txt](watchlist.txt)).

| Book | Decision rule |
| --- | --- |
| TSMOM 6mo | Absolute momentum over 126 trading days |
| RSI-2 + 200d | Short-term mean reversion with a long-term trend filter |
| Rotation top-5 (buffered) | Buy into the top 5 by 6-month return; keep a holding until it falls below 10th |
| Hold all, breadth filter | Hold all stocks equally while more than half trade above their 200-day average, else cash |
| Ensemble 2-of-3 | Agreement between two of three component signals |
| ML LogReg | Logistic regression ranking which stocks will beat their peers over 5 days; holds the top 5 |
| ML Trees (GBT) | Gradient-boosted trees on the same features and labels; logistic regression is its baseline |
| Buy & hold | Equal-weight initial investment held as a reference |

The seven active strategies also contribute targets to **one combined Alpaca paper portfolio**, traded in fractional shares. Buy-and-hold is a simulated reference only. The benchmark contributes no broker shares. Expand a simulated book for its positions or inspect a symbol in the combined account for planned, filled and residual quantities.

## Reliability and accounting

- **Cash counts.** Return is total equity divided by the initial budget minus one. Inactive allocations remain cash. Sells precede buys, and simulated purchases include costs in their cash limit.
- **Chronological snapshots.** One complete RUN and LEDGER per session. After inception, a missing decision is marked as no trade at the close, without fees. Missing closes block valuation until source repair or [audited recovery](docs/VERIFIED_CLOSE.md). Signals use up to 260 common completed sessions, at least 210, with up to five disclosed omissions. From the second decision onward, RSI-2 and its ensemble vote use the last saved RSI position.
- **Retries preserve decisions.** Saved plans freeze deferred symbols through the session. A global lease, scoped client IDs and cumulative fill evidence protect against duplicate submission. Uncertain submissions require reconciliation.
- **Positions require evidence.** Every broker quantity must agree with verified fills and reviewed adjustments, including fractions. An unexplained holding pauses the account.
- **Fills remain distinct from targets.** The reporter refreshes delayed fills. Order records use the account and experiment scope, session date and client order ID. Changing update timestamps does not create duplicate dashboard rows.
- **Experiments are explicit.** The universe, budget, costs, lineup, and model hash are frozen per experiment. A changed configuration needs a new experiment ID; old records remain available.
- **Paper execution only.** New deployments default to `DryRun=true`, and the executor rejects the live-money endpoint.

The [operator guide](GUIDE.md) covers signal history exclusions and rejection alarms. Use the [share adjustment procedure](docs/OWNERSHIP.md#record-a-share-adjustment) for independently verified transfers, stock dividends and reversals.

See [the implementation review](docs/ACCOUNTING_AND_EXECUTION.md) and [dated paper-launch checks](docs/PAPER_LAUNCH_2026-09.md) for details and limitations.

## Run the research and checks

Install Python 3.11 or 3.12 and Node.js 22. From the repository root:

```bash
python -m venv .venv
```

Activate with `.venv\Scripts\Activate.ps1` in Windows PowerShell, or `source .venv/bin/activate` on macOS/Linux. Then:

```bash
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
npm ci --prefix dashboard
npm test --prefix dashboard
npm run build --prefix dashboard
```

An offline portfolio comparison uses the bundled historical files:

```bash
python portfolio_backtest.py --csv data/orcl-1995-2014.txt data/nvda-1999-2014.txt --strategy dualmom --eval-start 2012-01-01 --outdir output/demo
```

The command writes comparison results under `output/demo`. Those older data files are useful for exercising the pipeline; they are not evidence about current trading performance. Online symbol downloads use yfinance and require network access.

To evaluate the two ML books walk-forward on the watchlist (quarterly refits, each trained only on labels resolved before its quarter):

```bash
python ml_rank.py --watchlist watchlist.txt --start 2005-01-01            # evaluate only
python ml_rank.py --watchlist watchlist.txt --start 2005-01-01 --export   # write fresh candidates under output/ml_rank/candidates/
```

The [research protocol](docs/RESEARCH_PROTOCOL.md) describes the observed calendar, common label endpoints, lagged execution, costs, IC intervals, feature versions and manifests. Earlier returns and significance estimates are historical pending rerun. Existing models keep their original inference semantics.

The tree model's hyperparameters are fixed in the script before any result is seen. Exported models run in pure NumPy inside Lambda; a check refuses to export if that evaluator differs from LightGBM. Changing a model changes the experiment's model hash, so a retrained model needs a new experiment ID. The original single-stock model and its trainer (`ml_train.py`, `models/logreg.json`) are kept for reference.

## Repository map

| Path | Purpose |
| --- | --- |
| `strategies.py` | Shared strategy rules and ML features |
| `portfolio_backtest.py` | Cash-inclusive multi-asset comparisons |
| `combined_backtest.py` | The seven active books netted into one portfolio, against holding the same stocks |
| `backtest.py`, `compare.py` | Single-asset research and strategy comparisons |
| `ml_rank.py`, `models/ml_*.json` | Walk-forward training of the two ML books and their frozen models |
| `ml_train.py`, `models/logreg.json` | The original single-stock model, kept for reference |
| `aws/template.yaml` | Infrastructure as code and schedule configuration |
| `aws/src/` | Signal, execution, reporting, monitoring and shared accounting/state |
| `migration_preview.py` | Read-only comparison of local quantity exports |
| `research_manifest.py` | Evaluation inputs, dates, source fingerprints and settings |
| `dashboard/` | React dashboard and synthetic sample |
| `tests/` | Accounting, research, and broker regression tests |
| `.github/workflows/ci.yml` | Automated tests, artifact checks, and frontend build |
| `watchlist.txt` | Local ticker universe; publishing it is an explicit operation |

`make sync` verifies both frozen ranker files before copying only the shared strategy code into the Lambda package. CI checks that the copies match. On Windows, the Make targets require Git Bash and GNU Make; the individual Python/npm commands above work without Make.

## Deploy your own instance

See [GUIDE.md](GUIDE.md) for the deployment sequence. AWS and Alpaca accounts are only needed to operate a separate hosted instance. Store credentials in SSM SecureString parameters; local environment files, SAM configuration, generated output, and candidate models are excluded from Git.

GitHub Actions runs tests and builds only. Deployment is manual and no AWS or Alpaca secrets are required by CI.

## Interpretation and limits

Shadow books use fractional synthetic units, adjusted closes, and compounding equity. Paper execution uses fractional shares, fixed strategy budgets, recent trade prices, and actual paper fills. Those differences mean broker returns will not exactly match the simulated charts. Cash has no modeled interest, and the executor is not a full settlement-aware cash ledger.

Historical prices can be revised, the watchlist is manually selected, and research choices can overfit. The 50 stocks were chosen in 2026 from companies that are healthy and compliant today, so backtests on them are flattered by hindsight. A short paper run tests operations more readily than investment quality. Broader out-of-sample evaluation and longer monitoring remain future work. Real-money execution is not enabled by this repository.

[Archived early notes](docs/HISTORICAL_NOTES.md) preserve the project's earlier design and reported experiments. Their older configuration and performance conclusions are historical, not current validation.

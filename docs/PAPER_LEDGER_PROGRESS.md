# Paper Ledger development log

Local checkout `22c3a43f2d84e53c4e85421d345f4474b397b234`, clean main at start. All checks use local files, mocks and the in-memory broker. Keep deployment, orders, publishing, model promotion and Git writes disabled.

## Checklist

- [x] Read handoff, baseline docs, CI and source. Check initial status and run offline diagnostics.
- [x] 1. Reproduce unintended exits and ownership adoption. Freeze deferred decisions, verify exact fills by account and experiment, test recovery, transfers and preview.
- [x] 2. Test calendar windows, input availability and missed-session replay. Implement gated schedules, immutable no-trade marks and chronological publication.
- [x] 3. Test label leakage, timing, costs, missing data and RSI. Align comparisons, version features, preserve frozen inference, record manifests and uncertainty.
- [x] 4. Test overlapping books and blocked/partial orders. Persist outcomes separately and publish safe summaries.
- [x] 5. Test dashboard, queries and operational safeguards. Implement UI, fixture, IAM, retention, monitoring, explicit universe and operator guide.
- [x] Review diff and run discovery, JS suites, build, offline smoke, package parity, local template checks, desktop and mobile inspection.

Run from this directory with `.venv/Scripts/python.exe -m unittest discover -s tests -v`. Ignored `output/` holds the copied appendix and diagnostic logs. Record red tests before implementation and run full Python discovery after each phase. No hosted state was checked.

## Baseline and evidence

Python 3.12.14 venv with requirements-dev, 77/77 Python, Node 24.13 (22 initially unavailable), 6/6 JS, npm ci and Vite build passed with the 538 kB chunk warning. Appendix reproduced unintended 5 and 110 share exits, OLD adoption, both capped orders, post-close input, zero opening turnover, missing return treated as flat, zero drawdown after a loss, rising RSI 50 and April 1 changing a March 31 label. Synthetic fixtures only.

## Phase 1

New test_execution (8 original failures) and test_evidence (6 initial errors plus interrupted-write regression) now exercise both plan types, explicit exits, lost responses, exact fills and quarantines. Full discovery 95 passed, then 7/7 evidence tests including one additional recovery case. Changed executor, reporter, shared/state, pipeline fixtures, migration_preview.py and docs/OWNERSHIP.md. Account and experiment keys stay private, lock is global. No automatic migration. Next test the session clock and missing RUN replay.

## Phase 2

Calendar tests failed 6/6 and replay failed 8/8 before changes, plus a missing cutoff lookup. Full discovery passed 111, then the expanded session suite passed 8/8 including two extra jitter and rotation regressions. Updated signal, executor, shared experiment and Alpaca, reporter, SAM schedule candidates and fake clocks/table. Tests in test_sessions, test_replay, test_execution, test_pipeline, test_alpaca. Calendar gates are [close-20, close-15) and [close-15, close). A partial quote outage triggers an aligned prior-session fallback. A post-close missing batch is an immutable no-trade mark after inception. The new config requires a fresh experiment. Next verify label endpoints, cash and RSI.

## Phase 3

Full discovery 128 passed. Red tests in test_ml_rank (7 failures, one error), test_research (3 failures, missing manifest helper), test_accounting (missing turnover) now pass. Added shared turnover, corrected backtest, portfolio_backtest, compare, data_loader, ml_rank, ml_train, both strategies copies, Makefile, research_manifest.py and docs/RESEARCH_PROTOCOL.md. Fixed label endpoint and cost, drift, lag and missing-data rules. Synthetic candidate tests and bundled CLI smoke passed, including compare and single asset. Working-tree model files untouched. Next test eight-book cap, delayed fills, stale cash and public contract.

## Phase 4

Full discovery 143 passed, then 5/5 test_outcomes including two extra public-safety/skip checks. test_guards, test_report and test_outcomes exposed missing records, stale cash, incomplete books, expired prices, fractional eligibility changes and public-field leakage. Updated executor, reporter, shared Alpaca, state and new shared/execution, fake pipeline, replay tests. Append-only snapshots distinguish signed proposals, fills, residuals and previews. Synthetic 50-name day blocked both $5,140.80 and $6,120 examples. Next implement and verify operational controls, UI and runbooks.

## Phase 5

After the interruption, completed monitor_handler and dashboard rendering against the saved tests. 4 pagination regressions, 3 missing monitor cases, 3 component rendering cases were red before fixes. Full discovery 160 passed, Node 22.24.0 npm test 15 passed, build passed with bundle warning. cfn-lint 1.58.0, SAM 1.175.0 validate --lint and isolated build passed. Desktop/mobile Chrome checks passed at 1440/390/320 using an isolated profile and local asset routing. Changes include template, reviewed list and script, shared state/runtime/experiment, handlers, dashboard UI, metrics, fixture, CI, Makefile and guides. Review also fixed invalid single-stock training horizons and frozen-model manifest metadata after new red tests. The final review below covers the narrow-screen layout and repeat verification.

## Final review and handback — December 14, 2026

All five phases are complete locally. No known failing local test remains. The next step is owner review of these uncommitted changes and the separate release plan. The tests establish behavior on fixtures and bundled data. They make no finding about hosted incidents or strategy performance.

### Regression evidence

These cases failed or were missing the required implementation before the corresponding changes. All pass in the final discovery runs. The phase sections above record intermediate results.

| Phase | Regression test or fixture | Verified behavior |
| --- | --- | --- |
| 1 | `test_preview_retry_does_not_exit_110`, `test_partial_batch_retry_does_not_exit_110`, `test_changed_and_missing_contributor_freeze_whole_symbol` | Persist deferral and reason for the entire symbol. Carried lots stay separate. From 110 shares, the next eligible target of 120 buys 10. A genuine zero still permits an exact verified exit. |
| 1 | `test_legacy_unrelated_holding_not_adopted`, `test_same_day_different_experiment_or_account`, `test_mismatch_or_fraction_never_authorizes_exit` | Quarantine unverified holdings, including OLD, manual changes and fractional discrepancies. Preserve the cross-experiment lease and scope evidence to the verified paper account and experiment. |
| 1 | `test_timeout_before_acceptance_requires_reconciliation`, `test_partial_terminal_sell_and_recovered_price`, `test_interrupted_fill_recovery_is_exactly_once` | Retain original prices and stable client IDs, apply confirmed cumulative fills once, and escalate misses after three lookups or 900 seconds. Transfers, corporate actions and reversals require separate review references. |
| 2 | `test_half_day_accepts_only_its_own_windows`, `test_future_stale_and_missing_use_a_common_panel`, `test_scheduler_jitter_recovers_last_pre_cutoff_print` | New York gates start at 15:40 and 15:45, or 12:40 and 12:45 for a 13:00 close. Record timing and input ages. Accept prints up to 15 minutes before cutoff and use a common prior session if necessary. |
| 2 | `test_three_sessions_replay_from_first_decision_through_gap`, `test_late_worker_loses_to_no_trade_marker`, `test_missing_mark_blocks_gap_and_later_valuations_until_repaired` | Start on the first valid decision. After inception, mark a missed session without trades or costs and carry state. Stop on missing valuations. Conditional writes and a publication lease prevent late replacement or date regression. |
| 3 | `test_peer_gap_cannot_leak_prices_from_the_next_quarter`, `test_incomplete_export_stops_before_training` | A future mutation preserves earlier training indices, features and labels. Require the exact fifth session, three contributors including the stock and 80% of eligible peers. Refuse incomplete exports and candidate overwrites. |
| 3 | `test_opening_cost_drawdown_and_missing_return`, `test_turnover_uses_drifted_weights_and_includes_opening_cost`, `test_lagged_common_dates_warmup_slot_sizing_and_benchmarks`, `test_lagged_entry_and_buy_once_share_cost_basis` | Charge opening costs within cash, include the initial peak, reject missing marks and use drifted holdings. Preserve warm-up, unused slots, distinct daily and buy-once benchmarks, and next-close entry. Report overlap and rank uncertainty with a seeded block bootstrap and disjoint sensitivity. |
| 3 | `test_rsi_limits_and_unversioned_artifact_predictions`, `test_directional_training_requires_a_future_endpoint`, `test_portfolio_manifest_reports_the_frozen_models_feature_version` | RSI v2 gives 100, 0 and 50 on rising, falling and flat series. Archived predictions use the original feature path. Validate horizons and record actual feature versions in manifests. |
| 4 | `test_overlap_caps_cash_deferred_and_immutable_preview`, `test_prior_fill_consumes_cash_during_reconciliation`, `test_fractional_target_never_rounded_to_exit_on_retry` | The 50-symbol, eight-book fake day blocks a buffered $5,140.80 entry and $6,120 exit at the $5,000 order cap. Recheck cash, timing and price. Never auto-split or raise the cap. |
| 4 | `test_partial_then_completed_preserves_decision_even_after_skipped_retry`, `test_internal_fields_in_decisions_and_ledger_are_not_published` | Version 3 exposes safe per-symbol contributions, starting holdings, proposals, fills, residuals, timestamps and reasons. Attempts remain separate from the original plan. Unknown values stay distinguishable from zero. |
| 5 | `test_prior_plan_descends_to_last_eligible_and_stops`, `test_page_boundary_deleted_during_refresh_and_latest_trades`, `test_half_day_verified_preview_and_safety_alerts` | Paginated active reads handle a changing table. Validate the reviewed universe, restricted IAM, retained table and recovery settings. Monitor missing sessions, execution, publication, submissions and exits on the trading calendar. |
| 5 | `dashboard/src/ledger.test.js` | Exercise v2 and older snapshots, missing values, cash and benchmark comparisons, sample opt-in, failure propagation, stale refresh, keyboard controls, filters, pagination and eight-book sample consistency. |
| Review | `test_in_window_market_halt_is_visible_in_scoped_summary`, `test_no_trade_still_reports_previous_unresolved_work`, `test_resolved_exit_clears_alert_only_after_verified_fill` | Record skipped market closures, surface earlier unresolved work even on no-trade days, and clear an exit alert only on verified resolution. Mobile orders and targets fit at 320 pixels. |

### A symbol from input to outcome

In the fictional dashboard fixture, select `?sample=1`, open Exposure and expand SIM01. On October 28 the $20 input arrived at 15:39:48 ET before the 15:40 cutoff. The decision was recorded at 15:40:09. The first eligible fill was 15:45. Logistic regression contributed 120 shares, buffered rotation 120 and breadth 12. The other four active books contributed zero. The eighth book is the simulated benchmark and contributes no broker exposure. Starting from zero, 252 shares cost $5,040 before the 2% buffer. The $5,140.80 check exceeded the $5,000 order limit. Zero shares filled and the residual remained +252. This is an order limit, independent of the size of an existing position. The same fixture shows a deferral and a partial fill on SIM02 and SIM03.

### Verification record

Run from the repository root with the isolated Python environment active. Logs and local builds are under ignored `output/`.

| Command or check | Final result |
| --- | --- |
| `python -m unittest discover -s tests -v` | 163 passed, no skips in 55.354 seconds on Python 3.12.14. All 16 test modules appeared in discovery. |
| `npm ci --prefix dashboard`, `node --test dashboard/src/metrics.test.js`, `npm test --prefix dashboard` | Clean install on Node 22.24.0. The original 6 passed separately and all 15 passed together with no skips. CI uses the same discovery commands. |
| `npm run build --prefix dashboard` | Vite 5.4.21 built 830 modules. Main bundle 546.05 kB, gzip 158.07 kB. Warnings include the 500 kB chunk threshold and existing Recharts 2.15.4 deprecation. The Python LightGBM fixture emitted a non-failing feature-name warning. |
| `python portfolio_backtest.py --csv data/orcl-1995-2014.txt data/nvda-1999-2014.txt --strategy dualmom --eval-start 2012-01-01 --outdir output/handoff-smoke` | Both CSVs covered the same 754 sessions from 2012-01-03 through 2014-12-31. Cash was nonnegative and each equity reconciled. Checked the manifest. Bundled single-asset and comparison runs also succeeded. |
| `cfn-lint aws/template.yaml`, `sam validate --lint` and `sam build` using the AWS template | cfn-lint 1.58.0 and SAM CLI 1.175.0 passed locally. Every original resource logical ID remains. All four packaged functions match source Python and JSON byte for byte. The package relies on the managed pandas layer and runtime SDK, with no local Lambda requirements file. |
| Local Chrome with production assets | Passed at 1440, 390 and 320 pixels. Checked chart keyboard selection, expandable books, seven contributions, order navigation, ticker and book filters, all targets, page two, failed live fetch and horizontal overflow. Screenshots are in `output/ui-tools/`. Regenerated sample matched all 400 targets and the full fixture. |
| Working tree | `git diff --check` passed. Reviewed 35 modified and 19 added files, including the intended synthetic sample. Checked common credential patterns, changed files and Python 3.11 grammar. No change to `watchlist.txt` or frozen artifacts. Both copies of `strategies.py` and all three model pairs match byte for byte. |

### Release boundary

- The [operator guide](../GUIDE.md), [ownership procedure](OWNERSHIP.md) and [research protocol](RESEARCH_PROTOCOL.md) contain the ordered release, recovery and rollback steps. The [accounting notes](ACCOUNTING_AND_EXECUTION.md) describe the data contract and timing.
- For a future authorized release, pause schedules and reconcile prior orders. Use `python migration_preview.py output/positions.json` on a private local export. Prefer an empty dedicated paper account or explicitly audited transfers. Supply a new experiment ID and the exact CSV from `python aws/src/shared/watchlist.py`. Review the order limit, layer, SSM and KMS access, optional existing alarm topic, retention costs, recovery and the change set. Keep `DryRun=true`.
- Verify the first timely decision, 400 targets, scoped preview without submissions, eight book valuations, fresh publication, alarm routing and dashboard. Paper execution and model promotion require separate decisions. For rollback, disable schedules, reconcile, preserve evidence, restore compatible assets and configuration in dry run, and reverse transfers with compensating entries. Keep legacy adoption disabled.
- No AWS or broker calls, watchlist publishing, external notifications, trades, deployment, pushes or model replacements were performed. Hosted overrides, permissions, data entitlements, latency, layer availability and alarm delivery need validation in the intended environment. GitHub Actions was not triggered. Python 3.11 received a syntax check only because the local test environment used 3.12. Historical close data cannot reproduce near-close prints, verify actual bar delivery times or reveal dates missing from every feed.

## Follow-up review

The original handback above records the first verification pass. This section tracks the subsequent independent review and supersedes earlier counts and instructions where stated.

- [x] H1 and H2. Test broker refusals, ambiguous responses, audited nonacceptance, lease and interrupted recovery. Keep whole-account ownership and cash safeguards.
- [x] M2 to M4. Test unavailable account state, reporter lease retries and duplicate or mixed-mode attempts.
- [x] M1 and lower priority findings. Inspect fallback coverage, alignment, sizing, research comparability and test-only helpers. No provider access.
- [x] Rerun local suites, build and parity checks, document residual risks and release boundaries.

### Findings and decisions

| Review | Evidence and result |
| --- | --- |
| H1 | `test_clear_refusal_continues_batch_and_seals_original_client_id` initially errored for 403, 422 and 429. A readable, unambiguous client refusal now seals the original ID at zero filled shares. Other symbols retain the available cash. The same plan never reposts the refusal. A new session can size a new order. Timeout, 408, 409, server errors, unreadable responses and client ID conflicts stay unresolved. Transport tests also reject an empty or malformed successful lookup. The rejection record survives interrupted cleanup. |
| H2 | `test_confirmed_absence_is_audited_idempotent_and_never_resubmitted` and the operator checks failed before the recovery module existed. Added [the operator script](../aws/scripts/resolve_intent.py) and [resolution instructions](OWNERSHIP.md#resolve-an-unaccepted-submission). Only offline validation runs by default. Tests exercise evidence conflicts, wrong scope, occupied or expired lease, changed account, mismatched shares, broker orders, lookup errors, retry and redaction. Whole-account quarantine remains deliberate while outstanding orders can change cash or holdings. An unexplained fraction still needs a documented adjustment. No automatic clearance after repeated misses. |
| M2 | Strengthened `test_invalid_equity_and_account_outage_do_not_break_valuation` to assert null for unverified order history and blocked exits. The React regression distinguishes an unavailable exit check from an empty list. After account access returns, existing blocked exits are visible again. |
| M3 | `test_reporter_interrupted_lease_retries_and_eventually_publishes` reproduced the silent skip. A busy lease now raises a retryable invocation failure. With the fake clock, a retry at 240 seconds fails safely and the attempt at 360 seconds publishes. Live retry configuration and delivery remain unverified. |
| M4 | Mixed-mode, duplicate, partial-fill, interrupted acceptance and paginated monitor tests were red. The reporter and monitor now select the newest completed paper attempt for the scoped session and run, retaining later skip or preview details. Without a completed paper attempt, pending evidence takes precedence over previews. A completed preview still counts when a duplicate is skipped. |
| M1 | The 15-minute rule still applies to every reviewed symbol. A real rate cannot be derived from bundled daily closes or older local dashboard exports. Added [quote_coverage.py](../quote_coverage.py) and [input instructions](../GUIDE.md#measure-input-coverage-before-starting). Tested cutoffs, explicit absences, stale prints, missing keys, post-cutoff prints and duplicate sessions. A 50-name CLI probe with two fictional sessions correctly flagged only the one missing a print. Measure real coverage before choosing to start the experiment. |
| L1 and L5 | New regressions reproduced ineligible early rotation purchases and missing predictions on a blocked valuation. Rotation now uses the same daily score eligibility as ML with pre-window momentum history. Failed valuation saves diagnostic predictions and an invalid manifest separately. It cannot export candidates. |
| L2 and L3 | New session tests reproduced a late-bar gap and mismatched history. One late previous bar selects the last common completed close for all symbols. An interior mismatch blocks the decision. The timing setting changed to `calendar_close_minus_20_aligned_v2`, requiring a fresh experiment. Execution waits once for clock skew up to five seconds and rechecks the actual time. A 50 ms lead is usable only once the clock catches up. |
| L4 and L6 | A new regression pins the conservative behavior for a $12 target with three whole shares at $20. A positive allocation rounded to zero remains deferred and may leave excess holdings. A reduction policy would require an explicit sizing decision. Removed legacy writer functions from Lambda and gave the test broker the historical lookup method. Preserved read-only legacy access and the existing `ml_rank.portfolio` adapter for older offline callers and handoff probes. |

### Follow-up verification

- Changes span executor, reporter, monitor, signal, shared Alpaca, execution and state, operator tooling, the offline coverage diagnostic, ranking, dashboard notices, regression fixtures, guides and changelog. The tree now contains 35 modified and 23 new files against the original revision.
- `python -m unittest discover -s tests -v` passed 183/183 tests in 16.297 seconds on Python 3.12.14. All changed Python sources also parse under the 3.11 grammar. The local Python 3.11 runtime and hosted CI were not run. The existing feature-name warning remains.
- `npm test --prefix dashboard` passed 16/16 on Node 22.24.0. `npm run build --prefix dashboard` passed with the existing bundle warning at 546.35 kB, gzip 158.14 kB. Isolated Chrome checks passed at 1440, 390 and 320 pixels with zero horizontal overflow in the order and target tables. The sample regenerated exactly.
- Local cfn-lint, SAM validation and SAM build passed. All four function packages match source Python and JSON bytes. The operator script is outside those packages. Frozen model pairs and strategy copies are byte-identical. The approved list and trained models are unchanged from Git. The original offline portfolio command with `--outdir output/postreview-smoke` produced two byte-identical CSVs relative to the earlier 754-session replay with nonnegative cash and reconciled equity.
- Ran the resolution CLI in format-only mode on a fictional file. No check or apply operation was run against real services. The existing rollout boundary still applies. Verify provider response shapes, historical quote coverage, calendar alignment, retry behavior, authorized alarm delivery and paper account evidence before enabling submissions. Keep dry run on and preserve historical scopes. No cloud writes, broker connections, deployments, pushes or model changes.

## December 15 review

Baseline is the local 183 Python and 16 dashboard tests from the previous pass. Keep the work local, use offline fixtures and preserve account-wide quarantine and dry-run defaults.

- [x] N1. Reproduce interior gaps, bound exclusions, verify common dates and protect valuation and warm-up.
- [x] N2 and N4. Reproduce silent rejections, add a scoped alarm and track rejected reductions. Preserve only validated numeric error codes privately.
- [x] N3. Replace manual share updates with audited operator tooling and enforce lease ownership on writes.
- [x] N5. Exercise mode changes and prefer a paper attempt over a same-session preview.
- [x] Recheck the full suite, packaging, documentation, browser and offline smoke results.

### Results for the December 15 review

All five local findings have regression coverage. No experiment was started. No paper submission, broker connection, cloud write, model replacement or push occurred. This section records the earlier December 15 implementation. The scorecard review below supersedes its signal history limit and adds missing-price recovery.

| Item | Reproduction and fix | Verification |
| --- | --- | --- |
| N1 | The old signal alignment rejected even one missing bar. In signal_handler and reporter_handler, use the session calendar for the daily lookback, trim different start dates, and exclude at most two distinct interior dates from all symbols. Freeze the limit and aligned v3 timing in CONFIG. Store affected tickers by date in RUN and show them in the dashboard. The completed common history must still contain 210 dates. | Six signal and reporter cases and one UI case failed before the fix. Tests in test_sessions and test_report include simultaneous gaps, a market-wide omission, excess gaps, late input fallback and a required missing valuation. The 74-test focused run passed. A separate 319-session simulation with all eight strategies and four synthetic stocks returned 319 decisions after one omitted bar. The first session fell back to the last common completed close. |
| N2 | Immediate and delayed sell refusals failed to create blocked exits. The state writer now persists the exit marker before removing WORK. The read-only monitor counts rejected scoped ORDERS records for the session. The template adds RejectedOrdersAlarm using the optional topic. The dashboard flags refused symbols. | test_operations covers a fully refused exit and entry, duplicate execution, pagination, day and scope isolation, delayed refusal, interrupted cleanup, later verified sale and alarm configuration. The refusal fixture reports two rejected orders and one blocked exit even after retry. |
| N4 | Transport and recovery tests initially found no numeric reason. The Alpaca client accepts only a bounded positive numeric code, including a decimal digit string. The executor stores broker_code alongside http_status in private rejection evidence. | test_alpaca and test_recovery verify transport, persistence and exclusion from public rows, result logs and error messages. Refusal classification still requires a readable, unambiguous response. |
| N3 | A direct unleased adjustment initially succeeded and there was no adjustment CLI. Added [adjust_position.py](../aws/scripts/adjust_position.py) with offline validation, read-only check and explicit apply using the preview confirmation. state.adjust now verifies the lease and records the operator, before quantity, broker quantity, delta, reason, timestamp, reference and any reversal link. A transaction checks the lease and work key and conditionally inserts the audit entry. | test_position_adjustments covers idempotence, stale evidence, account changes, outstanding work, contention, lease loss at commit, expiry, decimal serialization and rollback. A second test caught a transfer reversal that left shares at the broker. It now passes in both directions. The serialized request was intercepted before transport. Only format validation was run through the real CLI. |
| N5 | A preview had satisfied MissingExecution even when the paper attempt was skipped. shared/execution now prefers a completed paper attempt, then interrupted paper evidence, then an explicit paper skip, then preview. A later preview remains visible as a separate attempt. | test_operations checks both mode orders and eventual successful execution. test_outcomes protects prior fills and unknown acceptance. Dashboard tests cover skipped paper notices and rejected symbols. The focused N2, N4 and N5 run passed 100 tests. |

### Final local checks

- Python 3.12.14 discovery passed 204/204 tests across 18 modules in 17.398 seconds. The earlier feature-name warning remains. Python 3.11 received a syntax check only. Hosted CI was not run.
- Node 22.24.0 dashboard tests passed 18/18. The Vite production build passed with the existing size warning at 546.60 kB, gzip 158.23 kB. Local Chrome checks passed at 1440, 390 and 320 pixels. The fictional sample regenerated identically.
- cfn-lint, SAM validation and SAM build passed using isolated local settings. The four Lambda packages match source Python and JSON bytes, exclude operator scripts and retain every original resource ID. The managed layer still requires environment validation.
- Repeated the original portfolio smoke command with `--outdir output/dec15-smoke`. Both 754-session CSVs were byte-identical to the original handback and reconciled cash and equity. Strategy and three frozen model pairs match. Neither the approved list nor the models changed. Reviewed 35 modified and 25 added files against the original revision. Common credential pattern checks and `git diff --check` passed.
- See the [operator guide](../GUIDE.md) and [share procedure](OWNERSHIP.md#record-a-share-adjustment). Before release, measure IEX coverage, inspect historical gaps, select a fresh experiment ID, retain DryRun=true, review the change set and verify the alert destination and separate maintenance role. Validate the actual session clock, broker errors, permissions, alarm delivery and adjustment workflow under separate authorization. A rejection arriving after the scheduled monitor can miss the original session count. An unresolved refused exit remains visible on later checks. At this checkpoint the third history gap blocked new signals and a missing mark blocked valuation. See the updated limits and recovery procedure below.

## Scorecard and continuity review

The earlier 319-session diagnostic exercised only RUN creation. It did not measure ledger recovery or dashboard publication. Starting point is the December 15 review with 204 Python and 18 dashboard tests passing locally.

- [x] Reproduce a missing close through failed publication. Add an audited valuation-only recovery and test chronological catch-up without changing any saved decision.
- [x] Limit the history considered for omissions. Check a multi-day halt, scattered gaps, the warm-up requirement and a visible warning about effects across stocks.
- [x] Test unfinished sells and small residual alerts. Test atomic corrections to attribution records.
- [x] Verify suites, synthetic multiday replay, packages, deployment notes and remaining limits.
### Reproduction and changes

| Finding | Regression evidence and outcome |
| --- | --- |
| Missing valuations | The reporter stopped at the missing session and could not publish any later date. The first six tests in `test_verified_close` exposed the absent recovery path. Added [verify_close.py](../aws/scripts/verify_close.py), [shared validation](../aws/src/shared/verified_close.py) and reporter lookup only for absent current bars or a required prior basis. Confirm a private price reference for one symbol and date with a leased conditional transaction. Existing records and decisions stay immutable. Tests cover source restoration, invalid prices, racing valuation, contention, configuration, identity, scope, privacy and both actual and missed decisions. |
| History duration | Four session cases failed under the two-date rule. The v4 configuration uses 210 common completed dates within 215, including the required endpoint. Five interior omissions are allowed. The three-day halt and three scattered gaps recover. Six consecutive absences can still require 210 new complete sessions. Added boundary checks for five omissions and 209 versus 210 completed sessions. |
| Other stocks | A failing dashboard check exposed the absent warning. App.jsx now explains the cross-stock effect and names omitted dates, affected symbols and verified valuation marks. Removing the date for all tickers still changes some features. No interpolated signals or automatic valuation carry were introduced. |
| Blocked exits | Five assertion failures in test_outcomes reproduced missed expired and canceled sales, partial fills and persistent tiny trims. A further red test covered fractional reductions below one quantity step. State records unfinished terminal sales. The executor and execution summary retire an obsolete trim alert only on a verified, priced, positive-target evaluation. A tiny full exit stays actionable. |
| Adjustment corrections | Two tests failed on combined entries. The adjustment script and state writer now check consecutive balances, separate references, a single symbol and reviewer, the confirmed starting amount and observed final balance. An atomic transaction covers all entries, including reversal plus rebooking with unchanged broker shares. The fake table checks all keys before writes. |

### Replay evidence

With an offline weekday calendar, four synthetic symbols, all eight books and one missing B bar, two 342-session runs each saved 342 decisions. The served date remained unchanged through 30 consecutive blocked reports. A reviewed close let the next report catch up in date order. All eight series ended with 342 dates, all 342 ledger rows reconciled cash and equity, 312 invocations published to fake storage and no broker orders were created. The local harness and latest log are in ignored `output/scorecard_replay.py` and `output/scorecard-replay-final.log`. The permanent `test_thirty_blocked_reports_catch_up_all_books_in_one_publication` covers a 30-session outage plus the original valid day and checks that only two publication markers exist.

### Final verification and release limits

- `python -m unittest discover -s tests -v` passed 224/224 across 19 modules on Python 3.12.14 in 44.067 seconds. A feature-name warning from the classifier remains. The final boundary test sets both dates explicitly because the fixture contains a bar after the default clock. Python 3.11 syntax passed. No local 3.11 interpreter or hosted CI run was available. CI uses discovery on both Python versions.
- `npm test --prefix dashboard` passed 19/19 on Node 22.24.0. `npm run build --prefix dashboard` passed with a 546.84 kB JavaScript chunk warning (158.32 kB gzip). The 400-target sample regenerated identically. Isolated Chrome checks at 1440, 390 and 320 pixels covered both new notices, keyboard actions, navigation, filtering, pagination, expansion, load failure and overflow.
- `cfn-lint aws/template.yaml`, `sam validate --lint` and `sam build` passed locally using an isolated configuration. SAM copied code without a local requirements file. Verify the managed layer and runtime during release. All four packages match the source Python and JSON files and exclude the three maintenance commands. Original resource IDs remain. The documented close, single adjustment and grouped adjustment examples passed offline CLI validation.
- Repeated the handoff smoke command using `--outdir output/score-smoke`. Both 754-session CSVs matched the earlier handback byte for byte. Checked all balances, strategy and model copies, and unchanged model directories and watchlist. Reviewed 35 modified and 29 added files. Checked local links, trailing whitespace, common credential patterns and `git diff --check`.
- Release requires a new experiment ID. Review [operator steps](../GUIDE.md), [price recovery](VERIFIED_CLOSE.md) and [adjustments](OWNERSHIP.md). Keep DryRun=true and unexplained positions quarantined. Before release, independently check quote coverage, adjustment basis, permissions, session timing, alert routing, transaction behavior and the deployment change set. Without a verifiable price the ledger remains blocked. A blocked scorecard alone does not pause paper execution. Immutable verified entries cannot be edited with the tool. Before rollback, stop execution, reconcile the account, preserve all records and restore the prior compatible code and settings. No hosted services, trades, deployment, push, model promotion or experiment start were used for this review.

## Review fixes before the first commit

An independent review of the previous section found two problems. Both were reproduced with failing tests before the change. These results supersede the history window and correction limits described above.

| Finding | Evidence and change |
| --- | --- |
| A mistyped verified close could not be corrected | Entering 158.0 for a stock trading near 15.80 was accepted, showed buy and hold up 225% for a day in a four-stock replay, and could not be replaced. `verify_close.py` now shows the closes either side, refuses a price over 10% outside them without a documented reason, and can replace an entry until a ledger uses it. The old entry is kept as VERIFIED_CLOSE_REPLACED. Five new tests in `test_verified_close` cover the range check, replacement, a used price and concurrent changes. Its fixture price moved from 25.125 to 19.875, because the old value was itself 27% above the surrounding bars. |
| RSI-2 forgot older positions | With 210 sessions, 4 of 1,004 synthetic holdings were dropped, all held 13 sessions or longer. The history is now up to 260 sessions with the same minimum of 210. None were dropped in the same comparison. Older gaps shorten the history instead of blocking. A three-session halt still blocks 2 decisions, and six straight missing sessions still block until 210 complete ones follow. The timing policy is now v5. |

The correction was also exercised against an emulated DynamoDB, including real transaction conditions. No service, broker or cloud account was contacted.

## Review of 771174e

Local branch paper-ledger-safety. Preserve the two existing commits, frozen models, watchlist and dry-run default. Use only local tests and simulated services.

- [x] Reproduce the forgotten near-close entry, long holding, ensemble vote and genuine exit. Carry forward the last decision.
- [x] Reproduce provider restoration followed by disappearance. Require approval for an unused prior basis.
- [x] Reproduce stale corrections, changed neighbouring prices and reference reuse. Bind the preview to the reviewed state.
- [x] Run full suites, smoke and packaging checks, review the diff and update the operator notes.

### Local results

- The first focused run had nine failing assertions in 43 tests. Both the saved near-close entry and the corresponding ensemble vote vanished, a daily close invented an entry, and an extended holding was lost. A separate failing late-bar case showed an older input could reverse a newer decision. The last actual RUN now supplies RSI state for both books. Only a fresh input advances it. The inception replay, indicator history, other votes, research path and rotation logic remain intact. Timing v6 requires a fresh experiment ID.
- A stale 18.975 review could reappear after the provider supplied 19.69 and then lost its bar. The reporter now requires evidence of actual use in the previous LEDGER or a fresh approval specific to the next session. The [procedure](VERIFIED_CLOSE.md) permits archiving the unused review without editing either a used price or a frozen day.
- Tests also reproduced stale correction previews after a changed previous record, revised neighbouring prices and recycled references. The digest includes the exact prior record and comparison prices. Archived references remain reserved for the same experiment, ticker and price date. Existing records remain readable and completed writes are idempotent.
- Focused strategy and replay tests passed 38/38. Focused close, replay and reporting tests passed 34/34. Final Python 3.12 discovery passed 241/241 including both additional fallback cases and the 30-report outage. A separate seeded check matched 335 decisions against independently calculated RSI entry and exit conditions and the corresponding ensemble votes across 210 to 260 completed bars, including 17 entries, 16 exits and 41 retained holdings.
- Node 22 dashboard tests passed 19/19 and the Vite build passed. The classifier feature-name and frontend bundle-size warnings remain. Template lint, SAM validation and local SAM build passed. All four packages match their Python and JSON sources. SAM relies on the managed dependency layer. Both smoke CSVs match the prior 754-session run byte for byte. Frozen models, watchlist and dry-run default remain unchanged. Python 3.11 syntax was checked without a 3.11 runtime.
- Release remains separate. Repeat any outstanding price previews, use a new experiment ID for v6, keep dry-run enabled and follow the [operator guide](../GUIDE.md). The first RSI decision still depends on bounded history. A missing price without reviewed evidence remains blocking. No hosted broker, AWS, CI or account behavior was tested.

## Review of the uncommitted v6 changes

- [x] Recording a close during trading hours. The confirmation covered today's unfinished daily bar, so it expired as that bar moved, and a spike in it widened the accepted price range. Only closed sessions now count as neighbours. Both new tests failed first.
- [x] Late bars. RSI-2 kept its position when only older prices were available, while the other books recalculated on them. Every book now keeps its last weights and the RUN records `held_from`. The per-strategy freeze this replaced is removed. A new test failed first, and a second covers the late bar after a missed day, which still decides normally.

Both changes are part of timing policy v6, which has not been started. Final Python 3.12 discovery passed 245/245. No hosted broker, AWS or CI behavior was tested.

## Draft PR 2 follow-up

Starting from `8958bca` on `paper-ledger-safety`. Use synthetic broker and calendar fixtures throughout.

- [x] Reproduced all three findings before editing production code. Six Python cases and one dashboard case failed, including a spurious breakout and a lost minority vote.
- [x] Saved each member vote in the private ensemble book under policy v7. All 31 session tests passed, including a real exit, a missed session and both directions of final-bar revision.
- [x] Held targets keep their original signal prices and input times. The snapshot distinguishes the source decision, rejected fallback and current hold. A 50-symbol replay carried all 400 targets and resumed on fresh inputs. The held RUN used 50,807 of 350,000 allowed bytes.
- [x] Checked comparison bars on both sides against completed calendar sessions. A Sunday and an exchange holiday cannot replace the prior close. An irrelevant weekend bar no longer affects confirmation.
- [x] Python 3.12.14 passed 251/251 and Node 22.24 passed 20/20. The dashboard built with the existing bundle size warning. Template lint, SAM validation and local build passed. All 18 Python and JSON files match across each of four packages. Both 754-session smoke CSVs match v6 exactly. Models and watchlist are unchanged.

Use a fresh ID for v7, keep dry-run enabled and repeat any outstanding close previews. No AWS deployment, broker access or trading was involved.

## Alarm configuration after the v3.0.0 tag

- [x] Reproduced the local cap mismatch and missing email option before implementation. Updated the ignored deployment settings to use the $5,000 cap with dry-run enabled. The recipient remains private.
- [x] Added an optional stack-managed email destination for all 11 alarms. The original external topic remains independent. Both destinations default to off.
- [x] Python passed 252/252. Template lint, SAM validation and build passed. The SAM parser verified the local overrides. The built template routed each alarm correctly with neither destination, either destination alone and both together.
- [ ] Live activation requires a separately authorized deployment of the updated template, recipient confirmation and a delivery check. No cloud settings changed during this work.

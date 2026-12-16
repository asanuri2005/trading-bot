# Recover a missing valuation close

A saved decision (RUN) and a published scorecard are separate events. The reporter stops at the first session missing a required price. No later ledger dates or fresh chart can pass that gap. The signal and executor schedules can still run. Pause paper execution before investigating, keep dry-run enabled and reconcile any orders already in flight. Never resubmit orders to repair the chart.

## Establish the price

1. Check the experiment, session calendar, reporter error, last LEDGER, latest RUN and dashboard date. Identify the exact missing date and symbol. If the provider restores the bar, replay directly. An outage, malformed bar or invalid price needs a source repair.
2. For an absent bar only, obtain independent, documented evidence of the exact session close on the same all-adjusted basis as the surrounding IEX daily bars. Verify splits, dividends, effective dates, instrument identity and adjustment vintage. The tool cannot authenticate the evidence or infer a corporate action. If a halt has no verifiable close, **leave valuation blocked**. Do not use a last trade from another date, zero return, estimate or automatic carry-forward.
3. Save one private JSON object per missing symbol and price date outside version control. Keep the source record and approval in the private incident file. Use references without credentials, account numbers or raw statement data. This example is fictional.

```json
{
  "experiment_id": "example-paper",
  "symbol": "EXAMPLE",
  "date": "2026-08-10",
  "adjusted_close": "25.125",
  "adjustment": "all",
  "source": "independently reviewed daily history",
  "reference": "example-price-review-01",
  "operator": "reviewer-name"
}
```

Normally omit `valuation_date`. The session named by `date` must still be unvalued. The reporter may reuse the reviewed close as the next session’s prior price only when the original ledger actually used it for this symbol. If a bar disappears **after** its session was valued and prevents that next valuation, add `"valuation_date": "2026-08-11"` for the immediately following closed, unvalued session. Keep `date` equal to the missing price date. This only supplies the prior basis. It cannot revise the frozen day.

### Prices outside the neighbouring closes

The command compares the price with the last provider close before the date and the first one after it. Both dates must be completed sessions in the broker calendar. The check looks back up to 50 calendar days before the gap and ignores non-session dates and unfinished bars. At least one usable neighbouring close is required. A price more than 10% below the lower or above the higher of the two is refused, which catches a slipped decimal point or the wrong ticker. Recheck the price first. If the move is real, add `"large_move_reason"` with a short reference to the evidence. A smaller mistake can still fall inside that range, so compare the price with `nearby_closes` in the preview every time.

## Review and record

- Run `python aws/scripts/verify_close.py output/close.json` from the repository root for offline format validation. The [command](../aws/scripts/verify_close.py) requires a positive decimal string and all evidence fields. It has no order or publication step.
- Service modes require separate authorization. Verify the region, `TABLE_NAME`, `EXPERIMENT_ID` and paper credential parameter paths. Use a maintenance identity with parameter reads, consistent table reads, reporter lease writes and conditional evidence insertion. Include `dynamodb:ConditionCheckItem` on the lease and ledger. No new scheduled-function grant is needed. Pause competing writers and wait for earlier invocations to finish.
- Append `--check` for a read-only review of the experiment, calendar and provider history. A positive check requires a known symbol, an experiment already started, a closed session, nonempty source history and an absent exact-date bar. Privately compare the preview with the independently approved price. The confirmation digest binds the table name, configuration, complete file, previous evidence and the dates and prices in `nearby_closes`. If any of those change, repeat the preview and review before applying. A preview made before the close can also expire at the close, when today's finished bar becomes a neighbour. A completed write can be retried with its original confirmation. Possession of the digest does not establish approval.
- Once approved, replace `--check` with `--apply CONFIRMATION` using that digest. The command repeats validation under the reporter lease. A transaction guards the lease and the absence of the target LEDGER, then conditionally inserts the private evidence with configuration hash and timestamp. Identical retries are safe. A conflicting entry cannot overwrite the original unless it follows the correction steps below. Stop and investigate any error or incorrect entry before replay.
- Review other missing sessions and any intervening adjustment changes before replay. The reporter prefers a returned source bar and never substitutes evidence for a present invalid bar. The evidence only affects shadow valuation. It cannot change decisions, model inputs, broker holdings or orders.

## Correct an entry before it is used

An entry can be replaced until a ledger values its target session. A reference already used for this experiment, symbol and price date cannot be recycled, including after archival. Prepare the corrected file with a new `reference`, add `"corrects"` naming the recorded reference, and keep the same symbol, `date` and `valuation_date`. Run `--check` and `--apply` as before. The preview shows the price it `replaces`. One transaction checks that the reviewed entry is still the stored one and that no ledger exists for the session, saves the old entry as a separate private record, and writes the correction. Once a valuation has used a price, the tool refuses to change it.

### When a restored provider bar disappears again

Suppose you reviewed a missing August 10 close, but the provider restored its bar before the reporter ran. The August 10 ledger used the provider bar. If that bar disappears again, the reporter stops before using the old review as the August 11 prior basis. Check the August 10 LEDGER field `verified_closes` for that symbol and date. When the manual entry was unused, independently verify the adjusted price again and submit a correction with the original `date`, a new `reference`, `corrects` naming the unused reference and `valuation_date` set to the immediately following closed session. The tool archives the unused review while recording this new approval. August 10 stays frozen. This is the only permitted change of valuation date. It requires an unvalued next session.

## Verify catch-up

Run the reporter for the latest closed trading session using its dated event, for example `{"as_of_date":"2026-08-11"}`. For a long backlog use successively later closed dates within the reporter timeout. Recheck any new blocking price. Each completed ledger is immutable. A missed decision after inception becomes a no-trade mark and incurs no turnover cost.

Verify consecutive LEDGER dates, cash plus investments equaling equity, eight series through the requested date, the latest `PUBLISHED` marker and the served `data.json` date. A catch-up publishes the latest snapshot with all recovered points. It does not fabricate separate historical uploads. The public `verified_closes` map lists dates and tickers where the reporter used evidence. Operator names, sources and references remain private. Check the monitor and reconcile the account before any separately authorized restart.

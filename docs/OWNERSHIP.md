# Paper account ownership

Use a dedicated paper account. The global execution lease continues across experiment changes. A filled quantity belongs only to the verified paper account and experiment that submitted its intent. A broker balance, legacy BOTPOS, legacy order, old intent or watchlist entry alone cannot establish ownership. A single unexplained difference blocks the batch, including a short, an unexpected zero or a fraction.

## Read-only migration

1. Keep dry-run on, suspend any old executor, and reconcile all prior orders, including unknown responses, in the old namespace. Check the actual account and experiment independently. Never reuse an ID with different settings.
2. Prepare an ignored, private local quantity export, for example `output/positions.json` containing `{"broker":{"TSM":"3.106"},"confirmed":{}}`. Exclude credentials and account identifiers. Leave confirmed empty for a new experiment. For an existing scope supply only quantities derived from its verified orders and reviewed adjustments. Legacy holdings are never confirmed by default.
3. Run `python migration_preview.py output/positions.json`. This command only reads local JSON and the approved list. Compare each difference to independent fills, transfers and corporate-action statements. A matched quantity says nothing about whether a purchase is permitted. A removed ticker blocks the account until separately resolved. Never add it to an order to force an exit.
4. Prefer an empty account. For a reviewed transfer, record the source, destination, exact quantity, approver, date and evidence in the private change record. Use the adjustment procedure below with a unique reference for each entry. Never modify legacy records.

## Record a share adjustment

Use [adjust_position.py](../aws/scripts/adjust_position.py) only for independently verified changes. The account remains paused for unexplained balances, including fractions. A matching balance cannot prove ownership. The tool changes private attribution in DynamoDB. It has no order submission step.

1. Pause all writers, including any earlier stack, and resolve pending orders first. Verify the table, account, experiment and supporting evidence privately. For a corporate action, use the broker statement to establish the exact additional shares and the verified quantity before the change. Create an ignored local file such as `output/adjustment.json`. This fictional example adds 0.106 shares to a confirmed ten.

   ```json
   {
     "experiment_id": "example-paper",
     "symbol": "EXAMPLE",
     "before": "10",
     "delta": "0.106",
     "reason": "corporate_action",
     "operator": "reviewer-name",
     "reference": "example-statement-2026-12-15"
   }
   ```

2. Run `python aws/scripts/adjust_position.py output/adjustment.json` for offline validation only. Use signed decimal strings with at most nine digits after the decimal point. Keep credentials, raw account identifiers and statement contents out of this file.
3. The service modes below require separate authorization. Set the correct region, `TABLE_NAME`, `EXPERIMENT_ID` and paper credential parameter paths. Use a maintenance identity with the necessary parameter reads, table reads, lease writes and adjustment writes. The [DynamoDB transaction permissions](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis-iam.html) include `dynamodb:ConditionCheckItem` for the lease and pending-work checks. Scheduled functions receive no new adjustment privileges.
4. Append `--check` to the format command for a read-only preview. Confirm the private account and the displayed symbol, quantity before, proposed quantity after and broker balance against the approved evidence. The confirmation value binds this preview to the table name, account scope, experiment, broker quantity and file contents. Keep it private. It does not establish approval or replace independent review.
5. Once approved, replace `--check` with `--apply CONFIRMATION` using that value. Under the executor lease the script repeats the broker and state checks. The [transaction](https://docs.aws.amazon.com/amazondynamodb/latest/APIReference/API_TransactWriteItems.html) checks lease ownership, expiry margin and absence of work for the symbol, then inserts the adjustment only if its reference is unused. Existing evidence remains intact. Repeating an identical adjustment does not add shares twice. Recheck state after an interrupted request.
6. Run the read-only migration comparison again. Check the entire account, verify the next dry run, and retain the approval and reference. Resolve every outstanding mismatch before resuming. A correction to one symbol does not override the account-wide check.

For `transfer`, match the reviewed quantity to the broker. When moving the same account between experiments, retire the full attributed quantity in the old scope with a negative transfer first, then record the corresponding positive transfer in the new scope. These are separate reviewed writes. Keep both executors paused between them, including after an interruption. Only a full transfer out or rollback of a full incoming transfer can remove attribution while the same shares remain at the broker. A transfer does not move broker assets.

For `reversal`, add a `reverses` field naming the original reference, use a new reference, check later fills, set `before` to current confirmed shares and supply the exact opposite delta. Reverse a migration in destination-first order. Check each scope separately. Never reverse an adjustment to undo a real broker fill.

### Correct a reference or split related changes

The same command accepts an ordered JSON array of up to 98 entries for one experiment, symbol and reviewer. Each entry needs distinct evidence and a unique reference. Each `before` is the preceding balance plus its signed change. The final balance must equal the broker observation. Use the same offline, preview and approval steps. Review each reference and intermediate quantity. The transaction records the whole sequence together with a group digest and sequence numbers. A partial or conflicting group is refused. Keep cross-experiment transfers separate.

For a dividend entered under the wrong reference, reverse the original entry and record the correct evidence together. This fictional correction keeps the verified broker balance at 10.106 and preserves the original record.

```json
[
  {
    "experiment_id": "example-paper", "symbol": "EXAMPLE", "operator": "reviewer-name",
    "before": "10.106", "delta": "-0.106", "reason": "reversal",
    "reference": "example-undo-01", "reverses": "example-wrong-reference"
  },
  {
    "experiment_id": "example-paper", "symbol": "EXAMPLE", "operator": "reviewer-name",
    "before": "10", "delta": "0.106", "reason": "corporate_action",
    "reference": "example-correct-statement"
  }
]
```

If the broker already shows a transferred ten shares and a 0.106 dividend, use two separately supported entries. First record a `transfer` from zero by ten, then a `corporate_action` from ten by 0.106. Never bundle unrelated differences to force agreement.

## Resolve an unaccepted submission

A clear, readable client refusal such as an ordinary HTTP 403, 422 or 429 creates a terminal `rejected` record with zero filled shares. The executor continues the batch, preserving cash for other orders. A retry cannot send that same order again. A duplicate client ID, timeout, ambiguous response, malformed body or server error leaves the intent open. See the [order API](https://docs.alpaca.markets/us/reference/postorder) and [client ID lookup](https://docs.alpaca.markets/us/reference/getorderbyclientorderid). The local classification is conservative. Verify actual error payloads during an authorized paper review.

An unresolved intent pauses the account because its eventual fill can affect available cash and positions. Three missed lookups or 900 seconds trigger escalation. Neither elapsed time nor a missing lookup proves nonacceptance. The operator procedure below is for an independently confirmed absence only.

1. Pause execution and other writers. Verify the paper account, exact experiment, table, region, session, symbol and original client ID privately. Review order and fill history and obtain independent confirmation from the broker. If an order exists, use normal reconciliation. If the outcome is still unknown, keep execution disabled. Do not replace the order or delete a WORK row by hand.
2. Record the reviewer, dated broker evidence and verified account in the private incident record. Prepare a local ignored file such as `output/resolution.json` using only the five fields below. The reference should identify the independent confirmation for this specific intent. Keep secrets, raw account IDs and broker responses out of this file.

   ```json
   {
     "symbol": "EXAMPLE",
     "date": "2026-08-10",
     "client_order_id": "original-client-id",
     "operator": "reviewer-name",
     "reference": "private-incident-reference"
   }
   ```

3. Run `python aws/scripts/resolve_intent.py output/resolution.json` to validate the file locally. This checks format only. The following service modes are for authorized maintenance only. Set explicit `TABLE_NAME`, `EXPERIMENT_ID`, region and the intended paper credential parameter paths in the maintenance environment.
4. Append `--check` to query the paper account and state without writing. Verify the exact unresolved intent, no order by the supplied client ID, no open orders and matching confirmed shares for that ticker. A lookup failure, mismatched holdings or conflicting evidence blocks the operation.
5. Only with independent confirmation, use `--apply` in place of `--check`. This repeats the checks under the executor lease and records `not_accepted` with zero fills, original intent, lookup history, reviewer, reference and timestamp. The record precedes conditional removal of the matching active work. The tool never submits orders or modifies holdings. A repeated identical resolution preserves the audit entry. A conflicting resolution fails.
6. Verify the private record and remaining unresolved count. Reconcile the full account, inspect the next dry run, and confirm the alarm clears. If contradictory evidence surfaces, pause and investigate with the broker. Preserve the original record and document any corrections separately. This procedure cannot undo a fill or authorize a replacement order.

A confirmed stock dividend is a separate corporate action. Apply the independently documented exact quantity using the adjustment procedure above. Unexplained quantities continue to block the batch.

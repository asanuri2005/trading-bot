"""Read-only end-of-session audit. Emit aggregate counts via embedded metrics."""
import json

from shared import execution, experiment as exp, runtime, state


def lambda_handler(event, context):
    now = exp.now().astimezone(exp.NY)
    date = now.date().isoformat()
    broker = runtime.get_alpaca()
    session = next((exp.session(row) for row in broker.calendar(date, date)
                    if row["date"] == date), None)
    if not session or now < max(session.close, now.replace(hour=17, minute=45, second=0, microsecond=0)):
        return {"skipped": "no completed session due"}

    table = runtime.get_table()
    scope = state.scope(broker.account())
    run = exp.get(table, "RUN", date) or {}
    attempt, _ = execution.session_attempts(table, scope, date, run.get("run_id"))
    decision = bool(run.get("run_id")) and not run.get("no_trade")
    executed = attempt and attempt["status"] in {"executed", "preview"}
    metrics = dict(
        MissingDecision=int(not decision),
        MissingExecution=int(decision and not executed),
        OverduePublication=int(exp.get(table, "PUBLISHED", date) is None),
        UnresolvedSubmissions=len(state.unresolved_intents(table, scope)),
        RejectedOrders=sum(order["status"] == "rejected"
                           for order in state.day_orders(table, scope, date)),
        BlockedExits=len(execution.blocked_exits(table, scope)),
    )
    schema = dict(Namespace="PaperLedger", Dimensions=[["FunctionName"]],
                  Metrics=[dict(Name=name, Unit="Count") for name in metrics])
    print(json.dumps(dict(_aws=dict(Timestamp=int(now.timestamp() * 1000),
                                    CloudWatchMetrics=[schema]),
                          FunctionName=runtime.env("AWS_LAMBDA_FUNCTION_NAME", "local"),
                          date=date, **metrics)))
    return metrics

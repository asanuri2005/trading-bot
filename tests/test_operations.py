"""Offline tests for the deployment gates and read-only session monitor."""
import contextlib
import copy
import io
import json
import os
import re
import unittest
from unittest.mock import patch

import test_pipeline as fixtures
from shared import execution, experiment as exp, runtime, state
from shared.alpaca import AlpacaError


ROOT = fixtures.ROOT
TEMPLATE = (ROOT / "aws/template.yaml").read_text(encoding="utf-8")


def section(name):
    return re.search(rf"^  {name}:\n((?:    .*\n|\n)*)", TEMPLATE, re.MULTILINE)[1]


class InfrastructureTests(unittest.TestCase):
    def test_table_survives_stack_update_and_deletion(self):
        table = section("StateTable")
        self.assertIn("DeletionPolicy: Retain", table)
        self.assertIn("UpdateReplacePolicy: Retain", table)
        self.assertIn("PointInTimeRecoveryEnabled: true", table)
        self.assertIn("BlockPublicPolicy: true", section("DashboardBucket"))
        self.assertIn("DashboardOAC.Id", section("DashboardDistribution"))

    def test_function_permissions(self):
        self.assertNotIn("CrudPolicy", TEMPLATE)
        self.assertNotIn("parameter/trading-bot/*", TEMPLATE)
        for function in ("Signal", "Executor", "Reporter", "Monitor"):
            policy = section(function + "Function").split("Policies:", 1)[1]
            required = {"GetItem", "Query"}
            if function != "Monitor":
                required.add("PutItem")
            if function in ("Reporter", "Executor"):
                required.add("DeleteItem")
            self.assertEqual(set(re.findall(r"dynamodb:(\w+)", policy)), required)
            self.assertIn("StateTable.Arn", policy)
            self.assertIn("parameter/trading-bot/alpaca/key_id", policy)
            self.assertIn("parameter/trading-bot/alpaca/secret", policy)
            self.assertEqual("parameter/trading-bot/watchlist" in policy,
                             function in ("Signal", "Executor"))
            if function == "Reporter":
                self.assertIn("s3:PutObject", policy)
                self.assertIn("${DashboardBucket.Arn}/data.json", policy)
            else:
                self.assertNotIn("s3:", policy)

    def test_monitoring_is_silent_by_default(self):
        self.assertIn("cron(50 17 ? * * *)", section("MonitorFunction"))
        for function in ("Signal", "Executor", "Reporter", "Monitor"):
            alarm = section(function + "Errors")
            self.assertIn("MetricName: Errors", alarm)
            self.assertIn(f"!Ref {function}Function", alarm)
        self.assertIn("MetricName: Invocations", section("MonitorHeartbeat"))
        self.assertIn("TreatMissingData: breaching", section("MonitorHeartbeat"))
        for param in ("AlertEmail", "AlertTopicArn"):
            self.assertIn("Default: ''", section(param))
        self.assertIn("HasAlertEmail: !Not [!Equals [!Ref AlertEmail, '']]", TEMPLATE)
        self.assertIn("HasAlertTopic: !Not [!Equals [!Ref AlertTopicArn, '']]", TEMPLATE)
        resources = re.findall(r"^  (\w+):\n    Type: AWS::SNS::", TEMPLATE, re.M)
        self.assertCountEqual(resources, ["EmailAlertTopic", "EmailAlertSubscription", "EmailAlertPolicy"])
        for name in resources:
            self.assertIn("Condition: HasAlertEmail", section(name))

    def test_optional_email_and_external_topic_cover_every_alarm(self):
        alarms = re.findall(r"^  (\w+):\n    Type: AWS::CloudWatch::Alarm", TEMPLATE, re.M)
        self.assertEqual(len(alarms), 11)
        for alarm in alarms:
            actions = section(alarm).split("AlarmActions:", 1)[1]
            for condition, topic in (("HasAlertTopic", "AlertTopicArn"), ("HasAlertEmail", "EmailAlertTopic")):
                self.assertIn(f"!If [{condition}, !Ref {topic}, !Ref 'AWS::NoValue']", actions)
        self.assertIn("NoEcho: true", section("AlertEmail"))
        subscription = section("EmailAlertSubscription")
        for field in ("Protocol: email", "Endpoint: !Ref AlertEmail", "TopicArn: !Ref EmailAlertTopic"):
            self.assertIn(field, subscription)
        policy = section("EmailAlertPolicy")
        for field in ("Service: cloudwatch.amazonaws.com", "Action: sns:Publish", "Resource: !Ref EmailAlertTopic",
                      "aws:SourceAccount: !Ref AWS::AccountId", "aws:SourceArn:", "ArnEquals:"):
            self.assertIn(field, policy)
        self.assertCountEqual(re.findall(r"!GetAtt (\w+)\.Arn", policy), alarms)

    def test_no_implicit_universe_or_experiment(self):
        watchlist = section("Watchlist")
        self.assertNotIn("Default:", watchlist)
        self.assertNotIn("Default:", section("ExperimentId"))
        self.assertIn("Default: 'true'", section("DryRun"))
        self.assertIn("Default: '5000'", section("MaxOrderUsd"))
        self.assertIn("shared/watchlist.py", (ROOT / "aws/scripts/set_watchlist.sh").read_text())


class ReviewTests(unittest.TestCase):
    def test_approved_csv_sha_and_sam_match(self):
        from shared import watchlist

        value = watchlist.approved_file(ROOT / "watchlist.txt")
        self.assertEqual(len(value.split(",")), 50)
        self.assertIn(value, section("Watchlist"))
        self.assertNotIn("MU", value.split(","))
        with patch("boto3.client") as client:
            ssm = client.return_value.get_parameter
            ssm.return_value = {"Parameter": {"Value": value}}
            self.assertEqual(runtime.get_watchlist(), value.split(","))
            for altered in ("MU", value + ",MU", value.replace("TSM", "MU"),
                            value + ",TSM", value + ",", ""):
                ssm.return_value = {"Parameter": {"Value": altered}}
                with self.subTest(altered=altered), self.assertRaises(ValueError):
                    runtime.get_watchlist()

    def test_review_metadata_required(self):
        from shared import watchlist

        value = watchlist.approved_file(ROOT / "watchlist.txt")
        review = json.loads(watchlist.REVIEW.read_text())
        for key, bad in (("screened_on", "2026-02-30"), ("screened_on", "2999-01-01"),
                         ("source", ""), ("review_record", ""), ("review_revision", "unknown"),
                         ("sha256", "0" * 64), ("count", 49)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                watchlist.validate(value, dict(review, **{key: bad}))


class MonitorTests(unittest.TestCase):
    def setUp(self):
        import monitor_handler

        self.monitor = monitor_handler
        self.case = fixtures.PipelineTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.table, self.broker = self.case.table, self.case.broker
        self.date = exp.today()

    def check(self, hm="17:50"):
        before = copy.deepcopy(self.table.items)
        output = io.StringIO()
        with patch.object(exp, "now", return_value=fixtures.local(hm)), \
                patch.object(self.table, "scan", side_effect=AssertionError("unbounded scan")), \
                patch.object(self.broker, "submit_order", side_effect=AssertionError("broker write")), \
                contextlib.redirect_stdout(output):
            result = self.monitor.lambda_handler({}, None)
        self.assertEqual(before, self.table.items)
        if "skipped" not in result:
            event = json.loads(output.getvalue())
            self.assertNotIn("paper-fixture", output.getvalue())
            self.assertNotIn("private-client-id", output.getvalue())
            self.assertNotIn(self.case.scope, output.getvalue())
            fields = event["_aws"]["CloudWatchMetrics"][0]
            self.assertEqual(fields["Namespace"], "PaperLedger")
            self.assertEqual({m["Name"] for m in fields["Metrics"]}, set(result))
            for metric, count in result.items():
                self.assertEqual(event[metric], count)
                self.assertIn(f"MetricName: {metric}", TEMPLATE)
        return result

    def test_holiday_and_early_invocation_are_quiet(self):
        with patch.object(self.broker, "calendar", return_value=[]), \
                patch.object(self.broker, "account", side_effect=AssertionError):
            self.assertIn("skipped", self.check())
        self.assertIn("skipped", self.check("17:44"))

    def test_missing_and_no_trade_distinct_from_overdue_snapshot(self):
        missing = self.check()
        self.assertEqual(missing["MissingDecision"], 1)
        self.assertEqual(missing["OverduePublication"], 1)
        exp.put_once(self.table, "RUN", self.date, dict(no_trade=True))
        exp.put_once(self.table, "PUBLISHED", self.date, dict(date=self.date))
        updated = self.check()
        self.assertEqual(updated["OverduePublication"], 0)
        self.assertEqual(updated["MissingDecision"], 1)
        self.assertEqual(updated["MissingExecution"], 0)

    def test_half_day_verified_preview_and_safety_alerts(self):
        day = dict(date=self.date, open="09:30", close="13:00")
        scope = self.case.scope
        exp.put_once(self.table, "RUN", self.date, dict(date=self.date, run_id="test"))
        exp.put_once(self.table, "PUBLISHED", self.date, dict(date=self.date))
        with patch.object(self.broker, "calendar", return_value=[day]):
            self.assertEqual(self.check()["MissingExecution"], 1)
            key = f"EXEC#{scope}"
            exp.put_once(self.table, key, self.date + "#1", dict(
                date=self.date, run_id="test", status="preview", dry_run=True, blocked_exits=["A"]))
            self.assertFalse(any(self.check().values()))
            exp.put_once(self.table, key, self.date + "#2", dict(
                date=self.date, run_id="test", status="skipped"))
            self.table.put_item(Item=dict(pk=f"EXIT#{scope}", sk="A"))
            state.put_intent(self.table, scope, "private-client-id", "A", "buy", 1, 20,
                             "test", self.date)
            result = self.check()
            self.assertEqual(result["MissingExecution"], 0)
            self.assertEqual(result["BlockedExits"], 1)
            self.assertEqual(result["UnresolvedSubmissions"], 1)

    def test_completed_paper_run_survives_duplicate_and_other_run_ids(self):
        self.table.page_size = 1
        key = f"EXEC#{self.case.scope}"
        exp.put_once(self.table, "RUN", self.date, dict(date=self.date, run_id="real"))
        for n, (run_id, status) in enumerate((("real", "executed"), ("real", "skipped"),
                                               ("other", "preview"))):
            exp.put_once(self.table, key, self.date + "#" + str(n), dict(
                date=self.date, run_id=run_id, status=status, dry_run=status == "preview"))
        self.assertEqual(self.check()["MissingExecution"], 0)

    def test_all_orders_refused_raise_rejection_and_blocked_exit_alarms(self):
        self.case.signal()
        run = exp.get(self.table, "RUN", self.date)
        # Make a deterministic exit and entry, keeping all eight books.
        for book in run["books"].values():
            book["weights"] = dict(A=0, B=0, C=0, D=0)
        run["books"]["tsmom_126"]["weights"]["B"] = .01
        self.table.items[("RUN#test", self.date)]["payload"] = json.dumps(run)
        self.broker.pos["A"] = 3
        fixtures.seed_position(self.table, self.case.scope, "A", 3, "initial")
        exp.put_once(self.table, "PUBLISHED", self.date, dict(date=self.date))
        with patch.dict(os.environ, DRY_RUN="false"), patch.object(
                self.broker, "submit_order", side_effect=AlpacaError("refused", 403)) as send:
            self.case.execute()
            self.case.execute()
            self.assertEqual(send.call_count, 2)
        self.table.page_size = 1
        result = self.check()
        self.assertEqual(result["BlockedExits"], 1)
        self.assertEqual(result["RejectedOrders"], 2)
        self.assertEqual(result["MissingExecution"], 0)
        self.assertEqual(result["UnresolvedSubmissions"], 0)
        self.assertEqual(execution.summary(self.table, self.case.scope, run, True)["blocked_exits"], ["A"])
        self.assertEqual(self.check(), result)
        with patch.dict(os.environ, EXPERIMENT_ID="other"):
            self.assertEqual(self.check()["RejectedOrders"], 0)
        with patch.object(exp, "today", return_value="2026-08-11"):
            self.assertEqual(self.check()["RejectedOrders"], 0)
            self.assertEqual(self.check()["BlockedExits"], 1)

    def test_delayed_rejection_of_sell_is_durable_after_refresh(self):
        scope = self.case.scope
        fixtures.seed_position(self.table, scope, "A", 3, "initial")
        self.broker.pos["A"] = 3
        self.broker.fill = "new"
        intent = state.put_intent(self.table, scope, "private-client-id", "A", "sell", 3, 20,
                                  "original", self.date)
        order = self.broker.submit_order("A", 3, "sell", "private-client-id")
        state.observe(self.table, scope, intent, order)
        self.assertFalse(execution.blocked_exits(self.table, scope))
        order["status"] = "rejected"
        state.refresh_orders(self.broker, self.table, scope)
        self.assertEqual(execution.blocked_exits(self.table, scope), ["A"])
        self.assertEqual(self.check()["RejectedOrders"], 1)
        self.assertFalse(state.pending_trades(self.table, scope))

    def test_rejection_alarm_uses_existing_optional_destination(self):
        self.assertIn("  RejectedOrdersAlarm:", TEMPLATE)
        alarm = section("RejectedOrdersAlarm")
        for value in ("MetricName: RejectedOrders", "Namespace: PaperLedger", "Threshold: 1",
                      "Value: !Ref MonitorFunction", "!If [HasAlertTopic, !Ref AlertTopicArn"):
            self.assertIn(value, alarm)

    def test_preview_cannot_cover_a_skipped_paper_attempt_in_either_order(self):
        self.case.signal()
        self.case.execute()
        self.assertEqual(self.check()["MissingExecution"], 0)
        with patch.dict(os.environ, DRY_RUN="false"), patch.object(self.broker, "open_orders",
                                                                  return_value=[{"symbol": "A"}]):
            self.assertIn("open orders", self.case.execute()["skipped"])
        run = exp.get(self.table, "RUN", self.date)
        for _ in range(2):
            self.assertEqual(self.check()["MissingExecution"], 1)
            summary = execution.summary(self.table, self.case.scope, run, True)
            self.assertFalse(summary["dry_run"])
            self.assertEqual(summary["status"], "skipped")
            self.assertIn("open orders", summary["reason"])
            self.case.execute()
        with patch.dict(os.environ, DRY_RUN="false"):
            self.case.execute()
        self.assertEqual(self.check()["MissingExecution"], 0)

    def test_rejected_exit_survives_interrupted_cleanup_and_clears_on_verified_sale(self):
        scope = self.case.scope
        fixtures.seed_position(self.table, scope, "A", 2, "initial")
        self.broker.pos["A"] = 2
        intent = state.put_intent(self.table, scope, "refused", "A", "sell", 2, 20,
                                  "yesterday", "2026-08-07")
        with patch.object(self.table, "delete_item", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                state.close_unaccepted(self.table, scope, intent, http_status=422)
        state.refresh_orders(self.broker, self.table, scope)
        self.assertEqual(self.check()["BlockedExits"], 1)
        self.assertEqual(self.check()["RejectedOrders"], 0)
        self.case.signal()
        run = exp.get(self.table, "RUN", self.date)
        for book in run["books"].values():
            book["weights"] = dict(A=0, B=0, C=0, D=0)
        self.table.items[("RUN#test", self.date)]["payload"] = json.dumps(run)
        self.case.execute()
        self.assertEqual(self.check()["BlockedExits"], 1)
        with patch.dict(os.environ, DRY_RUN="false"):
            self.case.execute()
        self.assertEqual(self.broker.pos["A"], 0)
        self.assertEqual(self.check()["BlockedExits"], 0)

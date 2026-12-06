"""The Monday metrics email, set up only when its parameter is configured."""

from recipe_stack_helpers import MAIL_DOMAIN, REPORT_DOMAIN, policy_statements, template


def test_weekly_report_runs_on_monday_mornings_central_time():
    t = template(REPORT_DOMAIN)
    t.has_resource_properties("AWS::Scheduler::Schedule", {
        "ScheduleExpression": "cron(0 8 ? * MON *)",
        "ScheduleExpressionTimezone": "America/Chicago",
        "State": "ENABLED",
    })
    report = next(r for r in t.find_resources("AWS::Lambda::Function").values()
                  if r["Properties"].get("Handler") == "report.handler")["Properties"]
    env = report["Environment"]["Variables"]
    assert env["REPORT_TO_PARAMETER"] == "/recipe-book/report-to"
    assert env["FROM_ADDRESS"] == "Family Foodie Book reports <reports@example.com>"
    assert env["REPLY_TO_ADDRESS"] == "support@example.com"
    assert "@" not in str(t.to_json()).replace("@example.com", "").replace("@aws-cdk/aws-s3", "")


def test_weekly_report_can_only_read_and_send():
    t = template(REPORT_DOMAIN)
    actions = {a for s in policy_statements(t, "WeeklyReport") for a in
               (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])}
    assert not [a for a in actions if a.startswith("dynamodb:") and
                any(word in a for word in ("Put", "Update", "Delete", "Write"))]
    assert {"dynamodb:Scan", "cognito-idp:ListUsers", "logs:StartQuery", "logs:GetQueryResults",
            "ssm:GetParameter", "ses:SendEmail"} <= actions
    assert not [a for a in actions if a.startswith("cognito-idp:") and a != "cognito-idp:ListUsers"]
    [start_query] = [s for s in policy_statements(t, "WeeklyReport") if s["Action"] == "logs:StartQuery"]
    assert all("ApiAccessLogs" in str(resource) for resource in start_query["Resource"])


def test_weekly_report_needs_its_parameter():
    t = template(MAIL_DOMAIN)
    t.resource_count_is("AWS::Scheduler::Schedule", 0)
    assert not [r for r in t.find_resources("AWS::Lambda::Function").values()
                if r["Properties"].get("Handler") == "report.handler"]

"""Guards the app stack's data and its optional custom domain."""

import os
import sys

import aws_cdk as cdk
from aws_cdk.assertions import Match, Template

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from recipe_stack import RecipeBookStack  # noqa: E402

DOMAIN = {
    "name": "example.com",
    "certificateArn": "arn:aws:acm:us-east-1:123456789012:certificate/11111111-2222-3333-4444-555555555555",
    "hostedZoneId": "Z0123456789ABCDEFGHIJ",
}


def template(domain=None):
    # Skip bundling the Lambda (a pip download); these checks only read the template.
    app = cdk.App(context={"aws:cdk:bundling-stacks": []})
    stack = RecipeBookStack(app, "RecipeBook", domain=domain,
                            env=cdk.Environment(account="123456789012", region="us-east-2"))
    return Template.from_stack(stack)


def test_table_and_user_pool_are_retained():
    t = template()
    for resource_type in ("AWS::DynamoDB::GlobalTable", "AWS::Cognito::UserPool"):
        resources = t.find_resources(resource_type)
        assert len(resources) == 1, resource_type
        resource = next(iter(resources.values()))
        assert resource["DeletionPolicy"] == "Retain", resource_type
        assert resource["UpdateReplacePolicy"] == "Retain", resource_type


def table_replica():
    table = next(iter(template().find_resources("AWS::DynamoDB::GlobalTable").values()))["Properties"]
    (replica,) = table["Replicas"]  # one copy, in the project's Region
    return replica


# Both were first turned on by hand in the console. They live here now, so a new or
# replaced table (a beta stack, a key change) starts out protected too.
def test_table_keeps_35_days_of_point_in_time_backups():
    assert table_replica().get("PointInTimeRecoverySpecification") == {
        "PointInTimeRecoveryEnabled": True, "RecoveryPeriodInDays": 35}


def test_table_cannot_be_deleted_by_accident():
    assert table_replica().get("DeletionProtectionEnabled") is True


def test_table_indexes_match_what_the_api_queries():
    # backend/recipe_api/main.py queries these by name. CloudFormation can add only one
    # index per deploy, so a change here should add (or remove) a single index at a time.
    table = next(iter(template().find_resources("AWS::DynamoDB::GlobalTable").values()))["Properties"]
    indexes = {i["IndexName"]: [(k["AttributeName"], k["KeyType"]) for k in i["KeySchema"]]
               for i in table["GlobalSecondaryIndexes"]}
    assert indexes == {
        "gsi1": [("gsi1pk", "HASH"), ("gsi1sk", "RANGE")],
        "byAuthor": [("authorId", "HASH"), ("createdAt", "RANGE")],
    }


def test_content_guardrail_stays_in_the_region_and_only_the_api_uses_it():
    t = template()
    (guardrail,) = t.find_resources("AWS::Bedrock::Guardrail").values()
    props = guardrail["Properties"]
    # STANDARD tier (or a cross-Region profile) would send text to other Regions.
    assert props["ContentPolicyConfig"]["ContentFiltersTierConfig"] == {"TierName": "CLASSIC"}
    assert "CrossRegionConfig" not in props
    filters = {f["Type"]: f["InputStrength"] for f in props["ContentPolicyConfig"]["FiltersConfig"]}
    assert filters == {"HATE": "HIGH", "INSULTS": "MEDIUM", "SEXUAL": "HIGH", "VIOLENCE": "MEDIUM",
                       "MISCONDUCT": "MEDIUM"}
    assert props["WordPolicyConfig"]["ManagedWordListsConfig"] == [{"Type": "PROFANITY"}]
    # Named per stack, so a second copy (a beta stack) gets its own.
    assert props["Name"] == "RecipeBook-content"

    (logical_id,) = t.find_resources("AWS::Bedrock::Guardrail")
    api = next(r for r in t.find_resources("AWS::Lambda::Function").values()
               if r["Properties"].get("Handler") == "main.handler")["Properties"]
    assert api["Environment"]["Variables"]["GUARDRAIL_ID"] == {"Fn::GetAtt": [logical_id, "GuardrailId"]}
    assert api["Environment"]["Variables"]["GUARDRAIL_VERSION"] == "DRAFT"
    assert api["Timeout"] == 15
    statements = [s for p in t.find_resources("AWS::IAM::Policy").values()
                  for s in p["Properties"]["PolicyDocument"]["Statement"] if "bedrock:ApplyGuardrail" in str(s)]
    assert statements == [{"Action": "bedrock:ApplyGuardrail", "Effect": "Allow",
                           "Resource": {"Fn::GetAtt": [logical_id, "GuardrailArn"]}}]


def media_bucket(t=None):
    buckets = (t or template()).find_resources("AWS::S3::Bucket")
    ((logical_id, bucket),) = [(k, b) for k, b in buckets.items() if k.startswith("MediaBucket")]
    return logical_id, bucket


def test_media_bucket_is_private_retained_and_ssl_only():
    t = template()
    logical_id, bucket = media_bucket(t)
    assert bucket["DeletionPolicy"] == "Retain" and bucket["UpdateReplacePolicy"] == "Retain"
    block = bucket["Properties"]["PublicAccessBlockConfiguration"]
    assert all(block[k] for k in ("BlockPublicAcls", "BlockPublicPolicy", "IgnorePublicAcls",
                                  "RestrictPublicBuckets"))
    # Photos are user data: no auto-delete helper (it would tag the bucket), and S3 encrypts them.
    assert "aws-cdk:auto-delete-objects" not in str(bucket["Properties"].get("Tags"))
    assert bucket["Properties"]["BucketEncryption"]["ServerSideEncryptionConfiguration"] == [
        {"ServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]
    # enforce_ssl puts a Deny on aws:SecureTransport=false in the bucket's policy.
    (policy,) = [p for p in t.find_resources("AWS::S3::BucketPolicy").values()
                 if p["Properties"]["Bucket"] == {"Ref": logical_id}]
    (deny,) = [s for s in policy["Properties"]["PolicyDocument"]["Statement"]
               if s["Effect"] == "Deny" and s.get("Condition") == {"Bool": {"aws:SecureTransport": "false"}}]
    assert deny["Principal"] == {"AWS": "*"} and deny["Action"] == "s3:*"


def test_media_bucket_expires_unattached_uploads_after_two_days():
    (rule,) = media_bucket()[1]["Properties"]["LifecycleConfiguration"]["Rules"]
    assert rule["ExpirationInDays"] == 2
    assert rule["TagFilters"] == [{"Key": "state", "Value": "unattached"}]


def test_media_bucket_cors_allows_only_the_site():
    (cors,) = media_bucket(template(DOMAIN))[1]["Properties"]["CorsConfiguration"]["CorsRules"]
    assert cors["AllowedOrigins"] == ["https://example.com"]
    assert sorted(cors["AllowedMethods"]) == ["GET", "POST"]


def test_csp_allows_photos_from_the_media_bucket():
    t = template()
    logical_id, _ = media_bucket(t)
    (policy,) = t.find_resources("AWS::CloudFront::ResponseHeadersPolicy").values()
    csp = policy["Properties"]["ResponseHeadersPolicyConfig"]["SecurityHeadersConfig"][
        "ContentSecurityPolicy"]["ContentSecurityPolicy"]
    host = {"Fn::GetAtt": [logical_id, "RegionalDomainName"]}
    # The policy is an Fn::Join; swap the bucket's host for a marker so the directives can be read.
    text = "".join(p if isinstance(p, str) else "<HOST>" if p == host else "<?>" for p in csp["Fn::Join"][1])
    # Uploads (connect-src) and display (img-src) both use the bucket's regional host.
    for directive in ("img-src", "connect-src"):
        section = next(s for s in text.split("; ") if s.startswith(directive))
        assert "https://<HOST>" in section, directive
    # The form previews a picked photo from a blob: URL; only img-src may allow that.
    sections = {s.split(" ")[0]: s for s in text.split("; ")}
    assert "blob:" in sections["img-src"].split(" ")
    assert "blob:" not in text.replace(sections["img-src"], "")


def test_api_can_use_photo_objects_only_under_the_photos_prefix():
    t = template()
    logical_id, _ = media_bucket(t)
    api = next(r for r in t.find_resources("AWS::Lambda::Function").values()
               if r["Properties"].get("Handler") == "main.handler")["Properties"]
    assert api["Environment"]["Variables"]["MEDIA_BUCKET"] == {"Ref": logical_id}
    (statement,) = [s for s in policy_statements(t, "ApiFunction") if "/photos/*" in str(s)]
    assert sorted(statement["Action"]) == ["s3:DeleteObject", "s3:DeleteObjectTagging", "s3:GetObject",
                                           "s3:PutObject", "s3:PutObjectTagging"]
    assert statement["Resource"] == {"Fn::Join": ["", [{"Fn::GetAtt": [logical_id, "Arn"]}, "/photos/*"]]}
    # Listing is what makes S3 answer 404 (not 403) for a missing key. It has no prefix condition,
    # because s3:prefix is only set on list requests and would not apply to HeadObject.
    (listing,) = [s for p in t.find_resources("AWS::IAM::Policy").values()
                  for s in p["Properties"]["PolicyDocument"]["Statement"] if s["Action"] == "s3:ListBucket"]
    assert listing["Resource"] == {"Fn::GetAtt": [logical_id, "Arn"]}
    assert "Condition" not in listing


def test_without_a_domain_the_site_uses_the_cloudfront_address():
    t = template()
    t.resource_count_is("AWS::Route53::RecordSet", 0)
    t.resource_count_is("AWS::CloudFront::Function", 0)
    distribution = next(iter(t.find_resources("AWS::CloudFront::Distribution").values()))
    assert "Aliases" not in distribution["Properties"]["DistributionConfig"]


def test_custom_domain_serves_both_names_and_redirects_to_one():
    t = template(DOMAIN)
    t.has_resource_properties("AWS::CloudFront::Distribution", {"DistributionConfig": Match.object_like({
        "Aliases": ["example.com", "www.example.com"],
        "ViewerCertificate": Match.object_like({"AcmCertificateArn": DOMAIN["certificateArn"],
                                                "SslSupportMethod": "sni-only"}),
        "DefaultCacheBehavior": Match.object_like({"FunctionAssociations": [
            Match.object_like({"EventType": "viewer-request"})]}),
    })})
    function = next(iter(t.find_resources("AWS::CloudFront::Function").values()))["Properties"]
    assert function["FunctionConfig"]["Runtime"] == "cloudfront-js-2.0"
    assert 'host === "example.com"' in function["FunctionCode"]


def test_custom_domain_dns_records_and_cors():
    t = template(DOMAIN)
    records = t.find_resources("AWS::Route53::RecordSet")
    assert sorted((r["Properties"]["Name"], r["Properties"]["Type"]) for r in records.values()) == [
        ("example.com.", "A"), ("example.com.", "AAAA"), ("www.example.com.", "A"), ("www.example.com.", "AAAA")]
    assert all(r["Properties"]["HostedZoneId"] == DOMAIN["hostedZoneId"] for r in records.values())
    t.has_resource_properties("AWS::ApiGatewayV2::Api", {
        "CorsConfiguration": Match.object_like({"AllowOrigins": ["https://example.com"]})})


MAIL_DOMAIN = {**DOMAIN, "supportForwardToParameter": "/recipe-book/support-forward-to"}


def records_by_name_and_type(t):
    return {(r["Properties"]["Name"] if isinstance(r["Properties"]["Name"], str) else "<token>",
             r["Properties"]["Type"]): r["Properties"]
            for r in t.find_resources("AWS::Route53::RecordSet").values()}


def test_support_mail_adds_mail_records_and_keeps_the_site_records():
    t = template(MAIL_DOMAIN)
    records = records_by_name_and_type(t)
    for name in ("example.com.", "www.example.com."):  # the CloudFront aliases are unchanged
        assert {(name, "A"), (name, "AAAA")} <= records.keys()
    assert records[("example.com.", "MX")]["ResourceRecords"] == ["10 inbound-smtp.us-east-2.amazonaws.com"]
    assert records[("example.com.", "TXT")]["ResourceRecords"] == ['"v=spf1 include:amazonses.com ~all"']
    assert records[("_dmarc.example.com.", "TXT")]["ResourceRecords"] == [
        '"v=DMARC1; p=none; rua=mailto:dmarc-reports@example.com"']
    assert records[("mail.example.com.", "MX")]["ResourceRecords"] == ["10 feedback-smtp.us-east-2.amazonses.com"]
    assert records[("mail.example.com.", "TXT")]["ResourceRecords"] == ['"v=spf1 include:amazonses.com ~all"']
    dkim = [r for r in t.find_resources("AWS::Route53::RecordSet").values() if r["Properties"]["Type"] == "CNAME"]
    assert len(dkim) == 3  # Easy DKIM
    t.has_resource_properties("AWS::SES::EmailIdentity", {
        "EmailIdentity": "example.com",
        "MailFromAttributes": Match.object_like({"MailFromDomain": "mail.example.com"})})


def test_support_mail_is_stored_then_forwarded_and_the_rules_are_activated():
    t = template(MAIL_DOMAIN)
    rules = sorted((r["Properties"]["Rule"] for r in t.find_resources("AWS::SES::ReceiptRule").values()),
                   key=lambda rule: rule["Recipients"])
    assert [rule["Recipients"] for rule in rules] == [["dmarc-reports@example.com"], ["support@example.com"]]
    assert all(rule["ScanEnabled"] and rule["Enabled"] for rule in rules)
    dmarc, support = rules
    assert [list(action) for action in support["Actions"]] == [["S3Action"], ["LambdaAction"]]
    assert support["Actions"][0]["S3Action"]["ObjectKeyPrefix"] == "support/"
    assert support["Actions"][1]["LambdaAction"]["InvocationType"] == "Event"
    assert [list(action) for action in dmarc["Actions"]] == [["S3Action"]]
    activate = next(iter(t.find_resources("Custom::AWS").values()))["Properties"]
    assert "setActiveReceiptRuleSet" in str(activate["Create"]) and "setActiveReceiptRuleSet" in str(activate["Delete"])

    # The mail bucket is the one with a lifecycle rule that isn't the media bucket's tag-filtered one.
    bucket = next(r for r in t.find_resources("AWS::S3::Bucket").values()
                  if "LifecycleConfiguration" in r["Properties"]
                  and "TagFilters" not in r["Properties"]["LifecycleConfiguration"]["Rules"][0])
    assert bucket["DeletionPolicy"] == "Retain"
    assert bucket["Properties"]["LifecycleConfiguration"]["Rules"][0]["ExpirationInDays"] == 365


def test_forwarder_reads_the_address_from_parameter_store_at_run_time():
    t = template(MAIL_DOMAIN)
    forwarder = next(r for r in t.find_resources("AWS::Lambda::Function").values()
                     if r["Properties"].get("Handler") == "forwarder.handler")["Properties"]
    env = forwarder["Environment"]["Variables"]
    assert env["FORWARD_TO_PARAMETER"] == "/recipe-book/support-forward-to"
    assert env["FROM_ADDRESS"] == "support@example.com"
    assert forwarder["Runtime"] == "python3.13" and forwarder["Architectures"] == ["arm64"]
    # The only addresses in the template are the domain's own.
    assert "@" not in str(t.to_json()).replace("@example.com", "").replace("@aws-cdk/aws-s3", "")
    t.has_resource_properties("AWS::IAM::Policy", {"PolicyDocument": Match.object_like({
        "Statement": Match.array_with([Match.object_like({
            "Action": "ssm:GetParameter",
            "Resource": {"Fn::Join": ["", Match.array_with([
                ":ssm:us-east-2:123456789012:parameter/recipe-book/support-forward-to"])]},
        })])})})


def test_support_mail_needs_its_parameter():
    t = template(DOMAIN)
    for resource_type in ("AWS::SES::EmailIdentity", "AWS::SES::ReceiptRuleSet", "Custom::AWS"):
        t.resource_count_is(resource_type, 0)


REPORT_DOMAIN = {**MAIL_DOMAIN, "weeklyReportToParameter": "/recipe-book/report-to"}


def policy_statements(t, role_prefix):
    policies = [p for logical_id, p in t.find_resources("AWS::IAM::Policy").items()
                if logical_id.startswith(role_prefix)]
    return [s for p in policies for s in p["Properties"]["PolicyDocument"]["Statement"]]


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


def test_photo_check_runs_on_new_full_images():
    t = template()
    fn = next(r for r in t.find_resources("AWS::Lambda::Function").values()
              if r["Properties"].get("Handler") == "check.handler")["Properties"]
    assert fn["Runtime"] == "python3.13" and fn["Architectures"] == ["arm64"]
    assert set(fn["Environment"]["Variables"]) == {"TABLE_NAME", "MEDIA_BUCKET"}
    t.has_resource_properties("Custom::S3BucketNotifications", {"NotificationConfiguration": Match.object_like({
        "LambdaFunctionConfigurations": [Match.object_like({
            "Events": ["s3:ObjectCreated:*"],
            "Filter": {"Key": {"FilterRules": Match.array_with([
                {"Name": "suffix", "Value": "/full"}, {"Name": "prefix", "Value": "photos/"}])}},
        })]})})


def object_grants(t, role_prefix, logical_id):
    """{object prefix: actions} for a role's S3 object statements in the media bucket."""
    grants = {}
    for s in policy_statements(t, role_prefix):
        resources = s["Resource"] if isinstance(s["Resource"], list) else [s["Resource"]]
        actions = s["Action"] if isinstance(s["Action"], list) else [s["Action"]]
        for r in resources:
            if isinstance(r, dict) and "Fn::Join" in r and r["Fn::Join"][1][0] == {"Fn::GetAtt": [logical_id, "Arn"]}:
                grants.setdefault(r["Fn::Join"][1][1], set()).update(actions)
    return grants


def test_photo_check_reads_uploads_and_writes_only_checked_copies():
    t = template()
    logical_id, _ = media_bucket(t)
    grants = object_grants(t, "PhotoCheck", logical_id)
    assert set(grants) == {"/photos/*", "/checked/*"}
    # Uploads: read, then deleted. Never written.
    assert "s3:GetObject" in str(grants["/photos/*"]) and "s3:DeleteObject*" in grants["/photos/*"]
    assert not [a for a in grants["/photos/*"] if a.startswith("s3:Put")]
    # Checked copies: written with their expiry tag, untagged, deleted. Never read.
    assert grants["/checked/*"] == {"s3:PutObject", "s3:PutObjectTagging", "s3:DeleteObjectTagging",
                                    "s3:DeleteObject*"}
    dynamo = {a for s in policy_statements(t, "PhotoCheck") for a in
              (s["Action"] if isinstance(s["Action"], list) else [s["Action"]]) if a.startswith("dynamodb:")}
    assert dynamo == {"dynamodb:GetItem", "dynamodb:UpdateItem"}


def test_api_signs_checked_copies_but_cannot_write_them():
    t = template()
    logical_id, _ = media_bucket(t)
    grants = object_grants(t, "ApiFunction", logical_id)
    assert set(grants) == {"/photos/*", "/checked/*"}
    assert grants["/checked/*"] == {"s3:GetObject", "s3:DeleteObject", "s3:PutObjectTagging",
                                    "s3:DeleteObjectTagging"}


def test_a_failing_photo_check_raises_an_alarm_in_the_stack_region():
    t = template()
    (alarm,) = t.find_resources("AWS::CloudWatch::Alarm").values()
    props = alarm["Properties"]
    check_id = next(k for k, r in t.find_resources("AWS::Lambda::Function").items()
                    if r["Properties"].get("Handler") == "check.handler")
    assert props["MetricName"] == "Errors" and props["Namespace"] == "AWS/Lambda"
    assert props["Dimensions"] == [{"Name": "FunctionName", "Value": {"Ref": check_id}}]
    assert props["Statistic"] == "Sum" and props["Period"] == 300
    assert props["Threshold"] == 1 and props["ComparisonOperator"] == "GreaterThanOrEqualToThreshold"
    assert props["EvaluationPeriods"] == 1 and props["TreatMissingData"] == "notBreaching"
    assert "AlarmActions" not in props  # see docs/operations.md: it's checked in the console


def test_photo_check_may_call_rekognition():
    t = template()
    t.has_resource_properties("AWS::IAM::Policy", {"PolicyDocument": Match.object_like({
        "Statement": Match.array_with([Match.object_like({
            "Action": "rekognition:DetectModerationLabels", "Effect": "Allow", "Resource": "*"})])})})

def test_recipe_steps_to_appear_as_steps():
    (deployment,) = template().find_resources("Custom::CDKBucketDeployment").values()
    assert deployment["Properties"]["SystemMetadata"] == {"cache-control": "no-cache"}
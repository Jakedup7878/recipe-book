"""Support mail (support@ and dmarc-reports@), set up only when its parameter is configured."""

from aws_cdk.assertions import Match

from recipe_stack_helpers import DOMAIN, MAIL_DOMAIN, template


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

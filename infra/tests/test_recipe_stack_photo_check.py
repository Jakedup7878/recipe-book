"""The PhotoCheck Lambda, which screens each uploaded photo with Rekognition."""

from aws_cdk.assertions import Match

from recipe_stack_helpers import media_bucket, object_grants, policy_statements, template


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

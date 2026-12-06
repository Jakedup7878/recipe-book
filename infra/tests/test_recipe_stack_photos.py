"""The private photo bucket, and what the API may do with the photos in it.

The Lambda that checks each upload has its own file: test_recipe_stack_photo_check.py.
"""

from recipe_stack_helpers import DOMAIN, media_bucket, object_grants, policy_statements, template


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


def test_api_signs_checked_copies_but_cannot_write_them():
    t = template()
    logical_id, _ = media_bucket(t)
    grants = object_grants(t, "ApiFunction", logical_id)
    assert set(grants) == {"/photos/*", "/checked/*"}
    assert grants["/checked/*"] == {"s3:GetObject", "s3:DeleteObject", "s3:PutObjectTagging",
                                    "s3:DeleteObjectTagging"}

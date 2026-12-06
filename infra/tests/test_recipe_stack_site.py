"""How the site is served: at the CloudFront address, or at the custom domain with its DNS records."""

from aws_cdk.assertions import Match

from recipe_stack_helpers import DOMAIN, template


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


def test_browsers_recheck_site_files_on_every_visit():
    (deployment,) = template().find_resources("Custom::CDKBucketDeployment").values()
    assert deployment["Properties"]["SystemMetadata"] == {"cache-control": "no-cache"}

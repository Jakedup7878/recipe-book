"""Shared setup for the test_recipe_stack_*.py files.

Not named test_*, so pytest doesn't collect it; the test files import from it. Only what
more than one of them uses lives here. A helper that one file needs stays in that file.
"""

import os
import sys

import aws_cdk as cdk
from aws_cdk.assertions import Template

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from recipe_stack import RecipeBookStack  # noqa: E402

# The stack's optional settings (cdk.json's "domain"). Each one turns on one more feature.
DOMAIN = {
    "name": "example.com",
    "certificateArn": "arn:aws:acm:us-east-1:123456789012:certificate/11111111-2222-3333-4444-555555555555",
    "hostedZoneId": "Z0123456789ABCDEFGHIJ",
}
MAIL_DOMAIN = {**DOMAIN, "supportForwardToParameter": "/recipe-book/support-forward-to"}
REPORT_DOMAIN = {**MAIL_DOMAIN, "weeklyReportToParameter": "/recipe-book/report-to"}


def template(domain=None):
    # Skip bundling the Lambda (a pip download); these checks only read the template.
    app = cdk.App(context={"aws:cdk:bundling-stacks": []})
    stack = RecipeBookStack(app, "RecipeBook", domain=domain,
                            env=cdk.Environment(account="123456789012", region="us-east-2"))
    return Template.from_stack(stack)


def policy_statements(t, role_prefix):
    """Every IAM statement in the policies whose logical ID starts with role_prefix."""
    policies = [p for logical_id, p in t.find_resources("AWS::IAM::Policy").items()
                if logical_id.startswith(role_prefix)]
    return [s for p in policies for s in p["Properties"]["PolicyDocument"]["Statement"]]


def media_bucket(t=None):
    """(logical ID, resource) of the photo bucket."""
    buckets = (t or template()).find_resources("AWS::S3::Bucket")
    ((logical_id, bucket),) = [(k, b) for k, b in buckets.items() if k.startswith("MediaBucket")]
    return logical_id, bucket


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

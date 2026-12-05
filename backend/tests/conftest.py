import importlib
import json
import os
import sys

import pytest
from moto import mock_aws

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import devtools  # noqa: E402

@pytest.fixture
def api():
    devtools.use_fake_aws("recipes-test")  # other test modules point TABLE_NAME elsewhere
    with mock_aws():
        devtools.create_table("recipes-test")
        devtools.create_media_bucket(os.environ["MEDIA_BUCKET"])
        import main
        yield importlib.reload(main)


class FakeLambdaContext:
    function_name = "recipe-api-test"
    aws_request_id = "test-request"


def call(api, route, user=None, body=None, ip="203.0.113.9", raw_body=None, **path):
    """Send an API Gateway HTTP API (payload 2.0) event through the Lambda handler."""
    method, template = route.split(" ", 1)
    raw_path = template.format(**path)
    event = {
        "version": "2.0",
        "routeKey": route,
        "rawPath": raw_path,
        "rawQueryString": "",
        "headers": {"host": "api.example.com", "content-type": "application/json"},
        "requestContext": {
            "http": {"method": method, "path": raw_path, "sourceIp": ip,
                     "protocol": "HTTP/1.1", "userAgent": "pytest"},
            "stage": "$default",
            "routeKey": route,
            "requestId": "test",
        },
        "pathParameters": path,
        "isBase64Encoded": False,
    }
    if user:
        event["requestContext"]["authorizer"] = {"jwt": {"claims": {"sub": user, "email": f"{user}@example.com"}}}
    if body is not None or raw_body is not None:
        event["body"] = raw_body if raw_body is not None else json.dumps(body)
    response = api.handler(event, FakeLambdaContext())
    return response["statusCode"], json.loads(response.get("body") or "{}")

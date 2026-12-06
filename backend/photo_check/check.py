"""Screens each uploaded recipe photo, then marks its PHOTO item `ready` or `rejected`.

S3 calls this when a `photos/<userId>/<photoId>/full` object lands. The browser uploads the
thumbnail first, but the function still waits briefly for it. Both images are checked, one
standard for every photo: a moderation label from REJECT at 80% confidence or more rejects
the photo, and both objects are deleted. Everything else (alcohol, tobacco, gambling) is
allowed. A file that isn't a JPEG or WebP is rejected without being sent anywhere.

Fail closed: if anything goes wrong the handler raises, the item stays `pending`, and
Lambda's asynchronous retries run the check again. A photo is never marked `ready` unchecked.

The image-screening service is used in exactly one place, detect_labels(). Rekognition is
confirmed on the owner's AWS plan only once they sign in, so if it turns out unavailable,
swapping to the Bedrock guardrail changes only that function and its IAM statement in
infra/recipe_stack.py.
"""

import os
import re
import time
import urllib.parse
from typing import Literal

import boto3
from botocore.exceptions import ClientError

S3 = boto3.client("s3")
REKOGNITION = boto3.client("rekognition")
TABLE = boto3.resource("dynamodb").Table(os.environ.get("TABLE_NAME", ""))

REJECT = {"Explicit", "Non-Explicit Nudity of Intimate parts and Kissing", "Violence",
          "Visually Disturbing", "Hate Symbols"}
MIN_CONFIDENCE = 80
THUMB_TRIES = 5
THUMB_WAIT_SECONDS = 1

KEY_PATTERN = re.compile(r"^photos/([^/]+)/([^/]+)/full$")


def parse_key(raw_key):
    """(user id, photo id) from an S3 event key, or None for any other key.

    S3 URL-encodes keys in events ("+" for a space, %XX for other characters).
    """
    match = KEY_PATTERN.match(urllib.parse.unquote_plus(raw_key))
    return match.groups() if match else None


def is_image(data: bytes) -> bool:
    """JPEG or WebP by its first bytes; the Content-Type the browser sent isn't trusted."""
    return data[:3] == b"\xff\xd8\xff" or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")


def detect_labels(image: bytes) -> list[dict]:
    """The moderation labels for one image. The only place the screening service is called."""
    response = REKOGNITION.detect_moderation_labels(Image={"Bytes": image}, MinConfidence=MIN_CONFIDENCE)
    return response["ModerationLabels"]


def judge(full: bytes, thumb: bytes) -> Literal["ready", "rejected"]:
    if not (is_image(full) and is_image(thumb)):
        return "rejected"
    for image in (full, thumb):
        for label in detect_labels(image):
            # Checked here as well, so a replacement for detect_labels behaves the same.
            if label["Name"] in REJECT and label["Confidence"] >= MIN_CONFIDENCE:
                return "rejected"
    return "ready"


def _pause():
    time.sleep(THUMB_WAIT_SECONDS)


def _read(bucket, key):
    """The object's bytes, or None if it isn't there (yet)."""
    try:
        return S3.get_object(Bucket=bucket, Key=key)["Body"].read()
    except ClientError as error:
        if error.response["Error"]["Code"] in ("NoSuchKey", "404"):
            return None
        raise


def _wait_for_thumb(bucket, key):
    for attempt in range(THUMB_TRIES):
        data = _read(bucket, key)
        if data is not None:
            return data
        if attempt < THUMB_TRIES - 1:
            _pause()
    # Raising makes Lambda retry later; the photo stays pending meanwhile.
    raise RuntimeError(f"thumbnail {key} did not arrive")


def _set_status(user_id, photo_id, status):
    """Only a still-pending photo changes; one whose item expired is not brought back."""
    try:
        TABLE.update_item(
            Key={"pk": f"USER#{user_id}", "sk": f"PHOTO#{photo_id}"},
            UpdateExpression="SET #s = :new",
            ConditionExpression="attribute_exists(pk) AND #s = :pending",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":new": status, ":pending": "pending"})
    except ClientError as error:
        if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise


def check_photo(bucket, user_id, photo_id):
    prefix = f"photos/{user_id}/{photo_id}"
    full = _read(bucket, f"{prefix}/full")
    if full is None:
        return  # already deleted (a rejected duplicate event, or an expired upload)
    thumb = _wait_for_thumb(bucket, f"{prefix}/thumb")
    verdict = judge(full, thumb)
    # Status first: if the delete then fails, the retry finds the objects still there, skips
    # the (already changed) item, and deletes again. The other order could strand a pending item.
    _set_status(user_id, photo_id, verdict)
    if verdict == "rejected":
        S3.delete_objects(Bucket=bucket, Delete={"Objects": [{"Key": f"{prefix}/full"}, {"Key": f"{prefix}/thumb"}]})


def handler(event, context):
    # The bucket is the configured one, not whatever an event names.
    bucket = os.environ["MEDIA_BUCKET"]
    for record in event["Records"]:
        parsed = parse_key(record["s3"]["object"]["key"])
        if parsed:
            check_photo(bucket, *parsed)

"""Screens each uploaded recipe photo, then marks its PHOTO item `ready` or `rejected`.

S3 calls this when a `photos/<userId>/<photoId>/full` object lands. The browser uploads the
thumbnail first, but the function still waits briefly for it. Both images are checked, one
standard for every photo: a moderation label from REJECT at 80% confidence or more rejects
the photo, and both objects are deleted. Everything else (alcohol, tobacco, gambling) is
allowed. A file that isn't a JPEG is rejected without being sent anywhere (Rekognition reads
only JPEG and PNG, so photos are JPEG only), and so is an image Rekognition says it can't read.

An approved photo is copied, the exact bytes that were checked, to `checked/<userId>/<photoId>/`,
which no upload ticket can write, and the uploads are deleted. The API shows anyone but the
author only those copies. A ticket stays usable for a few minutes, so a later upload with the
same ticket is simply deleted: it is never checked or shown.

Fail closed: if anything else goes wrong the handler raises, the item stays `pending`, and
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
# Rekognition errors that mean "this image can't be checked", now or ever: the photo is rejected.
# Any other error (throttling, an outage) is raised, so Lambda retries.
UNREADABLE = {"InvalidImageFormatException", "InvalidParameterException", "ImageTooLargeException"}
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
    """JPEG by its first bytes; the Content-Type the browser sent isn't trusted."""
    return data[:3] == b"\xff\xd8\xff"


def detect_labels(image: bytes) -> list[dict]:
    """The moderation labels for one image. The only place the screening service is called."""
    response = REKOGNITION.detect_moderation_labels(Image={"Bytes": image}, MinConfidence=MIN_CONFIDENCE)
    return response["ModerationLabels"]


def judge(full: bytes, thumb: bytes) -> Literal["ready", "rejected"]:
    if not (is_image(full) and is_image(thumb)):
        return "rejected"
    for image in (full, thumb):
        try:
            labels = detect_labels(image)
        except ClientError as error:
            if error.response["Error"]["Code"] in UNREADABLE:
                return "rejected"
            raise
        for label in labels:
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


def _keys(prefix, user_id, photo_id):
    return [f"{prefix}/{user_id}/{photo_id}/{size}" for size in ("full", "thumb")]


def _item(user_id, photo_id):
    return TABLE.get_item(Key={"pk": f"USER#{user_id}", "sk": f"PHOTO#{photo_id}"},
                          ConsistentRead=True).get("Item")


def _set_status(user_id, photo_id, status):
    """Only a still-pending photo changes; one whose item expired is not brought back.
    Returns the updated item, or None if it was no longer pending."""
    try:
        return TABLE.update_item(
            Key={"pk": f"USER#{user_id}", "sk": f"PHOTO#{photo_id}"},
            UpdateExpression="SET #s = :new",
            ConditionExpression="attribute_exists(pk) AND #s = :pending",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":new": status, ":pending": "pending"},
            ReturnValues="ALL_NEW")["Attributes"]
    except ClientError as error:
        if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        return None


def _discard(bucket, user_id, photo_id, status):
    """Deletes the uploads, never needed once a photo is decided, and the checked copies too
    unless the photo is ready."""
    keys = _keys("photos", user_id, photo_id)
    if status != "ready":
        keys += _keys("checked", user_id, photo_id)
    S3.delete_objects(Bucket=bucket, Delete={"Objects": [{"Key": key} for key in keys]})


def check_photo(bucket, user_id, photo_id):
    item = _item(user_id, photo_id)
    if item is None or item["status"] != "pending":
        # Already decided (an upload with a reused ticket, or a repeated event), or gone:
        # nothing is sent to Rekognition, and the late upload is deleted.
        _discard(bucket, user_id, photo_id, item and item["status"])
        return
    full_key, thumb_key = _keys("photos", user_id, photo_id)
    full = _read(bucket, full_key)
    if full is None:
        return  # already deleted (a repeated event)
    thumb = _wait_for_thumb(bucket, thumb_key)
    verdict = judge(full, thumb)
    if verdict == "ready":
        # Exactly the bytes just checked, never a fresh read of the upload keys. Tagged to expire
        # like an upload until the photo is on a recipe (attaching it removes the tag).
        for key, data in zip(_keys("checked", user_id, photo_id), (full, thumb)):
            S3.put_object(Bucket=bucket, Key=key, Body=data, ContentType="image/jpeg",
                          Tagging="state=unattached")
    # Status before deleting: if a delete then fails, the retry finds the item decided and
    # deletes again. The other order could strand a pending item with no files.
    # If it's no longer pending, another run decided it meanwhile (or it's gone): read where it stands.
    final = _set_status(user_id, photo_id, verdict) or _item(user_id, photo_id)
    status = final and final["status"]
    if verdict == "ready" and status == "ready" and "recipeId" in final:
        # Saved on a recipe while being checked, so the tag just written on the copies must go
        # (the API untags only files that exist when it attaches).
        for key in _keys("checked", user_id, photo_id):
            S3.delete_object_tagging(Bucket=bucket, Key=key)
    _discard(bucket, user_id, photo_id, status)


def handler(event, context):
    # The bucket is the configured one, not whatever an event names.
    bucket = os.environ["MEDIA_BUCKET"]
    for record in event["Records"]:
        parsed = parse_key(record["s3"]["object"]["key"])
        if parsed:
            check_photo(bucket, *parsed)

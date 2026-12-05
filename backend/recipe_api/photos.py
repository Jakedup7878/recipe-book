"""Recipe photos: the S3 side (signed upload and view links) and the PHOTO items.

Browsers send photos straight to the private media bucket with a presigned POST, so the
image bytes never pass through the API. The POST policy pins the exact key, type, size
and the `state=unattached` tag, so an upload can't be anything but what the API agreed to.
main.py calls these as `photos.presign_upload(...)` (module attributes) so local
development can swap them out.
"""

import os
import time
from typing import Literal

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

MEDIA_BUCKET = os.environ.get("MEDIA_BUCKET", "")
# Virtual-hosted addressing gives https://<bucket>.s3.<region>.amazonaws.com, the exact
# host the site's content security policy allows; path-style URLs would be blocked.
S3 = boto3.client("s3", region_name=os.environ.get("AWS_DEFAULT_REGION"),
                  config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))

# An upload starts out unattached; the bucket's lifecycle rule deletes anything still
# carrying this tag after two days. Attaching the photo to a recipe swaps the tag.
UNATTACHED_TAGGING = "<Tagging><TagSet><Tag><Key>state</Key><Value>unattached</Value></Tag></TagSet></Tagging>"

FULL_MAX_BYTES = 3 * 1024 * 1024
THUMB_MAX_BYTES = 400 * 1024
UPLOAD_SECONDS = 300      # how long a signed upload stays valid
VIEW_SECONDS = 3600       # how long a signed view link stays valid
UNATTACHED_TTL_SECONDS = 2 * 24 * 3600  # the PHOTO item goes with its file


def photo_key(user_id: str, photo_id: str, size: Literal["full", "thumb"]) -> str:
    return f"photos/{user_id}/{photo_id}/{size}"


def photo_item_key(user_id, photo_id):
    return {"pk": f"USER#{user_id}", "sk": f"PHOTO#{photo_id}"}


def presign_upload(key: str, content_type: str, max_bytes: int) -> dict:
    return S3.generate_presigned_post(
        Bucket=MEDIA_BUCKET, Key=key,
        Fields={"Content-Type": content_type, "tagging": UNATTACHED_TAGGING},
        Conditions=[
            {"key": key},
            ["eq", "$Content-Type", content_type],
            ["content-length-range", 1, max_bytes],
            ["eq", "$tagging", UNATTACHED_TAGGING],
        ],
        ExpiresIn=UPLOAD_SECONDS)


def presign_download(key: str) -> str:
    return S3.generate_presigned_url(
        "get_object", Params={"Bucket": MEDIA_BUCKET, "Key": key}, ExpiresIn=VIEW_SECONDS)


def new_item(user_id, photo_id, content_type, width, height, created_at):
    return {**photo_item_key(user_id, photo_id), "photoId": photo_id, "ownerId": user_id,
            "status": "pending", "contentType": content_type, "width": width, "height": height,
            "createdAt": created_at, "expiresAt": int(time.time()) + UNATTACHED_TTL_SECONDS}


def exists(key):
    """Whether the object has arrived. Needs s3:ListBucket, else S3 says 403 for a missing key."""
    try:
        S3.head_object(Bucket=MEDIA_BUCKET, Key=key)
        return True
    except ClientError as error:
        if error.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
            return False
        raise


def view(item: dict, include_full: bool) -> dict:
    """The Photo response. Links only for a ready photo, or when the caller passes include_full
    (the uploader, who may preview their own pending upload once its thumbnail has arrived)."""
    ready = item["status"] == "ready"
    thumb_key = photo_key(item["ownerId"], item["photoId"], "thumb")
    show = ready or include_full
    return {
        "photoId": item["photoId"], "status": item["status"],
        "width": int(item["width"]), "height": int(item["height"]),
        "thumbUrl": presign_download(thumb_key) if show and (ready or exists(thumb_key)) else None,
        "fullUrl": presign_download(photo_key(item["ownerId"], item["photoId"], "full")) if ready else None,
    }

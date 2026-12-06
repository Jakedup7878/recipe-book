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
    """Where the browser uploads a photo. Only its author is ever given a link to it."""
    return f"photos/{user_id}/{photo_id}/{size}"


def checked_key(user_id: str, photo_id: str, size: Literal["full", "thumb"]) -> str:
    """Where the photo check puts the exact bytes it approved. No upload ticket can write here
    (each one pins its photos/ key), so these are the only files anyone else is shown."""
    return f"checked/{user_id}/{photo_id}/{size}"


def all_keys(user_id, photo_id):
    """Every file a photo can have: its uploads and its checked copies."""
    return [key(user_id, photo_id, size) for key in (photo_key, checked_key) for size in ("full", "thumb")]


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
    """The Photo response. A ready photo links to its checked copies, for everyone. Otherwise there
    are links only when the caller passes include_full: the uploader, who may preview their own
    pending upload once its thumbnail has arrived."""
    owner, photo_id = item["ownerId"], item["photoId"]
    thumb_url = full_url = None
    if item["status"] == "ready":
        thumb_url = presign_download(checked_key(owner, photo_id, "thumb"))
        full_url = presign_download(checked_key(owner, photo_id, "full"))
    elif include_full and item["status"] == "pending" and exists(photo_key(owner, photo_id, "thumb")):
        thumb_url = presign_download(photo_key(owner, photo_id, "thumb"))
    return {
        "photoId": photo_id, "status": item["status"],
        "width": int(item["width"]), "height": int(item["height"]),
        "thumbUrl": thumb_url, "fullUrl": full_url,
    }


class StillUploading(Exception):
    """One of the photo's files hasn't arrived in the bucket yet."""


class NotAvailable(Exception):
    """The photo is gone, or already belongs to a different recipe."""


def _missing(error):
    return error.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound")


def existing_keys(user_id, photo_id):
    """The photo's files that are in the bucket now: uploads go once the photo is checked, and
    checked copies exist only once it is approved."""
    return [key for key in all_keys(user_id, photo_id) if exists(key)]


def uploaded(user_id, photo_id):
    """Whether both of a photo's files have arrived: both uploads (before the check), or both
    checked copies (after it, the check deletes the uploads)."""
    return any(all(exists(key(user_id, photo_id, size)) for size in ("full", "thumb"))
               for key in (photo_key, checked_key))


def attach(table, user_id, photo_id, recipe_id):
    """Marks a photo as part of a recipe, so it stops expiring: sets the item's recipeId and drops
    its TTL, then removes the `unattached` tag from whichever of its files exist, uploads and
    checked copies (the bucket's lifecycle rule only deletes tagged files). Checked copies made
    after this see the recipeId and untag themselves (backend/photo_check/check.py). Safe to
    repeat for the same recipe, so a retried save just works.

    The item goes first: if it has vanished the files are still tagged and expire on their own,
    rather than being left untagged with nothing to ever delete them."""
    if not uploaded(user_id, photo_id):
        raise StillUploading()
    try:
        table.update_item(
            Key=photo_item_key(user_id, photo_id),
            UpdateExpression="SET recipeId = :r REMOVE expiresAt",
            ConditionExpression="attribute_exists(pk) AND (attribute_not_exists(recipeId) OR recipeId = :r)",
            ExpressionAttributeValues={":r": recipe_id})
    except ClientError as error:
        if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise NotAvailable()
        raise
    for key in existing_keys(user_id, photo_id):
        try:
            S3.delete_object_tagging(Bucket=MEDIA_BUCKET, Key=key)
        except ClientError as error:
            if not _missing(error):  # the check deleted the upload meanwhile
                raise


def detach(table, user_id, photo_id, recipe_id):
    """Undoes `attach` for a save that failed: the photo is unattached again, tagged and expiring
    in two days, so it can be used by a later save (or cleaned up) instead of being stuck."""
    try:
        table.update_item(
            Key=photo_item_key(user_id, photo_id),
            UpdateExpression="SET expiresAt = :e REMOVE recipeId",
            ConditionExpression="recipeId = :r",
            ExpressionAttributeValues={":r": recipe_id, ":e": int(time.time()) + UNATTACHED_TTL_SECONDS})
    except ClientError as error:
        if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return  # it isn't ours (another recipe claimed it): its files must stay untagged
        raise
    for key in existing_keys(user_id, photo_id):
        try:
            S3.put_object_tagging(Bucket=MEDIA_BUCKET, Key=key,
                                  Tagging={"TagSet": [{"Key": "state", "Value": "unattached"}]})
        except ClientError as error:
            if not _missing(error):
                raise


def delete(table, user_id, photo_id):
    """Removes a photo's files (uploads and checked copies) and its item. Deleting a file that's
    already gone is not an error in S3."""
    for key in all_keys(user_id, photo_id):
        S3.delete_object(Bucket=MEDIA_BUCKET, Key=key)
    table.delete_item(Key=photo_item_key(user_id, photo_id))


def step_list(recipe: dict) -> list[dict]:
    """A recipe's steps as `{"text", "photoId"?}` maps. Recipes saved before steps could have
    photos hold plain strings; those are read this way and only rewritten when next saved."""
    return [{"text": step} if isinstance(step, str) else dict(step) for step in recipe.get("steps", [])]


def recipe_photo_ids(recipe: dict) -> list[str]:
    """The cover first, then the steps' photos in order."""
    cover = [recipe["coverPhotoId"]] if recipe.get("coverPhotoId") else []
    return cover + [step["photoId"] for step in step_list(recipe) if step.get("photoId")]


def views_for(items, viewer_id) -> dict:
    """Photo responses by photoId for PHOTO items, as `viewer_id` may see them: only a photo's
    uploader sees it before it's ready (or after it's rejected). Whether the viewer may see the
    recipe at all is decided before this is called, so no visibility is stored per photo."""
    shown = {}
    for item in items:
        mine = item["ownerId"] == viewer_id
        if mine or item["status"] == "ready":
            shown[item["photoId"]] = view(item, include_full=mine)
    return shown

import base64
import datetime
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import devtools  # noqa: E402
from conftest import call  # noqa: E402

devtools.use_fake_aws("recipes-test")  # puts recipe_api on the path
import photos  # noqa: E402

JPEG = {"contentType": "image/jpeg", "width": 800, "height": 600}
HOST = "https://recipes-test-media.s3.us-east-2.amazonaws.com"


def test_upload_ticket_locks_key_type_size_tag_and_expiry(api):
    status, ticket = call(api, "POST /photos", "alice", {"contentType": "image/webp", "width": 1600, "height": 1200})
    assert status == 201
    for part, max_bytes in (("full", 3145728), ("thumb", 409600)):
        assert ticket[part]["url"] == HOST + "/"
        policy = json.loads(base64.b64decode(ticket[part]["fields"]["policy"]))
        conds = policy["conditions"]
        assert {"key": f"photos/alice/{ticket['photoId']}/{part}"} in conds
        assert ["eq", "$Content-Type", "image/webp"] in conds
        assert ["content-length-range", 1, max_bytes] in conds
        assert ["eq", "$tagging", photos.UNATTACHED_TAGGING] in conds
        expires = datetime.datetime.fromisoformat(policy["expiration"].replace("Z", "+00:00")).timestamp()
        assert abs(expires - (time.time() + 300)) < 10


def test_only_jpeg_and_webp_can_be_uploaded(api):
    for kind in ("image/svg+xml", "image/png", "text/html"):
        assert call(api, "POST /photos", "alice", {**JPEG, "contentType": kind})[0] == 400
    assert call(api, "POST /photos", "alice", JPEG)[0] == 201


def test_size_must_fit_the_full_image_limit(api):
    assert call(api, "POST /photos", "alice", {**JPEG, "width": 1601})[0] == 400
    assert call(api, "POST /photos", "alice", {**JPEG, "height": 0})[0] == 400
    assert call(api, "POST /photos", "alice", {**JPEG, "width": 1600, "height": 1})[0] == 201


def test_photo_status_is_the_uploaders_alone(api):
    _, ticket = call(api, "POST /photos", "alice", JPEG)
    pid = ticket["photoId"]
    status, photo = call(api, "GET /photos/{photoId}", "alice", photoId=pid)
    assert status == 200 and photo["status"] == "pending" and photo["thumbUrl"] is None
    assert call(api, "GET /photos/{photoId}", "bob", photoId=pid) == (404, {"message": "Photo not found."})
    assert call(api, "GET /photos/{photoId}", "alice", photoId="nope")[0] == 404


def test_thumb_url_appears_once_the_thumb_exists(api):
    _, ticket = call(api, "POST /photos", "alice", JPEG)
    pid = ticket["photoId"]
    photos.S3.put_object(Bucket=photos.MEDIA_BUCKET, Key=photos.photo_key("alice", pid, "thumb"), Body=b"x")
    photo = call(api, "GET /photos/{photoId}", "alice", photoId=pid)[1]
    assert photo["thumbUrl"].startswith(f"{HOST}/photos/alice/{pid}/thumb?")
    assert photo["fullUrl"] is None  # the full image waits for the check to pass


def test_uploads_are_rate_limited_per_hour(api):
    for _ in range(30):
        assert call(api, "POST /photos", "alice", JPEG)[0] == 201
    assert call(api, "POST /photos", "alice", JPEG)[0] == 429
    assert call(api, "POST /photos", "bob", JPEG)[0] == 201


def test_new_photo_expires_unless_attached(api):
    _, ticket = call(api, "POST /photos", "alice", JPEG)
    item = api.TABLE.get_item(Key=photos.photo_item_key("alice", ticket["photoId"]))["Item"]
    assert abs(int(item["expiresAt"]) - (time.time() + 172800)) <= 5
    assert item["status"] == "pending" and item["ownerId"] == "alice"

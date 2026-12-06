"""The photo check Lambda: both images are screened, then the PHOTO item becomes ready or rejected."""

import os
import sys
import urllib.parse

import boto3
import pytest
from botocore.stub import Stubber
from moto import mock_aws

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import devtools  # noqa: E402

devtools.use_fake_aws("recipes-test")  # boto3 clients are created at import
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "photo_check"))
import check  # noqa: E402

BUCKET = "recipes-test-media"
USER, PHOTO = "user-1", "photo-1"
FULL_KEY = f"photos/{USER}/{PHOTO}/full"
THUMB_KEY = f"photos/{USER}/{PHOTO}/thumb"
CHECKED_FULL = f"checked/{USER}/{PHOTO}/full"
CHECKED_THUMB = f"checked/{USER}/{PHOTO}/thumb"
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 20
WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"0" * 20
JPEG2 = b"\xff\xd8\xff\xdb" + b"1" * 20
ITEM_KEY = {"pk": f"USER#{USER}", "sk": f"PHOTO#{PHOTO}"}


def event(key=FULL_KEY):
    return {"Records": [{"s3": {"bucket": {"name": BUCKET}, "object": {"key": urllib.parse.quote_plus(key)}}}]}


@pytest.fixture
def aws(monkeypatch):
    with mock_aws():
        monkeypatch.setattr(check, "S3", boto3.client("s3"))
        monkeypatch.setattr(check, "TABLE", boto3.resource("dynamodb").Table("recipes-test"))
        devtools.create_table("recipes-test")
        devtools.create_media_bucket(BUCKET)
        monkeypatch.setattr(check, "_pause", lambda: None)
        yield


def put(key, data):
    check.S3.put_object(Bucket=BUCKET, Key=key, Body=data)


def keys():
    return [o["Key"] for o in check.S3.list_objects_v2(Bucket=BUCKET).get("Contents", [])]


def status():
    return check.TABLE.get_item(Key=ITEM_KEY)["Item"]["status"]


def body(key):
    return check.S3.get_object(Bucket=BUCKET, Key=key)["Body"].read()


def tags(key):
    return check.S3.get_object_tagging(Bucket=BUCKET, Key=key)["TagSet"]


def upload(full=JPEG, thumb=JPEG, **item):
    check.TABLE.put_item(Item={**ITEM_KEY, "photoId": PHOTO, "status": "pending", **item})
    put(FULL_KEY, full)
    if thumb is not None:
        put(THUMB_KEY, thumb)


def never_called(image):
    raise AssertionError("detect_labels must not be called")


def test_clean_photo_becomes_ready_as_checked_copies(aws, monkeypatch):
    monkeypatch.setattr(check, "detect_labels", lambda image: [])
    upload(full=JPEG, thumb=JPEG2)
    check.handler(event(), None)
    assert status() == "ready"
    # Only the copies under checked/ (which no upload ticket can write) are left, byte for byte.
    assert sorted(keys()) == [CHECKED_FULL, CHECKED_THUMB]
    assert body(CHECKED_FULL) == JPEG and body(CHECKED_THUMB) == JPEG2
    # Not yet on a recipe, so the copies expire like the upload would have.
    assert tags(CHECKED_FULL) == tags(CHECKED_THUMB) == [{"Key": "state", "Value": "unattached"}]


def test_the_copies_are_the_bytes_that_were_checked(aws, monkeypatch):
    # A reused ticket replaces the upload mid-check: the copy is still what Rekognition saw.
    seen = []

    def labels(image):
        seen.append(image)
        put(FULL_KEY, JPEG + b" swapped")
        put(THUMB_KEY, JPEG + b" swapped")
        return []
    monkeypatch.setattr(check, "detect_labels", labels)
    upload(full=JPEG, thumb=JPEG2)
    check.handler(event(), None)
    assert seen == [JPEG, JPEG2]
    assert body(CHECKED_FULL) == JPEG and body(CHECKED_THUMB) == JPEG2


def test_a_photo_attached_while_it_was_checked_gets_untagged_copies(aws, monkeypatch):
    monkeypatch.setattr(check, "detect_labels", lambda image: [])
    upload(recipeId="recipe-1")
    check.handler(event(), None)
    assert tags(CHECKED_FULL) == tags(CHECKED_THUMB) == []


def test_a_run_that_loses_to_another_keeps_an_attached_photos_copies_untagged(aws, monkeypatch):
    # Two uploads of the full image (a reused ticket) start two checks. The other one approves
    # first and the photo is saved on a recipe; this run's copies must not bring the expiry tag back.
    def labels(image):
        check.TABLE.update_item(Key=ITEM_KEY, UpdateExpression="SET #s = :s, recipeId = :r",
                                ExpressionAttributeNames={"#s": "status"},
                                ExpressionAttributeValues={":s": "ready", ":r": "recipe-1"})
        return []
    monkeypatch.setattr(check, "detect_labels", labels)
    upload()
    check.handler(event(), None)
    assert status() == "ready"
    assert sorted(keys()) == [CHECKED_FULL, CHECKED_THUMB]
    assert tags(CHECKED_FULL) == tags(CHECKED_THUMB) == []


@pytest.mark.parametrize("earlier", ["ready", "rejected"])
def test_a_late_upload_with_a_reused_ticket_is_deleted_unchecked(aws, monkeypatch, earlier):
    monkeypatch.setattr(check, "detect_labels", never_called)
    upload(full=JPEG2, thumb=JPEG2)
    check.TABLE.update_item(Key=ITEM_KEY, UpdateExpression="SET #s = :s", ExpressionAttributeNames={"#s": "status"},
                            ExpressionAttributeValues={":s": earlier})
    if earlier == "ready":
        put(CHECKED_FULL, JPEG)
        put(CHECKED_THUMB, JPEG)
    check.handler(event(), None)
    assert status() == earlier
    assert sorted(keys()) == ([CHECKED_FULL, CHECKED_THUMB] if earlier == "ready" else [])
    if earlier == "ready":
        assert body(CHECKED_FULL) == JPEG


def test_rejection_also_removes_checked_copies(aws, monkeypatch):
    monkeypatch.setattr(check, "detect_labels", lambda image: [{"Name": "Violence", "Confidence": 99}])
    upload()
    put(CHECKED_FULL, JPEG)  # e.g. left by an earlier, interrupted run
    put(CHECKED_THUMB, JPEG)
    check.handler(event(), None)
    assert status() == "rejected" and keys() == []


@pytest.mark.parametrize("bad", ["full", "thumb"])
def test_offensive_full_or_thumb_is_rejected_and_deleted(aws, monkeypatch, bad):
    bad_bytes = b"\xff\xd8\xff\xe1" + b"1" * 20
    monkeypatch.setattr(check, "detect_labels",
                        lambda image: [{"Name": "Violence", "Confidence": 95.0}] if image == bad_bytes else [])
    upload(full=bad_bytes if bad == "full" else JPEG, thumb=bad_bytes if bad == "thumb" else JPEG)
    check.handler(event(), None)
    assert status() == "rejected"
    assert keys() == []


@pytest.mark.parametrize("name", sorted(check.REJECT))
def test_every_listed_label_rejects(aws, monkeypatch, name):
    monkeypatch.setattr(check, "detect_labels", lambda image: [{"Name": name, "Confidence": 80}])
    upload()
    check.handler(event(), None)
    assert status() == "rejected"


@pytest.mark.parametrize("labels", [
    [{"Name": "Alcohol", "Confidence": 99}],
    [{"Name": "Drugs & Tobacco", "Confidence": 99}],
    [{"Name": "Gambling", "Confidence": 99}],
    [{"Name": "Violence", "Confidence": 79}],
])
def test_alcohol_and_low_confidence_are_allowed(aws, monkeypatch, labels):
    monkeypatch.setattr(check, "detect_labels", lambda image: labels)
    upload()
    check.handler(event(), None)
    assert status() == "ready"


def test_a_file_that_is_not_a_jpeg_is_rejected(aws, monkeypatch):
    monkeypatch.setattr(check, "detect_labels", never_called)
    upload(full=b"<svg xmlns='http://www.w3.org/2000/svg'></svg>")
    check.handler(event(), None)
    assert status() == "rejected"
    assert keys() == []


def test_a_webp_is_rejected_without_being_checked(aws, monkeypatch):
    # Rekognition only reads JPEG and PNG, so WebP never gets that far.
    monkeypatch.setattr(check, "detect_labels", never_called)
    upload(full=WEBP, thumb=WEBP)
    check.handler(event(), None)
    assert status() == "rejected"


def test_is_image_accepts_only_jpeg():
    assert check.is_image(JPEG) and not check.is_image(WEBP)
    assert not check.is_image(b"RIFF\x00\x00\x00\x00WAVE") and not check.is_image(b"")


def test_waits_for_the_thumb(aws, monkeypatch):
    monkeypatch.setattr(check, "detect_labels", lambda image: [])
    upload(thumb=None)
    pauses = []

    def pause():
        pauses.append(1)
        if len(pauses) == 2:
            put(THUMB_KEY, JPEG)
    monkeypatch.setattr(check, "_pause", pause)
    check.handler(event(), None)
    assert status() == "ready"
    assert len(pauses) == 2


def test_a_thumb_that_never_arrives_raises_so_lambda_retries(aws, monkeypatch):
    monkeypatch.setattr(check, "detect_labels", lambda image: [])
    upload(thumb=None)
    with pytest.raises(RuntimeError):
        check.handler(event(), None)
    assert status() == "pending"
    assert keys() == [FULL_KEY]
    assert check.THUMB_TRIES == 5 and check.THUMB_WAIT_SECONDS == 1


def test_a_failing_check_leaves_the_photo_pending(aws, monkeypatch):
    def fail(image):
        raise RuntimeError("Rekognition is down")
    monkeypatch.setattr(check, "detect_labels", fail)
    upload()
    with pytest.raises(RuntimeError):
        check.handler(event(), None)
    assert status() == "pending"
    assert sorted(keys()) == [FULL_KEY, THUMB_KEY]


def test_a_photo_with_no_item_is_not_checked_and_its_files_go(aws, monkeypatch):
    monkeypatch.setattr(check, "detect_labels", never_called)
    put(FULL_KEY, JPEG)
    put(THUMB_KEY, JPEG)
    check.handler(event(), None)
    assert check.TABLE.scan()["Items"] == []
    assert keys() == []


@pytest.mark.parametrize("code", ["InvalidImageFormatException", "InvalidParameterException",
                                  "ImageTooLargeException"])
def test_an_image_rekognition_cannot_read_is_rejected(aws, monkeypatch, code):
    client = boto3.client("rekognition", region_name="us-east-2")
    stub = Stubber(client)
    stub.add_client_error("detect_moderation_labels", service_error_code=code, http_status_code=400)
    monkeypatch.setattr(check, "REKOGNITION", client)
    upload()
    with stub:
        check.handler(event(), None)
    assert status() == "rejected" and keys() == []


@pytest.mark.parametrize("code", ["ThrottlingException", "ProvisionedThroughputExceededException",
                                  "InternalServerError", "AccessDeniedException"])
def test_other_rekognition_errors_leave_the_photo_pending_for_a_retry(aws, monkeypatch, code):
    client = boto3.client("rekognition", region_name="us-east-2")
    stub = Stubber(client)
    stub.add_client_error("detect_moderation_labels", service_error_code=code, http_status_code=500)
    monkeypatch.setattr(check, "REKOGNITION", client)
    upload()
    with stub, pytest.raises(Exception):
        check.handler(event(), None)
    assert status() == "pending" and sorted(keys()) == [FULL_KEY, THUMB_KEY]


def test_keys_of_other_shapes_are_ignored(aws, monkeypatch):
    monkeypatch.setattr(check, "detect_labels", never_called)
    for key in ("photos/u/p/thumb", "photos/u/full", "other/u/p/full", "photos/u/p/q/full"):
        check.handler(event(key), None)


def test_event_keys_are_url_decoded():
    # S3 puts a "+" for a space and %XX for other characters in event keys.
    assert check.parse_key("photos/us%3Aer/p+1/full") == ("us:er", "p 1")
    assert check.parse_key("photos/u/p/thumb") is None

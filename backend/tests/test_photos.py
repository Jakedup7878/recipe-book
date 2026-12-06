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
    status, ticket = call(api, "POST /photos", "alice", {"contentType": "image/jpeg", "width": 1600, "height": 1200})
    assert status == 201
    for part, max_bytes in (("full", 3145728), ("thumb", 409600)):
        assert ticket[part]["url"] == HOST + "/"
        policy = json.loads(base64.b64decode(ticket[part]["fields"]["policy"]))
        conds = policy["conditions"]
        assert {"key": f"photos/alice/{ticket['photoId']}/{part}"} in conds
        assert ["eq", "$Content-Type", "image/jpeg"] in conds
        assert ["content-length-range", 1, max_bytes] in conds
        assert ["eq", "$tagging", photos.UNATTACHED_TAGGING] in conds
        expires = datetime.datetime.fromisoformat(policy["expiration"].replace("Z", "+00:00")).timestamp()
        assert abs(expires - (time.time() + 300)) < 10


def test_only_jpeg_can_be_uploaded(api):
    for kind in ("image/svg+xml", "image/png", "image/webp", "text/html"):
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


# ---------- photos on recipes ----------

BASE = {"title": "Pancakes", "ingredients": ["flour"], "steps": ["mix"]}
UNUSED_MESSAGE = "A photo is still uploading. Wait for it to finish, then save."


def upload(api, user, status="ready", objects=True):
    """A photo as the upload route and the photo check leave it, with its files in the bucket
    unless `objects` is False: a ready photo's files are the checked copies (the check deletes
    the uploads), any other photo's are the uploads."""
    pid = call(api, "POST /photos", user, JPEG)[1]["photoId"]
    if objects:
        key = photos.checked_key if status == "ready" else photos.photo_key
        for size in ("full", "thumb"):
            photos.S3.put_object(Bucket=photos.MEDIA_BUCKET, Key=key(user, pid, size), Body=b"x",
                                 Tagging="state=unattached")
    set_status(api, user, pid, status)
    return pid


def set_status(api, user, pid, status):
    api.TABLE.update_item(Key=photos.photo_item_key(user, pid), UpdateExpression="SET #s = :s",
                          ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues={":s": status})


def ready_photo(api, user):
    return upload(api, user, "ready")


def save(api, user, **fields):
    return call(api, "POST /recipes", user, {**BASE, **fields})


def keys_in_bucket():
    listing = photos.S3.list_objects_v2(Bucket=photos.MEDIA_BUCKET)
    return {entry["Key"] for entry in listing.get("Contents", [])}


def photo_item(api, user, pid):
    return api.TABLE.get_item(Key=photos.photo_item_key(user, pid)).get("Item")


def test_steps_carry_their_photos_through_reordering(api):
    p1 = ready_photo(api, "alice")
    status, recipe = save(api, "alice", steps=[{"text": "A", "photoId": p1}, "B"])
    assert status == 201
    assert [(s["text"], s["photo"] and s["photo"]["photoId"]) for s in recipe["steps"]] == [("A", p1), ("B", None)]
    status, edited = call(api, "PUT /recipes/{id}", "alice",
                          {**BASE, "steps": ["B", {"text": "A", "photoId": p1}]}, id=recipe["recipeId"])
    assert status == 200
    assert [(s["text"], s["photo"] and s["photo"]["photoId"]) for s in edited["steps"]] == [("B", None), ("A", p1)]


def test_cover_is_returned_with_its_urls_and_can_be_removed(api):
    p = ready_photo(api, "alice")
    recipe = save(api, "alice", coverPhotoId=p)[1]
    assert recipe["cover"]["photoId"] == p
    assert recipe["cover"]["thumbUrl"].startswith(f"{HOST}/checked/alice/{p}/thumb?")
    assert recipe["cover"]["fullUrl"].startswith(f"{HOST}/checked/alice/{p}/full?")
    edited = call(api, "PUT /recipes/{id}", "alice", {**BASE, "coverPhotoId": None}, id=recipe["recipeId"])[1]
    assert edited["cover"] is None
    assert "coverPhotoId" not in api.TABLE.get_item(Key={"pk": f"RECIPE#{recipe['recipeId']}", "sk": "META"})["Item"]
    assert photo_item(api, "alice", p) is None


def test_an_edit_that_leaves_out_the_cover_keeps_it(api):
    # A tab opened before photos existed sends no coverPhotoId; that must not delete the cover.
    p = ready_photo(api, "alice")
    rid = save(api, "alice", coverPhotoId=p)[1]["recipeId"]
    status, edited = call(api, "PUT /recipes/{id}", "alice", {**BASE, "title": "Better pancakes"}, id=rid)
    assert status == 200 and edited["cover"]["photoId"] == p
    assert photo_item(api, "alice", p)["recipeId"] == rid
    assert len(keys_in_bucket()) == 2
    # Keeping the cover still counts it: it can't also go on a step.
    assert call(api, "PUT /recipes/{id}", "alice", {**BASE, "steps": [{"text": "a", "photoId": p}]},
                id=rid)[0] == 400


def test_old_string_steps_still_read_and_upgrade_on_save(api):
    key = {"pk": "RECIPE#old", "sk": "META"}
    api.TABLE.put_item(Item={**key, "recipeId": "old", "title": "Old", "description": "",
                             "ingredients": ["egg"], "steps": ["mix", "fry"], "visibility": "public",
                             "authorId": "alice", "authorName": "alice", "createdAt": "2020-01-01T00:00:00Z",
                             "updatedAt": "2020-01-01T00:00:00Z", "gsi1pk": "PUBLIC", "gsi1sk": "2020#old"})
    steps = call(api, "GET /public/recipes/{id}", id="old")[1]["steps"]
    assert steps == [{"text": "mix", "photo": None}, {"text": "fry", "photo": None}]
    assert api.TABLE.get_item(Key=key)["Item"]["steps"] == ["mix", "fry"]
    call(api, "PUT /recipes/{id}", "alice", {**BASE, "title": "Old", "steps": ["mix", "fry"]}, id="old")
    assert api.TABLE.get_item(Key=key)["Item"]["steps"] == [{"text": "mix"}, {"text": "fry"}]


def test_photo_urls_follow_the_recipes_visibility(api):
    family = call(api, "POST /families", "alice", {"name": "Washingtons"})[1]
    call(api, "POST /families/join", "bob", {"inviteCode": family["inviteCode"]})
    step_photo = ready_photo(api, "alice")
    recipe = save(api, "alice", visibility="family", coverPhotoId=ready_photo(api, "alice"),
                  steps=[{"text": "A", "photoId": step_photo}])[1]
    rid = recipe["recipeId"]
    member = call(api, "GET /recipes/{id}", "bob", id=rid)[1]
    assert member["cover"]["fullUrl"] and member["steps"][0]["photo"]["fullUrl"]
    assert call(api, "GET /recipes/{id}", "carol", id=rid)[0] == 404
    assert call(api, "GET /public/recipes/{id}", id=rid)[0] == 404
    assert call(api, "PUT /recipes/{id}/sharing", "alice", {"visibility": "public"}, id=rid)[0] == 200
    shown = call(api, "GET /public/recipes/{id}", id=rid)[1]
    assert shown["cover"]["fullUrl"] and shown["steps"][0]["photo"]["fullUrl"]
    # Sharing keeps the photos, and the link-holder sees them again only through the new visibility.
    assert call(api, "PUT /recipes/{id}/sharing", "alice", {"visibility": "family"}, id=rid)[0] == 200
    assert call(api, "GET /public/recipes/{id}", id=rid)[0] == 404
    assert call(api, "GET /recipes/{id}", "carol", id=rid)[0] == 404
    assert call(api, "GET /recipes/{id}", "alice", id=rid)[1]["steps"][0]["photo"]["photoId"] == step_photo


def test_others_never_see_pending_or_rejected_photos(api):
    family = call(api, "POST /families", "alice", {"name": "Washingtons"})[1]
    call(api, "POST /families/join", "bob", {"inviteCode": family["inviteCode"]})
    pending = upload(api, "alice", "pending")
    recipe = save(api, "alice", visibility="family", coverPhotoId=pending)[1]
    rid = recipe["recipeId"]
    assert recipe["cover"]["status"] == "pending"  # the author sees every status
    assert call(api, "GET /recipes/{id}", "bob", id=rid)[1]["cover"] is None
    # A photo rejected after it was attached stays attached, but only its author learns of it.
    set_status(api, "alice", pending, "rejected")
    assert call(api, "GET /recipes/{id}", "bob", id=rid)[1]["cover"] is None
    assert call(api, "GET /recipes/{id}", "alice", id=rid)[1]["cover"]["status"] == "rejected"


def test_a_photo_must_be_yours_unused_and_not_rejected(api):
    assert save(api, "alice", coverPhotoId=ready_photo(api, "bob"))[0] == 400
    assert save(api, "alice", coverPhotoId="nothing")[0] == 400
    assert save(api, "alice", coverPhotoId=upload(api, "alice", "rejected"))[0] == 400
    used = ready_photo(api, "alice")
    assert save(api, "alice", coverPhotoId=used)[0] == 201
    assert save(api, "alice", title="Waffles", coverPhotoId=used)[0] == 400
    twice = ready_photo(api, "alice")
    assert save(api, "alice", title="Crepes", coverPhotoId=twice, steps=[{"text": "mix", "photoId": twice}])[0] == 400
    assert save(api, "alice", title="Toast",
                steps=[{"text": "a", "photoId": twice}, {"text": "b", "photoId": twice}])[0] == 400


def test_saving_while_a_photo_is_uploading_is_refused(api):
    p = upload(api, "alice", "pending", objects=False)
    assert save(api, "alice", coverPhotoId=p) == (409, {"message": UNUSED_MESSAGE})
    assert "recipeId" not in photo_item(api, "alice", p)


def test_a_step_with_a_photo_needs_text(api):
    p = ready_photo(api, "alice")
    status, error = save(api, "alice", steps=[{"text": "", "photoId": p}])
    assert (status, error) == (400, {"message": "A step with a photo needs some text."})
    # Blank text with no photo is still just dropped.
    assert save(api, "alice", steps=["", "mix"])[1]["steps"] == [{"text": "mix", "photo": None}]


def test_at_most_twelve_step_photos(api):
    ids = [ready_photo(api, "alice") for _ in range(13)]

    def steps(n):
        return [{"text": f"step {i}", "photoId": p} for i, p in enumerate(ids[:n])]

    assert save(api, "alice", steps=steps(13))[0] == 400
    # The cover is on top of the twelve.
    assert save(api, "alice", steps=steps(12), coverPhotoId=ready_photo(api, "alice"))[0] == 201


def test_removed_photos_and_deleted_recipes_delete_their_files(api):
    p1, p2, cover = (ready_photo(api, "alice") for _ in range(3))
    recipe = save(api, "alice", coverPhotoId=cover,
                  steps=[{"text": "a", "photoId": p1}, {"text": "b", "photoId": p2}])[1]
    rid = recipe["recipeId"]
    assert len(keys_in_bucket()) == 6
    call(api, "PUT /recipes/{id}", "alice",
         {**BASE, "coverPhotoId": cover, "steps": ["a", {"text": "b", "photoId": p2}]}, id=rid)
    assert not keys_in_bucket() & {photos.checked_key("alice", p1, s) for s in ("full", "thumb")}
    assert photo_item(api, "alice", p1) is None
    assert len(keys_in_bucket()) == 4
    assert call(api, "DELETE /recipes/{id}", "alice", id=rid)[0] == 204
    assert keys_in_bucket() == set()
    assert photo_item(api, "alice", p2) is None and photo_item(api, "alice", cover) is None


def test_attaching_removes_the_unattached_tag_and_expiry(api):
    p = ready_photo(api, "alice")
    full = photos.checked_key("alice", p, "full")
    assert photos.S3.get_object_tagging(Bucket=photos.MEDIA_BUCKET, Key=full)["TagSet"] != []
    rid = save(api, "alice", coverPhotoId=p)[1]["recipeId"]
    for size in ("full", "thumb"):
        tags = photos.S3.get_object_tagging(Bucket=photos.MEDIA_BUCKET, Key=photos.checked_key("alice", p, size))
        assert tags["TagSet"] == []
    item = photo_item(api, "alice", p)
    assert "expiresAt" not in item and item["recipeId"] == rid


def test_feeds_show_only_the_cover_thumb(api):
    save(api, "alice", coverPhotoId=ready_photo(api, "alice"),
         steps=[{"text": "a", "photoId": ready_photo(api, "alice")}])
    cards = [call(api, "GET /recipes", "alice")[1]["public"][0],
             call(api, "GET /me/recipes", "alice")[1]["recipes"][0],
             call(api, "GET /public/recipes")[1]["recipes"][0]]
    for card in cards:
        assert card["cover"]["thumbUrl"] and card["cover"]["fullUrl"] is None
        assert card["steps"][0]["photo"] is None
        assert card["cover"]["thumbUrl"].startswith(f"{HOST}/checked/alice/")


def test_an_upload_after_the_check_is_never_shown(api):
    # A reused upload ticket can put a new thumb (no check runs for a thumb) or full image under
    # photos/ after the photo is ready. Every link, the author's included, is to the checked copy.
    p = ready_photo(api, "alice")
    rid = save(api, "alice", coverPhotoId=p, steps=[{"text": "a", "photoId": ready_photo(api, "alice")}])[1]["recipeId"]
    for size in ("full", "thumb"):
        photos.S3.put_object(Bucket=photos.MEDIA_BUCKET, Key=photos.photo_key("alice", p, size), Body=b"swapped",
                             Tagging="state=unattached")
    urls = []
    for profile in ("alice", "bob"):
        recipe = call(api, "GET /recipes/{id}", profile, id=rid)[1]
        urls += [recipe["cover"]["thumbUrl"], recipe["cover"]["fullUrl"], recipe["steps"][0]["photo"]["thumbUrl"]]
        urls.append(call(api, "GET /recipes", profile)[1]["public"][0]["cover"]["thumbUrl"])
    recipe = call(api, "GET /public/recipes/{id}", id=rid)[1]
    urls += [recipe["cover"]["thumbUrl"], recipe["cover"]["fullUrl"],
             call(api, "GET /public/recipes")[1]["recipes"][0]["cover"]["thumbUrl"],
             call(api, "GET /photos/{photoId}", "alice", photoId=p)[1]["thumbUrl"]]
    assert all(url.startswith(f"{HOST}/checked/alice/") for url in urls), urls


def test_a_pending_photo_on_a_recipe_is_shown_to_its_author_only(api):
    family = call(api, "POST /families", "alice", {"name": "Washingtons"})[1]
    call(api, "POST /families/join", "bob", {"inviteCode": family["inviteCode"]})
    p = upload(api, "alice", "pending")
    rid = save(api, "alice", visibility="family", coverPhotoId=p)[1]["recipeId"]
    # Attaching untags the uploads, so they don't expire while the check is still to come.
    assert [photos.S3.get_object_tagging(Bucket=photos.MEDIA_BUCKET, Key=photos.photo_key("alice", p, size))["TagSet"]
            for size in ("full", "thumb")] == [[], []]
    mine = call(api, "GET /recipes/{id}", "alice", id=rid)[1]["cover"]
    assert mine["thumbUrl"].startswith(f"{HOST}/photos/alice/{p}/thumb?") and mine["fullUrl"] is None
    assert call(api, "GET /recipes/{id}", "bob", id=rid)[1]["cover"] is None


def test_deleting_a_photo_removes_uploads_and_checked_copies(api):
    p = upload(api, "alice", "pending")
    rid = save(api, "alice", coverPhotoId=p)[1]["recipeId"]
    for size in ("full", "thumb"):
        photos.S3.put_object(Bucket=photos.MEDIA_BUCKET, Key=photos.checked_key("alice", p, size), Body=b"x")
    assert len(keys_in_bucket()) == 4
    assert call(api, "DELETE /recipes/{id}", "alice", id=rid)[0] == 204
    assert keys_in_bucket() == set() and photo_item(api, "alice", p) is None


def test_a_connection_error_deleting_photos_does_not_fail_the_delete(api, monkeypatch):
    from botocore.exceptions import EndpointConnectionError
    rid = save(api, "alice", coverPhotoId=ready_photo(api, "alice"))[1]["recipeId"]

    def unreachable(*args):
        raise EndpointConnectionError(endpoint_url="https://s3.example")
    monkeypatch.setattr(photos, "delete", unreachable)
    assert call(api, "DELETE /recipes/{id}", "alice", id=rid)[0] == 204


def test_moderation_reads_step_text(api):
    p = ready_photo(api, "alice")
    status, error = save(api, "alice", steps=[{"text": "testswear", "photoId": p}])
    assert status == 400 and "profanity" in error["message"]
    assert "recipeId" not in photo_item(api, "alice", p)  # the refused save attached nothing


def tags_of(pid, user="alice", size="full"):
    key = photos.checked_key(user, pid, size)
    return photos.S3.get_object_tagging(Bucket=photos.MEDIA_BUCKET, Key=key)["TagSet"]


def test_a_refused_save_leaves_no_photo_stuck_to_it(api):
    first = ready_photo(api, "alice")
    second = upload(api, "alice", "pending", objects=False)
    assert save(api, "alice", steps=[{"text": "a", "photoId": first}, {"text": "b", "photoId": second}])[0] == 409
    # Nothing was attached, so the first photo is as it was.
    assert "recipeId" not in photo_item(api, "alice", first) and tags_of(first) != []
    for size in ("full", "thumb"):
        photos.S3.put_object(Bucket=photos.MEDIA_BUCKET, Key=photos.photo_key("alice", second, size), Body=b"x",
                             Tagging="state=unattached")
    status, recipe = save(api, "alice", steps=[{"text": "a", "photoId": first}, {"text": "b", "photoId": second}])
    assert status == 201 and [s["photo"]["photoId"] for s in recipe["steps"]] == [first, second]


def test_a_failed_write_puts_attached_photos_back(api, monkeypatch):
    p = ready_photo(api, "alice")

    def fail(*args, **kwargs):
        raise api.ApiError(409, "This recipe changed while you were saving it. Try again.")

    monkeypatch.setattr(api, "save_recipe", fail)
    assert save(api, "alice", coverPhotoId=p)[0] == 409
    monkeypatch.undo()
    item = photo_item(api, "alice", p)
    assert "recipeId" not in item and abs(int(item["expiresAt"]) - (time.time() + 172800)) <= 5
    assert tags_of(p) != [] and tags_of(p, size="thumb") != []
    assert save(api, "alice", coverPhotoId=p)[0] == 201  # a retry (new recipe ID) can use it


def test_a_photo_item_that_vanished_leaves_its_files_tagged(api):
    p = ready_photo(api, "alice")
    api.TABLE.delete_item(Key=photos.photo_item_key("alice", p))
    try:
        photos.attach(api.TABLE, "alice", p, "r1")
        raise AssertionError("expected NotAvailable")
    except photos.NotAvailable:
        pass
    assert tags_of(p) != [] and tags_of(p, size="thumb") != []


def test_a_photo_past_its_expiry_is_refused_with_a_clear_message(api):
    p = ready_photo(api, "alice")
    api.TABLE.update_item(Key=photos.photo_item_key("alice", p), UpdateExpression="SET expiresAt = :e",
                          ExpressionAttributeValues={":e": int(time.time()) - 10})
    status, error = save(api, "alice", coverPhotoId=p)
    assert status == 400 and "expired" in error["message"] and "Add it again" in error["message"]


def test_rollback_leaves_a_photo_another_recipe_claimed_alone(api, monkeypatch):
    first = ready_photo(api, "alice")
    claimed = ready_photo(api, "alice")
    real_attach = photos.attach

    def attach(table, user_id, photo_id, recipe_id):
        if photo_id != claimed:
            return real_attach(table, user_id, photo_id, recipe_id)
        # Another recipe wins the photo between the check and this attach.
        table.update_item(Key=photos.photo_item_key(user_id, photo_id),
                          UpdateExpression="SET recipeId = :o REMOVE expiresAt", ExpressionAttributeValues={":o": "other"})
        for size in ("full", "thumb"):
            photos.S3.delete_object_tagging(Bucket=photos.MEDIA_BUCKET, Key=photos.checked_key(user_id, photo_id, size))
        raise photos.NotAvailable()

    monkeypatch.setattr(photos, "attach", attach)
    status, _ = save(api, "alice", steps=[{"text": "a", "photoId": first}, {"text": "b", "photoId": claimed}])
    monkeypatch.undo()
    assert status == 400
    # The photo we had attached is free again; the other recipe's photo is untouched.
    item = photo_item(api, "alice", first)
    assert "recipeId" not in item and "expiresAt" in item and tags_of(first) != []
    assert photo_item(api, "alice", claimed)["recipeId"] == "other"
    assert tags_of(claimed) == [] and tags_of(claimed, size="thumb") == []


def test_a_saved_submission_keeps_its_photos_when_this_copy_fails(api, monkeypatch):
    p = ready_photo(api, "alice")
    real_save = api.save_recipe

    def save_then_fail(item, previous_families, condition):
        real_save(item, previous_families, condition)  # the "other copy" got its write in
        raise RuntimeError("connection dropped")

    monkeypatch.setattr(api, "save_recipe", save_then_fail)
    try:
        call(api, "POST /recipes", "alice", {**BASE, "coverPhotoId": p, "submissionId": "submission-0001"})
    except ValueError:
        pass  # the server error has no JSON body for the test helper to read
    monkeypatch.undo()
    item = photo_item(api, "alice", p)
    assert "recipeId" in item and "expiresAt" not in item
    assert tags_of(p) == [] and tags_of(p, size="thumb") == []

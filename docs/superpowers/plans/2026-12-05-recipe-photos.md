# Recipe Photos Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Authors can add a cover photo of the finished dish and one photo per step, edited in a new one-box-per-step form, with every photo checked by Rekognition before anyone else sees it.

**Architecture:** The browser resizes and re-encodes each photo (stripping EXIF/GPS), asks the API for presigned POSTs and uploads straight to a new private, retained S3 media bucket. An S3 "object created" event runs a new photo-check Lambda (Rekognition `DetectModerationLabels`) that marks the photo's DynamoDB item `ready` or `rejected`. Recipes reference photos by ID from their steps and cover; the API returns short-lived presigned GET URLs only to viewers who can see the recipe.

**Tech Stack:** Python 3.13, FastAPI + pydantic, boto3 (S3, Rekognition, DynamoDB), moto, AWS CDK (Python), vanilla JS, `node --test`.

**Spec:** [docs/superpowers/specs/2026-12-05-recipe-photos-design.md](../specs/2026-12-05-recipe-photos-design.md), plus [the announcement and tour](../specs/2026-12-05-photos-announcement-and-tour-design.md) (Tasks 10-12), which ship in the same release.

## Global Constraints

- Regional resources in **us-east-2** only. No Lambda@Edge.
- Allowed upload types: `image/jpeg` only (never SVG) (changed while building: Rekognition only reads JPEG and PNG). Full ≤ 3 MB (3,145,728 bytes), thumb ≤ 400 KB (409,600 bytes). Full image ≤ 1600 px on the long side, thumb ≤ 400 px.
- Presigned POST expiry: 5 minutes (300 s). Presigned GET expiry: 1 hour (3600 s).
- One cover photo, at most one photo per step, at most 12 step photos (13 per recipe). A photo is attached to at most one recipe.
- Unattached uploads: S3 tag `state=unattached`; lifecycle expiry 2 days; PHOTO item TTL (`expiresAt`) 2 days.
- `upload` rate-limit bucket: 30 per 3600 s per account.
- Rekognition: reject at confidence ≥ 80 when a returned label's `Name` is one of `Explicit`, `Non-Explicit Nudity of Intimate parts and Kissing`, `Violence`, `Visually Disturbing`, `Hate Symbols`. Everything else, including `Alcohol`, `Drugs & Tobacco` and `Gambling`, is allowed. Both the full image and the thumb are checked. One standard for every photo, whatever the recipe's visibility.
- If the check errors, the photo stays `pending` (fail closed).
- Media bucket: block all public access, S3-managed encryption, SSL only, `RemovalPolicy.RETAIN`, no auto-delete. CORS `GET`/`POST` from `https://<site host>` only.
- Copy, verbatim: "Checking…", "This photo isn't allowed", "This photo format isn't supported. Try a JPEG.", "Still checking. You can save; it'll appear when it's ready.", "A photo is still uploading. Wait for it to finish, then save."
- Alt text: cover = recipe title; step photo = `Step N: ` + the step's first 100 characters.
- Old recipes (steps as strings) are read as `[{text}]` without writing; they're written in the new form on their next save.
- The owner reviews a `cdk diff` before every deploy. Nothing in this plan deploys or pushes.

## Review Focus

1. **Save during an upload.** A save that references a photo whose files aren't in S3 yet must get 409 "A photo is still uploading…", not attach a photo the lifecycle rule will later delete. (Test in Task 3.)
2. **A step with a photo but blank text.** Blank steps are dropped today; dropping one with a photo would silently delete the photo. Must be a 400 "A step with a photo needs some text." (Test in Task 3.)
3. **Publishing / un-sharing after photos were attached.** Photo URLs must follow the recipe's visibility at read time, so a recipe moved from public to family-only stops giving its photos to anonymous readers. (Test in Task 3.)
4. **Presigned URL host must match the CSP.** URLs must use the regional virtual-hosted host `https://<bucket>.s3.us-east-2.amazonaws.com`, which is what the CSP allows; a global `s3.amazonaws.com` URL would be blocked in the browser. (Tests in Tasks 2 and 1.)
5. **The thumb arrives after the full image.** S3 doesn't order the two uploads' events; the photo check must wait for the thumb rather than mark a photo ready with an unchecked thumb. (Test in Task 4.)

---

### Task 0: Confirm Rekognition is available (owner + Claude, no code)

- [ ] **Step 1:** The owner runs `aws login --profile recipe-book` (the CLI sign-in had expired on 2026-12-05).
- [ ] **Step 2:** Run `aws rekognition detect-moderation-labels --profile recipe-book --region us-east-2 --image-bytes fileb://frontend/icon-192.png`.
  Expected: JSON with `"ModerationLabels": []`. If it's refused (AccessDenied or the service isn't enabled), stop and tell the owner: per the spec, Task 4's `detect_labels()` then calls the Bedrock guardrail (with image filtering turned on) instead, and the plan is updated before going on.

### Task 1: Media bucket and site security policy (infrastructure)

**Files:**
- Modify: `infra/recipe_stack.py` (new bucket after the site bucket; CSP at lines ~205-207; API Lambda env and permissions at ~345-355)
- Test: `infra/tests/test_recipe_stack.py`

**Interfaces:**
- Produces: API Lambda env var `MEDIA_BUCKET` (bucket name). Construct id `MediaBucket`. Later tasks (4) attach the event notification to this bucket object: keep it as `media_bucket` in the stack's constructor scope.

- [ ] **Step 1: Write the failing tests**

```python
def media_bucket():
    buckets = template().find_resources("AWS::S3::Bucket")
    (bucket,) = [b for k, b in buckets.items() if k.startswith("MediaBucket")]
    return bucket

def test_media_bucket_is_private_retained_and_ssl_only():
    bucket = media_bucket()
    assert bucket["DeletionPolicy"] == "Retain" and bucket["UpdateReplacePolicy"] == "Retain"
    block = bucket["Properties"]["PublicAccessBlockConfiguration"]
    assert all(block[k] for k in ("BlockPublicAcls", "BlockPublicPolicy", "IgnorePublicAcls", "RestrictPublicBuckets"))
    # enforce_ssl adds a Deny on aws:SecureTransport=false to the bucket policy
    # (assert on the AWS::S3::BucketPolicy that references MediaBucket)

def test_media_bucket_expires_unattached_uploads_after_two_days():
    (rule,) = media_bucket()["Properties"]["LifecycleConfiguration"]["Rules"]
    assert rule["ExpirationInDays"] == 2
    assert rule["TagFilters"] == [{"Key": "state", "Value": "unattached"}]

def test_media_bucket_cors_allows_only_the_site():
    (cors,) = template(DOMAIN)... media bucket ["Properties"]["CorsConfiguration"]["CorsRules"]
    assert cors["AllowedOrigins"] == ["https://example.com"]
    assert sorted(cors["AllowedMethods"]) == ["GET", "POST"]

def test_csp_allows_photos_from_the_media_bucket():
    # Serialize the ResponseHeadersPolicy's ContentSecurityPolicy (an Fn::Join) and assert both
    # img-src and connect-src reference MediaBucket's RegionalDomainName.
```

- [ ] **Step 2: Run them to make sure they fail**
  Run: `infra\.venv\Scripts\python.exe -m pytest infra/tests/test_recipe_stack.py -q`. Expected: the four new tests FAIL (no MediaBucket).
- [ ] **Step 3: Implement.** In `RecipeBookStack.__init__`: `media_bucket = s3.Bucket(self, "MediaBucket", ...)` with the Global Constraints' settings, `lifecycle_rules=[s3.LifecycleRule(expiration=Duration.days(2), tag_filters={"state": "unattached"})]`, `cors=[s3.CorsRule(allowed_methods=[GET, POST], allowed_origins=[f"https://{site_host}"], allowed_headers=["*"], max_age=3600)]`. The bucket must be created before the CSP string; the CSP gets `https://{media_bucket.bucket_regional_domain_name}` added to `img-src` and `connect-src`. API Lambda: env `MEDIA_BUCKET`, and one `iam.PolicyStatement` with `s3:PutObject`, `s3:PutObjectTagging`, `s3:GetObject`, `s3:DeleteObject`, `s3:DeleteObjectTagging` on `media_bucket.arn_for_objects("photos/*")`. If `site_host` isn't defined before the bucket, move the bucket below it.
- [ ] **Step 4: Run the infra tests.** Same command; expected: all PASS.
- [ ] **Step 5: Commit.** `git add infra/` then `git commit -m "Add the private media bucket for recipe photos"`.

### Task 2: Upload a photo: `POST /photos` and `GET /photos/{photoId}`

**Files:**
- Create: `backend/recipe_api/photos.py`: S3 access and PHOTO items, kept out of `main.py`, which is already 1,140 lines.
- Modify: `backend/recipe_api/main.py` (models, two routes, a `Uploader` dependency), `backend/recipe_api/ratelimit.py` (`"upload": (30, 3600)`), `infra/recipe_stack.py` (`ROUTES`), `backend/devtools.py`, `backend/requirements-dev.txt` (`moto[dynamodb,s3]==5.1.14`)
- Test: `backend/tests/test_photos.py` (new; reuses the `call()` helper. Move `api`, `call` and `FakeLambdaContext` into `backend/tests/conftest.py` so both files share them.)

**Interfaces:**
- Produces in `photos.py`:
  - `MEDIA_BUCKET: str` (from env), `S3` client created with `Config(signature_version="s3v4", s3={"addressing_style": "virtual"})` and `region_name` from `AWS_DEFAULT_REGION`.
  - `photo_key(user_id: str, photo_id: str, size: Literal["full","thumb"]) -> str` → `photos/<user_id>/<photo_id>/<size>`
  - `presign_upload(key: str, content_type: str, max_bytes: int) -> dict` → `{"url", "fields"}` (generate_presigned_post: conditions on the exact key, `["eq","$Content-Type",type]`, `["content-length-range",1,max_bytes]`, `["eq","$tagging",UNATTACHED_TAGGING]`, ExpiresIn=300)
  - `presign_download(key: str) -> str` (ExpiresIn=3600)
  - `UNATTACHED_TAGGING = "<Tagging><TagSet><Tag><Key>state</Key><Value>unattached</Value></Tag></TagSet></Tagging>"`
  - `photo_item_key(user_id, photo_id) -> {"pk": f"USER#{user_id}", "sk": f"PHOTO#{photo_id}"}`
  - `view(item: dict, include_full: bool) -> dict`: the `Photo` response shape below; URLs only when `status == "ready"`, or when the viewer is the uploader (the caller decides by what it passes)
- Produces in `main.py`: models `PhotoUpload(contentType: Literal["image/jpeg","image/webp"], width: int 1..1600, height: int 1..1600)`, `Photo(photoId, status: Literal["pending","ready","rejected"], width, height, thumbUrl: str|None, fullUrl: str|None)`, `PhotoUploadTicket(photoId, full: {url, fields}, thumb: {url, fields})`. `Uploader = Annotated[dict, Depends(signed_in("upload"))]`.
- PHOTO item: `pk, sk, photoId, ownerId, status="pending", contentType, width, height, createdAt, expiresAt = now + 2 days (epoch seconds)`; `recipeId` added on attach (Task 3).
- `devtools.use_fake_aws()` also sets `MEDIA_BUCKET="recipes-test-media"`; new `devtools.create_media_bucket(name)` (inside moto, `LocationConstraint=us-east-2`). The `api` fixture calls it.

- [ ] **Step 1: Write the failing tests** in `backend/tests/test_photos.py`:

```python
def test_upload_ticket_locks_key_type_size_tag_and_expiry(api):
    status, ticket = call(api, "POST /photos", "alice", {"contentType": "image/webp", "width": 1600, "height": 1200})
    assert status == 201
    policy = json.loads(base64.b64decode(ticket["full"]["fields"]["policy"]))
    conds = policy["conditions"]
    assert {"key": f"photos/alice/{ticket['photoId']}/full"} in conds
    assert ["eq", "$Content-Type", "image/webp"] in conds
    assert ["content-length-range", 1, 3145728] in conds
    assert ["eq", "$tagging", photos.UNATTACHED_TAGGING] in conds
    # expiration ≈ now + 300 s; thumb has max 409600
    assert ticket["full"]["url"] == "https://recipes-test-media.s3.us-east-2.amazonaws.com/"

def test_only_jpeg_and_webp_can_be_uploaded(api):   # image/svg+xml, image/png, text/html → 400
def test_size_must_fit_the_full_image_limit(api):    # width 1601 → 400, 0 → 400
def test_photo_status_is_the_uploaders_alone(api):   # alice gets {"status":"pending","thumbUrl":None}; bob → 404
def test_uploads_are_rate_limited_per_hour(api):     # 31st POST /photos in an hour → 429
def test_new_photo_expires_unless_attached(api):     # item expiresAt within [now+172800-5, now+172800+5]
```

- [ ] **Step 2: Run** `infra\.venv\Scripts\python.exe -m pytest backend/tests/test_photos.py -q` → FAIL (routes don't exist).
- [ ] **Step 3: Implement** `photos.py` per Interfaces, then in `main.py` `@app.post("/photos", response_model=PhotoUploadTicket, status_code=201, tags=["photos"])` (Uploader) and `@app.get("/photos/{photoId}", response_model=Photo, tags=["photos"])` (Reader; 404 "Photo not found." unless it's the caller's). `GET` returns `thumbUrl` only once the thumb object exists (`head_object`) or status is ready. Add both to `ROUTES` as signed-in. Update the module docstring's table with the PHOTO row.
- [ ] **Step 4: Run** `infra\.venv\Scripts\python.exe -m pytest backend/tests -q` → all PASS (including `test_routes.py` and `test_frontend.py`).
- [ ] **Step 5: Commit** `git commit -m "Issue presigned photo uploads to signed-in authors"`.

### Task 3: Steps with photos, the cover, and photo URLs on recipes

**Files:**
- Modify: `backend/recipe_api/main.py` (`RecipeIn`, `Recipe`, `recipe_texts`, `content_key`, `require_complete`, `create_recipe`, `update_recipe`, `delete_recipe`, `present`, and every caller of `present`), `backend/recipe_api/photos.py`
- Test: `backend/tests/test_photos.py`; update the existing `test_handler.py` tests that assert `steps == ["mix", "fry"]` to the new shape.

**Interfaces:**
- Consumes: Task 2's `photos.*` and the PHOTO item.
- Produces:
  - Request: `RecipeIn.steps: list[StepIn | text(2000)]` (≤ 100), where `StepIn(text: text(2000, required=False), photoId: str | None = None)`; strings become `{"text": s}`. `RecipeIn.coverPhotoId: str | None = None`.
  - Stored: `steps: [{"text": str, "photoId"?: str}]`, `coverPhotoId?`.
  - Response: `Recipe.steps: list[Step]`, `Step(text: str, photo: Photo | None)`; `Recipe.cover: Photo | None`.
  - `step_list(recipe: dict) -> list[dict]`: reads either stored form.
  - `recipe_photo_ids(recipe: dict) -> list[str]`: cover first, then steps in order.
  - `attach_photos(item: dict, previous: dict | None, profile: dict) -> None`: validates and attaches new IDs, detaches/deletes dropped ones.
  - `photos.attach(user_id, photo_id, recipe_id)`: `delete_object_tagging` on both objects (NoSuchKey → `ApiError(409, "A photo is still uploading. Wait for it to finish, then save.")`); `update_item` SET recipeId, REMOVE expiresAt, condition `attribute_not_exists(recipeId) OR recipeId = :r`.
  - `photos.delete(user_id, photo_id)`: both objects and the item.
  - `present(recipes, profile, photos: Literal["all", "cover"] = "all")`: one `batch_get` of the PHOTO items referenced. Non-authors get only `ready` photos (others → `None`); the author gets every status. Feeds pass `"cover"` and get `cover` with `thumbUrl` only (`fullUrl=None`) and steps without photos.

- [ ] **Step 1: Write the failing tests**

```python
def test_steps_carry_their_photos_through_reordering(api)        # save [A+p1, B], then [B, A+p1] → p1 still on "A"
def test_old_string_steps_still_read_and_upgrade_on_save(api)    # put_item with steps ["mix","fry"]; GET → [{"text":"mix","photo":None},…]; raw item unchanged; after PUT raw steps are maps
def test_photo_urls_follow_the_recipes_visibility(api)           # ready photo on a family recipe: member sees URLs; non-member 404; anonymous public GET 404; after PUT /sharing public → anonymous sees it; back to family? (shared recipes can't revert to draft, but can switch public→family via PUT /sharing) → anonymous 404 again
def test_others_never_see_pending_or_rejected_photos(api)        # author sees status "pending"; family member sees photo None
def test_a_photo_must_be_yours_unused_and_not_rejected(api)      # bob's photoId → 400; rejected → 400; already on another recipe → 400; same id twice in one recipe → 400
def test_saving_while_a_photo_is_uploading_is_refused(api)       # no S3 objects for the photo → 409 with the exact copy
def test_a_step_with_a_photo_needs_text(api)                     # {"text":"", "photoId":p} → 400 "A step with a photo needs some text."
def test_at_most_twelve_step_photos(api)                         # 13 step photos → 400
def test_removed_photos_and_deleted_recipes_delete_their_files(api)  # drop p1 in an edit → objects and item gone; DELETE recipe → all gone
def test_attaching_removes_the_unattached_tag_and_expiry(api)    # get_object_tagging → []; item has no expiresAt
def test_feeds_show_only_the_cover_thumb(api)                    # GET /recipes card: cover.thumbUrl set, cover.fullUrl None
def test_moderation_reads_step_text(api)                         # a LOCAL_TEST_WORDS word in a step object's text is still refused
```

Test helper in the test file: `ready_photo(api, user)` posts `/photos`, `put_object`s both keys with the tag, and sets the item's status to `ready`.

- [ ] **Step 2: Run** `... -m pytest backend/tests/test_photos.py -q` → new tests FAIL.
- [ ] **Step 3: Implement.** Order inside create/update: validate (`with_sharing`), `screen_recipe`, `attach_photos`, `save_recipe`. On a 409 from `save_recipe` after attaching, leave the photos attached to this recipe ID (a retry reattaches harmlessly via the condition). Delete dropped photos only after `save_recipe` succeeds. `delete_recipe` deletes `recipe_photo_ids(recipe)` after the table delete.
- [ ] **Step 4: Run** `infra\.venv\Scripts\python.exe -m pytest backend/tests -q` → all PASS.
- [ ] **Step 5: Commit** `git commit -m "Attach photos to recipe steps and covers"`.

### Task 4: The photo check Lambda

**Files:**
- Create: `backend/photo_check/check.py`
- Modify: `infra/recipe_stack.py` (Lambda, its log group, the S3 notification, permissions)
- Test: `backend/tests/test_photo_check.py`, `infra/tests/test_recipe_stack.py`

**Interfaces:**
- Consumes: S3 keys and the PHOTO item from Task 2; env `TABLE_NAME`, `MEDIA_BUCKET`.
- Produces: `handler(event, context)`; `detect_labels(image: bytes) -> list[dict]` (the only Rekognition call, so tests and local dev can replace it); `REJECT = {"Explicit", "Non-Explicit Nudity of Intimate parts and Kissing", "Violence", "Visually Disturbing", "Hate Symbols"}`; `MIN_CONFIDENCE = 80`; `is_image(data: bytes) -> bool` (JPEG `FF D8 FF`; WebP `RIFF????WEBP`); `judge(full: bytes, thumb: bytes) -> Literal["ready","rejected"]`.

- [ ] **Step 1: Write the failing tests**

```python
def test_clean_photo_becomes_ready(...)                 # detect_labels → [] ; item status "ready"; objects kept
def test_offensive_full_or_thumb_is_rejected_and_deleted(...)  # labels on thumb only → "rejected"; both objects deleted
def test_alcohol_and_low_confidence_are_allowed(...)    # [{"Name":"Alcohol","Confidence":99}], [{"Name":"Violence","Confidence":79}] → ready
def test_a_file_that_is_not_jpeg_or_webp_is_rejected(...)      # b"<svg…" bytes → rejected without calling detect_labels
def test_waits_for_the_thumb(...)                       # thumb put after 1 s on a thread → ready; never arrives → raises (so Lambda retries), status stays pending
def test_a_failing_check_leaves_the_photo_pending(...)  # detect_labels raises → handler raises; status "pending"
def test_only_updates_photos_that_still_exist(...)      # no PHOTO item (TTL'd) → no error, nothing written
```
Infra: `test_photo_check_runs_on_new_full_images` (a `Custom::S3BucketNotifications` with prefix `photos/`, suffix `/full`), and `test_photo_check_may_call_rekognition` (`rekognition:DetectModerationLabels` in its role policy).

- [ ] **Step 2: Run** both test files → FAIL.
- [ ] **Step 3: Implement.** Thumb wait: up to 5 tries, 1 s apart, then raise. Status update: `update_item` with `ConditionExpression="attribute_exists(pk) AND #s = :pending"`; swallow `ConditionalCheckFailedException`. Infra: `lambda_.Function(self, "PhotoCheck", handler="check.handler", code=Code.from_asset(PHOTO_CHECK_SOURCE, exclude=[...]), memory_size=256, timeout=Duration.seconds(30), ARM_64)`, a one-month log group like the others, `media_bucket.add_event_notification(s3.EventType.OBJECT_CREATED, s3n.LambdaDestination(fn), s3.NotificationKeyFilter(prefix="photos/", suffix="/full"))`, `media_bucket.grant_read(fn)`, `grant_delete(fn)`, `table.grant(fn, "dynamodb:UpdateItem")`, the Rekognition statement (resource `*`, since that action has no resource ARN).
- [ ] **Step 4: Run** `infra\.venv\Scripts\python.exe -m pytest backend/tests infra/tests -q` → all PASS.
- [ ] **Step 5: Commit** `git commit -m "Check every uploaded photo with Rekognition"`.

### Task 5: Photos in local development

**Files:**
- Modify: `backend/local_dev.py`, `backend/requirements-dev.txt` (`python-multipart`, pinned)
- Test: `backend/tests/test_local_dev.py`

**Interfaces:**
- Consumes: `photos.presign_upload` / `presign_download` (replaced locally), `check.handler` / `check.detect_labels`.
- Produces: local routes `POST /local-media` (accepts the same multipart fields the presigned POST returns, enforces the same type/size/key, stores into moto S3 with the tag, then runs `check.handler` in-process with a synthetic event when the `full` key lands) and `GET /local-media/{key:path}`. Local `detect_labels` stand-in: **an image narrower than 50 px is labeled `Violence` at 99**, so a tiny test image shows the rejected path (the browser never upscales). Media is saved with the snapshot under the data dir so it survives restarts.

- [ ] **Step 1: Write the failing tests:** `test_local_photo_upload_round_trip` (POST /photos → POST /local-media for thumb then full → GET /photos/{id} is ready → GET thumbUrl returns the bytes), `test_local_tiny_photo_is_rejected`.
- [ ] **Step 2: Run** `... -m pytest backend/tests/test_local_dev.py -q` → FAIL.
- [ ] **Step 3: Implement** in `build_local_app`: create the media bucket, monkeypatch `main.photos.presign_upload/presign_download` to return `/local-media` URLs, and register the two routes (`include_in_schema=False`, so the route test ignores them).
- [ ] **Step 4: Run** `infra\.venv\Scripts\python.exe -m pytest backend/tests -q` → all PASS.
- [ ] **Step 5: Commit** `git commit -m "Let photos be tried in local development"`.

### Task 6: Preparing and uploading photos in the browser

**Files:**
- Create: `frontend/photos.js` (exposes `window.RecipePhotos`, the same pattern as `theme.js`'s `window.RecipeTheme`)
- Modify: `frontend/index.html` (`<script src="photos.js" defer></script>` before `app.js`), `frontend/sw.js` (add `photos.js` to `SHELL` and bump `CACHE`)
- Test: `backend/tests/photos.test.js` (run by `test_frontend.py` the same way as `theme.test.js`)

**Interfaces:**
- Produces on `window.RecipePhotos`:
  - `fitWithin(width, height, max) -> {width, height}`: never upscales; rounds
  - `splitPastedSteps(text) -> string[]`: splits on newlines, trims, drops blanks, strips leading `1.` / `1)` / `•` / `-` numbering
  - `stepAlt(index, text) -> string`: `Step ${index+1}: ` + first 100 chars
  - `prepare(file) -> Promise<{full: Blob, thumb: Blob, type, width, height}>`: `createImageBitmap(file, {imageOrientation: "from-image"})`, draw to canvas at 1600 and 400, `toBlob("image/webp", 0.85)`, falling back to `"image/jpeg", 0.85` when the result's type isn't WebP. Throws `Error("This photo format isn't supported. Try a JPEG.")` when decoding fails.
  - `upload(ticketPart, blob, onProgress) -> Promise<void>`: `XMLHttpRequest` (for progress) POSTing `FormData` with `ticketPart.fields` and then `file` last, as S3 requires.

- [ ] **Step 1: Write the failing node tests** for `fitWithin` (4000×3000,1600 → 1600×1200; 800×600,1600 → unchanged; portrait), `splitPastedSteps` ("1. Mix\n\n2) Bake" → ["Mix","Bake"]), `stepAlt` (long text cut to 100).
- [ ] **Step 2: Run** `node --test backend/tests/photos.test.js` → FAIL.
- [ ] **Step 3: Implement** `photos.js`.
- [ ] **Step 4: Run** `node --test backend/tests/` and `infra\.venv\Scripts\python.exe -m pytest backend/tests/test_frontend.py -q` → PASS.
- [ ] **Step 5: Commit** `git commit -m "Resize and upload photos in the browser"`.

### Task 7: The step editor and cover photo on the recipe form

**Files:**
- Modify: `frontend/app.js` (`recipeFormView`, ~lines 804-900), `frontend/styles.css`

**Interfaces:**
- Consumes: `RecipePhotos.*`; `POST /photos`, `GET /photos/{id}`; Task 3's request shape.
- Form state: `steps: [{text, photo: {photoId, status, previewUrl, uploading, progress} | null}]`, `cover` in the same photo shape.

- [ ] **Step 1: Build the step list.** One `<textarea>` per step (auto-grows, `required` only on the first when not a draft), **Add photo** (`<input type=file accept="image/*">`, hidden behind a button), ↑ / ↓ / ✕ (with `aria-label`s "Move step N up" etc.), **+ Add step**. Pasting text containing newlines into a step replaces it with `splitPastedSteps()` results as consecutive steps. Editing an existing recipe fills it from `recipe.steps` (`text` and `photo`).
- [ ] **Step 2: Cover slot** above Ingredients: "Photo of the finished dish (optional)", same add/remove behavior.
- [ ] **Step 3: Upload flow per photo:** `prepare()` (errors shown on that step), then `POST /photos`, upload thumb then full with a progress bar, show the local preview (`URL.createObjectURL`) with the "Checking…" badge, poll `GET /photos/{id}` every 2 s until not pending or 60 s ("Still checking. You can save; it'll appear when it's ready."). Rejected → "This photo isn't allowed" with ✕.
- [ ] **Step 4: Save** sends `steps: [{text, photoId}]` and `coverPhotoId`. Save buttons are disabled while any `uploading` is true (the server refuses too, with the 409 copy, which `whileSaving` already shows).
- [ ] **Step 5: Check in the browser.** Start local dev (`preview_start`), sign in as a test account, and create a recipe with a cover and two step photos. Reorder the steps and check the photos move with them. Delete a step with a photo, save, then reopen the recipe. Add a tiny image (under 50 px wide) and check it shows the rejected state. Check the console for no errors and no CSP violations.
- [ ] **Step 6: Run** `infra\.venv\Scripts\python.exe -m pytest backend/tests -q` and `node --test backend/tests/` → PASS (the API-call regex in `test_frontend.py` must still find the new `api("/photos"...)` calls and match routes).
- [ ] **Step 7: Commit** `git commit -m "Edit recipes one step at a time, with photos"`.

### Task 8: Photos on the recipe page and cards, in every cookbook style

**Files:**
- Modify: `frontend/app.js` (`recipeView` ~660-800, `recipeCard` ~479), `frontend/styles.css`, `frontend/styles/book.css`, `frontend/styles/binder.css`, `frontend/styles/recipe-box.css`

- [ ] **Step 1: Recipe page.** Cover at the top (`fullUrl`, alt = title). Under each step's text, its photo (`thumbUrl`, `width`/`height` attributes from the photo scaled to 400, `loading="lazy"`, alt = `stepAlt`). Clicking any photo opens a `<dialog>` with `fullUrl` and a close button (Esc closes). For the author only: pending photos show "Checking…" and rejected ones "This photo isn't allowed".
- [ ] **Step 2: Cards.** `recipeCard` shows `recipe.cover.thumbUrl` at a fixed aspect ratio box (`aspect-ratio: 4 / 3; object-fit: cover`), `loading="lazy"`, alt = title. No box when there's no cover.
- [ ] **Step 3: Styles.** Legacy: plain rounded image. Book: a thin framed plate. Binder: a photo "taped" in (a CSS pseudo-element strip). Recipe box: a small print with a white border. Check light and dark mode in each.
- [ ] **Step 4: Check in the browser** with each style (Appearance page) at desktop and `resize_window` mobile. No layout shift as images load; the dialog works on mobile. Take a screenshot of each style for the owner.
- [ ] **Step 5: Run** all tests → PASS. **Commit** `git commit -m "Show recipe photos on the page and on cards"`.

### Task 9: Privacy policy, docs and changelog

**Files:**
- Modify: `frontend/privacy.html`, `docs/architecture.md` (data model rows for PHOTO items and the new `steps` shape; the photo flow; services table row for Rekognition), `docs/files.md`, `docs/operations.md` (local tiny-image rejection, cost, where photos live and that the bucket is retained), `CHANGELOG.md`, `docs/plans/recipe-photos.md` (add a line at the top: superseded by the spec)

- [ ] **Step 1: Privacy policy.** Add what's stored (photos you upload, resized), that location data is removed in your browser before upload, that photos are checked automatically by an AWS service, who can see them (the same people who can see the recipe), and that they're deleted with the recipe. Flag this text to the owner for review: it's a legal page.
- [ ] **Step 2: Docs and changelog** as listed.
- [ ] **Step 3: Run** `infra\.venv\Scripts\python.exe -m pytest backend/tests/test_frontend.py -q` (pages and anchors) → PASS. **Commit** `git commit -m "Document recipe photos"`.

### Task 10: Remembering which notes an account has seen (API)

**Spec:** [2026-12-05-photos-announcement-and-tour-design.md](../specs/2026-12-05-photos-announcement-and-tour-design.md) §4.1

**Files:**
- Modify: `backend/recipe_api/main.py` (`Profile`, `get_or_create_profile`, new route), `infra/recipe_stack.py` (`ROUTES`: `("/me/seen/{note}", "PUT", True)`)
- Test: `backend/tests/test_handler.py`

**Interfaces:**
- Produces: `Profile.seen: list[str]` (sorted; `[]` when absent); `NOTES = ("photos-announcement", "tour-offer")`; `@app.put("/me/seen/{note}", response_model=Profile, tags=["profile"])` (Writer) that does `ADD seen :one` (a string set), 400 "Unknown note." for anything not in `NOTES`. New profiles are put with `seen = {"photos-announcement"}`.

- [ ] **Step 1: Write the failing tests:** `test_new_accounts_have_already_seen_the_photos_announcement` (`GET /me` for a new user → `seen == ["photos-announcement"]`); `test_older_accounts_have_not` (put a PROFILE item without `seen` → `seen == []`); `test_marking_a_note_seen_is_saved_and_repeatable` (PUT twice → 200 both, `seen` has it once); `test_unknown_notes_are_refused` (`PUT /me/seen/anything` → 400).
- [ ] **Step 2: Run** `... -m pytest backend/tests/test_handler.py -q` → FAIL.
- [ ] **Step 3: Implement.** Also convert the stored set to a sorted list wherever a profile is returned (as `familyIds` already is).
- [ ] **Step 4: Run** `infra\.venv\Scripts\python.exe -m pytest backend/tests -q` → PASS (route test included). **Commit** `git commit -m "Remember which notes an account has seen"`.

### Task 11: The photos announcement and the new-member offer

**Files:**
- Modify: `frontend/app.js` (beside `showStyleNoteIfNeeded`, ~line 342; `loadMe`), `frontend/styles.css` (reuse `.style-note` styles)
- Test: `backend/tests/test_frontend.py`

**Interfaces:**
- Consumes: `me.seen`, `PUT /me/seen/{note}` (Task 10), `RecipeTour.start()` (Task 12; until then the button may call a stub).
- Produces: `showNotesIfNeeded()`, called from `loadMe()` in place of `showStyleNoteIfNeeded()`. Order: the photos announcement if `!me.seen.includes("photos-announcement")`; else the new-member offer if `!me.seen.includes("tour-offer")`; else the style note as today. Only one shows.

- [ ] **Step 1: Write the failing test** `test_photos_announcement_says_exactly_what_was_agreed`: `app.js` contains `"PHOTOS ARE NOW ABLE TO BE ADDED!"`, `"Show off the finished dish and snap each step so your family can cook along. Add photos when you write or edit a recipe."`, `"Show me how"`, `"Got it"`, `"New here? Take a quick tour of Family Foodie Book."`, `"Take the tour"`, `"Not now"`; and the announcement's handler marks both `photos-announcement` and `tour-offer` seen.
- [ ] **Step 2: Run** `... -m pytest backend/tests/test_frontend.py -q` → FAIL.
- [ ] **Step 3: Implement.** The headline is an `<h2>` (styled like the note, with the owner's all-caps text as written); the note is an `<aside aria-label="New: recipe photos">`. **Got it** / **Not now** hide the note at once, then `PUT` (a failed request just means it shows again next visit). **Show me how** / **Take the tour** do the same and then call `RecipeTour.start()`. Update `test_style_note_says_exactly_what_was_agreed` if it pins the old function's name.
- [ ] **Step 4: Run** all tests → PASS. **Commit** `git commit -m "Announce photos once to existing members"`.

### Task 12: The site tour

**Files:**
- Create: `frontend/tour.js` (`window.RecipeTour`), `frontend/tour/sample-recipe.json`, `frontend/tour/sample-cover.webp`, `frontend/tour/sample-step.webp` (small, made for the tour, no people; the owner approves them)
- Modify: `frontend/index.html` (`<script src="tour.js" defer></script>` before `app.js`), `frontend/sw.js` (`SHELL` + `CACHE` bump), `frontend/app.js` (account menu link **Take the tour**; a `#/tour-sample` route that renders `recipeView` from the sample with no comments or edit buttons; `recipeFormView` honoring a read-only flag; families view targets), `frontend/styles.css` and the three style sheets (outline and bubble)
- Test: `backend/tests/tour.test.js` (node), `backend/tests/test_frontend.py`

**Interfaces:**
- Produces on `window.RecipeTour`:
  - `STOPS`: 5 stops `{hash, title, highlights: [{selector, text}]}`. Stop 2 has three highlights (cover, first step's Add photo, the visibility choice); stop 4 picks its highlight at run time (`.family-card` present → cards text, else the create/join forms text, from the spec's table); stop 3's hash is `#/tour-sample`.
  - `start({navigate, isDirty})`: if `isDirty()` asks with `confirmDialog` first ("Start the tour? What you've written here isn't saved yet." / "Start tour" / "Keep writing"); `navigate(hash)` uses `location.replace`.
  - `stop()`, `active() -> boolean`, and `position(step, highlight) -> {stop, highlight, count: "2 of 5", isLast}`, a pure helper for Back/Next across stops with several highlights.
  - Ends itself on `hashchange` not caused by the tour, on Esc, on ✕, and on Done. Restores focus to the element focused before it started.
- `app.js` asks `RecipeTour.active()` in `recipeFormView` and, when true, disables every input, file picker and save button.

- [ ] **Step 1: Write the failing node tests** for `position()` (Next from stop 2 highlight 1 → stop 2 highlight 2; Next from the last highlight of stop 2 → stop 3; Back from stop 3 → stop 2's last highlight; stop 5 is `isLast`; count text "2 of 5") and that every stop has a title and at least one highlight. In `test_frontend.py`: the sample files exist and are listed in `SHELL`; `app.js` has `"Take the tour"`.
- [ ] **Step 2: Run** `node --test backend/tests/` → FAIL.
- [ ] **Step 3: Implement** `tour.js`: the bubble is `role="dialog"` (non-modal) with `aria-labelledby`, a visible ✕ (`aria-label="Exit tour"`), Back/Next/Done; the outline is an absolutely positioned box over the target's `getBoundingClientRect()` after `scrollIntoView({block: "center"})`, re-placed on resize; at widths under 600 px the bubble docks to the bottom. A missing target → centered bubble.
- [ ] **Step 4: Check in the browser** (local dev): run the tour from the account menu, from the announcement (use a seeded account with `seen` removed) and with a half-written recipe (the confirm appears). Exit with ✕ and with Esc at every stop and at each of stop 2's highlights. Use the browser's Back mid-tour (the tour ends). Afterwards confirm no new recipe, photo, family or preference was created. Check all four looks in light and dark, at desktop and mobile, with an account that has no families and one that has some. Screenshot each stop once for the owner.
- [ ] **Step 5: Run** all tests → PASS. **Commit** `git commit -m "Add a guided tour of the site"`.

### Task 13: Whole-feature check before deploy (no deploy)

- [ ] **Step 1:** `infra\.venv\Scripts\python.exe -m pytest backend/tests infra/tests -q` and `node --test backend/tests/` → all PASS. Also run the pipeline's security scans locally: `pip-audit -r backend/recipe_api/requirements.txt` and `bandit -r backend -x backend/tests`.
- [ ] **Step 2:** Upload a phone photo taken with location turned on through local dev, download the stored `full` file, and confirm it has no EXIF/GPS (`python -c` reading the bytes for an `Exif` marker; none expected).
- [ ] **Step 3:** `cdk diff` (profile `recipe-book`) and summarize it for the owner: the new bucket (Retain), the photo-check Lambda, the notification custom resource, the CSP change, and the new routes (`/photos`, `/photos/{photoId}`, `/me/seen/{note}`). Note in `CHANGELOG.md` (Task 9) the announcement and the tour too. Nothing is replaced or deleted on the table or user pool.
- [ ] **Step 4:** Stop. Deploying (pushing to the pipeline and approving it) is the owner's decision.

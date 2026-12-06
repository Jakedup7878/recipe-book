# Design: photos on recipes (the finished dish and the steps)

Status: approved by the owner, 2026-12-05. Supersedes [docs/plans/recipe-photos.md](../../plans/recipe-photos.md), which was written before this conversation; its security and storage decisions carry over, and its "up to 5 photos in a strip" shape is replaced by photos attached to steps.

Items marked **(Claude's call)** were not decided by the owner; they're proposals the owner can overrule while reviewing.

## 1. Intent

Members asked for pictures on recipes. The owner's goal: photos that make a recipe **a helpful guide**, showing **the food** (what you're aiming for) and **the process** (what it should look like at each step). Someone on step 4 whose dough looks wrong should see the step-4 photo right there, under step 4.

## 2. What members get

- **A cover photo** of the finished dish, optional. It shows at the top of the recipe page and as the thumbnail on recipe cards (Home, family pages, My recipes).
- **A photo on any step**, optional, one per step **(Claude's call)**. It shows directly under that step's text on the recipe page.
- **A new step editor: one box per step** (owner's choice), each with **Add photo**, plus move up / move down / remove, and **+ Add step** at the end. A photo belongs to its step, so moving or deleting a step moves or deletes its photo. Pasting several lines into a step box splits them into separate steps, so pasting a whole recipe still works **(Claude's call)**.
- After choosing a photo, the author sees it immediately with a **"Checking…"** badge. A few seconds later it turns into a normal photo, or into "This photo isn't allowed" with a remove button. The author can keep editing and can save while photos are still being checked.
- Tapping any photo on the recipe page opens it full-size (a `<dialog>`).
- Only the **author** adds or removes photos.

```
Step 3  [ Knead until smooth and elastic, ~8 min      ]  [📷 Add photo]  ↑ ↓ ✕
        ┌─────┐
        │ img │ Checking…   ✕
        └─────┘
Step 4  [ Cover and let rise 1 hour                   ]  [📷 Add photo]  ↑ ↓ ✕
        [+ Add step]
```

## 3. Goals, non-goals, anti-goals

**Goals**
- A cover photo and per-step photos that stay attached to the right step through any edit.
- Photos follow their recipe's visibility exactly: a draft's photos are the author's alone, a family recipe's photos are seen only by members of the families it's shared with, a public recipe's photos by anyone.
- Every photo is checked automatically before anyone but its author sees it (owner's choice: approach A, below).
- **One standard for every photo**, whether the recipe is public, family-only or a draft (owner's choice). Unlike text, which family recipes check only for crime, photos are judged as if public. So publishing a recipe never re-judges or hides its photos. The owner accepted that an occasional graphic but legitimate family photo, such as field-dressing a deer, may be refused.

**Non-goals (not in this build)**
- Photos from other members ("I made it!" photos on comments).
- Video, GIFs, or more than one photo per step.
- Ingredient photos, or scans of handwritten recipe cards.
- Editing or cropping photos in the app (beyond automatic resizing).
- Serving photos through CloudFront. That comes later if traffic justifies it (section 9).

**Anti-goals (a failure even if it technically works)**
- A family-only or draft photo becomes visible to someone who can't see the recipe, including through a guessable or long-lived URL.
- A photo carries its GPS location (phones embed it) to anyone.
- A photo ends up under the wrong step.
- Recipe pages become slow on phones because full-size photos load where thumbnails would do.
- An offensive image is shown to other members before it's checked.
- A deploy deletes anyone's photos.

## 4. Constraints

- The AWS project allows Regional resources only in **us-east-2**. No Lambda@Edge. S3, Lambda and Rekognition are all available in us-east-2 on the project's plan (the old plan checked this; the builder should confirm Rekognition with a first call).
- Lambda and API Gateway have request-size limits and a 10 s API timeout, so image bytes must not pass through the API.
- The site's Content-Security-Policy is strict (`img-src 'self' data:`); the photo host must be added to it.
- The local dev server (`backend/local_dev.py`) runs everything on moto in-process. A browser can't upload to an in-process mock, so local dev needs a stand-in for S3 uploads and downloads.
- The service worker only handles same-origin requests, so photos (served from S3) are never cached by it. No change needed there.
- Recipes in the table today store `steps` as a list of strings. They must keep working without a migration script, the same way earlier data changes in this project were handled (upgrade on read or on next write).
- The three cookbook styles (book, binder, recipe box) and the Legacy look must all display photos sensibly.

## 5. Approaches considered

How a photo gets checked before others can see it:

| | Approach | Trade-off |
|---|---|---|
| **A (chosen by the owner)** | S3 "object created" triggers a new **moderation Lambda**, which checks the real file type and runs **Amazon Rekognition `DetectModerationLabels`**, then marks the photo ready or rejected. The page shows "Checking…" and updates itself. | Every photo is checked even if the author closes the tab. Adds a second Lambda and a new AWS service. The result arrives a few seconds after upload, so the page must poll. |
| B | After uploading, the browser tells the API it's done; the existing API Lambda reads the photo and checks it with the **existing Bedrock guardrail** (image filtering turned on). | No new Lambda or service, instant answer. But a photo is only checked if the browser reports back, and it adds about a second to that request. |
| Dropped | Upload photos through the API. | Payload and timeout limits, and pays Lambda time to move bytes. |

The owner chose A for its user experience: uploads finish without waiting on a check, and checking doesn't depend on the browser staying open.

Separately, the step editor: the owner chose **one box per step** over keeping the single text box with a "goes with step N" dropdown per photo, because with a single text box, adding a step above a photo would silently put it under the wrong step.

## 6. How it's built

### 6.1 Flow

```mermaid
sequenceDiagram
  participant B as Browser
  participant A as API (Lambda)
  participant S as S3 media bucket (private)
  participant M as Moderation Lambda
  participant R as Rekognition

  B->>B: resize to 1600px and 400px, re-encode (removes EXIF/GPS)
  B->>A: POST /photos
  A-->>B: photoId + two presigned POSTs (exact key, type, size, 5 min)
  B->>S: upload thumb, then full
  S-->>M: object created (full)
  M->>R: DetectModerationLabels
  M->>A: (DynamoDB) status = ready or rejected
  B->>A: GET /photos/{photoId} every 2 s until not pending
  B->>A: PUT /recipes/{id} with steps [{text, photoId}] and coverPhotoId
  B->>A: GET /recipes/{id}
  A-->>B: recipe + presigned GET URLs (only if you can see it)
```

### 6.2 Photos exist before the recipe does

A new recipe has no ID until it's saved, but the author adds photos while writing it. So **a photo belongs to its uploader first and is attached to a recipe when the recipe is saved (Claude's call)**:

- DynamoDB item `pk = USER#<sub>`, `sk = PHOTO#<photoId>`: `photoId`, `status` (`pending` / `ready` / `rejected`), `width`, `height`, `contentType`, `createdAt`, `recipeId` (once attached), and `expiresAt` (TTL) while unattached.
- S3 keys: `photos/<userId>/<photoId>/full` and `…/thumb`, with `photoId` random (UUID4). The uploader's ID is in the key so the moderation Lambda can find the PHOTO item (refined while planning).
- `width` and `height` are sent by the browser with `POST /photos` (it has just made the image); they only size the `<img>` box, so the Lambda doesn't need an image library to measure them (refined while planning).
- A save that references a photo whose upload hasn't finished is refused ("A photo is still uploading…"), and the form doesn't allow saving during an upload. Otherwise attaching could run before the upload lands, and the lifecycle rule would later delete an attached photo (refined while planning). Access never depends on keeping a key secret: the bucket is private and only presigned URLs work.
- Unattached cleanup: uploads are tagged `state=unattached` (the presigned POST requires that tag); an S3 lifecycle rule expires tagged objects after 2 days; the DynamoDB item's TTL is 2 days. Attaching a photo removes the tag and the TTL.
- A photo can be attached to **one** recipe only. The API refuses a `photoId` that isn't the caller's, that's rejected, or that's attached to another recipe.

### 6.3 Recipe data

- `steps` becomes a list of objects: `{text, photoId?}`. Stored the same way in DynamoDB (a list of maps).
- New `coverPhotoId` (optional).
- **Old recipes:** a `steps` list of strings is read as `[{text}]`. Nothing is written on read; the next save writes the new form. `RecipeIn` accepts either form **(Claude's call)**, so an old copy of the page can still save.
- Everything that reads `steps` today must use the text: `recipe_texts()` (text moderation), `content_key()` (duplicate-submit check), `require_complete()`, and the step count on cards.
- On save, photos that the recipe referenced before and no longer does are deleted (S3 objects and the PHOTO item). Deleting a recipe deletes all its photos.
- Limits: at most one photo per step and one cover; at most **13 photos** per recipe (a cover plus 12 steps) **(Claude's call)**.

### 6.4 API

| Route | Who | Does |
|---|---|---|
| `POST /photos` | Signed in | Checks a new **`upload` rate-limit bucket** (30 per hour per account, **Claude's call**). Creates the PHOTO item as `pending` and returns `photoId` plus two presigned POSTs, each locking the exact key, content type (`image/jpeg` only; never SVG) (changed while building: Rekognition only reads JPEG and PNG), a maximum size (full ≤ 3 MB, thumb ≤ 400 KB), the `state=unattached` tag, and a 5-minute expiry. |
| `GET /photos/{photoId}` | The uploader | `{status, thumbUrl}` while editing, for the "Checking…" badge. `thumbUrl` only once uploaded. |
| `POST /recipes`, `PUT /recipes/{id}` (existing) | Author | Accept `steps: [{text, photoId?}]` and `coverPhotoId`. Validate photo ownership and limits, attach new photos, delete dropped ones. |
| `GET /recipes/{id}`, `GET /public/recipes/{id}` (existing) | Anyone who can see the recipe | Each step and the cover carry `{photoId, status, thumbUrl, fullUrl, width, height}`. Others get `ready` photos only. The author also gets `pending` and `rejected` so the page can show the badge. URLs are presigned GETs valid for 1 hour. |
| Feeds (`/recipes`, `/public/recipes`, `/families/{id}/recipes`, `/me/recipes`) | As today | Each card gets `coverThumbUrl` when the cover is `ready`. One extra BatchGetItem for the PHOTO items of the covers on the page. |

`ROUTES` in `infra/recipe_stack.py` gains the two `/photos` routes (the route test checks this).

### 6.5 Moderation Lambda

- Triggered by S3 `ObjectCreated` on keys ending in `/full`.
- Reads the full image and the thumb. Confirms both are really JPEG (from their bytes, not the declared type) and within size limits.
- Calls `DetectModerationLabels` on **both** the full image and the thumb, since the browser makes both and the thumb is what most people see; a photo is ready only if both pass **(Claude's call, from the builder check; about $0.002 per photo instead of $0.001)**.
- **If the check fails rather than answers** (Rekognition error, throttling, Lambda crash): S3 invokes Lambda asynchronously, so Lambda retries twice on its own. If it still fails, the photo stays `pending` and invisible to everyone but its author, who sees "Still checking" **(Claude's call: fail closed, because a photo can't be screened later the way a person can retype text)**. An alarm on the moderation Lambda's errors is left to the builder.
- **If Rekognition turns out to be unavailable** on this project's plan when the builder first calls it: keep approach A's flow (the S3 trigger and this Lambda) and have the Lambda check images with the existing Bedrock guardrail, with image filtering turned on, instead **(Claude's call)**. The owner's choice of A was about the experience, which this keeps. **Rejects** at confidence ≥ 80 for the top-level categories Explicit, Non-Explicit Nudity of Intimate Parts, Violence, Visually Disturbing and Hate Symbols. **Ignores** Alcohol, Drugs & Tobacco and Gambling, since wine in a sauce and a beer on the counter are normal in kitchen photos **(Claude's call)**. The builder should test that raw meat, fish heads and similar food photos aren't rejected as "Visually Disturbing", and tune if they are.
- Sets the PHOTO item's `status`. On reject, deletes both S3 objects (the PHOTO item stays as `rejected` so the author's page can say so, and expires with its TTL if never attached).
- If the thumb isn't there yet when the full image arrives (the browser uploads thumb first, but S3 doesn't guarantee order), retry briefly. Its exact handling is left to the builder.
- Permissions: read and delete on the media bucket, `rekognition:DetectModerationLabels`, `dynamodb:UpdateItem` on the table.

### 6.6 Infrastructure (`infra/recipe_stack.py`)

- **Media bucket**: private (block all public access), S3-managed encryption, SSL only, **`RemovalPolicy.RETAIN`** and **no** auto-delete, so a deploy or a stack delete never removes photos. Lifecycle rule for `state=unattached`. CORS: `POST` and `GET` from `https://familyfoodiebook.com` only.
- The moderation Lambda, ARM64, same runtime as the API, with the S3 event.
- The API Lambda: `s3:PutObject` (to presign uploads), `s3:GetObject` (to presign downloads), `s3:DeleteObject`, `s3:PutObjectTagging`/`DeleteObjectTagging` on the media bucket; the bucket name as an environment variable.
- CSP: add the bucket's regional host (`https://<bucket>.s3.us-east-2.amazonaws.com`) to `img-src` and `connect-src`.
- DynamoDB TTL is already on for `expiresAt` (the rate limiter uses it); confirm, don't add another.

### 6.7 Frontend (`frontend/app.js`, styles)

- **In the browser before upload:** decode with `createImageBitmap`, scale to fit 1600 px and 400 px on the long side, and encode with `canvas.toBlob` as JPEG at 0.85, once more at 0.7 if still over the size cap (changed while building: Rekognition only reads JPEG and PNG). Re-encoding drops EXIF, including GPS and orientation, so the image must be drawn in its correct orientation first. If the browser can't decode the file (for example HEIC on desktop Chrome), say "This photo format isn't supported. Try a JPEG." Upload with progress shown.
- **Step editor** as in section 2. The form keeps each step's `photoId` in its own state, so reordering steps carries their photos.
- **Status polling:** `GET /photos/{photoId}` every 2 s while any photo is `pending`, stopping after 60 s with "Still checking. You can save; it'll appear when it's ready."
- **Recipe page:** cover at the top; each step's photo under its text; `<dialog>` for full-size. Images have `width`/`height` attributes so the layout doesn't jump, and `loading="lazy"`. Step photos use the thumb in the page and the full image in the dialog **(Claude's call)**.
- **Alt text (Claude's call):** cover = the recipe title; step photo = "Step N: " plus the step's first 100 characters.
- **Cards:** the cover thumb, at a fixed size, `loading="lazy"`.
- **Styles:** photos fit each cookbook style (for example a taped-in print in the binder, a framed plate in the book). The look is the builder's, consistent with the cookbook styles spec.

### 6.8 Local dev

`local_dev.py` needs a stand-in for S3 so photos can be tried locally: the local server accepts the presigned POST and serves the GET itself, and a local stand-in for the moderation check marks photos `ready` (with a test file or name that's marked `rejected`, matching how `moderation.py` has `LOCAL_TEST_WORDS`). How it's done is the builder's.

## 7. Acceptance checks

- A presigned POST locks the exact key, the allowed types, the size ceiling, the tag and a 5-minute expiry. Wrong type, oversize, or SVG is refused.
- Only the uploader can attach or poll a photo; a `photoId` that's someone else's, rejected, or on another recipe is refused.
- Photo URLs appear only for viewers who can see the recipe: tested for draft, family (member and non-member), public, and after publishing and after changing which families it's shared with.
- Non-authors never see `pending` or `rejected` photos.
- Reordering, inserting and deleting steps keeps each photo with its step.
- Removing a photo, or a step with a photo, or deleting the recipe, deletes the S3 objects and the PHOTO item.
- Old recipes with string steps display and edit normally, and are written in the new form only when saved.
- The moderation handler marks `ready` / `rejected`, rejects a file whose bytes aren't JPEG, and ignores the Alcohol category.
- The `upload` rate limit applies.
- Infrastructure tests: the media bucket is private, retained, SSL-only, has the lifecycle rule and CORS from the site only; the CSP includes its host; the routes list matches.
- A photo taken on a phone with location on has no GPS data after upload (check the uploaded file).
- Each cookbook style and Legacy shows the cover, step photos and card thumbnails without layout shift, light and dark.

## 8. Left to the builder

The exact lifecycle/TTL mechanics if a simpler equivalent exists; thumb/full ordering in the moderation Lambda; the photo styling in each cookbook style; the local S3 stand-in; JPEG quality settings; how errors are worded beyond those given above.

## 9. Later

Serve public recipes' photos through CloudFront (a `/media/*` behavior with OAC) for caching, keeping presigned URLs for family and draft photos. Today each page view re-downloads photos because the presigned URLs change on every request; that's fine at current traffic.

## 10. Cost (rough)

Storage at ~300 KB per photo: thousands of photos cost cents per month. Rekognition: about $0.001 per photo checked. Lambda and S3 requests: within the free allowance at current traffic.

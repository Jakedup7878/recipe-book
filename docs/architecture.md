# Architecture

How Family Foodie Book is built, and why it's built that way. For individual files, see [files.md](files.md). For running and deploying, see [operations.md](operations.md).

## 1. Goals and constraints that shaped everything

The original brief: a web app on AWS with a **Python backend**, **account creation**, **recipes**, **comments from other accounts**, **families** linking accounts, and a **rate limiter**. Later additions included seasonal themes, separate public and family recipes, multiple families, invite links, and publishing.

Constraints that ruled options in or out:

| Constraint | Effect on the design |
|---|---|
| The AWS project is on the **Free plan** of the new AWS experience, with one selected Region (**us-east-2**) | Every Regional resource is in us-east-2. Only "global" pieces touch us-east-1: CloudFront and its certificate. |
| The project's service control policies **deny CloudFormation in us-east-1** | The CloudFront certificate (which must live in us-east-1) was requested once with the CLI instead of by the CDK stack. |
| **Lambda@Edge is not allowed** | The www → apex redirect is a CloudFront Function, a lighter edge feature that is allowed. |
| The SCP **denies creating IAM identity providers** (`iam:*Provider*`) | GitHub Actions with OIDC wasn't possible, so CI/CD uses CodePipeline + CodeBuild, which are in the plan. |
| **Route 53 Domains** refuses Free-plan accounts | The domain was registered at an outside registrar. Route 53 only hosts its DNS. |
| Cost should be near zero when idle | Everything is serverless and pay-per-request: Lambda, HTTP API, DynamoDB on-demand, S3 + CloudFront. There are no servers or databases billing by the hour. |
| The owner asked for detailed explanations and a review before every deploy | There's a manual approval stage in the pipeline, and a diff is reviewed before each approval. |

## 2. The services and how a request flows

```mermaid
sequenceDiagram
  participant U as Browser
  participant CF as CloudFront (familyfoodiebook.com)
  participant S3 as S3 (site files)
  participant C as Cognito
  participant G as API Gateway (HTTP API)
  participant L as Lambda (FastAPI)
  participant D as DynamoDB

  U->>CF: GET / (index.html, app.js, styles.css, config.json)
  CF->>S3: fetch (signed with Origin Access Control)
  S3-->>U: files (+ security headers added by CloudFront)
  U->>C: InitiateAuth (email + password, over HTTPS)
  C-->>U: ID, access and refresh tokens
  U->>G: GET /recipes  Authorization: Bearer <ID token>
  G->>G: verify the JWT (signature, expiry, audience)
  G->>L: event with verified claims
  L->>D: rate-limit counter (atomic ADD), profile, queries
  D-->>L: items
  L-->>U: JSON
```

1. **Static site.** CloudFront serves the files from a private S3 bucket. The bucket blocks all public access; CloudFront reads it using *Origin Access Control* (OAC), a signed identity that only this distribution has. CloudFront adds security headers and redirects HTTP to HTTPS. A CloudFront Function redirects `www.familyfoodiebook.com` and the default `*.cloudfront.net` name to the canonical `familyfoodiebook.com`.
2. **`config.json`.** This file is generated at deploy time and holds the API address, the Cognito endpoint and the app client ID. The frontend never hard-codes environment details, so the same files work for any deployment. None of these values are secrets.
3. **Sign-in.** The site's own pages call Cognito's user-pool API directly from the browser. The password goes only to Cognito, over HTTPS; the API never sees it.
4. **API calls.** The browser sends the Cognito **ID token** as a Bearer token. API Gateway's built-in Cognito JWT authorizer rejects anything invalid **before** the Lambda runs, which costs nothing per rejected request. The Lambda reads the already-verified claims (`sub`, `email`, `name`) from the event.
5. **Business logic.** FastAPI routes run inside Lambda (via Mangum) and read and write one DynamoDB table.

### Why these services

| Need | Chosen | Alternatives considered | Why |
|---|---|---|---|
| Accounts | **Cognito user pool** (Lite plan) | Write our own auth; Auth0 or another third party | Password storage, email verification, reset codes, token signing and lockout are security-critical and easy to get wrong. Cognito does them and is in the Free plan. The Lite plan covers everything used here. |
| API front door | **API Gateway HTTP API** | REST API; Lambda function URL | HTTP API is cheaper and faster than REST API and has a native JWT/Cognito authorizer. A function URL has no authorizer and no throttling. Trade-off: AWS WAF can't attach to an HTTP API directly. See the plans for putting the API behind CloudFront if WAF is ever needed. |
| Compute | **Lambda** (Python 3.13, ARM64) | Containers (ECS/Fargate), EC2 | Lambda bills per request, so idle costs nothing, and there are no servers to patch. ARM64 (Graviton) is about 20% cheaper per GB-second than x86 for the same work. |
| Framework | **FastAPI + pydantic** | Plain Lambda handlers; Flask | The owner chose FastAPI. It gives typed request and response models (pydantic), automatic validation and error shapes, an OpenAPI page for local testing (`/docs`), and the same code runs locally under uvicorn. Mangum adapts API Gateway events to ASGI. |
| Database | **DynamoDB**, one table, on-demand | Aurora Serverless / RDS (SQL); DocumentDB | The access patterns are simple and known in advance (lists by family, by public feed, by recipe). DynamoDB has no idle cost, scales automatically, and supports conditional writes and transactions, which family membership needs. A relational database would bill by the hour and needs network setup. |
| Site hosting | **S3 + CloudFront** | Amplify Hosting; an EC2 web server | It's static files, so a CDN with a private bucket is the cheapest and most secure option, with HTTPS, security headers, and edge caching worldwide. |
| DNS + TLS | **Route 53** hosted zone + **ACM** certificate | DNS at the registrar | Alias records point the apex domain at CloudFront (a plain CNAME can't do that at the apex). ACM certificates are free and renew automatically while the validation records stay in the zone. |
| Infrastructure as code | **AWS CDK (Python)** | SAM; Terraform; console clicks | The same language as the backend. Tests can check the synthesized templates. One stack holds the whole app, and changes show up as a reviewable `cdk diff`. |
| CI/CD | **CodePipeline V2 + CodeBuild** | GitHub Actions | GitHub Actions would need an IAM OIDC identity provider, which this project's policies deny. CodePipeline also keeps deploy credentials inside AWS: no long-lived keys in GitHub. |

## 3. Data model (one DynamoDB table)

All data lives in one table with a generic primary key (`pk`, `sk`) and two global secondary indexes, `gsi1` and `byAuthor`. This is "single-table design": each kind of item gets a key prefix, and related items share a partition, so a single query fetches them together.

| pk | sk | Item | Key attributes |
|---|---|---|---|
| `USER#<sub>` | `PROFILE` | Account profile | `userId`, `email`, `displayName`, `familyIds` (a string set, up to 10), `preferences`, `createdAt` |
| `RECIPE#<id>` | `META` | Recipe | `title`, `description`, `ingredients`, `steps` (a list of `{text, photoId?}`), `coverPhotoId` (optional), `visibility`, `familyIds` (family-only recipes: a string set, up to 10), `authorId`, `authorName`, `createdAt`, `updatedAt`; `gsi1pk`/`gsi1sk` for public recipes only. `visibility` is `public`, `family` or `draft` |
| `RECIPE#<id>` | `SHARE#<familyId>` | Puts a family-only recipe in one family's feed | `recipeId`, `familyId`, `gsi1pk = FAMILYFEED#<familyId>`, `gsi1sk` (no recipe data) |
| `RECIPE#<id>` | `COMMENT#<commentId>` | Comment | `text`, `authorId`, `authorName`, `createdAt` |
| `FAMILY#<id>` | `META` | Family | `name`, `ownerId`, `inviteCode`, `createdAt` |
| `FAMILY#<id>` | `MEMBER#<sub>` | Membership | `userId`, `displayName`, `joinedAt` |
| `INVITE#<code>` | `META` | Invite code → family | `familyId` |
| `USER#<sub>` | `PHOTO#<id>` | An uploaded recipe photo | `photoId`, `ownerId`, `status` (`pending`, `ready` or `rejected`), `contentType`, `width`, `height`, `createdAt`; `recipeId` once attached; `expiresAt` (TTL) only while unattached |
| `RATE#<bucket>#<identity>` | `W#<window start>` | Rate-limit counter | `count`, `expiresAt` (TTL) |

**The feed index (`gsi1`)** holds the recipe feeds:
- `gsi1pk = PUBLIC` is on public recipes themselves.
- `gsi1pk = FAMILYFEED#<familyId>` is on `SHARE` items, one per family a recipe is shared with.

`gsi1sk = <createdAt>#<recipeId>` sorts both newest first.

A **draft** has neither: no `gsi1pk` and no `SHARE` items. It's in no feed, so the only way to list it is the author index below.

**The author index (`byAuthor`)** is keyed on `authorId` and `createdAt`, attributes every recipe already had. So when the index was added, DynamoDB filled it in for existing recipes on its own, and no backfill script was needed. Comments have the same two attributes, so they're in the index too; the "My recipes" query filters them out with `sk = META`.

**Access patterns**, each answered by a key lookup, a query, or a query plus one batched read:

| Need | How |
|---|---|
| Public feed | Query `gsi1` where `gsi1pk = PUBLIC`, newest first, limit 50 |
| One family's recipes | Query `gsi1` for `FAMILYFEED#<id>` (members only), then BatchGetItem the recipes it points to. Each recipe is checked again (still family-only, still shared with that family) before it's shown. |
| Home feed for a member of N families | The above for each family, merged, with duplicates removed (one recipe can be in several of your families), sorted in the Lambda; plus the public query |
| My recipes, including drafts | Query `byAuthor` for your `authorId`, newest first, keeping only `sk = META` (up to 500) |
| A recipe and its comments | Get `RECIPE#<id>/META`; query `RECIPE#<id>` with `sk` beginning `COMMENT#` |
| A family and its members | Get `FAMILY#<id>/META`; query `FAMILY#<id>` with `sk` beginning `MEMBER#` |
| Join by code | Get `INVITE#<CODE>` → family ID |
| Current author names | BatchGetItem on the authors' `PROFILE` items (up to 100 per call) |

Design notes:

- **Comment IDs** start with a millisecond timestamp, so comments sort in the order they were written without a second index.
- **Author names are stored and also looked up.** Each recipe and comment stores the name used when it was written (a fallback, for example if an account is gone). Responses replace it with the author's *current* name from one batched read, so renaming yourself updates the name everywhere at once.
- **Family changes use transactions.** Creating a family writes the family, the first member, the invite code and the profile's `familyIds` in one `TransactWriteItems`. If any condition fails, for example because you're already at 10 families, nothing is written. This is what stops two simultaneous requests from getting past the rules.
- **Old data is upgraded on read.** Profiles from before multi-family support held a single `familyId`. They're converted with one conditional `ADD familyIds / REMOVE familyId` update the first time each one is read, so no migration script was needed.
- **Sharing a recipe with several families uses one `SHARE` item per family.** An item can sit under only one `gsi1pk`, so a recipe can't be in several family feeds by itself.
  - The share items carry no recipe data, so an edit never has to update copies. A feed reads the recipes they point to, in one batched read.
  - Creating, editing or re-sharing a recipe writes it, puts a `SHARE` item for every family it's now shared with, and deletes the ones it no longer is, all in one transaction.
  - Each feed checks every recipe's own `familyIds` before showing it. So even a share left behind by an interrupted or racing change can't show a recipe to a family it isn't shared with.
- **Recipes from before multi-family sharing still work, and upgrade when written.** Those hold one `familyId` and sit in their family's feed themselves (`gsi1pk = FAMILYFEED#…`) with no `SHARE` item.
  - Reads accept both forms (`recipe_family_ids()`), and both show up in the same feed query.
  - The next edit or share by the author rewrites the recipe in the new form, with its `SHARE` items.
  - Unlike profiles, recipes aren't converted on read, so plain page views never cause writes.
- **Who sees which families.** The author sees every family a recipe is shared with. Everyone else sees only the families they're in themselves (`present()`), so a recipe never reveals the names of other families it's shared with. Comments are per recipe, so members of all its families see all its comments; the Privacy Policy says so.
- **Families the author has left** can stay on a recipe, or be removed from it, but can't be added again. New shares must be families you're in now.
- **Drafts are ordinary recipe items that aren't in any feed.** `visibility = draft` is the whole difference, so no new item type, index or route was needed.
  - A draft needs only a title. The rule that a recipe has ingredients and steps moved from the request model to the moment of sharing (`require_complete()`).
  - Sharing a draft, from the form or the recipe page, re-dates it: `createdAt` becomes the moment it's shared. Feeds sort on `createdAt`, so without this a draft started weeks ago would be published weeks down the feed.
  - It's one-way. A shared recipe can't become a draft again, because other people's comments would be hidden from them while still stored.
- **Duplicate submissions save once.**
  - The recipe form makes a random `submissionId` once and sends it with every save. The API turns it into the recipe ID (`uuid5` of the account and the submission), so a repeat names the same item, and the transaction's `attribute_not_exists(pk)` condition stops a second copy, even one arriving at the same moment.
  - A repeat returns the saved recipe. A repeat with different content gets a 409 pointing at it.
  - Separately, a new recipe identical to one the author already has (ignoring case and spacing) is refused with a 409 and its ID. This reads the author's recipes through `byAuthor`.
  - Comments: the same text from the same person on the same recipe within 10 minutes returns the comment already saved. Comment IDs start with a timestamp, so only the newest comments are read.
  - This was added after a recipe was saved three times on 2026-11-10: the server was starting up (2 seconds), and Publish was tapped three times.
- **Steps are `{text, photoId?}`, and old recipes still read.** Recipes saved before photos hold plain strings. `step_list()` in `photos.py` reads each as `{text}`, and they're rewritten in the new shape only when next saved, so plain page views never cause writes (the same approach as multi-family sharing).
- **A photo's item lives under its owner (`USER#<sub>`), not under the recipe.** The recipe stores only photo IDs. The API looks photos up under the recipe author's key, and whether a viewer may see the recipe is decided first, so no visibility is stored per photo (see "Recipe photos" below).
- **Rate-limit counters expire automatically** through DynamoDB TTL, at no cost.
- **Unattached photo items expire the same way.** A `PHOTO` item has a TTL `expiresAt` two days out until a recipe save attaches it, which removes the TTL.
- **Retention.** The table and the Cognito user pool use `RemovalPolicy.RETAIN`: deleting the stack, or a change that would replace them, leaves the real data in place. Everything else is rebuildable and is deleted with the stack.
- **Backups.** The table has point-in-time recovery (any second of the last 35 days, about 5 minutes behind the present) and deletion protection, both set in `infra/recipe_stack.py`. A restore always makes a new table; how to get data back from it is in [operations.md, "Restoring the table"](operations.md#restoring-the-table).

## 4. Security model

**Who can do what** (enforced in `backend/recipe_api/main.py`):

| Action | Allowed for |
|---|---|
| Read public recipes and their comments | Anyone, including signed-out visitors (per-IP rate limit) |
| Read a family recipe | Its author, and members of any family it's shared with. Anyone else gets **404, not 403**, so family recipes can't be discovered by guessing IDs. Members see only their own families' names on it. |
| Read a draft | Only its author. Anyone else gets 404, and it's in no feed. |
| Create a recipe | Any signed-in account. A family recipe must be shared with families you're in (naming them is optional when you're in exactly one). A draft needs only a title; anything shared needs ingredients and steps. Its text must pass the content rules for where it will be shown. A recipe identical to one you already have is refused (409, pointing at it). |
| Edit, delete, or share a recipe (Share to Public / Share to Family) | Its author. Sharing can add only families the author is in now; families they've left can be kept or removed. |
| Comment | Anyone who can see the recipe. Nobody comments on a draft. On a public recipe it must pass every content rule and have no web links; on a family recipe, no crime. |
| Upload a photo | Any signed-in account, up to 30 an hour (the `upload` rate-limit bucket). Only a photo's uploader can see it until it has passed the check. |
| Add or remove a recipe's photos | Its author, as part of saving the recipe. A photo must be the author's own, not rejected, fully uploaded, and not on another recipe. |
| See a recipe's photos | Whoever can see the recipe, once a photo is `ready` |
| Delete a comment | The comment's author, or the recipe's author |
| Rename a family, make a new invite code, remove a member | The family owner. Removing a member also replaces the invite code in the same transaction, so they can't rejoin with the code they had. Family names are checked for crime and web links. |
| Leave a family | Any member. Ownership passes to the longest-standing member, and the last one out deletes the family. |
| See a family's invite code | The owner only (the API returns `null` to everyone else) |

**Layers of protection:**

- **Authentication** is done by Cognito and checked by API Gateway before any code runs. The API also refuses requests without claims, in case a route were ever misconfigured, and a test checks that only `/public/*` routes skip sign-in.
- **Passwords** are handled entirely by Cognito, which stores them in a one-way protected form. The policy is at least 10 characters with lowercase, uppercase and a digit. Cognito's `prevent_user_existence_errors` keeps sign-in errors from revealing whether an email has an account. Tokens: ID and access tokens last 1 hour, refresh tokens 30 days. Signing out revokes the refresh token.
- **Token storage.** Tokens go in `sessionStorage` (cleared when the tab closes) unless "Keep me signed in" is ticked, which uses `localStorage`. These are readable by JavaScript, so the site depends on blocking XSS, below. The service worker's file copies never include tokens or API data: it only handles the site's own files (tested in `backend/tests/service_worker.test.js`).
- **XSS defense.** All user text is inserted with `textContent` (the `h()` helper), never as HTML. The Content Security Policy allows scripts and styles only from the site itself, with no inline scripts or styles. That's also why the copy fallback uses a CSS class rather than inline styles.
- **Security headers** (CloudFront response headers policy): CSP; `X-Content-Type-Options: nosniff`; `X-Frame-Options: DENY` plus `frame-ancestors 'none'` against clickjacking; `Referrer-Policy: strict-origin-when-cross-origin`; HSTS for one year, including subdomains.
- **CORS** allows only `https://familyfoodiebook.com`.
- **Input validation**: every request body is a pydantic model with length limits. Appearance preferences reject unknown fields, and colors must be `#rrggbb`, which stops CSS injection through saved colors.
- **Injection.**
  - There's no SQL, so classic SQL injection can't happen.
  - DynamoDB's equivalent is prevented the same way parameterized SQL prevents it: every expression (`KeyConditionExpression`, `UpdateExpression`, `ConditionExpression`…) is fixed text. User input reaches DynamoDB only as `:placeholder` values or through boto3's `Key()`/`Attr()` helpers, never inside the expression.
  - IDs from the URL go only into key values with a fixed prefix (`RECIPE#…`), so a crafted ID can only miss.
  - Pydantic's type checks reject a JSON object where a string is expected, so MongoDB-style operator tricks like `{"$ne": null}` don't apply.
  - There's no shell, `eval` or `pickle` in the code that runs in AWS.
- **Content rules** (`backend/recipe_api/moderation.py`, one Amazon Bedrock guardrail):
  - **Public recipes and display names** must pass every filter: hate, insults, sexual content, violence, crime ("misconduct"), and AWS's profanity list. They also can't contain web links, which are found in code. This applies when a recipe is published, edited while public or moved to Public, and when someone signs up or renames themselves.
  - **Comments on public recipes** get the same rules as public recipes (every filter, no links), because signed-out visitors can read them.
  - **Family names** are checked for crime and can't contain links (the join page shows the name to anyone with the code).
  - **Family recipes, drafts and comments on family recipes** are checked for crime only.
  - **One guardrail call per save**: the two levels differ only in which of its findings count.
  - **If the check fails**, public text is refused for now (503, "try again in a minute") and private text is saved unchecked, so an outage can't put unchecked text in public or stop family use. Both cases are logged.
  - **Refusals are logged by rule only, never with the text.** A sign-up name that breaks the rules becomes "Home cook".
  - **Classic tier**, so text never leaves us-east-2. The settings were tried before use: see [operations.md §4](operations.md#content-rules-the-guardrail).
- **Automated scanning on every pipeline run** (Test stage, before approval). See [operations.md §3](operations.md#3-run-the-tests).
  - **pip-audit** checks the packages that ship in the Lambda against known-vulnerability databases.
  - **bandit** checks the production Python for risky patterns.
  - A finding fails the run.
- **Least privilege**:
  - The Lambda can only read and write its own table, call its own content guardrail, and sign links for the `photos/` and `checked/` parts of the media bucket. It can't write `checked/` files.
  - The PhotoCheck Lambda can read and delete uploads under `photos/`, write, untag and delete checked copies under `checked/`, read and update `PHOTO` items, and call Rekognition's `DetectModerationLabels`, nothing else.
  - The S3 buckets are private and require TLS.
  - In the pipeline, the Synth stage can only assume CDK's read-only *lookup* role. Only the Deploy stage, after approval, can assume the deploy roles.
- **Privacy**: "follow device location" stores only `north` or `south`, never coordinates. The API refuses any latitude or longitude field.

### Recipe photos

Photos go from the browser straight to S3, so the image bytes never pass through the API or Lambda. The design is in [the spec](superpowers/specs/2026-12-05-recipe-photos-design.md).

```mermaid
sequenceDiagram
  participant B as Browser
  participant A as API (Lambda)
  participant M as S3 (media bucket)
  participant P as PhotoCheck (Lambda)
  participant R as Rekognition
  participant D as DynamoDB

  B->>B: shrink to 1600 px max (thumbnail 400), re-encode as JPEG (drops EXIF and location)
  B->>A: POST /photos (type, width, height)
  A->>D: PHOTO item, status pending, TTL 2 days
  A-->>B: presigned POST for full and thumb
  B->>M: upload thumb, then full (state=unattached)
  M->>P: ObjectCreated for photos/<user>/<id>/full
  P->>D: read the PHOTO item (not pending: delete the upload, stop)
  P->>R: DetectModerationLabels (min confidence 80)
  P->>M: ready: copy the checked bytes to checked/<user>/<id>/
  P->>D: status ready or rejected
  P->>M: delete the uploads (rejected: and any checked copies)
  B->>A: GET /photos/<id> until it is ready
  B->>A: save the recipe with its photo IDs
  A->>M: untag the files (no longer unattached)
  A->>D: set recipeId, remove the TTL
```

- **Where they live.** A private S3 media bucket (`MediaBucket`): all public access blocked, TLS required, **RETAIN on stack delete**. Uploads are `photos/<userId>/<photoId>/full` and `/thumb`; an approved photo's checked copies are `checked/<userId>/<photoId>/full` and `/thumb`. The browser never gets a bucket address to browse; it gets presigned links.
- **Uploads** are a presigned POST whose policy pins the exact key, `image/jpeg`, a size cap (3 MB full, 400 KB thumbnail) and the `state=unattached` tag, so an upload can only be what the API agreed to, and never a `checked/` key. It's valid for 5 minutes, and S3 lets it be used again in that time, which is why only checked copies are shown (below).
- **Downloads** are presigned GET links, valid for 1 hour, signed fresh on every read. A `ready` photo's links are to its checked copies, for everyone. The recipe's other viewers get no link before then; the uploader may preview their own pending upload's thumbnail.
- **JPEG only.** Rekognition reads only JPEG and PNG, so the browser re-encodes everything as JPEG. That also drops EXIF, including GPS location, before anything is uploaded. The Lambda checks the file's first bytes too, and doesn't trust the declared type.
- **The check** (`backend/photo_check/check.py`) runs on the `full` file landing (the thumbnail is uploaded first, and the Lambda waits briefly for it). Both images go to Rekognition; any of Explicit, Non-Explicit Nudity of Intimate parts and Kissing, Violence, Visually Disturbing or Hate Symbols at 80% confidence or more rejects the photo and deletes both files, and so does an image Rekognition can't read. Alcohol, tobacco and gambling are allowed. An approved photo's exact checked bytes (read once, never re-read) are copied to `checked/`, then the uploads are deleted. The check reads the `PHOTO` item first: if it's no longer `pending` (an upload with a reused link), the new file is deleted without a Rekognition call. **It fails closed:** on any other error the item stays `pending`, Lambda retries, and a photo is never marked `ready` unchecked. The page shows "Checking…" until the status changes. A `PhotoCheckErrors` CloudWatch alarm goes off when it fails (see operations.md).
- **Cleaning up.** An uploaded file and a checked copy carry the tag `state=unattached`, and a bucket lifecycle rule deletes tagged files after 2 days; the `PHOTO` item's TTL goes at the same time. Saving a recipe attaches its photos: the item gets a `recipeId`, loses its TTL, and the tag is removed from its files (a copy the check makes later sees the `recipeId` and untags itself). If that save then fails, the photos are put back (detached). Photos are deleted when their step or recipe is deleted.
- **Who can see them.** The same people who can see the recipe. Nothing is stored per photo; the recipe's own visibility check decides first, and photos are then signed for that viewer. Feeds and cards get only the cover's thumbnail.
- **Swapping the checker.** Rekognition is used in one function, `detect_labels()`. If it turns out to be unavailable on the plan, switching to the Bedrock guardrail changes only that function and its IAM statement.

## 5. Rate limiting (two layers)

| Layer | Where | Limit | Protects against |
|---|---|---|---|
| Overall throttle | API Gateway stage | 50 requests/second steady, 100 burst, shared by everyone | Runaway cost and floods. Requests over the limit are rejected before reaching Lambda. |
| Per account | Lambda (`ratelimit.py`) | Reads 120/min, writes 30/min, comments 10/min, photo uploads 30/hour | One account spamming comments, writes or uploads |
| Per IP (signed out) | Lambda | 60/min for public reads | Scraping the public feed |

How the per-account limits work: each request does one atomic DynamoDB `UpdateItem … ADD count 1` on the counter item for the current one-minute window. Atomic means simultaneous Lambda invocations can't double-count or miss a request. Over the limit, the API returns **429** with a `Retry-After` header plus `X-RateLimit-Limit` and `X-RateLimit-Remaining`. CORS exposes these headers so the site can show "please wait N seconds".

The trade-off: a fixed window lets someone send up to 2× the limit across a window boundary, and every request costs one small DynamoDB write. Both are fine at this scale. A sliding window or token bucket would be more precise for more reads and writes.

## 6. Frontend architecture

Plain HTML, CSS and JavaScript, as the owner asked: no framework, no bundler, no build step. The files CloudFront serves are exactly the files in `frontend/`.

- **Routing** uses the URL hash (`#/`, `#/recipe/<id>`, `#/family/<id>`, `#/join/<code>` …). Hash routes never reach the server, so S3 and CloudFront don't need rewrite rules, and any link can be bookmarked or shared.
- **One file of views** (`app.js`): each page is a function that loads data with `api()` and calls `render()`. Pages are built with a tiny `h(tag, attributes, children)` helper that sets text safely.
- **Stale-page protection.** Each navigation bumps a counter (`routeSeq`). A data load that finishes after you've already moved to another page is dropped, so a slow page can't draw over a newer one.
- **Theming** (`theme.js`) runs in `<head>` before the page draws, so there's no flash of the wrong theme. Palettes are CSS variables keyed on `data-season` and `data-mode` attributes on `<html>`. Custom accent colors are nudged until they meet WCAG's 3:1 contrast minimum.
- **Cookbook styles.** Members choose how the site looks: **Bound book** (the default), **Family binder**, **Recipe box**, or **Legacy** (the original look).
  - `styles.css` is still the whole Legacy look. Each heirloom style is one file in `styles/`, linked on every page, with its rules scoped to `html[data-style="…"]`. `theme.js` sets `data-style` before the page draws, so changing style is changing one attribute, with no flash (decision 24).
  - A few extra elements in `app.js` (the recipe's `.recipe-sheet` wrapper, a chapter line, "From the kitchen of …") are hidden in Legacy; each style shows what it needs.
  - Fonts are self-hosted (the CSP allows nothing else) and downloaded only for the style in use. The service worker saves each the first time it's used.
  - The style is saved with the other preferences and stays empty until chosen (shown as the book). That's how members from before 2026-12-01 who haven't picked one get a one-time "new look" note.
- **Confirmations** use the site's own `<dialog>` (`confirmDialog`), not the browser's `confirm()`.
- **Installable app (PWA).** `manifest.json` lets phones and computers install the site with its own icon, opening full screen, with no app store involved. `sw.js`, a service worker, keeps copies of the site's own files, so the installed app opens without a connection.
  - It goes to the network first and uses its copies only when that fails, so deploys still show up on the next load.
  - It never handles API or sign-in requests, so recipes and tokens are never stored by it.
  - Offline, the app keeps you signed in and says pages will load when you're back. They do, by themselves.
  - Reading recipes offline would need the API's answers saved per account and wiped on sign-out. That's deliberately not built (decision 19).
- **Accessibility**: semantic headings and landmarks, focus-visible outlines, a disclosure-pattern account menu (Escape closes it), live regions for status messages, reduced-motion support, and keyboard-reachable cards (a "stretched link" keeps one link per card).

## 7. CI/CD

```mermaid
flowchart LR
  P[push to main] --> S[Source<br/>GitHub via CodeConnections]
  S --> T[Test<br/>pytest, 121 tests]
  T --> Y[Synth<br/>cdk synth + cdk diff]
  Y --> A{Manual approval}
  A -->|approved| D[Deploy<br/>cdk deploy of the exact Synth output]
```

- **Pipeline V2, QUEUED mode**: runs happen one at a time, in push order.
- **Deploy uses the Synth stage's cloud assembly**, so what's deployed is exactly what was diffed and approved. Nothing is rebuilt between approval and deploy.
- **Permission split**: Synth may assume only the read-only lookup role (enough for `cdk diff`). Deploy may assume the deploy, file-publishing and lookup roles. No stage has broad permissions of its own.
- **ARM build image** (`amazonlinux-aarch64-standard:4.0`), matching the Lambda's architecture, so the Python wheels bundled in Synth are the right ones.
- **The pipeline doesn't update itself.** Changes to `infra/pipeline_stack.py` need a manual `cdk deploy RecipeBookPipeline`.

## 8. Custom domain

- **Domain**: `familyfoodiebook.com`, registered outside AWS, with DNS in a Route 53 hosted zone (nameservers set at the registrar).
- **Certificate**: one ACM certificate in **us-east-1** (CloudFront only accepts certificates from there) for the apex domain and `www`, validated by DNS. The two `_…acm-validations.aws` CNAME records in the zone must stay; they're what let ACM renew the certificate automatically.
- **CloudFront** answers for both names. A **CloudFront Function** returns a 301 redirect for anything that isn't exactly `familyfoodiebook.com`, keeping the path and query string. That covers `www.` and the default `*.cloudfront.net` name.
- **Route 53** A and AAAA alias records point both names at the distribution.
- **Configuration** is in `infra/cdk.json` (`context.domain`). Without it, the stack still deploys and uses the CloudFront address.
- **Mail**: `support@familyfoodiebook.com` is received by **SES in us-east-2** (MX record), stored in a private S3 bucket and forwarded by a small Lambda to the owner's inbox, whose address is kept in Parameter Store. Any other address at the domain is rejected. The domain identity (DKIM, `mail.` MAIL FROM), SPF and DMARC (`p=none`) it needs are also the groundwork for sending the site's own email through SES later. Details: [operations.md §7](operations.md#7-support-email-supportfamilyfoodiebookcom).

## 9. Costs

Approximate, at today's small scale. Check the AWS pricing pages for exact figures:

| Item | Cost driver | Rough idle/low-traffic cost |
|---|---|---|
| Route 53 hosted zone | $0.50 per zone per month, plus queries | ≈ $0.50/month |
| DynamoDB | Per request (on-demand) and per GB stored | Cents |
| Lambda | Per request and per GB-second (ARM) | Within the free allowance |
| API Gateway HTTP API | Per million requests | Cents |
| CloudFront | Data transfer and requests | Within the always-free allowance |
| Cognito (Lite) | Monthly active users | Free at this scale |
| CodePipeline / CodeBuild | Per active pipeline, per build minute | Small; only when you push |
| ACM certificate | Free | $0 |
| Recipe photos (S3 media bucket, Rekognition, PhotoCheck Lambda) | S3 storage and requests; Rekognition per image checked (two images per photo; see the Rekognition pricing page for the current rate); Lambda per check | Cents at family scale. Storage grows with photos and is never expired once a photo is in a recipe. |
| SES (support@ receiving and forwarding) | $0.10 per 1,000 received plus $0.09 per 1,000 256 KB chunks; $0.10 per 1,000 forwarded | Cents |
| Weekly metrics email | Logs Insights per GB scanned (a week of access logs is far below 1 GB); one Lambda run, one table scan and one email a week | A fraction of a cent per week |
| Domain registration | Paid to the outside registrar | Yearly |

The project's Free plan credits ($119.71 remaining, plan expiring 2027-04-20) cover this. See AWS Settings → Billing for the current state.

## 10. Decision log

A record of the less obvious choices, so future changes start from the reasoning, not just the result.

| # | Decision | Why | Revisit when |
|---|---|---|---|
| 1 | The site's own sign-in pages, not Cognito's hosted login page | The owner wanted pages styled like the site. The browser calls the Cognito API directly. | You add social login (Google/Apple), which is easier with the hosted page. |
| 2 | `USER_PASSWORD_AUTH` sign-in method | Simple, with no SRP math in the browser. The password goes over HTTPS straight to Cognito. | You want the password to never leave the browser: switch to `USER_SRP_AUTH`. |
| 3 | ID token (not access token) sent to the API | It carries `email` and `name`, which profile creation uses, and the API Gateway authorizer accepts it. | You add OAuth scopes. |
| 4 | Single DynamoDB table | Few, known access patterns; cheapest and fastest; transactions span item types. | Many ad-hoc queries or reporting are needed: add an analytics export rather than changing the main table. |
| 5 | Up to 10 families per account | Keeps the Home feed to ≤ 11 queries per load. The limit is enforced inside the transaction. | People hit it. |
| 6 | Publishing *moves* a recipe (family → public) instead of copying it. "Share to Public" still works this way; a recipe is either public or shared with some families. | Comments stay in one place, with no duplicate to keep in sync. | People want both versions. |
| 7 | Hash routing | No server-side rewrite rules needed on S3 and CloudFront. | You need search-engine-friendly URLs for public recipes (pre-render or add rewrites). |
| 8 | No frontend framework or build | The owner's choice; fewer moving parts and dependencies to update. | The UI grows a lot. A small framework plus a bundler would then pay off. |
| 9 | CloudFront Function for redirects | Lambda@Edge isn't allowed in this project; CloudFront Functions are cheaper anyway. | Never, for redirects. |
| 10 | Certificate made with the CLI, outside the stack | CloudFormation is denied in us-east-1 for this project. | The project's policies change. |
| 11 | CodePipeline instead of GitHub Actions | Creating an IAM OIDC provider is denied. There are also no AWS keys in GitHub. | Never needed. |
| 12 | Manual approval before every deploy | The owner reviews every change. The diff is printed in the Synth log. | You add a staging environment and automatic checks. |
| 13 | RETAIN on the table and user pool | Real accounts and recipes must survive mistakes. | Never, for production data. |
| 14 | A local stand-in for Cognito (SQLite) instead of a cloud test pool | It works offline and costs nothing. It speaks the same API shapes, so the site code is unchanged. | You need a feature the stand-in doesn't fake (MFA, for example). |
| 15 | Lambda bundling with pip platform wheels instead of Docker | No Docker on the development PC. pip downloads Linux ARM64 wheels directly. Docker is the fallback. | A dependency without prebuilt wheels is added. |
| 16 | support@ received by SES and forwarded by a Lambda, instead of a free forwarding service or a hosted mailbox | Privacy and deletion requests stay with AWS, the only processor the Privacy Policy names. It costs cents, it's all in CDK, and it lays the groundwork for sending through SES. The trade-off: replies come from the inbox's own address, not support@. | You need to reply as support@ (add a sending path after SES production access), or want a real shared mailbox. |
| 17 | One `SHARE` item per family a recipe is shared with, holding no recipe data, rather than a copy of the recipe per family | One recipe, one set of comments, edits in one place. The price is one extra batched read per family feed. | Feeds get slow at large sizes: copy the card fields (title, author, date) onto `SHARE` items. |
| 18 | A `byAuthor` index on existing attributes, rather than per-author link items | DynamoDB indexes existing recipes automatically; link items would have needed a one-off backfill run against production. Comments ride along, filtered out. | You need "my comments" too (it's already indexed), or the index grows costly. |
| 19 | An installable web app (PWA) whose service worker saves only the site's own files, network first, rather than a store app, or saving recipes for offline reading | Works on Android, iPhone and computers today from the same code, with no Mac, store fees or review. Deploys show up on the next load, and no account data is stored on devices. The price: no recipes offline, and no lock-screen timer alarms on iPhone. | People want recipes offline (save API answers per account, cleared on sign-out), or lock-screen alarms or store listings (wrap the app with Capacitor). |
| 20 | Drafts saved to the account, as recipes with `visibility = draft`, rather than auto-saved in the browser | A draft started on a phone is there on a laptop, and survives clearing browser data. It reuses the recipe item, routes and author index, so nothing in the infrastructure changed. The price: a draft is saved only when you press the button. | People lose half-typed recipes by closing the tab: add a browser auto-save on top. |
| 21 | Content rules from one Amazon Bedrock guardrail (classic tier), with public and private levels decided in the API, rather than a word list or two guardrails | The owner's choice. It understands context (all 22 cooking phrases tried, such as "kill the heat", passed; all 7 harmful samples were blocked) and costs fractions of a cent per save. One guardrail means one call per save. Classic tier keeps text in this Region. If the check is down, public text waits and family text is saved. | Ordinary recipes get refused (lower that filter's strength), or the site gets busy enough to hit the guardrail's quota. |
| 22 | Duplicate submissions stopped by a per-form ID that becomes the recipe ID (uuid5), plus an identical-content check, rather than only disabling the button | Disabling the button can't stop a retry after a dropped connection or a second tab. A deterministic ID makes the database's own `attribute_not_exists` condition the referee, so even simultaneous copies save once. | People want deliberate copies of a recipe (add a "Duplicate" button that changes the title). |
| 23 | Visitors counted as distinct IPs in the API access logs the site already keeps, in a weekly email of totals only, rather than an analytics service | No cookies, no third-party script, no CSP change, and nothing about anyone leaves AWS. The Privacy Policy says so. The price: it's an estimate (shared networks count once), and only visits that load the app are seen. | You need page-level or referrer numbers: count them from CloudFront logs, still as totals. |
| 24 | Cookbook styles as one file per style, all linked on every page and scoped by `data-style`, rather than one stylesheet for all styles, swapping a single file in and out, or different page layouts per style | The owner's choice of a file per style: each reads on its own, which suits learning from it. Linking all three means no flash of the wrong look while a file loads, and Appearance can preview every style at once. The price is about 10-20 KB of extra CSS on a first visit and some repeated rules. Fonts still download only for the style in use. Legacy is checked unchanged with a layout fingerprint. | You add many more styles (the unused CSS grows), or a style needs a different page layout rather than a different look. |
| 25 | Photos uploaded straight to a private S3 bucket with presigned POSTs, checked by Rekognition in a Lambda, and shown with presigned GET links; JPEG only; one photo per step plus a cover | The owner's goal was a recipe that guides you step by step. Direct upload keeps image bytes out of the API (size limits, cost). Presigned links mean no public bucket, so a family recipe's photos stay family-only. Rekognition reads only JPEG and PNG, so JPEG for everything also lets the browser strip location data. Fails closed, so nothing unchecked is shown. The price: the browser must resize (no server-side processing), and a photo shows "Checking…" for a few seconds. | Photos need editing or other formats (add server-side processing), or Rekognition isn't available on the plan (swap `detect_labels()`). |

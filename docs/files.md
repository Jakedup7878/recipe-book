# File-by-file reference

Every file in the repository: **what it is**, **what it does**, and **why it's built that way**. The files are grouped by folder, in the order a request touches them: website, API, local development, infrastructure, pipeline, project files.

For the big picture, read [architecture.md](architecture.md) first.

---

## `frontend/`: the website

These files are uploaded to S3 exactly as they are and served by CloudFront. There's no build step, so what's in the folder is what's in production.

### `frontend/index.html`
**What:** The app's page. It has a header (the brand link and an empty `<nav id="nav">`), a notice bar, an empty `<main id="view">` that the app fills in, and a footer nav with the Privacy Policy and Terms of Service links. It links the favicon files, `styles.css`, the three cookbook-style files in `styles/`, and the two scripts.

**Why:**
- **One page with hash routing** means S3 and CloudFront never need rewrite rules, and any `#/…` link can be bookmarked.
- **`theme.js` loads without `defer`** in `<head>` on purpose: it applies your saved season, dark mode and cookbook style *before the first paint*, so there's no flash of the wrong colors. `app.js` is deferred so it runs after the page is parsed.
- **All three style files load on every page, right after `styles.css`.** Each applies only when `<html>` carries its `data-style`, so switching style is changing one attribute, with no file to fetch and no flash. `privacy.html` and `terms.html` link them too. `test_frontend.py` checks the order.
- **The nav is an empty container** because what's in it depends on whether you're signed in, and `app.js` fills it. The footer is the same except for the two **policy links, which are plain HTML**, so they're there before the script runs. The `#footer-links` span (`display: contents` in the CSS) holds the one dynamic link, Appearance, for signed-out visitors.
- **The three icon links** (`favicon.ico`, `favicon.svg`, `apple-touch-icon.png`) cover old browsers, modern browsers and iPhone home screens. The `.ico` also answers the request every browser makes to `/favicon.ico` on its own. Without it, the private S3 bucket answered 403.
- **`<meta name="theme-color">`** colors the phone browser's toolbar. `theme.js` updates it to match the season.
- **`<link rel="manifest">`** points at `manifest.json`, which makes the site installable as an app. `apple-mobile-web-app-title` gives the iPhone Home Screen icon the short name "Foodie Book".

### `frontend/app.js`
**What:** The whole single-page app, about 1,300 lines in one script. In order:
- the **DOM helper** `h()`;
- `render()`, notices, and **`confirmDialog()`** (the site-styled confirmation);
- **auth** against the Cognito API: sign up, confirm, sign in, refresh, revoke, forgot password; plus token storage;
- the **API client** `api()`, with rate-limit and stale-page handling;
- the **nav and account menu**;
- **pages**: Home feed, My recipes, recipe page, recipe form, families list, family page, invite page, profile, appearance, and the auth pages;
- the **router**.

**Why it's built this way:**
- **No framework, as the owner asked.** A tiny `h(tag, attrs, …children)` helper builds elements and *always* sets text with `textContent`. User-written text can never become HTML, which is the main XSS defense, and it's why the strict Content Security Policy works without `unsafe-inline`.
- **`render()` filters `null`/`false`.** `replaceChildren(null)` prints the word "null". That was the "null on the Family page" bug.
- **Talking to Cognito directly** (`cognito(action, body)` posts JSON with an `X-Amz-Target` header). This is Cognito's public user-pool API, which is how the site can have its own sign-in pages. `AUTH_MESSAGES` turns Cognito error codes into plain-English messages.
- **Token storage (`tokenStore`)**: `sessionStorage` by default, cleared when the tab closes; `localStorage` only with "Keep me signed in". Tokens refresh automatically shortly before they expire, and signing out revokes the refresh token in the background.
- **`api()`** adds the ID token, turns `429` into a "wait N seconds" message using `Retry-After`, signs you out on `401`, and drops data loads for pages you've left (`routeSeq` / `StaleRoute`). That last part fixed a race where a slow page could draw over a newer one.
- **Offline** (`NetworkError`): a request that can't reach the server says so in plain words ("You're offline…") instead of the browser's "Failed to fetch".
  - A token refresh that fails for that reason **keeps the saved sign-in**. Before, being offline more than an hour after signing in signed you out.
  - A page that couldn't load says it will load by itself, and does when the browser fires `online`, since an installed app has no reload button.
  - Only failed *page loads* (`pageLoadFailed`, set in `route()`) do this. A save that failed offline leaves its form, and what was typed, alone.
- **"Install the app"** (footer):
  - On Chrome, Edge and Android it opens the browser's saved `beforeinstallprompt` prompt.
  - On iPhone and iPad, which have no prompt, it opens a dialog explaining Share → Add to Home Screen. It's an info-only `confirmDialog()` (`cancelLabel: null` leaves out Cancel).
  - It's hidden where neither applies, and once the app is installed.
- **`start()` registers `sw.js`** after the first page has drawn, so it never slows the first load.
- **Saves can't be pressed twice** (`whileSaving()`): the buttons are disabled and the pressed one says "Saving…" until the server answers. Used by the recipe form, Post comment and Create family.
  - The recipe form also sends a `submissionId` (`newSubmissionId()`, made once per form), so the server saves a repeat or retry only once.
  - If the server answers 409 with a `recipeId` (already saved, or an identical recipe), the form opens that recipe with the server's message.
  - `api()` errors carry `status` and the response body (`data`) for cases like this.
- **Content-rule refusals** come back as ordinary 400 messages ("This recipe can't be public: …"), shown in the notice bar with the form left as typed. After sign-in, a sign-up name the server refused isn't sent again; the account keeps "Home cook".
- **`PASSWORD_RULES`** mirrors the Cognito password policy, so the sign-up form can show a live checklist before submitting. It's kept in sync by hand with `infra/recipe_stack.py` and `backend/local_cognito.py`, with comments pointing to each other.
- **`confirmDialog()`** uses a modal `<dialog>` (focus stays inside, the page behind is inert). Every way of closing it reports the answer immediately, because the browser's own `close` event can be delayed in background tabs. Destructive dialogs put focus on Cancel.
- **The account menu is a disclosure** (a button plus a list of links), not an ARIA "menu", so Tab and Enter work like the rest of the page.
- **Families**: `myFamilies` caches your families for the page being shown, `namesOf()` maps IDs to names for badges, `familyList()` turns a recipe's `familyIds` into words ("The Washingtons and 2 more"), and `MAX_FAMILIES` mirrors the backend's limit.
- **Sharing** (`recipeView`): your own recipe shows a "Who can see this" panel with **Share to Public** and **Share to Family**.
  - Share to Family opens `confirmDialog()` with a `familyPicker()`: styled checkboxes, one per family, with any families you've left listed so they can be unticked.
  - The dialog's `content` option takes a function that receives the confirm button, so the picker can keep its label ("Share with 2 families") and disabled state in step with the ticks.
  - The recipe form reuses the same picker under a Public / Family-only choice.
- **My recipes** (`#/mine`) lists your drafts (when you have any), then your family-only recipes, then all of them, from `GET /me/recipes`.
- **Drafts**: the recipe form has **Save as draft** beside **Publish recipe**, for a new recipe or one that's still a draft.
  - It's a plain button, not a submit button, so the form's `required` fields don't block it. Only the title is checked (`reportValidity()`).
  - `save()` ignores a second click while the first save is on its way, so a double click can't save two copies.
  - A draft's page shows a Draft badge and no comments. Once it has ingredients and steps, its "Who can see this" panel offers Share to Public and Share to Family, which publish it.
  - Draft cards have a dashed outline (`recipeCard()` adds `draft-recipe`), and say when they were last saved.
- **Family-only cards are colored** wherever they appear (`recipeCard()` adds `family-recipe`); `recipeSection(..., { family: true })` colors a section's heading to match.
- **Hooks for the cookbook styles.** `recipeView` wraps the recipe in `article.recipe-sheet` and adds a chapter line ("Family recipe", "Public recipe" or "Draft") and "From the kitchen of *author*". `recipeCard` adds the kitchen line, and a description of 160 characters or fewer gets `data-short` (only those become the binder's handwritten note). `styles.css` hides all of these, so Legacy is unchanged.
- **The style picker** is Appearance's first section: one `button.style-tile` per style, Legacy last. Each holds a small preview (`.style-swatch[data-swatch="…"]`) drawn by that style's own file. The preview uses `data-swatch`, not `data-style`, because style rules mean "inside a page of this style": a preview carrying `data-style` would also match the page's own style. Being real buttons, the tiles work with Tab, Enter and Space, and `aria-pressed` marks the chosen one. "Reset to defaults" saves `style: "book"`, which counts as a choice.
- **The one-time "new look" note** (`showStyleNoteIfNeeded()`, run at the end of `loadMe()` and in `signOut()`) sits under the notice bar for members from before the cookbook styles who haven't picked one (`Theme.needsStyleNote(me)`). "Got it" saves the style being shown. `savePreferences()` copies what it saves into `me` straight away, so picking a style hides the note before the save lands.
- **Invite links** are `#/join/<code>`. Signed-out visitors go to sign-in first and come back afterwards (`returnTo` in `sessionStorage`). The join form also accepts a pasted link.
- **Copy to clipboard** tries the Clipboard API, then falls back to copying from a hidden text field. Some in-app browsers block the Clipboard API.
- **The location feature** only ever stores `north` or `south`. It re-checks quietly when the app opens, and the permission prompt appears only when you turn it on.
- **Sign-up agreement checkboxes**: two required boxes, "I'm 13 or older and agree to the Terms of Service" and "I've read the Privacy Policy". They're separate because the Terms are an agreement and the Privacy Policy is a notice. `required` makes the browser stop the form. The submit handler checks again with the site's own error message, before calling Cognito. `policyLink()` opens each document in a new tab, so the half-filled form isn't lost, and adds "(opens in a new tab)" for screen readers.

- **Recipe photos in `app.js`.** The recipe form edits steps one at a time: one box per step with **Add photo**, move up / down, and remove, plus a cover photo and **+ Add step**. Pasting several lines into a step splits them into steps (`splitPastedSteps()` in `photos.js`). A chosen photo shows at once with a "Checking…" badge, polled from `GET /photos/<id>` until it's ready or "This photo isn't allowed". The recipe page shows the cover at the top and each step's photo under its text; tapping a photo opens it full-size in a `<dialog>`. Cards show the cover's thumbnail. Photo alt text names the step (`stepAlt()`).

### `frontend/photos.js`
**What:** The browser side of photo uploads, loaded with `defer` before `app.js` and exposed as `window.RecipePhotos`. `prepare(file)` reads the picked file, turns it upright, shrinks it (longest side 1600 px, thumbnail 400 px) and encodes both as JPEG on a canvas. `upload()` sends one image to its presigned S3 ticket (signed fields first, the file last, with progress); `app.js` asks `POST /photos` for the ticket and sends the thumbnail, then the full image. Also `fitWithin()`, `splitPastedSteps()` and `stepAlt()`.

**Why:**
- **Resizing in the browser** keeps uploads small and fast and needs no image code on the server.
- **Redrawing on a canvas drops EXIF**, including GPS location, so nothing about where a photo was taken is uploaded.
- **JPEG for everything**, because the photo check (Rekognition) reads only JPEG and PNG, and one type keeps the upload ticket simple.
- **Limits match the API's signed tickets** (3 MB full, 400 KB thumbnail); S3 refuses more. Tested by `backend/tests/photos.test.js`.

### `frontend/theme.js`
**What:** The seasonal theme engine, exposed as `window.RecipeTheme`. It reads and saves appearance preferences (in `localStorage`, and in the account when signed in), works out "auto" season from the date and hemisphere, applies `data-season`, `data-style`, `data-mode`, `data-font`, `data-text-size` and `data-decorations` to `<html>`, handles the location-to-hemisphere lookup, and fixes custom accent colors for contrast.

**Why:**
- **A separate file loaded in `<head>`**, so the theme applies before anything draws (see `index.html`).
- **Palettes are CSS variables in `styles.css`.** The script only sets attributes, so all colors live in one place.
- **Meteorological seasons** (whole months), flipped for the Southern Hemisphere: simple and predictable.
- **WCAG contrast math** (`readableAccent`) nudges a custom accent lighter or darker until it reaches 3:1 against the page background, the WCAG minimum for interface elements. People can pick any color without making the site unreadable.
- **Privacy**: `detectHemisphere()` asks for a *coarse*, cached position and immediately reduces it to `south` or `north`.
- **Every `localStorage` access is in `try/catch`**, so private browsing or blocked storage never breaks the page.
- **The cookbook style** (`STYLES`: `legacy`, `book`, `binder`, `recipe-box`) stays `null` until chosen and is shown as the book (`resolvedStyle()`). Keeping "not chosen" separate from "book" is what lets `needsStyleNote(profile)` find members from before `STYLE_RELEASED_AT` (2026-12-01) who haven't picked one. It compares ISO strings, which works because the profile's `createdAt` is always UTC in the same `+00:00` form. `backend/tests/theme.test.js` runs this file against a fake page.

### `frontend/styles.css`
**What:** All styling, in sections:
- the **season palettes** (light and dark for each of fall, winter, spring and summer) as CSS variables, plus derived variables;
- base typography;
- the **header, account menu and footer**;
- shared components: cards, badges, buttons, forms, notices;
- the recipe, family, auth and appearance pages, including the sign-up agreement checkboxes;
- the **Privacy Policy and Terms of Service** pages (`.legal`);
- the **confirm dialog**;
- the **cookbook-style hooks** (`.recipe-sheet` as `display: contents`, the chapter and kitchen lines hidden), the **style picker** tiles with Legacy's own preview, and the **new-look note**;
- reduced-motion rules.

**Why:**
- **Design tokens as variables** (`--bg`, `--surface`, `--text`, `--accent`…), keyed on `data-season` and `data-mode`. Switching theme is just changing two attributes, and custom accents flow through `color-mix()` to the derived colors (`--accent-soft`, `--accent-border`).
- **No inline styles anywhere**, because the CSP blocks them. That's why, for example, the copy fallback's hidden field uses the `.copy-buffer` class.
- **The "stretched link" pattern** makes whole recipe cards clickable while keeping one real link per card for keyboards and screen readers.
- **A family color (`--family`) per season and mode**, a hue apart from that season's accent (green in fall, plum in winter, teal-blue in spring, berry in summer), checked to at least 4.5:1 contrast for small text on its tinted background. `--family-soft` and `--family-border` are derived from it like the accent ones.
- **Drafts get a dashed outline and no color of their own** (`.draft-recipe`, `.draft-badge`, `.draft-section`), using the existing text and muted colors, so they work in every season and mode without new palette entries.
- **Choice cards (`.choice`)** are real checkboxes and radios with `appearance: none`, drawn larger. They keep keyboard use, focus rings and screen-reader labels for free. The CSS variable `--choice` switches them between the family color and the accent (for Public).
- **Mobile rules**: the nav wraps under the brand, the account menu goes full width, and dialog buttons stretch. Everything was checked at 375 px with no sideways scrolling.
- **`prefers-reduced-motion`** turns off transitions and the dialog's fade-in.
- **`[hidden] { display: none !important }`** stops button `display` rules from un-hiding hidden elements, which was an early bug.
- **This file is still the whole Legacy look.** The cookbook styles are layered on top from `styles/`. Headings use `var(--heading-font, var(--serif))`: unset here, so Legacy keeps its serif, and each style sets its own.
- **Long words wrap** (`overflow-wrap: anywhere` on recipe text, `min-width: 0` on the recipe columns), so one long unbroken word can't widen the page on a phone. This applies in every style, Legacy included; normal recipes look exactly as before.
- **The new-look note's link and button are 44 px tall**, big enough to tap. The site's other buttons stay 40 px so Legacy is unchanged.

### `frontend/styles/book.css`, `frontend/styles/binder.css`, `frontend/styles/recipe-box.css`
**What:** One file per cookbook style: **Bound book** (the default), **Family binder** and **Recipe box**. Each has its `@font-face` rules, then six numbered sections:
1. paper and ink, light and dark;
2. the page around everything (the header as a cloth cover, a vinyl binder or a gingham lid);
3. the recipe page (`.recipe-sheet`): ribbon, ornament and drop cap; punch holes, coffee ring, typewriter lists and a handwritten note; or tape, red rules and lines behind the lists;
4. recipe cards in lists;
5. narrow screens;
6. the style's preview tile in Appearance.

**Why it's built this way:**
- **Every rule that styles the page starts with `html[data-style="…"]`**, so a file does nothing in the other styles, and each file reads on its own. That suits learning from it (the owner's choice); the cost is some repetition between files. (Decision 24 in `architecture.md`.)
- **Paper colors are plain hex** in `--bg`, `--surface`, `--surface-2`, `--text`, `--muted` and `--border`: `theme.js` reads `--bg` to keep custom accent colors readable. The season still supplies `--accent` and `--family`, which the styles use for ink, rules and the ribbon.
- **Contrast was measured** in every style, season and mode: text, muted text, accent and family colors at least 4.5:1. The binder's paper was lightened (`#f8f0de` → `#fbf5e6`) to get there in fall.
- **Decorations** (textures, stains, tape, tilts, ribbon, punch holes, page edges) are under `[data-decorations="on"]`, so "Seasonal decorations → off" removes them and keeps the fonts and colors. "Modern sans" headings still win.
- **Handwriting and typewriter faces are only for short text:** titles, notes, names and ingredients. Steps and comments stay in a readable face.
- **The ❦ ornament is written `"❦\FE0E"`**, which asks for its plain text form. EB Garamond doesn't have it, and some systems would otherwise borrow a colored emoji.
- **The previews** (`.style-swatch[data-swatch="…"]`) use fixed colors, so each looks like its own style whatever the page's style is.

### `frontend/fonts/`
**What:** The eight self-hosted fonts the styles use (`.woff2`, Latin subset, 360,120 bytes in all), each family's license beside them: EB Garamond (regular and italic), IM Fell English (regular and italic), Special Elite, Caveat, and Kalam (400 and 700). All SIL Open Font License except Special Elite (Apache 2.0).

**Why:**
- **Self-hosted** because the Content Security Policy allows fonts only from the site itself, and so no visitor's browser contacts a font service.
- **Downloaded only when used:** a browser fetches a font only when text on the page uses it. A member on the book downloads about 70 KB, the recipe box about 119 KB, the binder about 246 KB, and Legacy nothing. Appearance's previews fetch all three styles' fonts, once.
- `test_frontend.py` checks that these are exactly the approved files, at their exact sizes, with their licenses.

### `frontend/favicon.svg`, `frontend/favicon.ico`, `frontend/apple-touch-icon.png`, `frontend/icon-*.png`
**What:** The site icon, an open cream recipe book with an autumn leaf on the header's rust gradient, in several formats.

**Why:**
- Modern browsers use the SVG, which stays sharp at any size.
- Browsers request `/favicon.ico` on their own, and older ones only understand `.ico`, which holds 16, 32 and 48 px images.
- iOS uses the 180 px PNG for home-screen icons.
- The installed app uses `icon-192.png` and `icon-512.png` (Chrome requires both sizes), plus `icon-maskable-512.png`:
  - Android crops app icons to its own shape (circle, squircle…), so the maskable icon's background fills the whole square;
  - the artwork is shrunk into the central circle Android always keeps.
- The PNGs and `.ico` were rasterized from the same shapes as the SVG, so they all match.

### `frontend/manifest.json`
**What:** The web app manifest: the installed app's name ("Family Foodie Book", "Foodie Book" under the icon), icons, colors, and `"display": "standalone"` (full screen, without the browser's address bar).

**Why:**
- `start_url`, `scope` and `id` are **relative (`./`)**, so the same file works on the live site, on a beta site at another address, and on the local dev server.
- Its colors are the default fall look (`theme_color` matches `index.html`; `background_color` is the page background), so the splash screen blends into the first page. `test_frontend.py` checks both.
- It's named `.json`, not `.webmanifest`, so S3 serves it with a content type every browser accepts.

### `frontend/sw.js`
**What:** The service worker, a script the browser runs in the background for the site. It keeps copies of the site's own files (the `SHELL` list) so the app opens, and the policy pages show, without a connection.

**Why it's built this way:**
- **It only handles page loads and `SHELL` files.** API and sign-in requests, which go to other addresses, are left alone and never stored, and so is everything else. So no recipes, account details or tokens ever end up in its storage. On the local dev server the API shares the site's address, which is why it matches the exact file list rather than "anything from this site".
- **Network first:** it always asks the server, refreshes its copy, and uses the copy only when the network fails. A deploy therefore shows up on the next load, as it did before the app was installable. The alternative, serving the copy first, loads faster but always runs one version behind.
- **Any page load falls back to the saved `index.html` offline.** The app routes by `#hash`, so one page covers every screen.
- **`CACHE` is versioned** (`foodie-shell-v1`). Activating a worker with a new name deletes the old copies. Change it if you remove files from `SHELL`; file *contents* refresh by themselves.
- **Every file in `frontend/` must be in `SHELL`** (except `sw.js` itself), or the installed app would be missing it offline. `test_frontend.py` enforces this. The fonts are the exception, below.
- **Fonts are saved the first time they're used, not up front** (`FONT_CACHE`, `foodie-fonts-v1`). Putting them in `SHELL` would make every visitor download all eight. They're served **cache first**, because a font file never changes. A new `CACHE` version keeps the saved fonts. Offline, a font that was never saved fails like any network failure, and the page uses the next font in the list.

### `frontend/privacy.html`, `frontend/terms.html`
**What:** The Privacy Policy and Terms of Service, served at `/privacy.html` and `/terms.html`. Each starts with a plain-language "short version", then a contents list and numbered sections, and the footer links both. Contact: `support@familyfoodiebook.com`. Minimum age: 13, with a parent's permission under 18. There's no governing-law clause yet, by the owner's choice.

**Why:**
- **Standalone pages, not `#/` routes.** They have stable URLs that search engines, app stores and payment providers (Stripe, for example) can read. They work without JavaScript. Opening them in a new tab from sign-up leaves the form alone. They load `styles.css` and `theme.js` (but not `app.js`), so they still follow the visitor's season and dark mode.
- **Written from what the code actually does**, not a generic template:
  - passwords go only to Cognito (`USER_PASSWORD_AUTH`), never to the API;
  - request logs (IP address, route, status, latency) are kept 30 days;
  - for signed-out visitors, rate-limit counters are kept per IP address, with a 2-minute TTL;
  - there are no cookies, analytics or ads;
  - only `north`/`south` is kept from location;
  - email addresses are never shown to other members;
  - family recipes stay with the family when their author leaves;
  - deleting a recipe deletes its comments.

  - photos are resized and stripped of location data in the browser, checked by Amazon Rekognition, seen only by people who can see the recipe, and deleted with their step or recipe (added 2026-12-05).

  **When one of those changes, update the pages and their "Effective" date**; for example, SES email, account deletion or payments.
- **Account deletion is by email** for now, because there's no self-service option yet. The Privacy Policy promises an answer within 30 days, and that's a manual job until the "delete my account" feature in [plans/monetization.md](plans/monetization.md) is built. The steps, photos included, are in [operations.md](operations.md) §7, *Deleting an account on request*.
- **No inline styles or scripts** (the CSP blocks them), which `test_frontend.py` checks.

---

## `backend/recipe_api/`: the API that runs in Lambda

Only this folder is packaged into the Lambda function.

### `backend/recipe_api/main.py`
**What:** The FastAPI application: models, identity, rate limiting, and every route.
- **Errors**: one JSON shape, `{"message": …}`, for application errors, HTTP errors and validation errors.
- **Models** (pydantic): `Profile`, `Preferences`, `RecipeIn`/`Recipe`, `Sharing`, `Feed`, `Comment`, `Family`, `MyFamilies`, `InvitePreview`, `FamilyRename`… with length limits on every text field. `RecipeIn` still accepts the older one-family `familyId` field, in case a browser has a cached copy of the old app.
- **Identity**: `claims_from()` takes the verified JWT claims API Gateway put in the event. Locally it falls back to the local token verifier, or to an `X-Dev-User` header when local dev headers are enabled.
- **Dependencies**: `Reader`, `Writer` and `Commenter` (signed-in, each with its own rate-limit bucket) and `anonymous` (per-IP limit for public routes).
- **Profiles**: `get_or_create_profile()` creates a profile on first use, with the display name taken from the sign-up `name` claim. It also upgrades old single-family profiles.
- **Recipes**: create, list feeds, **my recipes** (`GET /me/recipes`), get, update, **share** (`PUT /recipes/{id}/sharing`: public, or a set of your families), delete; with visibility and family checks. A recipe can be saved as a **draft** (`visibility: "draft"`), which only its author sees.
- **Comments**: list, add, delete.
- **Families**: create, list mine, invite preview, join, rename, family recipes, leave, rotate the invite code, remove a member (which also rotates the invite code).
- **Photos**: `POST /photos` (a signed upload ticket for the full image and thumbnail) and `GET /photos/{photoId}` (the caller's own photo, for the "Checking…" poll). Recipes take `steps` as `{text, photoId?}` and an optional `coverPhotoId`; `attach_photos()` checks and attaches a save's new photos, and `delete_photos()` removes the ones a save or delete drops.
- **Public routes** for signed-out visitors.
- `handler = Mangum(app)`: the Lambda entry point.

**Why:**
- **FastAPI and pydantic** (the owner's choice) give free, consistent validation. A bad body gets a clear 400 before any logic runs. Response models filter out internal keys like `pk` and `gsi1pk`.
- **API Gateway verifies tokens, not the Lambda.** That's cheaper and faster: invalid requests never invoke the function. The Lambda still refuses a request with no claims, as a safety net. `IN_LAMBDA` makes sure the local-only fallbacks can never apply in AWS.
- **404 instead of 403** for family recipes you can't see, so their IDs can't be probed.
- **`with_current_names()`** does one BatchGetItem per 100 authors, so names stay current without a write fan-out on every rename.
- **Transactions for families.** Membership changes touch several items: the family, the member, the invite code and your profile. They all succeed or all fail. Conditions inside the transaction enforce "not already a member", "fewer than 10 families" and "the code wasn't just changed".
- **`MAX_FAMILIES = 10`** keeps Home to a bounded number of queries.
- **`upgrade_single_family()`** moves old data forward on read, in one conditional update, so no migration job was needed.
- **Sharing has its own route, `PUT /recipes/{id}/sharing`**, so the recipe page's Share buttons don't have to send the whole recipe back. `PUT /recipes/{id}` can still change visibility too, for the edit form. Both go through the same helpers, so the rules live in one place:
  - `chosen_families()` holds the rules: only the author, only your own families (families you've since left may be kept or dropped), at least one, at most 10.
  - `with_sharing()` shapes the recipe item, and holds the draft rules: a draft needs only a title, anything shared must pass `require_complete()` (ingredients and steps), a draft being shared is re-dated to now so it enters the feeds as new, and a shared recipe can't become a draft again.
  - `save_recipe()` writes the recipe and its `SHARE` items in one transaction.
- **`family_feed()` re-reads and re-checks each recipe** behind a family's `SHARE` items. Share items hold no recipe data, so there's nothing to keep in sync on edits, and a leftover share can never leak a recipe.
- **Content rules live in two helpers.** `screen()` turns findings into a refusal (400), a crime message, or, when the check fails, a 503 for public text and a pass for private text. `refuse_links()` refuses web addresses. `screen_recipe()` applies them to every save of a recipe's text, at the level its new visibility needs. Display names are checked in `update_me()`, and sign-up names in `get_or_create_profile()` (`acceptable_name()`).
- **Duplicates.** `create_recipe()` turns a `submissionId` into the recipe ID (`uuid5` with `SUBMISSION_NAMESPACE`, which must never change), returns the saved recipe for a repeat (`resubmitted()`), and refuses a recipe whose `content_key()` matches one the author has (`author_recipes()`). `add_comment()` returns the comment already saved for the same text within `DUPLICATE_COMMENT_SECONDS`. `ApiError` can carry extra fields, such as the `recipeId` a 409 points at.
- **`can_view()`** lets a draft through only for its author. A draft holds no families and no feed key, so the older code would have refused it too, but the rule is written out so it doesn't depend on what else the item holds.
- **`present()`** is the one place recipes are shaped for a viewer: current author names, and `familyIds` trimmed to the viewer's own families unless they wrote the recipe.
- **`recipe_family_ids()`** reads both the new `familyIds` set and the old single `familyId`, so recipes saved before multi-family sharing keep working; they're upgraded the next time they're saved.
- **`batch_get()`** wraps BatchGetItem's 100-key limit and its "unprocessed keys" retry, used by both names and feeds.
- **Docs are off in Lambda** (`docs_url=None`). API Gateway only forwards the listed routes anyway, but `/docs` stays useful locally.

### `backend/recipe_api/moderation.py`
**What:** The content checks. `findings(texts, level)` asks the Amazon Bedrock guardrail (`ApplyGuardrail`) about the text and returns which rules it breaks:
- `"public"` counts every finding: hate, insults, sexual content, violence, crime ("misconduct"), profanity;
- `"private"` counts crime only.

`find_link(texts)` finds web addresses in code, with no AWS call. `describe()` turns findings into words ("hateful content and insults"). A failed check raises `Unavailable`.

**Why:**
- **One guardrail, two levels.** Every check is one call, and the level only decides which findings count. Two guardrails would mean two resources to keep in step.
- **All the text in one block**, split only past 20,000 characters. A guardrail "text unit" is 1,000 characters and the account has a per-second quota of them, so long recipes go in parts.
- **Links in code, not in the guardrail**, so the rule is exact and testable. The bare-domain form is lowercase-only, so a missing space ("the dough.Top with cheese") isn't taken for a link.
- **Fails fast**: two tries at most with short timeouts, since a save waits on it. Main decides what a failure means.
- **A local stand-in.** Without `GUARDRAIL_ID` (tests and the local dev server), the words in `LOCAL_TEST_WORDS` (`testhate`, `testcrime`…) trigger findings, so every code path runs without AWS.

### `backend/recipe_api/photos.py`
**What:** The S3 and `PHOTO` item side of recipe photos: `photo_key()` and `photo_item_key()`, `presign_upload()` (a presigned POST) and `presign_download()` (a 1-hour link), `new_item()`, `attach()`, `detach()` and `delete()`, `view()` and `views_for()` (which photo links a viewer gets), and `step_list()` (which reads old string steps as `{text}`). `main.py` calls these as `photos.<name>(...)`, so local development can swap them.

**Why:**
- **Presigned POST with a pinned policy** (exact key, JPEG, size cap, the `state=unattached` tag), so the browser can upload only what the API agreed to, straight to S3.
- **Attach is idempotent and ordered**: the item is updated first, then the files' tag removed, so a failure leaves files that still expire rather than untagged files nothing would delete. `detach()` undoes it when a save fails.
- **A photo's item is under its owner**, and `views_for()` shows a non-ready photo only to its uploader. Whether a viewer may see the recipe is decided before this, so no visibility is stored per photo.

### `backend/recipe_api/ratelimit.py`
**What:** The fixed-window rate limiter. `LIMITS` holds each bucket's maximum and window, and `check(table, bucket, identity)` does one atomic `ADD` on a counter item and returns a `Decision` (allowed, limit, remaining, retry-after).

**Why:**
- **DynamoDB instead of an in-memory counter**, because each Lambda invocation can be a different instance. Memory isn't shared, but the table is.
- **An atomic `ADD`** means simultaneous requests can't miscount.
- **The TTL attribute** (`expiresAt`) lets DynamoDB delete old counters for free.
- **Kept small and separate** so it's easy to tune and test. See [architecture.md §5](architecture.md#5-rate-limiting-two-layers) for the trade-offs.

- **`upload` bucket**: 30 new photo uploads per account per hour.

### `backend/recipe_api/requirements.txt`
**What:** The packages bundled into Lambda: `fastapi`, `mangum`, `pydantic`, at exact versions.

**Why:** **Exact versions**, so every deploy is reproducible. **boto3 is left out** because the Lambda runtime already includes it, which keeps the package smaller and the cold starts faster.

---

## `backend/mail_forwarder/`: the support@ mail forwarder

### `backend/mail_forwarder/forwarder.py`
**What:** A small Lambda that SES runs for each message to `support@familyfoodiebook.com`, after storing it in the mail bucket. It:
- skips mail SES marks as a virus or spam, and mail failing its sender's DMARC `reject` policy (those stay in the bucket);
- reads the stored message, sets From to `"<sender> via Family Foodie Book" <support@…>` and Reply-To to the original sender, and drops the old DKIM signature, Message-ID, Sender and Return-Path;
- sends it with SES to the inbox named in Parameter Store (`/recipe-book/support-forward-to`).

**Why:**
- **SES only sends from verified identities**, so the copy can't keep the sender's own From. Reply-To makes the inbox's Reply button answer the sender.
- **The address is read from Parameter Store for each message**, so it's not in the repository or the template, and changing it needs no deploy.
- **Only the standard library and boto3**, so there's nothing to bundle. `compat32` parsing writes the body back exactly as it arrived.
- **Logs hold the message ID and outcome only**, never the sender or the content.

---

## `backend/metrics_report/`: the weekly metrics email

### `backend/metrics_report/report.py`
**What:** A Lambda that EventBridge Scheduler runs every Monday at 8 a.m. Central. It counts the last 7 days and the 7 before:
- visitors: distinct IPs, plus API requests, from one Logs Insights query per week on the API access logs;
- new accounts, and how many aren't confirmed yet: from Cognito, listed without attributes;
- new recipes (public, family or draft), families and comments: from `createdAt` in a four-field table scan.

It emails the totals, as text and a small HTML table, from `reports@` to the inbox in Parameter Store (`/recipe-book/report-to`).

**Why:**
- **Only counts leave AWS.** Cognito is asked for no attributes, and the log query returns only totals, so the email can't carry anyone's details. That's what the Privacy Policy promises.
- **Visitors come from logs the site already keeps** for 30 days, rather than an analytics script. That means no cookies, no third-party code and no change to the CSP.
- **A scan, not a counter table.** At this size, a weekly scan costs almost nothing and needs no changes to the API. Revisit when the table is large.
- **The windows end on the hour of the run**, so a late or retried run still covers a full 7 days.

---

## `backend/photo_check/`: the photo check

Its own Lambda, packaged separately from the API.

### `backend/photo_check/check.py`
**What:** The `PhotoCheck` Lambda. S3 calls `handler()` when a `photos/<userId>/<photoId>/full` file lands. `check_photo()` reads both images (waiting briefly for the thumbnail), `judge()` decides, and the item's status becomes `ready` or `rejected`; a rejected photo's files are deleted. `detect_labels()` is the only place Rekognition (`DetectModerationLabels`, minimum confidence 80) is called.

**Why:**
- **One standard for every photo**: Explicit, Non-Explicit Nudity of Intimate parts and Kissing, Violence, Visually Disturbing or Hate Symbols at 80% or more rejects. Alcohol, tobacco and gambling are allowed.
- **JPEG only**, checked from the file's first bytes (the declared type isn't trusted).
- **Fails closed**: on any error the handler raises, the item stays `pending` and Lambda retries. Nothing is ever `ready` unchecked.
- **Status before delete**, and only a still-`pending` item changes, so a retry after a half-finished run is safe and an expired item isn't revived.
- **One swap point**: if Rekognition turns out to be unavailable on the plan, only `detect_labels()` and its IAM statement change.

---

## `backend/`: local development and shared helpers

### `backend/local_dev.py`
**What:** Runs the **whole app on your computer** in one process:
- the real FastAPI app;
- moto's in-memory fake DynamoDB, saved to `backend/.localdata/recipes.json` after every successful change and reloaded on start;
- a fake Cognito (`local_cognito.py`, SQLite) at `/local-cognito`;
- a local `/config.json` that points the site at those;
- the `frontend/` folder served as static files.

On the first run it creates three test accounts (alice, bob and carol), sample recipes, and two families, so that alice is in both. Alice's family pie is shared with both of her families, and she has one draft with no steps yet. Flags: `--reset` (wipe local data), `--empty` (no sample data), `--data-dir`, and the `PORT` environment variable.

**Why:**
- **Photos work locally** with no S3 or Rekognition. Signed uploads and links are swapped for same-origin `/local-media` routes, the photo check runs in the same process against the fake bucket, and photos are saved under `media/` in the data folder. An image **narrower than 50 px counts as rejected** (labeled Violence at 99), so the rejected path can be tried by hand.
- **Nothing touches AWS.** It's free, works offline, and it's safe to break things.
- **The site code is unchanged.** Locally, `config.json` points `cognitoEndpoint` at `/local-cognito`, which speaks the same request and response shapes as Cognito.
- **A JSON snapshot after each write** keeps accounts and recipes between restarts without needing a real database. Rate-limit counters aren't saved.
- **Confirmation and reset codes are printed in the terminal** instead of being emailed.
- **The `X-Dev-User` header** lets `/docs` and `curl` act as any user without signing in. It's local only.
- **Every GET answer carries `Cache-Control: no-cache`**, so the browser re-checks the site's files on each load. Without it, Chrome kept running an old `theme.js` across reloads while the cookbook styles were being built. Production (CloudFront) is unaffected.

### `backend/local_cognito.py`
**What:** `LocalUserPool`, a stand-in for the Cognito user-pool API saved in SQLite. It covers sign up and confirm (with codes), resending the code, sign in (password and refresh token), forgot and reset password, and revoking tokens. Passwords are stored as **PBKDF2-SHA256 hashes, 200,000 rounds, with a random salt per account**. After 5 failed sign-ins, the account is locked for 5 minutes. Tokens are HS256-signed with a local secret.

**Why:**
- **It's faithful enough to test the real sign-in pages**: the same action names, error codes (`UsernameExistsException`, `CodeMismatchException`…) and response shapes.
- **Hashed passwords even locally**: there's no reason to keep plain text anywhere, and the tests check it.
- **Clearly not a security boundary.** The docstring says so, because the signing secret sits next to the database. That's fine on your own PC and nowhere else.
- **Why not moto's Cognito?** It needed extra dependencies, and its default password policy rejected the test passwords. A small purpose-built stand-in was simpler and fully under our control.

### `backend/devtools.py`
**What:** Two helpers shared by the tests and local dev: `use_fake_aws()` (fake credentials, the Region, and the API folder on the import path) and `create_table()` (a table shaped exactly like the real one, including the `gsi1` and `byAuthor` indexes).

**Why:** One definition of the table shape outside the CDK. If tests and local dev each built their own table, they could drift apart.

### `backend/requirements-dev.txt`
**What:** Everything needed to test and run locally: the Lambda requirements plus `boto3`, `uvicorn`, `httpx`, `pytest`, `pyyaml` and `moto[dynamodb]`, and the two security scanners, `pip-audit` and `bandit`, pinned to exact versions.

**Why:** It's separate from the Lambda requirements, so test tools are never shipped to production. `-r recipe_api/requirements.txt` keeps the shared versions identical.

---

## `backend/tests/`: backend, frontend and local-dev tests

### `backend/tests/test_handler.py`
**What:** API behavior tests. Each one sends a real API Gateway (payload 2.0) event through the Lambda handler against a moto table. They cover:
- profiles and preferences, including hemisphere-only location, and the cookbook style (the four names `theme.js` offers, nothing else, and empty until chosen);
- current names everywhere; sign-up names;
- missing claims → 401;
- public recipes and comments;
- family privacy, with 404s;
- membership rules, owner removal and multiple families;
- the 10-family limit, rename and invite preview;
- publishing;
- sharing one recipe with several families:
  - only the author can share, and only with their own families;
  - each family's feed shows it, and Home lists it once;
  - other members see only their own families' names;
  - unsharing, keeping or dropping a family the author has left, sharing to Public, and deleting it with its shares;
- My recipes: everything you wrote, comments excluded, still listed after leaving a family;
- drafts:
  - a draft needs only a title, and only its author can see, change, share or delete it (not a family member, not a signed-out visitor, no feed);
  - nobody comments on one, and it can't be shared until it has ingredients and steps;
  - sharing it, from the form or the recipe page, re-dates it so it tops the feed, and editing afterwards keeps that date;
  - a shared recipe can't become a draft again;
- recipes saved with one `familyId` still showing up, and upgrading to `SHARE` items when edited;
- upgrading old single-family profiles;
- validation errors, dropped blank lines;
- 429s and the per-IP limit.
- duplicates: a repeated submission (including two arriving at once) saves once; the same submission with new content points at the first; an identical recipe is refused with a link to it; a repeated comment within 10 minutes is saved once;
- content rules (with the local stand-in): public recipes and display names against every rule; crime refused everywhere, including drafts and comments; links refused on the public side only, and ordinary text not mistaken for one; a refused sign-up name becomes "Home cook"; when the check is down, public text waits (503) and family text is saved.

**Why:**
- **Testing through `handler()`** exercises the same path Lambda uses: Mangum, routing, claims from the event and error handlers. That's more realistic than calling functions directly.
- **A fake clock** is used where order matters. Timestamps have one-second resolution, which once made a test pass by luck.

### `backend/tests/test_photos.py`, `backend/tests/test_photo_check.py`, `backend/tests/photos.test.js`
**What:** The photo feature's tests: the upload tickets, attaching and detaching, who sees which photo links, old string steps, the rate limit and cleanup (`test_photos.py`); the check's verdicts (every rejecting label, a non-JPEG, a late thumbnail, a failed call staying pending) (`test_photo_check.py`); and the browser helpers for sizing, pasted steps and alt text (`photos.test.js`).

**Why:** The check fails closed and photos must never leak across visibility, so those paths are pinned by tests.

### `backend/tests/test_moderation.py`
**What:** `moderation.py` against a fake Bedrock client:
- how the guardrail's answers are read (blocked findings count; detected-only findings and rules this site doesn't use don't);
- public counts everything, private only crime;
- long text is sent in parts, and empty text isn't sent at all;
- a failed call becomes `Unavailable`;
- the local stand-in;
- links found, and ordinary recipe text ("Bake 20 min.Serve warm", "1.5 cups", "St. Louis-style") not mistaken for one.

**Why:** The API tests use the local stand-in, so this is where reading Bedrock's real answer shape is tested, without calling AWS.

### `backend/tests/test_routes.py`
**What:** Checks that the API Gateway route list in `infra/recipe_stack.py` matches the FastAPI routes exactly, and that only `/public/*` routes skip sign-in.

**Why:** API Gateway only forwards routes it knows about. A route added in FastAPI but not in the CDK works locally and gives a 404 in production. This test makes that impossible to miss.

### `backend/tests/test_frontend.py`
**What:**
- Every `api("…")` call in `app.js` must match a gateway route and method.
- `index.html`, `privacy.html` and `terms.html` may only link files that exist, and `favicon.ico` must exist.
- No page has inline scripts, styles or event handlers, which the CSP would block.
- Every page's footer links both policies.
- Every `#anchor` link in the policies, including cross-links such as `terms.html#who-can-use`, points at a heading that exists.
- Every `#/page` link in `app.js` (such as `#/mine`) goes to a page `route()` handles; an unknown one would quietly show Home.
- Each policy page has an "Effective" date and the support email address.
- The sign-up form has both required checkboxes, and checks them before calling Cognito.
- A token refresh that can't reach Cognito keeps the saved sign-in.
- The recipe form sends a `submissionId` and handles a 409 that points at a saved recipe, and the recipe, comment and family forms use `whileSaving()`.
- `manifest.json` is installable: name, standalone display, relative start URL, 192/512/maskable icons whose PNG sizes match what it declares, and colors that match the page.
- `sw.js`'s `SHELL` lists every file in `frontend/`, and only those (plus `./` and `config.json`).
- `service_worker.test.js` passes (`node --test`).
- `app.js`, `theme.js` and `sw.js` must parse (`node --check`).
- Cookbook styles:
  - the hooks exist and `styles.css` hides them;
  - every page links the three style files after `styles.css`;
  - the fonts are exactly the approved 8 files, at their sizes, with their licenses;
  - long words in recipes wrap;
  - only short descriptions are marked for the handwritten note;
  - Appearance offers every style, and Reset picks the book;
  - the new-look note has the agreed wording, and "Got it" saves the style;
  - `theme.test.js` passes (`node --test`).

**Why:** The frontend has no build step, so nothing else would catch a typo in an API path or a JavaScript syntax error before deploy. A missing file shows up on the live site as a 403, not a 404, which is confusing to diagnose. Inline code works on the local server, which sends no CSP, but is blocked live, so it's checked here.

### `backend/tests/service_worker.test.js`
**What:** Runs `frontend/sw.js` in Node against a fake browser (a pretend `self`, `caches` and `fetch` that can be switched offline), using Node's built-in `node:test`. `test_frontend.py` runs it, so pytest and the pipeline pick it up unchanged. It checks that:
- API and sign-in requests, and the dev server's same-address API paths, are never handled or stored;
- online, the app's files come from the network and the saved copy is refreshed, with one copy per file whatever the query string;
- offline, the saved copies are used, and any page load falls back to the app;
- offline with nothing saved, a request fails as it would without the worker;
- a new `CACHE` name deletes the old copies, but keeps the saved fonts;
- fonts are saved the first time they're used and come from the copy after that.

**Why:** The most important property of the worker, that it never stores API data, is about behavior, which a text check can't prove. Removing the worker's address check makes two of these tests fail, which was tried when they were written.

### `backend/tests/theme.test.js`
**What:** Runs `frontend/theme.js` in Node against a fake page (a pretend `document`, `localStorage` and `matchMedia`), with `node:test`. `test_frontend.py` runs it. It checks that:
- a style that was never chosen is kept empty and shown as the book;
- an unknown style is ignored;
- each of the four styles is applied to `<html data-style>`;
- the new-look note is only for members from before the release who haven't chosen a style.

**Why:** These are behaviors, which reading the file's text can't prove. Running the real file in Node needs no browser and no extra packages.

### `backend/tests/test_metrics_report.py`
**What:** The weekly metrics email, with fake table, Cognito, Logs, SES and Parameter Store clients:
- the two weeks end on the hour and are 7 days long;
- items are counted by kind, week and visibility. Shares, memberships, profiles and rate counters are skipped, and a date without an offset is read as UTC;
- the email has the right numbers, sender and Reply-To;
- Cognito is asked for no attributes, the scan reads only four fields and follows pages, and the log queries cover the right times;
- a failed log query sends nothing.

**Why:** The report goes out unattended every week, so its arithmetic and its privacy promise (counts only) are checked without needing AWS.

### `backend/tests/test_mail_forwarder.py`
**What:** The support@ forwarder, with fake S3, SES and Parameter Store clients:
- From becomes support@ with the sender's decoded name, Reply-To is the sender (or their own Reply-To), and the old signature headers are gone while the body is unchanged;
- virus, spam and DMARC-`reject` failures aren't forwarded;
- the handler reads `support/<message id>` and sends to the address from Parameter Store.

**Why:** A mistake here loses privacy and deletion requests without anyone noticing, so the header handling is checked without needing AWS.

### `backend/tests/test_local_dev.py`
**What:** Tests the local dev server:
- sign-up with emailed codes, then using the API;
- accounts and recipes surviving a restart;
- password reset and lockout;
- passwords stored hashed, and refresh tokens being revocable;
- site files sent with `Cache-Control: no-cache`.

**Why:** Local dev is how every change is tried before deploy, so it needs to behave like the real thing and keep its data.

---

## `infra/`: AWS infrastructure (CDK, Python)

### `infra/app.py`
**What:** The CDK entry point. It creates two stacks in **us-east-2**:
- `RecipeBook` (the app), given the domain settings from `cdk.json` when they're present;
- `RecipeBookPipeline` (CI/CD), given the GitHub owner, repository and branch from `cdk.json`.

It tags everything `project=recipe-book`.

**Why:**
- **The Region is fixed in code** because the project may only create Regional resources in its selected Region.
- **Two stacks**, because the pipeline deploys the app, but the pipeline itself is deployed by hand and rarely changes.
- **Tags** make cost reports and cleanup easy.

### `infra/recipe_stack.py`
**What:** The whole application stack:
- **DynamoDB table** (on-demand, TTL, `gsi1`, **RETAIN**, 35 days of point-in-time recovery, deletion protection);
- **private S3 bucket** for the site;
- **private S3 media bucket** (`MediaBucket`) for recipe photos: public access blocked, TLS required, **RETAIN**, and a lifecycle rule that deletes files tagged `state=unattached` after 2 days;
- **PhotoCheck Lambda** (Python 3.13 ARM64, 256 MB, 30 s, one-month logs), triggered by new `photos/…/full` files, with read and delete on the media bucket, `UpdateItem` on the table and `rekognition:DetectModerationLabels`;
- **CloudFront security-headers policy** (CSP and friends);
- optional **custom domain**: an imported certificate, the canonical-host CloudFront Function, and Route 53 A/AAAA aliases;
- **CloudFront distribution** with OAC, HTTPS redirect and `PRICE_CLASS_100`;
- **Cognito user pool** (Lite, email sign-in, password policy, **RETAIN**) and its **web client** (no secret, `USER_PASSWORD_AUTH`, OAuth off, token revocation, 1-hour tokens, 30-day refresh);
- **Bedrock guardrail** (`ContentGuardrail`) for the content rules: the filter strengths in `GUARDRAIL_FILTERS`, AWS's profanity list, classic tier;
- **Lambda** (Python 3.13 ARM64, 512 MB, 15 s, one-month logs) with **local pip bundling**, the guardrail's ID in `GUARDRAIL_ID`, and permission to call only that guardrail;
- **HTTP API** with CORS for the site's one host, the Cognito authorizer, every route from `ROUTES`, stage throttling and JSON access logs;
- **BucketDeployment** that uploads `frontend/` plus a generated `config.json` and clears the CloudFront cache;
- optional **support mail** (`_support_mail`, with `supportForwardToParameter`): the SES domain identity with DKIM and MAIL FROM, the MX, SPF and DMARC records, a **RETAINed** mail bucket (365-day expiry), the forwarder Lambda, the receipt rules for `support@` and `dmarc-reports@`, and a custom resource that activates them;
- optional **weekly metrics email** (`_weekly_report`, with `weeklyReportToParameter`, needs support mail): the report Lambda, read-only on the table, `ListUsers` on the user pool, and Logs Insights on the API access logs only; plus a Monday 8 a.m. `America/Chicago` schedule;
- outputs.

**Why:**
- **`ROUTES` is a plain list** (path, method, needs sign-in) so a test can compare it with FastAPI's routes.
- **`PipBundling`** builds the Lambda package with the local pip, requesting Linux ARM64 / Python 3.13 wheels, so neither the PC nor CodeBuild needs Docker. pydantic has compiled parts, so getting the right platform's wheels matters. Docker bundling stays as the fallback.
- **512 MB of memory.** FastAPI and pydantic take longer to import than plain Python, and on Lambda more memory also means more CPU, which roughly halves cold starts at little extra cost.
- **`disable_o_auth=True`.** Otherwise CDK quietly turns on OAuth flows with an `example.com` callback, which this site doesn't use.
- **`prevent_user_existence_errors`**, so sign-in and reset errors don't reveal which emails have accounts.
- **CSP `connect-src`** allows only this Region's API Gateway and Cognito endpoints.
- **The guardrail is classic tier, named per stack.** The standard tier sends text across Regions, which this project doesn't allow. The name includes the stack's name, so a beta stack gets its own. The API uses its working version (`DRAFT`), because this stack is the only thing that changes it, through the reviewed pipeline.
- **15-second Lambda timeout**, up from 10, because a save can now wait on the content check (at most about 6 seconds when it's slow).
- **`PRICE_CLASS_100`** (North America and Europe edge locations) is the cheapest class and fits the audience.
- **RETAIN only on data**: the table, the user pool, the mail bucket and the media bucket. Everything else can be rebuilt, so it's deleted with the stack.
- **Backups and deletion protection on the table are in code**, though both were first switched on in the console. Settings that live only in the console are lost when the table is replaced or a second copy (beta) is made. Restoring is in operations.md, "Restoring the table".
- **The domain is optional.** Without `context.domain`, the stack still deploys using the CloudFront address. That's useful for testing and was how the site first launched.
- **Support mail is optional too**, and needs the domain. CloudFormation can create a receipt rule set but not make it the active one, so an `AwsCustomResource` calls `SetActiveReceiptRuleSet` (and deactivates it on delete). The forwarding address isn't in the stack at all; see `forwarder.py`.

### `infra/pipeline_stack.py`
**What:** The CI/CD stack:
- a **CodeConnections** GitHub connection, created as pending until someone approves it once in the console;
- an **artifact bucket** (private, deletes after 30 days);
- three **CodeBuild projects** (Test, Synth, Deploy) on the ARM image, each with one-month logs;
- a **source role** limited to this connection;
- the **pipeline** (V2, QUEUED): Source → Test → Synth → **manual approval** → Deploy, with a trigger on pushes to the branch;
- outputs: the connection ARN and the pipeline URL.

**Why:**
- **Each stage gets only the roles it needs.** Synth can assume only CDK's lookup role, enough for a read-only `cdk diff`. Deploy can assume the deploy, file-publishing and lookup roles. Nothing else in the account is reachable.
- **Buildspecs are read from the repository** (`from_source_filename`), so build steps change with a normal commit instead of a pipeline redeploy.
- **Deploy gets Synth's output** (`extra_inputs`), so the exact templates you approved are the ones deployed.
- **QUEUED mode**: runs happen one at a time and in order, so an older run can never deploy over a newer one.
- **The connection can't be fully automated.** GitHub authorization needs a person in the console; the code comment says so.

### `infra/cdk.json`
**What:** CDK settings:
- the `app` command (the local virtual environment's Python, on Windows);
- `watch` excludes;
- `context.github` (owner `Jakedup7878`, repo `recipe-book`, branch `main`);
- `context.domain` (`familyfoodiebook.com`, the us-east-1 certificate ARN, the hosted zone ID, `supportForwardToParameter`, the Parameter Store name that holds the support@ forwarding address, and `weeklyReportToParameter`, the one for the weekly metrics email).

**Why:** Deployment settings are configuration, not code. The buildspecs pass `--app "python app.py"` explicitly, because the `app` line points at the Windows virtual-environment path, which doesn't exist on the Linux build machines.

### `infra/requirements.txt`, `infra/package.json`, `infra/package-lock.json`
**What:**
- `requirements.txt`: the CDK library (`aws-cdk-lib==2.274.0`, `constructs`);
- `package.json`: the CDK command-line tool (`aws-cdk 2.1146.1`);
- `package-lock.json`: the lock file that pins the CLI's exact dependency tree.

**Why:** Pinned versions mean the pipeline builds with exactly what was tested locally. The CLI is a Node package, separate from the Python library. `npm ci` installs exactly what the lock file says.

### `infra/tests/test_recipe_stack_*.py`, `infra/tests/recipe_stack_helpers.py`
**What:** Synthesize the app stack and check it, one file per feature:
- `test_recipe_stack_data.py`: the table and user pool are retained; the table keeps 35 days of point-in-time backups and can't be deleted by accident (deletion protection); the table has exactly the two indexes the API queries (`gsi1`, `byAuthor`). CloudFormation can only add one index per deploy, so this flags changes that would add two at once;
- `test_recipe_stack_moderation.py`: the content guardrail stays in the Region (classic tier, no cross-Region profile), has the expected filters and word list, and only the API can apply it;
- `test_recipe_stack_photos.py`: the media bucket is private, retained, encrypted and TLS-only; unattached uploads expire after 2 days; its CORS and the site's content security policy allow photos and nothing more; the API can use objects only under `photos/`, and can sign links to checked copies but not write them;
- `test_recipe_stack_photo_check.py`: the PhotoCheck Lambda runs on new full images, reads uploads and writes only checked copies, may call Rekognition, and has an alarm in the stack's Region for its errors;
- `test_recipe_stack_site.py`: without a domain, the site uses the CloudFront address; with a domain, both names, the certificate, the redirect function, the DNS records and CORS are set up correctly; site files are sent with `cache-control: no-cache`, so browsers recheck them on every visit;
- `test_recipe_stack_mail.py`: with support mail, the mail DNS records sit alongside the unchanged site records; support@ is stored then forwarded and dmarc-reports@ only stored; the rule set is activated; the mail bucket is retained with a 365-day expiry; the forwarder can read only its one parameter; and no address other than the domain's own appears in the template. Without the parameter setting, none of it is created;
- `test_recipe_stack_weekly_report.py`: with the weekly report, the schedule is Monday 8:00 `America/Chicago`. The report can read the table but not write it, can call only `ListUsers` on Cognito, and can query only the API access logs. Its addresses are the domain's own, and nothing is created without its setting.

`recipe_stack_helpers.py` holds only what more than one of these files uses: building the template, the example domain settings, and the IAM and media-bucket lookups. Its name doesn't start with `test_`, so pytest doesn't collect it. Bundling is skipped via CDK context so the tests run fast.

The files share the long `test_recipe_stack_` prefix on purpose. pytest runs `backend/tests` and `infra/tests` together, and neither folder has an `__init__.py`, so two test files with the same name (`backend/tests` already has `test_photos.py`) would stop the run.

**Why:** Mistakes in infrastructure can be expensive, for example losing data with the wrong removal policy, or a broken domain. These catch them before a deploy. One file per feature keeps each short enough to read in one sitting.

### `infra/tests/test_pipeline_stack.py`
**What:** Checks five things:
- the stage order, with the manual approval before Deploy;
- only Deploy can use CDK's deploy roles, and Synth only the lookup role;
- the builds use the ARM image and the buildspec files from the repository;
- the buildspec files exist and are valid YAML;
- the Test stage runs both security scans on the production code, with no `||` or `--exit-zero` that would make them always pass, and both scanners are pinned in `backend/requirements-dev.txt`.

**Why:** The permission split is the pipeline's main safety property, so it's tested. The scans are a gate before every deploy, and a gate that's quietly removed looks exactly like one that passes, so that's tested too.

---

## `pipeline/`: CodeBuild steps

### `pipeline/buildspec-test.yml`
**What:** Installs Python 3.13 and Node 24 plus the development requirements, then:
- runs `pytest` on `backend/tests` and `infra/tests`, and publishes a JUnit test report you can view in CodeBuild;
- runs the two security scans:
  - **pip-audit** on `backend/recipe_api/requirements.txt`, the packages that ship in the Lambda;
  - **bandit**, at medium severity and above, on `backend/recipe_api`, `backend/mail_forwarder` and `backend/metrics_report`.

**Why:**
- Node is installed so the frontend syntax checks run instead of being skipped. The JUnit report gives a per-test history in the console.
- **Why scan here:**
  - A failure stops the run before the approval step, so nothing with a known-vulnerable dependency or a new risky pattern can be approved by accident.
  - **pip-audit covers only what ships to production.** The build tools (CDK, pytest) never handle user data, and auditing them too would block deploys over issues that can't reach the site.
  - **bandit skips low-severity findings**, which are mostly noise.
- What to do when a scan fails is in [operations.md §3](operations.md#3-run-the-tests).

### `pipeline/buildspec-synth.yml`
**What:** Installs the CDK, runs `cdk synth RecipeBook --strict --quiet` into `cdk.out`, then `cdk diff` against what's deployed, and saves `cdk.out` as the stage's output.

**Why:**
- **`--strict`** fails on warnings.
- **`--quiet`** keeps the template out of the log, so the diff is easy to find.
- **If the diff can't run**, for example because the stack doesn't exist yet, the log says so instead of failing.
- **The output becomes the Deploy stage's input.**

### `pipeline/buildspec-deploy.yml`
**What:** Installs the pinned CDK command-line tool and runs `cdk deploy RecipeBook --app <the Synth output> --require-approval never`.

**Why:**
- **It deploys the approved assembly**, not a fresh build.
- **`--require-approval never`** is safe here because the pipeline's manual approval stage is the review gate. The Deploy stage only runs after it.

---

## Project files

### `CHANGELOG.md`
**What:** A dated record of each change: what changed for users, API and data changes, tests and deploy notes.

**Why:** Decisions and their reasons get lost in commit messages. This is the human-readable history.

### `CLAUDE.md`
**What:** Instructions for the AI assistant working on this project:
- project settings: help level HIGH, AWS profile and Region, domain, certificate ARN, the note that the deployed stacks are kept, and the leftover resources;
- AWS's guidance for the new AWS experience: Region rules, Free plan constraints, terminology.

**Why:** It keeps future sessions consistent: the same Region, the same safety rules (for example, no deleting retained data without asking), and the same level of explanation.

### `.gitignore`
**What:** Excludes virtual environments, `node_modules`, `cdk.out`, Python caches, personal Claude settings and **`backend/.localdata/`** (local accounts and recipes).

**Why:** Build output and personal or local data should never be committed. Local test accounts in particular stay out of git.

### `.claude/launch.json`
**What:** The `recipe-book-local` launch entry: it runs `backend/local_dev.py` with the project's virtual environment on port 8001.

**Why:** It lets the Claude desktop app's preview pane start the local server with one click, so every UI change can be checked in a real browser.

### `README.md` and `docs/`
**What:** This documentation.

**Why:** So someone new, or you in six months, can understand, run and change the project without reconstructing the reasoning.

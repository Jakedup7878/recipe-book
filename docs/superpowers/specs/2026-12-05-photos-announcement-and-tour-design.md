# Design: the photos announcement and the site tour

Status: approved by the owner, 2026-12-05. Ships in the same release as [recipe photos](2026-12-05-recipe-photos-design.md).

Items marked **(Claude's call)** were not decided by the owner; they're proposals the owner can overrule while reviewing.

## 1. Intent

When photos launch, the owner wants **existing members told once, on their first visit after the release**, and a **walkthrough of the whole site** so members get a better understanding of how it works. Members must be able to **leave the walkthrough at any time**.

## 2. What members get

### 2.1 The announcement

Shown once per **account** (not per device), on the first signed-in page load after the release, just under the notice bar, the same place as the earlier "New look!" note.

- Headline, the owner's words, verbatim: **"PHOTOS ARE NOW ABLE TO BE ADDED!"** (Claude suggested "Photos are here!" as easier to read; the owner's version stands unless they change it.)
- Description **(Claude's call, matching the headline)**: "Show off the finished dish and snap each step so your family can cook along. Add photos when you write or edit a recipe."
- Buttons: **Show me how** (starts the tour) and **Got it**. Either one marks it seen for good, on every device.
- **Only accounts created before the release** see it **(Claude's call)**: someone who joins later never knew the site without photos.
- One note at a time: if the earlier "New look!" note would also show (a member who never picked a style, which can last indefinitely), **the photos announcement shows first**, and the style note comes back after it's dismissed **(Claude's call)**.

### 2.2 The new-member offer

Accounts created after the release get a one-time **"New here? Take a quick tour of Family Foodie Book."** with **Take the tour** and **Not now** instead **(Claude's call)**. Either button marks it seen.

### 2.3 The tour (owner's choice: approach A, through the real pages)

Each stop opens the real page, outlines the part being explained, and shows a speech bubble next to it with a title, one or two sentences, a "2 of 5" count, **Back**, **Next** (**Done** on the last stop), and an **✕ Exit** button that's always there. **Esc** exits too. Exiting or finishing leaves the member on the page they're on.

| # | Page | Points at | Says (Claude's call; the builder may tighten the wording) |
|---|---|---|---|
| 1 | Home (`#/`) | The family and public recipe lists | "Home: your family's recipes and public ones from everyone, newest first." |
| 2 | Write a recipe (`#/new`) | The cover photo, then a step box with its Add photo button, then the "who can see it" choice | "Add a photo of the finished dish, and one under any step. Choose who sees it: everyone, your family, or just you as a draft." (Three highlights on this stop, stepped with Next.) |
| 3 | A recipe page | A step with its photo | "Step photos sit right under their step. Tap one to see it full size. Family can comment here too." |
| 4 | Family (`#/family`) | A member in a family: their family cards ("Your families. Open one to see its recipes and members, and to invite people with a link."). A member in none: the create and join forms ("Start a family or join one, then invite people with a link."). At the 10-family limit there are no forms, so it's the first case **(Claude's call)**. | as given |
| 5 | Appearance (`#/appearance`) | The cookbook style choice | "Make it look like your family's cookbook." |

- **Stop 3 uses a sample recipe** that exists only in the tour (a short recipe with a cover and a step photo, bundled with the site under `frontend/tour/`), so it works for members with no recipes **(Claude's call: always the sample, even when the member has recipes, so the stop always shows a step photo)**. It's labeled "Sample recipe" and has no comment box or edit buttons.
- **The tour saves and uploads nothing.** On stop 2 the whole form is shown read-only: every input, Add photo, and the save buttons are disabled while the tour is on it, so no photo upload starts and no upload allowance is used **(Claude's call)**.
- **If the member navigates on their own** (clicks a link, uses Back), the tour ends quietly. The tour's own page changes use `location.replace`, so they don't pile up in the browser's history and Back after the tour doesn't walk through all five pages **(Claude's call)**.
- **Anyone signed in can start it again** from **Take the tour** in the account menu.
- Signed-out visitors don't get the tour **(Claude's call)**: most stops need an account.
- The tour doesn't survive a page reload. Reloading ends it **(Claude's call: simpler, and reloading reads as wanting out)**.

## 3. Goals, non-goals, anti-goals

**Goals:** each existing member learns about photos once; anyone can learn the site in under a minute; leaving is always one click or Esc.

**Non-goals:** a general "what's new" inbox or history of announcements; tours of individual features beyond the five stops; analytics on who finished the tour.

**Anti-goals:** the announcement showing again after it's dismissed, or on every device; the tour trapping someone (no exit, focus stuck, a stop that can't load); the tour creating, changing or sharing anything; a member losing a recipe they were in the middle of writing because the tour navigated away.

## 4. How it's built

### 4.1 Remembering what's been seen

- The profile gains **`seen`**: a string set of note names. New route **`PUT /me/seen/{note}`** adds one (idempotent; `note` must be one of a fixed list: `photos-announcement`, `tour-offer`).
- **New profiles are created with `seen = {"photos-announcement"}`**, so only accounts from before the release lack it. No release timestamp is needed **(Claude's call; the style note used a hard-coded date, which would need the deploy time known in advance)**. Existing profiles get `tour-offer` added when they dismiss the announcement, so they never see the new-member offer.
- `Profile` responses include `seen` (sorted list).

### 4.2 Frontend

- A new **`frontend/tour.js`** (`window.RecipeTour`) holds the stops, the bubble and the outline. `app.js` calls `RecipeTour.start()` and gives it a way to navigate (`go(hash)`).
- The bubble is a non-modal `role="dialog"` with `aria-labelledby` its title. Focus moves to it on each stop, and returns to where it was when the tour ends. The outline is a positioned box around the target (scrolled into view), not a dimmed full-screen overlay, so the page stays readable **(Claude's call)**. On narrow screens the bubble docks to the bottom of the screen.
- If a stop's target isn't on the page (for example the page failed to load), the bubble shows centered with its text, so the tour never gets stuck.
- **Leaving a half-written recipe:** if the member starts the tour from the recipe form with unsaved text, the tour first asks with the existing `confirmDialog` ("Start the tour? What you've written here isn't saved yet." Start tour / Keep writing) **(Claude's call)**.
- The announcement and offer reuse the style-note pattern (`showStyleNoteIfNeeded`) and styles.

## 5. Approaches considered

| | Approach | Trade-off |
|---|---|---|
| **A (chosen by the owner)** | The tour moves through the real pages and outlines real controls | Members learn where things really are. More code, and depends on the pages, hence the sample recipe and the centered fallback. |
| B | A slideshow of illustrated cards over the current page | Simple and never breaks, but shows pictures of the site instead of the site, and the pictures go stale with design changes. |
| C | A Help page | Easiest, but it's reading, not a walkthrough. |

For "seen", a release timestamp (like the style note's) was set aside in favor of new profiles being created with the announcement already marked seen (section 4.1).

## 6. Acceptance checks

- An account created before the release sees the announcement once; after **Got it** or **Show me how** it never shows again, including on another device (a fresh sign-in).
- An account created after the release never sees the announcement and sees the new-member offer once.
- `PUT /me/seen/{note}` refuses unknown notes (400), and repeating it is harmless.
- From the announcement, the account menu and the offer, the tour starts at stop 1.
- ✕ and Esc exit at every stop, including mid-way through stop 2's three highlights; focus returns; nothing is saved (no new recipe, family or preference afterwards).
- Back and Next work across pages; the stop-3 sample recipe shows with no recipes in the account.
- Each stop checked in all four looks (Legacy, book, binder, recipe box), light and dark, desktop and mobile.

## 7. Left to the builder

The outline's look in each cookbook style; exact bubble placement rules; the sample recipe's content and photos (owner-reviewed, no real people); tightening the stop wording.

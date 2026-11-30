# Cookbook Styles Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Three heirloom cookbook styles (Bound book, Family binder, Recipe box) plus today's look as Legacy, chosen in Appearance and saved to the account, with a one-time note for existing members.

**Architecture:** `styles.css` stays the Legacy look and gains a few hidden hooks. Each heirloom style is its own file in `frontend/styles/`, linked on every page and scoped to `html[data-style="…"]`, which `theme.js` sets before the first paint. Fonts are self-hosted in `frontend/fonts/` and cached by the service worker the first time they're used.

**Tech Stack:** Plain HTML/CSS/JS (no build), FastAPI + pydantic, pytest, Node's `node:test` for browser-side scripts.

**Spec:** [docs/superpowers/specs/2026-11-30-cookbook-styles-design.md](../specs/2026-11-30-cookbook-styles-design.md)

## Global Constraints

- Style names, exactly: `legacy`, `book`, `binder`, `recipe-box`. Shown names: "Legacy", "Bound book", "Family binder", "Recipe box". No style chosen = shown as `book`.
- CSP: no `style="…"` attributes, no `<style>` blocks, no remote URLs in CSS; fonts and stylesheets from the site only (`test_pages_keep_to_the_content_security_policy` must keep passing).
- Legacy must render **identically** to today (checked with the layout fingerprint in Task 1).
- Contrast in every style × season × mode, light and dark: body and muted text ≥ 4.5:1 on `--bg` and `--surface`; `--accent` and `--family` ≥ 4.5:1 on `--surface` (they're used for text); rules and borders ≥ 3:1 where they carry meaning.
- Each style sets its paper colors as **plain hex** in `--bg`, `--surface`, `--surface-2`, `--text`, `--muted`, `--border` (the custom-accent contrast fix in `theme.js` only reads hex) and leaves the season's `--accent` and `--family` alone.
- Long text (steps, comments, descriptions) never in handwriting; typewriter only for ingredients and steps (binder).
- Buttons and inputs keep today's shapes and readable fonts; touch targets ≥ 44 px.
- No horizontal scrolling at 375 px wide, including with Large text.
- "Heading font → Modern sans" wins in every style; "Seasonal decorations → off" removes textures, stains, tape, tilts, ribbon, punch holes and page edges, but keeps each style's fonts and colors.
- One-time note copy, exactly: **"New look! Family Foodie Book now looks like a family cookbook. You can choose another style, or the old look (Legacy), in Appearance."** with a link "Open Appearance" and a button "Got it". Release cut-off: `STYLE_RELEASED_AT = "2026-12-01T00:00:00+00:00"`.
- Work on a local branch `cookbook-styles`, committing after each task. Nothing is pushed or merged without the owner's say.
- The owner wants to learn from the code: after each task, post that task's main code in the chat with a short explanation of how it works.

## Review Focus

1. **A member with a custom accent color picks an heirloom style:** the accent should still be adjusted to stay readable on the new paper. Checked in Tasks 4–6 by running the contrast check with the accent set to `#f5e663`.
2. **Very long lines and long recipes on a phone:** a 200-character ingredient, a 2,000-character step and a 60-step recipe, at 375 px with Large text, should wrap without overflow or clipping. Checked in Tasks 4–6.
3. **"Modern sans" with an heirloom style:** headings should be sans, everything else the style's. Checked in Tasks 1 and 4–6 with the computed `font-family`.
4. **The installed app offline, with a style whose fonts were never cached:** pages should stay readable in fallback fonts. A service-worker test in Task 3 checks that an uncached font fails like a normal network failure, and Task 9 checks it by eye.
5. **Switching styles back and forth on Appearance:** nothing from the previous style should be left behind (tape, holes, ribbon), and Legacy should match the fingerprint. Checked in Task 7.

---

### Task 1: Hooks the styles need, invisible in Legacy

**Files:**
- Modify: `frontend/styles.css` (the `h1, h2, h3, .brand, …` rule near line 190; new "Cookbook style hooks" block after it)
- Modify: `frontend/app.js` (`recipeView`, `recipeCard`)
- Test: `backend/tests/test_frontend.py`

**Interfaces:**
- Produces (CSS): `--heading-font`. Headings use `font-family: var(--heading-font, var(--serif))`. The existing `html[data-font="sans"] …` rule stays and still wins.
- Produces (markup):
  - `.recipe-sheet`: an `<article>` around the recipe page's `.page-head`, sharing card, description and `.recipe-layout`. Comments stay outside it.
  - `.recipe-chapter`: a `<div>` before the `<h1>` in the title block; text "Draft", "Family recipe" or "Public recipe".
  - `.recipe-kitchen`: a `<div>` after the by-line; text `` `From the kitchen of ${recipe.authorName}` ``.
  - `.card-kitchen`: a `<div>` after the by-line in `recipeCard()`, with the same text.
- Produces (Legacy CSS): `.recipe-sheet { display: contents; }` and `.recipe-chapter, .recipe-kitchen, .card-kitchen { display: none; }`.

- [ ] **Step 1: Create the branch and record the Legacy baseline**

Run `git switch -c cookbook-styles`. Start the local server (`recipe-book-local`), sign in as alice, and save a fingerprint of each page into the scratchpad as `legacy-before.json`. The pages are signed-out Home, a recipe page, signed-in Home, My recipes, `#/new`, `#/appearance` and `#/signin`, each in fall light and winter dark. Paste this into the page for each one:

```js
// Every rendered box in DOM order with the styles that decide its look. Boxless
// elements (display none or contents) are skipped, so new hidden hooks don't count.
JSON.stringify([...document.querySelectorAll("body *")].filter((el) => {
  const d = getComputedStyle(el).display; return d !== "none" && d !== "contents";
}).map((el) => {
  const s = getComputedStyle(el), r = el.getBoundingClientRect();
  return [el.tagName, el.className, Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height),
          s.fontFamily, s.fontSize, s.color, s.backgroundColor, s.backgroundImage, s.borderTop, s.boxShadow, s.transform];
}));
```

- [ ] **Step 2: Write the failing test `test_style_hooks_exist_and_legacy_hides_them`**

```python
def test_style_hooks_exist_and_legacy_hides_them():
    source, css = read("app.js"), read("styles.css")
    recipe = source[source.index("async function recipeView("):source.index("async function recipeFormView(")]
    card = source[source.index("function recipeCard("):source.index("function recipeSection(")]
    for hook in ('class: "recipe-sheet"', 'class: "recipe-chapter"', 'class: "recipe-kitchen"'):
        assert hook in recipe
    assert 'class: "card-kitchen"' in card and "From the kitchen of" in card
    assert ".recipe-sheet { display: contents; }" in css
    assert ".recipe-chapter, .recipe-kitchen, .card-kitchen { display: none; }" in css
    assert "font-family: var(--heading-font, var(--serif));" in css
```

- [ ] **Step 3: Run it to see it fail**

Run: `infra/.venv/Scripts/python.exe -m pytest backend/tests/test_frontend.py -k style_hooks -q`
Expected: FAIL, on the first `assert hook in recipe`.

- [ ] **Step 4: Add the hooks and the `--heading-font` variable** as listed under Interfaces.

- [ ] **Step 5: Run the frontend tests to see them pass**

Run: `infra/.venv/Scripts/python.exe -m pytest backend/tests/test_frontend.py -q`
Expected: all pass.

- [ ] **Step 6: Prove Legacy didn't change.** Reload, take the same fingerprints into `legacy-after.json`, and compare them in Python. Expected: identical lists for every page and mode. Also check that with Modern sans chosen, the `<h1>` font is still `system-ui…`.

- [ ] **Step 7: Commit** with the message "Add hidden hooks for cookbook styles; Legacy unchanged".

---

### Task 2: The `style` preference, saved and applied

**Files:**
- Modify: `backend/recipe_api/main.py` (`Preferences`, around line 134)
- Modify: `frontend/theme.js`
- Modify: `frontend/privacy.html` (section 2's "Appearance settings" now lists the cookbook style; effective date: the day the work ships)
- Create: `backend/tests/theme.test.js`
- Test: `backend/tests/test_handler.py`, `backend/tests/test_frontend.py`

**Interfaces:**
- Produces (API): `Preferences.style: Literal["legacy", "book", "binder", "recipe-box"] | None = None`. It's stored with `exclude_none`, so a style that was never chosen isn't saved.
- Produces (`window.RecipeTheme`):
  - `STYLES: ["legacy", "book", "binder", "recipe-box"]`;
  - `DEFAULTS.style: null`;
  - `resolvedStyle(p = prefs) -> string`, which returns `p.style || "book"`;
  - `normalize()` turns any value not in `STYLES` into `null`;
  - `apply()` sets `document.documentElement.dataset.style = resolvedStyle()`.

- [ ] **Step 1: Write the failing API test `test_cookbook_style_is_saved_with_the_other_preferences`**

```python
def test_cookbook_style_is_saved_with_the_other_preferences(api):
    status, me = call(api, "PUT /me/preferences", "alice", {"season": "fall", "style": "binder"})
    assert status == 200 and me["preferences"]["style"] == "binder"
    assert call(api, "GET /me", "alice")[1]["preferences"]["style"] == "binder"
    assert call(api, "PUT /me/preferences", "alice", {"style": "fancy"})[0] == 400
    # Never chosen stays empty, so the one-time note can tell who hasn't picked one.
    assert call(api, "PUT /me/preferences", "bob", {"season": "fall"})[1]["preferences"]["style"] is None
    theme = open(os.path.join(os.path.dirname(__file__), "..", "..", "frontend", "theme.js"), encoding="utf-8").read()
    names = re.search(r"const STYLES = \[(.*?)\];", theme).group(1)
    assert re.findall(r'"([a-z-]+)"', names) == ["legacy", "book", "binder", "recipe-box"]
    assert set(typing.get_args(typing.get_args(api.Preferences.model_fields["style"].annotation)[0])) == {
        "legacy", "book", "binder", "recipe-box"}
```

(Add `import re, typing` at the top of `test_handler.py` if they're missing.)

- [ ] **Step 2: Write the failing Node test `backend/tests/theme.test.js`**

It loads `frontend/theme.js` in `vm` with fakes, following `service_worker.test.js`:
- `window` is the context itself, with `matchMedia: () => ({ matches: false, addEventListener() {} })`;
- `document` has `documentElement: { dataset: {}, style: { removeProperty() {}, setProperty() {} } }` and `querySelector: () => null`;
- `localStorage` is an in-memory fake;
- `getComputedStyle` returns `() => ({ getPropertyValue: () => "" })`;
- `navigator` is `{}`.

Its tests:
- "a style that was never chosen shows the book": `RecipeTheme.save({})`, then `get().style === null` and `dataset.style === "book"`.
- "an unknown style is ignored": `save({ style: "fancy" })`, then `get().style === null` and `dataset.style === "book"`.
- "each style is applied": for every name in `RecipeTheme.STYLES`, `save({ style })`, then `dataset.style === style`.

Add a pytest wrapper, `test_theme_script_behaves`, to `test_frontend.py`. It runs `node --test backend/tests/theme.test.js` and is skipped without Node, like `test_service_worker_handles_only_the_sites_own_files`.

- [ ] **Step 3: Run both to see them fail**

Run: `infra/.venv/Scripts/python.exe -m pytest backend/tests/test_handler.py -k cookbook_style backend/tests/test_frontend.py -k theme_script -q`
Expected: FAIL. The API answers 400 to `style`, and `STYLES` is undefined.

- [ ] **Step 4: Implement** the interfaces above. Also update the privacy text: add "cookbook style" to the Appearance settings list, and set the effective date.

- [ ] **Step 5: Run the full suite to see it pass**

Run: `infra/.venv/Scripts/python.exe -m pytest backend/tests infra/tests -q`
Expected: all pass. Then repeat Task 1's fingerprint check for signed-out Home: still identical, since only `data-style` was added.

- [ ] **Step 6: Commit** with the message "Save and apply a cookbook style preference".

---

### Task 3: Fonts, the three style files, and offline caching

**Files:**
- Create: `frontend/fonts/` with these files (from the URLs below):
  - `caveat.woff2`
  - `eb-garamond.woff2`
  - `eb-garamond-italic.woff2`
  - `im-fell-english.woff2`
  - `im-fell-english-italic.woff2`
  - `kalam-400.woff2`
  - `kalam-700.woff2`
  - `special-elite.woff2`
  - license files: `caveat-OFL.txt`, `eb-garamond-OFL.txt`, `im-fell-english-OFL.txt`, `kalam-OFL.txt`, `special-elite-LICENSE.txt`
- Create: `frontend/styles/book.css`, `frontend/styles/binder.css`, `frontend/styles/recipe-box.css`. Each starts with a header comment saying what the style is, then its `@font-face` rules only.
- Modify: `frontend/index.html`, `frontend/privacy.html`, `frontend/terms.html` (three `<link rel="stylesheet" href="styles/….css">` right after `styles.css`)
- Modify: `frontend/sw.js`
- Test: `backend/tests/test_frontend.py`, `backend/tests/service_worker.test.js`

**Interfaces:**
- Produces (font families):
  - `"EB Garamond"`: normal 400–600 and italic, in book.css;
  - `"IM Fell English"`: normal and italic, in binder.css;
  - `"Special Elite"`: in binder.css;
  - `"Caveat"`: 500–700, in binder.css and recipe-box.css;
  - `"Kalam"`: 400 and 700, in recipe-box.css.
- Every rule is `font-display: swap`, with `src: url("../fonts/<file>") format("woff2")`.
- Produces (`sw.js`):
  - `FONT_CACHE = "foodie-fonts-v1"`;
  - the three `styles/*.css` files in `SHELL`;
  - `fonts/*` requests served cache-first from `FONT_CACHE` (stored on first successful fetch);
  - `activate` keeps both `CACHE` and `FONT_CACHE`.

- [ ] **Step 1: Download the approved files.** The `.woff2` files come from `https://fonts.gstatic.com/s/`, at the exact paths found on 2026-11-30:
  - `caveat/v23/Wnz6HAc5bAfYB2Q7ZjYY.woff2`
  - `ebgaramond/v33/SlGUmQSNjdsmc35JDF1K5GR1SDk.woff2`
  - `ebgaramond/v33/SlGFmQSNjdsmc35JDF1K5GRwUjcdlttVFm-rI7e8QL99U6g.woff2` (italic)
  - `imfellenglish/v14/Ktk1ALSLW8zDe0rthJysWrnLsAzHEKOY.woff2`
  - `imfellenglish/v14/Ktk3ALSLW8zDe0rthJysWrnLsAzHFZOafYs.woff2` (italic)
  - `kalam/v18/YA9dr0Wd4kDdMthROCc.woff2` (400)
  - `kalam/v18/YA9Qr0Wd4kDdMtDqHTLMkiQ.woff2` (700)
  - `specialelite/v20/XLYgIZbkc4JPUL5CVArUVL0ntnAOSA.woff2`

  The licenses come from `https://raw.githubusercontent.com/google/fonts/main/`: `ofl/caveat/OFL.txt`, `ofl/ebgaramond/OFL.txt`, `ofl/imfellenglish/OFL.txt`, `ofl/kalam/OFL.txt` and `apache/specialelite/LICENSE.txt`. Expected sizes in bytes, in the same order as the font list: 74932, 44336, 25388, 59880, 57808, 22336, 22144, 53296. Stop if any size differs.

- [ ] **Step 2: Write the failing tests**

```python
FONTS = {"caveat.woff2": 74932, "eb-garamond.woff2": 44336, "eb-garamond-italic.woff2": 25388,
         "im-fell-english.woff2": 59880, "im-fell-english-italic.woff2": 57808, "kalam-400.woff2": 22336,
         "kalam-700.woff2": 22144, "special-elite.woff2": 53296}
STYLE_FILES = ["styles/book.css", "styles/binder.css", "styles/recipe-box.css"]

@pytest.mark.parametrize("page", PAGES)
def test_pages_load_every_cookbook_style_after_the_base_styles(page):
    html = read(page)
    assert all(html.index(f'href="{f}"') > html.index('href="styles.css"') for f in STYLE_FILES)

def test_fonts_are_the_approved_files_with_their_licenses():
    folder = os.path.join(FRONTEND, "fonts")
    woff2 = {n: os.path.getsize(os.path.join(folder, n)) for n in os.listdir(folder) if n.endswith(".woff2")}
    assert woff2 == FONTS
    for family in ("caveat", "eb-garamond", "im-fell-english", "kalam"):
        assert os.path.isfile(os.path.join(folder, f"{family}-OFL.txt"))
    assert os.path.isfile(os.path.join(folder, "special-elite-LICENSE.txt"))
    for name in STYLE_FILES:
        css = read(name)
        assert "http" not in css and "@import" not in css
        for url in re.findall(r'url\("\.\./fonts/([^"]+)"\)', css):
            assert url in FONTS, (name, url)
```

Update `test_service_worker_saves_every_file_the_app_needs`: "served" now also lists `styles/*.css`, which must be in `SHELL`, while nothing under `fonts/` may be. In `service_worker.test.js`:
- add **"fonts are saved the first time they're used and come from the copy after that"**: request `${ORIGIN}/fonts/kalam-400.woff2` online and get `fresh …`, then go offline and still get it; an uncached font offline rejects with `TypeError`;
- change the activate test so `caches.keys()` returns `["foodie-shell-v0", "foodie-shell-v1", "foodie-fonts-v1"]` and the deleted list is `["foodie-shell-v0"]`.

- [ ] **Step 3: Run them to see them fail**

Run: `infra/.venv/Scripts/python.exe -m pytest backend/tests/test_frontend.py -q`
Expected: FAIL on the missing links and `styles/` files, and the font test.

- [ ] **Step 4: Implement** the style file stubs, the links and the `sw.js` changes in the Interfaces block.

- [ ] **Step 5: Run the full suite to see it pass**

Run: `infra/.venv/Scripts/python.exe -m pytest backend/tests infra/tests -q`
Expected: all pass. Then repeat the Legacy fingerprint for signed-out Home: still identical.

- [ ] **Step 6: Commit** with the message "Self-host the cookbook fonts; add style files and offline font caching".

---

### Tasks 4–6: One style each

Every style task has the same shape. Each writes one file, scoped entirely under `html[data-style="<name>"]`.

**Files:**
- Modify: `frontend/styles/<name>.css`
- Test: the Task 3 tests (`http`, `@import` and font URLs) and the browser checks below

**Interfaces:**
- Consumes:
  - the hooks from Task 1 (`.recipe-sheet`, `.recipe-chapter`, `.recipe-kitchen`, `.card-kitchen`, `--heading-font`);
  - the font families from Task 3;
  - the season's `--accent`/`--family`;
  - `html[data-decorations="off"]`;
  - `html[data-mode="dark"]`.
- Produces: `.style-swatch[data-swatch="<name>"]`, a small recipe card for Appearance. It holds a `.swatch-title` and a `.swatch-line` (×2), in the style's own look, independent of the page's style. Task 7 builds the markup.

**Each style file, in order:**
1. the palettes for light and dark (hex, see Global Constraints);
2. `--heading-font`;
3. the page background and header;
4. `.recipe-sheet` and the recipe page touches;
5. `.recipe-card` and `.card-kitchen`;
6. forms, buttons and dialogs (fonts and colors only);
7. `html[data-decorations="off"]` overrides;
8. narrow screens (`@media (max-width: 600px)`);
9. the swatch.

| Task | `<name>` | Signature touches (from the spec, section 2) | Decorations off removes |
|---|---|---|---|
| 4 | `book` | EB Garamond for headings and recipe text; small-caps `.recipe-chapter`; centered title with a `❦` ornament (a pseudo-element); a drop cap on the description; a ribbon in `--accent` on `.recipe-sheet`; stacked page edges | the ribbon and the page edges (the ornament and the drop cap stay) |
| 5 | `binder` | IM Fell English headings; Special Elite for ingredients and steps; the description styled as a Caveat note at the top right (it moves under the title below 600 px); three punch holes; aged edges and one faint coffee ring (gradients) | the holes, the ring, the aged edges and the note's tilt |
| 6 | `recipe-box` | ruled index-card `.recipe-sheet` and cards (blue lines, red margin, red top rule); Kalam title and lists; `.recipe-kitchen` in Caveat; `.recipe-chapter` as a small tab; tape and a slight tilt on cards (alternating, under 1.5°) | the tape and the tilts (the ruled lines stay) |

- [ ] **Step 1: Write the style** in the order above.

- [ ] **Step 2: Run the frontend tests**

Run: `infra/.venv/Scripts/python.exe -m pytest backend/tests/test_frontend.py -q`
Expected: all pass.

- [ ] **Step 3: Run the contrast check.** Paste this into the local site with the style chosen:

```js
// Contrast of the style's colors in every season and mode (plus a pale custom accent).
const seasons = RecipeTheme.SEASONS, root = document.documentElement, out = [];
for (const accent of [null, "#f5e663"]) for (const season of seasons) for (const mode of ["light", "dark"]) {
  RecipeTheme.apply({ ...RecipeTheme.get(), season, mode, accents: accent ? { [season]: accent } : {} });
  const v = (n) => getComputedStyle(root).getPropertyValue(n).trim();
  const c = (a, b) => RecipeTheme.contrast(v(a), v(b));
  const checks = { text_bg: c("--text", "--bg"), text_surface: c("--text", "--surface"), muted_surface: c("--muted", "--surface"),
                   accent_surface: c("--accent", "--surface"), family_surface: c("--family", "--surface") };
  for (const [k, ratio] of Object.entries(checks)) if (!(ratio >= 4.5)) out.push(`${season}/${mode}/${accent || "default"} ${k} ${ratio.toFixed(2)}`);
}
RecipeTheme.apply(RecipeTheme.get()); out.length ? out : "all pass";
```

Expected: `"all pass"`.

- [ ] **Step 4: Check by eye in the browser.** For each check, take a screenshot.
  - **Pages:** Home, a recipe (public, family and draft), My recipes, the recipe form, sign in and Appearance.
  - **Settings:** fall light, winter dark, and one more season; decorations off; Modern sans (the computed `h1` font should be `system-ui…`); text size Large.
  - **Widths:** desktop and 375 px. `document.documentElement.scrollWidth <= innerWidth` should hold.
  - **Long content:** a recipe with a 200-character ingredient, a 2,000-character step and 60 steps, which should wrap cleanly.
  - **Loading:** reloading with the style chosen shows no flash of Legacy.

- [ ] **Step 5: Repeat the Legacy fingerprint** for signed-out Home and a recipe page. It should be identical.

- [ ] **Step 6: Commit** with the message "Add the <shown name> cookbook style".

---

### Task 7: The "Cookbook style" picker in Appearance

**Files:**
- Modify: `frontend/app.js` (`appearanceView`)
- Modify: `frontend/styles.css` (`.style-grid`, `.style-tile` and the Legacy swatch `.style-swatch[data-swatch="legacy"]`)
- Test: `backend/tests/test_frontend.py`

**Interfaces:**
- Consumes: `Theme.STYLES` and `Theme.resolvedStyle()` (Task 2), and each style's `.style-swatch[data-swatch]` (Tasks 4–6).
- Produces: a first settings section, **"Cookbook style"**, with one `button.style-tile` per style, in the order Bound book, Family binder, Recipe box, Legacy.
  - Each tile has `aria-pressed` and holds a `.style-swatch[data-swatch=<name>]` (with `.swatch-title` "Pumpkin Bread" and two `.swatch-line`), the shown name, and a one-line description.
  - The descriptions: "A printed family cookbook" / "Hole-punched pages from a well-used binder" / "Handwritten index cards from the recipe tin" / "The site's original look".
  - Clicking a tile calls `update({ style })`.
  - "Reset to defaults" calls `update({ ...Theme.DEFAULTS, accents: {}, style: "book" })`.

- [ ] **Step 1: Write the failing test `test_appearance_offers_every_cookbook_style`**

```python
def test_appearance_offers_every_cookbook_style():
    source = read("app.js")
    view = source[source.index("function appearanceView("):source.index("// ---------- sign in")]
    assert '"Cookbook style"' in view and "Theme.STYLES" in view and 'class: "style-tile"' in view
    assert "update({ style" in view and 'style: "book" })' in view
    for name in ("Bound book", "Family binder", "Recipe box", "Legacy"):
        assert name in view
```

- [ ] **Step 2: Run it to see it fail**

Run: `infra/.venv/Scripts/python.exe -m pytest backend/tests/test_frontend.py -k cookbook_style -q`
Expected: FAIL.

- [ ] **Step 3: Implement the section and the tile styles.**

- [ ] **Step 4: Run the frontend tests to see them pass**

Run: `infra/.venv/Scripts/python.exe -m pytest backend/tests/test_frontend.py -q`
Expected: all pass.

- [ ] **Step 5: Check it in the browser.**
  - Each tile looks like its own style whatever the page's style is.
  - Clicking switches the whole page at once, and `aria-pressed` follows.
  - Tab and Enter work.
  - Clicking book → binder → recipe box → Legacy → book → Legacy leaves nothing behind. Signed-out Home should then match the Legacy fingerprint.
  - "Reset to defaults" chooses the book.
  - At 375 px, the tiles sit two per row with no overflow.

- [ ] **Step 6: Commit** with the message "Choose the cookbook style in Appearance".

---

### Task 8: The one-time note for existing members

**Files:**
- Modify: `frontend/theme.js` (`STYLE_RELEASED_AT`, `needsStyleNote`)
- Modify: `frontend/app.js` (`styleNote`, `showStyleNoteIfNeeded`)
- Modify: `frontend/styles.css` (`.style-note`, which works in Legacy and is restyled by each style file if needed)
- Test: `backend/tests/theme.test.js`, `backend/tests/test_frontend.py`

**Interfaces:**
- Produces: `RecipeTheme.needsStyleNote(profile) -> boolean`. It's true only when `profile` exists, `profile.createdAt < STYLE_RELEASED_AT` (ISO strings compare correctly), and `!profile.preferences?.style`.
- Produces (`app.js`): `showStyleNoteIfNeeded()`.
  - It shows the note, built once with the exact copy from Global Constraints, just below `#notice`.
  - It's called after `loadMe()` in `start()`, and after a sign-in.
  - "Got it" calls `savePreferences({ ...Theme.get(), style: Theme.resolvedStyle() })` and hides the note; "Open Appearance" goes to `#/appearance`.
  - Picking a style hides it too.

- [ ] **Step 1: Write the failing tests** in `theme.test.js`, under **"the note is for members from before the release who haven't chosen a style"**:
  - `needsStyleNote({ createdAt: "2026-11-02T10:00:00+00:00", preferences: null })` → `true`;
  - the same profile with `preferences: { season: "fall" }` → `true`;
  - with `preferences: { style: "binder" }` → `false`;
  - with `createdAt: "2026-12-05T10:00:00+00:00"` → `false`;
  - `needsStyleNote(null)` → `false`.

  In `test_frontend.py`, add `test_style_note_says_exactly_what_was_agreed`: `app.js` contains the note copy, "Open Appearance" and "Got it", and the "Got it" handler passes `style: Theme.resolvedStyle()`.

- [ ] **Step 2: Run them to see them fail**

Run: `infra/.venv/Scripts/python.exe -m pytest backend/tests/test_frontend.py -k "theme_script or style_note" -q`
Expected: FAIL.

- [ ] **Step 3: Implement.**

- [ ] **Step 4: Run the full suite to see it pass**

Run: `infra/.venv/Scripts/python.exe -m pytest backend/tests infra/tests -q`
Expected: all pass.

- [ ] **Step 5: Check it in the browser.** The local seed accounts were created before 2026-12-01, so alice sees the note.
  - "Got it" hides it, and it stays gone after a reload and on a fresh sign-in.
  - A brand-new local account doesn't see it (fake its `createdAt` in the test if the local date is before the cut-off).
  - It reads well in all four styles and at 375 px.

- [ ] **Step 6: Commit** with the message "Tell existing members about the new look once".

---

### Task 9: Final checks and documentation

**Files:**
- Modify: `CHANGELOG.md`, `README.md` (the feature list), `docs/files.md` (each new file and test), `docs/architecture.md` (§6 Frontend, plus decision 23: "Cookbook styles as one file per style, all linked and scoped by `data-style`"), `docs/operations.md` (a new "Adding a cookbook style or a font" section)
- Add: the spec and this plan (both already in `docs/superpowers/`)

- [ ] **Step 1: Run the whole suite and the security scan**

Run: `infra/.venv/Scripts/python.exe -m pytest backend/tests infra/tests -q` and `infra/.venv/Scripts/python.exe -m bandit -r backend/recipe_api backend/mail_forwarder -q --severity-level medium`
Expected: all pass; bandit exits 0.

- [ ] **Step 2: The last browser pass.**
  - The Legacy fingerprint matches on every baseline page in both modes.
  - Each style's main checks from Tasks 4–6 hold on one desktop and one 375 px screenshot.
  - Offline in the installed app, a style whose fonts were never loaded shows fallback fonts and nothing breaks (Chrome DevTools, *Offline*).

- [ ] **Step 3: Write the docs.** In the CHANGELOG, record what changed for members, how it works, the tests, and the browser checks with their results.

- [ ] **Step 4: Commit** with the message "Document the cookbook styles". Then show the owner the branch's commits, and ask before merging to `main` and pushing.

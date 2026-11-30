# Design: cookbook styles ("heirloom" looks)

Status: **approved by the owner**, 2026-11-30; built on branch `cookbook-styles`.

## 1. Intent

The owner wants Family Foodie Book to feel like **a cookbook that has been in the family for generations**, not a generic web app. Rather than pick one look, members choose for themselves: three heirloom styles plus today's look, kept as **Legacy**.

The owner also wants to **learn from the code**: the main pieces are posted in the conversation with explanations as they're built, so the code should be easy to read as well as correct.

## 2. What members get

A new **Cookbook style** choice at the top of the Appearance page, with four preview tiles showing a small recipe card in each style:

| Style | Feel | Signature touches |
|---|---|---|
| **Bound book** (`book`) | A printed, cloth-bound family cookbook. Elegant and the easiest to read. | Book typeface (EB Garamond) for headings *and* recipe text; a small-caps "chapter" line; centered title with an ornament (❦); drop cap on the description; a ribbon bookmark; stacked page edges. |
| **Family binder** (`binder`) | Hole-punched pages that have been through a lot of kitchens. The most lived-in. | Aged paper with a faint coffee ring and darker edges; old-press headings (IM Fell English); typewritten ingredients and steps (Special Elite); the description as a handwritten note (Caveat); punch holes down the left. |
| **Recipe box** (`recipe-box`) | Grandma's tin of index cards. The most personal and playful. | Ruled index cards (blue lines, red margin line, red top rule); a handwritten title and list (Kalam); "From the kitchen of *name*" in handwriting (Caveat); a strip of tape and a slight tilt; a tab label. |
| **Legacy** (`legacy`) | Today's site, unchanged. | Exactly what the site looks like now. |

Mockups were shown and agreed in the brainstorming session (`.superpowers/brainstorm/…/heirloom-directions-v2.html`, not committed).

## 3. Goals, non-goals, anti-goals

**Goals**
- All four styles selectable in Appearance, saved to the account (like the season) and on the device for signed-out visitors.
- Each heirloom style works with **every season** (its colors tint the ink, rules and ribbon), **light and dark**, **both text sizes**, **decorations on and off**, and **custom accent colors**.
- Every page takes on the style; the recipe page and recipe cards get the signature touches.
- No flash of the wrong style while a page loads.
- Works offline in the installed app, like the rest of the site.

**Non-goals (not now)**
- Recipe categories ("Breads", "Soups"). There's no such field, so the book's chapter line and the card's tab show who can see the recipe instead: "Family recipe", "Public recipe", or "Draft".
- Different page *layouts* per style (a real tin box, two-page spreads). Layout stays the same; styles change how it looks.
- Photos, page numbers, a print stylesheet, per-recipe handwritten notes from family members.
- Ingredient "leader dots" (`butter …… ½ cup`) from the book mockup: ingredients are free text, so name and amount can't be split reliably.

**Anti-goals (a failure even if it "works")**
- Legacy looks any different from today.
- Text that's hard to read: handwriting or typewriter fonts used for long paragraphs, or contrast below WCAG AA.
- Forms, buttons or navigation that are harder to use than today.
- A flash of Legacy (or another style) before the chosen one appears.
- Members who stay on Legacy downloading the new fonts.

## 4. Constraints

- **Content Security Policy:** scripts, styles and fonts only from the site itself; no inline `style="…"` attributes or `<style>` blocks. Fonts must be **self-hosted**. (Setting CSS variables from JavaScript, as the accent colors do, is allowed.)
- **No build step:** plain HTML, CSS and JavaScript files, served as they are.
- **Offline app:** every file the pages need must be in the service worker's list (`SHELL` in `sw.js`); `test_frontend.py` enforces this.
- **Saved preferences are strict:** the API's `Preferences` model rejects unknown fields, so `style` must be added there.
- **Font licenses:** each font's license file ships next to it.

## 5. Approaches considered

1. **One style switch, like the seasons:** one extra stylesheet holding all three styles. Least repetition; the reader has to keep three styles in their head at once.
2. **A separate stylesheet per style** (**the owner's pick**): `styles/book.css`, `styles/binder.css`, `styles/recipe-box.css`. Each file reads on its own, which suits learning. The cost is some repeated rules between files.
3. **Different page layouts per style in `app.js`** (ruled out): closest to the mockups, but every page and every future feature would be written up to four times.

**Refinement of approach 2 (my call):** all three files are linked on every page, and each one's rules apply only under its own `data-style` attribute, instead of `theme.js` swapping a single file in and out. Swapping would load the chosen file *after* the page starts drawing (a flash of the wrong look), and the Appearance previews need all four styles at once. The cost is about 10–20 KB of extra CSS per first visit, cached afterwards; fonts are still only downloaded for the style in use, because browsers fetch a font only when text actually uses it.

## 6. How it's built

### 6.1 Files

```
frontend/
  styles.css            unchanged look (Legacy), plus the hooks in 6.4 hidden by default
  styles/book.css       everything for the bound book, scoped to [data-style="book"]
  styles/binder.css     ... [data-style="binder"]
  styles/recipe-box.css ... [data-style="recipe-box"]
  fonts/                8 .woff2 files + their license files
```

`index.html`, `privacy.html` and `terms.html` link the three style files right after `styles.css`.

### 6.2 Fonts (8 files, 360,120 bytes, from fonts.gstatic.com, Latin subset)

| Family | Files | Size | License | Used by |
|---|---|---|---|---|
| EB Garamond | regular (variable 400–600), italic | 44,336 + 25,388 | SIL OFL 1.1 | book |
| IM Fell English | regular, italic | 59,880 + 57,808 | SIL OFL 1.1 | binder |
| Special Elite | regular | 53,296 | Apache 2.0 | binder |
| Caveat | variable (500–700) | 74,932 | SIL OFL 1.1 | binder, recipe box |
| Kalam | 400, 700 | 22,336 + 22,144 | SIL OFL 1.1 | recipe box |

- Each style file declares the `@font-face` rules it uses, so it's self-contained, with `font-display: swap`. A visitor on the book downloads about 70 KB of fonts, the recipe box about 119 KB, the binder about 246 KB; Legacy, none.
- **Offline:** fonts are *not* in `SHELL` (that would make every visitor download all 352 KB). Instead `sw.js` saves a font the first time it's used and serves it from the saved copy afterwards (fonts never change). Offline before a font was ever used, the style falls back to the system serif.
- **Download approved by the owner** (2026-11-30): exactly these 8 files from fonts.gstatic.com, plus each family's license text.

### 6.3 Choosing and remembering the style

- `theme.js`: `DEFAULTS.style = "book"`; `normalize()` accepts only `legacy`, `book`, `binder`, `recipe-box` (anything else becomes the default); `apply()` sets `<html data-style="…">` alongside `data-season`, before the page first draws.
- API: `Preferences.style: Literal["legacy", "book", "binder", "recipe-box"] | None = None`. `None` means "never chosen" and is shown as the book; keeping it empty (rather than defaulting to `"book"` on the server) is what lets the one-time note below tell who hasn't chosen yet.
- **Current members switch to the book, with a one-time note** (the owner's choice). A signed-in member whose account was created before this release, and whose saved preferences have no `style` yet, sees a small dismissible note at the top of the page: *"New look! Family Foodie Book now looks like a family cookbook. You can choose another style, or the old look (Legacy), in Appearance."* It has a link to Appearance and a "Got it" button. "Got it", or picking any style, saves `style` to the account, so the note never shows again on any device. Members who joined after the release never see it. (The note's exact look is the builder's; it follows the style and works without colors alone.)
- Appearance: a **Cookbook style** section at the top with four preview tiles, each a small recipe card drawn by its own style file through a `.style-swatch[data-swatch="…"]` class (Legacy's in `styles.css`). Unlike the season previews, a tile can't simply carry its own `data-style`: style rules are written as "inside a page of this style", so a Legacy tile on a book page would match the book's rules too. Picking one saves it like the other settings. "Reset to defaults" resets it to the book.
- **Existing settings keep working:**
  - *Heading font → Modern sans* still makes headings sans in every style.
  - *Text size → Large* scales everything as today.
  - *Seasonal decorations → off* turns off the extras: textures, stains, tape, tilts, ribbon, punch holes. The style's fonts and colors stay.
  - *Custom accent colors* still flow through `--accent`, which the styles use for ink, rules and ribbons.

### 6.4 Small hooks in `app.js` (hidden in Legacy)

The styles need a little markup that doesn't exist today. `styles.css` hides these, so Legacy is unchanged; each style file shows what it needs:

- On the recipe page: a wrapper around the recipe (`.recipe-sheet`), a **chapter line** ("Family recipe" / "Public recipe" / "Draft") and a **kitchen line** ("From the kitchen of *author*").
- On recipe cards: the same kitchen line.

### 6.5 What each page gets

- **Every page:** the style's paper background, fonts, header and colors.
- **Recipe page and recipe cards** (Home, My recipes, a family's page): the signature touches in section 2.
- **Forms, buttons, navigation, dialogs, auth pages, Appearance, policy pages:** the style's typography and colors only. Inputs and buttons keep clear, readable fonts and today's shapes and sizes (at least 44 px tall on touch).
- **Long text** (steps in the book and binder, comments everywhere) stays in a readable face at body size or larger: the binder's typewriter face is for ingredients and steps (short lines); handwriting is for titles, notes and names only.
- **Narrow screens (375 px):** side-by-side parts stack; the binder's margin note sits under the title; tilts are reduced so nothing overflows; no horizontal scrolling.

### 6.6 Dark mode (direction; exact colors are the builder's)

- **Book:** "reading by lamplight": a dark warm page with cream text and the season's ink.
- **Binder:** dark aged paper with light typewriter text; the coffee ring and edges become lighter, not darker.
- **Recipe box:** a dark index card with faint light ruled lines and light handwriting.
- All text at least **4.5:1** contrast against its background, and controls and rules at least **3:1**, in every season.

## 7. Acceptance checks

- **Legacy is pixel-identical** to today: screenshots of Home, a recipe, a form and Appearance before and after, in two seasons, light and dark.
- Each heirloom style checked by eye on Home, a recipe page, My recipes, the recipe form, sign in and Appearance, in all 4 seasons × light and dark, at desktop and 375 px width, with decorations on and off and text size large.
- No flash of another style when loading any page with each style chosen.
- Contrast measured for body text, muted text and the accent in each style × season × mode.
- Tests:
  - the API accepts the four styles, rejects others and defaults to the book;
  - the one-time note shows only to members from before the release with no saved style, and "Got it" saves the style;
  - pages link style files that exist;
  - every style file and font is accounted for (style files in `SHELL`, fonts cached when used, license files present);
  - the service worker caches a font on first use and serves it offline;
  - the CSP rules still pass (no inline styles).
- Docs: CHANGELOG, README, `docs/files.md` (each new file), `docs/architecture.md` (decision log), `docs/operations.md` (adding a style or font).

## 8. Left to the builder

Exact colors, sizes, spacing and textures; preview tile content; how each signature touch is drawn in CSS; whether shared rules (like hiding the hooks) live in `styles.css` or repeat per file; the tests' exact shape.

## 9. Decisions

**The owner's:** all three heirloom styles plus Legacy as choices; a separate stylesheet per style; current members switch to the book with a one-time note; the 8 fonts may be downloaded and self-hosted; the code is posted in the conversation to review and learn from.

**Calls I made (for the owner to check):**

1. **Bound book is the default** for everyone; Legacy is one click away in Appearance.
2. All three style files load on every page, each applying only to its own style (section 5).
3. Fonts are self-hosted and cached offline when first used, not all up front.
4. The chapter line and tab show who can see the recipe ("Family recipe", "Public recipe", "Draft") since there are no categories.
5. Decorations off removes the extras but keeps each style's fonts and colors.
6. Ingredient leader dots and page numbers from the mockups are left out.
7. The one-time note is per account, and only for members who joined before the release.
8. Opening Appearance downloads all three styles' fonts (about 352 KB, once), because its previews show every style. Other pages only download the chosen style's fonts.

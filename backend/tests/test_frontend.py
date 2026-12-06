"""Checks on the plain-JS frontend that don't need a browser: every API path
app.js calls is a route API Gateway forwards, the scripts parse, and the HTML
pages link files and anchors that exist and keep to the site's CSP."""

import json
import os
import re
import shutil
import struct
import subprocess
import sys

import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
FRONTEND = os.path.join(ROOT, "frontend")
sys.path.insert(0, os.path.join(ROOT, "infra"))

from recipe_stack import ROUTES  # noqa: E402

# api("/path") or api(`/path/${id}`), optionally followed by { method: "POST" ... }.
API_CALL = re.compile(r'api\((["`])(/[^"`]*)\1(?:\s*,\s*\{\s*method:\s*"([A-Z]+)")?')


def frontend_calls():
    with open(os.path.join(FRONTEND, "app.js"), encoding="utf-8") as f:
        source = f.read()
    return [(method or "GET", path) for _, path, method in API_CALL.findall(source)]


def gateway_route_for(method, path):
    for route_path, route_method, _ in ROUTES:
        pattern = "^" + re.sub(r"\\\{\w+\\\}", r"[^/]+", re.escape(route_path)) + "$"
        if route_method == method and re.match(pattern, path):
            return route_path
    return None


def test_frontend_api_calls_have_gateway_routes():
    calls = frontend_calls()
    assert len(calls) > 15, "the regex stopped finding api() calls in app.js"
    # ${...} in a template literal stands for one path segment, like {id} in a route.
    missing = [(m, p) for m, p in calls if not gateway_route_for(m, re.sub(r"\$\{[^}]+\}", "x", p))]
    assert not missing


PAGES = ["index.html", "privacy.html", "terms.html"]
POLICY_PAGES = ["privacy.html", "terms.html"]


def read(name):
    with open(os.path.join(FRONTEND, name), encoding="utf-8") as f:
        return f.read()


@pytest.mark.parametrize("page", PAGES)
def test_pages_reference_files_that_exist(page):
    # A missing file isn't a 404 on the live site: private S3 behind CloudFront answers 403.
    # Local paths only (no mailto: or https:), without any #anchor; "/" is the home page.
    refs = {ref.lstrip("/") for ref in re.findall(r'(?:href|src)="(?![a-z]+:)([^"#]*)', read(page))} - {""}
    assert {"favicon.ico", "favicon.svg", "apple-touch-icon.png", "styles.css", "theme.js"} <= refs
    if page == "index.html":
        assert {"app.js", "privacy.html", "terms.html", "manifest.json"} <= refs
    assert [r for r in refs if not os.path.isfile(os.path.join(FRONTEND, r))] == []
    # Browsers also fetch /favicon.ico on their own, whatever the page links.
    assert os.path.isfile(os.path.join(FRONTEND, "favicon.ico"))


@pytest.mark.parametrize("page", PAGES)
def test_pages_keep_to_the_content_security_policy(page):
    # The CSP (infra/recipe_stack.py) allows only same-origin scripts and styles:
    # inline ones would be blocked on the live site but still work locally.
    html = read(page)
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html), "inline <script>"
    assert "<style" not in html
    assert not re.search(r'\sstyle="', html), "inline style attribute"
    assert not re.search(r'\son[a-z]+="', html), "inline event handler"


@pytest.mark.parametrize("page", PAGES)
def test_every_page_links_both_policies_in_the_footer(page):
    footer = re.search(r'<footer class="site-footer">(.*?)</footer>', read(page), re.S).group(1)
    assert 'href="privacy.html"' in footer
    assert 'href="terms.html"' in footer


@pytest.mark.parametrize("page", POLICY_PAGES)
def test_policy_anchor_links_point_at_headings_that_exist(page):
    # Covers the contents lists and the cross-links such as terms.html#who-can-use.
    html = read(page)
    links = re.findall(r'href="([a-z]*\.html)?#([\w-]+)"', html)
    assert len(links) > 10
    ids = {name: set(re.findall(r'\sid="([\w-]+)"', read(name))) for name in POLICY_PAGES}
    missing = [f"{target}#{anchor}" for target, anchor in links if anchor not in ids[target or page]]
    assert missing == []


@pytest.mark.parametrize("page", POLICY_PAGES)
def test_policy_pages_have_a_date_and_a_contact(page):
    html = read(page)
    assert re.search(r"Effective \w+ \d{1,2}, \d{4}", html)
    assert 'href="mailto:support@familyfoodiebook.com"' in html


def test_every_page_link_goes_to_a_page_the_router_handles():
    # A link to a page route() doesn't know silently falls through to the home feed.
    source = read("app.js")
    router = source[source.index("async function route()"):source.index("// Errors thrown from form")]
    handled = set(re.findall(r'page === "([a-z-]+)"', router)) | {""}
    # Every "#/page..." string in the app, except prefix checks like startsWith("#/sign").
    linked = set(re.findall(r'(?<!startsWith\()[`"]#/([a-z-]*)', source))
    assert {"mine", "family", "recipe", "new", "edit", "signin", "signup"} <= linked
    assert linked - handled == set()


def test_sign_up_requires_agreeing_to_both_policies():
    source = read("app.js")
    sign_up = source[source.index("function signUpView()"):source.index("function confirmView()")]
    assert sign_up.count('h("input", { type: "checkbox", required: true })') == 2
    assert 'policyLink("terms.html", "Terms of Service")' in sign_up
    assert 'policyLink("privacy.html", "Privacy Policy")' in sign_up
    # The handler also refuses to call Cognito until both are ticked.
    assert sign_up.index("!terms.checked || !privacy.checked") < sign_up.index('cognito("SignUp"')


def test_saves_cant_be_pressed_twice_and_new_recipes_carry_a_submission_id():
    # Three taps on a slow Publish once saved one recipe three times.
    source = read("app.js")
    form = source[source.index("async function recipeFormView("):source.index("// ---------- family pages")]
    assert "newSubmissionId()" in form and "submissionId" in form
    assert form.count("whileSaving(") == 1 and "error.status === 409 && error.data?.recipeId" in form
    comments = source[source.index("async function recipeView("):source.index("async function recipeFormView(")]
    assert "whileSaving([postButton]" in comments
    families = source[source.index("async function familiesView("):source.index("async function familyDetailView(")]
    assert "whileSaving([createButton]" in families


def test_the_form_always_sends_the_cover_so_removing_it_sends_null():
    # The API keeps the cover when coverPhotoId is left out (an old tab), and removes it on null.
    source = read("app.js")
    assert "coverPhotoId: savablePhotoId(cover)," in source
    assert "const savablePhotoId = (slot) => (slot.photo && slot.photo.status !== \"rejected\" ? " \
           "slot.photo.photoId : null);" in source


def test_style_hooks_exist_and_legacy_hides_them():
    # The cookbook styles need a few elements Legacy doesn't show; styles.css hides them.
    source, css = read("app.js"), read("styles.css")
    recipe = source[source.index("async function recipeView("):source.index("async function recipeFormView(")]
    card = source[source.index("function recipeCard("):source.index("function recipeSection(")]
    for hook in ('class: "recipe-sheet"', 'class: "recipe-chapter"', 'class: "recipe-kitchen"'):
        assert hook in recipe
    assert 'class: "card-kitchen"' in card and "From the kitchen of" in card
    assert ".recipe-sheet { display: contents; }" in css
    assert ".recipe-chapter, .recipe-kitchen, .card-kitchen { display: none; }" in css
    assert "font-family: var(--heading-font, var(--serif));" in css


def test_only_short_descriptions_are_marked_for_a_handwritten_note():
    # Handwriting is for short notes: the binder turns only these descriptions into one.
    source = read("app.js")
    recipe = source[source.index("async function recipeView("):source.index("async function recipeFormView(")]
    assert '"data-short": recipe.description.length <= 160 ? "" : null' in recipe


def test_long_words_in_recipes_wrap_instead_of_widening_the_page():
    # A 72-letter word in an ingredient once made the recipe page 620px wide on a 375px phone.
    css = read("styles.css")
    assert ".recipe-layout > * { min-width: 0; }" in css
    assert ".recipe-title, .card-title, .card-desc, .description, .ingredients li, .steps li "            "{ overflow-wrap: anywhere; }" in css


def test_appearance_offers_every_cookbook_style():
    source = read("app.js")
    view = source[source.index("function appearanceView("):source.index("// ---------- sign in")]
    assert '"Cookbook style"' in view and "Theme.STYLES" in view and 'class: "style-tile"' in view
    assert "update({ style" in view and 'style: "book" })' in view
    for name in ("Bound book", "Family binder", "Recipe box", "Legacy"):
        assert name in view
    # Every style has a preview: the heirloom ones in their own files, Legacy in styles.css.
    for name in ("book", "binder", "recipe-box"):
        assert f'.style-swatch[data-swatch="{name}"]' in read(f"styles/{name}.css")
    assert '.style-swatch[data-swatch="legacy"]' in read("styles.css")


def test_style_note_says_exactly_what_was_agreed():
    # Members from before the cookbook styles see this once; the wording was agreed with the owner.
    source = read("app.js")
    assert ('"New look! Family Foodie Book now looks like a family cookbook. '
            'You can choose another style, or the old look (Legacy), in Appearance."') in source
    assert '"Open Appearance"' in source and '"Got it"' in source
    note = source.split("function showStyleNoteIfNeeded(")[1]
    note = note.split("\nfunction ")[0]  # up to the next function
    # "Got it" saves the style being shown, so it counts as a choice and the note never returns.
    assert "style: Theme.resolvedStyle()" in note and "Theme.needsStyleNote(" in note


def test_photos_announcement_says_exactly_what_was_agreed():
    source = read("app.js")
    for text in ("PHOTOS ARE NOW ABLE TO BE ADDED!",
                 "Show off the finished dish and snap each step so your family can cook along. "
                 "Add photos when you write or edit a recipe.",
                 "Show me how", "Got it",
                 "New here? Take a quick tour of Family Foodie Book.", "Take the tour", "Not now"):
        assert f'"{text}"' in source, text
    assert 'aria-label": "New: recipe photos"' in source
    # The announcement's buttons mark both notes seen, one after the other.
    handler = source.split("async function dismissAnnouncement(")[1].split("\nfunction ")[0].split("\nasync function ")[0]
    assert "photos-announcement" in handler and "tour-offer" in handler
    # The hold (no next note until a later load) is per account: signing out clears it.
    sign_out = source.split("async function signOut()")[1].split("\n}")[0]
    assert sign_out.index("holdNotes = false") < sign_out.index("showNotesIfNeeded()")
    # loadMe shows at most one note, through the one entry point.
    assert "showNotesIfNeeded();" in source.split("async function loadMe()")[1].split("\n}")[0]


def test_going_offline_keeps_you_signed_in():
    # A token refresh that can't reach Cognito must not clear the saved sign-in:
    # an installed app is often opened without a connection.
    source = read("app.js")
    id_token = source[source.index("async function idToken()"):source.index("async function signOut()")]
    assert id_token.index('if (error.code === "Network") throw new NetworkError()') < id_token.index("tokenStore.clear()")


def png_size(name):
    with open(os.path.join(FRONTEND, name), "rb") as f:
        header = f.read(24)
    assert header[:8] == b"\x89PNG\r\n\x1a\n", f"{name} isn't a PNG"
    return "{}x{}".format(*struct.unpack(">II", header[16:24]))


def test_manifest_makes_the_site_installable():
    manifest = json.loads(read("manifest.json"))
    assert manifest["name"] and manifest["short_name"]
    assert manifest["display"] == "standalone"
    assert manifest["start_url"] == manifest["scope"] == "./"  # relative, so beta and local dev work too
    # Chrome needs a 192 and a 512 px icon; Android crops "maskable" ones to its own shape.
    icons = {(icon["sizes"], icon.get("purpose", "any")): icon["src"] for icon in manifest["icons"]}
    assert {("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")} <= set(icons)
    for (sizes, _), src in icons.items():
        assert png_size(src) == sizes, src
    # The colors match the default (fall, light) look, so the splash screen doesn't flash.
    assert f'name="theme-color" content="{manifest["theme_color"]}"' in read("index.html")
    assert f'--bg: {manifest["background_color"]};' in read("styles.css")


def service_worker_shell():
    return re.findall(r'"([^"]+)"', re.search(r"const SHELL = \[(.*?)\];", read("sw.js"), re.S).group(1))


def test_service_worker_saves_every_file_the_app_needs():
    # A file left out of SHELL would be missing when the installed app opens offline.
    shell = set(service_worker_shell())
    served = {name for name in os.listdir(FRONTEND) if os.path.isfile(os.path.join(FRONTEND, name))}
    served |= {f"styles/{name}" for name in os.listdir(os.path.join(FRONTEND, "styles"))}
    served |= {f"tour/{name}" for name in os.listdir(os.path.join(FRONTEND, "tour"))}
    assert served - {"sw.js"} <= shell, "add new frontend files to SHELL in sw.js"
    # config.json is written by the deploy (and by the local dev server); "./" is the home page.
    assert shell - served == {"./", "config.json"}
    # Fonts are saved when first used instead, so nobody downloads fonts their style doesn't use.
    assert not [path for path in shell if path.startswith("fonts/")]


FONTS = {"caveat.woff2": 74932, "eb-garamond.woff2": 44336, "eb-garamond-italic.woff2": 25388,
         "im-fell-english.woff2": 59880, "im-fell-english-italic.woff2": 57808, "kalam-400.woff2": 22336,
         "kalam-700.woff2": 22144, "special-elite.woff2": 53296}
STYLE_FILES = ["styles/book.css", "styles/binder.css", "styles/recipe-box.css"]


@pytest.mark.parametrize("page", PAGES)
def test_pages_load_every_cookbook_style_after_the_base_styles(page):
    # After styles.css, so a style's rules win over the Legacy ones they replace.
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


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js isn't installed")
def test_service_worker_handles_only_the_sites_own_files():
    # Runs sw.js against a fake browser: see service_worker.test.js.
    result = subprocess.run(["node", "--test", os.path.join(os.path.dirname(__file__), "service_worker.test.js")],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js isn't installed")
def test_theme_script_behaves():
    # Runs theme.js against a fake page: see theme.test.js.
    result = subprocess.run(["node", "--test", os.path.join(os.path.dirname(__file__), "theme.test.js")],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js isn't installed")
def test_photo_helpers_behave():
    # Runs photos.js's sizing and text helpers: see photos.test.js.
    result = subprocess.run(["node", "--test", os.path.join(os.path.dirname(__file__), "photos.test.js")],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js isn't installed")
def test_tour_stops_behave():
    # Runs tour.js's stops and Back/Next helper: see tour.test.js.
    result = subprocess.run(["node", "--test", os.path.join(os.path.dirname(__file__), "tour.test.js")],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


TOUR_SAMPLES = ["tour/sample-recipe.json", "tour/sample-cover.jpg", "tour/sample-step.jpg"]


def test_tour_sample_recipe_is_bundled_and_saved_for_offline():
    shell = set(service_worker_shell())
    for name in TOUR_SAMPLES + ["tour.js"]:
        assert os.path.isfile(os.path.join(FRONTEND, name)), name
        assert name in shell, name
    # Small JPEGs made for the tour (photos are JPEG-only across the site).
    for name in TOUR_SAMPLES[1:]:
        with open(os.path.join(FRONTEND, name), "rb") as f:
            assert f.read(3) == b"\xff\xd8\xff", name
        assert os.path.getsize(os.path.join(FRONTEND, name)) < 60_000, name
    # The sample has the API's shape: a cover and a step photo, pointing at the bundled files.
    sample = json.loads(read("tour/sample-recipe.json"))
    assert sample["cover"]["fullUrl"] == "tour/sample-cover.jpg" and sample["cover"]["status"] == "ready"
    step_photos = [step["photo"] for step in sample["steps"] if step.get("photo")]
    assert step_photos and all(p["thumbUrl"] == p["fullUrl"] == "tour/sample-step.jpg" for p in step_photos)
    assert sample["ingredients"] and sample["visibility"] == "public"


def test_tour_is_offered_and_saves_nothing():
    source = read("app.js")
    html = read("index.html")
    assert html.index('src="tour.js"') < html.index('src="app.js"')
    # The account menu offers it; the announcement and the new-member offer start it too.
    menu = source.split("function accountMenu(")[1].split("\nfunction ")[0]
    assert '"Take the tour"' in menu and "startTour" in menu
    start = source.split("function startTour(")[1].split("\n}")[0]
    assert "navigate: tourNavigate" in start and "isDirty:" in start
    # While the tour shows the recipe form, the whole form is locked (a disabled fieldset
    # disables every input, file picker and button inside it) and save refuses to run.
    form = source.split("async function recipeFormView(")[1].split("\nasync function ")[0]
    assert "RecipeTour?.active()" in form
    assert 'h("fieldset", { class: "tour-lock", disabled: true }' in form
    assert "if (readOnly) return" in form
    # Only a page change the tour made itself locks the form: a member's own click on
    # "New recipe" mid-tour must get a usable form, whatever order the hashchange listeners run.
    assert "const readOnly = byTour && Boolean(window.RecipeTour?.active());" in form
    assert form.index("const byTour = routeByTour;") < form.index("await Promise.all(")
    navigate = source.split("function tourNavigate(")[1].split("\n}")[0]
    assert navigate.index("pendingTourHash = hash") < navigate.index("routeNow()")
    assert navigate.index("pendingTourHash = hash") < navigate.index("location.replace(hash)")
    router = source.split("async function route()")[1].split("\n}")[0]
    assert "routeByTour = pendingTourHash === (location.hash || \"#/\");" in router
    assert router.index("pendingTourHash = null;") < router.index("recipeFormView(")
    # When the member navigates away themselves, their navigation owns focus.
    tour_stop = read("tour.js").split("function stop(")[1].split("\n  }\n")[0]
    assert 'if (reason === "navigated") return;' in tour_stop
    assert tour_stop.index('if (reason === "navigated") return;') < tour_stop.index(".focus()")
    # The sample recipe page has no comments or edit buttons.
    assert 'page === "tour-sample"' in source


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js isn't installed")
@pytest.mark.parametrize("script", ["app.js", "theme.js", "photos.js", "tour.js", "sw.js"])
def test_frontend_scripts_parse(script):
    result = subprocess.run(["node", "--check", os.path.join(FRONTEND, script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr

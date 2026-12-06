"use strict";

// Recipe Book single-page app. Its own sign-in and sign-up pages talk to the
// Cognito user pool API directly (on the local dev server, to a fake Cognito),
// then the Python API is called with the ID token. All user text is inserted
// with textContent (see h()) to block XSS. Seasonal theming lives in theme.js.

let config;
const view = document.getElementById("view");
const nav = document.getElementById("nav");
const footer = document.getElementById("footer-links");
const notice = document.getElementById("notice");
const Theme = window.RecipeTheme;

// ---------- small DOM helper ----------

function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === false || value == null) continue;
    if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (key === "text") el.textContent = value;
    else el.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child == null || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

// Skips null/false like h() does: replaceChildren would print them as "null"/"false".
function render(...nodes) {
  view.replaceChildren(...nodes.flat().filter((node) => node != null && node !== false));
}

function showNotice(message) {
  notice.textContent = message;
  notice.hidden = !message;
}

// The site's own replacement for window.confirm(), styled with the season theme.
// A modal <dialog> keeps focus inside, makes the page behind it inert, and
// closes with Escape. Resolves true only when the confirm button is pressed.
// tone "danger" paints the confirm button red and starts focus on Cancel.
// content (optional) goes under the message, and gets focus; pass a function to
// receive the confirm button, so the content can disable it or change its label.
// cancelLabel null leaves out the Cancel button, for a dialog that only informs.
function confirmDialog({ title, message, content, confirmLabel = "OK", cancelLabel = "Cancel", tone = "primary" }) {
  return new Promise((resolve) => {
    // Every way out calls finish() directly. The dialog's own "close" event is only a backstop:
    // browsers fire it later as a queued task, which can be delayed (e.g. in a background tab).
    let done = false;
    const finish = (confirmed) => {
      if (done) return;
      done = true;
      if (dialog.open) dialog.close();
      dialog.remove();
      resolve(confirmed);
    };
    const cancel = cancelLabel === null ? null
      : h("button", { type: "button", class: "secondary", text: cancelLabel, onclick: () => finish(false) });
    const ok = h("button", { type: "button", class: tone === "danger" ? "danger-solid" : null, text: confirmLabel,
                             onclick: () => finish(true) });
    const extra = typeof content === "function" ? content(ok) : content;
    const dialog = h("dialog", { class: "site-dialog", "aria-labelledby": "site-dialog-title" },
      h("div", { class: "dialog-body" },
        h("div", { class: "auth-motif", "aria-hidden": "true" }),
        h("h2", { id: "site-dialog-title", text: title }),
        [message].flat().filter(Boolean).map((paragraph) => h("p", { text: paragraph })),
        extra,
        h("div", { class: "dialog-actions" }, cancel, ok)));
    // A click on the dimmed backdrop lands on the <dialog> itself (dialog-body fills its inside).
    dialog.addEventListener("click", (event) => { if (event.target === dialog) finish(false); });
    // Escape: browsers fire "cancel" (some skip it, e.g. Chrome's limits on repeated close
    // requests), so the key is handled directly as well.
    dialog.addEventListener("cancel", (event) => { event.preventDefault(); finish(false); });
    dialog.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        event.preventDefault();
        finish(false);
      }
    });
    dialog.addEventListener("close", () => finish(false));
    document.body.append(dialog);
    dialog.showModal();
    (extra?.querySelector?.("input, select, textarea") || (tone === "danger" && cancel || ok)).focus();
  });
}

// The full-size photo, in a modal <dialog> (Esc closes it natively). The opener is the
// button that was clicked, so focus goes back there for keyboard users.
function photoDialog({ src, alt, width, height }, opener) {
  const dialog = h("dialog", { class: "photo-dialog", "aria-label": alt },
    h("button", { type: "button", class: "photo-close secondary", "aria-label": "Close photo", text: "×",
                  onclick: () => dialog.close() }),
    h("img", { src, alt, width, height }));
  // A click on the backdrop lands on the <dialog> itself, since the image sits inside it.
  dialog.addEventListener("click", (event) => { if (event.target === dialog) dialog.close(); });
  dialog.addEventListener("close", () => { dialog.remove(); opener.focus(); });
  document.body.append(dialog);
  dialog.showModal();
}

// A recipe photo as readers see it. Only the author is ever sent photos that aren't ready,
// and they get a note instead of a picture. A <button> around the <img> makes it
// keyboard-friendly. cover uses the big image as the page's hero; step photos use the
// small thumbnail so the page stays light, and the big one loads only in the dialog.
function photoNode(photo, { alt, cover = false }) {
  if (photo.status !== "ready") {
    const text = photo.status === "rejected" ? "This photo isn't allowed" : "Checking…";
    return h("p", { class: "photo-note", text });
  }
  const shown = cover ? photo.fullUrl : photo.thumbUrl;
  // Width and height reserve the space, so nothing jumps when the image arrives.
  const size = cover ? { width: photo.width, height: photo.height }
                     : window.RecipePhotos.fitWithin(photo.width, photo.height, 400);
  const button = h("button", { type: "button", class: "photo-button" },
    h("img", { src: shown, alt, width: size.width, height: size.height, loading: cover ? null : "lazy" }));
  button.addEventListener("click", () => photoDialog({ src: photo.fullUrl, alt, width: photo.width, height: photo.height }, button));
  return h("div", { class: cover ? "recipe-photo recipe-cover" : "recipe-photo" }, button);
}

// A message to show on the next page, e.g. "Password changed" after a redirect.
let flashMessage = "";

function go(hash, message = "") {
  flashMessage = message;
  if (location.hash === hash) route();
  else location.hash = hash;
}

function formatDate(iso) {
  return new Date(iso).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
}

function capitalize(word) {
  return word.charAt(0).toUpperCase() + word.slice(1);
}

// ---------- auth (Cognito user pool API) ----------

// sessionStorage clears when the tab closes; "Keep me signed in" uses localStorage instead.
const session = {
  get(key) { try { return JSON.parse(sessionStorage.getItem(key)); } catch { return null; } },
  set(key, value) { try { sessionStorage.setItem(key, JSON.stringify(value)); } catch {} },
  remove(key) { try { sessionStorage.removeItem(key); } catch {} },
};

const tokenStore = {
  read() {
    for (const storage of [sessionStorage, localStorage]) {
      try {
        const tokens = JSON.parse(storage.getItem("tokens"));
        if (tokens) return tokens;
      } catch {}
    }
    return null;
  },
  write(tokens) {
    this.clear();
    try { (tokens.remember ? localStorage : sessionStorage).setItem("tokens", JSON.stringify(tokens)); } catch {}
  },
  clear() {
    for (const storage of [sessionStorage, localStorage]) {
      try { storage.removeItem("tokens"); } catch {}
    }
  },
};

// Keep in sync with the user pool's password policy in infra/recipe_stack.py.
const PASSWORD_RULES = [
  [/.{10,}/, "At least 10 characters"],
  [/[a-z]/, "A lowercase letter"],
  [/[A-Z]/, "An uppercase letter"],
  [/[0-9]/, "A number"],
];

const AUTH_MESSAGES = {
  NotAuthorizedException: "Incorrect email or password.",
  UserNotFoundException: "Incorrect email or password.",
  UsernameExistsException: "An account with this email already exists. Try signing in instead.",
  InvalidPasswordException: "That password doesn't meet the requirements.",
  CodeMismatchException: "That code isn't right. Check the email and try again.",
  ExpiredCodeException: "That code has expired. Send yourself a new one.",
  LimitExceededException: "Too many attempts. Please wait a few minutes and try again.",
  TooManyRequestsException: "Too many attempts. Please wait a few minutes and try again.",
  TooManyFailedAttemptsException: "Too many attempts. Please wait a few minutes and try again.",
  UserNotConfirmedException: "Please confirm your email address first.",
};

class AuthError extends Error {
  constructor(code, message) {
    super(message);
    this.code = code;
  }
}

// A request that couldn't reach the server at all: offline, or the connection dropped.
class NetworkError extends Error {
  constructor() {
    super(navigator.onLine === false
      ? "You're offline. Connect to the internet and try again."
      : "Couldn't reach Family Foodie Book. Check your connection and try again.");
  }
}

async function cognito(action, body) {
  let response;
  try {
    response = await fetch(config.cognitoEndpoint, {
      method: "POST",
      headers: {
        "Content-Type": "application/x-amz-json-1.1",
        "X-Amz-Target": `AWSCognitoIdentityProviderService.${action}`,
      },
      body: JSON.stringify({ ClientId: config.clientId, ...body }),
    });
  } catch {
    throw new AuthError("Network", "Couldn't reach the sign-in service. Check your connection and try again.");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const code = (data.__type || "").split("#").pop();
    const raw = data.message || data.Message || "";
    const message = code === "NotAuthorizedException" && /attempts exceeded/i.test(raw)
      ? AUTH_MESSAGES.LimitExceededException
      : AUTH_MESSAGES[code] || raw || "Something went wrong. Please try again.";
    throw new AuthError(code, message);
  }
  return data;
}

function saveSession(result, remember, previous = {}) {
  tokenStore.write({
    idToken: result.IdToken,
    accessToken: result.AccessToken,
    refreshToken: result.RefreshToken || previous.refreshToken,  // refreshes don't return a new one
    expiresAt: Date.now() + (result.ExpiresIn - 60) * 1000,
    remember,
  });
}

async function signIn(email, password, remember) {
  const data = await cognito("InitiateAuth", {
    AuthFlow: "USER_PASSWORD_AUTH",
    AuthParameters: { USERNAME: email.trim(), PASSWORD: password },
  });
  if (!data.AuthenticationResult) {
    throw new AuthError(data.ChallengeName, "This account needs an extra sign-in step that isn't supported yet.");
  }
  saveSession(data.AuthenticationResult, remember);
  await loadMe();
  // Apply the name chosen at sign-up, in case the token didn't carry it.
  const pending = session.get("pendingSignup");
  if (pending?.name && me && pending.email === email.trim() && me.displayName !== pending.name) {
    // Refused if it breaks the content rules: the account then keeps the name it was given,
    // and the profile page says why when they choose another.
    me = await api("/me", { method: "PUT", body: { displayName: pending.name } }).catch(() => me);
  }
  session.remove("pendingSignup");
}

async function idToken() {
  const tokens = tokenStore.read();
  if (!tokens) return null;
  if (Date.now() < tokens.expiresAt) return tokens.idToken;
  if (!tokens.refreshToken) return null;
  try {
    const data = await cognito("InitiateAuth", {
      AuthFlow: "REFRESH_TOKEN_AUTH",
      AuthParameters: { REFRESH_TOKEN: tokens.refreshToken },
    });
    saveSession(data.AuthenticationResult, tokens.remember, tokens);
    return tokenStore.read().idToken;
  } catch (error) {
    // Offline isn't a reason to sign out: keep the tokens and refresh once back online.
    if (error.code === "Network") throw new NetworkError();
    tokenStore.clear();
    return null;
  }
}

async function signOut() {
  const tokens = tokenStore.read();
  tokenStore.clear();
  me = null;
  holdNotes = false;  // the next account to sign in gets its own notes
  showNotesIfNeeded();
  go("#/", "You're signed out.");
  // Revoke the refresh token in the background so a copied token can't be used later.
  if (tokens?.refreshToken) cognito("RevokeToken", { Token: tokens.refreshToken }).catch(() => {});
}

// Pages that need an account send people to sign in, then back here.
function requireSignIn(message = "Please sign in to continue.") {
  session.set("returnTo", location.hash || "#/");
  go("#/signin", message);
}

// ---------- API ----------

// Bumped by every route(). A page's data loads (GETs) that finish after you've
// moved on to another page are dropped, so a slow page can't draw over a newer one.
let routeSeq = 0;
class StaleRoute extends Error {}

async function api(path, { method = "GET", body } = {}) {
  const seq = routeSeq;
  const token = await idToken();
  const headers = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch(config.apiUrl + path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new NetworkError();
  }
  if (method === "GET" && seq !== routeSeq) throw new StaleRoute(`Dropped ${path}: the page changed.`);
  if (response.status === 204) return null;
  const data = await response.json().catch(() => ({}));
  if (response.status === 429) {
    const wait = response.headers.get("Retry-After");
    throw new Error(`Too many requests. Please wait${wait ? ` ${wait} seconds` : ""} and try again.`);
  }
  if (response.status === 401) {
    tokenStore.clear();
    me = null;
    throw new Error("Your session has ended. Please sign in again.");
  }
  if (!response.ok) {
    throw Object.assign(new Error(data.message || `Request failed (${response.status}).`),
                        { status: response.status, data });
  }
  return data;
}

// Disables `buttons` while `work` runs, and shows "Saving…" on the one pressed, so a slow
// save can't be pressed again. (A server waking up once took 2 seconds, and three taps on
// Publish saved one recipe three times.) Returns undefined, without running `work`, if
// they're already busy.
async function whileSaving(buttons, pressed, work) {
  if (buttons.some((button) => button.disabled)) return undefined;
  const label = pressed.textContent;
  buttons.forEach((button) => { button.disabled = true; });
  pressed.textContent = "Saving…";
  try {
    return await work();
  } finally {
    buttons.forEach((button) => { button.disabled = false; });
    pressed.textContent = label;
  }
}

// A random ID made once per form, so the server can tell a second tap or a retry from a new recipe.
function newSubmissionId() {
  if (crypto.randomUUID) return crypto.randomUUID();
  return [...crypto.getRandomValues(new Uint8Array(16))].map((b) => b.toString(16).padStart(2, "0")).join("");
}

let me = null;

async function loadMe() {
  me = (await idToken()) ? await api("/me") : null;
  // The account's saved look wins over this device's, so it follows you between devices.
  if (me?.preferences) Theme.save(me.preferences);
  showNotesIfNeeded();  // runs on every page load and after every sign-in
}

// ---------- the one-time notes ----------

// Three notes can sit under the notice bar, but only one shows at a time: the photos
// announcement, else the new-member tour offer, else the "new look" note (below).
// Dismissing the announcement or the offer holds the rest back until the next page load, so
// prompts don't stack.
let announcementNote = null;
let offerNote = null;
let holdNotes = false;

function showNotesIfNeeded() {
  const seen = me?.seen || [];
  let which = null;
  if (me && !holdNotes) {
    if (!seen.includes("photos-announcement")) which = "announcement";
    else if (!seen.includes("tour-offer")) which = "offer";
  }
  if (which === "announcement" && !announcementNote) {
    announcementNote = h("aside", { class: "style-note", "aria-label": "New: recipe photos" },
      // The wording agreed with the owner (test_photos_announcement_says_exactly_what_was_agreed).
      h("div", {},
        h("h2", { class: "style-note-title", text: "PHOTOS ARE NOW ABLE TO BE ADDED!" }),
        h("p", { text: "Show off the finished dish and snap each step so your family can cook along. Add photos when you write or edit a recipe." })),
      h("div", { class: "style-note-actions" },
        h("button", { type: "button", text: "Show me how", onclick: () => dismissAnnouncement(true) }),
        h("button", { type: "button", text: "Got it", onclick: () => dismissAnnouncement(false) })));
    notice.after(announcementNote);
  }
  if (which === "offer" && !offerNote) {
    offerNote = h("aside", { class: "style-note", "aria-label": "New here? Take a tour" },
      h("p", { text: "New here? Take a quick tour of Family Foodie Book." }),
      h("div", { class: "style-note-actions" },
        h("button", { type: "button", text: "Take the tour", onclick: () => dismissOffer(true) }),
        h("button", { type: "button", text: "Not now", onclick: () => dismissOffer(false) })));
    (announcementNote || notice).after(offerNote);
  }
  if (announcementNote) announcementNote.hidden = which !== "announcement";
  if (offerNote) offerNote.hidden = which !== "offer";
  showStyleNoteIfNeeded(which === null && !holdNotes);
}

// Hides the note at once and remembers it locally, so a re-render this session can't bring
// it back even if the request fails (it then just shows again on a later visit).
function markSeenLocally(...notes) {
  holdNotes = true;
  if (me) me = { ...me, seen: [...new Set([...(me.seen || []), ...notes])].sort() };
  showNotesIfNeeded();
}

async function markSeen(note) {
  try {
    const profile = await api(`/me/seen/${note}`, { method: "PUT" });
    // Merge, so a note hidden locally while this request was in flight stays hidden.
    if (me && profile?.seen) me = { ...me, seen: [...new Set([...(me.seen || []), ...profile.seen])].sort() };
  } catch { /* shows again next visit */ }
}

// The tour (tour.js) moves through the real pages. It changes page with location.replace,
// so its five pages don't pile up in the browser's history, and waits for each to be drawn.
// isDirty lets it ask before leaving a recipe form with unsaved typing. When it ends on the
// recipe form (shown read-only during the tour), the form is drawn again, ready to use.
function startTour() {
  closeAccountMenu();
  window.RecipeTour?.start({
    navigate: tourNavigate,
    isDirty: () => Boolean(recipeFormDirty?.()),
    confirm: confirmDialog,
    onEnd: (reason) => (reason !== "navigated" && view.querySelector(".tour-lock") ? route() : null),
  });
}

function tourNavigate(hash) {
  pendingTourHash = hash;  // route() reads this: only pages the tour opens are shown locked
  if ((location.hash || "#/") === hash) return routeNow();
  return new Promise((resolve) => {
    // Added after the router's own listener, so the route it starts is the one waited for.
    window.addEventListener("hashchange", () => resolve(currentRoute), { once: true });
    location.replace(hash);
  });
}

// Both buttons end the announcement, and for existing members that also covers the tour
// offer (they aren't new). The two requests go one after the other.
async function dismissAnnouncement(startingTour) {
  markSeenLocally("photos-announcement", "tour-offer");
  if (startingTour) startTour();
  await markSeen("photos-announcement");
  await markSeen("tour-offer");
}

async function dismissOffer(startingTour) {
  markSeenLocally("tour-offer");
  if (startingTour) startTour();
  await markSeen("tour-offer");
}

// ---------- the one-time "new look" note ----------

let styleNote = null;  // built the first time it's needed, then shown or hidden

// Members from before the cookbook styles had the original look, so the first time they
// come back they're told once, just under the notice bar. It goes away for good once
// their account holds a style: "Got it" saves the one shown, or they pick one in Appearance.
function showStyleNoteIfNeeded(allowed = true) {
  const show = allowed && Theme.needsStyleNote(me);
  if (show && !styleNote) {
    styleNote = h("aside", { class: "style-note", "aria-label": "About the new look" },
      // The wording agreed with the owner (test_style_note_says_exactly_what_was_agreed).
      h("p", { text: "New look! Family Foodie Book now looks like a family cookbook. You can choose another style, or the old look (Legacy), in Appearance." }),
      h("div", { class: "style-note-actions" },
        h("a", { href: "#/appearance", text: "Open Appearance" }),
        // Saving the style being shown counts as a choice, so the note never comes back.
        h("button", { type: "button", text: "Got it",
                      onclick: () => savePreferences({ ...Theme.get(), style: Theme.resolvedStyle() }) })));
    notice.after(styleNote);
  }
  if (styleNote) styleNote.hidden = !show;
}

// ---------- views ----------

// The top bar is Home, My recipes, Family and an account menu holding profile,
// appearance and sign out. Signed out, it's Home plus the sign-in links; appearance is in
// the footer (beside the static policy links) so the look can still be changed
// without an account.
function renderNav() {
  const page = (location.hash || "#/").split("/")[1] || "";
  const link = (href, label, key) =>
    h("a", { href, text: label, "aria-current": page === key ? "page" : null });
  const links = me
    ? [link("#/", "Home", ""), link("#/mine", "My recipes", "mine"), link("#/family", "Family", "family"),
       accountMenu(page)]
    : [
        link("#/", "Home", ""),
        link("#/signin", "Sign in", "signin"),
        h("a", { class: "button", href: "#/signup", text: "Create account" }),
      ];
  nav.replaceChildren(...links);
  footer.replaceChildren(...(me ? [] : [link("#/appearance", "Appearance", "appearance")]), installLink);
}

// ---------- installing the app ----------

// Chrome, Edge and Android Chrome offer their own install prompt. It's kept here so the
// footer's "Install the app" can open it. iPhones and iPads have no prompt, so there the
// link explains Share > Add to Home Screen. Once installed, the link stays hidden.
let installPrompt = null;
const appleMobile = /iPhone|iPad|iPod/.test(navigator.userAgent)
  || (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1); // iPads report as Macs
const installed = () => matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
const installLink = h("button", { type: "button", class: "link", text: "Install the app", hidden: true,
                                  onclick: installApp });

function updateInstallLink() {
  installLink.hidden = installed() || (!installPrompt && !appleMobile);
}

async function installApp() {
  if (installPrompt) {
    const prompt = installPrompt;
    installPrompt = null; // each prompt can only be shown once
    updateInstallLink();
    await prompt.prompt();
    return;
  }
  await confirmDialog({
    title: "Add Family Foodie Book to your Home Screen",
    message: [
      "1. In Safari, tap the Share button (the square with an arrow; on newer iPhones, tap ⋯ first).",
      "2. Tap Add to Home Screen, then Add.",
      "It then opens full screen from its own icon, like any other app.",
    ],
    confirmLabel: "Got it",
    cancelLabel: null,
  });
}

window.addEventListener("beforeinstallprompt", (event) => {
  event.preventDefault(); // the footer link offers it instead of the browser's own banner
  installPrompt = event;
  updateInstallLink();
});
window.addEventListener("appinstalled", () => {
  installPrompt = null;
  updateInstallLink();
});
updateInstallLink();

// A disclosure (button + list of links) rather than an ARIA menu: it works
// with Tab and Enter like the rest of the nav, and Escape closes it.
function accountMenu(page) {
  const menu = h("div", { class: "menu", id: "account-menu", hidden: true },
    h("div", { class: "menu-head" },
      h("strong", { text: me.displayName }),
      h("div", { class: "muted", text: me.email })),
    h("a", { href: "#/profile", text: "Your profile", "aria-current": page === "profile" ? "page" : null }),
    h("a", { href: "#/appearance", text: "Appearance", "aria-current": page === "appearance" ? "page" : null }),
    h("button", { type: "button", class: "menu-item tour-start", text: "Take the tour", onclick: startTour }),
    h("hr"),
    h("button", { type: "button", class: "menu-item", text: "Sign out", onclick: signOut }));
  const toggle = h("button", {
    type: "button",
    class: "account-button",
    "aria-expanded": "false",
    "aria-controls": "account-menu",
    "aria-label": `Account menu for ${me.displayName}`,
    "data-current": ["profile", "appearance"].includes(page) ? "true" : null,
    onclick: () => setMenuOpen(menu.hidden),
  }, avatar(me.displayName), h("span", { class: "account-name", text: me.displayName }),
    h("span", { class: "caret", "aria-hidden": "true", text: "▾" }));
  const wrap = h("div", { class: "account" }, toggle, menu);

  function setMenuOpen(open, { focusToggle = false } = {}) {
    menu.hidden = !open;
    toggle.setAttribute("aria-expanded", String(open));
    if (focusToggle) toggle.focus();
  }
  wrap.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !menu.hidden) setMenuOpen(false, { focusToggle: true });
  });
  wrap.addEventListener("focusout", (event) => {
    if (!wrap.contains(event.relatedTarget)) setMenuOpen(false);
  });
  closeAccountMenu = () => setMenuOpen(false);
  return wrap;
}

let closeAccountMenu = () => {};
document.addEventListener("click", (event) => {
  if (!event.target.closest?.(".account")) closeAccountMenu();
});

// Family-only cards get the family color, and drafts a dashed outline. familyNames maps
// familyId -> name, so a family badge can say which families; showPublic labels public
// cards too (for mixed lists).
function recipeCard(recipe, { badge = true, familyNames = {}, showPublic = false } = {}) {
  const kind = { family: "family", draft: "draft" }[recipe.visibility];
  const label = kind === "draft" ? badge && "Draft"
    : kind === "family" ? badge && (capitalize(familyList(recipe.familyIds, familyNames)) || "Family only")
    : showPublic && "Public";
  return h("article", { class: kind ? `card recipe-card ${kind}-recipe` : "card recipe-card" },
    // A fixed-shape box (see .card-photo), so cards don't jump as pictures load. Feed cards only
    // get the thumbnail, and only for ready photos.
    recipe.cover?.thumbUrl ? h("img", { class: "card-photo", src: recipe.cover.thumbUrl, alt: recipe.title, loading: "lazy" }) : null,
    h("div", {},
      h("a", { class: "card-title", href: `#/recipe/${recipe.recipeId}`, text: recipe.title }),
      label ? [" ", h("span", { class: kind ? `badge ${kind}-badge` : "badge", text: label })] : null),
    h("div", { class: "muted", text: kind === "draft" ? `Last saved ${formatDate(recipe.updatedAt)}`
                                                      : `by ${recipe.authorName} · ${formatDate(recipe.createdAt)}` }),
    h("div", { class: "card-kitchen", text: `From the kitchen of ${recipe.authorName}` }),  // cookbook styles only
    recipe.description ? h("p", { class: "card-desc", text: recipe.description }) : null,
    h("div", { class: "muted", text: `${recipe.ingredients.length} ingredients · ${recipe.steps.length} steps` }),
  );
}

// By default the section heading says who can see the recipes, so cards skip the badge.
// family / draft: true styles the heading like those cards; the rest are card options.
function recipeSection(title, subtitle, recipes, emptyState, { family = false, draft = false, ...cardOptions } = {}) {
  const kind = family ? " family-section" : draft ? " draft-section" : "";
  return h("section", { class: `feed-section${kind}`, "aria-label": title },
    h("div", { class: "section-head" },
      h("h2", {}, title, " ", h("span", { class: "count", text: String(recipes.length) })),
      subtitle ? h("span", { class: "muted", text: subtitle }) : null),
    recipes.length
      ? h("div", { class: "grid" }, recipes.map((r) => recipeCard(r, { badge: false, ...cardOptions })))
      : emptyState);
}

// ---------- families (shared by several pages) ----------

const MAX_FAMILIES = 10;  // keep in sync with backend/recipe_api/main.py

// The signed-in account's families, refreshed by pages that show them.
let myFamilies = [];

async function loadFamilies() {
  myFamilies = me?.familyIds?.length ? (await api("/families/mine")).families : [];
  return myFamilies;
}

function namesOf(families) {
  return Object.fromEntries(families.map((family) => [family.familyId, family.name]));
}

function plural(count, word, many = `${word}s`) {
  return `${count} ${count === 1 ? word : many}`;
}

// "The Washingtons", "The Washingtons and The Riveras", "The Washingtons and 2 more".
// Only a recipe's author gets IDs of families they've since left.
function familyList(familyIds = [], familyNames = {}) {
  const names = familyIds.map((familyId) => familyNames[familyId] || "a family you've left");
  return names.length <= 2 ? names.join(" and ") : `${names[0]} and ${names.length - 1} more`;
}

// Styled checkboxes for picking families (the share dialog and the recipe form).
// `left`: families a recipe is shared with that you've left; they can only be unticked.
function familyPicker(families, selected, { left = [], onChange = () => {} } = {}) {
  const option = (familyId, name, detail) => h("label", { class: "choice" },
    h("input", { type: "checkbox", value: familyId, checked: selected.has(familyId), onchange: () => onChange(picked()) }),
    h("span", { class: "choice-text" }, h("strong", { text: name }), h("span", { class: "muted", text: detail })));
  const node = h("div", { class: "choice-list", role: "group", "aria-label": "Families" },
    families.map((f) => option(f.familyId, f.name, plural(f.members.length, "member"))),
    left.map((familyId) => option(familyId, "A family you've left", "Untick to stop sharing with it")));
  const picked = () => [...node.querySelectorAll("input:checked")].map((input) => input.value);
  return { node, picked };
}

async function feedView() {
  if (!me) {
    const { recipes } = await api("/public/recipes");
    return render(
      h("div", { class: "page-head" },
        h("div", {},
          h("h1", { text: "Public recipes" }),
          h("div", { class: "muted", text: "Sign in to write recipes, comment, and share with your family." }))),
      recipes.length
        ? h("div", { class: "grid" }, recipes.map((r) => recipeCard(r)))
        : h("div", { class: "empty" }, h("p", { text: "No recipes yet." })),
    );
  }

  const [feed, families] = await Promise.all([api("/recipes"), loadFamilies()]);
  // Recipes from every family you're in; with more than one family, each card says which.
  const familySection = families.length
    ? recipeSection("Family recipes",
        families.length === 1 ? `Shared with ${families[0].name}` : `From your ${families.length} families`,
        feed.family,
        h("div", { class: "empty" },
          h("p", { text: "No family recipes yet." }),
          h("a", { class: "button", href: "#/new/family", text: "Share one with your family" })),
        { family: true, badge: families.length > 1, familyNames: namesOf(families) })
    : recipeSection("Family recipes", null, [],
        h("div", { class: "card invite-card" },
          h("div", {},
            h("h3", { text: "Keep recipes in the family" }),
            h("p", { class: "muted", text: "Start or join a family to share recipes only your family can see." })),
          h("a", { class: "button", href: "#/family", text: "Set up a family" })),
        { family: true });

  render(
    h("div", { class: "page-head" },
      h("div", {},
        h("h1", { text: "Home" }),
        h("div", { class: "muted", text: "Every recipe you can see, newest first." })),
      h("a", { class: "button", href: "#/new", text: "New recipe" })),
    familySection,
    recipeSection("Public recipes", "Shared with everyone", feed.public,
      h("div", { class: "empty" },
        h("p", { text: "No public recipes yet." }),
        h("a", { class: "button", href: "#/new", text: "Write the first one" }))),
  );
}

// Everything you've written: drafts (when you have any) and family-only recipes first,
// then all of them.
async function myRecipesView() {
  if (!me) return requireSignIn("Sign in to see your recipes.");
  const [{ recipes }, families] = await Promise.all([api("/me/recipes"), loadFamilies()]);
  const familyNames = namesOf(families);
  const familyOnly = recipes.filter((r) => r.visibility === "family");
  const drafts = recipes.filter((r) => r.visibility === "draft");
  render(
    h("div", { class: "page-head" },
      h("div", {},
        h("h1", { text: "My recipes" }),
        h("div", { class: "muted", text: "Everything you've written, newest first." })),
      h("a", { class: "button", href: "#/new", text: "New recipe" })),
    drafts.length
      ? recipeSection("Drafts", "Only you can see these until you share them", drafts, null, { draft: true })
      : null,
    recipeSection("Shared with family", "Only the families you picked can see these", familyOnly,
      h("div", { class: "empty" },
        h("p", { text: families.length ? "None of your recipes are family-only yet."
                                       : "Start or join a family to share recipes with family only." }),
        families.length
          ? h("a", { class: "button", href: "#/new/family", text: "Write a family recipe" })
          : h("a", { class: "button", href: "#/family", text: "Set up a family" })),
      { family: true, badge: true, familyNames }),
    recipeSection("All my recipes",
      [plural(familyOnly.length, "family recipe"), `${recipes.length - familyOnly.length - drafts.length} public`,
       drafts.length ? plural(drafts.length, "draft") : null].filter(Boolean).join(" · "), recipes,
      h("div", { class: "empty" },
        h("p", { text: "You haven't written any recipes yet." }),
        h("a", { class: "button", href: "#/new", text: "Write your first recipe" })),
      { badge: true, familyNames, showPublic: true }),
  );
}

function avatar(name) {
  return h("span", { class: "avatar", "aria-hidden": "true", text: (name || "?").charAt(0).toUpperCase() });
}

function commentNode(recipe, comment) {
  const canDelete = me && (me.userId === comment.authorId || me.userId === recipe.authorId);
  const mine = me && me.userId === comment.authorId;
  return h("div", { class: "comment" },
    h("div", { class: "comment-head" },
      avatar(comment.authorName),
      h("div", {},
        h("strong", { text: comment.authorName }),
        mine ? [" ", h("span", { class: "badge", text: "You" })] : null,
        recipe.authorId === comment.authorId ? [" ", h("span", { class: "badge", text: "Recipe author" })] : null,
        h("div", { class: "muted", text: formatDate(comment.createdAt) }))),
    h("p", { text: comment.text }),
    canDelete ? h("button", {
      class: "link",
      text: "Delete",
      onclick: async () => {
        if (!await confirmDialog({
          title: "Delete this comment?", message: "This can't be undone.", confirmLabel: "Delete comment", tone: "danger",
        })) return;
        await api(`/recipes/${recipe.recipeId}/comments/${comment.commentId}`, { method: "DELETE" });
        route();
      },
    }) : null,
  );
}

// sample: the tour's bundled recipe (tour/sample-recipe.json), shown with no comments,
// sharing or edit buttons, and labeled as a sample.
async function recipeView(id, { sample = null } = {}) {
  const base = me ? `/recipes/${id}` : `/public/recipes/${id}`;
  const [recipe, { comments }, families] = sample ? [sample, { comments: [] }, []] : await Promise.all([
    api(base), api(`${base}/comments`), me ? loadFamilies() : [],
  ]);
  const isAuthor = !sample && me && me.userId === recipe.authorId;
  const familyNames = namesOf(families);
  const isFamily = recipe.visibility === "family";
  // A draft is the author's alone. It can be shared once it has ingredients and steps.
  const isDraft = recipe.visibility === "draft";
  const complete = recipe.ingredients.length > 0 && recipe.steps.length > 0;
  const sharedWith = familyList(recipe.familyIds, familyNames);
  const leavesDrafts = "It stops being a draft, and can't go back to being one.";

  // Moves the recipe out of its families (or out of your drafts) into Public recipes.
  const sharePublic = async () => {
    if (!await confirmDialog({
      title: `Share "${recipe.title}" with everyone?`,
      message: [
        "Anyone, signed in or not, will be able to see it and comment.",
        isDraft ? `${leavesDrafts} You can share it with family only instead at any time.`
          : `It moves from ${sharedWith || "your family"} to Public recipes, where your families can still see it. ` +
            "You can share it with family only again at any time.",
      ],
      confirmLabel: "Share to Public",
    })) return;
    await api(`/recipes/${id}/sharing`, { method: "PUT", body: { visibility: "public" } });
    go(`#/recipe/${id}`, "Shared to Public. Everyone can see this recipe now.");
  };

  // Picks which of your families can see it (this also takes a public recipe private).
  const shareFamily = async () => {
    const current = isFamily ? recipe.familyIds : families.length === 1 ? [families[0].familyId] : [];
    const left = isFamily ? recipe.familyIds.filter((familyId) => !familyNames[familyId]) : [];
    let picker;
    if (!await confirmDialog({
      title: `Share "${recipe.title}" with family`,
      message: [
        "Pick the families that can see it. Their members see it and its comments, " +
        "including comments from the other families you pick.",
        isDraft ? leavesDrafts : isFamily ? null : "It will no longer be public.",
      ],
      content: (ok) => {
        const update = (picked) => {
          ok.disabled = !picked.length;
          ok.textContent = picked.length ? `Share with ${plural(picked.length, "family", "families")}` : "Pick a family";
        };
        picker = familyPicker(families, new Set(current), { left, onChange: update });
        update(picker.picked());
        return picker.node;
      },
    })) return;
    const familyIds = picker.picked();
    await api(`/recipes/${id}/sharing`, { method: "PUT", body: { visibility: "family", familyIds } });
    go(`#/recipe/${id}`, `Shared with ${familyList(familyIds, familyNames)}.`);
  };

  const whoCanSee = isDraft
    ? `Draft: only you. ${complete ? "Share it when it's ready." : "Add ingredients and steps, then you can share it."}`
    : isFamily ? `Family only: ${capitalize(sharedWith)}.` : "Public: anyone can see it, signed in or not.";
  const sharing = isAuthor ? h("section", {
    class: `card sharing-card${isFamily ? " family-recipe" : isDraft ? " draft-recipe" : ""}`,
  },
    h("div", {},
      h("h2", { text: "Who can see this" }),
      h("p", { class: "muted", text: whoCanSee })),
    isDraft && !complete ? null : h("div", { class: "row" },
      isFamily || isDraft
        ? h("button", { type: "button", class: "secondary", text: "Share to Public", onclick: sharePublic }) : null,
      families.length || isFamily
        ? h("button", { type: "button", text: "Share to Family", onclick: shareFamily })
        : h("a", { class: "button secondary", href: "#/family", text: "Set up a family to share with" }))) : null;

  const commentBox = h("textarea", { maxlength: 2000, required: true, placeholder: "Share a tip or say thanks", "aria-label": "Comment" });
  const postButton = h("button", { type: "submit", text: "Post comment" });
  const commentForm = me ? h("form", {
    onsubmit: async (event) => {
      event.preventDefault();
      const posted = await whileSaving([postButton], postButton,
        () => api(`/recipes/${id}/comments`, { method: "POST", body: { text: commentBox.value } }));
      if (posted) route();
    },
  }, commentBox, h("div", {}, postButton)) :
    h("p", { class: "muted" },
      h("button", { type: "button", class: "link", text: "Sign in", onclick: requireSignIn }),
      " or ", h("a", { href: "#/signup", text: "create an account" }), " to comment.");

  render(
    // The recipe itself, as a "page" the cookbook styles can dress up. Legacy gives it no
    // box of its own (display: contents), and hides the chapter and kitchen lines.
    h("article", { class: "recipe-sheet" },
      h("div", { class: "page-head" },
        h("div", {},
          h("div", { class: "recipe-chapter",
                     text: sample ? "Sample recipe" : isDraft ? "Draft" : isFamily ? "Family recipe" : "Public recipe" }),
          h("h1", { class: "recipe-title" }, recipe.title,
            sample ? [" ", h("span", { class: "badge", text: "Sample recipe" })]
            : isDraft ? [" ", h("span", { class: "badge draft-badge", text: "Draft" })]
              : isFamily
                ? [" ", h("span", { class: "badge family-badge",
                                    text: sharedWith ? `Family only · ${capitalize(sharedWith)}` : "Family only" })]
                : null),
          h("div", { class: "muted", text: sample ? "A sample for the tour. It isn't saved anywhere."
                                          : isDraft ? `Last saved ${formatDate(recipe.updatedAt)}`
                                          : `by ${recipe.authorName} · ${formatDate(recipe.createdAt)}` }),
          h("div", { class: "recipe-kitchen", text: `From the kitchen of ${recipe.authorName}` })),
        isAuthor ? h("div", { class: "row" },
          h("a", { class: "button", href: `#/edit/${id}`, text: isDraft ? "Keep writing" : "Edit" }),
          h("button", {
            class: "danger",
            text: "Delete",
            onclick: async () => {
              if (!await confirmDialog({
                title: `Delete "${recipe.title}"?`,
                message: isDraft ? "This draft is deleted. This can't be undone."
                                 : "The recipe and all its comments are deleted. This can't be undone.",
                confirmLabel: isDraft ? "Delete draft" : "Delete recipe", tone: "danger",
              })) return;
              await api(`/recipes/${id}`, { method: "DELETE" });
              location.hash = isDraft ? "#/mine" : "#/";
            },
          })) : null),
      sharing,
      recipe.cover ? photoNode(recipe.cover, { alt: recipe.title, cover: true }) : null,
      // data-short: short enough to show as a handwritten note (the binder style).
      recipe.description ? h("p", { class: "description", text: recipe.description,
                                    "data-short": recipe.description.length <= 160 ? "" : null }) : null,
      h("div", { class: "recipe-layout" },
        h("section", { class: "card" },
          h("h2", { text: "Ingredients" }),
          recipe.ingredients.length
            ? h("ul", { class: "ingredients" }, recipe.ingredients.map((item) => h("li", { text: item })))
            : h("p", { class: "muted", text: "None yet." })),
        h("section", { class: "card" },
          h("h2", { text: "Steps" }),
          recipe.steps.length
            ? h("ol", { class: "steps" }, recipe.steps.map((step, index) => h("li", { class: step.photo ? "has-photo" : null },
              step.text,
              step.photo ? photoNode(step.photo, { alt: window.RecipePhotos.stepAlt(index, step.text) }) : null)))
            : h("p", { class: "muted", text: "None yet." })))),
    // Nobody else can see a draft, so there's nothing to comment on yet. Nor on the sample.
    isDraft || sample ? null : h("section", { class: "card" },
      h("h2", { text: `Comments (${comments.length})` }),
      comments.map((c) => commentNode(recipe, c)),
      commentForm),
  );
}

// The tour's stop 3: a sample recipe bundled with the site, so every member sees a page
// with a step photo, even with no recipes of their own. It exists nowhere else.
async function tourSampleView() {
  const seq = routeSeq;
  let sample;
  try {
    const response = await fetch("tour/sample-recipe.json");
    if (!response.ok) throw new Error();
    sample = await response.json();
  } catch {
    throw new Error("The sample recipe couldn't load. Check your connection and try again.");
  }
  if (seq !== routeSeq) throw new StaleRoute("Dropped the sample recipe: the page changed.");
  await recipeView(null, { sample });
}

// ---------- photos on the recipe form ----------

const MAX_STEP_PHOTOS = 12;
const PHOTO_POLL_MS = 2000;
const PHOTO_POLL_LIMIT_MS = 60000;
const STILL_UPLOADING = "A photo is still uploading. Wait for it to finish, then save.";

// A photo already on the server, as the form tracks it. owned is false: its preview is a
// real URL, not an object URL we made, so there's nothing to revoke.
function savedPhoto(photo) {
  if (!photo) return null;
  return { photoId: photo.photoId, status: photo.status || "ready", previewUrl: photo.thumbUrl || photo.fullUrl || null,
           uploading: false, progress: 1, owned: false, slow: false };
}

// Object URLs hold the picture in memory until revoked, so every removal or replacement does.
function releasePhoto(photo) {
  if (photo?.owned && photo.previewUrl) URL.revokeObjectURL(photo.previewUrl);
}

// One photo box (the cover, or one step's picture): add / replace / remove, the upload and
// the wait for the photo check. slot.photo is what the form saves. onChange is called when
// a photo appears, goes or finishes uploading, so the form can refresh its save buttons.
// Each upload works on its own photo object and stops if the slot no longer holds it
// (removed or replaced meanwhile), so a late answer can't touch the wrong photo.
function photoSlot(initial, { addLabel = "Add photo", alt, canAdd = () => true, onChange = () => {} }) {
  const slot = { photo: savedPhoto(initial), error: "" };
  const body = h("div", { class: "photo-body" });
  const input = h("input", { type: "file", accept: "image/*", hidden: true,
    onchange: () => {
      const file = input.files[0];
      input.value = "";  // so picking the same file again still counts as a change
      if (file) startUpload(file);
    } });
  slot.node = h("div", { class: "photo-slot" }, input, body);
  let progressBar = null;

  const remove = () => {
    releasePhoto(slot.photo);
    slot.photo = null;
    slot.error = "";
    slot.redraw();
    onChange();
  };

  slot.redraw = () => {
    const photo = slot.photo;
    progressBar = null;
    const parts = [];
    if (slot.error) parts.push(h("p", { class: "photo-error", role: "alert", text: slot.error }));
    if (photo) {
      const rejected = photo.status === "rejected";
      parts.push(h("div", { class: rejected ? "photo-box rejected" : "photo-box" },
        photo.previewUrl ? h("img", { src: photo.previewUrl, alt: alt() }) : null,
        photo.preparing ? h("span", { class: "photo-badge", text: "Preparing…" }) : null,
        photo.uploading && !photo.preparing ? (progressBar = h("progress", { max: 1, value: photo.progress, "aria-label": "Upload progress" })) : null,
        !photo.uploading && photo.status === "pending" ? h("span", { class: "photo-badge", text: "Checking…" }) : null));
      if (rejected) parts.push(h("p", { class: "photo-error", role: "alert", text: "This photo isn't allowed" }));
      if (photo.slow && photo.status === "pending") {
        parts.push(h("p", { class: "hint", text: "Still checking. You can save; it'll appear when it's ready." }));
      }
      parts.push(h("div", { class: "row" },
        rejected ? null : h("button", { type: "button", class: "secondary", text: "Replace photo", disabled: photo.uploading,
                                         onclick: () => input.click() }),
        h("button", { type: "button", class: "secondary", text: rejected ? "✕" : "Remove photo", "aria-label": "Remove photo",
                      disabled: photo.uploading, onclick: remove })));
    } else {
      parts.push(h("button", { type: "button", class: "secondary", text: addLabel, disabled: !canAdd(),
                               onclick: () => input.click() }));
    }
    body.replaceChildren(...parts);
  };

  // Resize in the browser, ask the server for upload tickets, send the thumbnail and then
  // the full photo (the photo check runs when the full one lands), then wait for the check.
  async function startUpload(file) {
    releasePhoto(slot.photo);
    const photo = { photoId: null, status: "pending", previewUrl: null, uploading: true, preparing: true,
                    progress: 0, owned: true, slow: false };
    slot.photo = photo;
    slot.error = "";
    slot.redraw();
    onChange();
    const stale = () => slot.photo !== photo;
    const fail = (error) => {
      if (stale()) return;
      releasePhoto(photo);
      slot.photo = null;
      slot.error = error.message || "The photo upload failed. Try again.";
      slot.redraw();
      onChange();
    };
    try {
      const prepared = await window.RecipePhotos.prepare(file);
      if (stale()) return;
      photo.previewUrl = URL.createObjectURL(prepared.thumb);
      photo.preparing = false;
      slot.redraw();
      const ticket = await api("/photos", { method: "POST",
        body: { contentType: prepared.type, width: prepared.width, height: prepared.height } });
      if (stale()) return;
      photo.photoId = ticket.photoId;
      const progress = (done, share) => (fraction) => {
        photo.progress = done + fraction * share;
        if (!stale() && progressBar) progressBar.value = photo.progress;
      };
      await window.RecipePhotos.upload(ticket.thumb, prepared.thumb, progress(0, 0.2));
      if (stale()) return;
      await window.RecipePhotos.upload(ticket.full, prepared.full, progress(0.2, 0.8));
    } catch (error) {
      return fail(error);
    }
    if (stale()) return;
    photo.uploading = false;
    slot.redraw();
    onChange();
    watch(photo);
  }

  // Asks every 2 seconds whether the photo check has finished, for up to a minute.
  async function watch(photo) {
    const started = Date.now();
    while (slot.photo === photo && photo.status === "pending") {
      if (Date.now() - started >= PHOTO_POLL_LIMIT_MS) {
        photo.slow = true;
        slot.redraw();
        return;
      }
      await new Promise((resolve) => setTimeout(resolve, PHOTO_POLL_MS));
      if (slot.photo !== photo) return;
      try {
        const info = await api(`/photos/${photo.photoId}`);
        if (slot.photo !== photo) return;
        if (info.status !== "pending") {
          photo.status = info.status;
          slot.redraw();
          onChange();
        }
      } catch {
        // A hiccup in the connection: try again at the next tick.
      }
    }
  }

  slot.redraw();
  if (slot.photo?.status === "pending") watch(slot.photo);
  return slot;
}

// The id to save for a slot, or null: a photo the check refused, or one that never made it, isn't saved.
const savablePhotoId = (slot) => (slot.photo && slot.photo.status !== "rejected" ? slot.photo.photoId : null);

// Set by the recipe form on the page: true when it holds changes that aren't saved.
let recipeFormDirty = null;

// defaults preselect who can see a new recipe: #/new/family ticks your first
// family, #/new/family/<familyId> that family.
async function recipeFormView(id, defaults = {}) {
  if (!me) return requireSignIn();
  // The tour shows this form without letting it be used: it saves and uploads nothing.
  // Only when the tour itself opened this page: a member's own click mid-tour (which ends
  // the tour) gets a usable form, whichever hashchange listener runs first.
  const byTour = routeByTour;
  const [existing, families] = await Promise.all([id ? api(`/recipes/${id}`) : null, loadFamilies()]);
  const readOnly = byTour && Boolean(window.RecipeTour?.active());
  const lines = (list) => (list || []).join("\n");
  const title = h("input", { maxlength: 120, required: true, value: existing?.title || "" });
  const description = h("textarea", { maxlength: 2000 });
  description.value = existing?.description || "";
  const ingredients = h("textarea", { required: true, placeholder: "2 cups flour\n1 tsp cinnamon" });
  ingredients.value = lines(existing?.ingredients);
  // One state object for the whole steps editor: each row keeps its textarea and photo slot,
  // so typing never re-renders anything, and moving a step moves its row and state together.
  const rows = [];
  const stepList = h("ol", { class: "step-editor" });
  const cover = photoSlot(existing?.cover, { alt: () => "Photo of the finished dish",
                                              onChange: () => syncSaveButtons() });
  const stepPhotoCount = () => rows.filter((row) => row.slot.photo).length;
  const anyUploading = () => cover.photo?.uploading || rows.some((row) => row.slot.photo?.uploading);
  const grow = (area) => {
    area.style.height = "auto";
    area.style.height = `${area.scrollHeight}px`;
  };
  // Numbers, labels and arrow states depend on position, so they're refreshed after any move.
  const renumber = () => {
    rows.forEach((row, index) => {
      row.heading.textContent = `Step ${index + 1}`;
      row.textarea.setAttribute("aria-label", `Step ${index + 1}`);
      row.textarea.required = index === 0 && !isDraft;
      row.textarea.placeholder = index === 0 ? "Preheat the oven to 350°F." : "";
      row.up.setAttribute("aria-label", `Move step ${index + 1} up`);
      row.down.setAttribute("aria-label", `Move step ${index + 1} down`);
      row.remove.setAttribute("aria-label", `Remove step ${index + 1}`);
      row.up.disabled = index === 0;
      row.down.disabled = index === rows.length - 1;
      row.slot.redraw();
    });
  };
  const addStep = (text = "", photo = null, after = rows.length - 1) => {
    const row = {};
    row.heading = h("strong", { class: "step-number" });
    row.textarea = h("textarea", {
      oninput: () => grow(row.textarea),
      onpaste: (event) => {
        const pasted = event.clipboardData?.getData("text") || "";
        if (!/[\r\n]/.test(pasted)) return;
        event.preventDefault();
        const parts = window.RecipePhotos.splitPastedSteps(pasted);
        if (!parts.length) return;
        row.textarea.setRangeText(parts[0], row.textarea.selectionStart, row.textarea.selectionEnd, "end");
        grow(row.textarea);
        let position = rows.indexOf(row);
        for (const part of parts.slice(1)) grow(addStep(part, null, position++).textarea);
        renumber();
      },
    });
    row.textarea.value = text;
    row.slot = photoSlot(photo, {
      alt: () => window.RecipePhotos.stepAlt(rows.indexOf(row), row.textarea.value),
      canAdd: () => stepPhotoCount() < MAX_STEP_PHOTOS,
      onChange: () => { rows.forEach((other) => other.slot.redraw()); syncSaveButtons(); },
    });
    const move = (by) => () => {
      const button = by < 0 ? row.up : row.down;
      const index = rows.indexOf(row);
      const other = rows[index + by];
      if (!other) return;
      rows.splice(index, 1);
      rows.splice(index + by, 0, row);
      stepList.insertBefore(row.node, by < 0 ? other.node : other.node.nextSibling);
      renumber();
      // Moving the row drops focus; put it back on the same arrow (or its partner at the end).
      (button.disabled ? (by < 0 ? row.down : row.up) : button).focus();
    };
    row.up = h("button", { type: "button", class: "secondary", text: "↑", onclick: move(-1) });
    row.down = h("button", { type: "button", class: "secondary", text: "↓", onclick: move(1) });
    row.remove = h("button", { type: "button", class: "secondary", text: "✕", onclick: () => {
      releasePhoto(row.slot.photo);
      row.slot.photo = null;  // an upload still running for it now sees the photo is gone
      rows.splice(rows.indexOf(row), 1);
      row.node.remove();
      if (!rows.length) addStep();
      renumber();
      syncSaveButtons();
    } });
    row.node = h("li", { class: "step-row" },
      h("div", { class: "step-head" }, row.heading,
        h("span", { class: "step-tools" }, row.up, row.down, row.remove)),
      row.textarea, row.slot.node);
    rows.splice(after + 1, 0, row);
    const next = rows[after + 2];
    stepList.insertBefore(row.node, next ? next.node : null);
    return row;
  };
  const addStepButton = h("button", { type: "button", class: "secondary", text: "+ Add step", onclick: () => {
    const row = addStep();
    renumber();
    row.textarea.focus();
  } });
  // Who can see it: Public, or Family plus the families ticked in the picker.
  const inFamily = (familyId) => families.some((f) => f.familyId === familyId);
  const wasFamily = existing?.visibility === "family";
  // Families it's shared with that you've left stay listed, so saving doesn't silently drop them.
  const left = wasFamily ? existing.familyIds.filter((familyId) => !inFamily(familyId)) : [];
  const ticked = wasFamily ? existing.familyIds
    : inFamily(defaults.familyId) ? [defaults.familyId] : families.slice(0, 1).map((f) => f.familyId);
  const startsFamily = existing ? wasFamily : Boolean(defaults.family || inFamily(defaults.familyId));
  const canShareWithFamily = families.length > 0 || left.length > 0;
  const picker = familyPicker(families, new Set(ticked), { left });
  const pickerWrap = h("div", { hidden: !startsFamily }, picker.node);
  const radio = (value, checked) => h("input", {
    type: "radio", name: "visibility", value, checked, disabled: value === "family" && !canShareWithFamily,
    onchange: () => { pickerWrap.hidden = !familyChoice.checked; },
  });
  const publicChoice = radio("public", !startsFamily);
  const familyChoice = radio("family", startsFamily);
  const visibility = h("fieldset", { class: "visibility" },
    h("legend", { text: "Who can see it" }),
    h("div", { class: "visibility-choices" },
      h("label", { class: "choice public-choice" }, publicChoice,
        h("span", { class: "choice-text" }, h("strong", { text: "Public" }),
          h("span", { class: "muted", text: "Anyone, signed in or not" }))),
      h("label", { class: "choice" }, familyChoice,
        h("span", { class: "choice-text" }, h("strong", { text: "Family only" }),
          h("span", { class: "muted", text: canShareWithFamily ? "Only the families you tick" : "Start or join a family first" })))),
    pickerWrap);
  const toLines = (el) => el.value.split("\n").map((s) => s.trim()).filter(Boolean);
  // A new recipe, or one that's still a draft, can be saved as a draft: only its author
  // sees it, and it needs only a title. A shared recipe can't go back to being one.
  const isDraft = existing?.visibility === "draft";
  const canBeDraft = !existing || isDraft;

  // Sent with every save of a new recipe from this form: a second tap or a retry gets the
  // recipe already saved, never a copy (the server turns it into the recipe's ID).
  const submissionId = existing ? null : newSubmissionId();
  const publishButton = h("button", { type: "submit", text: canBeDraft ? "Publish recipe" : "Save changes" });
  // Not a submit button: the form's required fields don't apply to a draft, only the title does.
  const draftButton = canBeDraft ? h("button", {
    type: "button", class: "secondary", text: isDraft ? "Save draft" : "Save as draft",
    onclick: () => (title.reportValidity() ? save(true) : null),
  }) : null;

  // The save buttons wait while a photo uploads (the server would refuse with the same words).
  const syncSaveButtons = () => {
    const waiting = Boolean(anyUploading());
    [publishButton, draftButton].forEach((button) => {
      if (!button) return;
      button.disabled = waiting;
      button.title = waiting ? STILL_UPLOADING : "";
    });
  };

  // Fill the steps from the recipe being edited, or start with one empty step.
  (existing?.steps?.length ? existing.steps : [{ text: "", photo: null }])
    .forEach((step) => addStep(step.text, step.photo));
  renumber();

  const save = async (asDraft) => {
    if (readOnly) return;
    if (anyUploading()) throw new Error(STILL_UPLOADING);
    const familyIds = !asDraft && familyChoice.checked ? picker.picked() : null;
    if (familyIds && !familyIds.length) throw new Error("Tick at least one family, or choose Public.");
    const stepsBody = [];
    for (const [index, row] of rows.entries()) {
      const text = row.textarea.value.trim();
      const photoId = savablePhotoId(row.slot);
      if (!text && !photoId) continue;  // an empty step is just dropped
      if (!text) throw new Error(`Step ${index + 1} has a photo but no text. Add a line of text, or remove the photo.`);
      stepsBody.push(photoId ? { text, photoId } : { text });
    }
    const body = {
      title: title.value, description: description.value, ingredients: toLines(ingredients),
      steps: stepsBody, coverPhotoId: savablePhotoId(cover), visibility: asDraft ? "draft" : familyIds ? "family" : "public", familyIds,
      ...(submissionId ? { submissionId } : {}),
    };
    let saved;
    try {
      saved = await whileSaving([publishButton, draftButton].filter(Boolean), asDraft ? draftButton : publishButton,
        () => (existing ? api(`/recipes/${id}`, { method: "PUT", body }) : api("/recipes", { method: "POST", body })));
    } catch (error) {
      // Already saved (this form's earlier save, or an identical recipe): show that one.
      if (error.status === 409 && error.data?.recipeId) return go(`#/recipe/${error.data.recipeId}`, error.message);
      throw error;
    } finally {
      syncSaveButtons();  // whileSaving turns the buttons back on; an upload may have started since
    }
    if (saved) go(`#/recipe/${saved.recipeId}`, asDraft ? "Draft saved. Only you can see it; it's under My recipes." : "");
  };

  const fields = [
    h("label", {}, "Title", title),
    h("label", {}, "Description", h("span", { class: "hint", text: "Optional. A line or two about the dish." }), description),
    h("div", { class: "field cover-field" },
      h("span", { class: "field-label", text: "Photo of the finished dish (optional)" }),
      cover.node),
    h("label", {}, "Ingredients", h("span", { class: "hint", text: "One per line." }), ingredients),
    h("div", { class: "field" },
      h("span", { class: "field-label", text: "Steps" }),
      h("span", { class: "hint", text: "One box per step; they're numbered for you. Paste a list to split it into steps." }),
      stepList,
      addStepButton),
    visibility,
    h("div", { class: "row form-actions" }, publishButton, draftButton),
    canBeDraft ? h("p", { class: "hint", text: "Not finished? A draft is saved to your account with just a title, " +
                                               "and only you can see it until you publish it." }) : null,
  ];
  const form = h("form", {
    class: "card",
    onsubmit: (event) => {
      event.preventDefault();
      return save(false);
    },
  },
    // A disabled fieldset disables everything inside it, including file pickers and buttons
    // drawn later (a photo box redraws its own), so nothing can be typed, picked or saved.
    readOnly ? [h("p", { class: "hint tour-lock-note", text: "During the tour this form is just for looking: nothing here is saved." }),
                h("fieldset", { class: "tour-lock", disabled: true }, fields)]
      : fields,
  );
  render(h("h1", { text: isDraft ? "Edit draft" : existing ? "Edit recipe" : "New recipe" }), form);
  // Heights can only be measured once the boxes are on the page.
  rows.forEach((row) => grow(row.textarea));

  // Whether anything differs from how the form opened, so the tour can ask before leaving.
  const snapshot = () => JSON.stringify([
    title.value, description.value, ingredients.value, familyChoice.checked, picker.picked(),
    cover.photo ? cover.photo.photoId || "new" : "",
    rows.map((row) => [row.textarea.value, row.slot.photo ? row.slot.photo.photoId || "new" : ""]),
  ]);
  const opened = snapshot();
  recipeFormDirty = () => view.contains(form) && snapshot() !== opened;
}

// ---------- family pages ----------

function inviteLink(code) {
  return `${location.origin}${location.pathname}#/join/${code}`;
}

// Accepts a bare code or a pasted invite link.
function inviteCodeFrom(text) {
  return text.trim().split("/").pop().replace(/[^A-Za-z0-9]/g, "");
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    // No Clipboard API access (older browsers, some in-app browsers and frames):
    // fall back to copying from a hidden, selected text field.
    const focused = document.activeElement;
    const buffer = h("textarea", { class: "copy-buffer", readonly: true, "aria-hidden": "true", tabindex: "-1" });
    buffer.value = text;
    document.body.append(buffer);
    buffer.select();
    let copied = false;
    try { copied = document.execCommand("copy"); } catch {}
    buffer.remove();
    focused?.focus?.();
    return copied;
  }
}

async function joinFamily(code) {
  const family = await api("/families/join", { method: "POST", body: { inviteCode: code } });
  await loadMe();
  go(`#/family/${family.familyId}`, `You joined ${family.name}!`);
}

function familyCard(family) {
  const names = family.members.map((m) => (m.userId === me.userId ? "You" : m.displayName));
  return h("article", { class: "card recipe-card family-card" },
    h("div", {},
      h("a", { class: "card-title", href: `#/family/${family.familyId}`, text: family.name }),
      family.ownerId === me.userId ? [" ", h("span", { class: "badge", text: "Owner" })] : null),
    h("div", { class: "muted", text: plural(family.members.length, "member") }),
    h("p", { class: "card-desc", text: names.slice(0, 5).join(", ") + (names.length > 5 ? ", …" : "") }));
}

async function familiesView() {
  if (!me) return requireSignIn();
  const families = await loadFamilies();

  const name = h("input", { maxlength: 60, required: true, placeholder: "e.g. The Washingtons" });
  const code = h("input", { maxlength: 300, required: true, autocomplete: "off", placeholder: "8-character code, or the invite link" });
  const createButton = h("button", { type: "submit", text: "Create family" });
  const startCard = h("div", { class: "card" }, h("h2", { text: "Start a family" }),
    h("form", {
      onsubmit: async (e) => {
        e.preventDefault();
        const family = await whileSaving([createButton], createButton,
          () => api("/families", { method: "POST", body: { name: name.value } }));
        if (!family) return;
        await loadMe();
        go(`#/family/${family.familyId}`, "Family created. Copy the invite link to add people.");
      },
    }, h("label", {}, "Family name", name), h("div", {}, createButton)));
  const joinCard = h("div", { class: "card" }, h("h2", { text: "Join a family" }),
    h("form", { onsubmit: (e) => { e.preventDefault(); joinFamily(inviteCodeFrom(code.value)); } },
      h("label", {}, "Invite code or link", code), h("div", {}, h("button", { type: "submit", text: "Join family" }))));

  render(
    h("div", { class: "page-head" },
      h("div", {},
        h("h1", { text: families.length ? "Your families" : "Family" }),
        h("div", { class: "muted", text: "A family links accounts so you can share recipes only they can see. You can be in more than one." }))),
    families.length ? h("div", { class: "grid" }, families.map(familyCard)) : null,
    families.length >= MAX_FAMILIES
      ? h("p", { class: "muted", text: `You're in ${MAX_FAMILIES} families, the most allowed. Leave one to join or start another.` })
      : [families.length ? h("h2", { text: "Join or start another family" }) : null,
         h("div", { class: "grid family-forms" }, joinCard, startCard)],
  );
}

async function familyDetailView(familyId) {
  if (!me) return requireSignIn();
  const families = await loadFamilies();
  const family = families.find((f) => f.familyId === familyId);
  if (!family) {
    return render(
      h("h1", { text: "Family not found" }),
      h("p", { class: "muted", text: "You're not in this family, or it no longer exists." }),
      h("p", {}, h("a", { href: "#/family", text: "← Your families" })));
  }
  const { recipes } = await api(`/families/${familyId}/recipes`);
  const isOwner = family.ownerId === me.userId;
  const others = family.members.filter((m) => m.userId !== me.userId);
  const status = h("p", { class: "muted", role: "status" });

  // Owners rename the family in place: the heading swaps for a small form.
  const heading = h("div", { class: "title-row" },
    h("h1", { text: family.name }),
    isOwner ? h("button", { type: "button", class: "link", text: "Rename", onclick: () => startRename() }) : null);
  function startRename() {
    const input = h("input", { maxlength: 60, required: true, value: family.name, "aria-label": "Family name" });
    const form = h("form", {
      class: "rename-form",
      onsubmit: async (e) => {
        e.preventDefault();
        await api(`/families/${familyId}`, { method: "PUT", body: { name: input.value } });
        go(location.hash, "Family name saved.");
      },
    }, input,
      h("button", { type: "submit", text: "Save" }),
      h("button", { type: "button", class: "secondary", text: "Cancel", onclick: () => form.replaceWith(heading) }));
    heading.replaceWith(form);
    input.select();
  }

  const copy = async (text, message) => {
    status.textContent = (await copyText(text)) ? message : `Couldn't copy automatically. Select and copy it: ${text}`;
  };
  const link = family.inviteCode ? inviteLink(family.inviteCode) : null;
  const inviteCard = isOwner ? h("div", { class: "card invite-code" },
    h("div", { class: "muted", text: "Invite people with the code or the link. Click the code to copy it." }),
    h("div", { class: "row" },
      h("button", {
        type: "button", class: "code", text: family.inviteCode, "aria-label": `Copy invite code ${family.inviteCode}`,
        onclick: () => copy(family.inviteCode, "Invite code copied."),
      }),
      h("button", { type: "button", text: "Copy invite link", onclick: () => copy(link, "Invite link copied. Paste it into a text or email.") }),
      // Phones get the system share sheet (Messages, WhatsApp, email...).
      navigator.share ? h("button", {
        type: "button", class: "secondary", text: "Share…",
        onclick: () => navigator.share({ title: `Join ${family.name} on Family Foodie Book`, url: link }).catch(() => {}),
      }) : null,
      h("button", {
        type: "button", class: "link", text: "Make a new code",
        onclick: async () => {
          if (!await confirmDialog({
            title: "Make a new invite code?",
            message: "The old code and invite link stop working. People already in the family stay in it.",
            confirmLabel: "Make a new code",
          })) return;
          const updated = await api(`/families/${familyId}/invite-code`, { method: "POST" });
          const copied = await copyText(updated.inviteCode);
          go(location.hash, copied ? "New code made and copied. The old code and link no longer work."
                                   : "New code made. The old code and link no longer work.");
        },
      })),
    h("div", { class: "invite-link", text: link }),
    status) : null;

  const leave = async () => {
    const next = others.length ? [...others].sort((a, b) => a.joinedAt.localeCompare(b.joinedAt))[0] : null;
    const consequence = !next
      ? "You're the last member, so the family and its invite code will be deleted."
      : isOwner ? `${next.displayName} will become the owner.` : "";
    if (!await confirmDialog({
      title: `Leave ${family.name}?`,
      message: ["Its family-only recipes will no longer be visible to you.", consequence].filter(Boolean),
      confirmLabel: "Leave family", tone: "danger",
    })) return;
    await api(`/families/${familyId}/leave`, { method: "POST" });
    await loadMe();
    go("#/family", `You left ${family.name}.`);
  };

  render(
    h("p", { class: "back-link" }, h("a", { href: "#/family", text: "← Your families" })),
    h("div", { class: "page-head" },
      h("div", {}, heading, h("div", { class: "muted", text: plural(family.members.length, "member") })),
      h("a", { class: "button", href: `#/new/family/${familyId}`, text: "Share a family recipe" })),
    recipeSection("Family recipes", `Shared with ${family.name}`, recipes,
      h("div", { class: "empty" },
        h("p", { text: "No family recipes yet." }),
        h("a", { class: "button", href: `#/new/family/${familyId}`, text: "Share the first one" })),
      { family: true }),
    h("h2", { text: `Members (${family.members.length})` }),
    // Only the owner gets the invite code back from the API (inviteCode is null for everyone else).
    inviteCard,
    h("div", { class: "card" }, family.members.map((member) => h("div", { class: "member" },
      h("div", {},
        avatar(member.displayName),
        member.displayName,
        member.userId === me.userId ? [" ", h("span", { class: "badge", text: "You" })] : null,
        member.userId === family.ownerId ? [" ", h("span", { class: "badge", text: "Owner" })] : null),
      isOwner && member.userId !== me.userId ? h("button", {
        class: "danger",
        text: "Remove",
        onclick: async () => {
          if (!await confirmDialog({
            title: `Remove ${member.displayName} from ${family.name}?`,
            message: "They'll stop seeing this family's recipes. The invite code and link are replaced, so they can't " +
                     "rejoin with the old one. Share the new link with anyone you still want to invite.",
            confirmLabel: "Remove", tone: "danger",
          })) return;
          await api(`/families/${familyId}/members/${member.userId}`, { method: "DELETE" });
          route();
        },
      }) : null,
    ))),
    h("p", {}, h("button", { class: "danger", text: "Leave family", onclick: leave })),
  );
}

// Where an invite link lands: #/join/<code>.
async function joinView(code) {
  if (!me) return requireSignIn("Sign in or create an account to join the family.");
  let preview;
  try {
    preview = await api(`/families/invite/${encodeURIComponent(code)}`);
  } catch (error) {
    return render(authPage("This invite isn't valid",
      `${error.message} Ask the family's owner for a new link.`,
      h("p", { class: "auth-switch" }, h("a", { href: "#/family", text: "Go to your families" }))));
  }
  if (preview.alreadyMember) return go(`#/family/${preview.familyId}`, `You're already in ${preview.name}.`);
  const button = h("button", { type: "button", text: `Join ${preview.name}` });
  button.addEventListener("click", async () => {
    button.disabled = true;
    try { await joinFamily(code); } finally { button.disabled = false; }
  });
  render(authPage(`Join ${preview.name}?`,
    `You've been invited to ${preview.name} (${plural(preview.memberCount, "member")}). ` +
    "Members can see each other's family-only recipes. You stay in any other families you're in.",
    h("div", { class: "row" }, button, h("a", { href: "#/", text: "Not now" }))));
}

async function profileView() {
  if (!me) return requireSignIn();
  const name = h("input", { maxlength: 40, required: true, value: me.displayName });
  render(
    h("h1", { text: "Your profile" }),
    h("p", { class: "muted", text: `Signed in as ${me.email}` }),
    h("form", {
      class: "card",
      onsubmit: async (event) => {
        event.preventDefault();
        me = await api("/me", { method: "PUT", body: { displayName: name.value } });
        renderNav();
        showNotice("Display name saved.");
      },
    }, h("label", {}, "Display name", name), h("div", {}, h("button", { type: "submit", text: "Save" }))),
    h("p", {}, h("a", { href: "#/appearance", text: "Change how Family Foodie Book looks →" })),
  );
}

// ---------- appearance ----------

let preferenceSaveTimer;

// statusEl is optional: background saves (like a location re-check) stay quiet.
function savePreferences(next, statusEl) {
  const say = (message) => { if (statusEl) statusEl.textContent = message; };
  const saved = Theme.save(next);
  if (!me) {
    say("Saved on this device.");
    return;
  }
  // What the account holds once the save below lands; the "new look" note reads it, so
  // picking a style (or "Got it") hides the note now rather than after the save.
  me = { ...me, preferences: saved };
  showNotesIfNeeded();
  say("Saving…");
  clearTimeout(preferenceSaveTimer);
  // Wait for a pause so dragging a color picker doesn't send a request per pixel.
  preferenceSaveTimer = setTimeout(async () => {
    try {
      me = await api("/me/preferences", { method: "PUT", body: saved });
      say("Saved to your account.");
    } catch (error) {
      say(error.message);
    }
  }, 700);
}

// When "Follow this device's location" is on and permission was already
// granted, re-check the hemisphere each time the app opens. This never shows
// a permission prompt; that only happens when the user turns the setting on.
async function followDeviceLocation() {
  const prefs = Theme.get();
  if (!prefs.followLocation || (await Theme.locationPermission()) !== "granted") return;
  try {
    const hemisphere = await Theme.detectHemisphere();
    if (hemisphere !== Theme.get().hemisphere) {
      savePreferences({ ...Theme.get(), hemisphere });
      if ((location.hash || "").startsWith("#/appearance")) route();
    }
  } catch {
    // Keep the last known hemisphere if the device can't answer right now.
  }
}

function appearanceView() {
  const status = h("span", { class: "muted", role: "status" });
  const controls = [];  // [element, (prefs) => void] pairs refreshed after every change
  const update = (changes) => {
    savePreferences({ ...Theme.get(), ...changes }, status);
    refresh();
  };
  const refresh = () => controls.forEach(([, sync]) => sync(Theme.get()));

  // options: [value, label] where label may be a function of the current prefs.
  // extra: more changes to make alongside picking an option.
  function segmented(label, hint, key, options, extra = {}) {
    const buttons = options.map(([value, text]) => {
      const button = h("button", { type: "button", onclick: () => update({ [key]: value, ...extra }) });
      controls.push([button, (p) => {
        button.textContent = typeof text === "function" ? text(p) : text;
        button.setAttribute("aria-pressed", String(p[key] === value));
      }]);
      return button;
    });
    return h("div", { class: "setting-row" },
      h("div", { class: "setting-label" }, label, hint ? h("span", { class: "hint", text: hint }) : null),
      h("div", { class: "segmented", role: "group", "aria-label": label }, buttons));
  }

  const autoLabel = (p) => `Auto (now ${capitalize(Theme.seasonFor(p.hemisphere))})`;

  const follow = h("input", { type: "checkbox" });
  follow.addEventListener("change", async () => {
    if (!follow.checked) return update({ followLocation: false });
    status.textContent = "Checking this device's location…";
    try {
      const hemisphere = await Theme.detectHemisphere();
      update({ followLocation: true, hemisphere });
    } catch (error) {
      follow.checked = false;
      status.textContent = error.message;
    }
  });
  controls.push([follow, (p) => { follow.checked = p.followLocation; }]);
  const seasonItems = Theme.SEASONS.map((season) => {
    const tag = h("span", { class: "selected-tag" });
    const card = h("button", {
      type: "button",
      class: "season-preview",
      "data-season": season,
      "aria-label": `Use the ${season} theme`,
      onclick: () => update({ season }),
    },
      h("div", { class: "swatch-header", "aria-hidden": "true" }),
      h("div", { class: "swatch-body", "aria-hidden": "true" },
        h("div", { class: "swatch-line" }),
        h("div", { class: "swatch-line short" }),
        h("span", { class: "swatch-button", text: "Button" })),
    );
    const picker = h("input", { type: "color", "aria-label": `${capitalize(season)} accent color` });
    const reset = h("button", { type: "button", class: "link", text: "Default color" });
    const accentsWith = (color) => {
      const accents = { ...Theme.get().accents };
      if (color) accents[season] = color; else delete accents[season];
      return accents;
    };
    // "input" fires while dragging: preview only. "change" fires on release: save.
    picker.addEventListener("input", () => {
      Theme.paintAccent(card, picker.value);
      if (Theme.resolvedSeason() === season) Theme.apply({ ...Theme.get(), accents: accentsWith(picker.value) });
    });
    picker.addEventListener("change", () => update({ accents: accentsWith(picker.value) }));
    reset.addEventListener("click", () => update({ accents: accentsWith(null) }));

    controls.push([card, (p) => {
      const active = Theme.resolvedSeason(p) === season;
      card.dataset.mode = Theme.resolvedMode(p);
      card.setAttribute("aria-pressed", String(active));
      tag.textContent = active ? (p.season === "auto" ? "Active (auto)" : "Active") : "";
      Theme.paintAccent(card, null);
      const baseAccent = getComputedStyle(card).getPropertyValue("--accent").trim();
      Theme.paintAccent(card, p.accents[season]);
      picker.value = p.accents[season] || baseAccent;
      reset.hidden = !p.accents[season];
    }]);
    return h("div", { class: "season-item" },
      card,
      h("div", { class: "accent-row" }, picker, h("span", { class: "hint", text: "Accent" }), reset, tag));
  });

  // Cookbook style: one tile per style, each showing a small recipe card drawn by that
  // style's own file (.style-swatch[data-swatch]; Legacy's is in styles.css). Legacy last.
  const STYLE_NAMES = {
    book: ["Bound book", "A printed family cookbook"],
    binder: ["Family binder", "Hole-punched pages from a well-used binder"],
    "recipe-box": ["Recipe box", "Handwritten index cards from the recipe tin"],
    legacy: ["Legacy", "The site's original look"],
  };
  const styleTiles = Theme.STYLES.filter((style) => style !== "legacy").concat("legacy").map((style) => {
    const [name, about] = STYLE_NAMES[style];
    const tile = h("button", { type: "button", class: "style-tile", onclick: () => update({ style }) },
      h("div", { class: "style-swatch", "data-swatch": style, "aria-hidden": "true" },
        h("div", { class: "swatch-title", text: "Pumpkin Bread" }),
        h("div", { class: "swatch-line" }),
        h("div", { class: "swatch-line short" })),
      h("strong", { text: name }),
      h("span", { class: "muted", text: about }));
    controls.push([tile, (p) => tile.setAttribute("aria-pressed", String(Theme.resolvedStyle(p) === style))]);
    return tile;
  });

  const decorations = h("input", { type: "checkbox", onchange: () => update({ decorations: decorations.checked }) });
  controls.push([decorations, (p) => { decorations.checked = p.decorations; }]);

  render(
    h("div", { class: "page-head" },
      h("div", {},
        h("h1", { text: "Appearance" }),
        h("div", { class: "muted", text: me
          ? "Your choices are saved to your account and follow you to other devices."
          : "Your choices are saved on this device. Sign in to keep them on every device." })),
      status),
    h("section", { class: "card settings-section style-section" },
      h("h2", { text: "Cookbook style" }),
      h("p", { class: "hint", text: "How the site looks: a printed family cookbook, a well-used binder, " +
                                     "a box of index cards, or the original look." }),
      h("div", { class: "style-grid" }, styleTiles)),
    h("section", { class: "card settings-section" },
      h("h2", { text: "Season" }),
      segmented("Theme", "Auto switches with the calendar for your hemisphere.", "season",
        [["auto", autoLabel], ...Theme.SEASONS.map((s) => [s, capitalize(s)])]),
      h("div", { class: "setting-row" },
        h("div", { class: "setting-label" }, "Follow this device's location",
          h("span", { class: "hint", text: "Picks your hemisphere from where this device is, and re-checks each time the app opens. Only \"north\" or \"south\" is saved, never your location." })),
        h("label", { class: "switch" }, follow, "Use location")),
      // Choosing a hemisphere by hand turns location following off, so it isn't overridden later.
      segmented("Hemisphere", "Seasons are flipped south of the equator.", "hemisphere",
        [["north", "Northern"], ["south", "Southern"]], { followLocation: false }),
      h("p", { class: "hint", text: "Pick a season below, and choose your own accent color for each one. Colors that would be hard to read are adjusted automatically." }),
      h("div", { class: "season-grid" }, seasonItems)),
    h("section", { class: "card settings-section" },
      h("h2", { text: "Display" }),
      segmented("Light or dark", "Match device follows your computer or phone setting.", "mode",
        [["system", "Match device"], ["light", "Light"], ["dark", "Dark"]]),
      segmented("Heading font", null, "font", [["serif", "Cookbook serif"], ["sans", "Modern sans"]]),
      segmented("Text size", null, "textSize", [["normal", "Normal"], ["large", "Large"]]),
      h("div", { class: "setting-row" },
        h("div", { class: "setting-label" }, "Seasonal decorations",
          h("span", { class: "hint", text: "Colored header, season emoji and a soft glow." })),
        h("label", { class: "switch" }, decorations, "Show"))),
    h("p", {}, h("button", {
      type: "button",
      class: "secondary",
      text: "Reset to defaults",
      onclick: () => update({ ...Theme.DEFAULTS, accents: {}, style: "book" }),
    })),
  );
  refresh();
}

// ---------- sign in / create account ----------

function authPage(title, subtitle, ...content) {
  return h("div", { class: "auth-wrap" },
    h("div", { class: "card auth-card" },
      h("div", { class: "auth-motif", "aria-hidden": "true" }),
      h("h1", { text: title }),
      subtitle ? h("p", { class: "muted", text: subtitle }) : null,
      ...content));
}

function emailInput(value = "") {
  return h("input", { type: "email", autocomplete: "username", required: true, maxlength: 254, value });
}

function passwordInput(autocomplete) {
  const input = h("input", { type: "password", autocomplete, required: true, maxlength: 256 });
  const toggle = h("button", {
    type: "button",
    class: "link",
    text: "Show",
    "aria-label": "Show password",
    onclick: () => {
      const showing = input.type === "text";
      input.type = showing ? "password" : "text";
      toggle.textContent = showing ? "Show" : "Hide";
      toggle.setAttribute("aria-label", showing ? "Show password" : "Hide password");
    },
  });
  return { input, field: h("div", { class: "password-field" }, input, toggle) };
}

// Live checklist under a new-password field.
function passwordRules(input) {
  const items = PASSWORD_RULES.map(([, text]) => h("li", { text }));
  const sync = () => PASSWORD_RULES.forEach(([rule], i) => items[i].classList.toggle("met", rule.test(input.value)));
  input.addEventListener("input", sync);
  sync();
  return h("ul", { class: "password-rules", "aria-label": "Password requirements" }, items);
}

function errorBox() {
  return h("p", { class: "form-error", role: "alert", hidden: true });
}

// Runs an auth form submit: disables the button, shows errors in the box.
async function submitting(form, errorEl, work) {
  const button = form.querySelector('button[type="submit"]');
  errorEl.hidden = true;
  button.disabled = true;
  try {
    await work();
  } catch (error) {
    errorEl.textContent = error.message;
    errorEl.hidden = false;
  } finally {
    button.disabled = false;
  }
}

function afterSignIn(message) {
  const returnTo = session.get("returnTo");
  session.remove("returnTo");
  renderNav();
  go(returnTo && !returnTo.startsWith("#/sign") ? returnTo : "#/", message);
}

// The password typed on the sign-up page is kept only in memory, so the
// account can be signed in right after the email is confirmed.
let pendingPassword = null;

function signInView() {
  if (me) return go("#/");
  const pending = session.get("pendingSignup");
  const email = emailInput(pending?.email || "");
  const password = passwordInput("current-password");
  const remember = h("input", { type: "checkbox" });
  const error = errorBox();
  const form = h("form", {
    onsubmit: (event) => {
      event.preventDefault();
      submitting(form, error, async () => {
        try {
          await signIn(email.value, password.input.value, remember.checked);
        } catch (err) {
          if (err.code === "UserNotConfirmedException") {
            session.set("pendingSignup", { ...(pending || {}), email: email.value.trim() });
            pendingPassword = password.input.value;
            return go("#/confirm", "Confirm your email to finish creating your account.");
          }
          throw err;
        }
        afterSignIn(`Welcome back, ${me.displayName}!`);
      });
    },
  },
    h("label", {}, "Email", email),
    h("label", {}, h("span", { class: "label-row" }, "Password", h("a", { href: "#/forgot", text: "Forgot password?" })),
      password.field),
    h("label", { class: "switch" }, remember, "Keep me signed in on this device"),
    error,
    h("button", { type: "submit", text: "Sign in" }));
  render(authPage("Welcome back", "Sign in to your Family Foodie Book account.", form,
    h("p", { class: "auth-switch" }, "New here? ", h("a", { href: "#/signup", text: "Create an account" }))));
  email.focus();
}

// Opens in a new tab so the half-filled sign-up form isn't lost.
function policyLink(href, label) {
  return h("a", { href, target: "_blank", rel: "noopener" }, label,
    h("span", { class: "visually-hidden", text: " (opens in a new tab)" }));
}

function signUpView() {
  if (me) return go("#/");
  const name = h("input", { autocomplete: "name", required: true, maxlength: 40, placeholder: "e.g. Grandma Rose" });
  const email = emailInput();
  const password = passwordInput("new-password");
  // Both are required, so the browser stops the form until they're ticked; the
  // check in the handler is a backstop with the site's own error message.
  const terms = h("input", { type: "checkbox", required: true });
  const privacy = h("input", { type: "checkbox", required: true });
  const error = errorBox();
  const form = h("form", {
    onsubmit: (event) => {
      event.preventDefault();
      submitting(form, error, async () => {
        if (!terms.checked || !privacy.checked) {
          throw new Error("Please agree to the Terms of Service and confirm you've read the Privacy Policy.");
        }
        const failed = PASSWORD_RULES.filter(([rule]) => !rule.test(password.input.value));
        if (failed.length) throw new Error(`Your password needs: ${failed.map(([, t]) => t.toLowerCase()).join(", ")}.`);
        const result = await cognito("SignUp", {
          Username: email.value.trim(),
          Password: password.input.value,
          UserAttributes: [
            { Name: "email", Value: email.value.trim() },
            { Name: "name", Value: name.value.trim() },
          ],
        });
        session.set("pendingSignup", {
          email: email.value.trim(),
          name: name.value.trim(),
          destination: result.CodeDeliveryDetails?.Destination,
        });
        pendingPassword = password.input.value;
        if (result.UserConfirmed) {
          await signIn(email.value, pendingPassword, false);
          pendingPassword = null;
          return afterSignIn(`Welcome to Family Foodie Book, ${me.displayName}!`);
        }
        go("#/confirm");
      });
    },
  },
    h("label", {}, "Your name", h("span", { class: "hint", text: "Shown on your recipes and comments. You can change it later." }), name),
    h("label", {}, "Email", email),
    h("label", {}, "Password", password.field),
    passwordRules(password.input),
    h("fieldset", { class: "agreements" },
      h("legend", { text: "Before you join" }),
      h("label", { class: "agreement" }, terms,
        h("span", {}, "I'm 13 or older and agree to the ", policyLink("terms.html", "Terms of Service"), ".")),
      h("label", { class: "agreement" }, privacy,
        h("span", {}, "I've read the ", policyLink("privacy.html", "Privacy Policy"), "."))),
    error,
    h("button", { type: "submit", text: "Create account" }));
  render(authPage("Create your account", "Save recipes, comment, and share with your family.", form,
    h("p", { class: "auth-switch" }, "Already have an account? ", h("a", { href: "#/signin", text: "Sign in" }))));
  name.focus();
}

function confirmView() {
  const pending = session.get("pendingSignup");
  if (!pending?.email) return go("#/signup");
  const code = h("input", { inputmode: "numeric", autocomplete: "one-time-code", required: true, maxlength: 10,
                            placeholder: "6-digit code" });
  const error = errorBox();
  const form = h("form", {
    onsubmit: (event) => {
      event.preventDefault();
      submitting(form, error, async () => {
        await cognito("ConfirmSignUp", { Username: pending.email, ConfirmationCode: code.value.trim() });
        if (!pendingPassword) return go("#/signin", "Email confirmed! Sign in to get started.");
        await signIn(pending.email, pendingPassword, false);
        pendingPassword = null;
        afterSignIn(`Welcome to Family Foodie Book, ${me.displayName}!`);
      });
    },
  },
    h("label", {}, "Confirmation code", code),
    config.localDev ? h("p", { class: "hint", text: "Local dev server: no email is sent. The code is printed in the server's terminal." }) : null,
    error,
    h("button", { type: "submit", text: "Confirm email" }));
  const resend = h("button", {
    type: "button",
    class: "link",
    text: "Send a new code",
    onclick: async () => {
      error.hidden = true;
      try {
        await cognito("ResendConfirmationCode", { Username: pending.email });
        showNotice("A new code is on its way.");
      } catch (err) {
        error.textContent = err.message;
        error.hidden = false;
      }
    },
  });
  render(authPage("Check your email",
    `We sent a code to ${pending.destination || pending.email}. Enter it below to finish creating your account.`,
    form, h("p", { class: "auth-switch" }, "Didn't get it? ", resend)));
  code.focus();
}

function forgotView() {
  let email = "";
  const step1 = () => {
    const emailField = emailInput(session.get("pendingSignup")?.email || "");
    const error = errorBox();
    const form = h("form", {
      onsubmit: (event) => {
        event.preventDefault();
        submitting(form, error, async () => {
          email = emailField.value.trim();
          const result = await cognito("ForgotPassword", { Username: email });
          step2(result.CodeDeliveryDetails?.Destination);
        });
      },
    }, h("label", {}, "Email", emailField), error, h("button", { type: "submit", text: "Send reset code" }));
    render(authPage("Reset your password", "We'll email you a code to choose a new password.", form,
      h("p", { class: "auth-switch" }, h("a", { href: "#/signin", text: "Back to sign in" }))));
    emailField.focus();
  };
  const step2 = (destination) => {
    const code = h("input", { inputmode: "numeric", autocomplete: "one-time-code", required: true, maxlength: 10 });
    const password = passwordInput("new-password");
    const error = errorBox();
    const form = h("form", {
      onsubmit: (event) => {
        event.preventDefault();
        submitting(form, error, async () => {
          await cognito("ConfirmForgotPassword", {
            Username: email, ConfirmationCode: code.value.trim(), Password: password.input.value,
          });
          go("#/signin", "Password changed. Sign in with your new password.");
        });
      },
    },
      h("label", {}, "Code", code),
      config.localDev ? h("p", { class: "hint", text: "Local dev server: no email is sent. The code is printed in the server's terminal." }) : null,
      h("label", {}, "New password", password.field),
      passwordRules(password.input),
      error,
      h("button", { type: "submit", text: "Change password" }));
    // Cognito answers the same whether or not the account exists, so this doesn't reveal who has one.
    render(authPage("Choose a new password",
      `If an account exists for ${email}, we sent a code to ${destination || "it"}.`, form,
      h("p", { class: "auth-switch" }, h("a", { href: "#/signin", text: "Back to sign in" }))));
    code.focus();
  };
  step1();
}

// ---------- routing ----------

// Set when the current page couldn't load because the network was unreachable.
let pageLoadFailed = false;

// The route being drawn, so the tour can wait for the page it asked for.
let currentRoute = Promise.resolve();
// The page the tour asked for (tourNavigate), and whether the route being drawn is it.
let pendingTourHash = null;
let routeByTour = false;

function routeNow() {
  currentRoute = route();
  return currentRoute;
}

async function route() {
  routeSeq += 1;
  routeByTour = pendingTourHash === (location.hash || "#/");
  pendingTourHash = null;
  pageLoadFailed = false;
  showNotice(flashMessage);
  flashMessage = "";
  renderNav();
  const [, page, id, extra] = (location.hash || "#/").split("/");
  view.classList.toggle("narrow", ["new", "edit", "profile"].includes(page));
  try {
    if (page === "signin") signInView();
    else if (page === "signup") signUpView();
    else if (page === "confirm") confirmView();
    else if (page === "forgot") forgotView();
    else if (page === "recipe" && id) await recipeView(id);
    else if (page === "tour-sample") await tourSampleView();
    else if (page === "new") await recipeFormView(null, { family: id === "family", familyId: extra });
    else if (page === "edit" && id) await recipeFormView(id);
    else if (page === "mine") await myRecipesView();
    else if (page === "family" && id) await familyDetailView(id);
    else if (page === "family") await familiesView();
    else if (page === "join" && id) await joinView(decodeURIComponent(id));
    else if (page === "profile") await profileView();
    else if (page === "appearance") appearanceView();
    else await feedView();
  } catch (error) {
    if (error instanceof NetworkError) {
      pageLoadFailed = true;
      render(h("p", { class: "empty", text: "This page will load by itself as soon as you're back online." }));
    }
    if (!(error instanceof StaleRoute)) showNotice(error.message);
  }
}

// An installed app has no reload button, so a page that couldn't load offline loads
// again by itself when the connection comes back. Only a failed page load does this:
// a save that failed offline leaves its form, and what was typed, alone.
window.addEventListener("online", async () => {
  if (!pageLoadFailed) return;
  if (!me) await loadMe().catch(() => {});
  await route();
});

// Errors thrown from form and button handlers end up here.
window.addEventListener("unhandledrejection", (event) => {
  if (event.reason instanceof StaleRoute) return event.preventDefault();
  showNotice(event.reason?.message || "Something went wrong.");
});

async function start() {
  try {
    config = await (await fetch("config.json", { cache: "no-store" })).json();
    await loadMe();
  } catch (error) {
    showNotice(error.message);
  }
  window.addEventListener("hashchange", routeNow);
  await route();
  followDeviceLocation();
  // sw.js keeps copies of the site's own files so the app opens offline.
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("sw.js").catch(() => {});
}

start();

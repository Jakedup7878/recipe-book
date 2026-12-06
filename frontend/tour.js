"use strict";

// The site tour: five stops through the real pages. Each stop opens its page, draws an
// outline around the part being explained, and shows a speech bubble beside it with
// Back, Next (Done on the last stop) and an Exit button. Esc exits too.
//
// The tour saves and uploads nothing: it only moves between pages (app.js gives it
// navigate(), which uses location.replace so the browser's history doesn't fill up),
// and app.js shows the recipe form read-only while the tour is running. Any page change
// the tour didn't make (a click on a link, the browser's Back) ends it quietly, and so
// does a reload: nothing about it is remembered.
//
// Loaded with defer, before app.js. Nothing here touches the page until start() is
// called, so the stops and position() can be tested without a browser (tour.test.js).

(function () {
  // Stop 4 is chosen when it's shown: a member in a family sees their family cards
  // (even at the 10-family limit, when there are no forms), anyone else the create and
  // join forms. `otherwise` is used when nothing matches `selector`.
  const STOPS = [
    { hash: "#/", title: "Home", highlights: [
      { selector: ".feed-section",
        text: "Your family's recipes and public ones from everyone, newest first." },
    ] },
    { hash: "#/new", title: "Write a recipe", highlights: [
      { selector: ".cover-field", text: "Add a photo of the finished dish." },
      { selector: ".step-row:first-child", text: "Add a photo under any step too, with that step's Add photo button." },
      { selector: ".visibility, .form-actions",
        text: "Choose who sees it: everyone, your family, or just you as a draft." },
    ] },
    { hash: "#/tour-sample", title: "A recipe page", highlights: [
      { selector: ".steps > li.has-photo",
        text: "Step photos sit right under their step. Tap one to see it full size. " +
              "On real recipes, your family can comment below." },
    ] },
    { hash: "#/family", title: "Family", highlights: [
      { selector: ".family-card",
        text: "Your families. Open one to see its recipes and members, and to invite people with a link.",
        otherwise: { selector: ".family-forms", text: "Start a family or join one, then invite people with a link." } },
    ] },
    { hash: "#/appearance", title: "Appearance", highlights: [
      { selector: ".style-section", text: "Make it look like your family's cookbook." },
    ] },
  ];

  // Where Back or Next lands. stop and highlight are 0-based; highlight may run one past
  // either end of its stop (Next from a stop's last highlight, Back from its first),
  // which moves to the next stop's first highlight or the previous stop's last one.
  // The ends of the tour hold still.
  function position(stop, highlight) {
    if (highlight < 0) {
      if (stop === 0) highlight = 0;
      else { stop -= 1; highlight = STOPS[stop].highlights.length - 1; }
    } else if (highlight >= STOPS[stop].highlights.length) {
      if (stop === STOPS.length - 1) highlight = STOPS[stop].highlights.length - 1;
      else { stop += 1; highlight = 0; }
    }
    const lastStop = stop === STOPS.length - 1;
    return {
      stop, highlight,
      count: `${stop + 1} of ${STOPS.length}`,
      isFirst: stop === 0 && highlight === 0,
      isLast: lastStop && highlight === STOPS[stop].highlights.length - 1,
    };
  }

  // The highlight to show, given has(selector): whether the page holds a match.
  function resolveHighlight(highlight, has) {
    return highlight.otherwise && !has(highlight.selector) ? highlight.otherwise : highlight;
  }

  const NARROW = 600;   // below this width the bubble docks to the bottom of the screen
  const PAD = 6;        // space between the outline and what it surrounds
  const GAP = 14;       // space between the outline and the bubble

  let tour = null;      // the running tour's state, or null

  const normalHash = (hash) => (hash && hash !== "#" ? hash : "#/");

  function el(tag, attrs = {}, text) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    if (text != null) node.textContent = text;
    return node;
  }

  // options.navigate(hash) changes page and resolves when it's drawn; options.isDirty()
  // says whether leaving now would lose typing; options.confirm is app.js's confirmDialog;
  // options.onEnd(reason) runs when the tour ends ("exit", "done" or "navigated").
  async function start(options = {}) {
    if (tour) stop("exit");
    const opener = document.activeElement;
    const confirm = options.confirm || window.confirmDialog;
    if (options.isDirty?.() && !await confirm({
      title: "Start the tour?",
      message: "What you've written here isn't saved yet.",
      confirmLabel: "Start tour",
      cancelLabel: "Keep writing",
    })) return;
    if (tour) return;  // started again while the question was open

    const bubble = el("div", { class: "tour-bubble", role: "dialog", "aria-labelledby": "tour-title",
                               "aria-describedby": "tour-text", tabindex: "-1" });
    const exit = el("button", { type: "button", class: "tour-exit secondary", "aria-label": "Exit tour" });
    exit.append(el("span", { "aria-hidden": "true" }, "✕"), " Exit");
    const count = el("p", { class: "tour-count" });
    const title = el("h2", { id: "tour-title", class: "tour-title" });
    const text = el("p", { id: "tour-text", class: "tour-text" });
    const back = el("button", { type: "button", class: "secondary" }, "Back");
    const next = el("button", { type: "button" });
    const actions = el("div", { class: "tour-actions" });
    actions.append(back, next);
    bubble.append(exit, count, title, text, actions);
    const outline = el("div", { class: "tour-outline", "aria-hidden": "true" });

    tour = { options, opener, bubble, outline, title, text, count, back, next,
             stop: 0, highlight: 0, targets: [], expectedHash: null, seq: 0 };
    exit.addEventListener("click", () => stop("exit"));
    back.addEventListener("click", () => show(tour.stop, tour.highlight - 1));
    next.addEventListener("click", () => {
      if (position(tour.stop, tour.highlight).isLast) stop("done");
      else show(tour.stop, tour.highlight + 1);
    });
    document.addEventListener("keydown", onKey);
    window.addEventListener("hashchange", onHashChange);
    window.addEventListener("resize", place);
    document.body.append(outline, bubble);
    await show(0, 0);
  }

  // Esc ends the tour, unless it's closing something of its own first (a photo opened
  // full size, a question): those are modal dialogs and take their Esc themselves.
  function onKey(event) {
    if (event.key !== "Escape" || event.defaultPrevented) return;
    if (document.querySelector("dialog[open]")) return;
    stop("exit");
  }

  // A page change the tour made is expected; any other means the member went somewhere.
  function onHashChange() {
    if (tour.expectedHash && normalHash(location.hash) === tour.expectedHash) {
      tour.expectedHash = null;
      return;
    }
    stop("navigated");
  }

  async function show(stopIndex, highlightIndex) {
    const pos = position(stopIndex, highlightIndex);
    const current = tour;
    const seq = ++current.seq;
    const here = STOPS[pos.stop];
    current.stop = pos.stop;
    current.highlight = pos.highlight;
    // The page changes first; the bubble waits for it, so it never points at the old page.
    // The first stop redraws its page even when the member is already on it, so a recipe
    // form being shown is drawn again read-only.
    if (current.pageStop !== pos.stop) {
      current.pageStop = pos.stop;
      current.bubble.hidden = true;
      current.outline.hidden = true;
      if (normalHash(location.hash) !== here.hash) current.expectedHash = here.hash;
      try { await current.options.navigate(here.hash); } catch { /* the bubble shows centered */ }
      if (tour !== current || seq !== current.seq) return;  // ended or moved on meanwhile
    }
    const has = (selector) => Boolean(document.querySelector(selector));
    const highlight = resolveHighlight(here.highlights[pos.highlight], has);
    current.targets = [...document.querySelectorAll(highlight.selector)].filter((node) => node.getClientRects().length);
    current.count.textContent = pos.count;
    current.title.textContent = here.title;
    current.text.textContent = highlight.text;
    current.back.disabled = pos.isFirst;
    current.next.textContent = pos.isLast ? "Done" : "Next";
    current.bubble.hidden = false;
    // Centered, unless the outlined part is taller than the screen: then its top shows.
    const [first] = current.targets;
    if (first) {
      const rects = current.targets.map((node) => node.getBoundingClientRect());
      const height = Math.max(...rects.map((r) => r.bottom)) - Math.min(...rects.map((r) => r.top));
      first.scrollIntoView({ block: height > window.innerHeight * 0.6 ? "start" : "center" });
    }
    place();
    current.bubble.focus({ preventScroll: true });
    // The bubble sits beside the outline, so it may still be just off screen.
    if (!current.bubble.classList.contains("docked") && !current.bubble.classList.contains("centered")) {
      current.bubble.scrollIntoView({ block: "nearest" });
    }
  }

  // Draws the outline around every target (one box around them all) and puts the bubble
  // under it, or above it when there's more room there. Without a target the bubble sits
  // in the middle of the screen; on narrow screens it docks to the bottom.
  function place() {
    if (!tour || tour.bubble.hidden) return;
    const { bubble, outline } = tour;
    const targets = tour.targets.filter((node) => node.isConnected && node.getClientRects().length);
    const docked = window.innerWidth < NARROW;
    bubble.classList.toggle("docked", docked);
    bubble.classList.toggle("centered", !docked && !targets.length);
    bubble.style.left = bubble.style.top = "";
    outline.hidden = !targets.length;
    if (!targets.length) return;

    const rects = targets.map((node) => node.getBoundingClientRect());
    const box = {
      left: Math.min(...rects.map((r) => r.left)) + window.scrollX - PAD,
      top: Math.min(...rects.map((r) => r.top)) + window.scrollY - PAD,
      right: Math.max(...rects.map((r) => r.right)) + window.scrollX + PAD,
      bottom: Math.max(...rects.map((r) => r.bottom)) + window.scrollY + PAD,
    };
    const pageWidth = document.documentElement.clientWidth;
    box.left = Math.max(window.scrollX, box.left);
    box.right = Math.min(window.scrollX + pageWidth, box.right);
    outline.style.left = `${box.left}px`;
    outline.style.top = `${box.top}px`;
    outline.style.width = `${box.right - box.left}px`;
    outline.style.height = `${box.bottom - box.top}px`;
    if (docked) return;

    const width = bubble.offsetWidth;
    const height = bubble.offsetHeight;
    const viewTop = window.scrollY;
    const viewBottom = viewTop + window.innerHeight;
    const below = viewBottom - box.bottom;
    const above = box.top - viewTop;
    let top = below >= height + GAP || below >= above ? box.bottom + GAP : box.top - GAP - height;
    // A target taller than the screen: keep the bubble on screen, over the outline's edge.
    top = Math.min(Math.max(top, viewTop + GAP), viewBottom - height - GAP);
    const left = Math.min(Math.max(box.left, window.scrollX + GAP), window.scrollX + pageWidth - width - GAP);
    bubble.style.left = `${Math.max(window.scrollX + GAP, left)}px`;
    bubble.style.top = `${Math.max(GAP, top)}px`;
  }

  // Ends the tour, leaving the member on the page they're on, and puts focus back where it
  // was (or on the page's heading, when that's gone or hidden).
  function stop(reason = "exit") {
    if (!tour) return;
    const { options, opener, bubble, outline } = tour;
    tour = null;
    document.removeEventListener("keydown", onKey);
    window.removeEventListener("hashchange", onHashChange);
    window.removeEventListener("resize", place);
    bubble.remove();
    outline.remove();
    Promise.resolve(options.onEnd?.(reason)).catch(() => {}).then(() => {
      if (tour) return;  // a new tour started meanwhile
      if (reason === "navigated") return;  // the member went somewhere: their navigation owns focus
      if (opener?.isConnected && opener.getClientRects().length && opener !== document.body) {
        opener.focus();
        return;
      }
      const heading = document.querySelector("main h1") || document.querySelector("main");
      if (!heading) return;
      if (!heading.hasAttribute("tabindex")) heading.setAttribute("tabindex", "-1");
      heading.focus();
    });
  }

  const active = () => tour !== null;

  window.RecipeTour = { STOPS, position, resolveHighlight, start, stop, active };
})();

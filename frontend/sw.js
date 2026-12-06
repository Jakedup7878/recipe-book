"use strict";

// Service worker: lets the installed app (and the site) open without a connection.
// It only handles page loads and the site's own files in SHELL. Every other request,
// including all API and sign-in calls, goes straight to the network and is never
// stored, so no recipes, account details or tokens are kept here.
//
// Network first: a deploy shows up on the next load, as it did before the app could
// be installed. The saved copy is used only when the network fails.
//
// Fonts (fonts/) are the exception: they're saved the first time this device uses one,
// in their own cache, and come from that copy afterwards. They never change, and saving
// them up front would make everyone download the fonts of styles they don't use.

const CACHE = "foodie-shell-v3";
const FONT_CACHE = "foodie-fonts-v1";
const SHELL = [
  "./", "index.html", "app.js", "theme.js", "photos.js", "tour.js", "styles.css", "config.json", "manifest.json",
  "styles/book.css", "styles/binder.css", "styles/recipe-box.css",
  "tour/sample-recipe.json", "tour/sample-cover.jpg", "tour/sample-step.jpg",
  "favicon.svg", "favicon.ico", "apple-touch-icon.png", "icon-192.png", "icon-512.png", "icon-maskable-512.png",
  "privacy.html", "terms.html",
];
const shellUrls = new Set(SHELL.map((path) => new URL(path, self.location).href));
const fontsPath = new URL("fonts/", self.location).pathname;

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(SHELL)).then(() => self.skipWaiting()));
});

// A new CACHE name (after changing SHELL) deletes the old copies. Saved fonts are kept.
self.addEventListener("activate", (event) => {
  event.waitUntil(caches.keys()
    .then((names) => Promise.all(names.filter((name) => ![CACHE, FONT_CACHE].includes(name))
      .map((name) => caches.delete(name))))
    .then(() => self.clients.claim()));
});

self.addEventListener("fetch", (event) => {
  const { request } = event;
  const url = new URL(request.url);
  url.search = "";
  url.hash = "";
  if (request.method === "GET" && url.origin === self.location.origin && url.pathname.startsWith(fontsPath)) {
    event.respondWith(savedFont(event, url.href));
    return;
  }
  const isPage = request.mode === "navigate";
  const saved = shellUrls.has(url.href);
  if (request.method !== "GET" || url.origin !== self.location.origin || !(isPage || saved)) return;
  event.respondWith(networkFirst(event, url.href, saved, isPage));
});

// A saved font is always good, so it's used without asking the network. A font this
// device hasn't used yet is fetched and saved; offline, it fails like any request and
// the page falls back to a system font.
async function savedFont(event, key) {
  const cache = await caches.open(FONT_CACHE);
  const copy = await cache.match(key);
  if (copy) return copy;
  const response = await fetch(event.request);
  if (response.ok && response.type === "basic") {
    const toSave = response.clone();
    event.waitUntil(cache.put(key, toSave));
  }
  return response;
}

async function networkFirst(event, key, saved, isPage) {
  try {
    const response = await fetch(event.request);
    if (saved && response.ok && response.type === "basic") {
      const copy = response.clone();
      event.waitUntil(caches.open(CACHE).then((cache) => cache.put(key, copy)));
    }
    return response;
  } catch (error) {
    // Offline. Any page of the app falls back to the app itself (it routes by #hash).
    const cache = await caches.open(CACHE);
    const copy = await cache.match(key, { ignoreVary: true })
      || (isPage && await cache.match(new URL("index.html", self.location).href, { ignoreVary: true }));
    if (copy) return copy;
    throw error;
  }
}

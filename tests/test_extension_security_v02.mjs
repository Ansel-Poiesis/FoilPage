// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import path from "node:path";
import test from "node:test";
import vm from "node:vm";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(__dirname, "..");
const extDir = path.join(root, "browser-extension");
const readExt = (name) => readFile(path.join(extDir, name), "utf8");

function channelLuminance(value) {
  const c = value / 255;
  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
}

function rgbLuminance([r, g, b]) {
  return 0.2126 * channelLuminance(r) + 0.7152 * channelLuminance(g) + 0.0722 * channelLuminance(b);
}

function hexToRgb(hex) {
  const clean = hex.replace("#", "");
  return [
    parseInt(clean.slice(0, 2), 16),
    parseInt(clean.slice(2, 4), 16),
    parseInt(clean.slice(4, 6), 16),
  ];
}

function parseCssRgb(value) {
  const match = String(value || "").match(/rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)(?:[,\s/]+([\d.]+))?\s*\)/i);
  if (!match) return null;
  return [Number(match[1]), Number(match[2]), Number(match[3]), match[4] === undefined ? 1 : Number(match[4])];
}

function contrastRatio(fgRgb, bgRgb) {
  const a = rgbLuminance(fgRgb);
  const b = rgbLuminance(bgRgb);
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}

async function loadBackgroundHarness({ openTabs = [] } = {}) {
  const contractSource = await readExt("ui-contract.js");
  const backgroundSource = (await readExt("background.js")).replace(/^import .*;\r?\n/gm, "");
  const saved = { localApiToken: "t".repeat(40) };
  const requests = [];
  const scriptingCalls = [];
  const timers = [];
  let cookieReads = 0;
  let healthCalls = 0;
  let listener = null;

  const chrome = {
    runtime: {
      id: "ext-security-test-id",
      getURL: (p = "") => `chrome-extension://ext-security-test-id/${p}`,
      getManifest: () => ({ version: "0.2.0" }),
      reload() {},
      async getContexts() { return []; },
      async sendMessage() {},
      onMessage: { addListener(fn) { listener = fn; } },
      onStartup: { addListener() {} },
      onInstalled: { addListener() {} },
      lastError: null,
    },
    storage: {
      local: {
        async get(key) {
          if (typeof key === "string") return { [key]: structuredClone(saved[key]) };
          if (Array.isArray(key)) return Object.fromEntries(key.map((k) => [k, structuredClone(saved[k])]));
          return structuredClone(saved);
        },
        async set(data) { Object.assign(saved, structuredClone(data)); },
      },
      onChanged: { addListener() {} },
    },
    tabs: {
      query(query, cb) {
        const patterns = Array.isArray(query?.url) ? query.url : (query?.url ? [query.url] : []);
        const matchesPattern = (url, pattern) => {
          const escaped = pattern.replace(/[.+?^${}()|[\]\\]/g, "\\$&").replace(/\*/g, ".*");
          return new RegExp(`^${escaped}$`).test(String(url || ""));
        };
        const result = patterns.length
          ? openTabs.filter((tab) => patterns.some((p) => matchesPattern(tab.url, p)))
          : [...openTabs];
        cb?.(result);
        return Promise.resolve(result);
      },
      sendMessage(_tabId, _msg, cb) { cb?.({ ok: true }); return Promise.resolve({ ok: true }); },
    },
    scripting: {
      async insertCSS(details) { scriptingCalls.push({ op: "insertCSS", tabId: details.target.tabId }); },
      async executeScript(details) { scriptingCalls.push({ op: "executeScript", tabId: details.target.tabId }); },
    },
    cookies: {
      async getAll() {
        cookieReads += 1;
        return [{ name: "sessionid", value: "sec-fixture", domain: ".douyin.com", path: "/", secure: true }];
      },
    },
    downloads: {
      onChanged: { addListener() {} },
      download(_opts, cb) { cb?.(1); },
      search(_query, cb) { cb?.([]); return Promise.resolve([]); },
      async cancel() {},
    },
    alarms: { create() {}, onAlarm: { addListener() {} } },
  };

  const context = {
    chrome, URL, AbortController, Date, Math, Promise, Set, Map,
    console: { log() {}, warn() {}, error() {} },
    navigator: { userAgent: "security-fixture" },
    getToken: async () => saved.localApiToken,
    health: async () => { healthCalls += 1; return { ok: true, service: "VideoToArticle", api_version: "1" }; },
    pickDouyinResolveCookies: (items) => items,
    browserFallbackMediaUrls: () => [],
    fetch: async () => { healthCalls += 1; return { ok: true, async json() { return { ok: true, extension_latest: "0.2.0" }; } }; },
    setTimeout(fn, delay) { const t = { fn, delay, unref() {} }; timers.push(t); return t; },
    clearTimeout() {},
    request: async (reqPath, options) => {
      requests.push({ path: reqPath, body: options?.body ? JSON.parse(options.body) : null });
      if (reqPath.startsWith("/v1/downloads?")) return { jobs: [] };
      if (reqPath === "/v1/downloads") return { job: { id: "aabbccddeeff", status: "downloading", url: JSON.parse(options.body).url } };
      if (reqPath.endsWith("/cancel")) return { job: { id: "aabbccddeeff", status: "cancelled" } };
      if (reqPath === "/v1/show") return { shown: true };
      return { ok: true };
    },
  };

  vm.runInNewContext(contractSource, context);
  vm.runInNewContext(backgroundSource, context);
  for (let i = 0; i < 4; i += 1) await new Promise((resolve) => setImmediate(resolve));

  const dispatch = (message, sender) => new Promise((resolve) => {
    const normalize = (value) => (value && typeof value === "object" ? structuredClone(value) : value);
    let syncCalled = false;
    let syncReply;
    let finished = false;
    let asyncReturn;
    asyncReturn = listener(message, sender, (reply) => {
      if (finished) {
        resolve({ reply: normalize(reply), asyncReturn });
      } else {
        syncCalled = true;
        syncReply = normalize(reply);
      }
    });
    finished = true;
    if (syncCalled) resolve({ reply: syncReply, asyncReturn });
    else if (asyncReturn === false || asyncReturn === undefined) resolve({ reply: undefined, asyncReturn });
  });

  return {
    dispatch,
    internals: context.__shengjianBackgroundInternals,
    get cookieReads() { return cookieReads; },
    get healthCalls() { return healthCalls; },
    requests,
    scriptingCalls,
    timers,
  };
}

function buildMainSandbox({ includeNodeProcess = false, includeNavigator = true } = {}) {
  const posted = [];
  const listeners = new Map();
  const fetched = [];
  const sandbox = {
    URL,
    console: { log() {}, warn() {}, error() {} },
    setTimeout: (fn) => { fn(); return 1; },
    clearTimeout: () => {},
    location: { origin: "https://www.douyin.com", href: "https://www.douyin.com/video/7691206606389808419" },
    document: { documentElement: { dataset: {} } },
    window: null,
    XMLHttpRequest: class {
      open(_m, url) { this.__shengjianUrl = String(url || ""); }
      send() {}
      addEventListener() {}
    },
  };
  if (includeNodeProcess) sandbox.process = { versions: { node: process.versions.node } };
  if (includeNavigator) sandbox.navigator = { userAgent: "Mozilla/5.0 Chromium" };
  sandbox.window = sandbox;
  sandbox.window.top = sandbox;
  sandbox.window.location = sandbox.location;
  sandbox.window.fetch = async (url, init) => {
    fetched.push({ url: String(url), init });
    return {
      ok: true,
      clone() { return this; },
      async text() {
        return JSON.stringify({
          aweme_detail: {
            aweme_id: "7691206606389808419",
            video: { play_addr: { url_list: ["https://v26.douyinvod.com/refreshed.mp4"] } },
          },
        });
      },
    };
  };
  sandbox.window.XMLHttpRequest = sandbox.XMLHttpRequest;
  sandbox.window.postMessage = (message, origin) => { posted.push({ message, origin }); };
  sandbox.window.addEventListener = (type, fn) => {
    if (!listeners.has(type)) listeners.set(type, []);
    listeners.get(type).push(fn);
  };
  sandbox.globalThis = sandbox;
  return { sandbox, posted, listeners, fetched };
}

function buildIsolatedContentSandbox(platformUrl) {
  const parsed = new URL(platformUrl);
  const windowListeners = new Map();
  const runtimeListeners = [];
  const docElement = { dataset: { shengjianMainNonce: "nonce-v02" }, querySelectorAll: () => [] };
  const makeEl = (tag) => ({
    tagName: String(tag || "div").toUpperCase(),
    className: "",
    dataset: {},
    style: { setProperty() {}, removeProperty() {} },
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    setAttribute() {},
    getAttribute: () => null,
    addEventListener() {},
    append() {},
    prepend() {},
    remove() {},
    querySelector: () => null,
    querySelectorAll: () => [],
    getBoundingClientRect: () => ({ left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 }),
  });
  const body = {
    querySelector: () => null,
    querySelectorAll: () => [],
    append() {},
    contains: () => false,
    getBoundingClientRect: () => ({ left: 0, top: 0, right: 1280, bottom: 800, width: 1280, height: 800 }),
  };
  class FakeCustomEvent {
    constructor(type, init = {}) {
      this.type = type;
      this.detail = init.detail;
    }
  }
  const sandbox = {
    URL,
    CustomEvent: FakeCustomEvent,
    console: { log() {}, warn() {}, error() {} },
    setTimeout: () => 1,
    clearTimeout: () => {},
    setInterval: () => 1,
    clearInterval: () => {},
    requestAnimationFrame: () => 1,
    MutationObserver: class { observe() {} disconnect() {} },
    ResizeObserver: class { observe() {} disconnect() {} },
    location: {
      href: parsed.href,
      origin: parsed.origin,
      hostname: parsed.hostname,
      pathname: parsed.pathname,
      search: parsed.search,
      hash: parsed.hash,
    },
    document: {
      hidden: false,
      documentElement: docElement,
      body,
      title: "Fixture Video",
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener() {},
      removeEventListener() {},
      createElement: (tag) => makeEl(tag),
      createElementNS: (_ns, tag) => makeEl(tag),
    },
    chrome: {
      runtime: {
        id: "ext-security-test-id",
        onMessage: {
          addListener(fn) { runtimeListeners.push(fn); },
          removeListener(fn) {
            const idx = runtimeListeners.indexOf(fn);
            if (idx >= 0) runtimeListeners.splice(idx, 1);
          },
        },
        sendMessage(_msg, cb) { cb?.({ ok: true }); },
        lastError: null,
      },
      storage: {
        local: { async get() { return {}; } },
        onChanged: { addListener() {} },
      },
    },
    window: null,
  };
  sandbox.window = sandbox;
  sandbox.window.top = sandbox;
  sandbox.window.location = sandbox.location;
  sandbox.window.addEventListener = (type, fn) => {
    if (!windowListeners.has(type)) windowListeners.set(type, new Set());
    windowListeners.get(type).add(fn);
  };
  sandbox.window.removeEventListener = (type, fn) => {
    windowListeners.get(type)?.delete(fn);
  };
  sandbox.window.dispatchEvent = (event) => {
    for (const fn of [...(windowListeners.get(event.type) || [])]) fn(event);
    return true;
  };
  sandbox.globalThis = sandbox;
  return { sandbox, windowListeners, runtimeListeners };
}

test("manifest.json enforces explicit MV3 CSP without widening permissions", async () => {
  const manifest = JSON.parse(await readExt("manifest.json"));
  const csp = manifest.content_security_policy?.extension_pages || "";
  assert.match(csp, /script-src 'self'/);
  assert.match(csp, /object-src 'none'/);
  assert.match(csp, /base-uri 'none'/);
  assert.match(csp, /form-action 'none'/);
  assert.doesNotMatch(csp, /unsafe-inline|unsafe-eval/i);
  assert.equal(manifest.externally_connectable, undefined);
  assert.ok(!manifest.host_permissions.includes("<all_urls>"));
  assert.deepEqual(manifest.permissions, ["activeTab", "storage", "cookies", "downloads", "alarms", "scripting"]);
});

test("background.js rejects foreign, missing, HTTP, iframe and cross-origin senders", async () => {
  const bg = await loadBackgroundHarness();
  const baseHealth = bg.healthCalls;
  const badSenders = [
    undefined,
    null,
    {},
    { id: "evil-other-extension", url: "chrome-extension://evil-other-extension/popup.html" },
    { id: "ext-security-test-id", tab: { id: 1, url: "https://evil.example/page" } },
    { id: "ext-security-test-id", tab: { id: 2, url: "http://www.douyin.com/video/7691206606389808419" } },
    { id: "ext-security-test-id", tab: { id: 3, url: "https://www.douyin.com/video/7691206606389808419" }, frameId: 2 },
    {
      id: "ext-security-test-id",
      tab: { id: 4, url: "https://www.douyin.com/video/7691206606389808419" },
      url: "https://evil.example/embed",
    },
  ];
  for (const sender of badSenders) {
    const res = await bg.dispatch({ type: "shengjian-authorized-status" }, sender);
    assert.deepEqual(res.reply, { ok: false, error: "forbidden_sender" });
    assert.equal(res.asyncReturn, false);
  }
  assert.equal(bg.cookieReads, 0);
  assert.equal(bg.healthCalls, baseHealth, "rejected senders must never trigger background work");
});

test("background.js strictly enforces popup-only, Douyin-only and same-platform privilege tiers", async () => {
  const bg = await loadBackgroundHarness();
  const id = "ext-security-test-id";
  const popup = { id, url: `chrome-extension://${id}/popup.html` };
  const douyinTab = { id, tab: { id: 10, url: "https://www.douyin.com/video/7691206606389808419" }, frameId: 0 };
  const biliTab = { id, tab: { id: 11, url: "https://www.bilibili.com/video/BV1xx411c7mD" }, frameId: 0 };
  const ytTab = { id, tab: { id: 12, url: "https://www.youtube.com/watch?v=dQw4w9WgXcQ" }, frameId: 0 };
  const xTab = { id, tab: { id: 13, url: "https://x.com/alice/status/123456789" }, frameId: 0 };

  // 1) Popup-only privileged messages must be blocked from every content-script tab.
  for (const type of ["shengjian-reload-extension", "shengjian-cancel-task", "shengjian-authorized-status", "shengjian-desktop-online"]) {
    for (const tabSender of [douyinTab, biliTab, ytTab, xTab]) {
      const blocked = await bg.dispatch({ type, id: "aabbccddeeff" }, tabSender);
      assert.deepEqual(blocked.reply, { ok: false, error: "forbidden_sender" }, `${type} must fail from ${tabSender.tab.url}`);
      assert.equal(blocked.asyncReturn, false);
    }
    const allowed = await bg.dispatch({ type, id: "aabbccddeeff" }, popup);
    assert.notEqual(allowed.reply?.error, "forbidden_sender", `${type} must work from popup`);
  }

  // 2) Douyin-only cookie/diagnostic messages must be blocked from Bilibili/YouTube/X tabs (and popup).
  for (const type of ["shengjian-authorized-download", "shengjian-capture-diagnostic"]) {
    for (const nonDouyin of [biliTab, ytTab, xTab, popup]) {
      const blocked = await bg.dispatch({ type, videoId: "7691206606389808419", diagnostic: {} }, nonDouyin);
      assert.deepEqual(blocked.reply, { ok: false, error: "forbidden_sender" }, `${type} must fail for non-Douyin sender`);
      assert.equal(blocked.asyncReturn, false);
    }
  }
  assert.equal(bg.cookieReads, 0, "blocked cross-platform attempts must never read Douyin cookies");

  // 3) Cross-platform content-script calls (including indirect Douyin cookie read via page-submit) are blocked.
  const crossSubmit = await bg.dispatch({
    type: "shengjian-page-submit",
    url: "https://www.douyin.com/video/7691206606389808419",
  }, biliTab);
  assert.deepEqual(crossSubmit.reply, { ok: false, error: "forbidden_sender" });
  assert.equal(bg.cookieReads, 0, "Bilibili tab cannot trigger Douyin cookie read via page-submit");

  for (const type of ["shengjian-library-status", "shengjian-open-existing", "shengjian-check-existing", "shengjian-task-state"]) {
    const crossProbe = await bg.dispatch({
      type,
      url: "https://www.douyin.com/video/7691206606389808419",
      destination: "document",
    }, ytTab);
    assert.deepEqual(crossProbe.reply, { ok: false, error: "forbidden_sender" }, `YouTube tab cannot probe Douyin via ${type}`);
  }

  // 4) Legitimate same-platform content-script calls and Douyin cookie/diagnostic calls succeed.
  const validBiliSubmit = await bg.dispatch({
    type: "shengjian-page-submit",
    url: "https://www.bilibili.com/video/BV1xx411c7mD",
    title: "Bili ok",
  }, biliTab);
  assert.equal(validBiliSubmit.reply?.ok, true);

  const validDouyinDiag = await bg.dispatch({
    type: "shengjian-capture-diagnostic",
    diagnostic: { outcome: "url_captured" },
  }, douyinTab);
  assert.equal(validDouyinDiag.reply?.ok, true);

  const validDouyinAuth = await bg.dispatch({
    type: "shengjian-authorized-download",
    videoId: "7691206606389808419",
  }, douyinTab);
  assert.equal(validDouyinAuth.reply?.ok, true);
  assert.equal(bg.cookieReads, 1, "legitimate Douyin tab authorized download reads cookies once");
});

test("background.js applies bounded jitter backoff for reconnect and tab reinjection", async () => {
  const openTabs = Array.from({ length: 6 }, (_, i) => ({
    id: 100 + i,
    url: `https://www.bilibili.com/video/BV1xx411c7m${i}`,
    discarded: false,
  }));
  const bg = await loadBackgroundHarness({ openTabs });

  // WebSocket reconnect jitter stays within [0.8 * base, min(15000, 1.2 * base)].
  const samples = Array.from({ length: 40 }, () => bg.internals.jitteredReconnectDelay(2000));
  assert.ok(samples.every((ms) => ms >= 1600 && ms <= 2400));
  assert.ok(new Set(samples).size > 1, "reconnect backoff must include jitter");
  const capped = Array.from({ length: 20 }, () => bg.internals.jitteredReconnectDelay(15000));
  assert.ok(capped.every((ms) => ms >= 12000 && ms <= 15000));

  // Tab reinjection deduplicates concurrent invocations and yields jittered batch timers beyond batchSize.
  const firstRun = bg.internals.reinjectSupportedVideoTabs({ batchSize: 2, baseDelayMs: 40 });
  const secondRun = bg.internals.reinjectSupportedVideoTabs({ batchSize: 2, baseDelayMs: 40 });
  for (let round = 0; round < 10; round += 1) {
    await new Promise((resolve) => setImmediate(resolve));
    const pending = bg.timers.splice(0);
    for (const timer of pending) {
      if (timer.delay >= 20 && timer.delay <= 250) timer.fn();
    }
  }
  const [count1, count2] = await Promise.all([firstRun, secondRun]);
  assert.equal(count1, 6);
  assert.equal(count2, 6);
  const executeTabs = bg.scriptingCalls.filter((c) => c.op === "executeScript").map((c) => c.tabId);
  assert.equal(executeTabs.length, 6, "concurrent reinject calls must not duplicate tab injection");
});

test("Douyin MAIN hook leaks zero globals in production, blocks cross-origin detail replay and silently drops bad refresh nonces", async () => {
  const mainSource = await readExt("content-main.js");

  // 1) Browser-like MAIN world (with navigator, no process) -> zero __shengjianMainInternals leak.
  const prod = buildMainSandbox({ includeNodeProcess: false, includeNavigator: true });
  vm.createContext(prod.sandbox);
  vm.runInContext(mainSource, prod.sandbox);
  assert.equal(prod.sandbox.__shengjianMainInternals, undefined);
  assert.equal("__shengjianMainInternals" in prod.sandbox, false);

  // 2) Even if a page spoofs window.process.versions.node in a browser (navigator present) -> still zero leak.
  const spoofed = buildMainSandbox({ includeNodeProcess: true, includeNavigator: true });
  vm.createContext(spoofed.sandbox);
  vm.runInContext(mainSource, spoofed.sandbox);
  assert.equal(spoofed.sandbox.__shengjianMainInternals, undefined);
  assert.equal("__shengjianMainInternals" in spoofed.sandbox, false);

  // 3) Bad nonce on REFRESH_REQUEST_SOURCE must be silently dropped with ZERO postMessage reply.
  const msgListeners = prod.listeners.get("message") || [];
  assert.ok(msgListeners.length >= 2);
  const beforePosts = prod.posted.length;
  for (const fn of msgListeners) {
    fn({
      origin: "https://www.douyin.com",
      data: { source: "shengjian-capture-refresh", nonce: "forged-wrong-nonce", videoId: "7691206606389808419" },
    });
  }
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(prod.posted.length, beforePosts, "mismatched refresh nonce must never emit a reply");

  // 4) rememberDetailRequest enforces same-origin before storing URLs for credentials:'include' replay.
  const nodeEnv = buildMainSandbox({ includeNodeProcess: true, includeNavigator: false });
  vm.createContext(nodeEnv.sandbox);
  vm.runInContext(mainSource, nodeEnv.sandbox);
  const internals = nodeEnv.sandbox.__shengjianMainInternals;
  const nonce = nodeEnv.sandbox.document.documentElement.dataset.shengjianMainNonce;
  internals.rememberDetailRequest("https://evil.example/aweme/v1/web/aweme/detail/?aweme_id=7691206606389808419");
  internals.rememberDetailRequest("//evil.example/aweme/v1/web/aweme/detail/?aweme_id=7691206606389808419");
  assert.equal(internals.detailRequests.size, 0, "cross-origin detail URLs must be rejected");
  const missing = await internals.refreshCapture({ nonce, videoId: "7691206606389808419" });
  assert.equal(missing.ok, false);
  assert.equal(nodeEnv.fetched.length, 0);

  // Same-origin relative URL is accepted and replayed only to window.location.origin.
  internals.rememberDetailRequest("/aweme/v1/web/aweme/detail/?aweme_id=7691206606389808419&a_bogus=ok");
  assert.equal(internals.detailRequests.size, 1);
  const refreshed = await internals.refreshCapture({ nonce, videoId: "7691206606389808419" });
  assert.equal(refreshed.ok, true);
  assert.equal(nodeEnv.fetched.length, 1);
  assert.equal(new URL(nodeEnv.fetched[0].url).origin, "https://www.douyin.com");
});

test("content.js resists captureRevision MAX_SAFE_INTEGER and huge-jump lockout attacks", async () => {
  const { sandbox } = buildIsolatedContentSandbox("https://www.douyin.com/video/7691206606389808419");
  vm.createContext(sandbox);
  for (const script of ["douyin-hosts.js", "page-actions.js", "content.js"]) {
    vm.runInContext(await readExt(script), sandbox);
  }
  const api = sandbox.__shengjianContentInternals;
  const target = "7691206606389808419";
  const nonce = "nonce-v02";
  const send = (item) => api.acceptMainWorldCapture({
    origin: "https://www.douyin.com",
    data: { source: "shengjian-media-capture", nonce, items: [item] },
  });

  // Pre-capture attack: MAX_SAFE_INTEGER and >64 jump before first real capture.
  send({ videoId: target, captureRevision: Number.MAX_SAFE_INTEGER, candidates: ["https://v26.douyinvod.com/evil-max.mp4"] });
  send({ videoId: target, captureRevision: 65, candidates: ["https://v26.douyinvod.com/evil-jump65.mp4"] });
  send({ videoId: target, captureRevision: 500_000, candidates: ["https://v26.douyinvod.com/evil-jump.mp4"] });
  send({ videoId: target, captureRevision: 1_000_001, candidates: ["https://v26.douyinvod.com/evil-cap.mp4"] });
  send({ videoId: target, captureRevision: -5, candidates: ["https://v26.douyinvod.com/evil-neg.mp4"] });
  assert.equal(api.capturedMediaUrl(target), "", "forged invalid revisions must not poison capture archive");

  // Legitimate revision 2 arrives and succeeds.
  send({ videoId: target, captureRevision: 2, candidates: ["https://v26.douyinvod.com/real-rev2.mp4"] });
  assert.equal(api.capturedMediaUrl(target), "https://v26.douyinvod.com/real-rev2.mp4");

  // Post-capture lockout attack: MAX_SAFE_INTEGER, +65 jump (67) and +50000 jump must be rejected.
  send({ videoId: target, captureRevision: Number.MAX_SAFE_INTEGER, candidates: ["https://v26.douyinvod.com/evil-lock.mp4"] });
  send({ videoId: target, captureRevision: 67, candidates: ["https://v26.douyinvod.com/evil-jump67.mp4"] });
  send({ videoId: target, captureRevision: 50_000, candidates: ["https://v26.douyinvod.com/evil-jump2.mp4"] });
  assert.equal(api.capturedMediaUrl(target), "https://v26.douyinvod.com/real-rev2.mp4");

  // Subsequent real revision 5 (and exact upper bound +64 -> 69) must still be accepted cleanly.
  send({ videoId: target, captureRevision: 5, candidates: ["https://v26.douyinvod.com/real-rev5.mp4"] });
  assert.equal(api.capturedMediaUrl(target), "https://v26.douyinvod.com/real-rev5.mp4");
  send({ videoId: target, captureRevision: 69, candidates: ["https://v26.douyinvod.com/real-rev69.mp4"] });
  assert.equal(api.capturedMediaUrl(target), "https://v26.douyinvod.com/real-rev69.mp4");
  // Next +65 jump (134) is rejected again.
  send({ videoId: target, captureRevision: 134, candidates: ["https://v26.douyinvod.com/evil-jump134.mp4"] });
  assert.equal(api.capturedMediaUrl(target), "https://v26.douyinvod.com/real-rev69.mp4");
});

test("all 4 content scripts ignore forged DOM CustomEvent superseded kill and clean up only via isolated world", async () => {
  const platforms = [
    { platform: "douyin", url: "https://www.douyin.com/video/7691206606389808419", scripts: ["douyin-hosts.js", "page-actions.js", "content.js"] },
    { platform: "bilibili", url: "https://www.bilibili.com/video/BV1xx411c7mD", scripts: ["ui-contract.js", "page-actions.js", "content-bili.js"] },
    { platform: "youtube", url: "https://www.youtube.com/watch?v=dQw4w9WgXcQ", scripts: ["ui-contract.js", "page-actions.js", "content-youtube.js"] },
    { platform: "x", url: "https://x.com/alice/status/123456789", scripts: ["ui-contract.js", "page-actions.js", "content-x.js"] },
  ];

  for (const entry of platforms) {
    const mainScriptSource = await readExt(entry.scripts.at(-1));
    assert.doesNotMatch(mainScriptSource, /window\.(?:addEventListener|dispatchEvent)\??\.?\([^)]*shengjian-content-superseded/,
      `${entry.scripts.at(-1)} must not use shared DOM window CustomEvent for teardown`);

    const { sandbox, runtimeListeners } = buildIsolatedContentSandbox(entry.url);
    vm.createContext(sandbox);
    for (const file of entry.scripts) {
      vm.runInContext(await readExt(file), sandbox);
    }
    assert.equal(runtimeListeners.length, 1, `${entry.platform} registers one runtime message listener`);

    // Page-world forged CustomEvent on shared window must do nothing.
    sandbox.window.dispatchEvent(new sandbox.CustomEvent("shengjian-content-superseded", {
      detail: { platform: entry.platform, epoch: "forged-by-page" },
    }));
    assert.equal(runtimeListeners.length, 1, `${entry.platform} must survive forged CustomEvent kill`);

    // Wrong sender.id on runtime superseded message must also be ignored.
    runtimeListeners[0]({ type: "shengjian-content-superseded", platform: entry.platform, epoch: "bad-sender" }, { id: "evil" }, () => {});
    assert.equal(runtimeListeners.length, 1, `${entry.platform} must ignore foreign runtime sender`);

    // Re-injecting inside the same isolated world tears down the prior instance via __fpActiveTeardown.
    vm.runInContext(mainScriptSource, sandbox);
    assert.equal(runtimeListeners.length, 1, `${entry.platform} reinjection replaces previous listener cleanly`);
    assert.equal(typeof sandbox.__fpActiveTeardown?.[entry.platform], "function");

    // Authorized runtime superseded message tears down cleanly.
    runtimeListeners[0]({ type: "shengjian-content-superseded", platform: entry.platform, epoch: "new-epoch" }, { id: "ext-security-test-id" }, () => {});
    assert.equal(runtimeListeners.length, 0, `${entry.platform} tears down on authorized runtime superseded message`);
  }
});

test("shared brand light warn contrast, popup zero innerHTML and dev-craft 4.0 typography/disabled states", async () => {
  const [contractSrc, brandCss, desktopBrandCss, popupJs, popupCss] = await Promise.all([
    readExt("ui-contract.js"),
    readExt("brand.css"),
    readFile(path.join(root, "app", "webview_ui", "css", "brand.css"), "utf8"),
    readExt("popup.js"),
    readExt("popup.css"),
  ]);

  // 1) Shared brand light warn token darkened to #7b4f08 (>= 5.8:1 on #f3ead5).
  const contractBox = {};
  vm.runInNewContext(contractSrc, contractBox);
  const light = contractBox.FoilPageContract.BRAND.popup.light;
  assert.equal(light.warn, "#7b4f08");
  const warnContrast = contrastRatio(hexToRgb(light.warn), hexToRgb(light.warnBg));
  assert.ok(warnContrast >= 5.8, `expected light warn contrast >= 5.8, got ${warnContrast.toFixed(2)}`);
  assert.match(brandCss, /--fp-popup-warn:#7b4f08;/);
  assert.ok(desktopBrandCss.includes("SPDX-License-Identifier: MPL-2.0"));

  // 2) Zero innerHTML / outerHTML / insertAdjacentHTML in popup.js.
  assert.doesNotMatch(popupJs, /\b(?:innerHTML|outerHTML|insertAdjacentHTML)\b/);

  // 3) Zero < 13px font-size declarations and zero opacity:0.56 disabled fade in popup.css.
  assert.doesNotMatch(popupCss, /opacity:\s*0\.56/);
  const smallFonts = [...popupCss.matchAll(/font-size:\s*([\d.]+)px/g)].filter((m) => Number(m[1]) < 13);
  assert.deepEqual(smallFonts.map((m) => m[0]), [], "popup.css must keep all font sizes >= 13px");

  // 4) Real Chromium popup verification across themes and 320/360/448 viewports.
  const browser = await chromium.launch({ headless: true });
  try {
    const popupOrigin = "http://127.0.0.1:49099";
    const desktopOrigin = "http://127.0.0.1:18765";
    const token = "popup-security-token-".repeat(2);
    const xssTitle = '测试<img src=x onerror="window.__xss=1">视频';
    const manyJobs = [
      { id: "j1", title: xssTitle, status: "downloading", progress: 0.4 },
      { id: "j2", title: "第二条任务", status: "transcribing", progress: 0.7 },
      { id: "j3", title: "第三条任务", status: "done", job_id: "doc1" },
      { id: "j4", title: "第四条溢出任务", status: "done", job_id: "doc2" },
    ];

    for (const { theme, width, offline } of [
      { theme: "light", width: 448, offline: false },
      { theme: "light", width: 320, offline: true },
      { theme: "dark", width: 360, offline: true },
    ]) {
      const page = await browser.newPage({ viewport: { width, height: 600 }, colorScheme: theme, reducedMotion: "reduce" });
      const errors = [];
      page.on("pageerror", (e) => errors.push(e.message));
      try {
        await page.addInitScript(({ token, manyJobs, offline }) => {
          globalThis.chrome = {
            storage: { local: { get: async () => ({ localApiToken: token }), set: async () => {} } },
            tabs: { query: async () => [{ id: 1, url: "https://www.youtube.com/watch?v=dQw4w9WgXcQ", title: "Fixture - YouTube" }] },
            runtime: {
              getManifest: () => ({ version: "0.2.0" }),
              sendMessage(msg, cb) {
                if (msg.type === "shengjian-page-submit") {
                  return new Promise((resolve) => {
                    window.__resolveSubmit = () => {
                      const reply = { ok: true, job: { id: "sub1" } };
                      cb?.(reply);
                      resolve(reply);
                    };
                  });
                }
                const reply = msg.type === "shengjian-authorized-status"
                  ? { ok: true, tasks: structuredClone(manyJobs), connection: offline ? "offline" : "online" }
                  : { ok: true };
                cb?.(reply);
                return Promise.resolve(reply);
              },
            },
          };
        }, { token, manyJobs, offline });

        await page.route("**/*", async (route) => {
          const url = new URL(route.request().url());
          if (url.origin === popupOrigin) {
            const name = url.pathname.slice(1);
            const contentType = name.endsWith(".css") ? "text/css"
              : name.endsWith(".js") ? "text/javascript; charset=utf-8"
                : name.endsWith(".png") ? "image/png" : "text/html; charset=utf-8";
            return route.fulfill({ status: 200, body: await readFile(path.join(extDir, name)), contentType });
          }
          if (url.origin !== desktopOrigin || offline) return route.abort("connectionrefused");
          const headers = {
            "access-control-allow-origin": popupOrigin,
            "access-control-allow-methods": "GET, POST, OPTIONS",
            "access-control-allow-headers": "Authorization, Content-Type",
          };
          if (route.request().method() === "OPTIONS") return route.fulfill({ status: 204, headers });
          if (url.pathname === "/health") {
            return route.fulfill({ json: { service: "VideoToArticle", api_version: "1", configured: true, extension_latest: "0.2.1" }, headers });
          }
          if (url.pathname === "/v1/downloads") return route.fulfill({ json: { jobs: [] }, headers });
          return route.abort();
        });

        await page.goto(`${popupOrigin}/popup.html`);
        await page.locator("#jobsPanel").waitFor();
        await page.locator("#connectionText").getByText(/已连接|未连接/, { exact: true }).waitFor();
        await page.locator("#jobsOverflow:visible").waitFor();

        const audit = await page.evaluate(() => {
          const visibleTextFonts = [];
          for (const el of document.querySelectorAll("body *")) {
            const style = getComputedStyle(el);
            if (style.display === "none" || style.visibility === "hidden" || el.closest("[hidden], .visually-hidden")) continue;
            const rect = el.getBoundingClientRect();
            if (rect.width <= 0 || rect.height <= 0) continue;
            const hasDirectText = [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim().length > 0);
            if (hasDirectText) visibleTextFonts.push({ tag: el.tagName, id: el.id, cls: el.className, size: parseFloat(style.fontSize) });
          }
          const overflowBtn = document.getElementById("jobsOverflow");
          const overflowStyle = getComputedStyle(overflowBtn);
          const versionNote = document.getElementById("versionNote");
          const versionText = document.getElementById("versionNoteText");
          const conn = document.getElementById("connection");
          const connText = document.getElementById("connectionText");
          return {
            xssHit: Boolean(window.__xss),
            injectedImgs: document.querySelectorAll('#jobs img[src="x"]').length,
            scrollWidth: document.documentElement.scrollWidth,
            innerWidth: window.innerWidth,
            minFont: Math.min(...visibleTextFonts.map((x) => x.size)),
            smallFonts: visibleTextFonts.filter((x) => x.size < 13),
            overflowDisabled: overflowBtn.disabled,
            overflowOpacity: overflowStyle.opacity,
            overflowCursor: overflowStyle.cursor,
            overflowFg: overflowStyle.color,
            overflowBg: overflowStyle.backgroundColor,
            versionVisible: !versionNote.hidden,
            versionFg: getComputedStyle(versionText).color,
            versionBg: getComputedStyle(versionNote).backgroundColor,
            connFg: getComputedStyle(connText).color,
            connBg: getComputedStyle(conn).backgroundColor,
          };
        });

        assert.equal(audit.xssHit, false);
        assert.equal(audit.injectedImgs, 0);
        assert.ok(audit.scrollWidth <= audit.innerWidth, `overflow at ${width}px: ${audit.scrollWidth} > ${audit.innerWidth}`);
        assert.deepEqual(audit.smallFonts, [], `visible text < 13px at ${theme}/${width}px: ${JSON.stringify(audit.smallFonts)}`);

        if (!offline && theme === "light" && audit.versionVisible) {
          const ratio = contrastRatio(parseCssRgb(audit.versionFg), parseCssRgb(audit.versionBg));
          assert.ok(ratio >= 4.5, `light #versionNoteText contrast ${ratio.toFixed(2)} < 4.5`);
        }
        if (!offline && theme === "light") {
          // R3-B P2-1: real in-flight aria-busy="true" preserves primary dark-green identity & cursor: wait
          await page.locator("#pageTranscribe").click();
          await page.waitForFunction(() => document.getElementById("pageTranscribe")?.getAttribute("aria-busy") === "true");
          const busyCheck = await page.evaluate(() => {
            const tr = document.getElementById("pageTranscribe");
            const dl = document.getElementById("pageDownload");
            const trCs = getComputedStyle(tr);
            const dlCs = getComputedStyle(dl);
            return {
              trBusy: tr.getAttribute("aria-busy"),
              trDisabled: tr.getAttribute("aria-disabled"),
              trCursor: trCs.cursor,
              trBg: trCs.backgroundColor,
              trColor: trCs.color,
              dlCursor: dlCs.cursor,
              dlBg: dlCs.backgroundColor,
            };
          });
          assert.equal(busyCheck.trBusy, "true");
          assert.equal(busyCheck.trDisabled, "true");
          assert.equal(busyCheck.trCursor, "wait", "submitting aria-busy=true button must show cursor: wait");
          assert.equal(busyCheck.trBg, "rgb(180, 235, 206)", "busy primary button must retain #b4ebce background instead of --fp-popup-wash");
          assert.equal(busyCheck.trColor, "rgb(20, 60, 48)", "busy primary button must retain #143c30 text color");
          assert.equal(busyCheck.dlCursor, "default", "non-busy disabled sibling button keeps cursor: default");
          assert.equal(busyCheck.dlBg, "rgb(25, 62, 51)", "non-busy disabled sibling button keeps dark-green disabled fill");
          await page.evaluate(() => window.__resolveSubmit?.());
        }
        if (offline) {
          assert.equal(audit.overflowDisabled, true);
          assert.equal(audit.overflowOpacity, "1", "disabled button must not fade with opacity");
          assert.equal(audit.overflowCursor, "default", "non-busy disabled button must use default cursor");
          const ratio = contrastRatio(parseCssRgb(audit.overflowFg), parseCssRgb(audit.overflowBg));
          assert.ok(ratio >= 4.5, `${theme} offline #jobsOverflow contrast ${ratio.toFixed(2)} < 4.5`);
          if (theme === "light") {
            const connRatio = contrastRatio(parseCssRgb(audit.connFg), parseCssRgb(audit.connBg));
            assert.ok(connRatio >= 4.5, `light offline #connectionText contrast ${connRatio.toFixed(2)} < 4.5`);
          }
        }
        assert.deepEqual(errors, []);
      } finally {
        await page.close();
      }
    }
  } finally {
    await browser.close();
  }
});

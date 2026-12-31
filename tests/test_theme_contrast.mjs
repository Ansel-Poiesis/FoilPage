// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
// 主题对比度守护（00-待办 #9）：--faint / --muted 在每套主题的底色上必须
// 达到 WCAG AA 正文标准（≥4.5:1）。0.13.0 前深色系 faint 普遍只有 3.x、
// 浅色系只有 1.9-2.0；本套件直接从 CSS 实算比值，防止后续调色回退。
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

function channel(value) {
  const c = value / 255;
  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
}
function luminance(hex) {
  const h = hex.replace("#", "");
  const r = parseInt(h.slice(0, 2), 16);
  const g = parseInt(h.slice(2, 4), 16);
  const b = parseInt(h.slice(4, 6), 16);
  return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);
}
function contrast(fg, bg) {
  const a = luminance(fg);
  const b = luminance(bg);
  const hi = Math.max(a, b);
  const lo = Math.min(a, b);
  return (hi + 0.05) / (lo + 0.05);
}
function token(body, name) {
  const match = body.match(new RegExp(`--${name}:\\s*(#[0-9a-fA-F]{6})`));
  return match ? match[1] : null;
}
function themeBlocks(css) {
  return [...css.matchAll(/body\[data-theme="([^"]+)"\]\s*\{([^}]*)\}/g)]
    .map((m) => ({ name: m[1], body: m[2] }));
}

const SURFACE_TOKENS = ["bg", "surface", "hover", "navpanel", "badge", "row-alt", "header-bg", "sidebar"];

async function assertThemeContrast(cssPath, label) {
  const css = await readFile(new URL(`../${cssPath}`, import.meta.url), "utf8");
  const seen = new Set();
  for (const { name, body } of themeBlocks(css)) {
    const bg = token(body, "bg");
    if (!bg) continue;
    const surfaces = SURFACE_TOKENS.map((t) => token(body, t)).filter(Boolean);
    if (!surfaces.length) continue;
    const key = `${label}:${name}:${token(body, "faint")}`;
    if (seen.has(key)) continue;
    seen.add(key);
    for (const text of ["faint", "muted"]) {
      const fg = token(body, text);
      if (!fg) continue;
      const worst = Math.min(...surfaces.map((s) => contrast(fg, s)));
      assert.ok(
        worst >= 4.5,
        `${label} [${name}] --${text} ${fg} 最差底色对比度 ${worst.toFixed(2)} < 4.5`,
      );
    }
  }
  return seen.size;
}

function parseHex(hex) {
  const h = hex.replace("#", "");
  return [
    parseInt(h.slice(0, 2), 16),
    parseInt(h.slice(2, 4), 16),
    parseInt(h.slice(4, 6), 16),
  ];
}
function mixHex(fg, bg, ratio) {
  const a = parseHex(fg);
  const b = parseHex(bg);
  const parts = [0, 1, 2].map((i) => Math.round(a[i] * ratio + b[i] * (1 - ratio)));
  return "#" + parts.map((v) => v.toString(16).padStart(2, "0")).join("");
}

const EXPECTED_THEMES = [
  "dark",
  "paper",
  "dracula",
  "tokyo-night",
  "nord",
  "mocha",
  "gruvbox",
  "rose-pine",
  "latte",
  "nord-light",
];

test("app.css 每套主题的 faint/muted 对比度 ≥ 4.5:1", async () => {
  const count = await assertThemeContrast("app/webview_ui/css/app.css", "app.css");
  assert.ok(count >= 10, `应覆盖深/白岩主题与 8 套社区主题，实际 ${count} 组`);
});

test("app.css 全 10 套主题核心语义色对比度均 ≥ 4.5:1（白岩告警按钮 ≥ 5.0:1）", async () => {
  const css = await readFile(new URL("../app/webview_ui/css/app.css", import.meta.url), "utf8");
  const byName = new Map(themeBlocks(css).map((b) => [b.name, b.body]));
  for (const name of EXPECTED_THEMES) {
    const body = byName.get(name);
    assert.ok(body, `缺少主题定义: ${name}`);
    const bg = token(body, "bg");
    const surface = token(body, "surface");
    const disabled = token(body, "disabled");
    const muted = token(body, "muted");
    const primary = token(body, "primary");
    const primaryDim = token(body, "primary-dim");
    const onPrimary = token(body, "on-primary");
    const danger = token(body, "danger");
    const dangerDim = token(body, "danger-dim");
    const onDanger = token(body, "on-danger");
    const amber = token(body, "amber");
    const amberDim = token(body, "amber-dim");
    const blue = token(body, "blue");
    const blueDim = token(body, "blue-dim");

    const checks = [
      ["--primary vs --surface", primary, surface, 4.5],
      ["--primary vs --bg", primary, bg, 4.5],
      ["--primary vs --primary-dim", primary, primaryDim, 4.5],
      ["--on-primary vs --primary", onPrimary, primary, 4.5],
      ["--danger vs --surface", danger, surface, 4.5],
      ["--danger vs --bg", danger, bg, 4.5],
      ["--danger vs --danger-dim", danger, dangerDim, 4.5],
      ["--on-danger vs --danger", onDanger, danger, 4.5],
      ["--amber vs --surface", amber, surface, 4.5],
      ["--amber vs --bg", amber, bg, 4.5],
      ["--amber vs --amber-dim", amber, amberDim, 4.5],
      ["--amber vs alert-chip(9%)", amber, mixHex(amber, bg, 0.09), name === "paper" ? 5.0 : 4.5],
      ["--blue vs --surface", blue, surface, 4.5],
      ["--blue vs --bg", blue, bg, 4.5],
      ["--blue vs --blue-dim", blue, blueDim, 4.5],
      ["--muted vs --disabled", muted, disabled, 4.5],
    ];
    for (const [pair, fg, b, minRatio] of checks) {
      assert.ok(fg && b, `[${name}] ${pair} 缺少色值令牌`);
      const ratio = contrast(fg, b);
      assert.ok(
        ratio >= minRatio,
        `[${name}] ${pair} (${fg} on ${b}) 对比度 ${ratio.toFixed(2)} < ${minRatio}`,
      );
    }
  }
});

test("product.css 不再拥有主题令牌", async () => {
  const css = await readFile(new URL("../app/webview_ui/css/product.css", import.meta.url), "utf8");
  assert.equal(themeBlocks(css).length, 0);
  assert.doesNotMatch(css, /--(?:bg|surface|text|primary|neo-light):/);
  assert.doesNotMatch(css, /--foilpage-(?:forest|jade|ivory|copper)/);
});

test("应用内 toast 具备 aria 播报语义且错误态升级为 alert", async () => {
  const html = await readFile(new URL("../app/webview_ui/index.html", import.meta.url), "utf8");
  assert.match(html, /id="toast"[^>]*role="status"[^>]*aria-live="polite"/);
  const app = await readFile(new URL("../app/webview_ui/js/app.js", import.meta.url), "utf8");
  assert.match(app, /setAttribute\("role", kind === "error" \? "alert" : "status"\)/);
  assert.match(app, /setAttribute\("aria-live", kind === "error" \? "assertive" : "polite"\)/);
});

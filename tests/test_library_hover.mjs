// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
import assert from 'node:assert/strict';
import {after, before, test} from 'node:test';
import {chromium} from 'playwright';
import installMock from './ui_fixture.cjs';

let browser;
before(async () => { browser = await chromium.launch(); });
after(async () => { await browser?.close(); });

async function open(t) {
  const page = await browser.newPage({viewport: {width: 1272, height: 774}});
  page.setDefaultTimeout(4000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  t.after(async () => {
    await page.close();
    assert.deepEqual(errors, []);
  });
  await page.addInitScript(installMock, {nativeChrome: true});
  await page.goto(new URL('../app/webview_ui/index.html', import.meta.url).href);
  await page.waitForFunction(() => window.__appReady);
  await page.click('[data-page=library]');
  await page.waitForSelector('#readerBody p');
  return page;
}

test('pointer opens groups and crosses the gap diagonally without invoking actions', async t => {
  const page = await open(t);
  const reader = page.locator('#readerBody');
  await reader.click({button:'right', position:{x:24, y:32}});
  const root = page.locator('.doc-context-menu');
  const sub = root.locator('.doc-submenu');
  const reads = await page.evaluate(() => __fixtureCalls.filter(method => method === 'get_reader').length);
  await root.locator('[data-act=subtitle]').hover();
  await sub.locator('[data-act=vtt]').waitFor();
  assert.equal(await page.evaluate(() => __fixtureCalls.filter(method => method === 'get_reader').length), reads);
  await root.locator('[data-act=files]').hover();
  await sub.locator('[data-act=export-zip]').waitFor();
  assert.equal(await sub.locator('[data-act=back]').isVisible(), false);
  const a = await root.boundingBox(), b = await sub.boundingBox();
  assert.ok(b.x >= a.x + a.width);
  const target = await sub.locator('[data-act=export-zip]').boundingBox();
  await page.mouse.move(target.x + 8, target.y + 12, {steps: 12});
  assert.equal(await sub.locator('[data-act=export-zip]').isVisible(), true);
  await root.locator('[data-act=files]').click();
  assert.equal(await sub.locator('[data-act=export-zip]').isVisible(), true);
  assert.equal(await sub.locator('[data-act=back]').isVisible(), true);
  await root.locator('[data-act=process]').hover();
  await sub.locator('[data-act=translate]').waitFor();
  assert.equal(await sub.locator('[data-act=export-zip]').count(), 0);
  await root.locator('[data-act=remove]').hover();
  await sub.locator('[data-act=delete-all]').hover();
  assert.equal(await page.locator('#dlgOk').isVisible(), false);
  assert.equal(await page.evaluate(() => __fixtureCalls.some(name => /delete_texts|delete_library_items|export_subtitles/.test(name))), false);
  await page.mouse.move(5, 5);
  await sub.waitFor({state:'detached'});
  assert.equal(await root.isVisible(), true);
  await page.mouse.click(5, 5);
  assert.equal(await root.count(), 0);
});

test('keyboard stays in the active level and Escape restores focus one level at a time', async t => {
  const page = await open(t);
  const reader = page.locator('#readerBody');
  await reader.press('Shift+F10');
  const wrap = page.locator('[data-act=wrap]');
  await wrap.press('ArrowRight');
  await page.keyboard.press('End');
  assert.equal(await page.locator('.doc-submenu [role=menuitemradio]:focus').count(), 1);
  await page.keyboard.press('ArrowLeft');
  assert.equal(await wrap.getAttribute('aria-expanded'), 'false');
  assert.equal(await wrap.evaluate(el => document.activeElement === el), true);
  await wrap.hover();
  await page.locator('.doc-submenu [role=menuitemradio]').first().waitFor();
  await page.keyboard.press('Escape');
  assert.equal(await wrap.isVisible(), true);
  await page.keyboard.press('Escape');
  assert.equal(await reader.evaluate(el => document.activeElement === el), true);
});

test('right edge flips the flyout and short windows keep its actions reachable', async t => {
  const page = await open(t);
  await page.setViewportSize({width:660, height:240});
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  const row = page.locator('.doc-open').first();
  await row.evaluate(el => el.dispatchEvent(new MouseEvent('contextmenu', {
    bubbles:true, cancelable:true, clientX:655, clientY:230, button:2,
  })));
  const root = page.locator('.doc-context-menu');
  await root.locator('[data-act=files]').hover();
  const sub = root.locator('.doc-submenu');
  await sub.waitFor();
  const a = await root.boundingBox(), b = await sub.boundingBox();
  assert.ok(b.x >= 8 && b.x + b.width <= a.x && b.y >= 8 && b.y + b.height <= 232);
  await sub.locator('[data-act=export-zip]').hover();
  assert.ok(await sub.evaluate(node => node.scrollTop > 0));
  await page.keyboard.press('Escape');
  assert.equal(await sub.count(), 0);
  assert.equal(await root.isVisible(), true);
});

test('a batch selection exposes single-document groups on hover without changing the selection', async t => {
  const page = await open(t);
  const row = page.locator('.doc[data-doc-id="job:1"]');
  await row.click({modifiers:['Control']});
  await page.waitForSelector('#libBatchDock:not([hidden])');
  await row.click({button:'right', position:{x:60, y:15}});
  await page.locator('[data-act=single-doc-menu]').hover();
  await page.locator('[data-act=files]').hover();
  await page.locator('.doc-submenu .doc-submenu [data-act=copy-md]').hover();
  assert.equal(await page.locator('.doc-check-input:checked').count(), 1);
  await page.keyboard.press('Escape');
  assert.equal(await page.locator('.doc-submenu').count(), 1);
});

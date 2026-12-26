// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
import assert from 'node:assert/strict';
import {before, after, test} from 'node:test';
import {chromium} from 'playwright';
import installMock from './ui_fixture.cjs';

let browser;
before(async () => { browser = await chromium.launch({headless:true}); });
after(async () => { await browser?.close(); });

async function workspace(t) {
  const page = await browser.newPage({viewport:{width:560, height:500}});
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  t.after(async () => { await page.close(); assert.deepEqual(errors, []); });
  await page.addInitScript(installMock, {nativeChrome:true});
  await page.route('http://127.0.0.1:18765/v1/media/**', route => route.fulfill({status:404}));
  await page.goto(new URL('../app/webview_ui/index.html', import.meta.url).href);
  await page.click('[data-page=workbench]');
  await page.waitForSelector('.job-open');
  return page;
}

function completed(id) {
  return {task_id:'job:' + id, kind:'terminal', task_kind:'transcription',
    title:'转写成功', message:'同名素材', target_view:'library', target_tab:'final'};
}

const push = (page, ...notifications) => page.evaluate(events => __onState({notifications:events}), notifications);

test('successive completions share a receipt and retain distinct keyboard destinations', async t => {
  const page = await workspace(t);
  await push(page, completed(0));
  await push(page, completed(0), completed(2));
  assert.equal(await page.locator('.toast-item').count(), 1);
  assert.equal(await page.locator('.toast-title').textContent(), '已完成 2 项转写任务');
  const action = page.locator('.toast-action');
  await action.focus();
  await page.keyboard.press('Enter');
  assert.equal(await page.locator('.toast-results button').count(), 2);
  assert.equal(await page.locator('.toast-results button:first-child:focus').count(), 1);
  await page.keyboard.press('Escape');
  assert.ok(await action.evaluate(button => button === document.activeElement));
  await page.keyboard.press('Enter');
  await page.keyboard.press('Tab');
  await page.keyboard.press('Enter');
  await page.waitForFunction(() => Library.currentTaskId() === 'job:2');
  assert.equal(await page.locator('#toastStack :focus').count(), 0, 'opening a document should not pin the remaining receipt');
  assert.equal(await action.textContent(), '查看文稿');
  await action.click();
  await page.waitForFunction(() => Library.currentTaskId() === 'job:0');
  assert.equal(await page.locator('.toast-item').count(), 0);
});

test('the active chooser fits long source titles and keeps incoming jobs separate', async t => {
  const page = await workspace(t);
  const title = '<b>source</b>' + '非常长的标题'.repeat(24);
  await page.evaluate(() => {
    AppState.settings.font_scale = 1.3;
    applyFontScale();
    I18n.setLanguage('en');
  });
  await push(page, completed(0), {...completed(1), message:title});
  await page.getByRole('button', {name:'Show all', exact:true}).click();
  await push(page, completed(2));
  assert.equal(await page.locator('.toast-results button').count(), 2);
  assert.equal(await page.locator('.toast-results button').last().textContent(), title);
  assert.ok(await page.locator('.toast-results').evaluate(body => body.scrollWidth <= body.clientWidth));
  assert.equal(await page.locator('.toast-item:visible').count(), 0);
  await page.keyboard.press('Escape');
  assert.equal(await page.locator('.toast-item:visible').count(), 2);
});

test('errors jump ahead of pending successes without deleting older actions behind a dialog', async t => {
  const page = await workspace(t);
  await page.evaluate(() => openModal('确认', '保持当前操作'));
  const jobs = Array.from({length:14}, (_, i) => ({...completed(i), kind:'verify'}));
  await push(page, ...jobs, {...completed(7), failed:true, title:'转写失败', target_view:'workbench'});
  assert.equal(await page.locator('.toast-item:visible').count(), 0);
  await page.keyboard.press('Escape');
  assert.equal(await page.locator('.toast-item:visible').count(), 2);
  assert.equal(await page.locator('[role=alert].toast-item:visible').count(), 1);
  await page.evaluate(() => toast('已复制', 'success'));
  assert.ok(await page.isVisible('.toast-item.err'));
  await page.evaluate(() => toastManager.dismissTransient());
  assert.equal(await page.locator('.toast-item').count(), 15);
  await page.locator('.toast-item.err .toast-close').click();
  assert.equal(await page.locator('.toast-item:visible').count(), 2);
  assert.ok(await page.locator('.toast-item').first().isVisible());
});

test('focus holds a receipt in place and Escape returns to the previous control with reduced motion', async t => {
  const page = await workspace(t);
  await page.emulateMedia({reducedMotion:'reduce'});
  await page.evaluate(() => {
    I18n.setLanguage('en');
    AppState.settings.font_scale = 1.3;
    applyFontScale();
  });
  await push(page, completed(0));
  const action = page.locator('.toast-action').first();
  const origin = page.locator('[data-page=workbench]');
  await origin.focus();
  await action.focus();
  const before = await action.boundingBox();
  await push(page, completed(1));
  assert.deepEqual(await action.boundingBox(), before);
  assert.equal(await page.locator('.toast-item:visible').count(), 2);
  assert.equal(await action.textContent(), 'Open document');
  assert.ok(await page.locator('.toast-item').evaluateAll(items => items.every(node =>
    getComputedStyle(node).animationName === 'none' && node.scrollWidth <= node.clientWidth)));
  await page.keyboard.press('Escape');
  assert.ok(await origin.evaluate(node => node === document.activeElement));
  assert.equal(await page.locator('.toast-item').count(), 1);
});

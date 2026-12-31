// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
import assert from 'node:assert/strict';
import {before, after, test} from 'node:test';
import {chromium} from 'playwright';
import path from 'node:path';
import {pathToFileURL} from 'node:url';
import installMock from './ui_fixture.cjs';

let browser;
const taskId = 'dl:123456abcdef';
before(async () => { browser = await chromium.launch({headless: true}); });
after(async () => { await browser?.close(); });

async function open(queue) {
  const page = await browser.newPage({viewport: {width: 1280, height: 800}});
  page.setDefaultTimeout(5000);
  page.errors = [];
  page.on('pageerror', error => page.errors.push(error.message));
  await page.route(/^https?:/, route => route.abort());
  await page.addInitScript(installMock, {});
  await page.goto(pathToFileURL(path.resolve(import.meta.dirname, '../app/webview_ui/index.html')).href);
  await page.waitForSelector('.nav-row[aria-current=page]');
  await page.evaluate(({queue, taskId}) => {
    window.submissions = [];
    window.cancellations = [];
    const task = {
      task_id: taskId, kind: 'download', display_title: '等待测试', progress: 0, error: '',
      status: queue === 'extension' ? 'awaiting_browser' : 'received',
      error_details: queue === 'extension' ? {code: 'desktop_pending', diagnostic: {dispatch_attempts: 0}} : {},
    };
    __MOCK__.get_tasks = () => window.submissions.length ? [task] : [];
    __MOCK__.download_from_url = (...args) => {
      window.submissions.push(args);
      return {ok: true, queued_for: queue, task_id: taskId};
    };
    __MOCK__.cancel_tasks = ids => {
      window.cancellations.push(ids);
      task.status = 'cancelled';
      return {ok: true};
    };
  }, {queue, taskId});
  return page;
}

for (const quick of [false, true]) {
  test((quick ? 'quick add' : 'links') + ' rejects ambiguous pastes and leaves only failed rows for retry', async () => {
    const page = await open('service');
    try {
      const good = 'https://www.bilibili.com/video/BV1offline';
      const bad = 'https://example.invalid/bad';
      await page.evaluate(quick => {
        if (quick) Workbench.openQuickAdd('links');
        else switchView('links');
        __MOCK__.download_from_url = url => {
          submissions.push(url);
          return url.includes('bad') ? {ok:false, error:'暂不可用'} : {ok:true, task_id:'dl:123456abcdef'};
        };
      }, quick);
      const input = page.locator(quick ? '#quickLinkUrl' : '#linkUrl');
      const send = page.locator(quick ? '#quickAddSubmit' : '#linkForm button[type=submit]');
      const receipt = page.locator(quick ? '#quickAddResults' : '#linkResults');
      await input.fill(good + ' ' + bad);
      await send.click();
      assert.equal(await input.inputValue(), good + ' ' + bad);
      assert.deepEqual(await page.evaluate(() => submissions), []);
      await input.fill([good, '', bad, good].join('\n'));
      await send.click();
      await receipt.locator('details[open]').waitFor();
      assert.deepEqual(await page.evaluate(() => submissions), [good, bad]);
      assert.equal(await input.inputValue(), bad);
      assert.equal(await receipt.locator('li').count(), 3);
      assert.match(await receipt.locator('li').nth(1).innerText(), /第 3 行/);
      assert.match(await receipt.innerText(), /暂不可用/);
      assert.match(await receipt.innerText(), /本次重复/);
      if (!quick) assert.ok(await page.locator('#viewQueuedLink').isVisible());
      await send.click();
      assert.deepEqual(await page.evaluate(() => submissions), [good, bad, bad]);
      assert.deepEqual(page.errors, []);
    } finally { await page.close(); }
  });
}

test('file receipts identify failures, and WebM video actions depend on the detected track', async () => {
  const page = await open('service');
  try {
    await page.evaluate(() => {
      switchView('import');
      Tools.beginNativeDrop();
      Tools.finishNativeDrop({ok:true, imported:1, enqueued:['123abc'], failed:1, skipped:1, items:[
        {name:'电影.webm',status:'queued'}, {name:'语音.webm',status:'skipped'},
        {name:'旧录音.wav',status:'failed',reason:'missing'},
      ]});
    });
    const receipt = page.locator('#importResults details[open]');
    assert.equal(await receipt.locator('li').count(), 3);
    assert.match(await receipt.innerText(), /旧录音.wav\s*文件不存在/);
    assert.deepEqual(await page.evaluate(() => {
      AppState.tasks = [{source_path:'电影.webm',media_type:'video'}, {source_path:'语音.webm',media_type:'audio'}];
      return ['电影.webm','语音.webm','未知.webm'].map(p => MaterialNavigation.isVideo(p));
    }), [true, false, false]);
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('explorer fallback names the folder and the stopped service links to local API controls', async () => {
  const page = await open('service');
  try {
    await page.evaluate(() => {
      __MOCK__.open_chrome_extensions = () => ({ok:true, browser:'explorer'});
      Object.defineProperty(navigator, 'clipboard', {configurable:true, value:{writeText:async () => {}}});
      __MOCK__.browser_status = () => ({ok:true, running:false, configured:false, extension_dir:'fixture'});
      switchView('browser');
    });
    await page.locator('#openExtPage').click();
    await page.waitForFunction(() => !!document.getElementById('toast').textContent);
    assert.match(await page.locator('#toast').innerText(), /已打开扩展文件夹/);
    await page.locator('#browserSettings').click();
    await page.getByRole('button', {name:'只读 MCP', exact:true}).waitFor();
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('offline link receipt opens the original task with a visible cancel action', async () => {
  const page = await open('extension');
  try {
    await page.evaluate(() => switchView('links'));
    await page.locator('#linkUrl').fill('https://www.douyin.com/video/1234567890123456');
    await page.locator('#linkForm button[type=submit]').click();
    await page.locator('#viewQueuedLink').waitFor({state: 'visible'});
    assert.match(await page.locator('#linkState').innerText(), /配对浏览器连接后自动继续/);
    assert.equal(await page.locator('#linkUrl').inputValue(), '');
    await page.locator('#viewQueuedLink').click();
    assert.match(await page.locator('#inspector .task-next-action').innerText(), /打开已配对的浏览器/);
    assert.deepEqual(await page.evaluate(() => [...AppState.selected]), [taskId]);
    assert.equal(await page.getByText('前往视频页面', {exact:true}).count(), 0);
    await page.locator('#inspector .task-primary-actions').getByRole('button', {name:'取消', exact:true}).click();
    assert.deepEqual(await page.evaluate(() => window.cancellations), [[taskId]]);
    assert.equal(await page.evaluate(() => window.submissions.length), 1);
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('quick add reports the local service wait on the first submission', async () => {
  const page = await open('service');
  try {
    await page.evaluate(() => { switchView('workbench'); Workbench.openQuickAdd('links'); });
    await page.locator('#quickLinkUrl').fill('https://www.bilibili.com/video/BV1offline');
    await page.locator('#quickAddSubmit').click();
    await page.locator('#quickLinkUrl').waitFor({state:'detached'});
    assert.match(await page.locator('#toast').textContent(), /本地服务恢复后自动继续/);
    assert.equal(await page.evaluate(() => window.submissions.length), 1);
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('a new link clears the last receipt and only Douyin shows its hint', async () => {
  const page = await open('extension');
  try {
    await page.evaluate(() => switchView('links'));
    const url = page.locator('#linkUrl');
    await url.fill('https://www.douyin.com/video/1234567890123456');
    assert.ok(await page.locator('#douyinHint').isVisible());
    await page.click('#linkForm summary');
    await page.fill('#linkTitle', '合成标题');
    await page.click('#linkForm summary');
    assert.equal(await page.locator('#linkTitlePreview').innerText(), '合成标题');
    await url.press('Control+Enter');
    await page.waitForSelector('#viewQueuedLink');
    await url.fill('https://www.bilibili.com/video/BV1test');
    assert.ok(await page.locator('#viewQueuedLink').isHidden());
    assert.ok(await page.locator('#douyinHint').isHidden());
    assert.equal(await page.locator('#linkState').textContent(), '');
    assert.equal(await page.evaluate(() => submissions.length), 1);
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

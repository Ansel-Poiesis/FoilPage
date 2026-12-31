// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
import assert from 'node:assert/strict';
import {after, before, test} from 'node:test';
import {fileURLToPath} from 'node:url';
import {chromium} from 'playwright';

let browser;
before(async () => { browser = await chromium.launch(); });
after(async () => { await browser?.close(); });

const url = 'https://www.youtube.com/watch?v=fixture1234';
const host = '.shengjian-yt-host';
const dock = '.ytp-chrome-controls > ' + host + '.fp-compact';
const row = '#player-container-outer + ' + host + ':not(.fp-compact)';
const path = file => fileURLToPath(new URL('../browser-extension/' + file, import.meta.url));

async function open(t) {
  const page = await browser.newPage({viewport:{width:1040,height:480}, reducedMotion:'reduce'});
  const errors = [];
  page.on('pageerror', err => errors.push(err.message));
  t.after(async () => { await page.close(); assert.deepEqual(errors, []); });
  page.setDefaultTimeout(4000);
  await page.route('**/*', r => r.request().url() === url ? r.fulfill({contentType:'text/html', body:`
    <!doctype html><meta charset="utf-8"><style>
    body{margin:18px;background:#141618;color:white;font:14px system-ui}
    #player-container-outer{width:440px;height:248px;background:#293a43;display:flex;flex-direction:column;justify-content:flex-end}
    #progress{height:4px;background:linear-gradient(to right,#ff324a 40%,#ccd3dd50 40%)}
    .ytp-chrome-controls{display:flex;align-items:center;height:46px;background:#101317;position:relative}
    .ytp-left-controls{flex:1;display:flex}
    #time,.ytp-right-controls{width:156px;text-align:center;line-height:32px}
    </style>
    <div id="player-container-outer">
      <div id="progress"></div>
      <div class="ytp-chrome-controls">
        <div class="ytp-left-controls"><div id="time">▶　音量　0:24 / 03:30</div></div>
        <div class="ytp-right-controls">字幕　设置　剧场　全屏</div>
      </div>
    </div>`}) : r.abort());
  await page.goto(url);
  await page.evaluate(() => {
    window.submissions = [];
    window.chrome = {runtime:{
      onMessage:{addListener(fn){window.notify = message => fn({type:'shengjian-toast', message});}},
      sendMessage(message, callback) {
        if (message.type === 'shengjian-page-submit') window.submissions.push(message);
        if (message.type === 'shengjian-library-status') return Promise.resolve({ok:true,saved:true});
        callback?.({ok:true});
      },
    }};
  });
  for (const file of ['brand.css','content-youtube.css','page-actions.css']) await page.addStyleTag({path:path(file)});
  for (const file of ['ui-contract.js','page-actions.js','content-youtube.js']) await page.addScriptTag({path:path(file)});
  return page;
}

test('a narrow YouTube player uses the gap, releases it for native buttons and keeps one submission', async t => {
  const page = await open(t);
  await page.locator(dock).waitFor();
  const buttons = page.locator(host + ' button[data-foilpage]');
  const first = buttons.first();
  const box = await first.boundingBox();
  const second = await buttons.last().boundingBox();
  const left = await page.locator('#time').boundingBox();
  const right = await page.locator('.ytp-right-controls').boundingBox();
  const progress = await page.locator('#progress').boundingBox();
  assert.equal(box.width, 28);
  assert.ok(box.x >= left.x + left.width + 8 && second.x + second.width <= right.x - 8);
  assert.ok(box.y >= progress.y + progress.height && second.x >= box.x + box.width + 4);
  assert.match(await first.getAttribute('aria-label'), /下载/);
  await first.click();
  assert.equal(await page.evaluate(() => submissions.length), 1);
  await page.evaluate(() => notify('正在下载 42%'));
  assert.equal(await first.getAttribute('aria-description'), '正在下载 42%');
  await page.locator('.shengjian-yt-feedback .foilpage-library').waitFor();
  await page.evaluate(() => {document.querySelector('#time').style.width = '220px';});
  await page.locator(row).waitFor();
  assert.equal(await first.getAttribute('aria-description'), '正在下载 42%');
  assert.ok(await first.evaluate(n => n === document.activeElement));
  await page.evaluate(() => {document.querySelector('#time').style.width = '';});
  await page.locator(dock).waitFor();
  assert.deepEqual(await first.boundingBox(),box);
  await page.evaluate(() => {document.querySelector('#player-container-outer').style.width = '900px';});
  await page.locator(row).waitFor();
  assert.equal(await buttons.count(),2);
  assert.equal(await page.locator('.shengjian-yt-feedback').count(),0);
});

test('YouTube feedback stays outside the player and navigation cleans the dock and receipt', async t => {
  const page = await open(t);
  await page.locator(dock).waitFor();
  await page.evaluate(() => notify('无法连接 FoilPage，请检查桌面端'));
  const pill = page.locator('.shengjian-yt-feedback .shengjian-yt-pill');
  await pill.waitFor();
  const player = await page.locator('#player-container-outer').boundingBox();
  assert.ok((await pill.boundingBox()).y >= player.y + player.height);
  await page.evaluate(() => {
    history.pushState({}, '', '/feed/subscriptions');
    window.dispatchEvent(new Event('yt-navigate-finish'));
  });
  await page.locator(host).waitFor({state:'detached'});
  assert.equal(await page.locator('.shengjian-yt-feedback, .shengjian-yt-pill').count(),0);
});

test('rapid re-entrant clicks on YouTube submit only once while preflight is in flight', async t => {
  const page = await open(t);
  await page.locator(dock).waitFor();
  await page.evaluate(() => {
    window.checks = [];
    window.pending = [];
    const orig = window.chrome.runtime.sendMessage;
    window.chrome.runtime.sendMessage = (message, callback) => {
      if (message.type === 'shengjian-check-existing') {
        window.checks.push(message);
        window.pending.push(() => callback?.({ ok: true, active: false, done: false }));
        return;
      }
      return orig(message, callback);
    };
  });
  await page.locator('[data-foilpage=download]').click();
  await page.evaluate(() => {
    const btn = document.querySelector('[data-foilpage=download]');
    btn.removeAttribute('aria-disabled');
    btn.click();
  });
  await page.evaluate(() => { while (window.pending.length) window.pending.shift()(); });
  assert.equal(await page.evaluate(() => window.checks.length), 1);
  assert.equal(await page.evaluate(() => window.submissions.length), 1);
});

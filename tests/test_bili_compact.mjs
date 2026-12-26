// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
import assert from 'node:assert/strict';
import {after, before, test} from 'node:test';
import {fileURLToPath} from 'node:url';
import {chromium} from 'playwright';

let browser;
before(async () => { browser = await chromium.launch(); });
after(async () => { await browser?.close(); });

const target = 'https://www.bilibili.com/video/BV1234567890?p=2';
const host = '.shengjian-bili-host';
const compact = host + '.in-controls.fp-compact';
const wide = host + '.in-controls:not(.fp-compact)';
const fallback = host + '.above-player';
const path = file => fileURLToPath(new URL('../browser-extension/' + file, import.meta.url));

async function open(t, width) {
  const page = await browser.newPage({viewport:{width,height:390}, reducedMotion:'reduce'});
  const errors = [];
  page.on('pageerror', err => errors.push(err.message));
  t.after(async () => { await page.close(); assert.deepEqual(errors, []); });
  page.setDefaultTimeout(4000);
  await page.route('**/*', r => r.request().url() === target ? r.fulfill({contentType:'text/html', body:
    '<!doctype html><meta charset="utf-8"><style>' +
    'body{margin:0;font:14px system-ui;background:#fafafa}#bilibili-player{height:245px;position:relative;background:#263341}' +
    '.bpx-player-control-bottom{position:absolute;bottom:0;left:0;right:0;display:flex;justify-content:space-between;align-items:center;height:38px;background:#131923;color:white}' +
    '#left{width:118px}#right{width:146px}#left,#right{text-align:center;line-height:32px}' +
    'input{position:absolute;left:132px;width:0;padding:0;border:none;box-sizing:border-box;height:28px}' +
    '</style><div id="playerWrap"><div id="bilibili-player"><div class="bpx-player-control-bottom">' +
    '<div id="left" class="bpx-player-control-bottom-left">▶　00:35 / 04:30</div>' +
    '<input placeholder="发一条弹幕">' +
    '<div id="right" class="bpx-player-control-bottom-right">高清　倍速　全屏</div>' +
    '</div></div></div>'}) : r.abort());
  await page.goto(target);
  await page.evaluate(() => {
    window.submissions = [];
    window.chrome = {runtime:{
      onMessage: {addListener(fn) { window.notify = message => fn({type:'shengjian-toast', message}); }},
      sendMessage(message, callback) {
        if (message.type === 'shengjian-page-submit') window.submissions.push(message);
        if (message.type === 'shengjian-library-status') return Promise.resolve({ok:true});
        callback?.({ok:true});
      },
    }};
  });
  for (const file of ['brand.css','content-bili.css','page-actions.css']) await page.addStyleTag({path:path(file)});
  for (const file of ['ui-contract.js','page-actions.js','content-bili.js']) await page.addScriptTag({path:path(file)});
  return page;
}

async function checkSlot(page, selector, expectedWidth) {
  await page.locator(selector).waitFor();
  const buttons = page.locator(host + ' button[data-foilpage]');
  assert.equal(await buttons.count(), 2);
  const [first, second] = await buttons.evaluateAll(nodes => nodes.map(n => n.getBoundingClientRect().toJSON()));
  assert.equal(first.width, expectedWidth);
  assert.equal(second.width, expectedWidth);
  assert.equal(second.left - first.right, 4);
  const obstacles = await page.locator('#left, #right, input').evaluateAll(nodes => nodes.map(n => n.getBoundingClientRect().toJSON()));
  assert.equal(obstacles[0].width, 118);
  assert.equal(obstacles[2].width, 146);
  for (const rect of obstacles) {
    if (rect.width) assert.ok(rect.right + 8 <= first.left || rect.left - 8 >= second.right);
  }
}

test('Bilibili switches form only at real button and safety-margin boundaries', async t => {
  const page = await open(t, 404);
  await checkSlot(page, wide, 60);
  const button = await page.locator('[data-foilpage=download]').elementHandle();
  await button.focus();
  await page.setViewportSize({width:340,height:390});
  await checkSlot(page, compact, 28);
  assert.ok(await button.evaluate(b => document.activeElement === b));
  await page.setViewportSize({width:339,height:390});
  await page.locator(fallback).waitFor();
  assert.equal(await page.locator(host).count(), 1);
  await page.setViewportSize({width:403,height:390});
  await checkSlot(page, compact, 28);
  await page.setViewportSize({width:404,height:390});
  await checkSlot(page, wide, 60);
  assert.ok(await button.evaluate(b => b.isConnected && b.lastElementChild.offsetWidth > 1));
});

test('Bilibili uses the best gap around live danmaku and recovers at fixed viewport width', async t => {
  const page = await open(t, 580);
  const moveInput = (left,width) => page.locator('input').evaluate((n, pair) => {
    n.style.left = pair[0] + 'px'; n.style.width = pair[1] + 'px';
  }, [left,width]);
  await moveInput(132,218);
  await checkSlot(page, compact, 28);
  await moveInput(132,235);
  await page.locator(fallback).waitFor();
  await moveInput(268,80);
  await checkSlot(page, wide, 60);
  await moveInput(132,218);
  await checkSlot(page, compact, 28);
  await page.locator('.bpx-player-control-bottom').evaluate(el => { el.style.visibility = 'hidden'; });
  await page.evaluate(() => window.__shengjianBiliInternals.ensureControls());
  assert.equal(await page.locator(compact).count(), 1);
});

test('compact Bilibili actions keep accessible names, one-click submission and visible receipts', async t => {
  const page = await open(t, 360);
  await checkSlot(page, compact, 28);
  for (const [name,transcribe] of [['用 FoilPage 下载当前视频',false],['用 FoilPage 下载并转写当前视频',true]]) {
    const button = page.getByRole('button',{name,exact:true});
    await button.hover();
    assert.equal(await button.getAttribute('title'), name);
    assert.equal(await button.locator('span:last-child').evaluate(el => el.offsetWidth),1);
    await button.click();
    assert.equal(await button.getAttribute('aria-description'), transcribe ? '已提交转写' : '已提交下载');
    assert.ok(await button.locator('span:first-child').evaluate(el =>
      el.offsetWidth > 0 && getComputedStyle(el, '::before').opacity === '1'));
  }
  assert.deepEqual(await page.evaluate(() => submissions.map(m => [m.url,m.transcribe])), [[target,false],[target,true]]);
  await page.evaluate(() => notify('正在下载 42%'));
  const download = page.locator('[data-foilpage=download]');
  assert.equal(await download.getAttribute('title'),'正在下载 42%');
  assert.equal(await download.evaluate(el => getComputedStyle(el,'::after').height), '2px');
  await page.evaluate(() => notify('下载成功'));
  assert.equal(await download.evaluate(el => getComputedStyle(el,'::after').borderBottomWidth), '2px');
  await checkSlot(page, compact, 28);
  await page.setViewportSize({width:520,height:390});
  await checkSlot(page, wide, 60);
  assert.equal(await download.innerText(), '下载成功');
});

test('rapid re-entrant clicks on Bilibili submit only once while preflight is in flight', async t => {
  const page = await open(t, 440);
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

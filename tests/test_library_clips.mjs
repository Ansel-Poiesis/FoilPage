// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
import assert from 'node:assert/strict';
import {before, after, test} from 'node:test';
import {chromium} from 'playwright';
import path from 'node:path';
import {pathToFileURL} from 'node:url';
import installMock from './ui_fixture.cjs';

let browser;
before(async () => { browser = await chromium.launch(); });
after(async () => { await browser?.close(); });

async function library(t, {width=1272, lang='zh-CN'}={}) {
  const page = await browser.newPage({viewport:{width, height:width > 1000 ? 774 : 500}});
  t.after(() => page.close());
  page.setDefaultTimeout(4000);
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  t.after(() => assert.deepEqual(errors, []));
  await page.addInitScript(installMock, {settings:{ui_language:lang}});
  await page.addInitScript(() => {
    const docs = ['一段旅程','一张车票'].map((title, i) => ({
      task_id:String(i), title, tags:[], status:'done', has_final:true, has_raw:true, has_distill:true,
    }));
    __MOCK__.get_documents = () => docs;
    __MOCK__.get_tag_index = () => [];
    window.requests = [];
    __MOCK__.get_reader = (id, tab, full, version) => {
      requests.push({id,tab,full,version});
      return {ok:true, tab, revision:'rev-' + id, text:tab === 'distill'
        ? '记下车窗外的风景。' : id === '0' ? '列车驶出隧道，山脚下刚好露出一排低矮的屋顶。\n\n这一站没有人下车。'
          : '书页里夹着旧车票。\n\n车票上的字快要消失了。',
        distill_run_id:version || 'new', distill_versions:[{run_id:'new'}, {run_id:'old'}]};
    };
    Object.defineProperty(navigator,'clipboard',{value:{writeText:async text => {window.copied = text;}}});
  });
  await page.goto(pathToFileURL(path.resolve(import.meta.dirname,'../app/webview_ui/index.html')).href);
  await page.waitForFunction(() => window.__appReady);
  await page.click('[data-page=library]');
  await page.waitForSelector('#readerBody > p', {state:'attached'});
  if (!await page.locator('#readerBody').isVisible()) await page.locator('.doc-open').first().click();
  await page.waitForSelector('#readerBody > p');
  return page;
}
const action = (p,id) => p.locator('[data-clip-action="' + id + '"]').first();
async function drag(p, paragraph=0) {
  const block = p.locator('#readerBody > p').nth(paragraph);
  await block.scrollIntoViewIfNeeded();
  const box = await block.boundingBox();
  await p.mouse.move(box.x + 2, box.y + 16);
  await p.mouse.down();
  await p.mouse.move(box.x + 111, box.y + 16, {steps:5});
  assert.equal(await p.locator('#libClipActions').count(), 0);
  await p.mouse.up();
  await p.waitForSelector('#libClipActions');
  return p.evaluate(() => getSelection().toString());
}

test('selection actions preserve ordinary copy and the reader menu and open selection-only AI', async t => {
  const p = await library(t);
  assert(await p.locator('#libClipsBtn').isHidden());
  const text = await drag(p);
  await action(p,'copy').click();
  assert.equal(await p.evaluate(() => window.copied), text);
  assert.equal(await p.evaluate(() => getSelection().toString()), text);
  await action(p,'cite').click();
  assert.equal(await p.evaluate(() => window.copied), text + '\n— 《一段旅程》  整理稿');
  await p.locator('#readerBody > p').first().click({button:'right',position:{x:32,y:13}});
  assert(await p.locator('#libClipActions').isHidden());
  assert(await p.locator('[data-act=copy-selection]').isVisible());
  await p.keyboard.press('Escape');
  const selected = await drag(p,1);
  await action(p,'distill').click();
  assert.match(await p.locator('.modal').innerText(), /仅提炼选中文字/);
  await p.evaluate(() => {
    __MOCK__.distill_text = (...args) => { window.__sent = args; return {ok:true}; };
  });
  await p.click('#distillStart');
  await p.waitForSelector('.modal', {state:'hidden'});
  const sent = await p.evaluate(() => window.__sent);
  assert.equal(sent.length, 6);
  assert.equal(sent[5], selected.trim());
  await p.click('#editReaderBtn');
  assert(await p.locator('#libClipActions').isHidden());
});

test('session clips keep sources across documents and page changes, jump to the passage, and remove cleanly', async t => {
  const p = await library(t);
  const first = await drag(p,1);
  await action(p,'add').click();
  assert.equal(await p.locator('#libClipsBtn b').textContent(), '1');
  await p.locator('.doc-open').nth(1).click();
  await p.waitForSelector('#readerBody > p:has-text("书页")');
  const second = await drag(p);
  await action(p,'add').click();
  await p.click('[data-page=workbench]');
  await p.click('[data-page=library]');
  await p.waitForSelector('#readerBody > p');
  await p.click('#libClipsBtn');
  assert(await p.locator('.lib-clip-list').evaluate(list => {
    const button = list.querySelector('[data-clip-action=jump]');
    const title = button.textContent;
    button.textContent = title.repeat(15);
    const fits = list.scrollWidth <= list.clientWidth;
    button.textContent = title;
    return fits;
  }));
  await action(p,'all').click();
  assert.equal(await p.evaluate(() => window.copied),
    first + '\n— 《一段旅程》  整理稿\n\n' + second + '\n— 《一张车票》  整理稿');
  await action(p,'jump').click();
  assert.equal(await p.locator('.lib-clip-target').textContent(), '这一站没有人下车。');
  await p.click('#libClipsBtn');
  await action(p,'remove').click();
  await p.keyboard.press('Escape');
  assert(await p.locator('#libClipsBtn:focus').count());
  await p.click('#libClipsBtn');
  await action(p,'remove').click();
  assert(await p.locator('#libClipsBtn').isHidden());
  assert(await p.locator('#libClipsPanel').isHidden());
});

test('compact bilingual tray anchors a historical distillation to its version', async t => {
  const p = await library(t, {width:560,lang:'en'});
  await p.click('#readerTabs [data-version=distill]');
  await p.locator('#distillVersionSelect').selectOption('old');
  await p.waitForFunction(() => window.requests.at(-1).version === 'old');
  await drag(p);
  const box = await p.locator('#libClipActions').boundingBox();
  assert(box.x >= 0 && box.x + box.width <= 560);
  assert.equal(await action(p,'add').innerText(), 'Save clip');
  await action(p,'add').click();
  await p.click('#readerTabs [data-version=final]');
  await p.click('#libClipsBtn');
  assert.match(await action(p,'jump').innerText(), /Distilled draft v1/);
  await action(p,'jump').click();
  await p.waitForSelector('.lib-clip-target');
  assert.equal(await p.evaluate(() => requests.at(-1).version), 'old');
});

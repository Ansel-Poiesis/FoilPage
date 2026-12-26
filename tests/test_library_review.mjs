// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
import {after, before, test} from 'node:test';
import assert from 'node:assert/strict';
import {chromium} from 'playwright';
import installMock from './ui_fixture.cjs';

let browser;
before(async () => { browser = await chromium.launch(); });
after(async () => { await browser?.close(); });

async function open(width = 1272, language = 'zh-CN') {
  const p = await browser.newPage({viewport:{width, height:width < 800 ? 500 : 774}});
  p.setDefaultTimeout(4200);
  p.errors = [];
  p.on('pageerror', e => p.errors.push(e.message));
  await p.addInitScript(installMock, {nativeChrome:true, settings:{ui_language:language}});
  await p.addInitScript(() => {
    window.records = [
      {title:'河对岸的末班船', text:'两岸最后一趟轮渡开在傍晚六点。冬天会提前到五点开船。', issues:[
        {quote:'五点', replacement:'五点半', issue:'时间相差了半个小时。', timestamp:'01:10'},
        {quote:'两岸', suggestion:'<img src=x onerror=alert(1)>'},
      ]},
      {title:'采访里的一段沉默', text:'她说：「我愿意再搬一次家。」她愿意留在家乡。', issues:[
        {quote:'愿意', replacement:'不愿意', issue:'请核对否定词。'},
      ]},
      {title:'<img src=x> 小站', text:'月台上看不见一个人。', readonly:true, issues:[]},
    ];
    window.writes = [];
    window.clips = [];
    __MOCK__.get_documents = () => records.map((r,i) => ({title:r.title, task_id:String(i),
      status:'done', has_final:true, has_raw:true, tags:[], verify_status:'done', verify_verdict:'warning'}));
    __MOCK__.get_reader = (id, tab) => ({
      ok:true, task_id:id, tab, title:records[id].title, text:records[id].text,
      revision:records[id].readonly ? null : 'rev'+(records[id].rev || 0),
      verify_status:'done', verify_verdict:'warning', verify_issues:records[id].issues,
      replay:{code:'source_only', duration:240},
    });
    __MOCK__.update_reader_text = (id, tab, text, revision) => {
      const rec = records[id];
      writes.push([id,tab,text,revision]);
      if (revision !== 'rev'+(rec.rev || 0)) return {ok:false, code:'revision_conflict'};
      rec.text = text; rec.rev = (rec.rev || 0) + 1;
      return {ok:true, revision:'rev'+rec.rev};
    };
    __MOCK__.get_transcript_clip = (...args) => {
      clips.push(args); return {ok:false,code:'missing_source'};
    };
  });
  await p.goto(new URL('../app/webview_ui/index.html', import.meta.url).href);
  await p.click('[data-page=library]');
  await p.click('#libReorgAlertsBtn');
  await p.waitForSelector('#libReviewBody mark');
  return p;
}

test('review edits one exact match, plays the issue timestamp, and undoes with the saved revision', async () => {
  const p = await open();
  try {
    assert.equal(await p.innerText('#libReviewCount'), '3');
    assert.equal(await p.locator('.lib-review img').count(), 0);
    assert.equal(await p.innerText('#libReviewBody mark'), '五点');
    assert.equal(await p.innerText('.review-suggestion'), '五点半');
    await p.click('.review-play');
    await p.waitForSelector('#transcriptReplay[data-state=error]');
    assert.deepEqual(await p.evaluate(() => clips), [['0',68,76]]);
    await p.click('#libReviewApply');
    await p.waitForFunction(() => document.querySelector('.review-suggestion')?.textContent.startsWith('<img'));
    assert.equal(await p.locator('.lib-review img').count(), 0);
    const written = await p.evaluate(() => writes[0]);
    assert.deepEqual(written, ['0','final','两岸最后一趟轮渡开在傍晚六点。冬天会提前到五点半开船。','rev0']);
    assert.equal(await p.innerText('#libReviewCount'), '3');
    await p.click('#libReviewUndo');
    await p.waitForSelector('.review-play');
    assert.equal(await p.evaluate(() => writes[1][3]), 'rev1');
    assert.match(await p.evaluate(() => records[0].text), /提前到五点开船/);
    await p.click('#libReviewKeep');
    await p.click('#libReviewKeep');
    assert.equal(await p.innerText('#libReviewCount'), '2');
    await p.keyboard.press('Control+z');
    await p.waitForFunction(() => document.querySelector('#libReviewCount').innerText === '3');
    await p.keyboard.press('Escape');
    assert.equal(await p.locator('.lib-review').count(), 0);
    assert.equal(await p.innerText('#libReorgAlertsBtn b'), '3');
    assert.equal(await p.evaluate(() => writes.length), 2);
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

test('ambiguous quotes require manual edits and conflicting drafts survive navigation and reload requests', async () => {
  const p = await open();
  try {
    await p.locator('.review-doc').nth(1).click();
    assert.equal(await p.locator('#libReviewBody mark').count(), 0);
    await p.click('#libReviewApply');
    const field = p.locator('.review-editor');
    await field.fill('核对后的新文字');
    await p.evaluate(() => { records[1].rev = 3; });
    await p.click('#libReviewApply');
    await p.waitForSelector('#libReviewFeedback.is-error');
    assert.equal(await field.inputValue(), '核对后的新文字');
    await p.click('[data-page=workbench]');
    await p.click('#dlgCancel');
    assert.equal(await field.inputValue(), '核对后的新文字');
    await p.click('#libReviewFeedback button');
    await p.click('#discardChanges');
    await p.click('#libReviewApply');
    await field.fill('核对后的新文字');
    await p.click('#libReviewApply');
    await p.waitForFunction(() => records[1].text === '核对后的新文字');
    assert.equal(await p.evaluate(() => writes[1][3]), 'rev3');
    await p.evaluate(() => { records[1].rev++; records[1].text = '外部更新'; });
    await p.click('#libReviewUndo');
    await p.waitForSelector('#libReviewFeedback.is-error');
    assert.equal(await p.evaluate(() => records[1].text), '外部更新');
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

test('narrow review supports skip, read-only documents, list selection and return to reading', async () => {
  const p = await open(560, 'en');
  try {
    await p.click('#libReviewSkip');
    await p.click('#libReviewSkip');
    await p.waitForFunction(() => document.querySelector('.review-title').textContent.includes('采访'));
    await p.click('#libReviewShowList');
    await p.locator('.review-doc').last().click();
    await p.waitForSelector('.review-hint');
    assert(await p.locator('#libReviewApply').isHidden());
    assert(await p.locator('#libReviewKeep').isVisible());
    assert(await p.evaluate(() => [...document.querySelectorAll('.review-heading,.review-window-actions,.topbar')].every(e =>
      e.scrollWidth <= e.clientWidth+2 && e.getBoundingClientRect().right <= innerWidth)));
    await p.click('#libReviewExit');
    assert(await p.locator('#libReorgAlertsBtn').isVisible());
    assert.equal(await p.evaluate(() => writes.length), 0);
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

test('review leaves notes untouched, ignores quotes found only in notes and never replaces a newer selection', async () => {
  const p = await open();
  try {
    await p.evaluate(() => {
      records[0].text += '\n\n## 存疑\n五点';
      const read = __MOCK__.get_reader;
      __MOCK__.get_reader = (id, tab) => {
        if (id === '1') return new Promise(resolve => {
          window.releaseSlow = () => resolve(read(id, tab));
        });
        if (id === '0' && tab === 'raw') return {...read(id, tab), text:'在冬季五点半开船。'};
        return read(id, tab);
      };
    });
    await p.locator('.review-doc').nth(1).click();
    await p.waitForFunction(() => window.releaseSlow);
    await p.locator('.review-doc').first().click();
    await p.evaluate(() => releaseSlow());
    await p.waitForSelector('#libReviewBody mark');
    assert.equal(await p.innerText('.review-title'), '河对岸的末班船');
    await p.click('.review-original summary');
    assert.equal(await p.innerText('.review-original mark'), '五点半');
    await p.click('#libReviewApply');
    await p.waitForFunction(() => writes.length === 1);
    assert.match(await p.evaluate(() => writes[0][2]), /五点半开船。\n\n## 存疑\n五点$/);
    await p.click('#libReviewExit');
    await p.click('#libReorgAlertsBtn');
    await p.waitForSelector('#libReviewBody mark');
    assert.equal(await p.innerText('#libReviewApply'), '手动修改');
    await p.evaluate(() => { records[0].text = '冬季下午出船。\n\n## 存疑\n五点'; });
    await p.click('#libReviewExit');
    await p.click('#libReorgAlertsBtn');
    await p.waitForSelector('.review-hint');
    assert.equal(await p.innerText('#libReviewApply'), '手动修改');
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

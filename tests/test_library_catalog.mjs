// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
import assert from 'node:assert/strict';
import {after, before, test} from 'node:test';
import {chromium} from 'playwright';
import installMock from './ui_fixture.cjs';

let browser;
before(async () => { browser = await chromium.launch(); });
after(async () => { await browser?.close(); });

async function enterLibrary(page) {
  await page.goto(new URL('../app/webview_ui/index.html', import.meta.url).href);
  await page.waitForFunction(() => window.__appReady);
  await page.click('[data-page=library]');
  await page.waitForSelector('#readerBody p');
}

async function open(t) {
  const page = await browser.newPage({viewport: {width: 1272, height: 774}});
  page.setDefaultTimeout(4000);
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  t.after(async () => {
    await page.close();
    assert.deepEqual(errors, []);
  });
  await page.addInitScript(installMock, {nativeChrome: true});
  await page.addInitScript(() => {
    const docs = [
      {task_id:'a', title:'河畔', updated_at:'2004-11-20 14:30:00', tags:['城市','散步','河流','秋天']},
      {task_id:'b', title:'河畔', updated_at:'2004-11-20 12:15:00', tags:['风景','写生','水彩'], open_count:6},
      {task_id:'c', title:'旧车站', updated_at:'2003-11-20 11:00:00', tags:['城市','交通','水彩'],
        verify_status:'done', verify_verdict:'warning', verify_issue_count:2},
    ].map(doc => ({status:'done', has_final:true, has_raw:true, ...doc}));
    __MOCK__.get_documents = () => structuredClone(docs);
    __MOCK__.get_tag_index = () => [...new Set(docs.flatMap(d => d.tags))].map(tag => ({
      tag, count:docs.filter(d => d.tags.includes(tag)).length,
    }));
    __MOCK__.get_reader = (id, tab) => ({
      ok:true, tab, text:('沿着河岸向前走。' + id + '\n\n').repeat(80), revision:'rev-' + id,
    });
    __MOCK__.record_document_open = id => {
      const doc = docs.find(d => d.task_id === id);
      doc.open_count = (doc.open_count || 0) + 1;
      return {ok:true, task_id:id, open_count:doc.open_count};
    };
  });
  await enterLibrary(page);
  return page;
}

const row = (page, id) => page.locator('#docList .doc[data-doc-id="' + id + '"]');
const view = (page, mode) => page.locator('#libCatalogView [data-view="' + mode + '"]');

async function expandFilters(page) {
  if (!await page.locator('#libCatalogView').isVisible()) await page.click('#libFilterToggle');
}

test('date view groups identical calendar days once and keeps the active document details separate from its menu', async t => {
  const page = await open(t);
  const list = page.locator('#docList');
  const info = page.locator('#libDocInfo');
  assert.equal(await list.getAttribute('data-view'), 'date');
  assert.equal(await list.locator('.doc').count(), 3);
  const headings = await list.locator(':scope > .doc-day:visible').allTextContents();
  assert.equal(headings.length, 2);
  assert.equal(await list.locator('.doc-tag:visible').count(), 0);
  assert.match(headings[0], /2004/);
  assert.match(headings[1], /2003/);
  assert.match(await info.innerText(), /秋天/);
  assert.match(await info.innerText(), /14:30/);

  await row(page, 'b').locator('.doc-open').click();
  await page.waitForFunction(() => document.querySelector('#readerBody p')?.textContent.includes('b'));
  assert.match(await info.innerText(), /水彩/);
  assert.match(await info.innerText(), /12:15/);
  assert.match(await info.innerText(), /7\s*次/);
  assert.doesNotMatch(await info.innerText(), /秋天/);

  await row(page, 'a').hover();
  assert.equal(await page.locator('.doc-menu-trigger,#readerMenuBtn').count(), 0);
  await row(page, 'a').locator('.doc-open').click({button:'right'});
  await page.waitForSelector('.doc-context-menu');
  await page.keyboard.press('Escape');
  assert.equal(await page.evaluate(() => Library.currentTaskId()), 'b');
  assert.match(await info.innerText(), /12:15/);
  await expandFilters(page);
  await page.selectOption('#libSort', 'oldest');
  assert.deepEqual(await list.locator('.doc-day:visible').allTextContents(), headings.toReversed());
  await info.locator('button[data-tag="水彩"]').click();
  await row(page, 'a').waitFor({state:'detached'});
  assert.equal(await page.inputValue('#libTagFilter'), '水彩');
  assert.equal(await page.evaluate(() => Library.currentTaskId()), 'b');
});

test('catalog choice survives reload and switching keeps the current document and reader scroll', async t => {
  const page = await open(t);
  await row(page, 'b').locator('.doc-open').click();
  await page.waitForFunction(() => document.querySelector('#readerBody p')?.textContent.includes('b'));
  await expandFilters(page);
  assert.equal(await view(page, 'date').getAttribute('aria-pressed'), 'true');
  const body = page.locator('#readerBody');
  const scroll = await body.evaluate(node => { node.scrollTop = 200; return node.scrollTop; });
  assert(scroll > 0);
  await view(page, 'topic').click();
  assert.equal(await view(page, 'topic').getAttribute('aria-pressed'), 'true');
  assert.equal(await page.locator('#docList').getAttribute('data-view'), 'topic');
  assert.equal(await page.locator('#docList .doc-day:visible').count(), 0);
  assert(await page.locator('#libDocInfo').isHidden());
  assert.equal(await page.evaluate(() => Library.currentTaskId()), 'b');
  assert.equal(await body.evaluate(node => node.scrollTop), scroll);

  await enterLibrary(page);
  assert.equal(await page.locator('#docList').getAttribute('data-view'), 'topic');
  await expandFilters(page);
  await view(page, 'date').click();
  await enterLibrary(page);
  assert.equal(await page.locator('#docList').getAttribute('data-view'), 'date');
});

test('topic view prioritises the filtered tag, keeps warnings and returns from batch selection', async t => {
  const page = await open(t);
  await expandFilters(page);
  await view(page, 'topic').click();
  assert.equal(await row(page, 'a').locator('.doc-tag:visible').count(), 2);
  assert.match(await row(page, 'a').locator('.doc-title').getAttribute('title'), /秋天/);
  await expandFilters(page);
  await page.selectOption('#libTagFilter', '水彩');
  await row(page, 'a').waitFor({state:'detached'});
  for (const id of ['b', 'c']) {
    const tags = row(page, id).locator('.doc-tag:visible');
    assert.equal(await tags.first().innerText(), '水彩');
    assert(await tags.count() <= (id === 'c' ? 1 : 2));
  }
  assert(await row(page, 'c').locator('.doc-verify-flag').isVisible());
  await page.click('#toggleLibSelect');
  assert(await page.locator('#libCatalogView').isHidden());
  await row(page, 'c').locator('.doc-check-input').click();
  assert(await row(page, 'c').locator('.doc-check-input').isChecked());
  await page.click('#toggleLibSelect');
  assert.equal(await page.locator('#docList').getAttribute('data-view'), 'topic');
  assert.equal(await page.locator('#docList .doc').count(), 2);
  await expandFilters(page);
  await view(page, 'date').click();
  assert.equal(await page.locator('#docList > .doc-day:visible + .doc[data-doc-id="b"]').count(), 1);
});

test('title wrapping is a persistent reader preference and never edits the document', async t => {
  const page = await open(t);
  const title = '长标题 ' + 'A'.repeat(95) + ' 中文与标点。';
  await page.evaluate(async title => {
    const get = __MOCK__.get_documents;
    __MOCK__.get_documents = () => get().map(d => ({...d,title}));
    await Library.refreshLight();
  }, title);
  const heading = page.locator('.reader-doc-title');
  const body = page.locator('#readerBody');
  assert.equal(await heading.textContent(), title);
  const checkLayout = async wrapped => {
    const result = await heading.evaluate(el => ({
      lines:Math.round(el.clientHeight / parseFloat(getComputedStyle(el).lineHeight)),
      overflow:el.scrollWidth > el.clientWidth + 1,
    }));
    assert.equal(result.lines > 1, wrapped);
    assert.equal(result.overflow, !wrapped);
    assert.equal(await body.evaluate(el => el.scrollWidth > el.clientWidth + 1), false);
  };
  await checkLayout(true);
  await heading.click({button:'right'});
  await page.locator('[data-act=wrap]').press('ArrowRight');
  assert.equal(await page.locator('[data-act=wrap-balance]').getAttribute('aria-checked'), 'true');
  await page.click('[data-act=wrap-nowrap]');
  await checkLayout(false);
  assert.equal(await heading.textContent(), title);
  assert.equal(await heading.getAttribute('title'), title);
  await enterLibrary(page);
  assert.equal(await body.getAttribute('data-title-wrap'), 'nowrap');
  await body.press('Shift+F10');
  await page.click('[data-act=wrap]');
  assert.equal(await page.locator('[data-act=wrap-nowrap]').getAttribute('aria-checked'), 'true');
  await page.click('[data-act=wrap-wrap]');
  assert.equal(await heading.evaluate(el => getComputedStyle(el).textWrapStyle), 'auto');
  assert.equal(await body.getAttribute('data-title-wrap'), 'wrap');
  assert(await body.evaluate(el => el === document.activeElement));
});

test('batch selection keeps its action controls stable and removes deselected items from selected results', async t => {
  const page = await open(t);
  await page.click('#toggleLibSelect');
  await row(page, 'a').locator('input').check();
  const action = await page.locator('#libBatchExportBtn').elementHandle();
  await row(page, 'b').locator('input').check();
  assert.ok(await action.evaluate(button => button.isConnected && button.title.includes('2')));
  assert.equal(await page.getByText('已选 2 篇', {exact:true}).count(), 1);
  assert.equal(await page.locator('.doc-quick-delete,.doc-menu-trigger').count(), 0);
  await page.click('[data-quick-filter=selected]');
  // The selected-only filter removes the checkbox as soon as it is unchecked.
  await row(page, 'b').locator('input').click();
  assert.equal(await row(page, 'b').count(), 0);
  assert.ok(await row(page, 'a').locator('input').isChecked());
  assert.equal(await row(page,'a').locator('input').evaluate(el=>getComputedStyle(el,'::after').content), 'none');
});

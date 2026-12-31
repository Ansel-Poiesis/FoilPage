// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
import test, {before, after} from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import {pathToFileURL} from 'node:url';
import {chromium} from 'playwright';
import installMock from './ui_fixture.cjs';

let browser;
before(async () => { browser = await chromium.launch(); });
after(async () => { await browser?.close(); });

function fresh() {
  const api = window.__MOCK__, before = api.get_bootstrap;
  api.get_bootstrap = () => ({...before(),tasks:[],summary:{total:0,active:0,terminal:0,completed:0,progress:0}});
  api.get_tasks = () => [];
  api.get_documents = () => [];
}
async function start(t, width=1280) {
  const p = await browser.newPage({offline:true,viewport:{width,height:width>900 ? 800 : 670}});
  const errors = [];
  p.on('pageerror', e => errors.push(e.message));
  t.after(async () => {await p.close();assert.deepEqual(errors,[]);});
  p.setDefaultTimeout(7000);
  const options = {wizard:true,installed:false,accountAccess:false,settings:{setup_completed:false,theme:width>900?'paper':'dark'}};
  await p.addInitScript({content:'('+installMock.toString()+')('+JSON.stringify(options)+');('+fresh.toString()+')()'});
  await p.goto(pathToFileURL(path.resolve(import.meta.dirname,'../app/webview_ui/index.html')).href);
  await p.waitForSelector('#page-start.active [data-start=sample]');
  return p;
}
async function shot(p,name) {
  if (process.env.FOILPAGE_V4_SHOTS) await p.screenshot({path:path.join(process.env.FOILPAGE_V4_SHOTS,name+'.png'),animations:'disabled'});
}
for (const width of [1280,560]) test('First run plays local audio and keeps a reversible source in Clips at '+width, async t => {
  const p = await start(t,width);
  await shot(p,'welcome-'+width);
  await p.click('[data-start=sample]');
  await p.waitForFunction(() => document.querySelector('#page-start audio')?.duration > 5);
  await shot(p,'demo-'+width);
  await p.locator('#page-start audio').evaluate(async a => {a.muted=true;await a.play();});
  await p.waitForFunction(() => document.querySelector('#page-start audio').currentTime > 0);
  await p.click('[data-start=clip]');
  await p.waitForFunction(() => document.querySelector('[data-start=clip]').textContent.includes('已加入'));
  await p.click('[data-start=clips]');
  await p.waitForSelector('#page-clips.active [data-clip-action=jump]');
  assert.equal(await p.locator('[data-page=clips][aria-current=page]').count(),1);
  assert.equal(await p.locator('#page-start audio').count(),0);
  await p.click('[data-clip-action=jump]');
  await p.waitForSelector('#page-start.active mark');
  assert.equal(await p.locator('#page-start mark').first().textContent(),'70 多颗');
  await p.click('[data-start=back]');
  await p.click('[data-start=links]');
  await p.waitForSelector('#quickLinkUrl');
  assert.equal(await p.evaluate(() => AppState.settings.setup_completed),true);
});
test('Clips keeps the reading position while search and copy include unrendered rows', async t => {
  const p = await start(t);
  await p.evaluate(() => {
    const clips = Array.from({length:123}, (_,i) => ({
      id:'job:fixture',title:'访谈',text:'片段编号'+(i+1),clipId:i+1,revision:1,
      topic:'',note:'',tab:'raw',translationView:'off'
    }));
    window.__MOCK__.list_library_clips = () => ({ok:true,clips});
    Object.defineProperty(navigator,'clipboard',{value:{writeText:async text => {window.copied = text;}}});
  });
  await p.click('[data-page=clips]');
  const rows = p.locator('#page-clips .lib-clip-list section');
  await rows.first().waitFor();
  assert.equal(await rows.count(),60);
  await p.click('[data-clip-action=all]');
  await p.waitForFunction(() => window.copied?.includes('片段编号123'));
  assert.equal(await p.evaluate(() => window.copied.match(/片段编号/g).length),123);
  await p.click('[data-clip-action=more]');
  assert.equal(await rows.count(),120);
  await rows.nth(88).scrollIntoViewIfNeeded();
  const top = () => p.locator('#page-clips .lib-clip-list').evaluate(el => el.scrollTop);
  const before = await top();
  assert.ok(before > 0);
  await p.click('[data-page=explore]');
  await p.click('[data-page=clips]');
  await rows.nth(88).waitFor();
  assert.equal(await top(),before);
  await p.fill('#page-clips .lib-clip-filters input','片段编号123');
  assert.equal(await rows.count(),1);
  assert.match(await rows.first().textContent(),/片段编号123/);
});
test('Clips and Explore are top-level destinations with independent state',async t => {
  const p = await start(t);
  const q = '#page-explore.active .research-tools input[type=search]';
  await p.click('[data-page=explore]');
  await p.fill(q,'试读');
  await p.click('[data-page=clips]');
  await p.waitForSelector('#page-clips.active #libClipsPanel');
  await p.keyboard.press('Escape');
  assert.equal(await p.locator('[data-page=clips][aria-current=page]').count(),1);
  await p.focus('[data-page=explore]');
  await p.keyboard.press('Enter');
  await p.waitForSelector(q);
  assert.equal(await p.inputValue(q),'试读');
  assert.equal(await p.locator('[data-page=explore][aria-current=page]').count(),1);
  assert.equal(await p.locator('#page-explore [role=dialog],#page-library.active').count(),0);
});
test('Repeated terms after Markdown resolve to the exact occurrence or no highlight',async t => {
  const p = await start(t);
  const result = await p.evaluate(() => {
    const text='**北海**、**南海**、**东海**和**渤海**的首报。临界比例为 75%。复测时临界比例为 86%。';
    const body=document.createElement('div'), bar=document.createElement('div');
    bar.id='readerMatches';
    document.body.append(bar,body);
    body.innerHTML=Markdown.render(text);
    const locate = start => {
      DocumentSearch.locate(body,text,{matches:[{start,end:start+4,tab:'final',snippet:'临界比例',match_start:0,match_end:4}]},0);
      const r=CSS.highlights.get('foilpage-hit')?.values().next().value;
      if (!r) return null;
      return r.startContainer.textContent.slice(r.startOffset,r.startOffset+9);
    };
    return [locate(text.indexOf('临界')),locate(text.lastIndexOf('临界')),locate(text.indexOf('临界')-2)];
  });
  assert.deepEqual(result,['临界比例为 75%','临界比例为 86%',null]);
});

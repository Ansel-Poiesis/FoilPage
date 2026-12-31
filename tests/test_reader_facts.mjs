// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
import test, {before, after} from 'node:test';
import assert from 'node:assert/strict';
import {chromium} from 'playwright';
import {pathToFileURL} from 'node:url';
import path from 'node:path';
import installMock from './ui_fixture.cjs';

let browser;
before(async () => { browser = await chromium.launch(); });
after(async () => { await browser?.close(); });

async function open(t,{width=1280,lang='zh-CN',theme='paper',source='ready',text}={}) {
  const p = await browser.newPage({viewport:{width,height:width>900?800:680}});
  const errors = [];
  p.on('pageerror', e => errors.push(e.message));
  t.after(async () => { await p.close(); assert.deepEqual(errors,[]); });
  p.setDefaultTimeout(5000);
  await p.addInitScript(installMock,{settings:{ui_language:lang,setup_completed:true,theme,asr_hotwords:'辛特拉，沈从文'}});
  await p.addInitScript(({text,source})=>{
    const docs = ['山里的车站与末班车','一封来自山谷的信'].map((title,i)=>({
      title,task_id:'job:'+i,status:'done',tags:['田野笔记'],has_raw:true,has_final:true,has_distill:true,
      source_path:'C:\\fixture\\recording.wav', source_available:true, updated_at:'2026-12-0'+(6-i),
    }));
    const lines=['车站在2024年10月3日重新开放。','从辛特拉发车，票价是19.80元。','返程要走75公里。','每天发车12次。','每天发车12次。'];
    const final = text ?? '车站在2024年10月3日重新开放。' +
      '\n\n从辛特拉发车，票价是**19.80**元。返程要走70公里。\n\n每天发车12次。' +
      '\n\n站台靠着山坡，坐在候车室里，能看见远处一片起伏的树林。雨停了，山上落下来一层很薄的雾。';
    const replay = {code:source,duration:50,cues:lines.map((s,i)=>[i*4+.25,i*4+3.75,s.length])};
    window.played=[]; window.requests=0;
    window.Audio = function () {return {play:async()=>{},load(){},pause(){},removeAttribute(){}};};
    __MOCK__.get_documents=()=>docs;
    __MOCK__.get_tag_index=()=>[];
    __MOCK__.get_reader=(id,tab)=>({ok:true,task_id:id,tab,title:docs[0].title,revision:'r1',
      text:id==='job:1'?'山谷里正下着雨。':tab==='raw'?lines.join('\n\n'):tab==='distill'?'每天发车12次。':final,
      replay:tab==='raw'?replay:{code:'source_only',duration:50}});
    __MOCK__.get_transcript_timeline=async id=>{
      requests++;
      if (source==='pending') await new Promise(resolve=>{window.finish=resolve;});
      return {task_id:id,ok:true,text:lines.join('\n'),replay:{...replay,code:source==='pending'?'ready':source,timeline:true}};
    };
    __MOCK__.get_transcript_clip=(id,start,end)=>{played.push([id,start,end]);return {ok:true,audio:'YQ=='};};
  },{text,source});
  await p.goto(pathToFileURL(path.resolve(import.meta.dirname,'../app/webview_ui/index.html')).href);
  await p.locator('[data-page=library]').click();
  if (width < 850) await p.locator('.doc-open').first().click();
  await p.locator('#readerBody>p').first().waitFor();
  return p;
}
async function picture(p,name) {
  if (process.env.FOILPAGE_FACT_SCREENSHOTS) await p.screenshot({animations:'disabled',
    path:path.join(process.env.FOILPAGE_FACT_SCREENSHOTS,name+'.png')});
}
const value=p=>p.locator('[data-fact-value]').textContent();
const listen=p=>p.locator('[data-fact-play]').click();
const filter=(p,kind)=>p.locator('#readerFacts select').selectOption(kind);
const next=p=>p.locator('[data-fact-next]').click();

test('facts: local highlights cross emphasis, filter by category and play only a unique source',async t=>{
  const p=await open(t);
  const original=await p.locator('#readerBody>p').allTextContents();
  await p.click('#readerFactsBtn');
  assert.equal(await value(p),'2024年10月3日');
  assert.equal(await p.locator('[data-fact-count]').textContent(),'1 / 5');
  assert.equal(await p.evaluate(()=>requests),0);
  await next(p);
  assert.equal(await value(p),'辛特拉');
  await next(p);
  assert.equal(await value(p),'19.80元');
  await picture(p,'facts-wide');
  assert.deepEqual(await p.locator('#readerBody>p').allTextContents(),original);
  await filter(p,'money');
  assert.equal(await p.locator('[data-fact-next]').isDisabled(),true);
  await listen(p);
  await p.waitForFunction(()=>played.length===1);
  assert.deepEqual(await p.evaluate(()=>played),[['job:0',4.25,7.75]]);
  await picture(p,'facts-source');
  await filter(p,'number');
  assert.equal(await p.locator('#readerSources').count(),0);
  assert.equal(await value(p),'70公里');
  await listen(p);
  await p.waitForSelector('.source-cue');
  assert.match(await p.locator('.source-label').textContent(),/相近/);
  assert.match(await p.locator('.source-cue').first().textContent(),/75公里/);
  assert.equal(await p.locator('.source-cue mark').first().textContent(),'75公里');
  await p.locator('#readerSources [data-find]').click();
  assert.equal(await p.locator('#readerSources input').inputValue(),'返程要走70公里。');
  await p.locator('#readerSources [data-find]').click();
  assert.match(await p.locator('.source-label').textContent(),/相近/);
  await picture(p,'facts-difference');
  await next(p);
  await listen(p);
  await p.waitForSelector('.source-cue');
  assert.equal(await p.locator('.source-cue').count(),2);
  assert.match(await p.locator('.source-label').textContent(),/多次/);
  assert.equal(await p.evaluate(()=>played.length),1);
  await p.locator('.source-cue').last().locator('button').first().click();
  assert.deepEqual(await p.evaluate(()=>played.at(-1)),['job:0',16.25,19.75]);
  await p.locator('[data-fact-close]').click();
  assert.equal(await p.evaluate(()=>CSS.highlights.has('reader-facts')||!!document.querySelector('#readerSources')),false);
  assert.deepEqual(await p.locator('#readerBody>p').allTextContents(),original);
});

test('facts: raw repeated cue uses clicked position once, no timeline search or document writes',async t=>{
  const p=await open(t);
  await p.click('[data-version=raw]');
  await p.waitForSelector('.replay-cue');
  await p.click('#readerFactsBtn');
  await p.locator('.replay-cue').last().evaluate(el=>el.scrollIntoView({block:'center'}));
  const point=await p.evaluate(()=>{
    const range=Array.from(CSS.highlights.get('reader-facts')).at(-1);
    const r=range.getBoundingClientRect();
    return {x:r.x+r.width/2,y:r.y+r.height/2};
  });
  await p.mouse.click(point.x,point.y);
  assert.equal(await value(p),'12次');
  assert.deepEqual(await p.evaluate(()=>[requests,played]),[0,[['job:0',16.25,19.75]]]);
  await p.click('[data-version=final]');
  await p.waitForSelector('#readerBody>p strong');
  assert.equal(await p.locator('#readerFacts').count(),0);
  assert.equal(await p.evaluate(()=>CSS.highlights.has('reader-fact-current')),false);
});

test('facts: stale lookup cannot play after navigation, keyboard and empty document restore focus',async t=>{
  const p=await open(t,{source:'pending'});
  await p.click('#readerFactsBtn');
  await p.keyboard.press('Enter');
  await p.waitForFunction(()=>!!window.finish);
  await next(p);
  await p.evaluate(()=>finish());
  await p.locator('[data-fact-next]').press('Escape');
  assert.equal(await p.evaluate(()=>document.activeElement.id),'readerFactsBtn');
  await p.locator('.doc-open').last().click();
  await p.getByText('山谷里正下着雨。',{exact:true}).waitFor();
  await p.click('#readerFactsBtn');
  assert.match(await value(p),/未找到/);
  assert.equal(await p.locator('[data-fact-play]').isVisible(),false);
  assert.deepEqual(await p.evaluate(()=>played),[]);
});

for (const lang of ['zh-CN','en']) test('facts: missing source at narrow width in '+lang,async t=>{
  const p=await open(t,{width:560,lang,source:'missing_source',theme:'dark'});
  await p.click('#readerFactsBtn');
  await filter(p,'name');
  assert.equal(await value(p),'辛特拉');
  await listen(p);
  await p.waitForFunction(()=>/缺失|Relink/.test(document.querySelector('.source-cues')?.textContent));
  assert.equal(await p.evaluate(()=>played.length),0);
  assert.equal(await p.evaluate(()=>['readerToolbar','readerFacts','readerSources'].every(id=>{
    const el=document.getElementById(id);return el.scrollWidth<=el.clientWidth+1;
  })),true);
  await picture(p,'facts-narrow-'+lang);
});

test('facts: no scanning of markup, code or titles, and editing starts without highlights',async t=>{
  const p=await open(t,{text:'普通文字。\n\n' + String.fromCharCode(96)+'19.8元'+String.fromCharCode(96)+'和发车12次。\n\n<svg onload=alert(1)>'});
  await p.click('#readerFactsBtn');
  assert.equal(await value(p),'12次');
  assert.equal(await p.locator('#readerBody>p svg').count(),0);
  await p.click('#editReaderBtn');
  await p.waitForSelector('.reader-editor');
  assert.equal(await p.locator('#readerFactsBtn').isVisible(),false);
  assert.equal(await p.locator('#readerFacts').count(),0);
});

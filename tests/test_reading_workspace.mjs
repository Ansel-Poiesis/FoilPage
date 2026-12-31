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

async function start(t, width=1260, language='zh-CN') {
  const p = await browser.newPage({viewport:{width,height:width>900?790:620}});
  const errors = [];
  p.on('pageerror', e => errors.push(e.message));
  t.after(async () => { await p.close(); assert.deepEqual(errors,[]); });
  p.setDefaultTimeout(4500);
  await p.addInitScript(installMock,{settings:{ui_language:language,setup_completed:true,theme:'paper'}});
  await p.addInitScript(() => {
    const docs = ['风经过山谷的时候','山里的雨季','春天的潮汐'].map((title,i)=>({
      title,task_id:'job:'+i,status:'done',tags:['自然','田野访谈'],has_raw:true,has_final:true,has_distill:true,
      updated_at:'2026-12-0'+(6-i),
    }));
    const lines=['山谷里的风，','每年十月都会转向。','落叶飘到村头。','每年十月都会转向。'];
    window.studyCalls = []; window.clipsPlayed=[];
    window.Audio = function () {return {play:async()=>{},load(){},pause(){},removeAttribute(){}};};
    __MOCK__.get_documents=()=>docs;
    __MOCK__.get_tag_index=()=>[];
    __MOCK__.get_reader=(id,tab)=>({
      task_id:id,ok:true,tab,title:docs.find(d=>d.task_id===id)?.title,revision:'a1',
      text:id==='job:0' ? (tab==='distill'?'十月山谷里的风转向。':'山谷里的风，每年十月都会转向。\n\n落叶飘到村头。') :
        id==='job:1'?'东边的山谷七月雨水多。':'春天的潮汐非常平缓。',
      replay:{code:'source_only',duration:51},
    });
    __MOCK__.get_transcript_timeline=id=>({ok:true,task_id:id,tab:'timeline',text:lines.join('\n'),
      replay:{code:'ready',timeline:true,duration:51,cues:lines.map((s,i)=>[i*3+.125,i*3+2.25,s.length])}});
    __MOCK__.get_transcript_clip=(id,start,end)=>{clipsPlayed.push([id,start,end]);return {ok:true,audio:'YQ=='};};
    __MOCK__.search_documents=q=>({ok:true,items:q==='雨水'?[{task_id:'job:1',
      matches:[{tab:'final',start:7,snippet:'东边的山谷七月雨水多。',match_start:7,match_end:9}]}]:[]});
    __MOCK__.synthesize_documents=ids=>{studyCalls.push(ids);return {ok:true,run_id:'my-run'};};
    __MOCK__.get_synthesis_status=()=>({run_id:'my-run',status:'done',markdown:'据《山里的雨季》，七月多雨。另见《未选文稿》。',
      source_refs:[{title:docs[0].title,id:'job:0',tab:'final'},{title:docs[1].title,id:'job:1',tab:'final'},
        {title:'未选文稿',id:'job:2',tab:'raw'}]});
  });
  await p.goto(pathToFileURL(path.resolve(import.meta.dirname,'../app/webview_ui/index.html')).href);
  await p.waitForSelector('.nav-row[aria-current=page]');
  return p;
}

async function selectFirst(p) {
  await p.locator('[data-page=library]').click();
  if (p.viewportSize().width<850) await p.locator('.doc-open').first().click();
  const target=p.locator('#readerBody>p').first();
  await target.waitFor();
  await target.evaluate(el=>{
    const range=document.createRange();range.selectNodeContents(el);
    const sel=getSelection();sel.removeAllRanges();sel.addRange(range);
    el.dispatchEvent(new PointerEvent('pointerup',{bubbles:true,button:0}));
  });
  await p.locator('[data-clip-action=trace]').click();
  await p.waitForSelector('#readerSources .source-cue');
}
async function picture(p, name) {
  if (process.env.FOILPAGE_SCREENSHOTS) await p.screenshot({animations:'disabled',path:path.join(process.env.FOILPAGE_SCREENSHOTS,name+'.png')});
}

test('reading: actual selection spans cues, playback uses exact times, repeated phrases are selectable',async t=>{
  const p=await start(t);
  await selectFirst(p);
  await picture(p,'source');
  assert.deepEqual(await p.evaluate(()=>[
    ReaderSources.find('1234',['12 34'],[[]]).length,
    ReaderSources.find('1234',['12','34'],[[],[]]).length,
    ReaderSources.find('at home',['At','home'],[[],[]])[0].exact,
  ]),[0,0,true]);
  assert.equal(await p.locator('.source-cue').count(),1);
  await p.locator('.source-cue button').first().click();
  await p.waitForFunction(()=>clipsPlayed.length);
  assert.deepEqual(await p.evaluate(()=>clipsPlayed),[['job:0',0.125,5.25]]);
  const input=p.locator('#readerSources input');
  await input.fill('每年十月都会转向');await input.press('Enter');
  assert.equal(await p.locator('.source-cue').count(),2);
  await input.fill('每年十月都会转到东边');await input.press('Enter');
  assert.match(await p.locator('.source-label').textContent(),/相近/);
  await input.fill('不存在的关键词');await input.press('Enter');
  assert.equal(await p.locator('.source-cue').count(),0);
  await input.press('Escape');
  assert.equal(await p.locator('#readerSources').count(),0);
  assert.equal(await p.evaluate(()=>studyCalls.length),0);
});

test('reading: missing timeline is explicit, switching versions drops delayed results',async t=>{
  const p=await start(t,560,'en');
  await selectFirst(p);
  await picture(p,'source-en');
  assert.equal(await p.evaluate(()=>document.body.scrollWidth<=innerWidth),true);
  await p.locator('#readerTabs [data-version=distill]').click();
  await p.waitForSelector('#readerSources',{state:'detached'});
  await p.evaluate(async()=>{
    __MOCK__.get_transcript_timeline=()=>({ok:false,code:'no_timeline'});
    await ReaderSources.show({taskId:'job:0',title:'test',text:'转向',root:document.getElementById('readerBody')});
  });
  assert.match(await p.locator('.source-cues').textContent(),/No source/);
  assert.deepEqual(await p.evaluate(()=>clipsPlayed),[]);
  await p.evaluate(()=>{
    __MOCK__.get_transcript_timeline=()=>new Promise(resolve=>window.finishLookup=resolve);
    ReaderSources.show({taskId:'job:0',title:'test',text:'转向',root:document.getElementById('readerBody')});
  });
  await p.waitForFunction(()=>window.finishLookup);
  await p.locator('#readerTabs [data-version=final]').click();
  await p.evaluate(()=>finishLookup({ok:false}));
  assert.equal(await p.locator('#readerSources').count(),0);
});

test('research: no paid call until explicitly started, bound sources only, return from source without a second call',async t=>{
  const p=await start(t);
  await p.click('[data-library-action=explore]');
  await p.waitForSelector('.research-item');
  const checks=p.locator('.research-item input');
  await checks.nth(0).check();await checks.nth(1).check();
  await picture(p,'explore');
  await p.click('[data-compare]');
  await p.waitForSelector('#synthStartBtn');
  assert.equal(await p.evaluate(()=>studyCalls.length),0);
  await p.click('#synthStartBtn');
  await p.waitForSelector('#synthResult .research-ref');
  await picture(p,'result');
  assert.equal(await p.locator('#synthResult .research-ref').count(),3);
  await p.locator('#synthResult .research-ref').first().click();
  await p.waitForFunction(()=>window.Library.currentTaskId()==='job:1');
  await p.click('[data-library-action=explore]');
  await p.getByRole('button',{name:'返回提炼结果'}).click();
  await p.waitForSelector('.research-refs');
  assert.deepEqual(await p.evaluate(()=>studyCalls),[['job:0','job:1']]);
});

test('research: local search opens matching text and the next launch resumes reading',async t=>{
  const p=await start(t,560);
  await p.click('[data-library-action=explore]');
  await p.locator('.research-panel input[type=search]').fill('雨水');
  await p.waitForSelector('.research-link mark');
  await p.locator('.research-link').click();
  await p.waitForSelector('#readerMatches:not([hidden])');
  assert.equal(await p.evaluate(()=>Library.currentTaskId()),'job:1');
  await p.reload();
  await p.waitForSelector('#page-library.active #readerBody > p');
  assert.equal(await p.evaluate(()=>Library.currentTaskId()),'job:1');
  await p.click('[data-library-action=clips]');
  await p.waitForSelector('#libClipsPanel');
  assert.equal(await p.evaluate(()=>studyCalls.length),0);
});

test('research: duplicate titles remain ambiguous, unselected markup is inert',async t=>{
  const p=await start(t);
  const n=await p.evaluate(()=>{
    const root=document.createElement('div');
    root.textContent='《同一篇》与《伪造标题》';
    LibraryExplore.citations(root,[{title:'同一篇',id:'a'},{title:'同一篇',id:'b'}],()=>{});
    return [root.querySelectorAll('button').length,root.firstChild.textContent];
  });
  assert.deepEqual(n,[2,'《同一篇》与《伪造标题》']);
});

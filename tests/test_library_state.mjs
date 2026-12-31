// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
import assert from 'node:assert/strict';
import {before,after,test} from 'node:test';
import {chromium} from 'playwright';
import path from 'node:path';
import {pathToFileURL} from 'node:url';
import installMock from './ui_fixture.cjs';
const root=path.resolve(import.meta.dirname,'..');let browser;
before(async()=>{browser=await chromium.launch({headless:true});});
after(async()=>{await browser?.close();});
async function open(options={}, runtime=browser){
  const page=await runtime.newPage({viewport:{width:options.width||1280,height:800}});page.setDefaultTimeout(4000);page.errors=[];
  page.on('pageerror',e=>page.errors.push(e.message));page.on('dialog',d=>d.accept());
  await page.addInitScript(installMock,options);
  await page.addInitScript(()=>{
    window.__docs=[{task_id:'a',title:'文本甲',status:'done',has_final:true,has_raw:true,source_path:'fixture.mp4',tags:['甲']},{task_id:'b',title:'文本乙',status:'done',has_final:true,has_raw:true,tags:['乙']}];
    window.__texts={a:'# 文本甲',b:'# 文本乙'};
    __MOCK__.get_documents=query=>structuredClone(__docs.filter(d=>!query||d.title.includes(query)));
    __MOCK__.get_tag_index=()=>[{tag:'甲',count:1},{tag:'乙',count:1}];
    __MOCK__.get_reader=(id,tab)=>({ok:true,tab:tab==='source'?'source':tab,text:__texts[id],title:'原视频',path:'fixture.mp4',revision:'fixture-revision-'+id});
    __MOCK__.update_reader_text=(id,tab,text)=>{__texts[id]=text;return {ok:true};};
    __MOCK__.set_job_tags=(id,tags)=>{__docs.find(d=>d.task_id===id).tags=tags;return {ok:true};};
    __MOCK__.delete_texts=ids=>{window.__deletedTexts=ids;__docs=__docs.filter(d=>!ids.includes(d.task_id));return {ok:true,removed:ids};};
    __MOCK__.delete_tasks=()=>{throw new Error('Unexpected destructive task deletion');};
    __MOCK__.delete_library_items=()=>{throw new Error('Unexpected deletion of downloaded media');};
  });
  await page.goto(pathToFileURL(path.join(root,'app/webview_ui/index.html')).href);await page.waitForSelector('.nav-row[aria-current=page]');
  await page.locator('[data-page=library]').click();await page.waitForFunction(()=>document.querySelector('#readerBody h1')?.textContent==='文本甲');return page;
}
const doc=(p,id)=>p.locator('.doc').filter({has:p.locator('.doc-title',{hasText:id==='a'?'文本甲':'文本乙'})}).locator('.doc-open');
test('a notification opens the requested draft and saves keep the selected version across conflict and retry', async () => {
  const p = await open();
  try {
    await p.evaluate(() => {
      __docs[0].has_distill = true;
      const read = __MOCK__.get_reader;
      const texts = {v1:'第一版内容', v2:'第二版内容'};
      const versions = [{run_id:'v2'}, {run_id:'v1'}];
      window.writes = [];
      __MOCK__.get_reader = (id, tab, full, version = '') => tab !== 'distill' ? read(id, tab) : ({
        ok:true, tab, text:texts[version || 'v2'], revision:'rev-' + version,
        distill_run_id:version || 'v2', distill_versions:versions,
      });
      __MOCK__.update_reader_text = (id, tab, text, revision, version = '') => {
        writes.push([version,revision]);
        if (writes.length === 1) return {ok:false,code:'revision_conflict',error:'有新修改'};
        texts[version || 'v2'] = text;
        if (version === 'v1') throw new Error('response lost');
        return {ok:true};
      };
      __onState({notifications:[{title:'精简稿已生成',message:'文本甲',task_id:'a',target_view:'library',target_tab:'distill'}]});
    });
    await p.click('.toast-action');
    await p.waitForSelector('#distillMetaBar');
    for (const id of ['v1','v2']) {
      await p.selectOption('#distillVersionSelect', id);
      await p.waitForFunction(id => document.querySelector('#distillVersionSelect')?.value === id && !document.querySelector('#editReaderBtn').disabled, id);
      await p.click('#editReaderBtn');
      await p.fill('.reader-editor', '编辑 ' + id);
      await p.click('#saveReaderBtn');
      if (id === 'v1') {
        await p.getByRole('button',{name:'查看最新稿'}).click();
        assert.equal(await p.locator('.reader-latest-draft').inputValue(),'第一版内容');
        await p.click('#mergeReaderDraft');
        await p.click('#saveReaderBtn');
      }
      await p.waitForSelector('#distillMetaBar');
      assert.equal(await p.inputValue('#distillVersionSelect'), id);
      assert.equal(await p.locator('#readerBody p').last().textContent(), '编辑 ' + id);
    }
    assert.deepEqual(await p.evaluate(() => writes), [['v1','rev-v1'],['v1','rev-v1'],['v2','rev-v2']]);
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});
test('desktop save carries the loaded revision and preserves a draft after an Agent conflict',async()=>{
  const p=await open();try{
    await p.evaluate(()=>__MOCK__.update_reader_text=(id,tab,text,revision)=>{
      window.__conflictSave={id,tab,text,revision};
      return {ok:false,code:'revision_conflict',error:'文本已被更新，草稿已保留；请重新读取后合并修改'};
    });
    await p.locator('#editReaderBtn').click();await p.locator('.reader-editor').fill('# 我的未保存草稿');
    await p.locator('#saveReaderBtn').click();await p.locator('#toast.err').waitFor();
    assert.deepEqual(await p.evaluate(()=>__conflictSave),{id:'a',tab:'final',text:'# 我的未保存草稿',revision:'fixture-revision-a'});
    assert.equal(await p.locator('.reader-editor').inputValue(),'# 我的未保存草稿');
    assert(await p.locator('#saveReaderBtn').isDisabled());
    await p.evaluate(()=>{
      __MOCK__.get_reader=(id,tab)=>({ok:true,tab,text:'# Agent 新稿',revision:'new-revision'});
      __MOCK__.update_reader_text=(id,tab,text,revision)=>{window.__mergedSave={id,tab,text,revision};return {ok:true};};
    });
    await p.getByRole('button',{name:'查看最新稿',exact:true}).click();
    assert.equal(await p.locator('.reader-latest-draft').inputValue(),'# Agent 新稿');
    await p.locator('#mergeReaderDraft').click();
    assert.equal(await p.locator('.reader-editor').inputValue(),'# 我的未保存草稿');
    await p.locator('.reader-editor').fill('# 合并后的稿件');
    await p.locator('#saveReaderBtn').click();
    await p.waitForFunction(()=>window.__mergedSave);
    assert.deepEqual(await p.evaluate(()=>__mergedSave),{id:'a',tab:'final',text:'# 合并后的稿件',revision:'new-revision'});
    assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('reader loading and failed states cannot begin a blank edit',async()=>{
  const p=await open();try{
    await p.evaluate(()=>{__MOCK__.get_reader=()=>new Promise(resolve=>window.__finishReader=resolve);});await doc(p,'b').click();
    assert(await p.locator('#editReaderBtn').isDisabled());assert(await p.locator('#copyReaderBtn').isDisabled());
    await p.evaluate(()=>__finishReader({ok:false,error:'文件不可用'}));await p.getByText('文件不可用',{exact:true}).waitFor();
    assert(await p.locator('#editReaderBtn').isDisabled());assert.equal(await p.locator('.reader-editor').count(),0);assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});

test('a partial document labels preview copies and locates the current file for its version', async () => {
  const p = await open({width: 710});
  try {
    const preview = '# 文本乙\n\n**留在可见范围内。**\n';
    const file = 'C:\\fixture\\整理稿乙.md';
    const reorganized = 'C:\\fixture\\重整稿乙.md';
    await p.evaluate(({preview, file}) => {
      const read = __MOCK__.get_reader;
      window.__copiedPreviews = [];
      window.__locatedFiles = [];
      window.__finalPath = file;
      navigator.clipboard.writeText = text => { __copiedPreviews.push(text); return Promise.resolve(); };
      __MOCK__.get_reader = (id, tab) => {
        if (id !== 'b' || tab === 'source') return read(id, tab);
        return {ok: true, tab, text: preview, path: tab === 'final' ? __finalPath : 'raw.md', truncated: tab === 'final'};
      };
      __MOCK__.open_path = path => {
        __locatedFiles.push(path);
        return __locatedFiles.length === 1 ? {ok: true} : {ok: false, error: '文件不存在'};
      };
    }, {preview, file});
    const notice = p.locator('#readerPreviewNotice');
    await doc(p, 'a').click();
    assert(await notice.isHidden());
    await p.locator('#copyReaderBtn').click();
    assert.deepEqual(await p.evaluate(() => __copiedPreviews), ['# 文本甲']);
    await p.locator('#readerBack').click();
    await doc(p, 'b').click();
    await notice.getByRole('status').waitFor();
    assert.equal(await notice.getByRole('status').textContent(), '当前显示部分文稿');
    assert(await p.locator('#editReaderBtn').isDisabled());
    assert(await p.locator('#copyReaderBtn').isHidden());
    await notice.getByRole('button', {name: '复制可见部分'}).click();
    await p.locator('#readerBody h1').click({button: 'right'});
    await p.locator('.ctx-menu').getByRole('menuitem', {name: '复制可见部分'}).click();
    assert.deepEqual(await p.evaluate(() => __copiedPreviews), ['# 文本甲', preview, preview]);
    const locate = notice.getByRole('button', {name: '定位完整文稿'});
    await p.evaluate(path => { window.__finalPath = path; }, reorganized);
    await locate.click();
    await p.waitForFunction(() => __locatedFiles.length === 1);
    await locate.click();
    await p.locator('#toast.err').waitFor();
    assert.deepEqual(await p.evaluate(() => __locatedFiles), [reorganized, reorganized]);
    assert.equal(await p.locator('#toast.err').textContent(), '文件不存在');
    assert.equal(await p.locator('#readerBody h1').textContent(), '文本乙');

    await p.evaluate(() => I18n.setLanguage('en'));
    await notice.getByRole('button', {name: 'Copy visible text'}).waitFor();
    assert.equal(await notice.evaluate(node => node.scrollWidth > node.clientWidth), false);
    await p.evaluate(() => I18n.setLanguage('zh-CN'));
    await p.locator('#compareReaderBtn').click();
    assert(await notice.isHidden());
    await p.locator('.reader-diff .diff-summary').waitFor();
    assert.equal(await p.locator('.reader-diff .diff-summary').textContent(), '已读取的部分文稿内容一致');
    assert(await p.locator('#copyReaderBtn').isDisabled());
    await p.locator('#compareReaderBtn').click();
    await notice.waitFor();
    await p.evaluate(() => {
      const read = __MOCK__.get_reader;
      __MOCK__.get_reader = (id, tab) => {
        __MOCK__.get_reader = read;
        return new Promise(resolve => { window.__finishFileLookup = () => resolve(read(id, tab)); });
      };
    });
    await locate.click();
    await p.waitForFunction(() => window.__finishFileLookup);
  await p.locator('#readerTabs').getByRole('button', {name: '原始转写', exact: true}).click();
    await p.waitForFunction(() => !document.getElementById('copyReaderBtn').disabled);
    await p.evaluate(async () => { __finishFileLookup(); await new Promise(requestAnimationFrame); });
    assert.deepEqual(await p.evaluate(() => __locatedFiles), [reorganized, reorganized]);
    assert(await notice.isHidden());
    await p.locator('#copyReaderBtn').click();
    assert.deepEqual(await p.evaluate(() => __copiedPreviews), ['# 文本甲', preview, preview, preview]);
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

test('raw-only documents select and save their available text version',async()=>{
  const p=await open();try{
    await p.evaluate(()=>{__docs[1].has_final=false;Library.refreshLight();__MOCK__.get_reader=(id,tab)=>({ok:true,tab,text:'# 原稿',revision:'raw-revision'});__MOCK__.update_reader_text=(...args)=>{window.__saved=args;return {ok:true};};});
    await doc(p,'b').click();await p.getByText('原稿',{exact:true}).last().waitFor();
    assert.equal(await p.locator('#readerTabs button').filter({hasText:'原始转写'}).getAttribute('aria-pressed'),'true');
    await p.locator('#editReaderBtn').click();await p.locator('.reader-editor').fill('# 修改原稿');await p.locator('#saveReaderBtn').click();
    await p.waitForFunction(()=>window.__saved);assert.deepEqual(await p.evaluate(()=>__saved),['b','raw','# 修改原稿','raw-revision']);assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('out of order filter responses never replace the latest filtered list',async()=>{
  const p=await open();try{
    await p.evaluate(()=>{
      let calls=0;
      __MOCK__.get_documents=()=>++calls===1
        ?new Promise(resolve=>window.__oldFilter=()=>resolve(structuredClone(__docs)))
        :structuredClone(__docs);
    });
    await p.click('#libFilterToggle');
    await p.locator('#libTagFilter').selectOption('甲');await p.waitForFunction(()=>window.__oldFilter);
    await p.locator('#libTagFilter').selectOption('乙');
    await p.getByText('当前文稿不在筛选结果中',{exact:true}).waitFor();
    await p.evaluate(async()=>{__oldFilter();await new Promise(resolve=>requestAnimationFrame(resolve));});
    assert.deepEqual(await p.locator('.doc-title').allTextContents(),['文本乙']);assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('idle library hides noisy document count and restores focus after keyboard context actions',async()=>{
  const p=await open();try{
    assert.equal(await p.locator('#libResultsBar').isHidden(),true);
    assert.equal(await p.locator('#libSearch').isVisible(),true);
    assert.equal(await p.locator('#libSearch').inputValue(),'');
    await p.locator('#readerBody').press('Shift+F10');
    await p.waitForSelector('.doc-context-menu');
    assert.equal(await p.locator('#readerBody').getAttribute('aria-expanded'),'true');
    await p.keyboard.press('Escape');
    assert.equal(await p.locator('.doc-context-menu').count(),0);
    assert.equal(await p.locator('#readerBody').getAttribute('aria-expanded'),'false');
    assert(await p.locator('#readerBody').evaluate(node=>node===document.activeElement));
    assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('full text results locate highlighted Markdown, raw text and a historical draft without changing the file',async()=>{
  const p=await open();
  try {
    await p.evaluate(()=>{
      __docs[1].has_distill=true;
      const leading='普通的上下文。\n\n'.repeat(40);
      const words='风吹过';
      const versions={final:leading+'风**吹**过山野。', raw:'录音里，风吹过树梢。', distill:'有风吹过。'};
      const matches=Object.entries(versions).map(([tab,text])=>{
        const snippet=text.replaceAll('**','').slice(-20);
        const begin=snippet.indexOf(words);
        return {tab, snippet, start:text.indexOf('风'), end:text.indexOf('过')+1,
          version_id:tab==='distill'?'v1':'', match_start:begin,match_end:begin+words.length};
      });
      __MOCK__.search_documents=(query,offset,limit)=>({ok:true,total:1,has_more:false,
        items:query===words?[{task_id:'b',matches}]:[]});
      __MOCK__.get_reader=(id,tab,full,version)=>({ok:true,tab,revision:'original',
        text:tab==='distill'&&version!=='v1'?'最新稿':versions[tab],distill_run_id:version,
        distill_versions:[{run_id:'v2'},{run_id:'v1'}]});
    });
    await p.keyboard.press('Control+k');
    await p.waitForFunction(()=>document.activeElement.id==='libSearch');
    await p.keyboard.type('风吹过');
    await p.locator('.doc-hit mark').waitFor();
    assert.deepEqual(await p.locator('.doc-title').allTextContents(),['文本乙']);
    assert.equal(await p.locator('.doc-hit mark').innerText(),'风吹过');
    assert.equal(await p.locator('#readerBody h1').innerText(),'文本甲');
    await p.keyboard.press('Enter');
    await p.locator('#readerMatches').waitFor();
    const highlighted=()=>p.evaluate(()=>Array.from(CSS.highlights.get('foilpage-hit')||[],r=>r.toString()));
    assert.deepEqual(await highlighted(),['风吹过']);
    assert(await p.locator('#readerBody').evaluate(el=>el.scrollTop>0));
    const next=p.locator('#readerMatches [data-step="1"]');
    await next.click();await p.locator('#readerMatches').getByText(/原始转写/).waitFor();
    assert.deepEqual(await highlighted(),['风吹过']);
    await next.click();await p.locator('#readerMatches').getByText(/精简稿/).waitFor();
    assert.equal(await p.locator('#distillVersionSelect').inputValue(),'v1');
    assert.deepEqual(await highlighted(),['风吹过']);
    await p.click('#libSearchClear');
    await p.waitForFunction(()=>document.querySelectorAll('.doc').length===2);
    assert.deepEqual(await highlighted(),[]);
    assert.equal(await p.locator('#distillVersionSelect').inputValue(),'v1');
    assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('a hit in retained subtitle cues opens a read-only timeline in a narrow window',async()=>{
  const p=await open({width:560});
  try {
    await p.evaluate(()=>{
      const text='风吹过桥面。\n窗外是一行白鹭。';
      Object.assign(__docs[1],{has_raw:false,has_replay_timeline:true});
      __MOCK__.search_documents=()=>({ok:true,total:1,items:[{task_id:'b',
        matches:[{tab:'timeline',start:text.indexOf('白鹭'),end:text.indexOf('白鹭')+2,
          snippet:'窗外是一行白鹭。',match_start:5,match_end:7}]}]});
      __MOCK__.get_transcript_timeline=()=>({ok:true,tab:'timeline',text,readonly:true,
        replay:{code:'ready',duration:5,cues:[[0,2,6],[2,4,8]]}});
      __MOCK__.get_transcript_clip=(id,start,end)=>{
        window.clipRequest=[id,start,end];return {ok:false,code:'missing_source'};
      };
    });
    await p.keyboard.press('Control+k');
    await p.fill('#libSearch','白鹭');
    await p.click('.doc-hit mark');
    await p.locator('#readerMatches').getByText(/原声时间轴/).waitFor();
    assert.equal(await p.locator('#editReaderBtn').isHidden(),true);
    assert.equal(await p.locator('.reader-editor').count(),0);
    await p.locator('[data-replay-index="1"]').first().click();
    await p.waitForFunction(()=>window.clipRequest);
    assert.deepEqual(await p.evaluate(()=>window.clipRequest),['b',2,4]);
    await p.keyboard.press('Control+k');
    await p.waitForFunction(()=>document.activeElement.id==='libSearch');
    assert.equal(await p.locator('#libSearch').inputValue(),'白鹭');
    assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('full text search protects typing, filters, page boundaries and untrusted snippets',async()=>{
  const p=await open();
  try {
    await p.evaluate(()=>{
      const match={tab:'raw',snippet:'<img src=x onerror=alert(1)> 🐦',match_start:0,match_end:4,start:0,end:4};
      __MOCK__.search_documents=(query,offset)=>query==='旧'
        ?new Promise(resolve=>window.releaseOld=()=>resolve({ok:true,items:[]}))
        :{ok:true,total:2,has_more:!offset,items:[{task_id:offset?'b':'a',matches:offset?[match]:[]}]};
    });
    await p.click('#editReaderBtn');await p.fill('.reader-editor','私人草稿');
    const field=p.locator('#libSearch');
    await field.fill('旧');await p.waitForFunction(()=>window.releaseOld);
    await field.fill('新');await p.locator('.doc-hit').waitFor();
    await p.evaluate(()=>window.releaseOld());
    await p.click('#libFilterToggle');
    await p.selectOption('#libTagFilter','乙');
    await p.waitForFunction(()=>document.querySelectorAll('.doc').length===1);
    assert.deepEqual(await p.locator('.doc-title').allTextContents(),['文本乙']);
    assert.equal(await p.locator('.doc-hit img').count(),0);
    assert.equal(await p.locator('.doc-hit mark').innerText(),'<img');
    await field.press('Escape');
    assert.equal(await p.locator('#libTagFilter').inputValue(),'乙');
    assert.equal(await field.inputValue(),'');
    assert.equal(await p.locator('.reader-editor').inputValue(),'私人草稿');
    assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('same-title documents show identifying metadata and sorting preserves the open document',async()=>{
  const p=await open();try{
    await p.evaluate(async()=>{
      Object.assign(__docs[0],{title:'同名文稿',updated_at:'2004-11-20 14:30:00',source_path:'C:\\样本\\第一段.mp4',tags:['生活','心理健康','访谈','口述']});
      Object.assign(__docs[1],{title:'同名文稿',updated_at:'2004-11-19 13:00:00',source_path:'C:\\样本\\第二段.mp4'});
      await Library.refreshLight();
    });
    const rows=p.locator('.doc');
    assert.deepEqual(await rows.locator('.doc-title').allTextContents(),['同名文稿','同名文稿']);
    assert.equal(await rows.locator('.doc-source').count(),0);
    assert.deepEqual(await p.locator('#docList .doc-day').allTextContents(),['2004/11/20','2004/11/19']);
    assert.deepEqual(await p.locator('#libDocInfo button').allTextContents(),['生活','心理健康','访谈','口述']);
    assert.match(await p.locator('#libDocInfo time').innerText(), /2004\/11\/20 14:30/);
    await p.click('#libFilterToggle');
    await p.click('#libCatalogView [data-view=topic]');
    assert.deepEqual(await rows.first().locator('.doc-tag').allTextContents(),['生活','心理健康']);
    assert.equal(await rows.first().locator('.doc-tag-more').count(),0);
    assert.match(await rows.first().locator('.doc-tags').getAttribute('title'),/生活、心理健康、访谈、口述/);
    assert.deepEqual(await p.locator('.reader-tag-preview .reader-tag-pill').allTextContents(),['生活','心理健康','访谈','口述']);
    assert(await p.locator('.reader-tag-preview').isVisible());
    await p.locator('.tag-details summary').click();
    assert.deepEqual(await p.locator('.tag-pills .tag span').allTextContents(),['生活','心理健康','访谈','口述']);
    await p.locator('#libSort').selectOption('oldest');
    assert.deepEqual(await rows.locator('.doc-date').allTextContents(),['2004/11/19','2004/11/20']);
    assert.equal(await rows.first().locator('.doc-date').getAttribute('title'),'2004-11-19 13:00:00');
    assert.equal(await p.evaluate(()=>Library.currentTaskId()),'a');assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('catalog hides scrollbars in normal mode with stable row widths and reaches the last item by wheel and keyboard',async()=>{
  const runtime=await chromium.launch({headless:true,ignoreDefaultArgs:['--hide-scrollbars']});
  try {
    const p=await open({},runtime);
    const layout=()=>p.locator('#docList').evaluate(list=>{
      const frame=list.getBoundingClientRect(), row=list.querySelector('.doc').getBoundingClientRect();
      return {
        width:row.width, left:row.left-frame.left, right:frame.right-row.right,
        gutter:list.offsetWidth-list.clientWidth, horizontal:list.scrollWidth>list.clientWidth,
        scrollbarWidth:getComputedStyle(list).scrollbarWidth,
      };
    });
    const short=await layout();
    await p.evaluate(async()=>{
      __docs.push(...Array.from({length:60},(_,index)=>({...__docs[0],task_id:'extra-'+index,title:'测试文稿 '+index})));
      await Library.refreshLight();
    });
    const long=await layout();
    assert.equal(short.gutter,0);
    assert.equal(long.gutter,0);
    assert.equal(long.scrollbarWidth,'none');
    assert.deepEqual([long.width,long.left,long.right],[short.width,short.left,short.right]);
    assert.equal(long.horizontal,false);
    const box=await p.locator('#docList').boundingBox();
    await p.mouse.move(box.x+box.width/2,box.y+box.height/2);
    await p.mouse.wheel(0,360);
    await p.waitForFunction(()=>document.getElementById('docList').scrollTop>0);
    const afterWheel=await p.locator('#docList').evaluate(list=>list.scrollTop);
    assert(afterWheel>0,'mouse wheel scrolls catalog smoothly');
    await p.locator('#docList .doc-open').first().focus();
    await p.keyboard.press('PageDown');
    await p.keyboard.press('End');
    await p.locator('#docList .doc').last().scrollIntoViewIfNeeded();
    const reached=await p.locator('#docList').evaluate(list=>{
      const last=list.querySelector('.doc:last-child');
      const frame=list.getBoundingClientRect(), rect=last.getBoundingClientRect();
      return list.scrollTop>0 && rect.bottom<=frame.bottom+2 && rect.top>=frame.top-2;
    });
    assert(reached,'last catalog item is reachable by wheel and keyboard');
    assert.deepEqual(p.errors,[]);
  }finally{await runtime.close();}
});
test('same document reselected after another document rejects an older reader response',async()=>{
  const p=await open();try{
    await p.evaluate(()=>{let count=0;__MOCK__.get_reader=id=>id==='b'&&count++===0?new Promise(resolve=>window.__oldReader=()=>resolve({ok:true,tab:'final',text:'# 旧乙'})):{ok:true,tab:'final',text:id==='b'?'# 新乙':'# 文本甲'};});
    await doc(p,'b').click();await p.waitForFunction(()=>window.__oldReader);await doc(p,'a').click();await doc(p,'b').click();await p.getByText('新乙',{exact:true}).waitFor();
    await p.evaluate(()=>__oldReader());await p.waitForTimeout(30);assert.equal(await p.locator('#readerBody h1').textContent(),'新乙');assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('a pending save for another document never discards the current editor draft',async()=>{
  const p=await open();try{
    await p.evaluate(()=>{__MOCK__.update_reader_text=(id,tab,text)=>new Promise(resolve=>window.__finishSave=()=>{__texts[id]=text;resolve({ok:true});});});
    await p.locator('#editReaderBtn').click();await p.locator('.reader-editor').fill('# 甲已保存');await p.locator('#saveReaderBtn').click();await p.waitForFunction(()=>window.__finishSave);
    await doc(p,'b').click();await p.locator('#discardChanges').click();await p.getByText('文本乙',{exact:true}).last().waitFor();await p.locator('#editReaderBtn').click();await p.locator('.reader-editor').fill('# 乙未保存');
    await p.evaluate(()=>__finishSave());await p.waitForTimeout(30);assert.equal(await p.locator('.reader-editor').inputValue(),'# 乙未保存');assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('reclicking the selected document preserves its current draft',async()=>{
  const p=await open();try{
    await p.locator('#editReaderBtn').click();await p.locator('.reader-editor').fill('# 正在修改');await doc(p,'a').click();
    assert.equal(await p.locator('.reader-editor').inputValue(),'# 正在修改');assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('keyboard document menu returns focus and is cleaned when leaving library',async()=>{
  const p=await open();try{
    await doc(p,'b').focus();await p.keyboard.press('Shift+F10');await p.waitForSelector('.ctx-menu');await p.keyboard.press('Escape');assert(await doc(p,'b').evaluate(n=>n===document.activeElement));
    await doc(p,'b').click({button:'right'});await p.locator('[data-page=videos]').click();assert.equal(await p.locator('.ctx-menu').count(),0);assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('empty document filter preserves the current view and offers to clear filters',async()=>{
  const p=await open();try{
    await p.evaluate(()=>{document.getElementById('libTagFilter').add(new Option('无匹配标签','无匹配标签'));});
    await p.click('#libFilterToggle');
    await p.locator('#libTagFilter').selectOption('无匹配标签');await p.getByText('没有找到文本',{exact:true}).waitFor();
    assert.equal(await p.evaluate(()=>Library.currentTaskId()),'a');
    assert.equal(await p.locator('.reader-doc-title').textContent(),'文本甲');
    assert(await p.locator('#editReaderBtn').isEnabled());assert(await p.locator('#copyReaderBtn').isEnabled());
    await p.locator('#clearEmptyFilter').click();await p.waitForFunction(()=>document.querySelectorAll('.doc').length===2);
    assert.equal(await p.locator('#libTagFilter').inputValue(),'');
    assert.equal(await p.locator('#libResultsBar').isHidden(),true);assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('clearing an empty search keeps the tag and the open document', async () => {
  const p = await open();
  try {
    await p.evaluate(() => {
      __MOCK__.search_documents = () => ({ok:true,total:0,has_more:false,items:[]});
    });
    await p.click('#libFilterToggle');
    await p.selectOption('#libTagFilter', '甲');
    await p.fill('#libSearch', '没有匹配');
    await p.click('#clearEmptyQuery');
    await p.waitForSelector('.doc-title');
    assert.deepEqual(await p.locator('.doc-title').allTextContents(), ['文本甲']);
    assert.equal(await p.inputValue('#libTagFilter'), '甲');
    assert.equal(await p.inputValue('#libSearch'), '');
    assert.equal(await p.evaluate(() => document.activeElement.id), 'libSearch');
    assert.equal(await p.evaluate(() => Library.currentTaskId()), 'a');
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});
test('failed document reload keeps the last results and can replay the active filter',async()=>{
  const p=await open();try{
    await p.evaluate(()=>{
      const documents=__MOCK__.get_documents;
      window.__failSearch=true;
      __MOCK__.get_documents=query=>{if(__failSearch)throw new Error('mock query failure');return documents(query);};
    });
    await p.click('#libFilterToggle');
    await p.locator('#libTagFilter').selectOption('乙');await p.getByText('读取失败，显示上次结果',{exact:true}).waitFor();
    assert.deepEqual(await p.locator('.doc-title').allTextContents(),['文本甲','文本乙']);
    await p.evaluate(()=>{__failSearch=false;});await p.locator('#libRetry').click();
    await p.getByText('当前文稿不在筛选结果中',{exact:true}).waitFor();
    assert.deepEqual(await p.locator('.doc-title').allTextContents(),['文本乙']);
    assert.equal(await p.evaluate(()=>Library.currentTaskId()),'a');assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('document filtering preserves the draft and opening a different result uses confirmation',async()=>{
  const p=await open();try{
    await p.locator('#editReaderBtn').click();await p.locator('.reader-editor').fill('# 未保存');
    await p.locator('[data-page=workbench]').click();await p.locator('#discardChanges').waitFor();await p.locator('#dlgCancel').click();
    assert.equal(await p.evaluate(()=>AppState.currentView),'library');assert.equal(await p.locator('.reader-editor').inputValue(),'# 未保存');
    await p.locator('[data-page=library]').click();assert.equal(await p.locator('.reader-editor').inputValue(),'# 未保存');assert.equal(await p.locator('.modal').count(),0);
    await p.click('#libFilterToggle');
    await p.locator('#libTagFilter').selectOption('乙');await p.getByText('当前文稿不在筛选结果中',{exact:true}).waitFor();
    assert.equal(await p.locator('.modal').count(),0);assert.equal(await p.locator('.reader-editor').inputValue(),'# 未保存');
    await doc(p,'b').click();await p.locator('#dlgCancel').click();
    assert.equal(await p.locator('#libTagFilter').inputValue(),'乙');assert.equal(await p.locator('.reader-editor').inputValue(),'# 未保存');
    await p.locator('[data-page=workbench]').click();await p.locator('#discardChanges').click();assert.equal(await p.evaluate(()=>AppState.currentView),'workbench');assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});

for(const confirmationOpen of [false,true])test(`revocation drops to guest mode without leaving library or discarding its draft (${confirmationOpen?'pending confirmation':'editing'})`,async()=>{
  const p=await open();try {
    await p.locator('#editReaderBtn').click();await p.locator('.reader-editor').fill('# 登录前的草稿');
    const editor=await p.locator('.reader-editor').elementHandle();
    if(confirmationOpen){await p.locator('[data-page=workbench]').click();await p.locator('#discardChanges').waitFor();}
    await p.evaluate(()=>__onState({account_access:{required:true,allowed:false,expires_at:null,reason:'login_required',revision:2}}));
    assert.equal(await p.evaluate(()=>AccountAccess.allowed()),false);
    assert.equal(await p.evaluate(()=>AppState.currentView),'library');
    assert.equal(await p.locator('.reader-editor').isVisible(),true);
    assert.equal(await editor.inputValue(),'# 登录前的草稿');
    await p.evaluate(()=>{AccountAccess.apply({required:true,allowed:true,expires_at:Date.now()/1000+3600,reason:'verified',revision:3});});
    assert.equal(await p.locator('.reader-editor').inputValue(),'# 登录前的草稿');
    assert.equal(await p.locator('.reader-editor').evaluate((node,original)=>node===original,editor),true);
    assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('saving errors preserve the draft and editing can retry with focus restored after success',async()=>{
  const p=await open();try{
    await p.evaluate(()=>__MOCK__.update_reader_text=()=>({ok:false,error:'暂时无法保存'}));
    await p.locator('#editReaderBtn').click();await p.locator('.reader-editor').fill('# 修改甲');await p.locator('#saveReaderBtn').click();await p.locator('#toast.err').waitFor();
    assert.equal(await p.locator('.reader-editor').inputValue(),'# 修改甲');assert.equal(await p.locator('#saveReaderBtn').isDisabled(),false);assert.equal(await p.locator('.reader-editor').evaluate(n=>n.readOnly),false);
    await p.evaluate(()=>__MOCK__.update_reader_text=(id,tab,text)=>{__texts[id]=text;return {ok:true};});await p.locator('#saveReaderBtn').click();await p.getByText('修改甲',{exact:true}).waitFor();
    assert(await p.locator('#editReaderBtn').evaluate(n=>n===document.activeElement));assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('text-only toolbar and row deletion never call destructive task/file APIs, errors preserve selection',async()=>{
  const p=await open();try{
    await p.evaluate(()=>__MOCK__.delete_texts=()=>({ok:false,error:'删除被拒绝',removed:[]}));await p.locator('#readerBody').press('Shift+F10');await p.locator('[data-act=remove]').click();await p.getByRole('menuitem',{name:'仅删除文稿',exact:true}).click();await p.locator('#dlgOk').click();await p.locator('#toast.err').waitFor();
    assert.equal(await p.locator('.doc.selected .doc-title').textContent(),'文本甲');assert.equal(await p.locator('#readerBody h1').textContent(),'文本甲');
    await p.evaluate(()=>__MOCK__.delete_texts=ids=>{__deletedTexts=ids;__docs=__docs.filter(d=>!ids.includes(d.task_id));return {ok:true,removed:ids};});
    await p.locator('.doc.selected .doc-open').click({button:'right'});await p.locator('[data-act=remove]').click();await p.getByRole('menuitem',{name:'仅删除文稿',exact:true}).click();
    assert.match(await p.locator('#dlgText').textContent(),/视频和任务记录保留/);await p.locator('#dlgOk').click();await p.waitForFunction(()=>document.querySelectorAll('.doc').length===1);
    assert.deepEqual(await p.evaluate(()=>__deletedTexts),['a']);assert.equal(await p.locator('.doc-title').textContent(),'文本乙');assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('toolbar, row and right-click share file actions and send the chosen deletion scope',async()=>{
  const p=await open();try{
    await p.evaluate(()=>{
      __MOCK__.open_path=path=>{window.__located=path;return {ok:true};};
      __MOCK__.delete_library_items=(ids,removeRecords)=>{
        (window.__deletionScopes ||= []).push({ids,removeRecords});
        return {ok:false,removed:[],error:'测试保留资料'};
      };
    });
    const top=p.locator('#readerBody'), row=p.locator('.doc.selected .doc-open');
    const labels=()=>p.getByRole('menu',{name:'文本操作'}).getByRole('menuitem').allTextContents();
    await top.press('Shift+F10');const expected=await labels();assert.equal(await top.getAttribute('aria-expanded'),'true');
    await p.keyboard.press('Escape');assert.equal(await top.getAttribute('aria-expanded'),'false');
    assert(!expected.includes('复制纯文本（去格式）'), 'the reader has a dedicated copy menu');
    await row.press('Shift+F10');const rowActions=await labels();
    assert(rowActions.includes('复制纯文本（去格式）'));
    assert(expected.includes('标题换行'));
    assert.deepEqual(rowActions.filter(label=>label!=='复制纯文本（去格式）'),expected.filter(label=>!['标题换行','复制全部 Markdown'].includes(label)));
    await p.keyboard.press('Escape');
    await doc(p,'a').click({button:'right'});assert.deepEqual(await labels(),rowActions);
    await p.locator('[data-act=files]').click();
    await p.getByRole('menuitem',{name:'定位文稿文件'}).click();assert.equal(await p.evaluate(()=>__located),'fixture.mp4');
    for(const [label,keepRecords] of [['删除文稿和下载视频',true],['删除文件并移除任务',false]]){
      await row.press('Shift+F10');await p.locator('[data-act=remove]').click();await p.getByRole('menuitem',{name:label,exact:true}).click();
      const effects=await p.locator('#dlgText').textContent();
      assert.match(effects,/手动导入的源文件保留/);
      assert.equal(effects.includes('任务记录和'),keepRecords);
      await p.locator('#dlgOk').click();await p.getByText('测试保留资料',{exact:true}).waitFor();
    }
    assert.deepEqual(await p.evaluate(()=>__deletionScopes),[{ids:['a'],removeRecords:false},{ids:['a'],removeRecords:true}]);
    assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('externally removed media no longer offers playback, file location or retranscription',async()=>{
  const p=await open();try{
    await p.evaluate(async()=>{__docs[0].source_available=false;await Library.refreshLight();});
    await p.locator('#readerBody').press('Shift+F10');
    const related = p.locator('[data-act=related]');
    if (await related.count()) await related.click();
    assert.equal(await p.locator('[data-act="open-video"]').count(),0);
    assert.equal(await p.locator('[data-act="view-video"]').count(),1);
    if (await p.locator('[data-act=back]').count()) await p.keyboard.press('Escape');
    await p.locator('[data-act=process]').click();
    assert.equal(await p.locator('[data-act=retranscribe]').count(),0);
    await p.keyboard.press('ArrowLeft');
    await p.locator('[data-act=files]').click();
    assert.equal(await p.locator('[data-act="locate-source"]').count(),0);
    assert.equal(await p.locator('[data-act="locate-md"]').count(),1);
    assert.equal(await p.locator('.reader-source').count(),0);
    assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('a deletion reporting partial failure refreshes disk state and displays the backend error',async()=>{
  const p=await open();try{
    await p.evaluate(()=>__MOCK__.delete_texts=ids=>{
      __docs=__docs.filter(d=>!ids.includes(d.task_id));
      return {ok:false,removed:ids,error:'文稿已移除，部分关联文件正在使用'};
    });
    await doc(p,'a').click({button:'right'});
    await p.locator('[data-act=remove]').click();await p.locator('.ctx-menu [data-act="delete-text"]').click();
    await p.locator('#dlgOk').click();
    await p.getByText('文稿已移除，部分关联文件正在使用',{exact:true}).waitFor();
    assert.equal(await doc(p,'a').count(),0);
    assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('deleting another document leaves the active comparison request intact',async()=>{
  const p=await open();try{
    await p.evaluate(()=>{
      __MOCK__.get_reader=(id,tab)=>new Promise(resolve=>{
        (window.__comparisonReads ||= []).push(()=>resolve({ok:true,tab,text:__texts[id]}));
      });
    });
    await p.locator('#compareReaderBtn').click();
    await p.getByText('正在对照原稿与整理稿',{exact:true}).waitFor();
    await doc(p,'b').click({button:'right'});
    await p.locator('[data-act=remove]').click();await p.getByRole('menuitem',{name:'仅删除文稿',exact:true}).click();
    await p.locator('#dlgOk').click();
    await p.getByText('文稿已删除',{exact:true}).waitFor();
    await p.evaluate(()=>__comparisonReads.forEach(finish=>finish()));
    await p.getByText('原稿与整理稿内容一致',{exact:true}).waitFor();
    assert.deepEqual(await p.evaluate(()=>__deletedTexts),['b']);
    assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('tag failure retains typed input and a successful retry preserves expanded keyboard focus',async()=>{
  const p=await open();try{
    await p.locator('.tag-details summary').click();await p.locator('#tagInput').fill('新标签');await p.evaluate(()=>__MOCK__.set_job_tags=()=>{throw new Error('保存标签失败');});await p.locator('#tagInput').press('Enter');await p.locator('#toast.err').waitFor();
    assert.equal(await p.locator('#tagInput').inputValue(),'新标签');assert(await p.locator('#tagInput').evaluate(n=>n===document.activeElement));
    await p.evaluate(()=>__MOCK__.set_job_tags=(id,tags)=>{__docs.find(d=>d.task_id===id).tags=tags;return {ok:true};});await p.locator('#tagInput').press('Enter');await p.getByRole('button',{name:'移除标签 新标签',exact:true}).waitFor();
    assert.equal(await p.locator('#tagInput').inputValue(),'');assert(await p.locator('.tag-details').evaluate(n=>n.open));assert(await p.locator('#tagInput').evaluate(n=>n===document.activeElement));assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('background metadata refresh retains row and tag-editor focus and updates a renamed title',async()=>{
  const p=await open();try{
    await doc(p,'b').focus();await p.evaluate(async()=>{__docs[1].title='文本乙更名';await Library.refreshLight();});assert.equal(await p.locator('.doc-open').nth(1).evaluate(n=>n===document.activeElement),true);
    await p.locator('.tag-details summary').click();await p.locator('#tagInput').fill('未提交标签');await p.evaluate(async()=>{__docs[0].updated_at='new';await Library.refreshLight();});
    assert.equal(await p.locator('#tagInput').inputValue(),'未提交标签');assert(await p.locator('#tagInput').evaluate(n=>n===document.activeElement));assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('subtitle save dialog retains the original document identity after another document is selected',async()=>{
  const p=await open();try{
    await p.evaluate(()=>{__MOCK__.pick_save_file=()=>new Promise(resolve=>window.__pickSubtitle=()=>resolve({ok:true,path:'fixture.srt'}));__MOCK__.export_subtitles=(...args)=>{window.__exportArgs=args;return {ok:true,count:1,path:'fixture.srt'};};});
    await p.locator('#readerBody').press('Shift+F10');await p.getByRole('menuitem',{name:'导出转写字幕…',exact:true}).click();
    await p.getByRole('menuitem',{name:'导出 SRT（通用字幕）',exact:true}).click();await p.waitForFunction(()=>window.__pickSubtitle);await doc(p,'b').click();await p.evaluate(()=>__pickSubtitle());await p.waitForFunction(()=>window.__exportArgs);
    assert.deepEqual(await p.evaluate(()=>__exportArgs),['a','srt','fixture.srt']);assert.equal(await p.locator('.modal').count(),0);assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('a legacy document without a subtitle timeline explains the issue before opening the save dialog',async()=>{
  const p=await open();try{
    await p.evaluate(()=>{
      const get=__MOCK__.get_reader;
      __MOCK__.get_reader=(id,tab)=>({...get(id,tab),has_subtitle_timeline:false});
      __MOCK__.pick_save_file=()=>{window.__attemptedPick=true;};
    });
    await p.locator('#readerBody').press('Shift+F10');
    await p.getByRole('menuitem',{name:'导出转写字幕…',exact:true}).hover();
    await p.getByRole('menuitem',{name:'导出 VTT（Web 字幕）',exact:true}).click();
    await p.getByText('这篇文稿没有转写时间轴，重新转写后可导出字幕',{exact:true}).waitFor();
    assert(await p.locator('#readerBody').evaluate(button=>button===document.activeElement));
    assert.equal(await p.evaluate(()=>Boolean(window.__attemptedPick)),false);
    assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('matching document filters never discard a draft and clearing them keeps the current row',async()=>{
  const p=await open();try{
    await p.click('#libFilterToggle');
    await p.locator('#editReaderBtn').click();await p.locator('.reader-editor').fill('# 临时草稿');await p.locator('#libTagFilter').selectOption('甲');
    await p.waitForFunction(()=>document.querySelectorAll('.doc').length===1);
    assert.equal(await p.locator('.reader-editor').inputValue(),'# 临时草稿');assert.equal(await p.locator('.modal').count(),0);
    await p.locator('#libResetFilters').click();await p.waitForFunction(()=>document.querySelectorAll('.doc').length===2);
    assert.equal(await doc(p,'a').getAttribute('aria-current'),'true');
    assert.equal(await p.locator('.reader-editor').inputValue(),'# 临时草稿');assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('canceling a keyboard menu deletion restores focus to its originating document',async()=>{
  const p=await open();try{
    await doc(p,'b').focus();await p.keyboard.press('Shift+F10');await p.keyboard.press('End');
    await p.keyboard.press('ArrowRight');
    assert.equal(await p.evaluate(()=>document.activeElement.textContent),'仅删除文稿');
    await p.keyboard.press('Escape');
    assert.equal(await p.evaluate(()=>document.activeElement.dataset.act),'remove');
    await p.keyboard.press('Enter');
    await p.keyboard.press('Enter');await p.locator('#dlgOk').waitFor();await p.keyboard.press('Escape');assert(await doc(p,'b').evaluate(n=>n===document.activeElement));assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('context menu copies the markdown address and opens the video when present',async()=>{
  const p=await open();try{
    await p.evaluate(()=>{window.__menuToasts=[];const o=window.toast;window.toast=(m,k)=>{window.__menuToasts.push(m);return o(m,k);};});
    // 文本甲带源视频：两项都出现且可用
    await doc(p,'a').click({button:'right'});
    await p.locator('[data-act=related]').click();
    assert.equal(await p.locator('.ctx-menu [data-act="open-video"]').count(),1);
    await p.keyboard.press('Escape');
    await p.locator('[data-act=files]').click();
    assert.equal(await p.locator('.ctx-menu [data-act="copy-md"]').count(),1);
    await p.locator('.ctx-menu [data-act="copy-md"]').click();
    await p.waitForFunction(()=>window.__menuToasts.some(m=>/Markdown 地址已复制/.test(m)));
    await doc(p,'a').click({button:'right'});
    await p.locator('[data-act=related]').click();
    await p.locator('.ctx-menu [data-act="open-video"]').click();
    await p.waitForFunction(()=>window.__fixtureCalls.includes('play_media'));
    assert.ok(await p.evaluate(()=>!window.__menuToasts.some(m=>/无法打开/.test(m))));
    // 文本乙无源视频：打开视频不出现，复制地址仍在；删除组原样保留
    await doc(p,'b').click({button:'right'});
    assert.equal(await p.locator('.ctx-menu [data-act="open-video"]').count(),0);
    await p.locator('[data-act=files]').click();
    assert.equal(await p.locator('.ctx-menu [data-act="copy-md"]').count(),1);
    await p.locator('[data-act=back]').click();
    await p.locator('[data-act=remove]').click();
    assert.equal(await p.locator('.ctx-menu [data-act="delete-text"]').count(),1);
    await p.keyboard.press('Escape');
    assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('reader selection can be copied via right-click without entering edit mode',async()=>{
  const p=await open();try{
    await p.evaluate(()=>{window.__menuToasts=[];const o=window.toast;window.toast=(m,k)=>{window.__menuToasts.push(m);return o(m,k);};window.__copied=null;navigator.clipboard.writeText=t=>{window.__copied=t;return Promise.resolve();};});
    // TASK-8.24（先生 2026-10-25）：无选中右键也弹菜单，但不提供「复制选中文字」
    await p.locator('#readerBody').click({button:'right'});
    assert.equal(await p.locator('.ctx-menu [data-act="copy-selection"]').count(),0);
    assert.ok((await p.locator('.ctx-menu .ctx-item').count())>=2);
    await p.keyboard.press('Escape');
    // 选中正文标题后在其上右键：菜单出现，「复制选中文字」直达成剪贴板
    await p.evaluate(()=>{
      const node=document.querySelector('#readerBody h1')||document.querySelector('#readerBody p');
      const range=document.createRange();range.selectNodeContents(node);
      const sel=getSelection();sel.removeAllRanges();sel.addRange(range);
    });
    await p.locator('#readerBody h1, #readerBody p').first().click({button:'right'});
    await p.locator('.ctx-menu [data-act="copy-selection"]').click();
    await p.waitForFunction(()=>window.__menuToasts.some(m=>/已复制选中文字/.test(m)));
    assert.ok(await p.evaluate(()=>String(window.__copied||'').length>0));
    assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});

// ---------------------------------------------------------------- TASK-8.24
// 重新转写/翻译入口、右键复制视频地址、译文三种阅读方式与欢迎语（欢迎语在 setup 套件）。
test('doc context menu exposes retranscribe, translate and copy video path', async () => {
  const p = await open();try{
    await doc(p,'a').click({button:'right'});
    await p.locator('[data-act=files]').click();
    assert.ok(await p.getByRole('menuitem',{name:'复制视频地址'}).isVisible());
    await p.keyboard.press('Escape');
    await p.locator('[data-act=process]').click();
    const labels = await p.locator('.ctx-menu .ctx-item').allTextContents();
    assert.ok(labels.some(t=>t.includes('重新转写')),'重新转写 item');
    assert.ok(labels.some(t=>t.includes('翻译…')),'翻译 item');
    await p.keyboard.press('Escape');
    assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('reader body right-click copies the video path without a selection', async () => {
  const p = await open();try{
    await p.locator('#readerBody').click({button:'right'});
    await p.locator('[data-act=files]').click();
    const item = p.locator('.ctx-menu .ctx-item', {hasText:'复制视频地址'});
    await item.waitFor();
    await p.evaluate(()=>{window.__copied=null;navigator.clipboard.writeText=t=>{window.__copied=t;return Promise.resolve();};});
    await item.click();
    assert.equal(await p.evaluate(()=>window.__copied),'fixture.mp4');
    assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('retranscribe dialog submits the chosen mode', async () => {
  const p = await open();try{
    await p.evaluate(()=>{window.__retranscribe=null;__MOCK__.retranscribe_tasks=(ids,mode)=>{window.__retranscribe={ids,mode};return {ok:true,created:['newjob123']};};});
    await doc(p,'a').click({button:'right'});
    await p.locator('[data-act=process]').click();
    await p.locator('.ctx-menu .ctx-item',{hasText:'重新转写'}).click();
    await p.locator('#retranscribeMode').selectOption('raw');
    await p.locator('#retranscribeStart').click();
    await p.locator('#toast:not(.err)').waitFor();
    assert.deepEqual(await p.evaluate(()=>window.__retranscribe),{ids:['a'],mode:'raw'});
    assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});

test('remembered retranscribe choices take effect without sharing the bridge settings object', async () => {
  const p = await open(); try {
    await p.evaluate(() => {
      AppState.settings = structuredClone(AppState.settings);
      window.__retranscribes = [];
      __MOCK__.retranscribe_tasks = (ids,mode,level) => {
        __retranscribes.push({ids,mode,level}); return {ok:true,created:['newjob123']};
      };
    });
    await doc(p,'a').click({button:'right'});
    await p.locator('[data-act=process]').click();
    await p.locator('.ctx-menu .ctx-item',{hasText:'重新转写'}).click();
    await p.locator('#retranscribeLevel').selectOption('rewrite');
    await p.locator('#retranscribeMode').selectOption('raw');
    assert(await p.locator('#retranscribeLevel').isHidden());
    await p.locator('#retranscribeNoRemind').check();
    await p.locator('#retranscribeStart').click();
    await p.waitForFunction(() => __retranscribes.length === 1);
    await doc(p,'a').click({button:'right'});
    await p.locator('[data-act=process]').click();
    await p.locator('.ctx-menu .ctx-item',{hasText:'重新转写'}).click();
    await p.waitForFunction(() => __retranscribes.length === 2);
    assert.equal(await p.locator('#retranscribeStart').count(),0);
    assert.deepEqual(await p.evaluate(() => __retranscribes[1]),{ids:['a'],mode:'raw',level:''});
    const translations = await p.evaluate(() => {
      I18n.setLanguage('en');
      return ['精炼改写（自由）','提示音','系统提示音','清脆（短促双音）'].map(x => I18n.t(x));
    });
    assert(translations.every(x => !/[\u4e00-\u9fff]/.test(x)));
    assert.deepEqual(p.errors,[]);
  } finally { await p.close(); }
});
test('translation completion preserves another open document and offers the selected reading mode', async () => {
  const p = await open();try{
    await p.evaluate(()=>{
      window.__translateArgs=null;window.__poll=0;
      __MOCK__.translate_text=(id,direction)=>{window.__translateArgs={id,direction};return {ok:true,started:true};};
      __MOCK__.get_translation_status=id=>{
        if(id!=='a'||!window.__translateArgs)return {status:''};
        const state={running:++window.__poll<1,status:'done',lang:'en',has_translation:true};
        if(!window.__poll1Flip&&window.__poll>=1){window.__poll1Flip=true;Object.assign(__docs.find(d=>d.task_id==='a'),{has_translation:true,translation_lang:'en'});}
        return state;
      };
      __MOCK__.get_reader=(id,tab)=>tab==='translation'
        ? {ok:true,tab:'translation',text:'# Translated',segments:[{src:'# 标题',dst:'# Translated'}],lang:'en',direction:'zh-en',path:'x.md'}
        : {ok:true,tab:tab==='source'?'source':tab,text:__texts[id],title:'原视频',path:'fixture.mp4',revision:'fixture-revision-'+id};
    });
    await doc(p,'a').click({button:'right'});
    await p.locator('[data-act=process]').click();
    await p.locator('.ctx-menu .ctx-item',{hasText:'翻译'}).click();
    await p.locator('#translateDirection').selectOption('zh-en');
    await p.locator('#translateDisplay').selectOption('segments');
    await p.locator('#translateStart').click();
    await doc(p,'b').click();
    await p.waitForFunction(()=>window.__poll1Flip,{timeout:6000});
    assert.equal(await p.locator('.reader-doc-title').textContent(),'文本乙');
    assert.equal(await p.locator('.translation-segments').count(),0);
    await doc(p,'a').click();
    await p.getByRole('button',{name:'查看译文',exact:true}).click();
    await p.locator('.translation-segments').waitFor();
    assert.equal(await p.locator('.seg-pair').count(),1);
    assert.equal(await p.locator('.seg-dst h1').textContent(),'# Translated'.replace('# ','').length?'Translated':'');
    assert.deepEqual(await p.evaluate(()=>window.__translateArgs),{id:'a',direction:'zh-en'});
    assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});
test('translation view control switches between original and translated body', async () => {
  const p = await open();try{
    // 先切到文档 b，再为 a 补译文标记并重选，强制阅读器按新数据重载。
    await doc(p,'b').click();
    await p.waitForFunction(()=>document.querySelector('#readerBody h1')?.textContent==='文本乙');
    await p.evaluate(()=>{
      Object.assign(__docs.find(d=>d.task_id==='a'),{has_translation:true,translation_lang:'en'});
      __MOCK__.get_reader=(id,tab)=>tab==='translation'
        ? {ok:true,tab:'translation',text:'# 译文标题',segments:[{src:'# 标题',dst:'# 译文标题'}],lang:'en',direction:'zh-en',path:'x.md'}
        : {ok:true,tab:tab==='source'?'source':tab,text:__texts[id],title:'原视频',path:'fixture.mp4',revision:'fixture-revision-'+id};
    });
    await doc(p,'a').click();
    await p.waitForFunction(()=>document.querySelector('#readerBody h1')?.textContent==='文本甲');
    // mock 环境没有 push_state tick：手动驱动轻刷新（真实应用由 2s tick 承担）。
    await p.evaluate(()=>window.Library.refreshLight());
    await p.locator('#readerTranslationBtn').click();
    await p.locator('#readerTransTabs .seg',{hasText:'逐段对照'}).click();
    await p.locator('.translation-segments').waitFor();
    assert.equal(await p.locator('.seg-src').count(),1);
    assert.ok(await p.locator('#editReaderBtn').isDisabled(),'编辑在译文视图下禁用');
    await p.locator('#readerTranslationBtn').click();
    await p.locator('#readerTransTabs .seg',{hasText:'原文'}).first().click();
    await p.waitForFunction(()=>document.querySelector('#readerBody h1')?.textContent==='文本甲');
    assert.equal(await p.locator('.translation-segments').count(),0);
    assert.deepEqual(p.errors,[]);
  }finally{await p.close();}
});

test('a failed retranslation leaves the earlier whole article readable without fake paragraph pairs', async () => {
  const p = await open();
  try {
    await doc(p, 'b').click();
    await p.evaluate(() => {
      Object.assign(__docs.find(doc => doc.task_id === 'a'), {has_translation: true, translation_lang: 'en', translation_source_tab: 'final'});
      __MOCK__.get_translation_status = id => id === 'a' ? {status: 'failed', running: false, has_translation: true} : {status: ''};
      const read = __MOCK__.get_reader;
      __MOCK__.get_reader = (id, tab) => tab === 'translation'
        ? {ok: true, text: 'Earlier translation', segments: [], lang: 'en', source_tab: 'final'} : read(id, tab);
    });
    await p.evaluate(() => Library.refreshLight());
    await doc(p,'a').click();
    await p.getByText('本次翻译失败，仍可查看上次译文', {exact: true}).waitFor();
    await p.locator('#readerTranslationBtn').click();
    await p.getByRole('button', {name: '逐段对照', exact: true}).click();
    await p.getByText('Earlier translation', {exact: true}).waitFor();
    assert.match(await p.locator('#readerTranslationStatus').textContent(), /译自整理稿.*缺少逐段对照数据/);
    assert.equal(await p.locator('.seg-pair').count(), 0);
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

test('library AI distillation creates an independent distill tab without overwriting final text', async () => {
  const p = await open();
  try {
    await p.evaluate(() => {
      window.__distillCalls = [];
      window.__distillText = '';
      const read = __MOCK__.get_reader;
      __MOCK__.distill_text = (id, mode, targetChars, profile, instruction) => {
        window.__distillCalls.push({id, mode, targetChars, profile, instruction});
        window.__distillText = mode === 'rewrite_length'
          ? `# 文本甲（${targetChars}字精简版）\n\n核心改写内容。`
          : '# 文本甲精华\n\n- 要点一\n- 要点二';
        Object.assign(__docs.find(d => d.task_id === id), {
          has_distill: true,
          distill_mode: mode,
          distill_target_chars: String(targetChars || ''),
        });
        return {ok: true, status: 'done', run_id: 'distill-run-1', mode};
      };
      __MOCK__.get_distill_status = () => ({
        status: window.__distillText ? 'done' : '',
        running: false,
        has_distill: Boolean(window.__distillText),
        mode: window.__distillCalls.at(-1)?.mode || '',
        target_chars: String(window.__distillCalls.at(-1)?.targetChars || ''),
      });
      __MOCK__.get_reader = (id, tab) => tab === 'distill'
        ? {
            ok: true, tab: 'distill', text: window.__distillText, path: 'a_精简.md',
            revision: 'distill-rev-1', distill_mode: window.__distillCalls.at(-1)?.mode || '',
            distill_target_chars: String(window.__distillCalls.at(-1)?.targetChars || ''),
          }
        : read(id, tab);
    });
    await p.locator('#distillReaderBtn').click();
    await p.locator('.distill-mode-grid').waitFor();
    await p.locator('[data-distill-mode="rewrite_length"]').click();
    await p.locator('#distillLengthFields').waitFor({state: 'visible'});
    await p.locator('.distill-presets [data-chars="300"]').click();
    assert.equal(await p.locator('#distillTargetChars').inputValue(), '300');
    await p.locator('#distillStart').click();
    await p.locator('#readerDistillStatus').getByRole('button', {name: '查看精简稿', exact: true}).click();
    await p.waitForFunction(() => document.querySelector('#readerTabs .seg[data-version="distill"]')?.classList.contains('active'));
    assert.match(await p.locator('#readerBody').textContent(), /300字精简版/);
    assert.equal(await p.evaluate(() => __distillCalls.length), 1);
    assert.equal(await p.evaluate(() => __distillCalls[0].mode), 'rewrite_length');
    assert.equal(await p.evaluate(() => __distillCalls[0].targetChars), 300);
    // Original final tab remains intact.
    await p.locator('#readerTabs .seg[data-version="final"]').click();
    await p.waitForFunction(() => document.querySelector('#readerBody h1')?.textContent === '文本甲');
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

test('library supports full-document expand, multi-version distill switcher, and Agent verification report panel', async () => {
  const p = await open();
  try {
    await p.evaluate(() => {
      const read = __MOCK__.get_reader;
      __MOCK__.get_reader = (id, tab, full, versionId) => {
        if (id === 'a' && tab === 'final' && !full) {
          return {
            ok: true, tab: 'final', text: '# 文本甲\n\n部分正文预览', path: 'a.md',
            truncated: true, revision: null,
            verify_status: 'done', verify_verdict: 'warning', verify_score: 76,
            verify_summary: '发现 1 处疑似同音错词，建议复核。',
            verify_checked_at: '2026-12-11T10:30:00',
            verify_issues: [{
              severity: 'medium', category: 'homophone', timestamp: '01:15',
              quote: '电粉肠', issue: '疑似同音误听', suggestion: '改为「淀粉肠」',
            }],
          };
        }
        if (id === 'a' && tab === 'final' && full) {
          return {
            ok: true, tab: 'final', text: '# 文本甲\n\n完整展开后的全部正文内容', path: 'a.md',
            truncated: false, full_loaded: true, revision: null,
            verify_status: 'done', verify_verdict: 'warning', verify_score: 76,
            verify_summary: '发现 1 处疑似同音错词，建议复核。',
            verify_issues: [{
              severity: 'medium', category: 'homophone', timestamp: '01:15',
              quote: '电粉肠', issue: '疑似同音误听', suggestion: '改为「淀粉肠」',
            }],
          };
        }
        if (id === 'a' && tab === 'distill') {
          const versions = [
            {run_id: 'v2', mode: 'rewrite_length', target_chars: 800, actual_chars: 810, profile: 'knowledge', instruction: '适合口播', created_at: '2026-12-11T10:20:00', active: versionId !== 'v1'},
            {run_id: 'v1', mode: 'essence', target_chars: 0, actual_chars: 320, profile: '', instruction: '', created_at: '2026-12-11T10:10:00', active: versionId === 'v1'},
          ];
          const chosen = versionId === 'v1' ? versions[1] : versions[0];
          return {
            ok: true, tab: 'distill',
            text: chosen.run_id === 'v1' ? '# 文本甲\n\n历史第一版精华' : '# 文本甲\n\n最新第二版改写',
            revision: 'rev-' + chosen.run_id,
            distill_run_id: chosen.run_id,
            distill_mode: chosen.mode,
            distill_target_chars: String(chosen.target_chars || ''),
            distill_actual_chars: chosen.actual_chars,
            distill_profile: chosen.profile,
            distill_instruction: chosen.instruction,
            distill_created_at: chosen.created_at,
            distill_versions: versions,
          };
        }
        return read(id, tab);
      };
      Object.assign(__docs[0], {has_distill: true, verify_status: 'done', verify_verdict: 'warning', verify_issue_count: 1});
    });
    await p.evaluate(() => Library.render());
    await p.locator('#loadFullDocument').waitFor({state: 'visible'});
    await p.locator('#loadFullDocument').click();
    await p.getByText('完整展开后的全部正文内容', {exact: true}).waitFor();
    assert.equal(await p.locator('#readerPreviewNotice').isHidden(), true);

    // Verification pill & report panel
    const pill = p.locator('#readerVerifyTrigger');
    assert.match(await pill.textContent(), /核验存疑（1 处）/);
    await pill.click();
    await p.locator('#readerVerifyPanel').waitFor({state: 'visible'});
    assert.match(await p.locator('#readerVerifyPanel').textContent(), /同音错词/);
    assert.match(await p.locator('#readerVerifyPanel').textContent(), /淀粉肠/);

    // Multi-version distill switching & rerun preset
    await p.locator('#readerTabs .seg[data-version="distill"]').click();
    await p.locator('#distillMetaBar').waitFor({state: 'visible'});
    assert.match(await p.locator('#readerBody').textContent(), /最新第二版改写/);
    await p.locator('#distillVersionSelect').selectOption('v1');
    await p.getByText('历史第一版精华', {exact: true}).waitFor();
    await p.evaluate(() => Object.defineProperty(navigator, 'clipboard', {
      configurable: true, value: {writeText: async s => { window.__historicalCopy = s; }},
    }));
    await p.locator('#distillCopyPlainBtn').click();
    assert.match(await p.evaluate(() => __historicalCopy), /历史第一版精华/);
    assert.doesNotMatch(await p.evaluate(() => __historicalCopy), /#|最新第二版改写/);
    await p.locator('#distillRerunBtn').click();
    await p.locator('.modal.is-distill-dialog').waitFor({state: 'visible'});
    assert.equal(await p.locator('#modalTitle').textContent(), 'AI 提炼与改写');
    await p.locator('.distill-chip', {hasText: '适合口播'}).click();
    assert.match(await p.locator('#distillInstruction').inputValue(), /适合口播/);
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

test('distill meta bar escapes untrusted custom profile names and metadata without executing HTML', async () => {
  const p = await open();
  try {
    await p.evaluate(() => {
      window.__xssTriggered = false;
      AppState.settings = {
        ...(AppState.settings || {}),
        agent_custom_profiles: [
          {id: 'evil1', name: '<img src=x onerror="window.__xssTriggered=true">恶意风格'},
        ],
      };
      const read = __MOCK__.get_reader;
      __MOCK__.get_reader = (id, tab) => {
        if (id === 'a' && tab === 'distill') {
          return {
            ok: true, tab: 'distill',
            text: '# 文本甲\n\n安全精简正文',
            revision: 'rev-xss',
            distill_run_id: 'run-xss',
            distill_mode: 'rewrite_length',
            distill_target_chars: '300<script>window.__xssTriggered=true</script>',
            distill_actual_chars: 120,
            distill_profile: 'custom:evil1',
            distill_instruction: '<b>不要执行</b>',
            distill_created_at: '2026-12-13T10:00:00',
            distill_versions: [
              {run_id: 'run-xss', mode: 'rewrite_length', target_chars: 300, actual_chars: 120, profile: 'custom:evil1', created_at: '2026-12-13T10:00:00', active: true},
            ],
          };
        }
        return read(id, tab);
      };
      Object.assign(__docs[0], {has_distill: true});
    });
    await p.evaluate(() => Library.render());
    await p.locator('#readerTabs .seg[data-version="distill"]').click();
    await p.locator('#distillMetaBar').waitFor({state: 'visible'});
    assert.equal(await p.evaluate(() => window.__xssTriggered), false);
    assert.equal(await p.locator('#distillMetaBar img, #distillMetaBar script').count(), 0);
    assert.match(await p.locator('#distillMetaBar').textContent(), /恶意风格/);
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

test('library verification panel supports apply replacement, dismiss, dismiss-all, and strip doubt section', async () => {
  const p = await open();
  try {
    await p.evaluate(() => {
      let bodyText = '# 文本甲\n\n今天买了电粉肠和直直木。\n\n## 存疑\n\n- 「？」电粉肠 [00:12]（推测：淀粉肠）\n- 「？」直直木 [00:25]（推测：植脂末）\n';
      let issues = [
        {severity: 'medium', category: 'homophone', timestamp: '00:12', quote: '电粉肠', replacement: '淀粉肠', issue: '疑似同音错词', suggestion: '改为「淀粉肠」'},
        {severity: 'low', category: 'homophone', timestamp: '00:25', quote: '直直木', replacement: '植脂末', issue: '疑似同音错词', suggestion: '改为「植脂末」'},
      ];
      let verdict = 'warning';
      let score = 78;
      window.__verifyCalls = [];
      const read = __MOCK__.get_reader;
      __MOCK__.get_reader = (id, tab) => {
        if (id === 'a' && tab === 'final') {
          return {
            ok: true, tab: 'final', text: bodyText, path: 'a.md', revision: 'rev-v1',
            has_doubt_section: /^## 存疑$/m.test(bodyText),
            verify_status: 'done', verify_verdict: verdict, verify_score: score,
            verify_summary: issues.length ? `发现 ${issues.length} 处待确认问题` : '所有核验存疑项均已确认处理完毕。',
            verify_issues: issues,
          };
        }
        return read(id, tab);
      };
      __MOCK__.resolve_verify_issue = async (id, idx, action, replacement) => {
        window.__verifyCalls.push([id, idx, action, replacement]);
        if (action === 'apply') {
          const item = issues[idx];
          bodyText = bodyText.replace(item.quote, replacement || item.replacement);
          issues = issues.filter((_, i) => i !== idx);
          return {
            ok: true, task_id: id, verify_status: 'done',
            verify_verdict: issues.length ? 'warning' : 'pass',
            verify_score: issues.length ? 78 : 95,
            verify_summary: issues.length ? `剩余 ${issues.length} 处待确认问题，建议重点抽查。` : '所有核验存疑项均已确认处理完毕。',
            verify_issues: issues, issue_count: issues.length,
            text: bodyText, revision: 'rev-v2', has_doubt_section: /^## 存疑$/m.test(bodyText),
          };
        }
        if (action === 'dismiss_all') {
          issues = [];
          verdict = 'pass';
          score = 95;
        } else {
          issues = issues.filter((_, i) => i !== idx);
          if (!issues.length) { verdict = 'pass'; score = 95; }
        }
        return {
          ok: true, task_id: id, verify_status: 'done', verify_verdict: verdict, verify_score: score,
          verify_summary: issues.length ? `剩余 ${issues.length} 处待确认问题，建议重点抽查。` : '所有核验存疑项均已确认处理完毕。',
          verify_issues: issues, issue_count: issues.length,
        };
      };
      __MOCK__.strip_doubt_section = async (id) => {
        window.__verifyCalls.push([id, 'strip']);
        bodyText = bodyText.replace(/\n*## 存疑[\s\S]*$/, '\n');
        return {ok: true, task_id: id, removed: true, text: bodyText, revision: 'rev-v3', has_doubt_section: false};
      };
      Object.assign(__docs[0], {verify_status: 'done', verify_verdict: 'warning', verify_issue_count: 2});
    });

    await p.evaluate(() => Library.render());
    await p.locator('#readerStripDoubtBtn').waitFor({state: 'visible'});
    await p.locator('#readerVerifyTrigger').click();
    await p.locator('#readerVerifyPanel').waitFor({state: 'visible'});
    assert.equal(await p.locator('.verify-issue-item').count(), 2);

    // 1) Apply first replacement
    await p.locator('.verify-apply-btn').first().click();
    await p.waitForFunction(() => document.querySelectorAll('.verify-issue-item').length === 1);
    assert.match(await p.locator('#readerBody').textContent(), /今天买了淀粉肠和直直木/);

    // 2) Dismiss remaining via dismiss-all
    await p.locator('#verifyDismissAllBtn').click();
    await p.waitForFunction(() => document.querySelectorAll('.verify-issue-item').length === 0);
    assert.match(await p.locator('#readerVerifyTrigger').textContent(), /已核验：准确（95）/);

    // 3) Strip trailing ## 存疑 section
    await p.locator('#readerStripDoubtBtn').click();
    await p.locator('#readerStripDoubtBtn').waitFor({state: 'detached'});
    assert.doesNotMatch(await p.locator('#readerBody').textContent(), /直直木 \[00:25\]/);

    const calls = await p.evaluate(() => window.__verifyCalls);
    assert.deepEqual(calls, [
      ['a', 0, 'apply', '淀粉肠'],
      ['a', -1, 'dismiss_all', ''],
      ['a', 'strip'],
    ]);
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

test('topic rows show the passive tally to the right of titles and only open actions on context request', async () => {
  const p = await open();
  try {
    await p.evaluate(() => {
      const counts = {a: 0, b: 4};
      __docs[0].title = '这是一篇标题很长的测试文章用来确认右侧正字计数按钮绝不会遮挡标题任何文字';
      __docs[0].open_count = counts.a;
      __docs[1].title = '另一篇已反复阅读四次的超长标题文章确认满五笔与超五笔展示清晰';
      __docs[1].open_count = counts.b;
      window.__openCalls = [];
      __MOCK__.record_document_open = async (id) => {
        window.__openCalls.push(id);
        counts[id] = (counts[id] || 0) + 1;
        return {ok: true, task_id: id, open_count: counts[id]};
      };
    });
    await p.evaluate(() => Library.render());

    await p.click('#libFilterToggle');
    await p.click('#libCatalogView [data-view=topic]');
    await p.click('#libFilterToggle');
    const rowA = p.locator('.doc[data-doc-id="a"]');
    const rowB = p.locator('.doc[data-doc-id="b"]');
    const tallyA = rowA.locator('.doc-tally');
    const tallyB = rowB.locator('.doc-tally');

    const titleBox = await rowB.locator('.doc-title').boundingBox();
    const tallyBox = await tallyB.boundingBox();
    assert.ok(tallyBox.x >= titleBox.x + titleBox.width);
    assert.ok(Math.abs(tallyBox.y - titleBox.y) < 2);
    assert.equal(await tallyB.evaluate(node=>node.tagName),'SPAN');

    // Initial strokes: A has 0, B has 4
    assert.equal(await tallyA.getAttribute('data-open-count'), '0');
    assert.equal(await tallyA.locator('.zheng-stroke').count(), 0);
    assert.equal(await tallyB.getAttribute('data-open-count'), '4');
    assert.equal(await tallyB.locator('.zheng-stroke').count(), 4);

    // Clicking B opens it and completes the 5th stroke of 正 (no numeric badge at 5)
    await rowB.locator('.doc-open').click();
    await p.waitForFunction(() => document.querySelector('.doc[data-doc-id="b"] .doc-tally')?.dataset.openCount === '5');
    assert.equal(await tallyB.locator('.zheng-stroke').count(), 5);
    assert.equal(await tallyB.locator('.doc-tally-count').count(), 0);

    // Clicking A opens it and draws stroke 1
    await rowA.locator('.doc-open').click();
    await p.waitForFunction(() => document.querySelector('.doc[data-doc-id="a"] .doc-tally')?.dataset.openCount === '1');
    assert.equal(await tallyA.locator('.zheng-stroke').count(), 1);

    await rowB.locator('.doc-open').click();
    await p.waitForFunction(() => document.querySelector('.doc[data-doc-id="b"] .doc-tally')?.dataset.openCount === '6');
    assert.equal(await tallyB.locator('.zheng-stroke').count(), 1);
    assert.match(await tallyB.getAttribute('title'),/6/);

    await rowA.locator('.doc-open').press('Shift+F10');
    const menu = p.getByRole('menu', {name: '文本操作'});
    await menu.waitFor({state: 'visible'});
    const menuBox = await menu.boundingBox();
    assert.ok(menuBox && menuBox.x >= titleBox.x + titleBox.width - 1);
    assert.equal(await tallyA.getAttribute('data-open-count'), '1');
    assert.deepEqual(await p.evaluate(() => window.__openCalls), ['b', 'a', 'b']);
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

test('library multi-select keeps reader live, supports drag-select, cross-filter persistence, optimistic tags, batch context menu, Delete/Esc shortcuts, export ZIP, clear doubts, and partial-failure delete', async () => {
  const p = await open();
  try {
    await p.evaluate(() => {
      window.__docs = [
        {task_id:'job:1', title:'文稿一', status:'done', has_final:true, has_raw:true, source_path:'1.mp4', source_available:true, updated_at:'2026-11-01 10:00:00', open_count:0, tags:['共有', '独甲', 't1', 't2', 't3', 't4', 't5', 't6', 't7', 't8', 't9'], verify_status:'done', verify_verdict:'warning', verify_issue_count:2},
        {task_id:'job:2', title:'文稿二', status:'done', has_final:true, has_raw:true, source_path:'2.mp4', source_available:true, updated_at:'2026-11-02 10:00:00', open_count:2, tags:['共有']},
        {task_id:'job:3', title:'文稿三', status:'done', has_final:false, has_raw:true, source_path:'', source_available:false, updated_at:'2026-11-03 10:00:00', open_count:0, tags:['独丙']},
        {task_id:'job:4', title:'文稿四（无标签）', status:'done', has_final:true, has_raw:true, source_path:'', source_available:false, updated_at:'2026-11-04 10:00:00', open_count:0, tags:[]},
      ];
      window.__texts = {'job:1':'# 文稿一\n\n正文一内容', 'job:2':'# 文稿二\n\n正文二内容', 'job:3':'# 文稿三\n\n正文三内容', 'job:4':'# 文稿四\n\n正文四内容'};
      window.__batchTagCalls = [];
      window.__batchExportCalls = [];
      window.__batchClearDoubtsCalls = [];
      __MOCK__.get_tag_index = () => [{tag:'共有', count:2}, {tag:'常用建议', count:5}];
      __MOCK__.batch_update_tags = (ids, addTags = [], removeTags = [], replaceTags = null) => {
        window.__batchTagCalls.push({ids, addTags, removeTags, replaceTags});
        const removeSet = new Set(removeTags || []);
        const tagsById = {};
        for (const id of ids) {
          const doc = __docs.find(d => d.task_id === id);
          if (!doc) continue;
          if (Array.isArray(replaceTags)) doc.tags = [...replaceTags];
          else {
            const next = (doc.tags || []).filter(t => !removeSet.has(t));
            for (const t of (addTags || [])) if (!next.includes(t)) next.push(t);
            doc.tags = next;
          }
          tagsById[id] = [...doc.tags];
        }
        return {ok: true, updated: Object.keys(tagsById).length, skipped: 0, tags_by_id: tagsById};
      };
      __MOCK__.batch_clear_doubts = (ids) => {
        window.__batchClearDoubtsCalls.push(ids);
        for (const id of ids) {
          const doc = __docs.find(d => d.task_id === id);
          if (doc) { doc.verify_verdict = 'pass'; doc.verify_issue_count = 0; }
        }
        return {ok: true, updated: 1, stripped: 1, skipped: 0, updated_ids: [ids[0]]};
      };
      __MOCK__.pick_save_file = () => ({ok: true, path: 'C:\\tmp\\selected.zip'});
      __MOCK__.export_documents_zip = (ids, path, plain) => {
        window.__batchExportCalls.push({ids, path, plain});
        return {ok: true, count: ids.length, path};
      };
    });
    await p.evaluate(() => Library.render());
    await p.waitForSelector('.doc[data-doc-id="job:1"]');

    // Normal mode has no checkboxes
    assert.equal(await p.locator('.doc-check-input').count(), 0);

    // Ctrl+Click enters full-width multi-select manager (horizontal rows default, reader closed until requested)
    await p.locator('.doc[data-doc-id="job:3"]').click({modifiers: ['Control']});
    await p.waitForSelector('#libBatchDock:not([hidden])');
    assert.equal(await p.locator('#page-library .lib').getAttribute('data-select-layout'), 'rows');
    assert.equal(await p.locator('#readerBody').isHidden(), true);
    assert.equal(await p.locator('.doc-check-input:checked').count(), 1);
    assert.equal(await p.locator('#libDockDeleteBtn').isEnabled(), true);

    // Multi-select collapses multi-line tag walls into one compact count chip
    assert.equal(await p.locator('.doc[data-doc-id="job:1"] .doc-tag').count(), 1);
    assert.equal(await p.locator('.doc[data-doc-id="job:1"] .doc-tag-summary').textContent(), '11 标签');

    // Switch to Card Grid layout and back to Rows cleanly
    await p.locator('#libSelectLayoutToggle [data-select-layout="cards"]').click();
    assert.equal(await p.locator('#page-library .lib').getAttribute('data-select-layout'), 'cards');
    await p.locator('#libSelectLayoutToggle [data-select-layout="rows"]').click();
    assert.equal(await p.locator('#page-library .lib').getAttribute('data-select-layout'), 'rows');

    // Clicking row body when preview is closed toggles selection directly; clicking preview button opens right reader WITHOUT changing selection
    await p.locator('.doc[data-doc-id="job:2"] .doc-preview-btn').click();
    await p.waitForFunction(() => document.querySelector('#readerBody')?.textContent?.includes('正文二内容'));
    assert.equal(await p.locator('#readerBody').isVisible(), true);
    assert.equal(await p.locator('.doc[data-doc-id="job:2"]').evaluate(el => el.classList.contains('is-previewing')), true);
    assert.equal(await p.locator('.doc[data-doc-id="job:2"] .doc-check-input').isChecked(), false);
    assert.equal(await p.locator('.doc-check-input:checked').count(), 1);

    // Close preview returns to full-width manager; clicking row body now toggles check directly
    await p.locator('#libPreviewClose').click();
    assert.equal(await p.locator('#readerBody').isHidden(), true);
    await p.locator('.doc[data-doc-id="job:4"] .doc-open').click();
    assert.equal(await p.locator('.doc[data-doc-id="job:4"] .doc-check-input').isChecked(), true);
    await p.locator('.doc[data-doc-id="job:4"] .doc-open').click();
    assert.equal(await p.locator('.doc[data-doc-id="job:4"] .doc-check-input').isChecked(), false);

    // Pointer drag-select across checkboxes checks contiguous range smoothly
    const box4 = await p.locator('.doc[data-doc-id="job:4"] .doc-check').boundingBox();
    const box2 = await p.locator('.doc[data-doc-id="job:2"] .doc-check').boundingBox();
    await p.mouse.move(box4.x + box4.width / 2, box4.y + box4.height / 2);
    await p.mouse.down();
    await p.mouse.move(box2.x + box2.width / 2, box2.y + box2.height / 2, {steps: 6});
    await p.mouse.up();
    assert.equal(await p.locator('.doc[data-doc-id="job:4"] .doc-check-input').isChecked(), true);
    assert.equal(await p.locator('.doc[data-doc-id="job:3"] .doc-check-input').isChecked(), true);
    assert.equal(await p.locator('.doc[data-doc-id="job:2"] .doc-check-input').isChecked(), true);

    // Cross-filter persistence: switching tag filter keeps off-filter selections & shows hidden badge
    await p.locator('#libTagFilter').selectOption('共有');
    await p.waitForFunction(() => document.querySelectorAll('.doc').length === 2);
    assert.equal(await p.locator('#libSelCount').textContent(), '已选 3 篇');
    assert.equal(await p.locator('#libSelHiddenPill').isVisible(), true);
    assert.match(await p.locator('#libSelHiddenPill').textContent(), /含筛选外 2/);

    // Check job:1 under the tag filter too -> total selected becomes 4 across filters
    await p.locator('.doc[data-doc-id="job:1"] .doc-check-input').click();
    assert.equal(await p.locator('#libSelCount').textContent(), '已选 4 篇');

    // Quick-filter "已选" shows all 4 selected docs across filters; "存疑" shows only job:1; then back to "全部"
    await p.locator('#libSelHiddenPill').click();
    await p.waitForFunction(() => document.querySelectorAll('.doc').length === 4);
    await p.locator('#libTagFilter').selectOption('');
    await p.locator('#libQuickFilters [data-quick-filter="doubt"]').click();
    await p.waitForFunction(() => document.querySelectorAll('.doc').length === 1);
    assert.equal(await p.locator('.doc').first().getAttribute('data-doc-id'), 'job:1');
    await p.locator('#libQuickFilters [data-quick-filter="all"]').click();
    await p.waitForFunction(() => document.querySelectorAll('.doc').length === 4);

    // Open Tags popover from dock -> partial tags capped at 8 + toggle button; optimistic non-blocking edits
    await p.locator('.doc[data-doc-id="job:4"] .doc-check-input').click(); // leave 3 checked (job:1, job:2, job:3)
    await p.locator('#libDockTagsBtn').click();
    await p.waitForSelector('#libBatchPopover[data-popover="tags"]:not([hidden])');
    assert.equal(await p.locator('.lib-batch-tag-partial').count(), 8);
    await p.locator('#libBatchTogglePartialTags').click();
    assert.ok(await p.locator('.lib-batch-tag-partial').count() > 8);

    // Batch add tag via input + Enter, then immediate partial promote (+) without blocking
    await p.locator('#libBatchTagInput').fill('批量新标签, 运营');
    await p.locator('#libBatchTagInput').press('Enter');
    await p.locator('.lib-batch-tag-partial', {hasText: '独甲'}).locator('.lib-batch-tag-promote').click();
    await p.waitForFunction(() => window.__batchTagCalls.length === 2);
    assert.deepEqual(await p.evaluate(() => window.__batchTagCalls[0].addTags), ['批量新标签', '运营']);
    assert.deepEqual(await p.evaluate(() => window.__batchTagCalls[1].addTags), ['独甲']);

    // First Escape closes popover without exiting multi-select
    await p.keyboard.press('Escape');
    assert.equal(await p.locator('#libBatchPopover').isHidden(), true);
    assert.equal(await p.locator('#libBatchDock').isVisible(), true);

    // Right-click on checked row opens batch context menu; right-click on unchecked row offers "加入已选"
    await p.locator('.doc[data-doc-id="job:1"]').click({button: 'right'});
    const batchMenu = p.getByRole('menu', {name: '批量文本操作'});
    await batchMenu.waitFor({state: 'visible'});
    assert.equal(await batchMenu.locator('[data-act="batch-delete"]').isVisible(), true);
    assert.equal(await batchMenu.locator('[data-act="single-doc-menu"]').isVisible(), true);
    await p.keyboard.press('Escape');
    await p.locator('.doc[data-doc-id="job:4"]').click({button: 'right'});
    const singleMenu = p.getByRole('menu', {name: '文本操作'});
    await singleMenu.waitFor({state: 'visible'});
    assert.equal(await singleMenu.locator('[data-act="add-to-selection"]').isVisible(), true);
    await p.keyboard.press('Escape');

    // Batch export selected ZIP exports ONLY selected IDs (uncheck job:3 -> 2 selected)
    await p.locator('.doc[data-doc-id="job:3"] .doc-check-input').click();
    assert.equal(await p.locator('.doc-check-input:checked').count(), 2);
    await p.locator('#libBatchExportBtn').click();
    await p.locator('#batchExportConfirm').click();
    await p.waitForFunction(() => window.__batchExportCalls.length === 1);
    assert.equal(await p.evaluate(() => window.__batchExportCalls[0].ids.length), 2);

    // Batch clear doubts
    await p.click('#libDockMoreBtn');
    await p.locator('#libBatchClearDoubtsBtn').click();
    await p.waitForFunction(() => window.__batchClearDoubtsCalls.length === 1);

    // The single dock delete button opens the delete popover; partial deletion failure keeps ONLY the failed doc checked
    await p.evaluate(() => {
      __MOCK__.delete_texts = (ids) => {
        __docs = __docs.filter(d => d.task_id !== 'job:2');
        return {ok: false, removed: ['job:2'], error: '部分文件被占用'};
      };
    });
    await p.locator('#libDockDeleteBtn').click();
    await p.waitForSelector('#libBatchPopover[data-popover="delete"]:not([hidden])');
    await p.locator('#libBatchDeleteBtn').click();
    await p.locator('#dlgOk').click();
    await p.waitForFunction(() => document.querySelectorAll('.doc').length === 3);
    assert.equal(await p.locator('.doc[data-doc-id="job:1"] .doc-check-input').isChecked(), true);
    assert.equal(await p.locator('.doc-check-input:checked').count(), 1);

    // Escape exits multi-select cleanly and restores reader
    await p.locator('#docList .doc-open').first().focus();
    await p.keyboard.press('Escape');
    assert.equal(await p.locator('#libBatchDock').isHidden(), true);
    assert.equal(await p.locator('#readerBody').isVisible(), true);
    assert.equal(await p.locator('.doc-check-input').count(), 0);
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

test('flagged documents are reviewed before AI submission and only checked IDs are sent', async () => {
  const p = await open();
  try {
    await p.evaluate(() => {
      Object.assign(__docs[0], {verify_status:'done', verify_verdict:'warning'});
      __docs[1].asr_low_confidence = true;
      __docs.push(
        {task_id:'c', title:'<img src=x onerror=alert(1)>', status:'done', agent_fidelity_fallback:true},
        {task_id:'d', title:'无需重整', status:'done'},
        {task_id:'e', title:'未完成', status:'running', asr_low_confidence:true},
      );
      window.__reorgCalls = [];
      __MOCK__.batch_agent_translate = (ids, level) => {
        __reorgCalls.push({ids, level});
        return {ok:true, run_id:'fixture-batch', count:ids.length};
      };
      __MOCK__.get_batch_agent_status = () => ({run_id:'fixture-batch', running:true});
      Library.render();
    });
    const opener = p.locator('#libReorgAlertsBtn'), list = p.locator('#libReorgList');
    await opener.click();
    await p.click('#libReviewBatch');
    assert.equal(await list.locator('input:checked').count(), 3);
    assert.equal(await list.locator('img').count(), 0);
    assert.match(await list.innerText(), /<img src=x/);
    await p.keyboard.press('Escape');
    assert(await opener.evaluate(b => b === document.activeElement));
    await opener.click();
    await p.click('#libReviewBatch');
    await p.click('#dlgCancel');
    assert.deepEqual(await p.evaluate(() => __reorgCalls), []);
    await opener.click();
    await p.click('#libReviewBatch');
    const submit = p.locator('#libReorgConfirm');
    await p.click('#libReorgToggle');
    assert(await submit.isDisabled());
    await p.click('#libReorgToggle');
    await list.locator('label').filter({hasText:'文本甲'}).click();
    await list.locator('label').filter({hasText:'<img'}).click();
    assert.equal(await submit.innerText(), '重整 1 篇');
    await submit.click();
    assert.deepEqual(await p.evaluate(() => __reorgCalls), [{ids:['b'], level:''}]);
    assert(await list.isHidden());
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

test('library command groups follow the active document, mode and page', async () => {
  const p = await open({nativeChrome:true});
  try {
    const visible = selector => p.locator(selector).isVisible();
    assert(await visible('#libraryCommands #libSearch'));
    assert(await visible('#libList #toggleLibSelect'));
    assert(!await visible('#libList #openLibraryCleaner'));
    assert(await visible('#libList #libFilterToggle'));
    assert(await visible('#libraryCommands #copyReaderBtn'));
    await p.click('#readerPlaySource');
    await p.waitForFunction(() => __fixtureCalls.includes('play_media'));
    await doc(p,'b').click();
    await p.waitForSelector('#readerPlaySource', {state:'hidden'});
    await p.click('#editReaderBtn');
    assert(await visible('#libraryCommands #saveReaderBtn'));
    assert(!await visible('#copyReaderBtn'));
    await p.click('#cancelReaderBtn');
    await p.click('#toggleLibSelect');
    assert(!await visible('#editReaderBtn'));
    assert(await visible('#libraryCommands #libSelPreviewToggle'));
    assert(await visible('#libList #openLibraryCleaner'));
    await p.click('#libSelPreviewToggle');
    assert(await visible('#libraryCommands #copyReaderBtn'));
    await p.click('#libPreviewClose');
    await p.click('#toggleLibSelect');
    await p.setViewportSize({width:560,height:540});
    await p.click('#readerBack');
    await doc(p,'a').click();
    await p.waitForSelector('#readerBack');
    assert(!await visible('#libSearch'));
    const commands = await p.locator('#libraryCommands').boundingBox();
    const chrome = await p.locator('#windowChrome').boundingBox();
    assert(commands.y >= chrome.y + chrome.height);
    await p.keyboard.press('Control+k');
    await p.waitForSelector('#libSearch:focus');
    await p.click('[data-page=workbench]');
    assert(!await visible('#libraryCommands'));
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

test('library search commands and double-click focus leave the reader and window controls usable', async () => {
  const p = await open({nativeChrome:true});
  try {
    const body = p.locator('#readerBody');
    assert(await p.locator('#libFacets').isHidden());
    await p.click('#libFilterToggle');
    assert(await p.locator('#libFacets').isVisible());
    await p.keyboard.press('Escape');
    assert(await p.locator('#libFacets').isHidden());
    await body.dblclick({position:{x:6,y:8}});
    assert(await p.locator('#libList').isHidden());
    assert(await p.locator('.sidebar').isHidden());
    assert(await p.locator('#readerExitFocus').isVisible());
    assert(await p.locator('#windowChrome').isVisible());
    await p.keyboard.press('Escape');
    assert(await p.locator('#libList').isVisible());
    await p.keyboard.press('Control+p');
    await p.fill('#commandQuery','专注');
    await p.keyboard.press('Enter');
    assert(await p.locator('.sidebar').isHidden());
    await p.keyboard.press('Control+k');
    await p.waitForSelector('#libSearch:focus');
    await p.keyboard.press('Control+p');
    await p.fill('#commandQuery','批量清理');
    await p.keyboard.press('Enter');
    await p.waitForSelector('#libraryCleaner');
    await p.keyboard.press('Escape');
    assert(await p.locator('.sidebar').isVisible());
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

test('changing a search query drops stale hit previews before the new query resolves', async () => {
  const p = await open();
  try {
    await p.evaluate(() => {
      __MOCK__.search_documents = query => {
        if (query === 'alpha') {
          return {
            ok: true, total: 1, has_more: false,
            items: [{
              task_id: 'a', metadata_match: false, has_more_matches: false,
              matches: [{ tab: 'final', version_id: '', version_label: '', snippet: '命中 alpha 片段', start: 0, end: 5, match_start: 3, match_end: 8 }],
            }],
          };
        }
        return new Promise(resolve => { window.__failBeta = () => resolve({ ok: false, message: 'search failed' }); });
      };
    });
    await p.fill('#libSearch', 'alpha');
    await p.waitForSelector('.doc-hit mark');
    assert.equal(await p.locator('.doc-hit mark').first().textContent(), 'alpha');
    await p.fill('#libSearch', 'beta');
    await p.click('#libFilterToggle');
    await p.selectOption('#libSort', 'oldest');
    assert.deepEqual(await p.locator('.doc-hit mark').allTextContents(), []);
    await p.waitForFunction(() => typeof window.__failBeta === 'function');
    await p.evaluate(() => window.__failBeta());
    await p.waitForSelector('#libRetry:not([hidden])');
    assert.deepEqual(await p.locator('.doc-hit mark').allTextContents(), []);
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

test('conflict merge dialog ignores a detached editor safely', async () => {
  const p = await open();
  try {
    await p.evaluate(() => {
      __MOCK__.update_reader_text = () => ({ ok: false, code: 'revision_conflict', error: '文本已被更新' });
      __MOCK__.get_reader = (id, tab) => ({ ok: true, tab, text: '# 后台新稿', revision: 'rev-newer' });
    });
    await p.click('#editReaderBtn');
    await p.fill('.reader-editor', '# 本地草稿');
    await p.click('#saveReaderBtn');
    await p.getByRole('button', { name: '查看最新稿', exact: true }).click();
    await p.waitForSelector('#mergeReaderDraft');
    await p.evaluate(() => document.querySelector('#readerBody .reader-editor')?.remove());
    await p.click('#mergeReaderDraft');
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

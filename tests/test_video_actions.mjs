// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
// Local UI contracts: no real media files are opened or deleted by these fixtures.
import assert from 'node:assert/strict';
import {before,after,test} from 'node:test';
import {chromium} from 'playwright';
import path from 'node:path';
import {pathToFileURL} from 'node:url';
import installMock from './ui_fixture.cjs';
const root=path.resolve(import.meta.dirname,'..');
let browser;
before(async()=>{browser=await chromium.launch({headless:true});});
after(async()=>{await browser?.close();});
async function open(options={},size={width:1280,height:800}){
  const page=await browser.newPage({viewport:size});page.setDefaultTimeout(5000);page.errors=[];
  page.on('pageerror',error=>page.errors.push(error.message));
  await page.addInitScript(installMock,options);
  await page.route('http://127.0.0.1:18765/v1/media/**',route=>route.fulfill({status:404,body:'fixture only'}));
  await page.goto(pathToFileURL(path.join(root,'app/webview_ui/index.html')).href);
  await page.waitForSelector('.nav-row[data-page="videos"]');
  await page.evaluate(()=>switchView('videos'));await page.waitForSelector('.video-card');return page;
}
const calls=(page,name)=>page.evaluate(name=>__fixtureCalls.filter(call=>call===name).length,name);
const card=page=>page.locator('.video-card[data-video-id="download:one"]');
async function confirmDialog(page){
  await card(page).click({button:'right'});await page.getByRole('menuitem',{name:'删除视频',exact:true}).click();
  await page.locator('#videoDeleteConfirm').waitFor();
}
test('video right click opens an accessible menu, fills row width, and location action uses only the media id',async()=>{
  const page=await open();try{
    await card(page).click({button:'right'});assert(await page.getByRole('menu',{name:'视频操作',exact:true}).isVisible());
    assert.equal(await calls(page,'get_video_preview'),0);
    // Verify full-row hover/click hit area inside menu-list (regression test for narrow button hit bug).
    const hitAreaOk=await page.evaluate(()=>{
      const menu=document.querySelector('.video-context-menu');
      const items=[...menu.querySelectorAll('.ctx-item')];
      const menuWidth=menu.getBoundingClientRect().width;
      return items.length>=4 && items.every(btn=>btn.getBoundingClientRect().width>=menuWidth-18);
    });
    assert.equal(hitAreaOk,true,'every video context menu item fills the menu width');
    await page.getByRole('menuitem',{name:'打开所在位置',exact:true}).click();
    await page.waitForFunction(()=>__fixtureCalls.includes('open_video_location'));
    assert.equal(await page.locator('.video-context-menu').count(),0);
    assert.deepEqual(await page.evaluate(()=>__fixtureCallArgs.filter(call=>call[0]==='open_video_location')),[['open_video_location','download:one']]);
    assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});
test('video menu supports keyboard navigation, escape, outside clicks and page departure',async()=>{
  const page=await open({}, {width:560,height:500});try{
    const anchor=card(page).locator('.video-cover');await anchor.focus();await page.keyboard.press('Shift+F10');
    assert.equal(await page.evaluate(()=>document.activeElement.textContent),'播放视频');
    await page.keyboard.press('End');assert.equal(await page.evaluate(()=>document.activeElement.textContent),'删除视频');
    await page.keyboard.press('Home');assert.equal(await page.evaluate(()=>document.activeElement.textContent),'播放视频');
    await page.keyboard.press('End');await page.keyboard.press('Escape');assert.equal(await page.locator('.video-context-menu').count(),0);assert(await anchor.evaluate(node=>node===document.activeElement));
    await anchor.click({button:'right'});const box=await page.locator('.video-context-menu').boundingBox();assert(box.x>=0&&box.y>=0&&box.x+box.width<=560&&box.y+box.height<=500);
    await page.keyboard.press('Tab');assert.equal(await page.locator('.video-context-menu').count(),0);
    await anchor.click({button:'right'});await page.locator('#pageTitle').click();assert.equal(await page.locator('.video-context-menu').count(),0);
    await anchor.click({button:'right'});await page.evaluate(()=>switchView('workbench'));await page.waitForFunction(()=>!document.querySelector('.video-context-menu'));
    assert.equal(await calls(page,'delete_video'),0);assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});
test('read a matching transcript directly from a video and return to the same button',async()=>{
  const videoItems=Array.from({length:15},(_,i)=>({
    id:'video:'+i,title:'同名素材',available:true,task_ids:i===9?['dl:9','job:1','job:2']:['job:1'],
  }));
  const page=await open({videoItems},{width:560,height:500});try{
    const read=page.locator('.video-read');
    assert.equal(await read.count(),1,'download-only or unfinished jobs do not offer Read');
    assert.equal(await read.evaluate(el=>el.closest('.video-card').dataset.videoId),'video:9');
    await read.evaluate(el=>el.scrollIntoView({block:'center'}));
    const scroll=await page.locator('#videoGrid').evaluate(grid=>grid.scrollTop);
    assert(scroll>0);
    await read.click();
    await page.waitForFunction(()=>AppState.currentView==='library' && Library.currentTaskId()==='job:2');
    assert.equal(await calls(page,'get_video_preview'),0);
    await page.locator('#materialBack').click();
    await page.waitForSelector('.video-read:focus');
    assert.equal(await page.locator('#videoGrid').evaluate(grid=>grid.scrollTop),scroll);
    await page.keyboard.press('Enter');
    await page.waitForFunction(()=>AppState.currentView==='library' && Library.currentTaskId()==='job:2');
    assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});
test('video shortcut tracks text availability without changing the cover or intercepting playback',async()=>{
  const page=await open();try{
    const video=page.locator('.video-card[data-video-id="download:two"]');
    const wrap=video.locator('.video-cover-wrap');
    await video.locator('.video-cover img.is-loaded').waitFor();
    const size=()=>wrap.evaluate(el=>[el.clientWidth,el.clientHeight]);
    const before=await size();
    await page.evaluate(()=>{
      const original=__MOCK__.get_downloaded_videos;
      __MOCK__.get_downloaded_videos=async()=>{
        const result=await original();
        result.items[1].task_ids=['job:0'];
        return result;
      };
    });
    await page.click('#refreshVideos');
    const read=video.locator('.video-read');
    await read.waitFor();
    await video.locator('.video-cover img.is-loaded').waitFor();
    await wrap.hover();
    await page.waitForFunction(()=>getComputedStyle(document.querySelector('.video-read')).opacity==='1');
    assert.deepEqual(await size(),before);
    await read.focus();
    await page.keyboard.press('Shift+F10');
    await page.getByRole('menuitem',{name:'查看转写结果',exact:true}).waitFor();
    await page.keyboard.press('Escape');
    assert.ok(await read.evaluate(node=>node===document.activeElement));
    await page.evaluate(()=>{
      Object.assign(AppState.tasks.find(task=>task.task_id==='job:0'),{raw_path:'',final_path:''});
      Videos.refreshLight();
    });
    await read.waitFor({state:'detached'});
    await video.click({button:'right'});
    assert.equal(await page.getByRole('menuitem',{name:'查看转写结果',exact:true}).count(),0);
    await page.keyboard.press('Escape');
    await video.locator('.video-cover').click();await page.waitForSelector('video');
    assert.equal(await calls(page,'get_video_preview'),1);
    assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});
test('unrelated completed jobs keep the current video menu, covers and focus',async()=>{
  const page=await open();try{
    await card(page).click({button:'right'});
    const first = page.getByRole('menuitem',{name:'播放视频', exact:true});
    const original=await first.elementHandle();
    const count=await calls(page,'get_downloaded_videos');
    await page.evaluate(()=>{
      AppState.tasks.push({task_id:'job:unlinked',kind:'transcription',status:'done',raw_path:'raw.md'});
      Videos.refreshLight();
    });
    await page.waitForFunction(n=>__fixtureCalls.filter(name=>name==='get_downloaded_videos').length>n,count);
    await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>resolve())));
    assert.ok(await original.evaluate(node=>node===document.activeElement));
    assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});

test('queued videos route to the active task and do not offer duplicate transcription or empty text',async()=>{
  const videoItems=[{id:'download:one',title:'一段访谈',available:true,deletable:false,task_ids:['job:0','job:2']}];
  const page=await open({videoItems});try{
    await page.evaluate(()=>{
      Object.assign(AppState.tasks.find(t=>t.task_id==='job:0'),{status:'running',raw_path:'',final_path:''});
      Object.assign(AppState.tasks.find(t=>t.task_id==='job:2'),{status:'failed',raw_path:'',final_path:''});
    });
    await card(page).click({button:'right'});
    assert.equal(await page.getByRole('menuitem',{name:/开始转写|重新转写|查看转写结果/}).count(),0);
    await page.getByRole('menuitem',{name:'查看任务',exact:true}).click();
    assert.deepEqual(await page.evaluate(()=>[...AppState.selected]),['job:0']);
    assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});

for(const retry of [false,true]) test((retry?'repeat':'first')+' transcription submits once, then opens the created task from its receipt', async()=>{
  const videoItems=[{id:'download:one',title:'同名访谈',available:true,deletable:true,task_ids:retry?['job:2']:[]}];
  const page=await open({videoItems});try{
    await page.evaluate(()=>{
      const created={task_id:'job:abcdef012345',kind:'transcription',status:'queued',display_title:'同名访谈'};
      const tasks=[...AppState.tasks,created];
      window.submissions=[];
      for (const method of ['transcribe_video','retranscribe_tasks']) {
        __MOCK__[method]=(...args)=>new Promise(resolve=>{
          submissions.push([method,...args]);
          window.finish=()=>resolve(method==='transcribe_video'
            ? {ok:true,created:[created.task_id],tasks} : {ok:true,created:['abcdef012345']});
        });
      }
      __MOCK__.get_tasks=()=>tasks;
    });
    await card(page).click({button:'right'});
    await page.getByRole('menuitem',{name:retry?'重新转写':'开始转写',exact:true}).click();
    await card(page).locator('.video-cover[aria-busy=true]').waitFor();
    await card(page).click({button:'right'});
    assert.ok(await page.getByRole('menuitem',{name:'正在提交…',exact:true}).isDisabled());
    await page.keyboard.press('Escape');
    await page.evaluate(()=>window.finish());
    await page.getByRole('button',{name:'查看任务',exact:true}).click();
    await page.waitForFunction(()=>AppState.currentView==='workbench');
    assert.deepEqual(await page.evaluate(()=>[...AppState.selected]),['job:abcdef012345']);
    assert.deepEqual(await page.evaluate(()=>submissions),
      retry?[['retranscribe_tasks',['job:2'],'default','']]:[['transcribe_video','download:one']]);
    assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});

test('video deletion always asks for confirmation and cancel preserves the card',async()=>{
  const page=await open({settings:{confirm_delete:false}});try{
    await confirmDialog(page);assert.equal(await calls(page,'delete_video'),0);
    assert.match(await page.locator('.video-delete-note').textContent(),/保留.*文本/);
    await page.locator('#videoDeleteCancel').click();assert.equal(await page.locator('.modal').count(),0);assert(await card(page).isVisible());assert.equal(await calls(page,'delete_video'),0);
    assert(await card(page).locator('.video-cover').evaluate(node=>node===document.activeElement));assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});
test('confirmed deletion is single flight and removes only the chosen card',async()=>{
  const page=await open({deleteVideoDelay:100});try{
    await confirmDialog(page);
    await page.evaluate(()=>{const original=__MOCK__.delete_video;__MOCK__.delete_video=id=>{window.__releasedBeforeDelete=!document.querySelector('video');return original(id);};});
    await page.locator('#videoDeleteConfirm').evaluate(node=>{node.click();node.click();});
    await page.waitForFunction(()=>!document.querySelector('.video-card[data-video-id="download:one"]'));
    assert.equal(await calls(page,'delete_video'),1);assert.equal(await page.locator('.video-card').count(),1);assert.equal(await page.locator('.modal').count(),0);
    assert(await page.evaluate(()=>__releasedBeforeDelete));assert.equal(await page.getByRole('status').filter({hasText:'视频已删除'}).count(),1);
    assert.deepEqual(await page.evaluate(()=>__fixtureCallArgs.filter(call=>call[0]==='delete_video')),[['delete_video','download:one']]);assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});
test('delete failures preserve the media and allow a later retry; open errors are concise',async()=>{
  const page=await open({deleteVideoFail:true,openVideoFail:true});try{
    await card(page).click({button:'right'});await page.getByRole('menuitem',{name:'打开所在位置',exact:true}).click();await page.locator('#toast.err').waitFor();
    assert.notEqual(await page.locator('#toast').textContent(),'');await confirmDialog(page);await page.locator('#videoDeleteConfirm').click();
    await page.waitForFunction(()=>document.querySelector('.video-delete-error').textContent.length>0);
    assert(await card(page).isVisible());assert.equal(await page.locator('#videoDeleteConfirm').isDisabled(),false);assert.equal(await calls(page,'delete_video'),1);
    await page.keyboard.press('Escape');assert.equal(await page.locator('.modal').count(),0);assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});
test('active video protection disables deletion while imported media uses explicit removal wording',async()=>{
  const items=[
    {id:'active',title:'转写中的视频',available:true,deletable:false,delete_label:'删除视频',deletion_note:'视频正在转写，任务结束后再删除。'},
    {id:'imported',title:'手动导入',available:true,deletable:true,delete_label:'从视频库移除',deletion_note:'仅从视频库移除记录，保留原文件、转写任务与文本结果。'},
    {id:'missing',title:'文件已清理',available:false,deletable:true,delete_label:'移除记录',deletion_note:'文件已不存在，仅移除记录，保留转写任务与文本结果。'},
  ];
  const page=await open({videoItems:items});try{
    assert.equal(await page.locator('#videoAvailabilityFilter').count(),0);
    assert.equal(await page.locator('#videoBatchToggle').count(),0);
    assert.equal(await page.locator('.video-card').count(),2,'only playable videos are shown on the video wall');
    await page.locator('.video-card').nth(0).click({button:'right'});assert(await page.getByRole('menuitem',{name:'删除视频',exact:true}).isDisabled());assert(await page.getByText('视频正在转写，任务结束后再删除。',{exact:true}).isVisible());await page.keyboard.press('Escape');
    await page.locator('.video-card').nth(1).click({button:'right'});await page.getByRole('menuitem',{name:'从视频库移除',exact:true}).click();assert.equal(await page.locator('#modalTitle').textContent(),'从视频库移除');assert.match(await page.locator('.video-delete-note').textContent(),/保留原文件/);await page.keyboard.press('Escape');
    assert.equal(await calls(page,'delete_video'),0);assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});
test('external media removal releases an open player and leaving the page releases playback',async()=>{
  const page=await open();try{
    await card(page).locator('.video-cover').click();await page.waitForSelector('video');await page.evaluate(()=>window.__heldVideo=document.querySelector('video'));
    await page.evaluate(async()=>{await __MOCK__.delete_video('download:one');Videos.refreshLight();});
    await page.waitForFunction(()=>!document.querySelector('video'));assert(await page.evaluate(()=>__heldVideo.paused&&__heldVideo.getAttribute('src')===null));assert.equal(await card(page).count(),0);
    await page.locator('.video-cover').first().click();await page.waitForSelector('video');await page.evaluate(()=>{window.__heldVideo=document.querySelector('video');switchView('library');});
    await page.waitForFunction(()=>!document.querySelector('video'));assert(await page.evaluate(()=>__heldVideo.paused&&__heldVideo.getAttribute('src')===null));assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});
test('a stale refresh cannot resurrect a deleted card or open a late delete modal on another page',async()=>{
  const page=await open();try{
    await page.evaluate(()=>{const original=__MOCK__.get_downloaded_videos;let first=true;__MOCK__.get_downloaded_videos=async()=>{const result=await original();if(first){first=false;const snapshot=structuredClone(result);await new Promise(resolve=>window.__resolveStaleRefresh=resolve);window.__staleRefreshDelivered=true;return snapshot;}return result;};});
    await page.locator('#refreshVideos').click();await page.waitForFunction(()=>typeof __resolveStaleRefresh==='function');await confirmDialog(page);await page.locator('#videoDeleteConfirm').click();
    await page.waitForFunction(()=>!document.querySelector('.video-card[data-video-id="download:one"]'));await page.evaluate(()=>__resolveStaleRefresh());await page.waitForFunction(()=>__staleRefreshDelivered);assert.equal(await card(page).count(),0);assert.equal(await page.locator('.modal').count(),0);
    await page.locator('.video-cover').first().click({button:'right'});await page.getByRole('menuitem',{name:'删除视频',exact:true}).click();
    await page.evaluate(()=>{const original=__MOCK__.delete_video;__MOCK__.delete_video=async id=>{await new Promise(resolve=>setTimeout(resolve,100));return original(id);};});
    await page.locator('#videoDeleteConfirm').click();await page.keyboard.press('Escape');await page.evaluate(()=>switchView('workbench'));await page.waitForTimeout(180);assert.equal(await page.locator('.modal').count(),0);assert.equal(await page.locator('.video-context-menu').count(),0);assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});

// 先生 2026-10-23 视频页视觉整改：混合比例瀑布流＋悬停信息层＋播放器去遮挡。
test('mixed aspect covers render at natural ratios in a masonry flow',async()=>{
  const page=await open();try{
    const gridStyle=await page.locator('#videoGrid').evaluate(node=>getComputedStyle(node));
    assert.equal(gridStyle.display,'flex','视频墙为列容器');
    const cols=await page.locator('#videoGrid .video-col').count();
    assert.ok(cols>=2,'至少两列填充');
    const ratios=await page.evaluate(()=>{
      const read=selector=>{
        const img=document.querySelector(selector);
        if(!img||!img.naturalWidth) return null;
        return {natural:img.naturalWidth/img.naturalHeight, rendered:img.clientWidth/img.clientHeight};
      };
      return {vertical:read('.video-card[data-video-id="download:one"] img'), horizontal:read('.video-card[data-video-id="download:two"] img')};
    });
    assert.ok(ratios.vertical&&Math.abs(ratios.vertical.rendered-ratios.vertical.natural)<0.05,'竖屏封面保留自然比例');
    assert.ok(ratios.horizontal&&Math.abs(ratios.horizontal.rendered-ratios.horizontal.natural)<0.05,'横屏封面保留自然比例');
    const heights=await page.evaluate(()=>({
      vertical:document.querySelector('.video-card[data-video-id="download:one"] img').clientHeight,
      horizontal:document.querySelector('.video-card[data-video-id="download:two"] img').clientHeight,
    }));
    assert.ok(heights.vertical>heights.horizontal*1.4,'竖屏卡片显著高于横屏（瀑布流有落差）');
    assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});
test('portrait cover playback stays in the first visible area of narrow and short windows',async()=>{
  for(const size of [{width:560,height:500},{width:960,height:500}]){
    const page=await open({nativeChrome:true,scale:size.width===560?1.3:1},size);try{
      await page.waitForFunction(()=>document.querySelector('.video-card .video-cover img')?.naturalWidth>0);
      const visible=await page.locator('.video-card').first().evaluate(card=>{
        const grid=card.closest('#videoGrid').getBoundingClientRect();
        const play=card.querySelector('.video-play').getBoundingClientRect();
        return play.top>=grid.top&&play.bottom<=grid.bottom&&play.left>=grid.left&&play.right<=grid.right;
      });
      assert(visible,`playback must be visible at ${size.width}x${size.height}`);
      assert.deepEqual(page.errors,[]);
    }finally{await page.close();}
  }
});
test('a single portrait keeps play and duration visible even when its only column fills the window',async()=>{
  const page=await open();try{
    await page.evaluate(()=>{
      const original=__MOCK__.get_downloaded_videos;
      __MOCK__.get_downloaded_videos=async()=>{
        const result=await original();
        return {...result,items:result.items.slice(0,1)};
      };
    });
    await page.click('#refreshVideos');
    await page.waitForSelector('.video-col:only-child .video-cover img.is-loaded');
    for (const size of [{width:1272,height:774},{width:960,height:650},{width:560,height:500}]) {
      await page.setViewportSize(size);
      const layout=await card(page).evaluate(node=>{
        const frame=node.closest('.video-grid').getBoundingClientRect();
        return {
          fit:getComputedStyle(node.querySelector('.video-cover img')).objectFit,
          inside:['.video-play','.video-duration'].every(selector=>{
            const r=node.querySelector(selector).getBoundingClientRect();
            return r.top>=frame.top && r.bottom<=frame.bottom;
          })
        };
      });
      assert.deepEqual(layout,{fit:'contain',inside:true});
    }
    assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});
test('masonry scrolls vertically and never horizontally when overflowing',async()=>{
  const vertical='data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAADwAAABpCAAAAABD1B/qAAAAf0lEQVR4nGNgYOHgERSVlFNS09Y3trBxcPX0DQqLik9OzykoqaxtbO3qmzR99vwlK9Zs3Lpz36Fjp89fvnHnwdOXbz99+/WfYVTzqOZRzaOaRzWPah7VPKp5VPOo5lHNo5pHNY9qHtU8qnlU86jmUc2jmkc1j2oe1TyqeZBqBgBmATaCT64IVgAAAABJRU5ErkJggg==';
  const horizontal='data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAKAAAABaCAAAAAAarQKOAAABKElEQVR4nO3O4SpDAQCA0SvSRIsmTZOIRLSsSUSLSEQiWSSytEUiEk1rskS0iEQkIpGIRCSaRJZoWhOJSDSJSDStSbyGH995giMIXt4+viI//wBxYJAkOEQaKgsLj4iMio6JjYtPkCcqlEnJKalp6aqMzKzsnNy8/ILCouKSUnVZeUVlVbWmRqurratvaGxqbmlt07cbjB2dpq7unt4+c//A4NDwyOjY+MTk1PTM7Nz8wuLS8srq2vrG5tb2jmV3b//g0Hp0fGI7tTvOzi8ur65vbu/uH5yPT88vr2/vH5+uL7fn++dXIEiQIEGCBAkSJEiQIEGCBAkSJEiQIEGCBAkSJEiQIEGCBAkSJEiQIEGCBAkSJEiQIEGCBAn+n+AfV/rqCpmW7FgAAAAASUVORK5CYII=';
  const items=Array.from({length:40},(_,i)=>({id:'bulk:'+String(i).padStart(2,'0'),title:'批量视频 '+i,source:'抖音',downloaded_at:'2026-10-01',duration_seconds:60,available:true,deletable:true,delete_label:'删除视频',deletion_note:'删除下载的视频文件，保留转写文本',thumbnail_url:i%3===0?vertical:horizontal}));
  const page=await open({videoItems:items},{width:1000,height:640});try{
    const overflow=await page.waitForFunction(()=>{
      const grid=document.getElementById('videoGrid');
      return grid&&grid.scrollHeight>grid.clientHeight?{sw:grid.scrollWidth,cw:grid.clientWidth,sh:grid.scrollHeight,ch:grid.clientHeight}:null;
    }).then(handle=>handle.jsonValue());
    assert.ok(overflow.sh>overflow.ch,'内容纵向溢出（可向下滚动）');
    assert.ok(overflow.sw<=overflow.cw+1,'不产生横向溢出（先生 2026-10-25：多列横向滚动修复）');
    assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});
test('refresh button lives in the topbar beside the page title',async()=>{
  const page=await open();try{
    const button=page.locator('#refreshVideos');
    assert.equal(await button.count(),1);
    assert.ok(await button.evaluate(node=>!!node.closest('#viewActions')),'刷新按钮在顶栏动作区（视频字样旁）');
    assert.equal(await page.locator('.videos-toolbar #refreshVideos').count(),0,'工具栏不再放刷新按钮');
    const before=await calls(page,'get_downloaded_videos');
    await button.click();
    await page.waitForFunction(before=>__fixtureCalls.filter(call=>call==='get_downloaded_videos').length>=before+1,before);
    await page.evaluate(()=>switchView('workbench'));
    await page.waitForFunction(()=>!document.getElementById('refreshVideos'));
    assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});

test('missing and failed covers keep titles visible on playable cards',async()=>{
  const page=await open({videoItems:[
    {id:'cover:none',title:'保留没有封面的本地视频',source:'本地视频',duration_seconds:93,downloaded_at:'2003-03-01',available:true,deletable:true},
    {id:'cover:broken',title:'封面读取失败仍可识别',source:'B站',duration_seconds:93,available:true,deletable:true,thumbnail_url:'data:image/png;base64,AAAA'},
    {id:'file:missing',title:'已经移走的视频',available:false,deletable:true},
  ]});
  try{
    await page.waitForSelector('.video-card[data-video-id="cover:broken"].has-no-cover');
    await page.mouse.move(0,0);
    assert.equal(await page.locator('.video-card').count(),2,'unavailable entries are omitted from the wall');
    const layout=await page.locator('.video-card').evaluateAll(cards=>cards.map(node=>{
      const cover=node.querySelector('.video-cover'), info=node.querySelector('.video-info');
      const bounds=cover.getBoundingClientRect(), label=info.getBoundingClientRect();
      return {opacity:getComputedStyle(info).opacity,position:getComputedStyle(info).position,ratio:bounds.width/bounds.height,below:label.top>=bounds.bottom};
    }));
    assert(layout.every(item=>item.opacity==='1' && item.position==='static' && item.below),'fallback text is always readable below the cover '+JSON.stringify(layout));
    assert(layout.every(item=>Math.abs(item.ratio-16/9)<0.04),'fallbacks reserve the landscape cover area');
    assert.equal(await page.locator('.video-cover-note:visible').count(),2);
    assert.equal(await page.locator('.video-meta-duration:visible').count(),0);
    assert.equal(await page.locator('.video-duration:visible').count(),2);
    assert.equal(await page.locator('.video-meta span').nth(1).textContent(),'2003-03-01');
    const cover=page.locator('.video-cover').first();
    await cover.hover(); await cover.focus();
    assert.equal(await page.locator('.video-menu-trigger,.video-stack-menu-trigger').count(),0);
    await page.locator('.video-name').first().click({button:'right',force:true});
    assert.ok(await page.locator('.video-context-menu').isVisible());
    assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});

test('an empty video cleaner keeps missing-index repair and an accessible exit without disabled controls',async()=>{
  const page=await open();try{
    await page.evaluate(()=>{
      const original=__MOCK__.list_cleanup_candidates;
      __MOCK__.list_cleanup_candidates=async()=>({...await original(),missing_count:2});
    });
    await page.click('#openVideoCleaner');
    await page.waitForSelector('#vcList .cleaner-empty');
    assert.equal(await page.locator('#vcFilters').isVisible(),false);
    assert.equal(await page.locator('#vcDelete').isVisible(),false);
    assert.equal(await page.locator('#vcCleanMissingBtn').isEnabled(),true);
    assert.equal(await page.locator('#vcCleanMissingBtn').isVisible(),true);
    assert.equal(await page.locator('.modal-x').evaluate(el=>el===document.activeElement),true);
    await page.keyboard.press('Escape');
    assert.equal(await page.locator('#openVideoCleaner').evaluate(el=>el===document.activeElement),true);
    assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});

test('an empty video filter does not remove the controls needed to return to all videos',async()=>{
  const page=await open();try{
    await page.evaluate(()=>{
      __MOCK__.list_cleanup_candidates=(_,mode)=>({ok:true,all_count:1,items:mode==='all'?[{id:'video:1',title:'短片'}]:[]});
    });
    await page.click('#openVideoCleaner');
    await page.waitForSelector('#vcList .cleaner-row');
    await page.fill('#vcSearch','不存在');
    assert(await page.locator('#vcSearch').isVisible());
    await page.fill('#vcSearch','');
    await page.click('#vcFilters [data-filter="older_30d"]');
    await page.waitForSelector('#vcList .cleaner-empty');
    await page.click('#vcFilters [data-filter="all"]');
    await page.waitForSelector('#vcList .cleaner-row');
    assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});

test('title and metadata reveal on hover and keyboard focus',async()=>{
  const page=await open();try{
    const info=card(page).locator('.video-info');
    assert.equal(await info.evaluate(node=>getComputedStyle(node).opacity),'0','默认收起');
    await card(page).hover();
    await page.waitForFunction(()=>{
      const node=document.querySelector('.video-card[data-video-id="download:one"] .video-info');
      return node&&getComputedStyle(node).opacity==='1';
    });
    assert.equal(await info.locator('.video-name').textContent(),'一次关于创作的谈话');
    assert.equal(await info.locator('.video-meta span').first().textContent(),'抖音');
    // 键盘路径：聚焦封面同样展开（focus-within）。
    await page.keyboard.press('Tab');await page.keyboard.press('Escape');
    await card(page).locator('.video-cover').focus();
    await page.waitForFunction(()=>getComputedStyle(document.querySelector('.video-card[data-video-id="download:one"] .video-info')).opacity==='1');
    assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});

test('player modal sizes to the video instead of a full-width black frame',async()=>{
  // 96x54 真实 mp4（testsrc2 一帧起）：loadedmetadata 后 JS 显式定尺寸，
  // 不放大到整宽——先生 2026-10-25「有声无画」修复的布局契约。
  const tinyMp4=Buffer.from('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','base64');
  const page=await open();try{
    await page.route('http://127.0.0.1:18765/v1/media/**',route=>route.fulfill({status:200,contentType:'video/mp4',body:tinyMp4}));
    await card(page).locator('.video-cover').click();
    await page.waitForSelector('.video-player');
    await page.waitForFunction(()=>{
      const v=document.querySelector('.video-player');
      return v&&v.readyState>=1&&v.videoWidth>0&&v.style.width!=='';
    });
    const box=await page.evaluate(()=>{
      const video=document.querySelector('.video-player');
      const rect=video.getBoundingClientRect();
      const body=video.closest('.modal-body');
      return {w:Math.round(rect.width),h:Math.round(rect.height),
              intrinsic:{w:video.videoWidth,h:video.videoHeight},
              bodyWidth:body.clientWidth};
    });
    assert.ok(box.w<=box.bodyWidth,'视频不超容器');
    assert.ok(box.w<=box.intrinsic.w+2,'小视频不被放大（去除整宽黑框）');
    assert.ok(Math.abs(box.h-box.w*box.intrinsic.h/box.intrinsic.w)<2,'高度按内在比例');
    assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});

test('video page removes availability dropdown and batch controls while keeping direct playback',async()=>{
  const page=await open();try{
    assert.equal(await page.locator('#videoAvailabilityFilter').count(),0);
    assert.equal(await page.locator('#videoBatchToggle').count(),0);
    assert.equal(await page.locator('#videoBatchBar').count(),0);
    assert.equal(await page.locator('.video-select-check').count(),0);
    assert.equal(await page.locator('.video-card').count(),2);
    assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});

test('borderless player adapts cleanly to vertical 9:16 and horizontal 16:9 videos without scrollbars and refits on resize',async()=>{
  const vertMp4=Buffer.from('AAAAIGZ0eXBpc29tAAACAGlzb21pc28yYXZjMW1wNDEAAAMYbW9vdgAAAGxtdmhkAAAAAAAAAAAAAAAAAAAD6AAAA+gAAQAAAQAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAgAAAkN0cmFrAAAAXHRraGQAAAADAAAAAAAAAAAAAAABAAAAAAAAA+gAAAAAAAAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAABDgAAAeAAAAAAAAkZWR0cwAAABxlbHN0AAAAAAAAAAEAAAPoAAAAAAABAAAAAAG7bWRpYQAAACBtZGhkAAAAAAAAAAAAAAAAAABAAAAAQABVxAAAAAAALWhkbHIAAAAAAAAAAHZpZGUAAAAAAAAAAAAAAABWaWRlb0hhbmRsZXIAAAABZm1pbmYAAAAUdm1oZAAAAAEAAAAAAAAAAAAAACRkaW5mAAAAHGRyZWYAAAAAAAAAAQAAAAx1cmwgAAAAAQAAASZzdGJsAAAAwnN0c2QAAAAAAAAAAQAAALJhdmMxAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAABDgHgABIAAAASAAAAAAAAAABFUxhdmM2MS4xOS4xMDAgbGlieDI2NAAAAAAAAAAAAAAAGP//AAAAOGF2Y0MBZAAo/+EAG2dkACis2UBEA8eXwEQAAAMABAAAAwAIPGDGWAEABmjr4GUsi/34+AAAAAAQcGFzcAAAAAEAAAABAAAAFGJ0cnQAAAAAAAAi0AAAItAAAAAYc3R0cwAAAAAAAAABAAAAAQAAQAAAAAAcc3RzYwAAAAAAAAABAAAAAQAAAAEAAAABAAAAFHN0c3oAAAAAAAAEWgAAAAEAAAAUc3RjbwAAAAAAAAABAAADSAAAAGF1ZHRhAAAAWW1ldGEAAAAAAAAAIWhkbHIAAAAAAAAAAG1kaXJhcHBsAAAAAAAAAAAAAAAALGlsc3QAAAAkqXRvbwAAABxkYXRhAAAAAQAAAABMYXZmNjEuNy4xMDAAAAAIZnJlZQAABGJtZGF0AAACrgYF//+q3EXpvebZSLeWLNgg2SPu73gyNjQgLSBjb3JlIDE2NCByMzE5MiBjMjRlMDZjIC0gSC4yNjQvTVBFRy00IEFWQyBjb2RlYyAtIENvcHlsZWZ0IDIwMDMtMjAyNCAtIGh0dHA6Ly93d3cudmlkZW9sYW4ub3JnL3gyNjQuaHRtbCAtIG9wdGlvbnM6IGNhYmFjPTEgcmVmPTMgZGVibG9jaz0xOjA6MCBhbmFseXNlPTB4MzoweDExMyBtZT1oZXggc3VibWU9NyBwc3k9MSBwc3lfcmQ9MS4wMDowLjAwIG1peGVkX3JlZj0xIG1lX3JhbmdlPTE2IGNocm9tYV9tZT0xIHRyZWxsaXM9MSA4eDhkY3Q9MSBjcW09MCBkZWFkem9uZT0yMSwxMSBmYXN0X3Bza2lwPTEgY2hyb21hX3FwX29mZnNldD0tMiB0aHJlYWRzPTI3IGxvb2thaGVhZF90aHJlYWRzPTQgc2xpY2VkX3RocmVhZHM9MCBucj0wIGRlY2ltYXRlPTEgaW50ZXJsYWNlZD0wIGJsdXJheV9jb21wYXQ9MCBjb25zdHJhaW5lZF9pbnRyYT0wIGJmcmFtZXM9MyBiX3B5cmFtaWQ9MiBiX2FkYXB0PTEgYl9iaWFzPTAgZGlyZWN0PTEgd2VpZ2h0Yj0xIG9wZW5fZ29wPTAgd2VpZ2h0cD0yIGtleWludD0yNTAga2V5aW50X21pbj0xIHNjZW5lY3V0PTQwIGludHJhX3JlZnJlc2g9MCByY19sb29rYWhlYWQ9NDAgcmM9Y3JmIG1idHJlZT0xIGNyZj01MS4wIHFjb21wPTAuNjAgcXBtaW49MCBxcG1heD02OSBxcHN0ZXA9NCBpcF9yYXRpbz0xLjQwIGFxPTE6MS4wMACAAAABpGWIhAAV//6kfwKMAplS6ZT9ZqquFPNpDi/QAAADAAADAAADAAennGK6ei7bjQAAAwAAC/gAoAALkAErACNgBOgA2AAjgAXwAXgARAARAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAABxQQ==','base64');
  const horizMp4=Buffer.from('AAAAIGZ0eXBpc29tAAACAGlzb21pc28yYXZjMW1wNDEAAAMYbW9vdgAAAGxtdmhkAAAAAAAAAAAAAAAAAAAD6AAAA+gAAQAAAQAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAgAAAkN0cmFrAAAAXHRraGQAAAADAAAAAAAAAAAAAAABAAAAAAAAA+gAAAAAAAAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAB4AAAAQ4AAAAAAAkZWR0cwAAABxlbHN0AAAAAAAAAAEAAAPoAAAAAAABAAAAAAG7bWRpYQAAACBtZGhkAAAAAAAAAAAAAAAAAABAAAAAQABVxAAAAAAALWhkbHIAAAAAAAAAAHZpZGUAAAAAAAAAAAAAAABWaWRlb0hhbmRsZXIAAAABZm1pbmYAAAAUdm1oZAAAAAEAAAAAAAAAAAAAACRkaW5mAAAAHGRyZWYAAAAAAAAAAQAAAAx1cmwgAAAAAQAAASZzdGJsAAAAwnN0c2QAAAAAAAAAAQAAALJhdmMxAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAAB4AEOABIAAAASAAAAAAAAAABFUxhdmM2MS4xOS4xMDAgbGlieDI2NAAAAAAAAAAAAAAAGP//AAAAOGF2Y0MBZAAo/+EAG2dkACis2UB4AiflwEQAAAMABAAAAwAIPGDGWAEABmjr4GUsi/34+AAAAAAQcGFzcAAAAAEAAAABAAAAFGJ0cnQAAAAAAAAi0AAAItAAAAAYc3R0cwAAAAAAAAABAAAAAQAAQAAAAAAcc3RzYwAAAAAAAAABAAAAAQAAAAEAAAABAAAAFHN0c3oAAAAAAAAEWgAAAAEAAAAUc3RjbwAAAAAAAAABAAADSAAAAGF1ZHRhAAAAWW1ldGEAAAAAAAAAIWhkbHIAAAAAAAAAAG1kaXJhcHBsAAAAAAAAAAAAAAAALGlsc3QAAAAkqXRvbwAAABxkYXRhAAAAAQAAAABMYXZmNjEuNy4xMDAAAAAIZnJlZQAABGJtZGF0AAACrgYF//+q3EXpvebZSLeWLNgg2SPu73gyNjQgLSBjb3JlIDE2NCByMzE5MiBjMjRlMDZjIC0gSC4yNjQvTVBFRy00IEFWQyBjb2RlYyAtIENvcHlsZWZ0IDIwMDMtMjAyNCAtIGh0dHA6Ly93d3cudmlkZW9sYW4ub3JnL3gyNjQuaHRtbCAtIG9wdGlvbnM6IGNhYmFjPTEgcmVmPTMgZGVibG9jaz0xOjA6MCBhbmFseXNlPTB4MzoweDExMyBtZT1oZXggc3VibWU9NyBwc3k9MSBwc3lfcmQ9MS4wMDowLjAwIG1peGVkX3JlZj0xIG1lX3JhbmdlPTE2IGNocm9tYV9tZT0xIHRyZWxsaXM9MSA4eDhkY3Q9MSBjcW09MCBkZWFkem9uZT0yMSwxMSBmYXN0X3Bza2lwPTEgY2hyb21hX3FwX29mZnNldD0tMiB0aHJlYWRzPTI3IGxvb2thaGVhZF90aHJlYWRzPTQgc2xpY2VkX3RocmVhZHM9MCBucj0wIGRlY2ltYXRlPTEgaW50ZXJsYWNlZD0wIGJsdXJheV9jb21wYXQ9MCBjb25zdHJhaW5lZF9pbnRyYT0wIGJmcmFtZXM9MyBiX3B5cmFtaWQ9MiBiX2FkYXB0PTEgYl9iaWFzPTAgZGlyZWN0PTEgd2VpZ2h0Yj0xIG9wZW5fZ29wPTAgd2VpZ2h0cD0yIGtleWludD0yNTAga2V5aW50X21pbj0xIHNjZW5lY3V0PTQwIGludHJhX3JlZnJlc2g9MCByY19sb29rYWhlYWQ9NDAgcmM9Y3JmIG1idHJlZT0xIGNyZj01MS4wIHFjb21wPTAuNjAgcXBtaW49MCBxcG1heD02OSBxcHN0ZXA9NCBpcF9yYXRpbz0xLjQwIGFxPTE6MS4wMACAAAABpGWIhAAV//6kfwKMAplS6ZT9ZqquFPNpDi/QAAADAAADAAADAAADADviT0GKUXtuNAAAAwAAAwABgQAAAwC9AAADAG8AAAMAWIAAAFQAAAMAVwAAAwB/AAADAJkAAAMBDQAAAwICAAADAxQAAAdgAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAACAgQ==','base64');
  for(const [label,buf,expectedRatio] of [['portrait',vertMp4,9/16],['landscape',horizMp4,16/9]]){
    const page=await open({},{width:1280,height:800});try{
      await page.route('http://127.0.0.1:18765/v1/media/**',route=>route.fulfill({status:200,contentType:'video/mp4',body:buf}));
      await card(page).locator('.video-cover').click();
      await page.waitForFunction(()=>{
        const v=document.querySelector('.video-player');
        return v&&v.readyState>=1&&v.videoWidth>0&&v.style.width!=='';
      });
      const readMetrics=()=>page.evaluate(()=>{
        const modal=document.querySelector('.modal.is-video-player');
        const body=modal.querySelector('.modal-body');
        const foot=modal.querySelector('.modal-foot');
        const video=modal.querySelector('.video-player');
        const m=modal.getBoundingClientRect(), v=video.getBoundingClientRect();
        return {
          modalW:Math.round(m.width), modalH:Math.round(m.height),
          modalRight:Math.round(m.right), modalBottom:Math.round(m.bottom),
          videoW:Math.round(v.width), videoH:Math.round(v.height),
          bodyScrollH:body.scrollHeight, bodyClientH:body.clientHeight,
          footDisplay:getComputedStyle(foot).display,
          vw:window.innerWidth, vh:window.innerHeight,
        };
      });
      const m1=await readMetrics();
      assert.equal(m1.footDisplay,'none',`${label}: empty modal-foot must be hidden`);
      assert.ok(m1.bodyScrollH<=m1.bodyClientH+1,`${label}: zero vertical scrollbar (${m1.bodyScrollH} vs ${m1.bodyClientH})`);
      assert.ok(m1.modalRight<=m1.vw && m1.modalBottom<=m1.vh,`${label}: fits fully within viewport`);
      assert.ok(Math.abs(m1.videoW/m1.videoH-expectedRatio)<0.03,`${label}: preserves exact aspect ratio`);
      assert.ok(m1.modalW<=m1.videoW+6,`${label}: borderless modal hugs video width (${m1.modalW} vs ${m1.videoW})`);
      if(label==='portrait') assert.ok(m1.modalW<520,'portrait modal shrinks horizontally instead of locking at 960px');

      await page.setViewportSize({width:900,height:560});
      await page.waitForFunction(()=>document.querySelector('.modal.is-video-player').getBoundingClientRect().height<=560);
      const m2=await readMetrics();
      assert.ok(m2.bodyScrollH<=m2.bodyClientH+1,`${label}: zero scroll after resize`);
      assert.ok(m2.modalRight<=900 && m2.modalBottom<=560,`${label}: refits cleanly inside resized viewport`);
      assert.deepEqual(page.errors,[]);
    }finally{await page.close();}
  }
});

test('player proactively uses compat_url when needs_compat is true and falls back on playback error or external player',async()=>{
  const horizMp4=Buffer.from('AAAAIGZ0eXBpc29tAAACAGlzb21pc28yYXZjMW1wNDEAAAMYbW9vdgAAAGxtdmhkAAAAAAAAAAAAAAAAAAAD6AAAA+gAAQAAAQAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAgAAAkN0cmFrAAAAXHRraGQAAAADAAAAAAAAAAAAAAABAAAAAAAAA+gAAAAAAAAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAB4AAAAQ4AAAAAAAkZWR0cwAAABxlbHN0AAAAAAAAAAEAAAPoAAAAAAABAAAAAAG7bWRpYQAAACBtZGhkAAAAAAAAAAAAAAAAAABAAAAAQABVxAAAAAAALWhkbHIAAAAAAAAAAHZpZGUAAAAAAAAAAAAAAABWaWRlb0hhbmRsZXIAAAABZm1pbmYAAAAUdm1oZAAAAAEAAAAAAAAAAAAAACRkaW5mAAAAHGRyZWYAAAAAAAAAAQAAAAx1cmwgAAAAAQAAASZzdGJsAAAAwnN0c2QAAAAAAAAAAQAAALJhdmMxAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAAB4AEOABIAAAASAAAAAAAAAABFUxhdmM2MS4xOS4xMDAgbGlieDI2NAAAAAAAAAAAAAAAGP//AAAAOGF2Y0MBZAAo/+EAG2dkACis2UB4AiflwEQAAAMABAAAAwAIPGDGWAEABmjr4GUsi/34+AAAAAAQcGFzcAAAAAEAAAABAAAAFGJ0cnQAAAAAAAAi0AAAItAAAAAYc3R0cwAAAAAAAAABAAAAAQAAQAAAAAAcc3RzYwAAAAAAAAABAAAAAQAAAAEAAAABAAAAFHN0c3oAAAAAAAAEWgAAAAEAAAAUc3RjbwAAAAAAAAABAAADSAAAAGF1ZHRhAAAAWW1ldGEAAAAAAAAAIWhkbHIAAAAAAAAAAG1kaXJhcHBsAAAAAAAAAAAAAAAALGlsc3QAAAAkqXRvbwAAABxkYXRhAAAAAQAAAABMYXZmNjEuNy4xMDAAAAAIZnJlZQAABGJtZGF0AAACrgYF//+q3EXpvebZSLeWLNgg2SPu73gyNjQgLSBjb3JlIDE2NCByMzE5MiBjMjRlMDZjIC0gSC4yNjQvTVBFRy00IEFWQyBjb2RlYyAtIENvcHlsZWZ0IDIwMDMtMjAyNCAtIGh0dHA6Ly93d3cudmlkZW9sYW4ub3JnL3gyNjQuaHRtbCAtIG9wdGlvbnM6IGNhYmFjPTEgcmVmPTMgZGVibG9jaz0xOjA6MCBhbmFseXNlPTB4MzoweDExMyBtZT1oZXggc3VibWU9NyBwc3k9MSBwc3lfcmQ9MS4wMDowLjAwIG1peGVkX3JlZj0xIG1lX3JhbmdlPTE2IGNocm9tYV9tZT0xIHRyZWxsaXM9MSA4eDhkY3Q9MSBjcW09MCBkZWFkem9uZT0yMSwxMSBmYXN0X3Bza2lwPTEgY2hyb21hX3FwX29mZnNldD0tMiB0aHJlYWRzPTI3IGxvb2thaGVhZF90aHJlYWRzPTQgc2xpY2VkX3RocmVhZHM9MCBucj0wIGRlY2ltYXRlPTEgaW50ZXJsYWNlZD0wIGJsdXJheV9jb21wYXQ9MCBjb25zdHJhaW5lZF9pbnRyYT0wIGJmcmFtZXM9MyBiX3B5cmFtaWQ9MiBiX2FkYXB0PTEgYl9iaWFzPTAgZGlyZWN0PTEgd2VpZ2h0Yj0xIG9wZW5fZ29wPTAgd2VpZ2h0cD0yIGtleWludD0yNTAga2V5aW50X21pbj0xIHNjZW5lY3V0PTQwIGludHJhX3JlZnJlc2g9MCByY19sb29rYWhlYWQ9NDAgcmM9Y3JmIG1idHJlZT0xIGNyZj01MS4wIHFjb21wPTAuNjAgcXBtaW49MCBxcG1heD02OSBxcHN0ZXA9NCBpcF9yYXRpbz0xLjQwIGFxPTE6MS4wMACAAAABpGWIhAAV//6kfwKMAplS6ZT9ZqquFPNpDi/QAAADAAADAAADAAADADviT0GKUXtuNAAAAwAAAwABgQAAAwC9AAADAG8AAAMAWIAAAFQAAAMAVwAAAwB/AAADAJkAAAMBDQAAAwICAAADAxQAAAdgAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAACAgQ==','base64');
  // 1) Proactive compat routing when backend flags HEVC (needs_compat: true).
  const p1=await open({
    previewMeta:{needs_compat:true,compat_url:'http://127.0.0.1:18765/v1/media/fixture/video.mp4?compat=1',width:1920,height:1080},
  });
  try{
    const hits=[];
    await p1.route('http://127.0.0.1:18765/v1/media/**',route=>{
      hits.push(route.request().url());
      return route.fulfill({status:200,contentType:'video/mp4',body:horizMp4});
    });
    await card(p1).locator('.video-cover').click();
    await p1.waitForFunction(()=>document.querySelector('.video-player')?.videoWidth===1920);
    assert.ok(hits.some(u=>u.includes('compat=1')),'loads compat_url directly when needs_compat is true');
    assert.equal(hits.some(u=>!u.includes('compat=1')),false,'skips incompatible direct stream');
    assert.deepEqual(p1.errors,[]);
  }finally{await p1.close();}

  // 2) Reactive fallback from broken primary URL to compat_url.
  const p2=await open({
    previewMeta:{needs_compat:false,compat_url:'http://127.0.0.1:18765/v1/media/fixture/video.mp4?compat=1'},
  });
  try{
    const hits=[];
    await p2.route('http://127.0.0.1:18765/v1/media/**',route=>{
      const url=route.request().url();
      hits.push(url);
      if(url.includes('compat=1')) return route.fulfill({status:200,contentType:'video/mp4',body:horizMp4});
      return route.fulfill({status:415,contentType:'text/plain',body:'unsupported'});
    });
    await card(p2).locator('.video-cover').click();
    await p2.waitForFunction(()=>document.querySelector('.video-player')?.videoWidth===1920);
    assert.ok(hits.some(u=>!u.includes('compat=1')) && hits.some(u=>u.includes('compat=1')),'switches automatically from failed primary to compat_url');
    assert.deepEqual(p2.errors,[]);
  }finally{await p2.close();}

  // 3) When compat also fails, offers one-click system player fallback.
  const p3=await open({
    videoItems:[{id:'download:one',title:'损坏的视频',source:'抖音',source_path:'C:\\fixture\\downloads\\broken.mp4',downloaded_at:'2026-10-04',available:true,deletable:true}],
    previewMeta:{needs_compat:true,compat_url:'http://127.0.0.1:18765/v1/media/fixture/video.mp4?compat=1'},
  });
  try{
    await p3.route('http://127.0.0.1:18765/v1/media/**',route=>route.fulfill({status:404,body:'nope'}));
    await card(p3).locator('.video-cover').click();
    const extBtn=p3.locator('.video-external-btn');
    await extBtn.waitFor({state:'visible'});
    await extBtn.click();
    await p3.waitForFunction(()=>__fixtureCalls.includes('play_media'));
    assert.deepEqual(p3.errors,[]);
  }finally{await p3.close();}
});

test('video context menu exposes on-demand de-comb copy repair action',async()=>{
  const page=await open();try{
    await card(page).click({button:'right'});
    const item=page.getByRole('menuitem',{name:'去横纹修复（导出副本）',exact:true});
    assert.equal(await item.isVisible(),true);
    await item.click();
    await page.waitForFunction(()=>__fixtureCalls.includes('deinterlace_video'));
    assert.match(await page.locator('#toast').textContent(),/去横纹修复/);
    assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});

test('player exposes permanent de-comb toggle, auto-enables when combing detected, and exports copy',async()=>{
  const sampleMp4=Buffer.from('AAAAIGZ0eXBpc29tAAACAGlzb21pc28yYXZjMW1wNDEAAAMYbW9vdgAAAGxtdmhkAAAAAAAAAAAAAAAAAAAD6AAAA+gAAQAAAQAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAgAAAkN0cmFrAAAAXHRraGQAAAADAAAAAAAAAAAAAAABAAAAAAAAA+gAAAAAAAAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAB4AAAAQ4AAAAAAAkZWR0cwAAABxlbHN0AAAAAAAAAAEAAAPoAAAAAAABAAAAAAG7bWRpYQAAACBtZGhkAAAAAAAAAAAAAAAAAABAAAAAQABVxAAAAAAALWhkbHIAAAAAAAAAAHZpZGUAAAAAAAAAAAAAAABWaWRlb0hhbmRsZXIAAAABZm1pbmYAAAAUdm1oZAAAAAEAAAAAAAAAAAAAACRkaW5mAAAAHGRyZWYAAAAAAAAAAQAAAAx1cmwgAAAAAQAAASZzdGJsAAAAwnN0c2QAAAAAAAAAAQAAALJhdmMxAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAAB4AEOABIAAAASAAAAAAAAAABFUxhdmM2MS4xOS4xMDAgbGlieDI2NAAAAAAAAAAAAAAAGP//AAAAOGF2Y0MBZAAo/+EAG2dkACis2UB4AiflwEQAAAMABAAAAwAIPGDGWAEABmjr4GUsi/34+AAAAAAQcGFzcAAAAAEAAAABAAAAFGJ0cnQAAAAAAAAi0AAAItAAAAAYc3R0cwAAAAAAAAABAAAAAQAAQAAAAAAcc3RzYwAAAAAAAAABAAAAAQAAAAEAAAABAAAAFHN0c3oAAAAAAAAEWgAAAAEAAAAUc3RjbwAAAAAAAAABAAADSAAAAGF1ZHRhAAAAWW1ldGEAAAAAAAAAIWhkbHIAAAAAAAAAAG1kaXJhcHBsAAAAAAAAAAAAAAAALGlsc3QAAAAkqXRvbwAAABxkYXRhAAAAAQAAAABMYXZmNjEuNy4xMDAAAAAIZnJlZQAABGJtZGF0AAACrgYF//+q3EXpvebZSLeWLNgg2SPu73gyNjQgLSBjb3JlIDE2NCByMzE5MiBjMjRlMDZjIC0gSC4yNjQvTVBFRy00IEFWQyBjb2RlYyAtIENvcHlsZWZ0IDIwMDMtMjAyNCAtIGh0dHA6Ly93d3cudmlkZW9sYW4ub3JnL3gyNjQuaHRtbCAtIG9wdGlvbnM6IGNhYmFjPTEgcmVmPTMgZGVibG9jaz0xOjA6MCBhbmFseXNlPTB4MzoweDExMyBtZT1oZXggc3VibWU9NyBwc3k9MSBwc3lfcmQ9MS4wMDowLjAwIG1peGVkX3JlZj0xIG1lX3JhbmdlPTE2IGNocm9tYV9tZT0xIHRyZWxsaXM9MSA4eDhkY3Q9MSBjcW09MCBkZWFkem9uZT0yMSwxMSBmYXN0X3Bza2lwPTEgY2hyb21hX3FwX29mZnNldD0tMiB0aHJlYWRzPTI3IGxvb2thaGVhZF90aHJlYWRzPTQgc2xpY2VkX3RocmVhZHM9MCBucj0wIGRlY2ltYXRlPTEgaW50ZXJsYWNlZD0wIGJsdXJheV9jb21wYXQ9MCBjb25zdHJhaW5lZF9pbnRyYT0wIGJmcmFtZXM9MyBiX3B5cmFtaWQ9MiBiX2FkYXB0PTEgYl9iaWFzPTAgZGlyZWN0PTEgd2VpZ2h0Yj0xIG9wZW5fZ29wPTAgd2VpZ2h0cD0yIGtleWludD0yNTAga2V5aW50X21pbj0xIHNjZW5lY3V0PTQwIGludHJhX3JlZnJlc2g9MCByY19sb29rYWhlYWQ9NDAgcmM9Y3JmIG1idHJlZT0xIGNyZj01MS4wIHFjb21wPTAuNjAgcXBtaW49MCBxcG1heD02OSBxcHN0ZXA9NCBpcF9yYXRpbz0xLjQwIGFxPTE6MS4wMACAAAABpGWIhAAV//6kfwKMAplS6ZT9ZqquFPNpDi/QAAADAAADAAADAAADADviT0GKUXtuNAAAAwAAAwABgQAAAwC9AAADAG8AAAMAWIAAAFQAAAMAVwAAAwB/AAADAJkAAAMBDQAAAwICAAADAxQAAAdgAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAACAgQ==','base64');

  // 1) Normal video: toggle starts off, clicking switches live to decomb=1 stream & reveals export copy button.
  const p1=await open({
    previewMeta:{combing:{detected:false,kind:'none',period_px:0}},
  });
  try{
    const hits=[];
    await p1.route('http://127.0.0.1:18765/v1/media/**',route=>{
      hits.push(route.request().url());
      return route.fulfill({status:200,contentType:'video/mp4',body:sampleMp4});
    });
    await card(p1).locator('.video-cover').click();
    const toggle=p1.locator('#videoDecombToggle');
    const exp=p1.locator('#videoDecombExport');
    await toggle.waitFor({state:'visible'});
    assert.equal(await toggle.getAttribute('aria-pressed'),'false');
    assert.equal(await exp.isHidden(),true);
    const respDecomb=p1.waitForResponse(res=>res.url().includes('decomb=1'));
    await toggle.click();
    assert.equal(await toggle.getAttribute('aria-pressed'),'true');
    assert.equal(await exp.isVisible(),true);
    await respDecomb;
    assert.ok(hits.some(u=>u.includes('decomb=1')),'switches to live decomb stream when toggled');
    await exp.click();
    await p1.waitForFunction(()=>__fixtureCalls.includes('deinterlace_video'));
    assert.equal(await exp.isDisabled(),true);
    assert.equal(await exp.textContent(),'导出中…');
    assert.deepEqual(p1.errors,[]);
  }finally{await p1.close();}

  // 2) Pre-detected rescaled combing: badge visible on card, player opens directly on rescaled decomb stream.
  const p2=await open({
    videoItems:[{
      id:'download:combed',title:'老剧横纹样片',source:'youtube',
      source_path:'C:\\fixture\\downloads\\old.mp4',downloaded_at:'2026-12-23',
      available:true,deletable:true,combing_detected:true,combing_kind:'rescaled_combing',combing_period_px:7.5,
    }],
    previewMeta:{combing:{detected:true,kind:'rescaled_combing',period_px:7.5}},
  });
  try{
    const hits=[];
    await p2.route('http://127.0.0.1:18765/v1/media/**',route=>{
      hits.push(route.request().url());
      return route.fulfill({status:200,contentType:'video/mp4',body:sampleMp4});
    });
    assert.equal(await p2.locator('.video-combing-badge').textContent(),'检测到横纹');
    const preview=p2.waitForResponse(res=>res.url().includes('decomb=1'));
    await p2.locator('.video-cover').first().click();
    await p2.waitForFunction(()=>document.querySelector('#videoDecombToggle')?.getAttribute('aria-pressed')==='true');
    await preview;
    assert.ok(hits.some(u=>u.includes('decomb=1') && u.includes('mode=rescaled') && u.includes('period=7.50')));
    assert.equal(await p2.locator('#videoDecombExport').isVisible(),true);
    assert.deepEqual(p2.errors,[]);
  }finally{await p2.close();}
});

test('player repair popover exposes HDR, black-bar crop, audio, geometry controls and exports combined repair copy',async()=>{
  const sampleMp4=Buffer.from('AAAAIGZ0eXBpc29tAAACAGlzb21pc28yYXZjMW1wNDEAAAMYbW9vdgAAAGxtdmhkAAAAAAAAAAAAAAAAAAAD6AAAA+gAAQAAAQAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAgAAAkN0cmFrAAAAXHRraGQAAAADAAAAAAAAAAAAAAABAAAAAAAAA+gAAAAAAAAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAB4AAAAQ4AAAAAAAkZWR0cwAAABxlbHN0AAAAAAAAAAEAAAPoAAAAAAABAAAAAAG7bWRpYQAAACBtZGhkAAAAAAAAAAAAAAAAAABAAAAAQABVxAAAAAAALWhkbHIAAAAAAAAAAHZpZGUAAAAAAAAAAAAAAABWaWRlb0hhbmRsZXIAAAABZm1pbmYAAAAUdm1oZAAAAAEAAAAAAAAAAAAAACRkaW5mAAAAHGRyZWYAAAAAAAAAAQAAAAx1cmwgAAAAAQAAASZzdGJsAAAAwnN0c2QAAAAAAAAAAQAAALJhdmMxAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAAB4AEOABIAAAASAAAAAAAAAABFUxhdmM2MS4xOS4xMDAgbGlieDI2NAAAAAAAAAAAAAAAGP//AAAAOGF2Y0MBZAAo/+EAG2dkACis2UB4AiflwEQAAAMABAAAAwAIPGDGWAEABmjr4GUsi/34+AAAAAAQcGFzcAAAAAEAAAABAAAAFGJ0cnQAAAAAAAAi0AAAItAAAAAYc3R0cwAAAAAAAAABAAAAAQAAQAAAAAAcc3RzYwAAAAAAAAABAAAAAQAAAAEAAAABAAAAFHN0c3oAAAAAAAAEWgAAAAEAAAAUc3RjbwAAAAAAAAABAAADSAAAAGF1ZHRhAAAAWW1ldGEAAAAAAAAAIWhkbHIAAAAAAAAAAG1kaXJhcHBsAAAAAAAAAAAAAAAALGlsc3QAAAAkqXRvbwAAABxkYXRhAAAAAQAAAABMYXZmNjEuNy4xMDAAAAAIZnJlZQAABGJtZGF0AAACrgYF//+q3EXpvebZSLeWLNgg2SPu73gyNjQgLSBjb3JlIDE2NCByMzE5MiBjMjRlMDZjIC0gSC4yNjQvTVBFRy00IEFWQyBjb2RlYyAtIENvcHlsZWZ0IDIwMDMtMjAyNCAtIGh0dHA6Ly93d3cudmlkZW9sYW4ub3JnL3gyNjQuaHRtbCAtIG9wdGlvbnM6IGNhYmFjPTEgcmVmPTMgZGVibG9jaz0xOjA6MCBhbmFseXNlPTB4MzoweDExMyBtZT1oZXggc3VibWU9NyBwc3k9MSBwc3lfcmQ9MS4wMDowLjAwIG1peGVkX3JlZj0xIG1lX3JhbmdlPTE2IGNocm9tYV9tZT0xIHRyZWxsaXM9MSA4eDhkY3Q9MSBjcW09MCBkZWFkem9uZT0yMSwxMSBmYXN0X3Bza2lwPTEgY2hyb21hX3FwX29mZnNldD0tMiB0aHJlYWRzPTI3IGxvb2thaGVhZF90aHJlYWRzPTQgc2xpY2VkX3RocmVhZHM9MCBucj0wIGRlY2ltYXRlPTEgaW50ZXJsYWNlZD0wIGJsdXJheV9jb21wYXQ9MCBjb25zdHJhaW5lZF9pbnRyYT0wIGJmcmFtZXM9MyBiX3B5cmFtaWQ9MiBiX2FkYXB0PTEgYl9iaWFzPTAgZGlyZWN0PTEgd2VpZ2h0Yj0xIG9wZW5fZ29wPTAgd2VpZ2h0cD0yIGtleWludD0yNTAga2V5aW50X21pbj0xIHNjZW5lY3V0PTQwIGludHJhX3JlZnJlc2g9MCByY19sb29rYWhlYWQ9NDAgcmM9Y3JmIG1idHJlZT0xIGNyZj01MS4wIHFjb21wPTAuNjAgcXBtaW49MCBxcG1heD02OSBxcHN0ZXA9NCBpcF9yYXRpbz0xLjQwIGFxPTE6MS4wMACAAAABpGWIhAAV//6kfwKMAplS6ZT9ZqquFPNpDi/QAAADAAADAAADAAADADviT0GKUXtuNAAAAwAAAwABgQAAAwC9AAADAG8AAAMAWIAAAFQAAAMAVwAAAwB/AAADAJkAAAMBDQAAAwICAAADAxQAAAdgAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAAADAACAgQ==','base64');
  const page=await open({
    videoItems:[{
      id:'download:hdr',title:'iPhone HDR 竖屏样片',source:'本地导入',
      source_path:'C:\\fixture\\downloads\\hdr.mp4',downloaded_at:'2026-12-23',
      available:true,deletable:true,
      combing_detected:false,
      video_issues:['hdr','black_bars','audio_one_sided'],
      video_health:{
        checked:true,combing:false,hdr:true,hdr_transfer:'smpte2084',
        black_bars:true,crop_rect:'480:360:80:0',
        audio_one_sided:true,audio_channel:'left',audio_low_volume:false,
      },
    }],
    previewMeta:{
      health:{
        detected:false,kind:'none',period_px:0,
        hdr:{detected:true,transfer:'smpte2084'},
        black_bars:{detected:true,crop:'480:360:80:0',bar_ratio:0.25},
        audio:{one_sided:true,active_channel:'left',low_volume:false,lufs:-16},
      },
    },
  });
  try{
    const hits=[];
    await page.route('http://127.0.0.1:18765/v1/media/**',route=>{
      hits.push(route.request().url());
      return route.fulfill({status:200,contentType:'video/mp4',body:sampleMp4});
    });
    assert.equal(await page.locator('.video-combing-badge').textContent(),'HDR 泛白');
    const initialRepair=page.waitForResponse(res=>res.url().includes('repair=1') && res.url().includes('hdr=1') && res.url().includes('audio_mono=1'));
    await page.locator('.video-cover').first().click();
    await initialRepair;
    // Black bars are NOT auto-enabled (per policy).
    assert.ok(!hits[hits.length-1].includes('crop='),'black bars should not be auto-cropped');

    // Open repair popover, verify detected tags, enable crop + rotate 90 + flip_h + 4:3 aspect.
    await page.locator('#videoRepairToggle').click();
    await page.locator('#videoRepairPopover').waitFor({state:'visible'});
    assert.equal(await page.locator('#videoRepairPopover [data-tag="hdr"]').isVisible(),true);
    assert.equal(await page.locator('#videoRepairPopover [data-tag="black_bars"]').isVisible(),true);
    assert.equal(await page.locator('#videoRepairPopover [data-tag="audio_one_sided"]').isVisible(),true);

    const cropResp=page.waitForResponse(res=>res.url().includes('crop=480%3A360%3A80%3A0') || res.url().includes('crop=480:360:80:0'));
    await page.locator('#vrCrop').check();
    await cropResp;

    await page.locator('#vrRotate').click();
    await page.locator('#vrFlipH').click();
    await page.locator('.video-repair-seg-btn[data-aspect="4:3"]').click();
    const transform=await page.locator('.modal.is-video-player video').evaluate(v=>v.style.transform);
    assert.match(transform,/scaleX\(-1\).*rotate\(90deg\)/);

    await page.locator('#vrExport').click();
    await page.waitForFunction(()=>__fixtureCalls.includes('repair_video'));
    const repairArgs=await page.evaluate(()=>window.__fixtureCallArgs.filter(a=>a[0]==='repair_video').at(-1));
    assert.equal(repairArgs[1],'download:hdr');
    assert.equal(repairArgs[2].hdr_to_sdr,true);
    assert.equal(repairArgs[2].crop_bars,true);
    assert.equal(repairArgs[2].crop_rect,'480:360:80:0');
    assert.equal(repairArgs[2].audio_mono_fix,true);
    assert.equal(repairArgs[2].rotate,90);
    assert.equal(repairArgs[2].flip_h,true);
    assert.equal(repairArgs[2].aspect,'4:3');

    // Escape closes popover first without closing video player modal.
    await page.keyboard.press('Escape');
    assert.equal(await page.locator('#videoRepairPopover').isHidden(),true);
    assert.equal(await page.locator('.modal.is-video-player').isVisible(),true);
    assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});

test('repaired videos fold originals by default, surface newest repaired copy first, expand cleanly, and locate folded originals',async()=>{
  const vertical='data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAADwAAABpCAAAAABD1B/qAAAAf0lEQVR4nGNgYOHgERSVlFNS09Y3trBxcPX0DQqLik9OzykoqaxtbO3qmzR99vwlK9Zs3Lpz36Fjp89fvnHnwdOXbz99+/WfYVTzqOZRzaOaRzWPah7VPKp5VPOo5lHNo5pHNY9qHtU8qnlU86jmUc2jmkc1j2oe1TyqeZBqBgBmATaCT64IVgAAAABJRU5ErkJggg==';
  const horizontal='data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAKAAAABaCAAAAAAarQKOAAABKElEQVR4nO3O4SpDAQCA0SvSRIsmTZOIRLSsSUSLSEQiWSSytEUiEk1rskS0iEQkIpGIRCSaRJZoWhOJSDSJSDStSbyGH995giMIXt4+viI//wBxYJAkOEQaKgsLj4iMio6JjYtPkCcqlEnJKalp6aqMzKzsnNy8/ILCouKSUnVZeUVlVbWmRqurratvaGxqbmlt07cbjB2dpq7unt4+c//A4NDwyOjY+MTk1PTM7Nz8wuLS8srq2vrG5tb2jmV3b//g0Hp0fGI7tTvOzi8ur65vbu/uH5yPT88vr2/vH5+uL7fn++dXIEiQIEGCBAkSJEiQIEGCBAkSJEiQIEGCBAkSJEiQIEGCBAkSJEiQIEGCBAkSJEiQIEGCBAkSJEiQIEGCBAn+n+AfV/rqCpmW7FgAAAAASUVORK5CYII=';
  const items=[
    {id:'rep:comb',title:'老剧横纹样片（去横纹）',source:'douyin',downloaded_at:'2026-12-25T12:47:34',duration_seconds:125,available:true,deletable:true,delete_label:'删除视频',thumbnail_url:vertical,source_path:'C:\\fixture\\downloads\\clip-a-去横纹.mp4',is_repaired_copy:true,repair_source_id:'orig:comb',repair_label:'已去横纹'},
    {id:'orig:comb',title:'老剧横纹样片',source:'douyin',downloaded_at:'2026-12-25T12:47:15',duration_seconds:125,available:true,deletable:true,delete_label:'删除视频',thumbnail_url:vertical,source_path:'C:\\fixture\\downloads\\clip-a.mp4',combing_detected:true,video_issues:['combing'],is_repaired_copy:false,repair_source_id:'',repair_label:''},
    {id:'rep:hdr2',title:'HDR 访谈（已修复）',source:'本地导入',downloaded_at:'2026-12-25T11:20:00',duration_seconds:320,available:true,deletable:true,delete_label:'从视频库移除',thumbnail_url:horizontal,source_path:'C:\\fixture\\local\\hdr-已修复-2.mp4',is_repaired_copy:true,repair_source_id:'orig:hdr',repair_label:'已修复'},
    {id:'rep:hdr1',title:'HDR 访谈（已修复）',source:'本地导入',downloaded_at:'2026-12-25T11:10:00',duration_seconds:320,available:true,deletable:true,delete_label:'从视频库移除',thumbnail_url:horizontal,source_path:'C:\\fixture\\local\\hdr-已修复.mp4',is_repaired_copy:true,repair_source_id:'orig:hdr',repair_label:'已转 SDR'},
    {id:'orig:hdr',title:'HDR 访谈',source:'本地导入',downloaded_at:'2026-12-25T11:00:00',duration_seconds:320,available:true,deletable:true,delete_label:'从视频库移除',thumbnail_url:horizontal,source_path:'C:\\fixture\\local\\hdr.mp4',video_issues:['hdr'],video_health:{checked:true,hdr:true},is_repaired_copy:false,repair_source_id:'',repair_label:''},
    {id:'legacy:rep',title:'历史去横纹（去横纹）',source:'本地导入',downloaded_at:'2026-12-24T09:05:00',duration_seconds:90,available:true,deletable:true,thumbnail_url:horizontal,source_path:'C:\\fixture\\legacy\\old-去横纹.mp4'},
    {id:'legacy:orig',title:'历史去横纹',source:'本地导入',downloaded_at:'2026-12-24T09:00:00',duration_seconds:90,available:true,deletable:true,thumbnail_url:horizontal,source_path:'C:\\fixture\\legacy\\old.mp4',combing_detected:true},
    {id:'plain:one',title:'正常视频',source:'B站',downloaded_at:'2026-12-23T08:00:00',duration_seconds:60,available:true,deletable:true,thumbnail_url:horizontal,source_path:'C:\\fixture\\downloads\\clean.mp4'},
  ];
  const page=await open({videoItems:items},{width:1280,height:800});
  try{
    // 8 raw media items collapse cleanly into 4 top-level cards, each surfacing the latest repaired version.
    assert.equal(await page.locator('#videoGrid .video-card').count(),4);
    const topIds=await page.locator('#videoGrid .video-card').evaluateAll(nodes=>nodes.map(n=>n.dataset.videoId));
    assert.deepEqual(new Set(topIds),new Set(['rep:comb','rep:hdr2','legacy:rep','plain:one']));

    const combCard=page.locator('.video-card[data-video-id="rep:comb"]');
    assert.equal(await combCard.locator('.video-combing-badge.is-repaired').textContent(),'已去横纹');
    assert.equal(await combCard.locator('.video-stack-toggle').getAttribute('aria-expanded'),'false');
    assert.equal(await combCard.locator('.video-stack-toggle-text').textContent(),'原片已折叠');
    assert.equal(await combCard.locator('.video-stack-drawer').isHidden(),true);

    const hdrCard=page.locator('.video-card[data-video-id="rep:hdr2"]');
    assert.equal(await hdrCard.locator('.video-combing-badge.is-repaired').textContent(),'已修复');
    assert.equal(await hdrCard.locator('.video-stack-toggle-text').textContent(),'原片等 2 个版本');

    // Zero middot (U+00B7) anywhere in the video wall (FE-08.7).
    const middots=await page.locator('#videoGrid').evaluate(root=>root.innerText.includes('\u00b7'));
    assert.equal(middots,false,'video wall must not use middot separators');

    // Clicking the main card plays the repaired copy directly.
    await combCard.locator('.video-cover').click();
    await page.waitForFunction(()=>__fixtureCallArgs.some(a=>a[0]==='get_video_preview' && a[1]==='rep:comb'));
    await page.keyboard.press('Escape');
    await page.waitForFunction(()=>!document.querySelector('.modal'));

    // Expand single-original group -> reveals original row with issue tag and independent play/menu actions.
    await combCard.locator('.video-stack-toggle').click();
    assert.equal(await combCard.locator('.video-stack-toggle').getAttribute('aria-expanded'),'true');
    assert.equal(await combCard.locator('.video-stack-toggle-text').textContent(),'收起原片');
    const origRow=combCard.locator('.video-stack-item[data-video-id="orig:comb"]');
    assert.equal(await origRow.isVisible(),true);
    assert.equal(await origRow.locator('.video-stack-role').textContent(),'原片');
    assert.equal(await origRow.locator('.video-stack-issue').textContent(),'检测到横纹');

    await origRow.locator('.video-stack-play').click();
    await page.waitForFunction(()=>__fixtureCallArgs.some(a=>a[0]==='get_video_preview' && a[1]==='orig:comb'));
    await page.keyboard.press('Escape');
    await page.waitForFunction(()=>!document.querySelector('.modal'));

    // Delete folded original via its own menu -> repaired card stays intact and loses fold shell.
    assert.equal(await combCard.locator('.video-stack-menu-trigger, .video-menu-trigger').count(),0);
    const originalPlay = origRow.locator('.video-stack-play');
    await originalPlay.focus();
    await page.keyboard.press('Shift+F10');
    await page.getByRole('menuitem',{name:'打开所在位置',exact:true}).click();
    assert.deepEqual(await page.evaluate(()=>__fixtureCallArgs.filter(a=>a[0]==='open_video_location')), [['open_video_location','orig:comb']]);
    assert.ok(await originalPlay.evaluate(node=>node===document.activeElement));
    await origRow.click({button:'right'});
    await page.getByRole('menuitem',{name:'删除视频',exact:true}).click();
    await page.locator('#videoDeleteConfirm').click();
    await page.waitForFunction(()=>document.querySelectorAll('.video-card[data-video-id="rep:comb"] .video-stack-shell').length===0);
    assert.equal(await page.locator('.video-card[data-video-id="rep:comb"]').isVisible(),true);

    // Multi-version group expands with older repaired copy first and original last.
    await hdrCard.locator('.video-stack-toggle').click();
    const hdrSubIds=await hdrCard.locator('.video-stack-item').evaluateAll(nodes=>nodes.map(n=>n.dataset.videoId));
    assert.deepEqual(hdrSubIds,['rep:hdr1','orig:hdr']);
    assert.equal(await hdrCard.locator('.video-stack-item[data-video-id="rep:hdr1"] .video-stack-role').textContent(),'已转 SDR');
    assert.equal(await hdrCard.locator('.video-stack-item[data-video-id="orig:hdr"] .video-stack-role').textContent(),'原片');
    assert.equal(await hdrCard.locator('.video-stack-item[data-video-id="orig:hdr"] .video-stack-issue').textContent(),'HDR 泛白');

    // Collapse back, then locate folded original via MaterialNavigation -> auto-expands and highlights it.
    await hdrCard.locator('.video-stack-toggle').click();
    assert.equal(await hdrCard.locator('.video-stack-drawer').isHidden(),true);
    await page.evaluate(()=>MaterialNavigation.go('videos',{videoId:'orig:hdr'}));
    await page.waitForSelector('.video-stack-item[data-video-id="orig:hdr"].is-located');
    assert.equal(await page.locator('.video-card[data-video-id="rep:hdr2"] .video-stack-drawer').isVisible(),true);

    // i18n check in English mode.
    await page.evaluate(()=>I18n.setLanguage('en'));
    await page.waitForFunction(()=>document.querySelector('.video-card[data-video-id="rep:comb"] .video-combing-badge')?.textContent==='De-combed');
    assert.equal(await page.locator('.video-card[data-video-id="legacy:rep"] .video-stack-toggle-text').textContent(),'Original folded');
    await page.evaluate(()=>I18n.setLanguage('zh-CN'));
    assert.deepEqual(page.errors,[]);
  }finally{await page.close();}
});

// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
const { chromium } = require('playwright');
const fs = require('node:fs/promises');
const path = require('node:path');
const http = require('node:http');
const assert = require('node:assert/strict');

const root = path.resolve(__dirname, '..', 'browser-extension');
const output = process.env.SHENGJIAN_EXTENSION_SCREENSHOTS || path.resolve(__dirname, '..', '.ui-audit', 'extension-queue-review');
const results = [];
const playerHtml = platform => `<!doctype html><meta charset="utf-8"><style>
body{margin:0;background:#181d1a;color:#eef4ee;font:14px system-ui}header{height:110px;padding:24px 36px;box-sizing:border-box;color:#b9c7bd}.layout{margin:0 36px;max-width:840px}.xgplayer,.bpx-player-container,#player-container-outer{height:470px;position:relative;background:radial-gradient(ellipse at 25% 20%,#4d6959,#25392c 60%,#17221b)}video{display:block;width:100%;height:100%;background:transparent}.caption{position:absolute;bottom:56px;left:50%;transform:translateX(-50%);white-space:nowrap;font-size:18px;padding:8px 16px;background:#0009;border-radius:6px}.xg-right-grid{position:absolute;bottom:8px;right:16px;display:flex}.site-title{padding:20px 0;font-size:20px}.bpx-player-control-bottom{position:absolute;bottom:0;left:0;right:0;height:36px}.description{padding:18px 0;color:#aabbaf;line-height:1.7}</style>
<header>${platform} · 扩展播放器结构夹具</header><main class="layout"><div class="site-title">视频与正文的自然连接</div><div id="player-container-outer" class="${platform==='抖音'?'xgplayer':platform==='B 站'?'bpx-player-container':''}"><video></video><div class="caption">字幕保留在这里，不被通知遮挡</div>${platform==='抖音'?'<div class="xg-right-grid"></div>':''}${platform==='B 站'?'<div class="bpx-player-control-bottom"></div>':''}</div><div class="description">本页只验证扩展布局与反馈，不代表真实平台下载结果。</div></main>`;

async function verifyDouyinFeedbackStartup(browser) {
  const url='https://www.douyin.com/video/1234567890123456';
  const hosts=await fs.readFile(path.join(root,'douyin-hosts.js'),'utf8');
  const source=await fs.readFile(path.join(root,'content.js'),'utf8');
  for(const timing of ['before-first-frame','pending-history']){
    const page=await browser.newPage({viewport:{width:1024,height:840},reducedMotion:'reduce'});
    page.setDefaultTimeout(5000);
    const errors=[];page.on('pageerror',error=>errors.push(error.message));
    try{
      await page.route(url,route=>route.fulfill({contentType:'text/html',body:playerHtml('抖音')}));
      await page.addInitScript(()=>{
        window.fixtureHistoryReplies=[];
        globalThis.chrome={runtime:{getManifest:()=>({version:'fixture'}),onMessage:{addListener(listener){window.fixtureMessage=listener;}},sendMessage(message,callback){
          if(message.type==='shengjian-task-state')window.fixtureHistoryReplies.push(callback);
          else if(message.type==='shengjian-library-status')return Promise.resolve({ok:true,saved:true,document:!window.missing});
          else if(message.type==='shengjian-open-existing'){window.openedExisting=message;return Promise.resolve({ok:!window.missing,missing:window.missing});}
          else callback?.({ok:true});
        }}};
      });
      await page.goto(url);await page.addStyleTag({path:path.join(root,'brand.css')});await page.addStyleTag({path:path.join(root,'content.css')});
      await page.addStyleTag({path:path.join(root,'page-actions.css')});
      const delivered=`\nfixtureMessage({type:'shengjian-toast',taskUrl:${JSON.stringify(url)},taskId:'fixture-download',stage:'download',message:'下载成功',error:false},{},()=>{});`;
      // Deliver in the same script turn, before the scheduled first frame.
      await page.addScriptTag({content:hosts});
      await page.addScriptTag({path:path.join(root,'page-actions.js')});
      await page.addScriptTag({content:source+(timing==='before-first-frame'?delivered:'')});
      if(timing==='pending-history'){
        await page.waitForFunction(()=>window.fixtureHistoryReplies.length>0);
        await page.evaluate(url=>{
          fixtureMessage({type:'shengjian-toast',taskUrl:url,taskId:'fixture-download',stage:'download',message:'下载成功',error:false},{},()=>{});
          fixtureHistoryReplies.splice(0).forEach(reply=>reply({ok:true,job:{id:'fixture-download',url,status:'downloading',progress:.12}}));
        },url);
      }
      await page.waitForFunction(()=>document.querySelector('.shengjian-feedback-host')?.shadowRoot.querySelector('.card')?.classList.contains('show'));
      await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
      const text=()=>page.locator('.shengjian-feedback-host').evaluate(host=>host.shadowRoot.querySelector('.text').textContent);
      assert.equal(await text(),'下载成功',`${timing}: live terminal feedback must survive startup and late history`);
      const blocksPlayer=await page.locator('.shengjian-feedback-host').evaluate(host=>{
        const rect=host.shadowRoot.querySelector('.card').getBoundingClientRect();
        return document.elementFromPoint(rect.left+rect.width/2,rect.top+rect.height/2)===host;
      });
      assert.equal(blocksPlayer,false,'success feedback lets clicks reach the player');
      await page.evaluate(()=>fixtureMessage({type:'shengjian-toast',taskUrl:'https://www.douyin.com/video/9999999999999999',stage:'failure',message:'下载失败，请在 FoilPage 查看',error:true},{},()=>{}));
      assert.equal(await text(),'下载成功','another video cannot overwrite the current result');
      assert.equal(await page.locator('.shengjian-feedback-host').count(),1,'status updates reuse one card');
      const reader = page.getByRole('button',{name:/打开文稿/});
      await reader.click();
      assert.equal(await reader.innerText(),'阅读');
      assert.deepEqual(await page.evaluate(()=>openedExisting),{type:'shengjian-open-existing',url,destination:'document'});
      await page.evaluate(()=>{ window.missing=true; });
      await reader.click();
      await page.waitForFunction(()=>document.querySelector('.shengjian-transcribe button')?.innerText==='转写');
      const retryNotice='下载失败，请在 FoilPage 查看（若这次未完成：留在当前抖音视频页，按 F5 刷新；等待视频画面加载后，再点「下载」。）';
      await page.evaluate(({url,message})=>fixtureMessage({type:'shengjian-toast',taskUrl:url,taskId:'abc123def456',stage:'failure',message,error:true},{},()=>{}),{url,message:retryNotice});
      await page.waitForTimeout(300);
      const retryGuide=await page.locator('.shengjian-feedback-host').evaluate(host=>{
        const root=host.shadowRoot;const card=root.querySelector('.card');const hint=root.querySelector('.hint');
        const cardRect=card.getBoundingClientRect(),captionRect=document.querySelector('.caption').getBoundingClientRect();
        return{main:root.querySelector('.text').textContent,hint:hint.textContent,visible:card.classList.contains('show'),actionable:hint.classList.contains('actionable'),fontSize:getComputedStyle(hint).fontSize,fontWeight:getComputedStyle(hint).fontWeight,coversCaption:cardRect.left<captionRect.right&&cardRect.right>captionRect.left&&cardRect.top<captionRect.bottom&&cardRect.bottom>captionRect.top,card:{top:cardRect.top,bottom:cardRect.bottom},caption:{top:captionRect.top,bottom:captionRect.bottom}};
      });
      assert.equal(retryGuide.main,'下载失败，请在 FoilPage 查看');
      assert.equal(retryGuide.hint,'若这次未完成：留在当前抖音视频页，按 F5 刷新；等待视频画面加载后，再点「下载」。');
      assert.equal(retryGuide.visible,true,'the retry guidance is visible on terminal failure');
      assert.equal(retryGuide.actionable,true,'the fallback steps use the emphasized hint style');
      assert.equal(retryGuide.fontSize,'13px');
      assert.equal(retryGuide.fontWeight,'600');
      assert.equal(retryGuide.coversCaption,false,`the taller action card remains outside the subtitle/caption area: ${JSON.stringify(retryGuide)}`);
      await page.screenshot({path:path.join(output,`douyin-retry-guide-${timing}.png`),fullPage:true});
      for (const action of ['download','transcribe']) {
        const click = await page.evaluate(action => {
          let preflight;
          let checks = 0;
          chrome.runtime.sendMessage = (msg, cb) => {
            if (msg.type === 'shengjian-check-existing') { checks++; preflight = cb; }
          };
          const button = document.querySelector(`.shengjian-${action} button`);
          const other = document.querySelector(`.shengjian-player-button:not([data-foilpage="${action}"])`);
          const initial = button.getBoundingClientRect();
          const start = performance.now();
          button.click();
          const text = button.innerText;
          const elapsed = performance.now() - start;
          const busy = button.getAttribute('aria-busy');
          button.click();
          other.click();
          const fits = button.scrollWidth <= button.clientWidth && initial.width === button.getBoundingClientRect().width;
          preflight({ok:true,active:true,activeTranscribing:true});
          return {text,elapsed,fits,other:other.innerText,active:button.innerText,checks,busy};
        }, action);
        assert.equal(click.checks,1,'both actions share a single pending request');
        assert.equal(click.busy,'true');
        assert.equal(click.text,'提交中','the first click updates the pressed button before preflight settles');
        assert.equal(click.active,'处理中');
        assert.equal(click.other,action === 'download' ? '转写' : '下载');
        assert.ok(click.fits,'the inline status fits the original player button');
        assert.equal(await page.locator('.shengjian-feedback-host .card.show').count(),0);
        results.push({surface:`douyin-${action}-click`,synchronousFeedbackMs:click.elapsed});
      }
      for (const [stage,message,label] of [['submitted','已提交下载','已提交'],['fallback','正在重试下载','重试中']]) {
        await page.evaluate(({stage,message,url}) => fixtureMessage({
          type:'shengjian-toast', taskUrl:url, taskId:'abc123abc456', stage, message,
        },{},()=>{}), {stage,message,url});
        assert.equal(await page.locator('.shengjian-transcribe button').innerText(),label);
        assert.equal(await page.locator('.shengjian-feedback-host .card.show').count(),0);
      }
      await page.screenshot({path:path.join(output,`douyin-quiet-retry-${timing}.png`),fullPage:true});
      await page.waitForFunction(()=>document.querySelector('.shengjian-transcribe button')?.innerText==='转写');
      assert.equal(await page.locator('.shengjian-transcribe svg').isVisible(),true);
      await page.evaluate(()=>{
        chrome.runtime.sendMessage = (msg, cb) => cb?.(msg.type === 'shengjian-page-submit'
          ? {ok:true,job:{id:'abc123abc456',status:'downloading'}} : {ok:true});
        document.querySelector('.shengjian-transcribe button').click();
      });
      await page.waitForFunction(()=>document.querySelector('.shengjian-transcribe button')?.innerText==='转写');
      assert.equal(await page.locator('.shengjian-feedback-host .card.show').count(),0,'an existing receipt leaves no busy button or card');
      assert.deepEqual(errors,[]);results.push({surface:`douyin-startup-${timing}`,liveOutcomePreserved:true,lateHistoryIgnored:timing==='pending-history',otherVideoIgnored:true});
      results.push({surface:`douyin-retry-guide-${timing}`,mainNotice:retryGuide.main,actionableHint:true,visible:true});
    }finally{await page.close();}
  }
}

async function verifyCompactPlayerFeedback(browser, [id, label, url, script, stylesheet]) {
  const page = await browser.newPage({ viewport: { width: 352, height: 700 }, reducedMotion: 'reduce' });
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  try {
    await page.route(url, route => route.fulfill({ contentType: 'text/html', body: playerHtml(label) }));
    await page.addInitScript(() => {
      globalThis.chrome = { runtime: {
        getManifest: () => ({ version: 'fixture' }),
        onMessage: { addListener(listener) { globalThis.fixtureMessage = listener; } },
        sendMessage(_message, callback) { callback?.({ ok: true }); },
      } };
    });
    await page.goto(url);
    await page.addStyleTag({ content: '.layout{margin-inline:12px}.caption{white-space:normal;width:max-content;max-width:calc(100% - 44px)}' });
    await page.addStyleTag({ path: path.join(root, 'brand.css') });
    await page.addStyleTag({ path: path.join(root, stylesheet) });
    await page.addStyleTag({path:path.join(root,'page-actions.css')});
    if (id === 'douyin') await page.addScriptTag({ path: path.join(root, 'douyin-hosts.js') });
    else await page.addScriptTag({ path: path.join(root, 'ui-contract.js') });
    await page.addScriptTag({path:path.join(root,'page-actions.js')});
    await page.addScriptTag({ path: path.join(root, script) });
    const message = '正文转写成功，标题处理失败。文稿仍已保留，请在 FoilPage 任务页打开这条记录，核对原稿和整理稿，查看标题处理失败的具体原因。';
    await page.evaluate(({ message, url }) => fixtureMessage({
      type: 'shengjian-toast', stage: 'failure', taskId: 'abc123def456', taskUrl: url, message, error: true,
    }, {}, () => {}), { message, url });
    const selector = id === 'douyin' ? '.shengjian-feedback-host .card' : id === 'bilibili' ? '.shengjian-bili-pill' : '.shengjian-yt-pill';
    const card = page.locator(selector);
    const close = card.getByRole('button', { name: '关闭提示' });
    await card.scrollIntoViewIfNeeded();
    const layout = await card.evaluate((element, id) => {
      const rect = element.getBoundingClientRect();
      const picture = document.querySelector('video').getBoundingClientRect();
      const text = element.querySelector(id === 'douyin' ? '.text' : '.sj-text');
      return {
        wraps: text.offsetHeight > parseFloat(getComputedStyle(text).lineHeight),
        fits: rect.left >= 0 && rect.right <= innerWidth && rect.bottom <= innerHeight + 1,
        pictureCovered: rect.top < picture.bottom && rect.bottom > picture.top,
      };
    }, id);
    assert.ok(layout.wraps && layout.fits, `${id}: long feedback wraps within the window (${JSON.stringify(layout)})`);
    if (id !== 'douyin') assert.equal(layout.pictureCovered, false, `${id}: feedback remains outside its picture`);
    await page.screenshot({ path: path.join(output, `${id}-compact-error.png`), fullPage: true });
    if (id === 'bilibili') {
      await page.evaluate(() => {
        const bar = document.querySelector('.bpx-player-control-bottom');
        for (const side of ['left', 'right']) {
          const group = document.createElement('div');
          group.className = `bpx-player-control-bottom-${side}`;
          group.style.cssText = `position:absolute;${side}:0;width:40px;height:36px`;
          bar.append(group);
        }
      });
      await page.locator('.shengjian-bili-host.in-controls').waitFor();
      assert.equal(await card.evaluate(element => Boolean(element.closest('.bpx-player-container'))), false,
        'Bilibili error remains outside the player when controls move into the native bar');
    }
    await close.focus();
    await page.keyboard.press('Escape');
    assert.equal(await card.evaluate(element => element.inert), true, `${id}: hidden feedback is immediately inert`);
    if (id === 'douyin') {
      assert.equal(await card.evaluate(element => {
        const rect = element.getBoundingClientRect();
        return document.elementFromPoint(rect.x + 10, rect.y + 10) === element.getRootNode().host;
      }), false, 'closed feedback must release the underlying player');
      for (let i = 0; i < 4; i++) {
        await page.keyboard.press('Tab');
        assert.equal(await card.evaluate(element => element.getRootNode().activeElement !== null), false);
      }
    } else {
      assert.equal(await page.evaluate(() => document.activeElement.dataset.shengjianAction), 'download');
    }
    assert.deepEqual(errors, []);
    results.push({ surface: `${id}-compact-error`, ...layout, dismissibleByKeyboard: true });
  } finally { await page.close(); }
}

async function verifyDouyinPlayerLayout(browser) {
  const url = 'https://www.douyin.com/video/1234567890123456';
  const page = await browser.newPage({ viewport: { width: 1024, height: 840 } });
  page.setDefaultTimeout(5000);
  try {
    await page.route(url, route => route.fulfill({
      contentType: 'text/html',
      body: `<!doctype html><meta charset="utf-8"><style>
        body { margin: 0; }
        .feed { position: relative; width: 840px; height: 470px; }
        .xgplayer { position: relative; width: 100%; height: 100%; }
        xg-video-container { display: block; position: absolute; inset: 0 0 48px; overflow: hidden; }
        video { display: block; position: absolute; width: 100%; height: 100%; }
        .xg-right-grid { display: flex; position: absolute; bottom: 8px; right: 16px; width: 160px; height: 32px; }
      </style><div class="feed" data-e2e="feed-active-video" data-e2e-vid="1234567890123456">
        <div class="xgplayer"><xg-video-container class="xg-video-container"><video></video></xg-video-container></div>
      </div>`,
    }));
    await page.addInitScript(() => {
      globalThis.chrome = { runtime: {
        getManifest: () => ({ version: 'fixture' }),
        onMessage: { addListener() {} },
        sendMessage(_message, callback) { callback?.({ ok: true }); },
      } };
    });
    await page.goto(url);
    await page.addStyleTag({ path: path.join(root, 'brand.css') });
    await page.addStyleTag({ path: path.join(root, 'content.css') });
    await page.addStyleTag({path:path.join(root,'page-actions.css')});
    await page.addScriptTag({ path: path.join(root, 'douyin-hosts.js') });
    await page.addScriptTag({path:path.join(root,'page-actions.js')});
    await page.addScriptTag({ path: path.join(root, 'content.js') });
    await page.locator('.shengjian-floating-control').first().waitFor();
    const geometry = () => page.evaluate(() => {
      const container = document.querySelector('xg-video-container');
      return {
        position: getComputedStyle(container).position,
        containerHeight: container.getBoundingClientRect().height,
        videoHeight: container.querySelector('video').getBoundingClientRect().height,
        controlParent: document.querySelector('.shengjian-player-control').parentElement.tagName,
        hostCount: document.querySelectorAll('.shengjian-player-host').length,
      };
    });
    await page.evaluate(() => document.querySelector('xg-video-container').classList.add('xgplayer-sr'));
    await page.waitForTimeout(1300);
    const superResolution = await geometry();
    assert.equal(superResolution.position, 'absolute', 'super-resolution must retain the native video positioning');
    assert.equal(superResolution.videoHeight, 422, 'the video must retain its height after super-resolution activates');
    assert.equal(superResolution.controlParent, 'DIV', 'floating controls belong to the outer player');
    assert.equal(superResolution.hostCount, 0, 'a positioned native player needs no extension positioning');

    await page.evaluate(() => {
      const player = document.querySelector('.xgplayer');
      player.style.position = 'absolute';
      document.querySelector('xg-video-container').classList.add('shengjian-player-host');
    });
    await page.waitForTimeout(1300);
    assert.equal(await page.locator('.xgplayer').evaluate(e => getComputedStyle(e).position), 'absolute');
    assert.equal((await geometry()).videoHeight, 422, 'stale inner-host markers must be removed');

    await page.evaluate(() => {
      const player = document.querySelector('.xgplayer');
      player.style.position = 'static';
    });
    await page.waitForTimeout(1300);
    assert.equal(await page.locator('.xgplayer').evaluate(e => getComputedStyle(e).position), 'relative');
    assert.equal((await geometry()).hostCount, 1, 'static fallback hosts still anchor floating controls');

    await page.evaluate(() => {
      const grid = document.createElement('div');
      grid.className = 'xg-right-grid';
      document.querySelector('.xgplayer').appendChild(grid);
    });
    await page.locator('.xg-right-grid .shengjian-player-control').first().waitFor();
    assert.equal((await geometry()).hostCount, 0, 'native controls release the fallback host positioning');
    assert.equal(await page.locator('.shengjian-floating-control').count(), 0);
    assert.equal(await page.locator('.xg-right-grid .shengjian-player-control').count(), 2);
    results.push({ surface: 'douyin-player-layout', superResolution, nativePositionPreserved: true, fallbackReleased: true });
  } finally {
    await page.close();
  }
}

async function verifyDouyinCommentDrawerCoords(browser) {
  const url = 'https://www.douyin.com/?recommend=1';
  const page = await browser.newPage({ viewport: { width: 1260, height: 900 }, reducedMotion: 'reduce' });
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on('pageerror', err => errors.push(err.message));
  try {
    await page.route(url, route => route.fulfill({
      contentType: 'text/html',
      body: `<!doctype html><meta charset="utf-8"><style>
        *{box-sizing:border-box}
        body{margin:0;background:#161823;color:#fff;font:13px system-ui;overflow:hidden}
        .sidebar-nav{position:fixed;left:0;top:0;bottom:0;width:75px;background:#161823;border-right:1px solid #262938}
        .slide-wrap{position:fixed;left:75px;top:56px;width:1117px;height:830px;background:#000}
        .xgplayer{position:relative;width:1117px;height:830px;background:#0a0b10}
        xg-video-container{display:block;position:absolute;left:0;top:0;width:777px;height:786px;background:radial-gradient(ellipse at 40% 45%,#36485e,#141922 65%,#090b10)}
        video{display:block;width:100%;height:100%}
        .action-rail{position:absolute;left:715px;bottom:86px;width:54px;display:flex;flex-direction:column;gap:14px;align-items:center;color:#e8edf5;font-size:12px}
        .action-rail span{width:38px;height:38px;border-radius:50%;background:#ffffff1a;display:grid;place-items:center}
        xg-controls{display:block;position:absolute;left:0;bottom:0;width:777px;height:44px;background:#000}
        xg-progress{position:absolute;top:0;left:14px;right:14px;height:3px;background:linear-gradient(to right,#fff 10%,#ffffff45 10%)}
        .xg-inner-controls{display:flex;align-items:center;justify-content:space-between;width:777px;height:44px;padding:0 14px}
        .xg-left-grid{display:flex;align-items:center;gap:10px;flex:1 1 auto;min-width:0;height:36px}
        .xg-left-time{white-space:nowrap;color:#d6dce6}
        .danmu-wrap{display:flex;align-items:center;flex:1 1 auto;min-width:0;height:36px;background:transparent}
        .danmu-toggle{flex:0 0 auto;width:30px;height:28px;border:0;border-radius:6px;background:transparent;color:#fff}
        .danmu-input{display:none;flex:0 0 360px;height:28px;border-radius:14px;background:rgba(255,255,255,.16);color:#ccc;padding:0 12px;line-height:28px}
        .danmu-input.is-open{display:block}
        .xg-right-grid{display:flex;flex-direction:row-reverse;align-items:center;gap:6px;height:36px;flex:0 0 auto}
        .xg-native-btn{display:inline-flex;align-items:center;justify-content:center;min-width:30px;height:24px;padding:0 5px;color:#dfe5ee;font-size:12px;white-space:nowrap}
        #videoSideBar{position:absolute;right:0;top:0;width:340px;height:830px;background:#20222e;border-left:1px solid #303344;display:flex;flex-direction:column;justify-content:space-between;padding:16px}
        .comment-input{height:40px;border-radius:10px;background:#2e3142;color:#9aa2b4;display:flex;align-items:center;padding:0 12px}
      </style>
      <div class="sidebar-nav"></div>
      <div class="slide-wrap" data-e2e="feed-active-video" data-e2e-vid="7718318172047486395">
        <div class="xgplayer">
          <xg-video-container class="xg-video-container"><video></video></xg-video-container>
          <div class="action-rail"><span>赞</span><span>评</span><span>藏</span><span>转</span></div>
          <xg-controls class="xgplayer-controls">
            <xg-progress></xg-progress>
            <div class="xg-inner-controls">
              <div class="xg-left-grid">
                <span class="xg-left-time">00:24 / 04:01</span>
                <div class="danmu-wrap">
                  <button type="button" class="danmu-toggle">弹</button>
                  <div class="danmu-input">发一条友善的弹幕见证当下</div>
                </div>
              </div>
              <div class="xg-right-grid">
                <xg-icon class="xg-native-btn">全屏</xg-icon>
                <xg-icon class="xg-native-btn">宽屏</xg-icon>
                <xg-icon class="xg-native-btn">音量</xg-icon>
                <xg-icon class="xg-native-btn">小窗</xg-icon>
                <xg-icon class="xg-native-btn">1.5x</xg-icon>
                <xg-icon class="xg-native-btn">齿轮</xg-icon>
              </div>
            </div>
          </xg-controls>
          <aside id="videoSideBar">
            <div>全部评论 (2611)</div>
            <div class="comment-input">留下你的精彩评论吧</div>
          </aside>
        </div>
      </div>`,
    }));
    await page.addInitScript(() => {
      globalThis.chrome = { runtime: {
        getManifest: () => ({ version: '0.1.12' }),
        onMessage: { addListener() {} },
        sendMessage(_message, callback) { callback?.({ ok: true }); },
      } };
    });
    await page.goto(url);
    await page.addStyleTag({ path: path.join(root, 'brand.css') });
    await page.addStyleTag({ path: path.join(root, 'content.css') });
    await page.addStyleTag({ path: path.join(root, 'page-actions.css') });
    await page.addScriptTag({ path: path.join(root, 'douyin-hosts.js') });
    await page.addScriptTag({ path: path.join(root, 'page-actions.js') });
    await page.addScriptTag({ path: path.join(root, 'content.js') });

    // 1) 透明左侧占位 + 评论抽屉展开：按钮必须留在原生 .xg-right-grid 空白中段，不误踢到评论区。
    await page.locator('.xg-right-grid .shengjian-player-control').first().waitFor();
    const docked = await page.evaluate(() => {
      const dl = document.querySelector('.shengjian-download').getBoundingClientRect();
      const tr = document.querySelector('.shengjian-transcribe').getBoundingClientRect();
      const drawer = document.querySelector('#videoSideBar').getBoundingClientRect();
      const toggle = document.querySelector('.danmu-toggle').getBoundingClientRect();
      return { dl: { l: dl.left, r: dl.right, t: dl.top, b: dl.bottom }, tr: { l: tr.left, r: tr.right, t: tr.top, b: tr.bottom }, drawerLeft: drawer.left, toggleRight: toggle.right };
    });
    assert.ok(docked.dl.l > docked.toggleRight, `docked download must stay right of danmu toggle: ${JSON.stringify(docked)}`);
    assert.ok(docked.tr.r < docked.drawerLeft, `docked transcribe must stay strictly left of comment drawer: ${JSON.stringify(docked)}`);
    await page.screenshot({ path: path.join(output, 'douyin-drawer-docked.png') });

    // Split-view resize without a window resize: only icons fit in the gap.
    const resizeBar = width => page.evaluate(width => {
      for (const el of document.querySelectorAll('xg-video-container,xg-controls,.xg-inner-controls')) {
        el.style.width = width + 'px';
      }
      document.querySelector('.action-rail').style.left = (width - 62) + 'px';
    }, width);
    const controls = page.locator('.xg-right-grid .shengjian-player-button');
    assert.deepEqual(await controls.evaluateAll(nodes => nodes.map(n => n.offsetWidth)), [48,48]);
    await resizeBar(480);
    await page.waitForSelector('.xg-right-grid[data-shengjian-compact] .shengjian-download');
    const narrow = await page.evaluate(() => {
      const elements = Array.from(document.querySelectorAll('.xg-left-time,.danmu-toggle,.xg-native-btn,.shengjian-player-button'));
      const boxes = elements.map(el => el.getBoundingClientRect()).sort((a,b) => a.left-b.left);
      const progress = document.querySelector('xg-progress').getBoundingClientRect();
      const bar = document.querySelector('xg-controls').getBoundingClientRect();
      const buttons = Array.from(document.querySelectorAll('.shengjian-player-button'));
      return {
        hit:elements.every(el => {
          const rect = el.getBoundingClientRect();
          return el.contains(document.elementFromPoint(rect.x + rect.width/2,rect.y + rect.height/2));
        }),
        fits:boxes.every((r,i) => r.top >= progress.bottom && r.left >= bar.left && r.right <= bar.right
          && (!i || r.left >= boxes[i-1].right)),
        sizes:buttons.map(b => b.offsetWidth),
        labels:buttons.map(b => b.getAttribute('aria-label')).sort(),
        icons:buttons.every(b => b.querySelector('svg').getBoundingClientRect().width >= 16
          && b.lastElementChild.offsetWidth <= 1 && b.title === b.getAttribute('aria-label')),
      };
    });
    assert.deepEqual(narrow, {hit:true,fits:true,sizes:[30,30],labels:['下载当前视频','转写当前视频'],icons:true});
    const clip = {x:75, y:712, width:480, height:174};
    await page.screenshot({path:path.join(output,'douyin-narrow-inline.png'),clip});
    await page.evaluate(() => {
      const original = chrome.runtime.sendMessage;
      chrome.runtime.sendMessage = (message,callback) => {
        if (message.type !== 'shengjian-check-existing') return original(message,callback);
        window.finishCheck = () => callback({ok:true,active:true,activeTranscribing:true});
      };
    });
    const button = page.getByRole('button',{name:'转写当前视频'});
    await button.click();
    assert.equal(await button.innerText(),'提交');
    assert.equal(await button.getAttribute('title'),'正在提交…');
    assert.ok(await button.evaluate(el => el.scrollWidth <= el.clientWidth && el.offsetWidth === 30));
    await page.screenshot({path:path.join(output,'douyin-narrow-feedback.png'),clip});
    // Hold the request open through an actual fallback and redock.
    await resizeBar(420);
    await page.waitForSelector('.shengjian-floating-control button[aria-busy=true]');
    assert.equal(await button.innerText(),'提交中');
    assert.ok(await page.locator('.danmu-toggle').evaluate(el => {
      const r = el.getBoundingClientRect();
      return el.contains(document.elementFromPoint(r.x + r.width/2, r.y + r.height/2));
    }), 'the toggle stays clickable even when its transparent wrapper shrinks to zero width');
    await page.screenshot({path:path.join(output,'douyin-narrow-fallback.png'),clip:{...clip,width:420}});
    await resizeBar(480);
    await page.waitForSelector('.xg-right-grid[data-shengjian-compact] button[aria-busy=true]');
    assert.equal(await button.innerText(),'提交');
    assert.equal(await page.locator('.shengjian-player-button').count(),2);
    await resizeBar(777);
    await page.waitForFunction(() => document.querySelector('.shengjian-transcribe button')?.innerText === '提交中');
    assert.deepEqual(await controls.evaluateAll(nodes => nodes.map(n => n.offsetWidth)), [48,48]);
    await page.evaluate(() => window.finishCheck());
    assert.equal(await button.innerText(),'处理中');
    await page.waitForFunction(() => document.querySelector('.shengjian-transcribe button')?.innerText === '转写');

    // 2) 实机半屏无抽屉态（1260px，宽 421px 弹幕输入框 + 连播/清屏/智能全展开，天然空隙仅 ~39px）：
    //    收窄过宽的弹幕输入框保留完整占位词与「发送」，让「下载 / 转写」稳稳留在底栏内，不飘到画面上！
    await page.evaluate(() => {
      document.querySelector('#videoSideBar').style.display = 'none';
      document.querySelector('xg-video-container').style.width = '1117px';
      document.querySelector('xg-controls').style.width = '1117px';
      document.querySelector('.xg-inner-controls').style.width = '1117px';
      document.querySelector('.action-rail').style.left = '1055px';
      const rightGrid = document.querySelector('.xg-right-grid');
      for (const label of ['智能', '清屏', '连播']) {
        const icon = document.createElement('xg-icon');
        icon.className = label === '连播' ? 'xg-native-btn xgplayer-autoplay-setting' : 'xg-native-btn';
        icon.style.minWidth = label === '智能' ? '42px' : '58px';
        icon.textContent = label;
        rightGrid.appendChild(icon);
      }
      const input = document.querySelector('.danmu-input');
      input.classList.add('is-open');
      // 模拟半屏下弹幕框撑满中段（仅留 ~35px 缝隙，必须触发可逆收窄才能把按钮留在底栏内）
      input.style.cssText = 'display:flex;align-items:center;justify-content:space-between;flex:0 0 510px;width:510px;padding:0 10px 0 14px';
      input.innerHTML = '<span style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis">😊 发一条友好的弹幕吧</span><button type="button" style="flex:0 0 auto;border:0;border-radius:10px;background:#444;color:#fff;padding:2px 10px">发送</button>';
      window.dispatchEvent(new Event('resize'));
    });
    await page.waitForTimeout(250);
    await page.locator('.xg-right-grid .shengjian-player-control').first().waitFor();
    const halfscreen = await page.evaluate(() => {
      const dl = document.querySelector('.shengjian-download').getBoundingClientRect();
      const tr = document.querySelector('.shengjian-transcribe').getBoundingClientRect();
      const pill = document.querySelector('.danmu-input').getBoundingClientRect();
      const sendBtn = document.querySelector('.danmu-input button').getBoundingClientRect();
      const bar = document.querySelector('.xg-inner-controls').getBoundingClientRect();
      const floatingCount = document.querySelectorAll('.shengjian-floating-control, .shengjian-page-floating').length;
      return {
        floatingCount,
        dl: { l: dl.left, r: dl.right, t: dl.top, b: dl.bottom },
        tr: { l: tr.left, r: tr.right, t: tr.top, b: tr.bottom },
        pill: { l: pill.left, r: pill.right, w: pill.width },
        sendRight: sendBtn.right,
        barRight: bar.right,
      };
    });
    assert.equal(halfscreen.floatingCount, 0, `half-screen with wide danmaku bar must stay docked in control bar: ${JSON.stringify(halfscreen)}`);
    assert.ok(halfscreen.dl.l >= halfscreen.pill.r - 1, `docked download must not overlap compacted danmaku pill: ${JSON.stringify(halfscreen)}`);
    assert.ok(halfscreen.pill.w < 500 && halfscreen.pill.w >= 180 && halfscreen.sendRight <= halfscreen.pill.r + 2, `danmaku pill must compact cleanly while keeping send button intact: ${JSON.stringify(halfscreen)}`);
    assert.ok(halfscreen.tr.r <= halfscreen.barRight, `controls must stay inside control bar right edge: ${JSON.stringify(halfscreen)}`);
    await page.screenshot({ path: path.join(output, 'douyin-halfscreen-danmaku-docked.png') });

    // 3) 极窄画面区 + 评论抽屉展开（弹幕栏已不能再压到 180px 以下的真实碰撞）：退回播放器内浮动位，
    //    锚定在视频画面区右侧、控制栏顶边上方 10px，绝不飘进评论抽屉也不上漂到半空。
    await page.evaluate(() => {
      document.querySelector('#videoSideBar').style.display = 'flex';
      document.querySelector('xg-video-container').style.width = '777px';
      document.querySelector('xg-controls').style.width = '777px';
      document.querySelector('.xg-inner-controls').style.width = '777px';
      document.querySelector('.action-rail').style.left = '715px';
      const rightGrid = document.querySelector('.xg-right-grid');
      for (const el of Array.from(rightGrid.querySelectorAll('.xg-native-btn')).slice(6)) el.remove();
      const input = document.querySelector('.danmu-input');
      input.style.cssText = 'display:flex;align-items:center;justify-content:space-between;flex:0 0 360px;width:360px;padding:0 10px';
      input.textContent = '00:24 / 04:01'; // non-danmaku fixed obstacle so compaction cannot solve it
      window.dispatchEvent(new Event('resize'));
    });
    await page.locator('.shengjian-floating-control').first().waitFor();
    const floating = await page.evaluate(() => {
      const dl = document.querySelector('.shengjian-download').getBoundingClientRect();
      const tr = document.querySelector('.shengjian-transcribe').getBoundingClientRect();
      const drawer = document.querySelector('#videoSideBar').getBoundingClientRect();
      const stage = document.querySelector('xg-video-container').getBoundingClientRect();
      const bar = document.querySelector('.xg-inner-controls').getBoundingClientRect();
      return {
        dl: { l: dl.left, r: dl.right, t: dl.top, b: dl.bottom },
        tr: { l: tr.left, r: tr.right, t: tr.top, b: tr.bottom },
        drawerLeft: drawer.left, stageLeft: stage.left, stageRight: stage.right, barTop: bar.top,
      };
    });
    assert.ok(floating.dl.l >= floating.stageLeft + 8, `floating download must stay inside video stage left: ${JSON.stringify(floating)}`);
    assert.ok(floating.tr.r <= floating.drawerLeft - 68, `floating transcribe must clear right action rail & stay completely out of comment drawer: ${JSON.stringify(floating)}`);
    assert.ok(floating.barTop - floating.tr.b >= 6 && floating.barTop - floating.tr.b <= 20, `floating buttons must sit cleanly right above control bar: ${JSON.stringify(floating)}`);
    await page.screenshot({ path: path.join(output, 'douyin-drawer-floating.png') });

    // 4) 左侧障碍收起后：即使外层 .xgplayer 宽度未变，布局指纹变化必须让按钮自动回锚原生底栏。
    await page.evaluate(() => {
      const input = document.querySelector('.danmu-input');
      input.classList.remove('is-open');
      input.style.cssText = '';
    });
    await page.locator('.xg-right-grid .shengjian-player-control').first().waitFor();
    assert.equal(await page.locator('.shengjian-floating-control').count(), 0, 'controls must auto-redock when left obstacle clears');

    // 5) 极端退回 document.body 页面级浮动位时：也必须锚定视频画面区与控制栏上方，绝不飘到评论抽屉上方。
    const pageFloating = await page.evaluate(() => {
      const internals = window.__shengjianContentInternals;
      const grid = document.querySelector('.xg-right-grid');
      const player = document.querySelector('.xgplayer');
      internals.rejectContainer(grid, '7718318172047486395', 60000);
      internals.rejectContainer(player, '7718318172047486395', 60000);
      window.dispatchEvent(new Event('hashchange'));
      return true;
    });
    assert.equal(pageFloating, true);
    await page.locator('.shengjian-page-floating').first().waitFor();
    const pageFloatRects = await page.evaluate(() => {
      const dl = document.querySelector('.shengjian-download').getBoundingClientRect();
      const tr = document.querySelector('.shengjian-transcribe').getBoundingClientRect();
      const drawer = document.querySelector('#videoSideBar').getBoundingClientRect();
      const bar = document.querySelector('.xg-inner-controls').getBoundingClientRect();
      return { dl: { l: dl.left, r: dl.right, t: dl.top, b: dl.bottom }, tr: { l: tr.left, r: tr.right, t: tr.top, b: tr.bottom }, drawerLeft: drawer.left, barTop: bar.top };
    });
    assert.ok(pageFloatRects.tr.r <= pageFloatRects.drawerLeft - 68, `page-floating controls must anchor to video stage, never comment drawer: ${JSON.stringify(pageFloatRects)}`);
    assert.ok(pageFloatRects.barTop - pageFloatRects.tr.b >= 6 && pageFloatRects.barTop - pageFloatRects.tr.b <= 20, `page-floating buttons must align cleanly above control bar: ${JSON.stringify(pageFloatRects)}`);
    await page.screenshot({ path: path.join(output, 'douyin-drawer-page-floating.png') });

    assert.deepEqual(errors, []);
    results.push({ surface: 'douyin-comment-drawer-coords', docked, narrow, halfscreen, floating, pageFloatRects });
  } finally {
    await page.close();
  }
}

async function verifyPopupPairing(browser, popupUrl) {
  for (const configured of [true, false]) {
    const page = await browser.newPage({viewport:{width:360,height:600},reducedMotion:'reduce'});
    page.setDefaultTimeout(5000);
    let allowed = false, authorized = false;
    const attempts = [];
    const token = 'fixture-token-for-browser-pairing-'.repeat(2);
    try {
      await page.addInitScript(storedToken => {
        let current = storedToken;
        globalThis.chrome = {
          runtime:{getManifest:()=>({version:'0.1.5'}),sendMessage:async()=>({ok:true,tasks:[]})},
          storage:{local:{
            get:async()=>({localApiToken:current}),
            set:async values=>{current=values.localApiToken;},
          }},
          tabs:{query:async()=>[{url:'https://www.youtube.com/watch?v=fixture123'}]},
        };
      }, configured ? token : '');
      await page.route('http://127.0.0.1:18765/**', async route => {
        const endpoint = new URL(route.request().url()).pathname;
        const respond = (json, status = 200) => route.fulfill({
          json, status, headers:{'access-control-allow-origin':'*'},
        });
        if (endpoint === '/health') {
          return respond({service:'VideoToArticle',api_version:'1',configured:configured || authorized,extension_latest:'0.1.5'});
        }
        if (endpoint === '/v1/downloads') {
          if (route.request().method() === 'OPTIONS') {
            return authorized ? route.fulfill({status:204,headers:{'access-control-allow-origin':'*'}})
              : respond({error:{code:'origin_denied',message:'扩展来源未授权'}},403);
          }
          return route.request().headers().authorization === `Bearer ${token}`
            ? respond({jobs:[]}) : respond({error:{code:'unauthorized',message:'连接令牌无效'}},401);
        }
        if (endpoint === '/v1/show') {
          assert.deepEqual(route.request().postDataJSON(),{page:'browser'});
          return respond({shown:true});
        }
        attempts.push(endpoint);
        if (configured && endpoint === '/v1/setup') {
          return respond({error:{code:'origin_denied',message:'已有其他扩展与 FoilPage 连接'}},403);
        }
        if (!allowed) return respond({error:{code:'pairing_closed',message:'请先允许连接'}},403);
        authorized = true;
        return respond({token});
      });

      await page.goto(popupUrl);
      await page.waitForFunction(() => document.querySelector('#connectionText').textContent === '未连接');
      assert.equal(await page.locator('#pagePanel').isVisible(),false,'a saved but rejected token cannot expose page actions');
      if (configured) {
        assert.match(await page.locator('#message').textContent(),/重新配对/);
        await page.locator('#connect').click();
        await page.waitForFunction(() => !document.querySelector('#connect').disabled);
        assert.equal(authorized,false,'switching cannot succeed before desktop approval');
        await page.locator('#openApp').click();
        await page.waitForFunction(() => document.querySelector('#message').textContent.includes('已在 FoilPage'));
        assert.match(await page.locator('#message').textContent(),/重新配对/);
      }
      allowed = true;
      await page.locator('#connect').click();
      await page.waitForFunction(() => document.querySelector('#connectionText').textContent === '已连接');
      await page.locator('#pagePanel').waitFor();
      assert.equal(await page.locator('#openApp').isVisible(),false);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
      assert.deepEqual(attempts,configured ? ['/v1/pair','/v1/pair'] : ['/v1/setup']);
    } finally {
      await page.close();
    }
  }
  results.push({surface:'popup-pairing',switchAfterApproval:true,firstSetup:true,rejectedToken:true});
}

async function verifyPlayerLaunch(browser, [id, label, url, script, stylesheet]) {
  const page = await browser.newPage({viewport:{width:1024,height:840},reducedMotion:'reduce'});
  page.setDefaultTimeout(6000);
  try {
    await page.route(url, route => route.fulfill({contentType:'text/html',body:playerHtml(label)}));
    await page.addInitScript(() => {
      window.submissions = [];
      window.launches = [];
      globalThis.chrome = {runtime:{getManifest:()=>({version:'0.1.5'}),onMessage:{addListener(){}},
        sendMessage(message, callback) {
          if (message.type !== 'shengjian-page-submit') { callback?.({ok:true}); return; }
          window.submissions.push(message.transcribe);
          callback(message.transcribe ? {ok:false,needs_connection:true}
            : {ok:true,job:{id:'fixture-request',queued:true}});
        },
      }};
      document.addEventListener('click', event => {
        const link = event.target.closest('a[href="foilpage://launch"]');
        if (!link) return;
        event.preventDefault();
        window.launches.push(navigator.userActivation.isActive);
      }, true);
    });
    await page.goto(url);
    await page.addStyleTag({path:path.join(root,'brand.css')});
    await page.addStyleTag({path:path.join(root,stylesheet)});
    await page.addStyleTag({path:path.join(root,'page-actions.css')});
    if (id === 'douyin') await page.addScriptTag({path:path.join(root,'douyin-hosts.js')});
    else await page.addScriptTag({path:path.join(root,'ui-contract.js')});
    await page.addScriptTag({path:path.join(root,'page-actions.js')});
    await page.addScriptTag({path:path.join(root,script)});
    for (const action of ['download','transcribe']) {
      const selector = `[data-shengjian-action="${action}"]`;
      await page.locator(id === 'douyin' ? `${selector} button` : selector).first().click();
      const open = page.getByText('打开 FoilPage',{exact:true});
      if (id === 'douyin') {
        assert.equal(await page.getByRole('dialog').getByRole('button', { name: '取消' }).evaluate(
          button => button.getRootNode().activeElement === button), true);
      }
      await open.focus();
      await page.keyboard.press('Enter');
      const state = await page.evaluate(() => ({submissions:window.submissions, launches:window.launches}));
      assert.deepEqual(state.submissions,action === 'download' ? [false] : [false,true]);
      assert.deepEqual(state.launches,action === 'download' ? [true] : [true,true]);
    }
    results.push({surface:`${id}-open-desktop`,queuedDownload:true,needsPairingTranscribe:true,userActivation:true});
  } finally { await page.close(); }
}

async function verifyManifestActions(browser) {
  const manifest = JSON.parse(await fs.readFile(path.join(root, "manifest.json"), "utf8"));
  for (const [platform, url, body, expected] of [
    ["x", "https://x.com/original/status/123456",
      '<article id="original" data-testid="tweet"><a href="/original/status/123456"><time>主帖</time></a><div role="group">主帖互动</div></article>'
      + '<article id="reply" data-testid="tweet"><a href="/reply/status/222222"><time>其他回复</time></a><video></video><div role="group">回复互动</div></article>',
      "https://x.com/original/status/123456"],
    ["bili", "https://www.bilibili.com/video/BV1234567890?p=2&from=fixture",
      '<div id="playerWrap"><div id="bilibili-player"><video></video></div></div>',
      "https://www.bilibili.com/video/BV1234567890?p=2"],
    ["youtube", "https://www.youtube.com/watch?v=abcdef12345&list=fixture",
      '<div id="player-container-outer"><video></video></div>', "https://www.youtube.com/watch?v=abcdef12345"],
  ]) {
    const page = await browser.newPage({ viewport: {width: 536, height: 640}, reducedMotion: "reduce", offline: true });
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    page.setDefaultTimeout(4000);
    try {
      const entry = manifest.content_scripts.find(item => item.js.includes(`content-${platform}.js`));
      await page.route("**/*", route => route.request().url() === url ? route.fulfill({contentType:"text/html; charset=utf-8",
        body:'<style>body{background:#f6f9f7;color:#183c32;margin:18px;font:14px system-ui}article{border-bottom:1px solid #aac4b4;padding-block:10px}div[role=group]{padding-block:8px}video{display:block;width:100%;height:184px;background:#243932}a{display:block;color:#174a34;margin-bottom:8px}</style>'+body}) : route.abort());
      await page.addInitScript(() => {
        window.sent = [];
        globalThis.chrome = {runtime:{id:"fixture", onMessage:{addListener(fn){window.dispatchFixture=fn;}},
          sendMessage(message, callback) {
            sent.push(message);
            if (message.type === "shengjian-library-status") return Promise.resolve({ok:true,saved:true,document:!window.missing});
            if (message.type === "shengjian-open-existing") {
              if (window.holdOpen) return new Promise(resolve=>{ window.completeOpen = resolve; });
              return Promise.resolve({ok:!window.missing,missing:window.missing});
            }
            if (message.type === "shengjian-check-existing") {
              const finish = () => callback({ok:true, done:true,document:true});
              if (window.holdCheck) window.finishCheck = finish;
              else finish();
            }
            else if (message.type === "shengjian-page-submit") callback({ok:true, job:{id:"fixture",status:"downloading"}});
            else callback({ok:true});
          }}};
      });
      await page.goto(url);
      for (const css of entry.css) await page.addStyleTag({path:path.join(root, css)});
      for (const js of entry.js) await page.addScriptTag({path:path.join(root, js)});
      if (platform === "x") {
        assert.equal(await page.locator(".shengjian-x-host").count(), 0);
        assert.equal(await page.evaluate(()=>sent.length), 0, "never query the original based on media in a reply");
        await page.evaluate(() => document.querySelector("#original a").after(document.createElement("video")));
        await page.locator("#original .shengjian-x-host").waitFor();
        assert.equal(await page.locator("#reply .shengjian-x-host").count(), 0);
      }
      const button = page.locator('[data-shengjian-action="download"]');
      const badge = page.locator(".foilpage-library");
      await badge.getByRole("button",{name:/已保存/}).click();
      const reader = page.getByRole("button",{name:/打开文稿/});
      assert.equal(await badge.getByRole("button").count(),1);
      await reader.evaluate(node=>node.click());
      await reader.click();
      assert.equal(await reader.innerText(),"阅读");
      assert.deepEqual(await page.evaluate(()=>sent.filter(m=>m.type==="shengjian-open-existing").map(m=>[m.url,m.destination])),
        [[expected,"download"],[expected,"document"]]);
      await page.screenshot({path:path.join(output,platform+"-library-links.png")});
      const transcribe = page.locator('[data-shengjian-action="transcribe"]');
      const initial = await transcribe.boundingBox();
      await page.evaluate(() => { window.missing = true; });
      await reader.click();
      await page.getByText("文稿已移除，可重新转写").waitFor();
      assert.equal(await transcribe.innerText(),"转写");
      assert.deepEqual(await transcribe.boundingBox(),initial);
      assert.equal(await page.evaluate(()=>sent.some(m=>m.type==="shengjian-page-submit")),false);
      await page.locator(".sj-dismiss").click();
      await page.locator(".sj-text").waitFor({state:"hidden"});
      await page.evaluate(() => { window.holdCheck = true; });
      await transcribe.focus();
      await page.keyboard.press("Enter");
      await page.keyboard.press("Enter");
      await button.evaluate(node => node.click());
      assert.equal(await page.evaluate(()=>sent.filter(m=>m.type==="shengjian-check-existing").length),1);
      assert.equal(await transcribe.getAttribute("aria-busy"),"true");
      assert.equal(await transcribe.evaluate(node=>document.activeElement===node),true);
      assert.equal(await transcribe.evaluate(node=>getComputedStyle(node.firstElementChild,"::before").animationName),"none");
      assert.equal(await page.locator(".sj-text:visible").count(),0);
      await page.emulateMedia({reducedMotion:"no-preference"});
      await page.waitForFunction(() => {
        const icon = document.querySelector('[aria-busy="true"] > span:first-child');
        return getComputedStyle(icon,"::before").animationName === "fp-turn";
      });
      assert.deepEqual(await transcribe.boundingBox(),initial,"pending does not displace the clicked button");
      await page.emulateMedia({reducedMotion:"reduce"});
      await page.evaluate(() => { window.missing = false; window.holdCheck = false; finishCheck(); });
      await page.getByText("已打开文稿").waitFor();
      assert.equal(await transcribe.innerText(),"阅读");
      assert.equal(await page.evaluate(()=>sent.filter(m=>m.type==="shengjian-open-existing"&&m.destination==="document").length),3);
      assert.equal(await transcribe.getAttribute("aria-busy"),null);
      assert.equal(await page.evaluate(()=>sent.some(m=>m.type==="shengjian-page-submit")),false);
      await button.click();
      await page.getByRole("dialog").waitFor();
      assert.equal(await page.evaluate(()=>document.activeElement.textContent), "取消");
      if (platform === "x") await page.screenshot({path:path.join(output,"x-confirm.png")});
      await page.keyboard.press("Escape");
      await page.getByText("已取消提交", {exact:true}).waitFor();
      assert.equal(await page.evaluate(()=>sent.some(m=>m.type==="shengjian-page-submit")),false);
      await button.click();
      await page.getByRole("button",{name:"重新下载", exact:true}).click();
      await button.getByText("已提交", {exact:true}).waitFor();
      assert.equal(await button.getAttribute("title"),"已提交下载");
      await page.locator(".sj-text").waitFor({state:"hidden"});
      assert.deepEqual(await page.evaluate(()=>sent.filter(m=>m.type==="shengjian-page-submit").map(m=>m.url)),[expected]);
      await page.evaluate(url => dispatchFixture({type:"shengjian-toast",taskUrl:url,message:"正在下载 42%"},{},()=>{}), expected);
      await button.getByText('42%').waitFor();
      assert.equal(await button.getAttribute('aria-description'), '正在下载 42%');
      assert.equal(await button.evaluate(node=>node.style.getPropertyValue('--fp-progress')), '42%');
      assert.deepEqual(await transcribe.boundingBox(),initial, 'progress does not displace the reader');
      if (platform === "bili") {
        await page.evaluate(() => dispatchFixture({type:"shengjian-toast", taskUrl:"https://www.bilibili.com/video/BV1234567890?p=3", message:"下载成功"},{},()=>{}));
        assert.equal(await button.innerText(), '42%');
      }
      await page.waitForTimeout(550);
      await page.screenshot({path:path.join(output,platform+"-manifest-progress.png")});
      for (const width of [536, 410, 352, 320, 280]) {
        await page.setViewportSize({width,height:640});
        await page.evaluate(() => new Promise(resolve => requestAnimationFrame(()=>requestAnimationFrame(resolve))));
        const layout = await page.evaluate(() => {
          const video = document.querySelector("video").getBoundingClientRect();
          const actions = Array.from(document.querySelectorAll(".foilpage-library, [data-foilpage]"),
            node=>node.getBoundingClientRect());
          const overlap = (a,b) => a.top < b.bottom && a.bottom > b.top && a.left < b.right && a.right > b.left;
          return actions.every((a,i) => a.width && a.left >= 0 && a.right <= innerWidth && !overlap(a,video)
            && !actions.slice(i+1).some(other => overlap(a,other)));
        });
        assert.ok(layout,platform + " " + width + ": controls, progress and saved links must not cover video or one another");
        if (width === 320) {
          const saved = await badge.boundingBox(), download = await button.boundingBox();
          assert.ok(saved.y < download.y + download.height && download.y < saved.y + saved.height,
            platform + ": saved and player actions share the narrow row");
          await page.screenshot({path:path.join(output, platform+"-narrow-row.png")});
        }
      }
      if (platform === "youtube") {
        await page.evaluate(()=>{ window.holdOpen = true; });
        await reader.click();
        await page.keyboard.press("Enter");
        assert.equal(await page.evaluate(()=>sent.filter(m=>m.destination==="document").length),4);
        assert.equal(await reader.getAttribute("aria-busy"),"true");
        await page.evaluate(()=>{
          window.missing = true;
          history.pushState({}, "", "/watch?v=secondvideo");
          window.dispatchEvent(new Event("yt-navigate-finish"));
        });
        await page.waitForFunction(()=>sent.some(m=>m.type==="shengjian-library-status"&&m.url.endsWith("secondvideo")));
        await page.evaluate(()=>completeOpen({ok:false,missing:true}));
        assert.equal(await transcribe.innerText(),"转写");
        assert.equal(await page.getByText("文稿已移除，可重新转写").count(),0);
        assert.equal(await page.evaluate(()=>sent.filter(m=>m.type==="shengjian-page-submit").length),1);
      }
      assert.deepEqual(errors, []);
      results.push({surface:platform+"-manifest", inline:true, duplicateConfirmation:true, expected});
    } finally { await page.close(); }
  }
}

async function main(){
  await fs.mkdir(output,{recursive:true});
  const server = http.createServer(async(req,res)=>{
    try{const name = new URL(req.url,'http://localhost').pathname.replace(/^\//,'') || 'popup.html';
      const target=path.resolve(root,name);if(!target.startsWith(root+path.sep)){res.writeHead(403);res.end();return;}
      const data=await fs.readFile(target);res.setHeader('Content-Type',name.endsWith('.js')?'text/javascript; charset=utf-8':name.endsWith('.css')?'text/css; charset=utf-8':name.endsWith('.png')?'image/png':'text/html; charset=utf-8');res.end(data);
    }catch{res.writeHead(404);res.end();}
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const browser = await chromium.launch({headless:true});
  try {
    await verifyPopupPairing(browser,`http://127.0.0.1:${server.address().port}/popup.html`);
    await verifyManifestActions(browser);
    await verifyDouyinPlayerLayout(browser);
    await verifyDouyinCommentDrawerCoords(browser);
    await verifyDouyinFeedbackStartup(browser);
    for(const theme of ['light','dark']){
      const page=await browser.newPage({viewport:{width:360,height:600},colorScheme:theme,reducedMotion:'reduce'});
      await page.addInitScript(()=>{globalThis.chrome={runtime:{getManifest:()=>({version:'0.14.0'}),sendMessage:async()=>({ok:true,tasks:[{id:'1',title:'为什么记录比记忆更可靠',status:'downloading',progress:.42},{id:'2',title:'把视频变成可以回看的文章',status:'transcribing',progress:.68},{id:'3',title:'注意力与长期思考',status:'done',job_id:'asr'}]})},storage:{local:{get:async()=>({localApiToken:'fixture-only'})}},tabs:{query:async()=>[{id:1,url:'https://www.youtube.com/watch?v=fixture123',title:'视频与正文的自然连接 - YouTube'}]}};});
      await page.route('http://127.0.0.1:18765/**',route=>route.fulfill({contentType:'application/json',headers:{'access-control-allow-origin':'*'},body:JSON.stringify({ok:true,service:'VideoToArticle',api_version:'1',extension_latest:'0.14.0'})}));
      await page.goto(`http://127.0.0.1:${server.address().port}/popup.html`);
      await page.waitForSelector('.job-row');
      assert.equal(await page.locator('#connectionText').textContent(),'已连接');
      assert.equal(await page.locator('#connectionPanel').isHidden(),true,'confirmed pairing leaves the current video as the primary surface');
      const sizes=await page.locator('.page-btn').evaluateAll(buttons=>buttons.map(button=>button.getBoundingClientRect().height));
      assert.ok(sizes.every(size=>size>=44));
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
      await page.screenshot({path:path.join(output,`popup-${theme}.png`),fullPage:true});
      results.push({surface:`popup-${theme}`,buttons:sizes,overflow:false});await page.close();
    }
    const offline=await browser.newPage({viewport:{width:360,height:600},reducedMotion:'reduce'});
    await offline.addInitScript(()=>{
      window.fixtureJobs=[{id:'fixture-request-000000000001',title:'划走后继续下载的原视频',status:'handoff_pending',queued:true},{id:'abc123def456',title:'离线前已下载到 42% 的视频',status:'downloading',progress:.42,waiting_connection:true}];
      globalThis.chrome={runtime:{getManifest:()=>({version:'fixture'}),sendMessage:async(message,callback)=>{
        if(message.type==='shengjian-cancel-task'){const job=window.fixtureJobs.find(job=>job.id===message.id);if(job)job.status='cancelled';}
        const response=message.type==='shengjian-authorized-status'?{ok:true,tasks:window.fixtureJobs,connection:'offline'}:{ok:true,job:{queued:true}};
        callback?.(response);return response;
      }},storage:{local:{get:async()=>({localApiToken:'fixture-only'})}},tabs:{query:async()=>[{id:1,url:'https://www.youtube.com/watch?v=fixture123',title:'当前视频与后台任务 - YouTube'}]}};
    });
    await offline.route('http://127.0.0.1:18765/**',route=>route.abort('connectionrefused'));
    await offline.goto(`http://127.0.0.1:${server.address().port}/popup.html`);
    await offline.waitForSelector('.job-cancel');
    assert.equal(await offline.locator('#connectionText').textContent(),'未连接');
    assert.equal(await offline.locator('#pagePanel').isVisible(),true,'paired offline popup retains page actions');
    for (const selector of ['#pageDownload','#pageTranscribe']) {
      await offline.locator(selector).click();
      assert.match(await offline.locator('#pageState').textContent(),/任务已暂存/);
      assert.equal(await offline.getByRole('link',{name:'打开 FoilPage'}).getAttribute('href'),'foilpage://launch');
    }
    assert.ok((await offline.locator('#jobs').textContent()).includes('连接恢复后继续'));
    assert.equal(await offline.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
    await offline.screenshot({path:path.join(output,'popup-offline-queue.png'),fullPage:true});
    await offline.locator('.job-cancel').first().click();
    await offline.waitForFunction(()=>window.fixtureJobs[0].status==='cancelled');
    assert.ok((await offline.locator('#jobs').textContent()).includes('已取消'));
    results.push({surface:'popup-offline',durableWaiting:true,cancellation:true,overflow:false});
    await offline.close();
    const pages=[['douyin','抖音','https://www.douyin.com/video/1234567890123456','content.js','content.css'],['bilibili','B 站','https://www.bilibili.com/video/BV1fixture123','content-bili.js','content-bili.css'],['youtube','YouTube','https://www.youtube.com/watch?v=fixture123','content-youtube.js','content-youtube.css']];
    for(const [id,label,url,js,css] of pages){
      await verifyPlayerLaunch(browser,[id,label,url,js,css]);
      await verifyCompactPlayerFeedback(browser,[id,label,url,js,css]);
      const page=await browser.newPage({viewport:{width:1024,height:840},reducedMotion:'reduce'});
      page.on('pageerror',e=>console.log('PAGEERROR['+id+']:',e.message));
      await page.route(url,route=>route.fulfill({contentType:'text/html',body:playerHtml(label)}));
      await page.addInitScript(()=>{globalThis.chrome={runtime:{getManifest:()=>({version:'0.14.0'}),onMessage:{addListener(listener){globalThis.fixtureMessage=listener;}},sendMessage(message,callback){callback?.({ok:true,job:message.type==='shengjian-task-state'&&window.fixtureRestoredTask?.url===message.url?window.fixtureRestoredTask:null});}}};});
      await page.goto(url);
      await page.addStyleTag({path:path.join(root,'brand.css')});
      await page.addStyleTag({path:path.join(root,css)});
      await page.addStyleTag({path:path.join(root,'page-actions.css')});
      if (js==='content.js') await page.addScriptTag({path:path.join(root,'douyin-hosts.js')});
      else await page.addScriptTag({path:path.join(root,'ui-contract.js')});
      await page.addScriptTag({path:path.join(root,'page-actions.js')});
      await page.addScriptTag({path:path.join(root,js)});
      await page.evaluate(()=>fixtureMessage({type:'shengjian-toast',message:'下载成功',error:false}, {},()=>{}));
      await page.waitForTimeout(100);
      const geometry=await page.evaluate(id=>{
        const video=document.querySelector('video').getBoundingClientRect();
        const feedback=id==='douyin'?document.querySelector('.shengjian-feedback-host')?.shadowRoot.querySelector('.card'):document.querySelector('[data-foilpage="download"]');
        const rect=feedback?.getBoundingClientRect();
        const intersects=rect&&rect.left<video.right&&rect.right>video.left&&rect.top<video.bottom&&rect.bottom>video.top;
        return{intersects:Boolean(intersects),video:{top:video.top,bottom:video.bottom},feedback:rect?{top:rect.top,bottom:rect.bottom}:null};
      },id);
      if (id === 'douyin') {
        // 先生 2026-10-08 裁决：抖音反馈固定在播放器进度条上方居中（允许
        // 短暂覆盖画面下缘），不再做「页面空白处」自适应。
        assert.ok(geometry.feedback, 'douyin feedback card must render');
        const caption = await page.locator(".caption").boundingBox();
        assert.ok(geometry.feedback.bottom <= caption.y && geometry.feedback.bottom >= caption.y - 20,
          `douyin feedback should clear the visible caption while staying near the controls: ${JSON.stringify(geometry)}`);
      } else {
        assert.equal(geometry.intersects,false,`${id} feedback must stay outside the picture`);
      }
      if(id !== 'douyin') assert.equal(await page.locator('[data-foilpage="download"]').innerText(),'下载成功');
      await page.screenshot({path:path.join(output,`${id}-fixture.png`),fullPage:true});results.push({surface:id,...geometry});
      // Return to an original video: read its retained progress without
      // replaying a terminal-success event or using the currently selected video.
      await page.evaluate(({url,id})=>{
        window.fixtureRestoredTask={id:'abc123def456',url,title:'原视频',status:'downloading',progress:.64};
        history.pushState({},'',id==='douyin'?'/video/9999999999999999':id==='bilibili'?'/video/BV1different':'/watch?v=different123');
        dispatchEvent(new PopStateEvent('popstate'));
      },{url,id});
      await page.waitForTimeout(1300);
      await page.evaluate(url=>{history.pushState({},'',url);dispatchEvent(new PopStateEvent('popstate'));},url);
      await page.waitForTimeout(1300);
      const restoredText=await page.evaluate(id=>id==='douyin'?document.querySelector('.shengjian-download button')?.title:document.querySelector('[data-foilpage="download"]')?.innerText,id);
      if(id==='douyin') {
        assert.equal(restoredText,'已提交下载','Douyin restores the accepted receipt without intermediate progress');
        assert.equal(await page.locator('.shengjian-feedback-host .card.show').count(),0,'restoring a receipt does not show a card');
      } else assert.ok(String(restoredText).includes('64'),`${id} restores the original video progress`);
      await page.screenshot({path:path.join(output,`${id}-restored-progress.png`),fullPage:true});
      results.push({surface:`${id}-restored`,originalProgress:id==='douyin'?null:64,receiptOnly:id==='douyin'});
      if(id==='douyin'){
        await page.evaluate(()=>{const video=document.querySelector('video');video.style.cssText='position:fixed;inset:0;width:100vw;height:100vh;z-index:100;';fixtureMessage({type:'shengjian-toast',stage:'download',taskId:'abc123def456',message:'下载成功',error:false},{},()=>{});});
        const visible=await page.locator('.shengjian-feedback-host').evaluate(host=>host.shadowRoot.querySelector('.card').classList.contains('show'));
        // 先生 2026-10-08：全屏播放同样在进度条上方显示反馈（终态仍另有
        // 原生通知与弹窗），不再因覆盖画面而隐藏。
        assert.equal(visible,true,'Fullscreen video still shows feedback above the progress bar');
        await page.evaluate(()=>{
          for(const [stage,message] of [['progress','浏览器下载中 50%'],['transcribe','转写成功'],['failure','下载失败，请在 FoilPage 查看']])
            fixtureMessage({type:'shengjian-toast',stage,taskId:'abc123def456',message,error:stage==='failure'},{},()=>{});
        });
        assert.equal(await page.locator('.shengjian-feedback-host').evaluate(host=>host.shadowRoot.querySelector('.text').textContent),'下载成功','Intermediate progress, ASR and late errors cannot replace download success');
      }
      await page.close();
    }
    await fs.writeFile(path.join(output,'results.json'),JSON.stringify(results,null,2));
    console.log(JSON.stringify({passed:true,output,results},null,2));
  } finally {await browser.close();await new Promise(resolve=>server.close(resolve));}
}
main().catch(error=>{console.error(error);process.exitCode=1;});

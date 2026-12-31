// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
// Popup interaction tests use the real frontend and fixture-only Chrome and desktop responses.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {chromium} = require('playwright');

const root = path.resolve(__dirname, '..');
const output = process.env.FOILPAGE_POPUP_SCREENSHOTS || path.join(root, '.ui-audit', 'extension-popup');
const source = path.join(root, 'browser-extension');
const extensionVersion = require('../browser-extension/manifest.json').version;
const popupOrigin = 'http://127.0.0.1:49091';
const desktopOrigin = 'http://127.0.0.1:18765';
const longTitle = '把访谈变成可以反复阅读的笔记，保留真实的上下文与一个很长的中英混合标题而不挤出任务操作';
const firstJob = {id:'active-task', title:longTitle, status:'downloading', progress:.42};
const secondJob = {id:'asr-task', title:'把视频变成文本之后，如何快速回看关键段落', status:'transcribing', progress:.68};
const doneJob = {id:'done-task', title:'注意力与长期思考', status:'done', job_id:'written-specimen'};
const fixtureToken = 'local-popup-test-token-'.repeat(2);
const video = {id:1, url:'https://www.youtube.com/watch?v=fixture123', title:longTitle + ' - YouTube'};

async function openPopup(browser, options = {}) {
  const page = await browser.newPage({
    viewport:{width:options.width || 360,height:options.height || 600},
    colorScheme:options.theme || 'light', reducedMotion:'reduce',
  });
  page.setDefaultTimeout(6000);
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.addInitScript(({options, token, video, defaultJobs, extensionVersion}) => {
    const fixture = window.fixture = {
      tasks:options.jobs || defaultJobs,
      statusReads:0,
      cancelIds:[],
      submissions:[],
      opened:[],
      connection:options.connection || 'online',
      statusFailure:false,
      cancelFailure:true,
      storedToken:options.connection === 'unpaired' ? '' : token,
    };
    globalThis.chrome = {
      storage:{local:{
        get:async () => ({localApiToken:fixture.storedToken}),
        set:async values => { fixture.storedToken = values.localApiToken; },
      }},
      tabs:{
        query:async () => [options.tab || video],
        sendMessage:async (_,message) => message.type === "shengjian-current-x-video" ? {url:options.xVideo || ""} : {},
      },
      runtime:{
        getManifest:() => ({version:extensionVersion}),
        async sendMessage(message, callback) {
          let reply = {ok:true};
          if (message.type === 'shengjian-authorized-status') {
            ++fixture.statusReads;
            reply = fixture.statusFailure
              ? {ok:false,tasks:[],message:'任务状态暂不可用'}
              : {ok:true,tasks:structuredClone(fixture.tasks),connection:fixture.connection};
          }
          if (message.type === 'shengjian-cancel-task') {
            fixture.cancelIds.push(message.id);
            const task = fixture.tasks.find(candidate => candidate.id === message.id);
            if (fixture.cancelFailure) reply = {ok:false,message:'暂时无法取消，请稍后重试'};
            else {task.status = 'cancelled'; reply = {ok:true,job:structuredClone(task)};}
          }
          if (message.type === 'shengjian-library-status') reply = {ok:true,...options.existing};
          if (message.type === 'shengjian-open-existing') fixture.opened.push([message.url,message.destination]);
          if (message.type === 'shengjian-check-existing') reply = {ok:true,done:Boolean(options.downloaded),document:options.existing?.document};
          if (message.type === 'shengjian-page-submit') {
            fixture.submissions.push(message);
            reply = fixture.connection === 'offline' ? {ok:true,job:{queued:true}} : {ok:true,job:{}};
          }
          callback?.(reply);
          return reply;
        },
      },
    };
  }, {options,token:fixtureToken,video,extensionVersion,defaultJobs:[firstJob,secondJob,doneJob]});
  const approved = {value:options.connection !== 'unpaired'};
  const showCalls = [];
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (url.origin === popupOrigin) {
      const name = url.pathname.slice(1);
      if (!['popup.html','page-actions.js','page-actions.css','brand.css','popup.css','popup.js','popup-model.js','ui-contract.js','api.js','icons/icon-32.png','icons/icon-48.png','icons/icon-128.png'].includes(name)) {
        return route.abort();
      }
      const contentType = name.endsWith('.css') ? 'text/css'
        : name.endsWith('.js') ? 'text/javascript; charset=utf-8'
          : name.endsWith('.png') ? 'image/png' : 'text/html; charset=utf-8';
      return route.fulfill({status:200,body:await fs.readFile(path.join(source,name)),contentType});
    }
    if (url.origin !== desktopOrigin || options.connection === 'offline') return route.abort('connectionrefused');
    const method = route.request().method();
    const headers = {
      'access-control-allow-origin':popupOrigin,
      'access-control-allow-methods':'GET, POST, OPTIONS',
      'access-control-allow-headers':'Authorization, Content-Type',
    };
    const json = (body,status=200) => route.fulfill({json:body,status,headers});
    if (url.pathname === '/health') return json({
      service:'VideoToArticle',api_version:'1',configured:approved.value,
      extension_latest:options.latest || extensionVersion,
    });
    if (url.pathname === '/v1/downloads') {
      if (method === 'OPTIONS') return route.fulfill({status:204,headers});
      assert.equal(route.request().headers().authorization,`Bearer ${fixtureToken}`);
      return json({jobs:[]});
    }
    if (method === 'OPTIONS') return route.fulfill({status:204,headers});
    if (url.pathname === '/v1/setup' || url.pathname === '/v1/pair') {
      if (!approved.value) return json({error:{code:'pairing_closed',message:'请先允许连接'}},403);
      return json({token:fixtureToken});
    }
    if (url.pathname === '/v1/show') {
      try { showCalls.push(JSON.parse(route.request().postData() || '{}')); } catch { showCalls.push({}); }
      return json({shown:true});
    }
    return route.abort();
  });
  await page.goto(`${popupOrigin}/popup.html`);
  await page.locator('#jobsPanel').waitFor();
  await page.locator('#connectionText').getByText(/已连接|未连接/, {exact:true}).waitFor();
  return {page,pageErrors,approved,showCalls};
}

async function capture(page, name) {
  const width = await page.evaluate(() => ({
    viewport:innerWidth,document:document.documentElement.scrollWidth,body:document.body.scrollWidth,
  }));
  assert.ok(width.document <= width.viewport && width.body <= width.viewport, JSON.stringify(width));
  await page.screenshot({path:path.join(output,`${name}.png`),fullPage:true});
  return width;
}

async function captureOnline(browser, theme, width = 360, label = '') {
  const {page,pageErrors,showCalls} = await openPopup(browser, {theme, width});
  try {
    await page.locator('#pageDesc').getByText(longTitle,{exact:true}).waitFor();
    assert.equal(await page.locator('#connectionText').textContent(),'已连接');
    assert.equal(await page.locator('#connectionPanel').isHidden(),true);
    assert.equal(await page.locator('#openDesktopQuick').isVisible(),true);
    assert.equal(await page.locator('#pagePlatform').textContent(),'YouTube');
    await page.getByRole('button',{name:'仅下载',exact:true}).waitFor();
    await page.getByRole('button',{name:'下载并转写',exact:true}).waitFor();
    assert.match(await page.locator('#jobsCount').textContent(),/3/);
    assert.ok((await page.locator('.page-btn:visible').evaluateAll(buttons =>
      buttons.map(button => button.getBoundingClientRect().height))).every(height => height >= 44));
    assert.match(await page.locator('#jobs').textContent(),/正在下载 42%/);
    assert.match(await page.locator('#jobs').textContent(),/正在转写 68%/);
    assert.match(await page.locator('#jobs').textContent(),/转写成功/);
    const bounds = await capture(page, label || `online-${theme}`);
    if (theme === 'light' && width === 360) {
      await page.locator('#openDesktopQuick').click();
      await page.waitForTimeout(50);
      assert.deepEqual(showCalls, [{page:'workbench'}]);
      const transcribe = page.getByRole('button',{name:'下载并转写',exact:true});
      const initial = await transcribe.boundingBox();
      await page.evaluate(() => {
        const send = chrome.runtime.sendMessage;
        chrome.runtime.sendMessage = (msg, cb) => {
          if (msg.type !== 'shengjian-check-existing') return send(msg, cb);
          fixture.checks = (fixture.checks || 0) + 1;
          fixture.resume = () => send(msg, cb);
        };
      });
      await transcribe.click();
      await page.keyboard.press('Enter');
      await page.locator('#pageDownload').evaluate(node=>node.click());
      assert.equal(await page.evaluate(()=>fixture.checks),1);
      assert.equal(await transcribe.getAttribute('aria-busy'),'true');
      assert.equal(await transcribe.evaluate(node=>getComputedStyle(node,'::before').animationName),'none');
      await page.emulateMedia({reducedMotion:'no-preference'});
      await page.waitForFunction(()=>getComputedStyle(document.querySelector('#pageTranscribe'),'::before').animationName==='fp-busy');
      assert.deepEqual(await transcribe.boundingBox(),initial);
      await capture(page, 'submitting');
      await page.emulateMedia({reducedMotion:'reduce'});
      await page.evaluate(()=>fixture.resume());
      await page.locator('#pageTranscribe #pageState').getByText('已提交转写').waitFor();
      assert.equal(await transcribe.getAttribute('aria-busy'),'false');
      assert.deepEqual(await transcribe.boundingBox(),initial);
      const submitted = await page.evaluate(() => fixture.submissions.map(item => [item.url,item.transcribe]));
      assert.deepEqual(submitted,[[video.url,true]]);
    }
    assert.deepEqual(pageErrors,[]);
    return bounds;
  } finally { await page.close(); }
}

async function exerciseLibrary(browser) {
  const {page,pageErrors} = await openPopup(browser,{width:360,theme:'dark',existing:{audio:true,document:true}});
  try {
    const links = page.locator('#pageLibrary');
    await links.getByRole('button',{name:/已有音频/}).click();
    const reader = page.getByRole('button',{name:/打开文稿/});
    assert.equal(await reader.getAttribute('id'),'pageTranscribe');
    assert.equal(await links.getByRole('button').count(),1);
    await reader.evaluate(node=>node.click());
    assert.equal(await page.evaluate(()=>fixture.opened.length),1, 'a synthetic click must not open a document');
    await reader.click();
    await page.locator('#pageState').getByText('已打开文稿').waitFor();
    assert.deepEqual(await page.evaluate(()=>fixture.opened),[[video.url,'download'],[video.url,'document']]);
    assert.equal(await page.evaluate(()=>fixture.submissions.length),0);
    await capture(page,'existing-audio-document');
    await page.locator('#pageDownload').click();
    await page.waitForFunction(()=>fixture.submissions.length===1);
    assert.equal(await page.evaluate(()=>fixture.submissions[0].transcribe),false);
    await page.evaluate(()=>{
      chrome.tabs.query = async () => [{id:2,url:'https://www.youtube.com/watch?v=fixture456',title:'另一个视频'}];
      const send = chrome.runtime.sendMessage;
      chrome.runtime.sendMessage = (msg, cb) => msg.type === 'shengjian-library-status'
        ? Promise.resolve({ok:true, document:false}) : send(msg, cb);
    });
    await reader.click();
    await page.getByText('当前页面已切换，请核对视频后再提交。').waitFor();
    await page.getByRole('button',{name:'下载并转写',exact:true}).waitFor();
    assert.equal(await page.evaluate(()=>fixture.opened.length),2,'tab changes cannot open an old document');
    assert.equal(await page.evaluate(()=>fixture.submissions.length),1);
    assert.deepEqual(pageErrors,[]);
  } finally { await page.close(); }
}

async function exerciseJobs(browser) {
  const {page,pageErrors,showCalls} = await openPopup(browser, {width:448, theme:'dark'});
  try {
    const firstRow = page.locator('.job-row').filter({hasText:longTitle});
    const cancel = firstRow.getByRole('button',{name:/取消任务/});
    await page.evaluate(() => {
      const url = 'https://www.douyin.com/video/1234567890123456';
      Object.assign(fixture.tasks[0], {url,status:'awaiting_browser',error:{diagnostic:{fallback_pending:'browser'}}});
      fixture.tasks.splice(2, 1,
        {id:'last-attempt',url,title:'旧尝试',status:'failed'},
        {id:'different-video',url:url+'0',title:'另一条视频',status:'failed'},
      );
    });
    await firstRow.getByText('正在重试下载',{exact:true}).waitFor();
    assert.equal(await page.locator('[data-job-id="last-attempt"]').count(),0);
    assert.equal(await page.locator('[data-job-id="different-video"]').count(),1);

    // 最近任务陈列上限校验：超过 3 条时严格只展示 3 条，并给出跳转桌面端查看全部的入口。
    await page.evaluate(() => {
      fixture.tasks.push(
        {id:'extra-1',title:'已归档视频四',status:'done',job_id:'done-4'},
        {id:'extra-2',title:'已归档视频五',status:'done',job_id:'done-5'},
        {id:'extra-3',title:'已归档视频六',status:'done',job_id:'done-6'},
      );
    });
    await page.locator('#jobsOverflow:visible').waitFor();
    assert.equal(await page.locator('.job-row').count(), 3, 'popup recent jobs must be capped at 3 rows');
    assert.equal(await page.locator('#jobsCount').textContent(), '3 / 6 项');
    assert.match(await page.locator('#jobsOverflow').textContent(), /还有 3 项.*查看全部/);
    await capture(page, 'jobs-capped-448-dark');
    await page.locator('#jobsOverflow').click();
    await page.waitForTimeout(50);
    assert.deepEqual(showCalls, [{page:'workbench'}]);

    await page.evaluate(() => {
      Object.assign(fixture.tasks[0],{status:'downloading',error:null});
      fixture.tasks.splice(2);
    });
    await page.locator('#jobsOverflow').waitFor({state:'hidden'});
    await cancel.focus();
    await page.evaluate(() => { fixture.tasks[0].progress = .63; });
    await firstRow.getByText('正在下载 63%',{exact:true}).waitFor();
    const keptFocus = await cancel.evaluate(button => document.activeElement === button);
    assert.equal(keptFocus,true,'updating the same task keeps its cancel control focused');

    await page.evaluate(() => { fixture.statusFailure = true; });
    await page.getByRole('button',{name:'刷新任务'}).click();
    await page.locator('#jobsStatus:visible').waitFor();
    assert.match(await page.locator('#jobsStatus').textContent(),/刷新|读取|不可用|失败/);
    assert.equal(await firstRow.isVisible(),true,'failed refresh preserves last successful task snapshot');
    await capture(page,'refresh-error');
    await page.evaluate(() => { fixture.statusFailure = false; });
    await page.getByRole('button',{name:'刷新任务'}).click();
    await page.locator('#jobsStatus').waitFor({state:'hidden'});

    await cancel.focus();
    await page.keyboard.press('Enter');
    await firstRow.locator('.job-error').getByText(/无法取消|取消失败/).waitFor();
    assert.equal(await cancel.isEnabled(),true);
    assert.deepEqual(await page.evaluate(() => fixture.cancelIds),['active-task']);
    await capture(page,'cancel-error');
    await page.evaluate(() => {
      fixture.cancelFailure = false;
      fixture.statusFailure = true;
    });
    await cancel.click();
    await firstRow.getByText('已取消',{exact:true}).waitFor();
    await page.locator('#jobsStatus:visible').waitFor();
    assert.match(await page.locator('#jobsStatus').textContent(),/刷新|读取|不可用|失败/);
    assert.deepEqual(await page.evaluate(() => fixture.cancelIds),['active-task','active-task']);
    assert.equal(await firstRow.locator('.job-error:visible').count(),0);
    assert.deepEqual(pageErrors,[]);
    return {keptFocus,keptCachedTasks:true,cancelFailureRetried:true,confirmedCancellationSurvivesFailedRefresh:true};
  } finally { await page.close(); }
}

async function exerciseRecovery(browser) {
  const unpaired = await openPopup(browser, {connection:'unpaired',jobs:[]});
  try {
    const {page,approved,pageErrors} = unpaired;
    assert.equal(await page.locator('#pagePanel').isHidden(),true);
    assert.equal(await page.locator('#openDesktopQuick').isHidden(),true);
    await page.getByRole('button',{name:'打开桌面连接页'}).waitFor();
    await capture(page,'unpaired-light');
    await page.getByRole('button',{name:'打开桌面连接页'}).click();
    await page.getByText(/已在 FoilPage.*打开连接页/).waitFor();
    approved.value = true;
    await page.locator('#connect').click();
    await page.locator('#pageDesc').getByText(longTitle,{exact:true}).waitFor();
    assert.equal(await page.locator('#connectionText').textContent(),'已连接');
    assert.equal(await page.locator('#connectionPanel').isHidden(),true);
    assert.deepEqual(pageErrors,[]);
  } finally { await unpaired.page.close(); }
  const offlineEmpty = await openPopup(browser, {
    connection:'offline',theme:'dark',width:448,jobs:[],
  });
  try {
    assert.equal(await offlineEmpty.page.locator('#openDesktopQuick').isHidden(),true);
    await capture(offlineEmpty.page,'offline-empty-448-dark');
    assert.deepEqual(offlineEmpty.pageErrors,[]);
  } finally { await offlineEmpty.page.close(); }

  // 唤醒自动连通回归：离线态点「打开 FoilPage」后，桌面恢复上线时弹窗必须
  // 自动切到「已连接」，无需再手动点「检查连接」。
  const wakeOffline = {value:true};
  const wakePage = await browser.newPage({viewport:{width:448,height:600}, colorScheme:'dark', reducedMotion:'reduce'});
  wakePage.setDefaultTimeout(6000);
  const wakeErrors = [];
  wakePage.on('pageerror', error => wakeErrors.push(error.message));
  try {
    await wakePage.addInitScript(({token, video}) => {
      window.__wakeMessages = [];
      window.__wakeDesktopOnline = false;
      globalThis.chrome = {
        storage:{local:{get:async () => ({localApiToken:token}), set:async () => {}}},
        tabs:{query:async () => [video]},
        runtime:{
          getManifest:() => ({version:'0.1.8'}),
          async sendMessage(message, callback) {
            window.__wakeMessages.push(message.type);
            const reply = message.type === 'shengjian-authorized-status'
              ? {ok:true, tasks:[], connection:window.__wakeDesktopOnline ? 'online' : 'offline'}
              : {ok:true};
            callback?.(reply);
            return reply;
          },
        },
      };
      document.addEventListener('click', (event) => {
        if (event.target.closest('a[href="foilpage://launch"]')) event.preventDefault();
      }, true);
    }, {token:fixtureToken, video});
    await wakePage.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.origin === popupOrigin) {
        const name = url.pathname.slice(1);
        const contentType = name.endsWith('.css') ? 'text/css'
          : name.endsWith('.js') ? 'text/javascript; charset=utf-8'
            : name.endsWith('.png') ? 'image/png' : 'text/html; charset=utf-8';
        return route.fulfill({status:200,body:await fs.readFile(path.join(source,name)),contentType});
      }
      if (url.origin !== desktopOrigin || wakeOffline.value) return route.abort('connectionrefused');
      const headers = {
        'access-control-allow-origin':popupOrigin,
        'access-control-allow-methods':'GET, POST, OPTIONS',
        'access-control-allow-headers':'Authorization, Content-Type',
      };
      if (route.request().method() === 'OPTIONS') return route.fulfill({status:204,headers});
      if (url.pathname === '/health') return route.fulfill({json:{service:'VideoToArticle',api_version:'1',configured:true,extension_latest:'0.1.8'},headers});
      if (url.pathname === '/v1/downloads') return route.fulfill({json:{jobs:[]},headers});
      return route.abort();
    });
    await wakePage.goto(`${popupOrigin}/popup.html`);
    await wakePage.locator('#connectionText').getByText('未连接', {exact:true}).waitFor();
    await wakePage.locator('#launchApp').click();
    await wakePage.locator('#message').getByText(/正在唤醒/).waitFor();
    wakeOffline.value = false;
    await wakePage.evaluate(() => { window.__wakeDesktopOnline = true; });
    await wakePage.locator('#connectionText').getByText('已连接', {exact:true}).waitFor({timeout:4000});
    assert.equal(await wakePage.locator('#connectionPanel').isHidden(), true);
    const msgs = await wakePage.evaluate(() => window.__wakeMessages);
    assert.ok(msgs.includes('shengjian-launch-attempt'), 'clicking wake must notify background worker immediately');
    assert.ok(msgs.includes('shengjian-desktop-online'), 'reconnected popup must wake background WS immediately');
    assert.deepEqual(wakeErrors, []);
  } finally { await wakePage.close(); }

  const offline = await openPopup(browser, {
    connection:'offline',theme:'dark',
    jobs:[
      {id:'held-job',title:'等待桌面端恢复后的下载',status:'handoff_pending',queued:true},
      {...firstJob,waiting_connection:true},
    ],
  });
  try {
    const {page,pageErrors} = offline;
    assert.equal(await page.locator('#openDesktopQuick').isHidden(),true);
    assert.equal(await page.getByRole('link',{name:'打开 FoilPage'}).getAttribute('href'),'foilpage://launch');
    await page.locator('#pageDownload').click();
    await page.locator('#pageState').getByText(/已暂存/).waitFor();
    assert.match(await page.locator('#jobs').textContent(),/连接恢复后继续/);
    assert.deepEqual(await page.evaluate(() => fixture.submissions.map(item => [item.url,item.transcribe])),[[video.url,false]]);
    assert.deepEqual(pageErrors,[]);
    await capture(page,'offline-dark');
  } finally { await offline.page.close(); }
}

async function verifyPageTargets(browser) {
  const status = 'https://x.com/original/status/123456';
  const part = 'https://www.bilibili.com/video/BV1234567890?p=2';
  for (const [url, expected, options] of [
    [status, null, {}],
    [status, status, {xVideo:status}],
    ['https://www.youtube.com/shorts/abcdefghijk?feature=share','https://www.youtube.com/watch?v=abcdefghijk',{}],
    ['https://www.bilibili.com/list/ml1234?bvid=BV1234567890&p=2',part,{downloaded:true}],
  ]) {
    const {page,pageErrors} = await openPopup(browser, {
      ...options,tab:{id:1,url,title:'视频导入与分集管理'},jobs:[],
    });
    try {
      await page.locator('#pagePanel').waitFor();
      if (!expected) {
        assert.equal(await page.locator('#pageActions').isVisible(),false);
        continue;
      }
      await page.locator('#pageDownload').click();
      if (options.downloaded) {
        await page.getByRole('dialog').waitFor();
        await page.keyboard.press('Escape');
        await page.getByText('已取消提交').waitFor();
        assert.equal(await page.evaluate(()=>fixture.submissions.length),0);
        await capture(page,'bili-part');
        await page.locator('#pageDownload').click();
        await page.getByRole('button',{name:'重新下载',exact:true}).click();
      }
      await page.locator('#pageDownload #pageState').getByText(/已提交/).waitFor();
      assert.deepEqual(await page.evaluate(()=>fixture.submissions.map(m=>m.url)),[expected]);
      assert.deepEqual(pageErrors,[]);
    } finally { await page.close(); }
  }
}

async function captureUnsupported(browser) {
  const {page,pageErrors} = await openPopup(browser, {
    width:320,
    tab:{id:1,url:'https://example.test/non-video',title:'不支持的视频页'},
    jobs:[],
  });
  try {
    await page.locator('#pagePanel').getByText(/打开.*视频/).waitFor();
    assert.equal(await page.locator('.page-btn:visible').count(),0);
    assert.deepEqual(pageErrors,[]);
    return await capture(page,'non-video-light');
  } finally { await page.close(); }
}

async function main() {
  await fs.mkdir(output,{recursive:true});
  const browser = await chromium.launch({headless:true});
  try {
    const online = {};
    const optimal = {};
    for (const theme of ['light','dark']) {
      online[theme] = await captureOnline(browser, theme, 360, `online-${theme}`);
      optimal[theme] = await captureOnline(browser, theme, 448, `online-448-${theme}`);
    }
    await verifyPageTargets(browser);
    await exerciseLibrary(browser);
    const jobs = await exerciseJobs(browser);
    await exerciseRecovery(browser);
    const unsupported = await captureUnsupported(browser);
    const report = {fixtureOnly:true,online,optimal,jobs,unsupported,pairing:true,offline:true};
    await fs.writeFile(path.join(output,'popup-results.json'),JSON.stringify(report,null,2));
    console.log(JSON.stringify(report));
  } finally { await browser.close(); }
}

main().catch(error => { console.error(error); process.exitCode = 1; });

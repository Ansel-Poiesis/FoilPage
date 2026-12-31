// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { createHash, webcrypto } from 'node:crypto';
import vm from 'node:vm';
import { browserFallbackMediaUrls } from '../browser-extension/fallback-policy.js';
import { pickDouyinResolveCookies } from '../browser-extension/douyin-cookies.js';

const SOURCE = await readFile(new URL('../browser-extension/background.js', import.meta.url),'utf8');
const CONTRACT_SOURCE = await readFile(new URL('../browser-extension/ui-contract.js', import.meta.url),'utf8');
const URL_A='https://www.douyin.com/video/1234567890123456';
const VIDEO_A='1234567890123456';
const MEDIA_A='https://v26-web.douyinvod.com/video/tos/original.mp4?signature=fixture';
const PLAY='https://www.douyin.com/aweme/v1/play/?video_id=fixture';
const MEDIA_B='https://v3-web.douyinvod.com/video/tos/other.mp4';
const offline=()=>Object.assign(new Error('fixture offline'),{code:'local_api_unavailable'});
const settle=async()=>{for(let i=0;i<8;i++)await new Promise(resolve=>setImmediate(resolve));};
async function harness({online=true,seed={},fresh=null,websocket=false,handler=null,initialJobs=[],deliveryAck=true,lookupError=false,downloadItems={}}={}) {
  const saved=structuredClone(seed), sent=[], calls=[], transfers=[], timers=[], sockets=[];
  const jobs=new Map(initialJobs.map(job=>[job.id,structuredClone(job)])); let listener, token='fixture-paired-token', now=1000000, cookieReads=0, sequence=seed.shengjianSubmissionQueue?.length || 0;
  const refs=new Map();
  class FakeWebSocket {
    static CONNECTING=0; static OPEN=1; constructor(){this.readyState=0;sockets.push(this);}
    send(){} close(){this.readyState=3;this.onclose?.();}
  }
  const chrome={
    runtime:{id:'fixture-ext-id',getURL:(p='')=>`chrome-extension://fixture-ext-id/${p}`,getManifest:()=>({version:'1.0.0'}),getContexts:async()=>[],lastError:null,onMessage:{addListener(value){listener=value;}}},
    storage:{local:{async get(key){if(typeof key==='string')return{[key]:structuredClone(saved[key])};return structuredClone(saved);},async set(data){Object.assign(saved,structuredClone(data));}},onChanged:{addListener(){}}},
    tabs:{query(query,cb){const result=[{id:1}];cb?.(result);return Promise.resolve(result);},sendMessage(id,message,cb){if(message.type==='shengjian-fresh-media'){cb?.(fresh);return Promise.resolve(fresh);}sent.push(message);if(deliveryAck){cb?.({ok:true});return Promise.resolve({ok:true});}return Promise.resolve(undefined);}},
    cookies:{async getAll(){cookieReads++;return[{name:'sessionid',value:'fixture',domain:'.douyin.com',path:'/',secure:true}];}},
    downloads:{onChanged:{addListener(){}},download(opts,cb){transfers.push(opts);cb(transfers.length);},async cancel(){},search(query,cb){if(lookupError)chrome.runtime.lastError={message:'Download service temporarily unavailable'};const items=downloadItems[query.id]||[];cb?.(items);chrome.runtime.lastError=null;return Promise.resolve(items);}},
    alarms:{create(){},onAlarm:{addListener(){}}},
  };
  const context={chrome,URL,AbortController,Date:class extends Date{static now(){return now;}},Math,Promise,Set,Map,console:{log(){},warn(){}},navigator:{userAgent:'fixture'},
    TextEncoder, crypto:{subtle:webcrypto.subtle,randomUUID:()=>`fixture-request-${String(++sequence).padStart(12,'0')}`}, getToken:async()=>token,
    pickDouyinResolveCookies,browserFallbackMediaUrls,
    health:async()=>{if(!online)throw offline();return {service:'VideoToArticle',api_version:'1'};},
    fetch:async()=>({ok:true,json:async()=>({ok:true,extension_latest:'1.0.0'})}),
    setTimeout(fn,delay){const timer={fn,delay,unref(){}};timers.push(timer);return timer;},clearTimeout(){},
    request:async(path,options)=>{
      const body=options?.body?JSON.parse(options.body):null;calls.push({path,body});
      if(!online)throw offline();
      if(handler){const value=await handler({path,body,jobs,refs});if(value!==undefined)return value;}
      if(path.startsWith('/v1/downloads?'))return{jobs:[...jobs.values()]};
      if(path==='/v1/downloads'){
        if(body.cancel_request_id){const id=refs.get(body.cancel_request_id);const job=jobs.get(id);if(job)job.status='cancelled';return{cancelled:true,job:job||null};}
        let job=jobs.get(refs.get(body.client_request_id));
        if(!job){const id=(jobs.size+1).toString(16).padStart(12,'0');job={id,url:body.url,title:body.title,status:body.mode==='browser'?'awaiting_browser':'downloading',progress:.2,options:body.options,error:null};jobs.set(id,job);refs.set(body.client_request_id,id);}
        return {job:body.mode==='browser'&&job.status==='awaiting_browser'?{...job,browser_download:{download_url:body.media_url||MEDIA_A,filename:'fixture.mp4'}}:job};
      }
      const match=path.match(/^\/v1\/downloads\/([a-f0-9]{12})(?:\/(.*))?$/);
      if(match){const job=jobs.get(match[1]);if(match[2]==='cancel'&&job)job.status='cancelled';return{job};}
      return{ok:true};
    },
  };
  if(websocket)context.WebSocket=FakeWebSocket;
  vm.runInNewContext(CONTRACT_SOURCE,context);
  vm.runInNewContext(SOURCE.replace(/^import .*;\r?\n/gm,'')+'\nglobalThis.fixture={submitPageDownload,submitAuthorizedDownload,flushSubmissionQueue,resumeBackgroundQueue,cancelQueuedTask,taskStateForUrl,status,watchLocalTask,pollLocalTask,restoreWatchedTasks,handleLocalTaskFailed,askTabsForFreshMedia,connectDesktopEvents,handleBrowserDownloadComplete,handleBrowserDownloadInterrupted,recoverBrowserDownloads,flushPendingImports,cancelOwnedBrowserDownloads,submissionQueue,localTaskWatchers,submitMediaHints,queuedMediaHints};',context);
  await settle();
  return {saved,sent,calls,transfers,timers,sockets,jobs,refs,chrome,...context.fixture,
     setOnline(value){online=value;},setToken(value){token=value;},setDeliveryAck(value){deliveryAck=value;},setLookupError(value){lookupError=value;},advance(ms){now+=ms;},get cookieReads(){return cookieReads;},
    message(message,sender={id:'fixture-ext-id',url:'chrome-extension://fixture-ext-id/popup.html'}){return new Promise(resolve=>listener(message,sender,resolve));},async settle(){await settle();}};
}

function recoveryJob(stage = 'capture') {
  return {id: 'abc123def456', url: URL_A, status: 'awaiting_browser',
    options: {mode: 'local', transcribe_after_download: true},
    error: {code: 'douyin_recovery', diagnostic: {recovery_stage: stage, recovery_id: 'fixture-' + stage}}};
}

function recoverOriginal({path, body, jobs}) {
  if (!path.endsWith('/recover')) return;
  const current = jobs.get('abc123def456');
  assert.equal(body.video_id, VIDEO_A);
  assert.equal(body.recovery_id, current.error.diagnostic.recovery_id);
  const job = body.action === 'claim' ? recoveryJob('verify') : {...current, status: 'received', error: null};
  jobs.set(job.id, job);
  return {job, accepted: true};
}

test('desktop recovery claims one fresh local transfer and never submits a second job', async () => {
  const f = await harness({websocket: true, initialJobs: [recoveryJob()], handler: recoverOriginal,
    fresh: {ok: true, videoId: VIDEO_A, mediaUrl: MEDIA_A, activeTarget: true}});
  const socket = f.sockets.at(-1);
  const message = {data: JSON.stringify({type: 'douyin-recovery', task_id: 'abc123def456'})};
  socket.onmessage(message);
  socket.onmessage(message);
  for (let i = 0; i < 50 && f.jobs.get('abc123def456').status !== 'received'; i++) await f.settle();
  const requests = f.calls.filter(call => call.path.endsWith('/recover'));
  assert.deepEqual(requests.map(call => call.body.action), ['claim', 'resume']);
  assert.deepEqual(requests[1].body.media_candidates, [MEDIA_A]);
  assert.equal(f.calls.some(call => call.path === '/v1/downloads' || call.path.endsWith('/fallback')), false);
  assert.equal(f.jobs.size, 1);
  assert.equal(f.cookieReads + f.transfers.length, 0);
  assert.doesNotMatch(JSON.stringify(f.saved), /signature=|recovery_id/);
});

test('waiting for verification observes only the original video across suspension and disconnect', async () => {
  const job = recoveryJob('verify');
  const seed = {watchedDownloadTasks: [{id: job.id, lastJob: job}]};
  const f = await harness({seed, initialJobs: [job], handler: recoverOriginal});
  let tabOpens = 0;
  f.chrome.tabs.create = async () => {tabOpens++;};
  const replies = [
    {ok: true, videoId: '1111111111111111', mediaUrl: MEDIA_A, activeTarget: true},
    {ok: true, videoId: VIDEO_A, mediaUrl: MEDIA_A, activeTarget: false},
    {ok: true, videoId: VIDEO_A, mediaUrl: MEDIA_B, activeTarget: true},
  ];
  f.chrome.tabs.sendMessage = (_id, message, reply) => {
    assert.equal(message.passive, true);
    reply(replies.shift());
  };
  assert.ok(f.localTaskWatchers.has(job.id));
  f.setOnline(false);
  await f.pollLocalTask(job.id);
  f.setOnline(true);
  while (replies.length && !f.localTaskWatchers.get(job.id)?.polling) {
    const previous = replies.length;
    await f.pollLocalTask(job.id);
    assert.ok(replies.length < previous);
  }
  const requests = f.calls.filter(call => call.path.endsWith('/recover'));
  assert.equal(requests.length, 1);
  assert.equal(requests[0].body.action, 'resume');
  assert.deepEqual(requests[0].body.media_candidates, [MEDIA_B]);
  assert.equal(tabOpens + f.transfers.length + f.cookieReads, 0);
});

test('verification opens the canonical original once in the paired browser and ignores stale clicks', async () => {
  const job = recoveryJob('verify');
  const f = await harness({websocket: true, initialJobs: [job]});
  const opened = [], focused = [];
  f.chrome.tabs.create = async opts => opened.push(opts);
  f.chrome.tabs.update = async (id, opts) => focused.push([id, opts.active]);
  const socket = f.sockets.at(-1);
  const click = () => socket.onmessage({data: JSON.stringify({
    type: 'open-douyin-recovery', task_id: job.id, url: 'https://invalid.example/',
  })});
  click(); click();
  await f.settle();
  assert.equal(opened.length, 1);
  assert.equal(opened[0].url, URL_A);
  assert.equal(opened[0].active, true);
  f.chrome.tabs.query = async () => [{id: 7, url: URL_A}];
  click();
  await f.settle();
  assert.deepEqual(focused, [[7, true]]);
  f.jobs.get(job.id).status = 'cancelled';
  click();
  await f.settle();
  assert.equal(opened.length + focused.length, 2);
  assert.equal(f.transfers.length + f.cookieReads, 0);
});

for (const [name, packet] of [
  ['YouTube local', {url:'https://www.youtube.com/watch?v=fixture123'}],
  ['Douyin local media', {url:URL_A, mediaUrl:MEDIA_A}],
  ['Douyin browser media', {url:URL_A, mediaUrl:'https://www.douyin.com/aweme/v1/play/?video_id=fixture'}],
]) {
  test(`${name}: login rejection gives one clear submission response without download failure records`, async()=>{
    const f=await harness({handler:({path,body})=>{
      if(path==='/v1/downloads' && body?.url) throw Object.assign(new Error('请先在 FoilPage 桌面端登录'), {code:'login_required',status:403});
    }});
    const result=await f.submitPageDownload({...packet,title:'来源标题',transcribe:true});
    await f.flushSubmissionQueue();await f.flushSubmissionQueue();
    assert.equal(result.submission_failed,true);
    assert.equal(result.error.code,'login_required');
    assert.match(result.error.message,/FoilPage 桌面端登录/);
    assert.equal(f.calls.filter(call=>call.path==='/v1/downloads' && call.body?.url).length,1);
    assert.equal(f.calls.filter(call=>call.path==='/v1/downloads/failures' || call.path.endsWith('/browser-failure')).length,0);
    assert.equal(f.sent.filter(message=>message.stage==='failure').length,1);
    assert.equal(f.sent.filter(message=>message.stage==='submitted').length,0);
    assert.equal(f.transfers.length,0);assert.equal(f.jobs.size,0);assert.equal(f.cookieReads,0);
    assert.equal((f.saved.pendingDownloadFailureReports||[]).length,0);
  });
}

test('offline click persists one original-video queue entry without false acceptance or credentials',async()=>{
  const f=await harness({online:false,fresh:{ok:true,videoId:'9999999999999999',mediaUrl:MEDIA_B}});
  const packet={url:URL_A,title:'原视频标题',mediaUrl:MEDIA_A,mediaCandidates:[MEDIA_A],transcribe:true};
  const first=await f.submitPageDownload(packet),second=await f.submitPageDownload(packet);
  assert.equal(first.id,second.id);assert.equal(first.queued,true);
  assert.equal(f.saved.shengjianSubmissionQueue.length,1);
  assert.equal(f.calls.filter(c=>c.path==='/v1/downloads').length,0);
  assert.equal(f.sent.filter(m=>m.stage==='waiting').length,0);
  assert.equal(f.sent.filter(m=>m.stage==='submitted').length,0);
  assert.equal(f.cookieReads,0);
  assert.ok(!JSON.stringify(f.saved).includes('signature=fixture'));
  f.setOnline(true);await f.flushSubmissionQueue();await f.settle();
  const submitted=f.calls.find(c=>c.path==='/v1/downloads');
  assert.equal(submitted.body.url,URL_A);assert.equal(submitted.body.title,'原视频标题');
  assert.equal(submitted.body.media_url,MEDIA_A);assert.deepEqual(submitted.body.media_candidates,[MEDIA_A]);
  assert.equal(submitted.body.client_request_id,first.id);
  assert.equal(f.sent.filter(m=>m.stage==='submitted').length,1);
});

test('a transient desktop outage resubmits automatically with the saved ID and refreshed video',async()=>{
  const f=await harness({online:false,fresh:{ok:true,activeTarget:true,videoId:VIDEO_A,
    mediaUrl:MEDIA_B,mediaCandidates:[MEDIA_B],candidateAgesMs:[53]}});
  const queued=await f.submitPageDownload({url:URL_A,mediaUrl:MEDIA_A,candidateAgesMs:[1000],transcribe:true});
  f.advance(900000);
  f.setOnline(true);
  f.timers.find(timer=>timer.delay===1000).fn();
  await f.settle();
  const posts=f.calls.filter(call=>call.path==='/v1/downloads');
  assert.equal(posts.length,1);
  assert.equal(posts[0].body.client_request_id,queued.id);
  assert.equal(posts[0].body.media_url,MEDIA_B);
  assert.deepEqual(posts[0].body.options.media_candidate_ages_ms,[53]);
  assert.equal(posts[0].body.options.transcribe_after_download,true);
  assert.equal(f.transfers.length,0);
  assert.ok(!JSON.stringify(f.saved).includes(MEDIA_B));
});

test('resume replaces a stale socket, keeping a recently active one',async()=>{
  const f=await harness({websocket:true});
  const first=f.sockets[0];first.readyState=1;first.onopen();await f.settle();
  f.advance(45000);first.onmessage({data:JSON.stringify({type:'heartbeat'})});await f.settle();
  f.advance(30000);await f.connectDesktopEvents();assert.equal(f.sockets.length,1);
  f.advance(31000);
  await Promise.all([f.connectDesktopEvents(),f.connectDesktopEvents()]);
  assert.equal(first.readyState,3);assert.equal(f.sockets.length,2);
});

test('desktop paste of a captured video sends a local direct URL without an empty session',async()=>{
  const f=await harness({websocket:true,fresh:{ok:true,videoId:VIDEO_A,mediaUrl:MEDIA_A},
    handler:({path})=>path.endsWith('a'.repeat(32))?{job:{id:'abc123def456',url:URL_A,status:'received'}}:undefined});
  const socket=f.sockets[0];socket.readyState=1;socket.onopen();
  socket.onmessage({data:JSON.stringify({type:'desktop-douyin-download',request_id:'a'.repeat(32),url:URL_A})});
  await f.settle();
  const reply=f.calls.find(c=>c.path.endsWith('a'.repeat(32))).body;
  assert.equal('browser_session' in reply,false);
  assert.equal(reply.media_url,MEDIA_A);assert.equal(f.cookieReads,0);assert.equal(f.transfers.length,0);
});

test('submission response lost after durable acceptance reuses the same client receipt',async()=>{
  let lose=true;
  const f=await harness({handler:({path,body,jobs,refs})=>{
    if(path==='/v1/downloads'&&lose){lose=false;const job={id:'abc123def456',url:body.url,title:body.title,status:'downloading',progress:.1,options:body.options};jobs.set(job.id,job);refs.set(body.client_request_id,job.id);throw offline();}
  }});
  const queued=await f.submitPageDownload({url:'https://www.youtube.com/watch?v=fixture123',title:'来源标题'});
  assert.equal(queued.queued,true);assert.equal(f.jobs.size,1);assert.equal(f.sent.filter(m=>m.stage==='submitted').length,0);
  await f.flushSubmissionQueue();await f.settle();
  const submits=f.calls.filter(c=>c.path==='/v1/downloads');
  assert.equal(submits.length,2);assert.equal(submits[0].body.client_request_id,submits[1].body.client_request_id);
  assert.equal(f.jobs.size,1);assert.equal(f.sent.filter(m=>m.stage==='submitted').length,1);
  assert.equal(f.saved.shengjianSubmissionQueue[0].taskId,'abc123def456');
});

test('offline queue survives worker restart and rejects a different current video capture',async()=>{
  const first=await harness({online:false});const queued=await first.submitPageDownload({url:URL_A,title:'原视频',mediaUrl:MEDIA_A});
  const restarted=await harness({seed:first.saved,fresh:{ok:true,videoId:'9999999999999999',mediaUrl:MEDIA_B}});
  const submit=restarted.calls.find(c=>c.path==='/v1/downloads');
  assert.equal(submit.body.url,URL_A);assert.equal(submit.body.client_request_id,queued.id);
  assert.equal(submit.body.media_url,undefined);assert.ok(!JSON.stringify(submit.body).includes(MEDIA_B));
  assert.equal(submit.body.mode,'local');assert.equal(restarted.transfers.length,0);
});

test('a cached original-video response may resume a queue after the page has switched',async()=>{
  const queued={clientId:'fixture-request-000000000001',url:URL_A,title:'原视频',videoId:VIDEO_A,transcribe:false,createdAt:1,status:'handoff_pending'};
  const f=await harness({seed:{shengjianSubmissionQueue:[queued]},fresh:{ok:true,videoId:VIDEO_A,mediaUrl:MEDIA_A,mediaCandidates:[MEDIA_A]}});
  assert.equal(f.calls.find(c=>c.path==='/v1/downloads').body.media_url,MEDIA_A);
});

test('in-page transcription follows the real queue before the worker starts',async()=>{
  const f=await harness();
  const job={id:'abc123def456',url:'https://www.youtube.com/watch?v=fixture123',title:'测试视频',status:'queued',download_complete:true,job_id:'asr',options:{transcribe_after_download:true}};
  f.jobs.set(job.id,job);f.watchLocalTask(job);await f.settle();
  assert.equal(f.sent.at(-1).message,'转写排队中');
  job.status='transcribing';await f.pollLocalTask(job.id);
  assert.equal(f.sent.at(-1).message,'正在转写');
});

test('watcher retains progress through more than 200 misses and resumes separate terminal stages',async()=>{
  const f=await harness({online:false});
  const job={id:'abc123def456',url:URL_A,title:'原视频',status:'downloading',progress:.4,options:{transcribe_after_download:true}};
  f.jobs.set(job.id,job);f.watchLocalTask(job);await f.settle();
  for(let i=0;i<250;i++)await f.pollLocalTask(job.id);
  assert.equal(f.localTaskWatchers.size,1);assert.equal(f.saved.watchedDownloadTasks.length,1);
  assert.equal(f.saved.watchedDownloadTasks[0].lastJob.progress,.4);
  assert.equal(f.sent.length,0);assert.equal(f.timers.at(-1).delay,30000);
  f.setOnline(true);Object.assign(job,{status:'transcribing',download_complete:true,job_id:'asr123'});
  await f.pollLocalTask(job.id);await f.pollLocalTask(job.id);
  assert.equal(f.sent.filter(m=>m.stage==='download').length,1);
  Object.assign(job,{status:'done'});await f.pollLocalTask(job.id);await f.pollLocalTask(job.id);
  assert.equal(f.sent.filter(m=>m.stage==='transcribe').length,0);
  assert.ok(f.sent.every(m=>m.taskUrl===URL_A&&m.sourceTitle==='原视频'));
});

function localRejection() {
  return {id:'abc123def456',url:URL_A,status:'awaiting_browser',
    error:{code:'media_forbidden',diagnostic:{fallback_pending:'browser',can_refresh_media:true}},
    options:{transcribe_after_download:true,rejected_media:[createHash('sha256').update(MEDIA_A).digest('hex')]}};
}

test('a fresh same-video signature retries locally on the original job, without a tab or Chrome download',async()=>{
  const f=await harness({fresh:{ok:true,videoId:VIDEO_A,mediaUrl:MEDIA_A,mediaCandidates:[MEDIA_A,MEDIA_B]}});
  let opened=0;f.chrome.tabs.create=async()=>{opened++;};
  const job=localRejection();
  await f.handleLocalTaskFailed(job);
  const calls=f.calls.filter(c=>c.path.endsWith('/fallback'));
  assert.equal(calls.length,1);
  assert.equal(calls[0].path,'/v1/downloads/abc123def456/fallback');
  assert.deepEqual(calls[0].body,{stage:'refresh',media_candidates:[MEDIA_B]});
  assert.equal(opened,0);assert.equal(f.transfers.length,0);assert.equal(f.cookieReads,0);
  assert.equal(f.calls.some(c=>c.path==='/v1/downloads'),false);
});

for(const takeOver of [false,true]) test('stale video capture uses only a muted temporary tab and respects takeover '+takeOver,async()=>{
  const f=await harness();
  const closed=[],muted=[],opened=[];
  let activate;
  Object.assign(f.chrome.tabs,{
    create:async options=>{opened.push(options);return {id:8,active:false};},
    get:async()=>({id:8,url:URL_A,active:false}),
    remove:async id=>closed.push(id), update:async(id,opts)=>muted.push([id,opts.muted]),
    onActivated:{addListener(cb){activate=cb;},removeListener(){activate=null;}},
  });
  const send=f.chrome.tabs.sendMessage;
  f.chrome.tabs.sendMessage=(id,msg,cb)=>{
    if(id===8)cb({ok:true,activeTarget:true,videoId:VIDEO_A,mediaUrl:MEDIA_B});
    else return send(id,msg,cb);
  };
  const retry=f.handleLocalTaskFailed(localRejection());
  await f.settle();
  assert.equal(opened.length,1);assert.equal(opened[0].active,false);assert.equal(opened[0].url,URL_A);
  assert.deepEqual(muted,[[8,true]]);
  if(takeOver)activate({tabId:8});
  f.timers.find(t=>t.delay===750).fn();
  await retry;
  assert.deepEqual(closed,takeOver?[]:[8]);
  assert.equal(activate,null);
  assert.equal(f.transfers.length,0);
  assert.equal(f.calls.find(c=>c.path.endsWith('/fallback')).body.stage,'refresh');
});

test('a failed Chrome fallback does not open another Chrome download',async()=>{
  const f=await harness({fresh:{ok:true,videoId:VIDEO_A,mediaUrl:MEDIA_B}});
  const job=localRejection();
  job.options.browser_attempted=['a'.repeat(64)];
  job.error={code:'browser_download_interrupted',diagnostic:{fallback_pending:'browser'}};
  await f.handleLocalTaskFailed(job);
  assert.equal(f.calls.find(c=>c.path.endsWith('/fallback')).body.stage,'resolver');
  assert.equal(f.transfers.length,0);
});

test('temporary fallback transport outage does not finish or erase the original media snapshot',async()=>{
  const f=await harness({online:false});
  const job={id:'abc123def456',url:URL_A,status:'awaiting_browser',error:{code:'media_forbidden',diagnostic:{fallback_pending:'browser'}},options:{}};
  f.submitMediaHints.set(job.id,{mediaUrl:MEDIA_A,playUrl:'https://www.douyin.com/aweme/v1/play/?video_id=fixture'});
  await f.handleLocalTaskFailed(job);
  assert.equal(f.calls.filter(c=>c.path.endsWith('/finish-fallback')).length,0);
  assert.ok(f.submitMediaHints.has(job.id));
  // 先生 2026-10-18：首错换道必给一次安抚（stage=fallback），离线也不例外；
  // 除此之外仍不得有失败/进度类页面通知。
  const reassurance=f.sent.filter(m=>m.stage==='fallback');
  assert.equal(reassurance.length,1);assert.match(reassurance[0].message,/正在重试下载/);
  assert.equal(f.sent.filter(m=>m.stage!=='fallback').length,0);
});

test('fallback reassurance fires once per task even when the stage is retried',async()=>{
  const f=await harness({online:false});
  const job={id:'abc123def456',url:URL_A,status:'awaiting_browser',error:{code:'media_forbidden',diagnostic:{fallback_pending:'browser'}},options:{}};
  f.submitMediaHints.set(job.id,{mediaUrl:MEDIA_A,playUrl:'https://www.douyin.com/aweme/v1/play/?video_id=fixture'});
  await f.handleLocalTaskFailed(job);
  // 同 stage 重入被 fallbacksInFlight 去重；换 stage 重入时 fallbackReassured
  // 也保证每个任务只安抚一次。
  await f.handleLocalTaskFailed(job);
  job.error.diagnostic.fallback_pending='resolver';
  await f.handleLocalTaskFailed(job);
  assert.equal(f.sent.filter(m=>m.stage==='fallback').length,1);
});

test('queued click can be cancelled offline and never submits after reconnect',async()=>{
  const f=await harness({online:false});const job=await f.submitPageDownload({url:URL_A,title:'原视频',mediaUrl:MEDIA_A});
  const cancelled=await f.cancelQueuedTask(job.id);assert.equal(cancelled.status,'cancelled');
  f.setOnline(true);await f.flushSubmissionQueue();
  assert.equal(f.calls.filter(c=>c.path==='/v1/downloads').length,0);
  assert.equal(f.queuedMediaHints.size,0);
});

test('ambiguous accepted submission cancels by its durable receipt without another download',async()=>{
  let lose=true;
  const f=await harness({handler:({path,body,jobs,refs})=>{
    if(path==='/v1/downloads'&&!body.cancel_request_id&&lose){lose=false;const job={id:'abc123def456',url:body.url,title:body.title,status:'downloading',progress:.1,options:body.options};jobs.set(job.id,job);refs.set(body.client_request_id,job.id);throw offline();}
  }});
  const queued=await f.submitPageDownload({url:URL_A,title:'原视频',mediaUrl:MEDIA_A});
  f.setOnline(false);await f.cancelQueuedTask(queued.id);f.setOnline(true);await f.flushSubmissionQueue();await f.settle();
  assert.equal(f.jobs.get('abc123def456').status,'cancelled');
  assert.equal(f.calls.filter(c=>c.path==='/v1/downloads'&&!c.body.cancel_request_id).length,1);
  assert.equal(f.transfers.length,0);
});

test('returning to the original page reads durable progress without replaying success notices',async()=>{
  const f=await harness();const result=await f.submitPageDownload({url:'https://www.youtube.com/watch?v=fixture123',title:'原标题'});await f.settle();
  const job=f.jobs.get(result.id);Object.assign(job,{status:'done',download_complete:true});await f.pollLocalTask(job.id);
  const count=f.sent.length,state=await f.taskStateForUrl(job.url);
  assert.equal(state.status,'done');assert.equal(state.title,'原标题');assert.equal(f.sent.length,count);
  const restart=await harness({seed:f.saved});assert.equal(restart.sent.length,0);assert.equal((await restart.taskStateForUrl(job.url)).status,'done');
});

test('offline WebSocket preflight creates no socket and backoff is bounded',async()=>{
  const f=await harness({online:false,websocket:true});
  assert.equal(f.sockets.length,0);
  let timer=f.timers.find(t=>t.delay>=1600&&t.delay<=2400);assert.ok(timer);
  timer.fn();await f.settle();
  assert.equal(f.sockets.length,0);assert.ok(f.timers.some(t=>t.delay>=3200&&t.delay<=4800));
  for(let i=0;i<8;i++){f.timers.at(-1).fn();await f.settle();}
  assert.ok(f.timers.every(t=>t.delay<=15000));
  f.setOnline(true);await Promise.all([f.connectDesktopEvents(),f.connectDesktopEvents(),f.connectDesktopEvents()]);
  assert.equal(f.sockets.length,1);f.sockets[0].readyState=1;f.sockets[0].onopen();await f.settle();
  await f.connectDesktopEvents();assert.equal(f.sockets.length,1);
});

test('offline queued submissions keep retrying on a 5s cadence instead of giving up permanently',async()=>{
  const f=await harness({online:false});
  const queued=await f.submitPageDownload({url:URL_A,title:'离线任务'});
  assert.equal(queued.queued,true);
  // Advance through 8 consecutive offline retry cycles (>31s old cutoff); retry timer must stay armed at <=5000ms.
  for(let i=0;i<8;i++){
    const next=f.timers.filter(t=>t.delay<=5000).at(-1);
    assert.ok(next,`expected retry timer on iteration ${i}`);
    next.fn();await f.settle();
  }
  const latest=f.timers.at(-1);
  assert.ok(latest && latest.delay===5000);
  f.setOnline(true);latest.fn();await f.settle();
  assert.equal(f.jobs.size,1);
});

test('download followed by transcription failure keeps a successful download and names the failed stage',async()=>{
  const f=await harness();const result=await f.submitPageDownload({url:'https://www.youtube.com/watch?v=fixture123',title:'原标题',transcribe:true});await f.settle();
  const job=f.jobs.get(result.id);Object.assign(job,{status:'failed',download_complete:true,job_id:'asr123'});await f.pollLocalTask(job.id);
  assert.equal(f.sent.filter(m=>m.message==='下载成功').length,1);
  assert.equal(f.sent.filter(m=>m.message==='转写失败，请在 FoilPage 查看').length,1);
  assert.equal(f.sent.filter(m=>m.message==='下载失败，请在 FoilPage 查看').length,0);
});


test('Chrome interruption during desktop outage retains its owned mapping until acknowledged',async()=>{
  const f=await harness();
  const result=await f.submitPageDownload({url:URL_A,title:'原视频',mediaUrl:'https://www.douyin.com/aweme/v1/play/?video_id=fixture'});await f.settle();
  f.chrome.downloads.search=(query,callback)=>{const items=[{id:1,state:'interrupted',error:'NETWORK_FAILED',bytesReceived:10,totalBytes:100}];callback?.(items);return Promise.resolve(items);};
  f.setOnline(false);await f.handleBrowserDownloadInterrupted(1);
  assert.equal(Object.keys(f.saved.shengjianBrowserDownloadJobs).length,1);
  assert.equal(f.calls.filter(call=>call.path==='/v1/download-failures').length,0);
  assert.equal(f.jobs.get(result.id).status,'awaiting_browser');
  f.setOnline(true);await f.recoverBrowserDownloads();
  assert.equal(Object.keys(f.saved.shengjianBrowserDownloadJobs).length,0);
  assert.equal(f.calls.filter(call=>call.path.endsWith('/browser-failure')).length,2); // failed transport + acknowledged retry
  assert.equal(f.sent.filter(message=>message.stage==='failure').length,0);
});

function missingHistoryFixture({online=true,lookupError=false,startedAt=980000}={}) {
  const job={id:'abc123def456',url:URL_A,title:'原视频',status:'awaiting_browser',options:{mode:'browser',browser_fallback:true}};
  return harness({online,lookupError,initialJobs:[job],seed:{shengjianBrowserDownloadJobs:{'7':{taskId:job.id,title:job.title,startedAt}}},handler:({path,body,jobs})=>{
    if(path.endsWith('/browser-failure')) {
      assert.equal(body.browser_error,'BROWSER_DOWNLOAD_HISTORY_MISSING');
      const failed=jobs.get(job.id);failed.status='failed';return{job:failed};
    }
  }});
}

test('confirmed missing Chrome history closes only its durable owned task',async()=>{
  const f=await missingHistoryFixture();
  assert.equal(f.jobs.get('abc123def456').status,'failed');
  assert.equal(Object.keys(f.saved.shengjianBrowserDownloadJobs).length,0);
  await f.recoverBrowserDownloads();
  assert.equal(f.calls.filter(call=>call.path.endsWith('/browser-failure')).length,1);
  assert.equal(f.transfers.length,0);
});

test('temporary Chrome lookup errors preserve history ownership and never report missing',async()=>{
  const f=await missingHistoryFixture({lookupError:true});
  await f.recoverBrowserDownloads();
  assert.equal(f.jobs.get('abc123def456').status,'awaiting_browser');
  assert.equal(Object.keys(f.saved.shengjianBrowserDownloadJobs).length,1);
  assert.equal(f.calls.filter(call=>call.path.endsWith('/browser-failure')).length,0);
});

test('missing history report survives desktop outage until the original task acknowledges it',async()=>{
  const f=await missingHistoryFixture({online:false});
  assert.equal(Object.keys(f.saved.shengjianBrowserDownloadJobs).length,1);
  assert.equal(f.jobs.get('abc123def456').status,'awaiting_browser');
  const offlineReports=f.calls.filter(call=>call.path.endsWith('/browser-failure')).length;
  assert.ok(offlineReports>=1);
  f.setOnline(true);await f.recoverBrowserDownloads();
  assert.equal(Object.keys(f.saved.shengjianBrowserDownloadJobs).length,0);
  assert.equal(f.jobs.get('abc123def456').status,'failed');
  assert.equal(f.calls.filter(call=>call.path.endsWith('/browser-failure')).length,offlineReports+1);
});

test('newly created Chrome transfers have a ten-second lookup grace window',async()=>{
  const f=await missingHistoryFixture({startedAt:995000});
  f.advance(4999);await f.recoverBrowserDownloads();
  assert.equal(f.calls.filter(call=>call.path.endsWith('/browser-failure')).length,0);
  assert.equal(Object.keys(f.saved.shengjianBrowserDownloadJobs).length,1);
  f.advance(1);await f.recoverBrowserDownloads();
  assert.equal(f.calls.filter(call=>call.path.endsWith('/browser-failure')).length,1);
  assert.equal(f.jobs.get('abc123def456').status,'failed');
});

test('legacy Chrome ownership without a timestamp gets its own first-observation grace',async()=>{
  const f=await missingHistoryFixture({startedAt:null});
  assert.equal(f.saved.shengjianBrowserDownloadJobs['7'].missingSince,1000000);
  assert.equal(f.calls.filter(call=>call.path.endsWith('/browser-failure')).length,0);
  f.advance(9999);await f.recoverBrowserDownloads();
  assert.equal(f.jobs.get('abc123def456').status,'awaiting_browser');
  f.advance(1);await f.recoverBrowserDownloads();
  assert.equal(f.jobs.get('abc123def456').status,'failed');
});

test('a malformed missing-history acknowledgement never discards the owned download',async()=>{
  const job={id:'abc123def456',url:URL_A,status:'awaiting_browser',options:{mode:'browser'}};
  const f=await harness({initialJobs:[job],seed:{shengjianBrowserDownloadJobs:{'7':{taskId:job.id,startedAt:980000}}},handler:({path})=>{
    if(path.endsWith('/browser-failure'))return{ok:true};
  }});
  await f.recoverBrowserDownloads();
  assert.equal(Object.keys(f.saved.shengjianBrowserDownloadJobs).length,1);
  assert.equal(f.jobs.get(job.id).status,'awaiting_browser');
  assert.equal(f.transfers.length,0);
});

test('completed Chrome transfer atomically persists pending import and resumes after restart',async()=>{
  const f=await harness();await f.submitPageDownload({url:URL_A,title:'原视频',mediaUrl:'https://www.douyin.com/aweme/v1/play/?video_id=fixture'});await f.settle();
  const completed={id:1,state:'complete',filename:'C:/fixture/Downloads/FoilPage/original.mp4'};
  f.chrome.downloads.search=(query,callback)=>{callback?.([completed]);return Promise.resolve([completed]);};
  f.setOnline(false);await f.handleBrowserDownloadComplete(1);
  assert.equal(Object.keys(f.saved.shengjianBrowserDownloadJobs).length,0);
  assert.equal(f.saved.shengjianPendingImports.length,1);
  assert.equal(f.calls.filter(call=>call.path==='/v1/imports').length,0);
  const restart=await harness({seed:f.saved,initialJobs:[...f.jobs.values()]});
  restart.chrome.downloads.search=(query,callback)=>{callback?.([completed]);return Promise.resolve([completed]);};
  await restart.resumeBackgroundQueue();
  assert.equal(restart.calls.filter(call=>call.path==='/v1/imports').length,1);
  assert.equal(restart.saved.shengjianPendingImports.length,0);
});

test('a live Chrome transfer exposes byte progress after leaving the source tab',async()=>{
  const f=await harness();const result=await f.submitPageDownload({url:URL_A,title:'原视频',mediaUrl:'https://www.douyin.com/aweme/v1/play/?video_id=fixture'});await f.settle();
  f.chrome.downloads.search=(query,callback)=>{const items=[{id:1,state:'in_progress',bytesReceived:42,totalBytes:100}];callback?.(items);return Promise.resolve(items);};
  await f.pollLocalTask(result.id);
  const jobs=await f.status(),snapshot=await f.taskStateForUrl(URL_A);
  assert.equal(snapshot.progress,.42);assert.equal(jobs.find(job=>job.id===result.id).progress,.42);
  assert.equal(f.transfers.length,1);
});

test('permanent import rejection keeps its durable work until the terminal report is acknowledged',async()=>{
  const job={id:'abc123def456',url:URL_A,title:'无后缀残留',status:'awaiting_browser',options:{mode:'browser',browser_fallback:true}};
  let failReport=true;
  const f=await harness({initialJobs:[job],seed:{shengjianPendingImports:[{downloadId:7,taskId:job.id,title:job.title,transcribe:false}]},handler:({path,jobs})=>{
    if(path==='/v1/imports')throw Object.assign(new Error('不支持的媒体格式'),{code:'unsupported_media_format',status:415});
    if(path.endsWith('/browser-failure')){
      if(failReport)throw offline();
      const failed=jobs.get(job.id);failed.status='failed';
      return{job:failed};
    }
  }});
  f.chrome.downloads.search=(query,callback)=>{const items=[{id:7,state:'complete',filename:'C:/fixture/Downloads/FoilPage/无后缀残留'}];callback?.(items);return Promise.resolve(items);};
  await f.flushPendingImports();await f.settle();
  assert.equal(f.saved.shengjianPendingImports.length,1,'a lost failure report must stay recoverable');
  assert.equal(f.jobs.get(job.id).status,'awaiting_browser');
  failReport=false;await f.flushPendingImports();await f.settle();
  assert.equal(f.saved.shengjianPendingImports.length,0,'acknowledged terminal failure drains the import work');
  assert.equal(f.jobs.get(job.id).status,'failed');
  assert.equal(f.calls.filter(call=>call.path.endsWith('/browser-failure')).length,2);
  assert.equal(f.calls.filter(call=>call.path.endsWith('/browser-failure')).at(-1).body.phase,'browser_download_import');
  assert.equal(f.transfers.length,0);
});

// 2026-10-20 实机：downloadId 271 的 entry 自 10 月初起永久滞留（任务已不在、
// Chrome 下载记录已被清理），每轮 flush 都 remaining——自更新被它冻死。
test('day-old pending imports with missing Chrome records are drained',async()=>{
  const f=await harness({seed:{shengjianPendingImports:[
    {downloadId:271,taskId:'aac8aff37dc7',title:'已消失的下载',transcribe:false,queuedAt:1000000-25*60*60*1000},
    {downloadId:272,taskId:'bbb222ccc333',title:'新鲜滞留',transcribe:false,queuedAt:1000000-60_000},
  ]}});
  await f.flushPendingImports();await f.settle();
  const remaining=f.saved.shengjianPendingImports||[];
  assert.equal(remaining.length,1,'only the fresh entry survives');
  assert.equal(remaining[0].downloadId,272);
});

test('a day-old completed download still imports after the desktop reconnects',async()=>{
  const job={id:'aac8aff37dc7',url:URL_A,status:'awaiting_browser',options:{}};
  const f=await harness({initialJobs:[job],downloadItems:{271:[{id:271,filename:'C:/Downloads/resumable.mp4',state:'complete'}]},seed:{shengjianPendingImports:[
    {downloadId:271,taskId:job.id,title:'保留的下载',transcribe:false,queuedAt:1000000-25*60*60*1000},
  ]}});
  await f.flushPendingImports();await f.settle();
  assert.ok(f.calls.some(call=>call.path==='/v1/imports'&&call.body.path==='C:/Downloads/resumable.mp4'));
  assert.equal((f.saved.shengjianPendingImports||[]).length,0);
});

test('a late completed Chrome file repairs the same failed desktop task and its receipt',async()=>{
  const job={id:'aac8aff37dc7',url:URL_A,status:'failed',error:{code:'douyin_verification_required'},options:{mode:'browser'}};
  const f=await harness({initialJobs:[job],downloadItems:{271:[{id:271,filename:'C:/Downloads/late-success.mp4',state:'complete'}]},seed:{
    shengjianPendingImports:[{downloadId:271,taskId:job.id,title:'迟到的成功文件',transcribe:false,queuedAt:999000}],
    shengjianSubmissionQueue:[{clientId:'fixture-late-success',url:URL_A,taskId:job.id,status:'failed',lastJob:job,createdAt:999000,submittedNotified:true,failureNotified:true}],
  },handler:({path,body,jobs})=>{
    if(path==='/v1/imports'){
      assert.equal(body.download_id,job.id);
      assert.equal(body.browser_download,true);
      Object.assign(jobs.get(job.id),{status:'done',download_complete:true,progress:1,error:null});
      return {ok:true};
    }
  }});
  await f.flushPendingImports();await f.settle();
  assert.equal(f.calls.filter(call=>call.path==='/v1/imports').length,1);
  assert.equal(f.jobs.size,1,'late success must not create another download task');
  assert.equal(f.saved.shengjianSubmissionQueue[0].lastJob.status,'done');
  assert.equal((f.saved.shengjianPendingImports||[]).length,0);
  assert.ok(f.sent.some(message=>message.stage==='download'&&!message.error));
});

test('status refresh persists recovered success so going offline cannot restore a stale failure',async()=>{
  const failed={id:'aac8aff37dc7',url:URL_A,status:'failed',error:{code:'network_error'}};
  const done={...failed,status:'done',download_complete:true,progress:1,error:null};
  const f=await harness({initialJobs:[done],seed:{shengjianSubmissionQueue:[
    {clientId:'fixture-recovered-cache',url:URL_A,taskId:done.id,status:'failed',lastJob:failed,createdAt:999000,submittedNotified:true,failureNotified:true},
  ]}});
  assert.equal((await f.status()).find(item=>item.id===done.id).status,'done');
  f.setOnline(false);
  assert.equal((await f.status()).find(item=>item.id===done.id).status,'done');
  assert.equal(f.saved.shengjianSubmissionQueue[0].lastJob.status,'done');
});

test('an older failed receipt is reconciled even after success leaves the recent task window',async()=>{
  const failed={id:'aac8aff37dc7',url:URL_A,status:'failed',error:{code:'network_error'}};
  const done={...failed,status:'done',download_complete:true,progress:1,error:null};
  const f=await harness({initialJobs:[done],seed:{shengjianSubmissionQueue:[
    {clientId:'fixture-older-recovery',url:URL_A,taskId:done.id,status:'failed',lastJob:failed,createdAt:999000,submittedNotified:true,failureNotified:true},
  ]},handler:({path})=>{if(path.startsWith('/v1/downloads?'))return{jobs:[]};}});
  assert.equal((await f.status()).find(item=>item.id===done.id).status,'done');
  assert.equal(f.saved.shengjianSubmissionQueue[0].lastJob.status,'done');
});

for(const status of ['cancelled','done'])test(`late browser completion never reimports a ${status} desktop task`,async()=>{
  const job={id:'aac8aff37dc7',url:URL_A,status,options:{mode:'browser'}};
  const f=await harness({initialJobs:[job],downloadItems:{271:[{id:271,filename:'C:/Downloads/retained.mp4',state:'complete'}]},seed:{
    shengjianPendingImports:[{downloadId:271,taskId:job.id,transcribe:false,queuedAt:999000}],
  }});
  await f.flushPendingImports();await f.settle();
  assert.equal(f.calls.filter(call=>call.path==='/v1/imports').length,0);
  assert.equal(f.jobs.get(job.id).status,status);
});

test('a page notification failure cannot block a fallback handoff',async()=>{
  const f=await harness({fresh:{ok:true,videoId:VIDEO_A,mediaUrl:MEDIA_B}});
  const job={id:'abc123def456',url:URL_A,status:'awaiting_browser',error:{code:'media_forbidden',diagnostic:{fallback_pending:'browser'}},options:{}};
  f.jobs.set(job.id,job);
  const query=f.chrome.tabs.query;
  let first=true;
  f.chrome.tabs.query=(...args)=>{if(first){first=false;throw new Error('tabs unavailable');}return query(...args);};
  await assert.doesNotReject(f.handleLocalTaskFailed(job));
  assert.ok(f.calls.some(call=>call.path===`/v1/downloads/${job.id}/fallback`));
});

test('a pending import whose desktop task is gone is dropped immediately',async()=>{
  const f=await harness({seed:{shengjianPendingImports:[
    {downloadId:9,taskId:'aac8aff37dc7',title:'任务已清理',transcribe:false,queuedAt:1000000-60_000},
  ]},handler:({path})=>{
    if(path==='/v1/downloads/aac8aff37dc7')throw Object.assign(new Error('下载任务不存在'),{code:'not_found',status:404});
  }});
  await f.flushPendingImports();await f.settle();
  assert.equal((f.saved.shengjianPendingImports||[]).length,0,'not_found must drain the entry without waiting a day');
  assert.equal(f.calls.filter(call=>call.path==='/v1/imports').length,0);
});

test('unacknowledged failed receipts never become a new submitted notice on worker restart',async()=>{
  const f=await harness({deliveryAck:false});
  const accepted=await f.submitPageDownload({url:URL_A,title:'原视频',mediaUrl:MEDIA_A});await f.settle();
  const job=f.jobs.get(accepted.id);job.status='failed';
  await f.pollLocalTask(job.id);await f.settle();
  assert.equal(f.saved.shengjianSubmissionQueue[0].submittedNotified,false);
  assert.equal(f.saved.shengjianSubmissionQueue[0].failureNotified,true,'failure dedup is part of the durable receipt');
  const restored=await harness({seed:f.saved,initialJobs:[job]});
  await restored.resumeBackgroundQueue();await restored.settle();
  assert.equal(restored.sent.filter(message=>message.stage==='submitted').length,0,'a failed task must not replay submission success');
  assert.equal(restored.sent.filter(message=>message.stage==='failure').length,0,'already reported failure stays deduplicated');
  const restoredAgain=await harness({seed:restored.saved,initialJobs:[job]});
  await restoredAgain.resumeBackgroundQueue();await restoredAgain.settle();
  assert.equal(restoredAgain.sent.length,0,'a second worker recovery keeps terminal receipts quiet');
});


test('cancellation while an accepted POST is in flight never starts the Chrome download',async()=>{
  let release,started;
  const pending=new Promise(resolve=>{release=resolve;}),waiting=new Promise(resolve=>{started=resolve;});
  const f=await harness({handler:async({path,body,jobs,refs})=>{
    if(path==='/v1/downloads'&&!body.cancel_request_id){
      const job={id:'abc123def456',url:body.url,title:body.title,status:'awaiting_browser',options:body.options};jobs.set(job.id,job);refs.set(body.client_request_id,job.id);
      started();await pending;return{job:{...job,browser_download:{download_url:MEDIA_A,filename:'fixture.mp4'}}};
    }
  }});
  const submit=f.submitPageDownload({url:URL_A,title:'原视频',mediaUrl:'https://www.douyin.com/aweme/v1/play/?video_id=fixture'});
  await waiting;const entry=[...f.submissionQueue.values()][0];
  const cancel=f.cancelQueuedTask(entry.clientId);await f.settle();release();
  await Promise.all([submit,cancel]);await f.settle();
  assert.equal(f.transfers.length,0);assert.equal(f.jobs.get('abc123def456').status,'cancelled');
  assert.equal(f.sent.filter(message=>message.stage==='submitted').length,0);
});

test('a restarted worker cancels an owned live Chrome transfer from its durable mapping',async()=>{
  const job={id:'abc123def456',url:URL_A,title:'原视频',status:'awaiting_browser',options:{mode:'browser'}};
  const seed={shengjianBrowserDownloadJobs:{'7':{taskId:job.id,title:job.title,videoId:VIDEO_A}}};
  const f=await harness({seed,initialJobs:[job]});
  const cancelled=[];f.chrome.downloads.cancel=async id=>cancelled.push(id);
  await f.cancelOwnedBrowserDownloads(job.id);
  assert.deepEqual(cancelled,[7]);
  f.chrome.downloads.search=(query,callback)=>{const items=[{id:7,state:'in_progress',bytesReceived:60,totalBytes:100}];callback?.(items);return Promise.resolve(items);};
  f.watchLocalTask(job);await f.settle();await f.pollLocalTask(job.id);
  assert.equal(f.saved.watchedDownloadTasks[0].lastJob.progress,.6);
});


test('play endpoints stay out of local CDN downloads but remain available for fallback',async()=>{
  const f=await harness();const play='https://www.douyin.com/aweme/v1/play/?video_id=fixture';
  const job=await f.submitPageDownload({url:URL_A,title:'原视频',mediaUrl:play,playUrl:play,mediaCandidates:[play,MEDIA_A]});await f.settle();
  assert.equal(f.sent.filter(message=>message.stage==='submitted').length,1);
  assert.equal(f.sent.find(message=>message.stage==='submitted').taskUrl,URL_A);
  assert.equal(f.saved.shengjianSubmissionQueue[0].submittedNotified,true);
  assert.equal(f.transfers.length,0);assert.equal(f.cookieReads,0);
  const post=f.calls.find(c=>c.path==='/v1/downloads').body;
  assert.equal(post.mode,'local');
  assert.deepEqual(post.media_candidates,[MEDIA_A]);
  assert.equal(f.submitMediaHints.get(job.id).playUrl,play);
  assert.ok(!JSON.stringify(f.saved).includes('signature=fixture'));
});

test('suspended tabs do not block media capture or a receipt on the live page',async()=>{
  const f=await harness({fresh:{ok:true,videoId:VIDEO_A,mediaUrl:MEDIA_B}});
  const tabs=[{id:1,url:URL_A,frozen:true},{id:2,url:URL_A,discarded:true},{id:3},{id:4,url:URL_A}];
  const sent=[],send=f.chrome.tabs.sendMessage;
  f.chrome.tabs.query=(_query,cb)=>{cb?.(tabs);return Promise.resolve(tabs);};
  f.chrome.tabs.sendMessage=(id,message,cb)=>{
    sent.push([id,message.type]);
    if(id!==4)return new Promise(()=>{});
    return send(id,message,cb);
  };
  assert.equal((await f.askTabsForFreshMedia(VIDEO_A)).mediaUrl,MEDIA_B);
  const submission=f.submitPageDownload({url:URL_A,mediaUrl:MEDIA_B});
  await f.settle();
  assert.deepEqual(sent,[[4,'shengjian-fresh-media'],[3,'shengjian-toast'],[4,'shengjian-toast']]);
  f.timers.find(timer=>timer.delay===800).fn();
  assert.equal((await submission).status,'downloading');
  assert.equal(f.saved.shengjianSubmissionQueue[0].submittedNotified,true);
});

test('an unacknowledged Douyin receipt stays pending and is retried when the page listener returns',async()=>{
  const f=await harness({deliveryAck:false});
  const job=await f.submitPageDownload({url:URL_A,title:'原视频',mediaUrl:MEDIA_A});
  await f.settle();
  assert.equal(job.status,'downloading','the API acceptance is still returned to the page caller');
  assert.equal(f.saved.shengjianSubmissionQueue[0].submittedNotified,false,'a failed one-way send is not recorded as delivered');
  f.setDeliveryAck(true);
  await f.flushSubmissionQueue();
  assert.equal(f.saved.shengjianSubmissionQueue[0].submittedNotified,true,'a later page acknowledgement closes the receipt');
  assert.equal(f.sent.filter(message=>message.stage==='submitted').length,2,'the pending receipt is retried once the target listener can acknowledge it');
});


test('a permanent local authorization rejection never claims durable download acceptance',async()=>{
  const f=await harness({handler:({path})=>{if(path.startsWith('/v1/downloads?'))throw Object.assign(new Error('请重新连接 FoilPage'),{code:'unauthorized',status:401});}});
  const response=await f.message({type:'shengjian-page-submit',url:URL_A,title:'原视频',mediaUrl:MEDIA_A});
  assert.equal(response.ok,false);assert.equal(response.job.submission_failed,true);
  assert.match(response.message,/浏览器.*允许连接.*重新连接/);assert.equal(response.feedback_sent,true);
  assert.equal(f.sent.filter(message=>message.stage==='submitted').length,0);
  assert.equal(f.sent.filter(message=>message.stage==='failure').length,1);
  assert.equal(f.calls.filter(call=>call.path==='/v1/downloads').length,0);
  assert.equal(f.transfers.length,0);assert.equal(f.cookieReads,0);
});

for(const [code,expected] of [
  ['douyin_verification_required',/完成验证/],
  ['login_required',/FoilPage 桌面端登录/],
  ['unauthorized',/浏览器.*允许连接.*重新连接/],
  ['resolver_error',/任务页查看原因/],
]) {
  test(`runtime submission rejection ${code} delivers its classified next step`,async()=>{
    const f=await harness({handler:({path})=>{
      if(path==='/v1/downloads')throw Object.assign(new Error('本地任务未能创建'),{code,status:400});
    }});
    const response=await f.message({type:'shengjian-page-submit',url:URL_A,title:'原视频',mediaUrl:MEDIA_A});
    assert.equal(response.ok,false);assert.equal(response.feedback_sent,true);
    assert.equal(response.job.error.code,code);assert.match(response.message,expected);
    const failure=f.sent.filter(message=>message.stage==='failure');
    assert.equal(failure.length,1);assert.equal(failure[0].message,response.message);
    if(code!=='douyin_verification_required')assert.doesNotMatch(response.message,/F5|播放 2 秒/);
    assert.equal(f.transfers.length,0);
  });
}


for (const pageUrl of [URL_A, 'https://www.youtube.com/watch?v=fixture123']) {
for (const [body, title, bodyStatus, titleStatus, label, error] of [
  [true, false, 'done', 'disabled', '正文转写成功', false],
  [false, true, 'disabled', 'done', '标题转写成功', false],
  [true, true, 'done', 'done', '正文与标题转写成功', false],
  [true, true, 'done', 'skipped', '正文转写成功，标题处理失败', true],
  [true, true, 'skipped', 'done', '标题转写成功，正文处理失败', true],
  [true, true, 'skipped', 'skipped', '转写完成，正文与标题处理失败', true],
  [false, false, 'disabled', 'disabled', '转写成功', false],
]) {
  test(`linked transcription outcome stays in the task; page policy ${pageUrl}: ${label}`, async () => {
    const f=await harness();
    const accepted=await f.submitPageDownload({url:pageUrl,title:'原视频标题',mediaUrl:MEDIA_A,transcribe:true});
    const job=f.jobs.get(accepted.id);
    Object.assign(job,{status:'transcribing',progress:.8,download_complete:true,job_id:'asr123',
      body_enabled_snapshot:body,title_enabled_snapshot:title,body_status:bodyStatus,title_status:titleStatus,
      source_path:'C:/private/source.mp4',final_path:'C:/private/final.txt'});
    await f.pollLocalTask(job.id);await f.settle();
    Object.assign(job,{status:'done',transcription_label:label,transcription_error:error});
    await f.pollLocalTask(job.id);await f.pollLocalTask(job.id);
    const terminal=f.sent.filter(message=>message.stage==='transcribe');
    assert.equal(terminal.length,pageUrl === URL_A ? 0 : 1);
    if (terminal.length) { assert.equal(terminal[0].message,label);assert.equal(terminal[0].error,error); }
    assert.equal(f.sent.filter(message=>message.stage==='download').length,1);
    assert.equal(f.sent.filter(message=>message.stage==='failure').length,0);
    // The retained original-video snapshot survives navigation/restart and omits private queue paths.
    const snapshot=await f.taskStateForUrl(pageUrl);
    assert.equal(snapshot.transcription_label,label);assert.equal(snapshot.transcription_error,error);
    assert.equal(snapshot.body_enabled_snapshot,body);assert.equal(snapshot.title_enabled_snapshot,title);
    assert.equal(snapshot.body_status,bodyStatus);assert.equal(snapshot.title_status,titleStatus);
    assert.ok(!JSON.stringify(f.saved).includes('C:/private'));
    const restarted=await harness({seed:f.saved,initialJobs:[job]});
    assert.equal(restarted.sent.filter(message=>message.stage==='transcribe').length,0);
  });
}
}

// ---------------------------------------------------------------------------
// TASK-8.17 封面载荷：cover_url 必须经 queuedMediaHints 队列中转到达 POST
// /v1/downloads（历史上这一跳漏存导致 cover_url 恒为空串）；service worker
// 重启后经 shengjian-fresh-media 重建提示时封面同样要跟上。
// ---------------------------------------------------------------------------
test('douyin submission carries cover_url through the queued hints hop',async()=>{
  const cover='https://p3-ecmc.douyinpic.com/obj/tos/covers/fixture.jpeg';
  const f=await harness({});
  await f.submitPageDownload({url:URL_A,title:'带封面下载',mediaUrl:MEDIA_A,coverUrl:cover,transcribe:false});
  await f.settle();
  const posted=f.calls.filter(call=>call.path==='/v1/downloads'&&call.body?.url);
  assert.equal(posted.length,1);
  assert.equal(posted[0].body.cover_url,cover,'queuedMediaHints 必须携带 coverUrl 进 POST 载荷');
});

test('hint rebuild from the fresh-media response also carries the cover',async()=>{
  const cover='https://p9-pc.douyinpic.com/obj/tos/covers/fresh-rebuild.jpeg';
  const f=await harness({fresh:{ok:true,videoId:VIDEO_A,mediaUrl:MEDIA_A,coverUrl:cover}});
  // 消息不带媒体提示：flush 时会向页面询问 fresh-media 重建。
  await f.submitPageDownload({url:URL_A,title:'离线重放封面',transcribe:false});
  await f.settle();
  const posted=f.calls.filter(call=>call.path==='/v1/downloads'&&call.body?.url);
  assert.equal(posted.length,1);
  assert.equal(posted[0].body.cover_url,cover,'fresh-media 重建的提示必须连同 cover_url 提交');
});

test('refresh reads the target player past empty or cached replies from other tabs', async () => {
  const f = await harness({});
  const tabs = [{id:2, active:true}, {id:3}, {id:4}];
  f.chrome.tabs.query = (_query, callback) => callback(tabs);
  const replies = new Map([
    [2, {ok:true, videoId:VIDEO_A, activeTarget:false, mediaCandidates:[MEDIA_B]}],
    [3, {ok:true, videoId:VIDEO_A, gallery:[]}],
    [4, {ok:true, videoId:VIDEO_A, activeTarget:true, mediaCandidates:[MEDIA_A], gallery:[]}],
  ]);
  f.chrome.tabs.sendMessage = (id, _message, callback) => callback(replies.get(id));
  assert.equal((await f.askTabsForFreshMedia(VIDEO_A)).mediaCandidates[0], MEDIA_A);
  replies.delete(2);
  replies.delete(4);
  assert.equal(await f.askTabsForFreshMedia(VIDEO_A), null);
});

test('restoring a video with candidate URLs and an empty gallery still submits a video', async () => {
  const f = await harness({fresh:{ok:true, videoId:VIDEO_A, mediaCandidates:[MEDIA_A], gallery:[]}});
  await f.submitPageDownload({url:URL_A, transcribe:true});
  const posted = f.calls.filter(call => call.path === '/v1/downloads' && call.body?.url);
  assert.equal(posted.length, 1);
  assert.equal(posted[0].body.media_url, MEDIA_A);
  assert.equal(posted[0].body.options.transcribe_after_download, true);
  assert.equal(f.cookieReads, 0);
});

// ---------------------------------------------------------------------------
// TASK-8.18 图集载荷：kind:"gallery" 经队列中转直达 POST /v1/downloads——
// 无媒体提示、无 Cookie，桌面按签名直链逐张下载（取证④）。
// ---------------------------------------------------------------------------
const NOTE_URL='https://www.douyin.com/note/2234567890123456789';
const GALLERY_ROWS=[['https://p3-sign.douyinpic.com/tos-cn-i-0813/obj-1-a.webp','https://p9-pc.douyinpic.com/tos-cn-i-0813/obj-1-b.jpeg'],['https://p3-sign.douyinpic.com/tos-cn-i-0813/obj-2.webp']];

test('gallery submission posts the full image set without media hints or cookies',async()=>{
  const f=await harness({});
  await f.submitPageDownload({url:NOTE_URL,title:'格子图集',kind:'gallery',videoId:'2234567890123456789',
    galleryImages:GALLERY_ROWS,coverUrl:'https://p3-sign.douyinpic.com/tos-cn-i-0813/cover.webp',transcribe:true});
  await f.settle();
  const posted=f.calls.filter(call=>call.path==='/v1/downloads'&&call.body?.url===NOTE_URL);
  assert.equal(posted.length,1,'图集提交只发一次');
  const body=posted[0].body;
  assert.equal(body.mode,'local');
  assert.deepEqual(body.gallery_images,GALLERY_ROWS,'整组候选原样直达（形状由桌面再验）');
  assert.equal(body.cover_url,'https://p3-sign.douyinpic.com/tos-cn-i-0813/cover.webp');
  assert.equal(body.options.transcribe_after_download,false,'图文无音轨，绝不转写');
  assert.equal(body.options.browser_fallback,false);
  assert.equal('browser_session' in body,false,'图集不需要浏览器授权 Cookie');
  assert.equal('media_url' in body,false);
});

test('gallery rebuild after service-worker restart carries the set via fresh-media',async()=>{
  const f=await harness({fresh:{ok:true,videoId:'2234567890123456789',gallery:GALLERY_ROWS}});
  await f.submitPageDownload({url:NOTE_URL,title:'重启重建',kind:'gallery',videoId:'2234567890123456789'});
  await f.settle();
  const posted=f.calls.filter(call=>call.path==='/v1/downloads'&&call.body?.url===NOTE_URL);
  assert.equal(posted.length,1);
  assert.deepEqual(posted[0].body.gallery_images,GALLERY_ROWS,'fresh 响应的 gallery 也要能提交');
});

// 先生 2026-11-15：同 URL 换意图不再新建队列身份；近窗失败进预检结果。
// 实机库同一抖音 URL 反复点「转写」积累过 7 行失败记录（douyin_verification_
// required 连拦），本组用例锁住两个防重复提交的新合同。
test('same-url transcribe upgrade merges into the pending queue identity before dispatch',async()=>{
  const f=await harness({online:false});
  const url='https://www.youtube.com/watch?v=fixture123';
  const first=await f.submitPageDownload({url,title:'来源标题'});
  const second=await f.submitPageDownload({url,title:'来源标题',transcribe:true});
  assert.equal(first.id,second.id,'未派发的同 URL 提交复用同一凭据');
  assert.equal(f.saved.shengjianSubmissionQueue.length,1);
  assert.equal(f.saved.shengjianSubmissionQueue[0].transcribe,true);
  f.setOnline(true);await f.flushSubmissionQueue();await f.settle();
  const submitted=f.calls.find(c=>c.path==='/v1/downloads');
  assert.equal(submitted.body.options.transcribe_after_download,true,'合并后的凭据带上转写旗标');
  assert.equal(submitted.body.options.audio_only,false,'先下载后转写仍保留视频');
});

test('dispatched audio transcription cannot consume a later full download, even across restart', async () => {
  const url = 'https://www.youtube.com/watch?v=fixture123';
  const first = await harness();
  const audio = await first.submitPageDownload({url, transcribe:true});
  assert.equal(first.calls.find(c => c.path === '/v1/downloads').body.options.audio_only, true);
  const f = await harness({seed:first.saved, initialJobs:[...first.jobs.values()]});
  const video = await f.submitPageDownload({url});
  assert.notEqual(audio.id, video.id);
  assert.equal((await f.submitPageDownload({url})).id, video.id);
  assert.equal((await f.submitPageDownload({url,transcribe:true})).id, audio.id);
  const posts = f.calls.filter(c => c.path === '/v1/downloads');
  assert.equal(posts.length,1);
  assert.equal(posts[0].body.options.audio_only,false);
  assert.equal(posts[0].body.options.transcribe_after_download,false);
});

test('before dispatch either order merges into a single full video with transcription',async()=>{
  const url = 'https://www.bilibili.com/video/BV1234567890?p=3';
  for (const transcribe of [true,false]) {
    const f = await harness({online:false});
    const a = await f.submitPageDownload({url,transcribe});
    const b = await f.submitPageDownload({url,transcribe:!transcribe});
    assert.equal(a.id,b.id);
    const restart = await harness({seed:f.saved});
    await restart.flushSubmissionQueue();
    const posts = restart.calls.filter(c => c.path === '/v1/downloads');
    assert.equal(posts.length,1);
    assert.equal(posts[0].body.options.audio_only,false);
    assert.equal(posts[0].body.options.transcribe_after_download,true);
  }
});

test('preflight and receipt reuse respect changed quality, explicit variants and deleted assets',async()=>{
  const url = 'https://www.youtube.com/watch?v=fixture123';
  const f = await harness({initialJobs:[
    {id:'000000000111',url,status:'downloading',options:{quality:'720p'}},
    {id:'000000000112',url,status:'done',saved_available:false,options:{quality:'1080p'}},
    {id:'000000000113',url,status:'done',saved_available:true,options:{audio_only:true}},
  ],handler:({path,jobs})=>path.includes('&url=')?{jobs:[...jobs.values()],download_quality:'1080p'}:undefined});
  const check = await f.message({type:'shengjian-check-existing',url,action:'download'});
  assert.equal(check.done,false);
  assert.equal(check.active,false);
  const full = await f.submitPageDownload({url});
  const capped = await f.submitPageDownload({url,quality:'480p'});
  assert.notEqual(full.id,capped.id);
  assert.equal((await f.submitPageDownload({url,quality:'480p'})).id,capped.id);
  assert.deepEqual(f.calls.filter(c=>c.path==='/v1/downloads').map(c=>c.body.options.quality),['1080p','480p']);
});

test('availability is coalesced, isolated per video, redacted and checked again before opening',async()=>{
  const task = 'a0b0c0d0e0f0';
  const doc = '111111111111';
  const f = await harness({initialJobs:[
    {id:task,job_id:doc,url:URL_A,status:'done',saved_available:true,document_available:true,
      title:'private fixture title',options:{},source_path:'private-file'},
    {id:'222222222222',url:URL_A+'1',status:'downloading',options:{}},
  ],handler:({path})=>path==='/v1/show'?{shown:true}:undefined});
  const status = () => f.message({type:'shengjian-library-status',url:URL_A});
  const [a,b] = await Promise.all([status(),status()]);
  assert.deepEqual(JSON.parse(JSON.stringify(a)),{ok:true,saved:true,audio:false,active:false,document:true});
  assert.deepEqual(a,b);
  assert.equal(f.calls.filter(c => c.path.includes('&url=')).length,1);
  const open = destination => f.message({type:'shengjian-open-existing',url:URL_A,destination,taskId:'999999999999'});
  assert.equal((await open('document')).ok,true);
  assert.equal((await open('download')).ok,true);
  assert.deepEqual(f.calls.filter(c=>c.path==='/v1/show').map(c=>c.body.page),['document:'+doc,'download:'+task]);
  f.jobs.delete(task);
  assert.equal((await open('document')).missing,true);
  assert.equal(f.calls.filter(c => c.path==='/v1/show').length,2);
  f.setToken('');
  assert.equal((await status()).ok,false);
  assert.equal((await open('download')).ok,false);
  assert.doesNotMatch(JSON.stringify(f.saved),/private-file|private fixture/);
});

test('fresh completed preflight supersedes a stale running receipt before an explicit repeat', async () => {
  const url = 'https://www.youtube.com/watch?v=fixture123';
  const f = await harness({handler:({path,jobs})=>path.includes('&url=')
    ? {jobs:[...jobs.values()],download_quality:'best-available'} : undefined});
  const original = await f.submitPageDownload({url,quality:'best-available'});
  Object.assign(f.jobs.get(original.id),{status:'done',saved_available:true});
  assert.equal((await f.taskStateForUrl(url)).status,'downloading');
  const preflight = await f.message({type:'shengjian-check-existing',url,action:'download'});
  assert.equal(preflight.done,true);
  assert.equal(f.saved.shengjianSubmissionQueue[0].lastJob.status,'done');
  const fresh = await f.submitPageDownload({url});
  assert.notEqual(fresh.id,original.id);
  assert.equal(f.calls.filter(c=>c.path==='/v1/downloads').length,2);
});

test('offline default becomes the current desktop quality without a second receipt',async()=>{
  const url = 'https://www.youtube.com/watch?v=fixture123';
  let release;
  const probe = new Promise(resolve => {release = resolve;});
  const f = await harness({online:false,handler:async ({path,jobs})=>{
    if (path === '/v1/downloads?limit=1') await probe;
    if (path.includes('&url=')) return {jobs:[...jobs.values()],download_quality:'1080p'};
  }});
  const pending = await f.submitPageDownload({url});
  f.setOnline(true);
  const flushing = f.flushSubmissionQueue();
  await f.settle();
  await f.message({type:'shengjian-check-existing',url,action:'download'});
  const duplicate = f.submitPageDownload({url});
  await f.settle();
  release();
  await flushing;
  const resumed = await duplicate;
  assert.equal(resumed.client_request_id,pending.client_request_id);
  assert.equal(f.calls.filter(c=>c.path==='/v1/downloads').length,1);
  const separate = await f.submitPageDownload({url,quality:'480p'});
  assert.notEqual(separate.client_request_id,pending.client_request_id);
});

test('transcribe upgrade after dispatch posts a fresh credential instead of mutating the receipt',async()=>{
  const f=await harness();
  const url='https://www.youtube.com/watch?v=fixture123';
  await f.submitPageDownload({url,title:'来源标题'});await f.settle();
  assert.ok(f.saved.shengjianSubmissionQueue[0].taskId,'首个凭据已派发');
  await f.submitPageDownload({url,title:'来源标题',transcribe:true});await f.settle();
  await f.submitPageDownload({url,title:'来源标题',transcribe:true});
  await f.submitPageDownload({url,title:'来源标题'});
  const submits=f.calls.filter(c=>c.path==='/v1/downloads');
  assert.equal(submits.length,2,'换意图走新凭据让服务端按 URL 活跃任务合并旗标');
  assert.notEqual(submits[0].body.client_request_id,submits[1].body.client_request_id);
  assert.equal(submits[0].body.options.transcribe_after_download,false);
  assert.equal(submits[1].body.options.transcribe_after_download,true);
});

test('check-existing omits old errors when the user submits again',async()=>{
  const f=await harness({initialJobs:[
    {id:'aaa000000001',url:URL_A,title:'原视频',status:'failed',progress:1,options:{},
     error:{code:'douyin_verification_required',message:'拦截'},updated_at:'1970-01-01T00:10:00Z'},
  ]});
  const check=await f.message({type:'shengjian-check-existing',url:URL_A});
  assert.equal(check.ok,true);
  assert.equal(check.active,false);
  assert.equal(check.done,false);
  assert.equal(check.recentFailure,undefined);
});

test('a resumable network interruption keeps its download ID and retries once',async()=>{
  const f=await harness();
  const task=await f.submitPageDownload({url:URL_A,mediaUrl:PLAY});
  const interrupted={id:1,state:'interrupted',error:'NETWORK_FAILED',canResume:true};
  let resumes=0;
  f.chrome.downloads.search=(query,cb)=>cb([interrupted]);
  f.chrome.downloads.resume=async id=>{assert.equal(id,1);resumes++;};
  await f.handleBrowserDownloadInterrupted(1);
  assert.equal(resumes,1);
  assert.equal(f.saved.shengjianBrowserDownloadJobs['1'].taskId,task.id);
  assert.equal(f.saved.shengjianBrowserDownloadJobs['1'].resumeAttempted,true);
  assert.equal(f.calls.filter(call=>call.path.endsWith('/browser-failure')).length,0);
  assert.equal(f.sent.filter(event=>event.stage==='failure').length,0);
  await f.handleBrowserDownloadInterrupted(1);
  assert.equal(resumes,1);
  assert.equal(f.calls.filter(call=>call.path.endsWith('/browser-failure')).length,1);
});

test('native resume skips rejected, cancelled and non-resumable Chrome transfers', async () => {
  for (const [error, canResume] of [
    ['NETWORK_FAILED', false],
    ['SERVER_FORBIDDEN', true],
    ['SERVER_UNAUTHORIZED', true],
    ['SERVER_CROSS_ORIGIN_REDIRECT', true],
    ['USER_CANCELED', true],
  ]) {
    const f = await harness();
    const task = await f.submitPageDownload({url: URL_A, mediaUrl: PLAY});
    let resumes = 0;
    f.chrome.downloads.resume = async () => { resumes++; };
    f.chrome.downloads.search = ({id}, done) => done([{id, state: 'interrupted', error, canResume}]);
    await f.handleBrowserDownloadInterrupted(1);
    assert.equal(resumes, 0, error);
    const reports = f.calls.filter(call => call.path.endsWith('/browser-failure'));
    assert.equal(reports.length, 1, error);
    assert.equal(reports[0].path, `/v1/downloads/${task.id}/browser-failure`);
    assert.equal(reports[0].body.browser_error, error);
  }
});

test('Chrome resume rejection returns the owned transfer to its original task', async () => {
  const f = await harness();
  const task = await f.submitPageDownload({url: URL_A, mediaUrl: PLAY});
  const resumed = [];
  f.chrome.downloads.search = ({id}, done) => done([{
    id, state: 'interrupted', error: 'NETWORK_TIMEOUT', canResume: true,
  }]);
  f.chrome.downloads.resume = async id => {
    resumed.push(id);
    throw new Error('No longer resumable');
  };
  await f.handleBrowserDownloadInterrupted(9); // Unrelated browser download.
  await f.handleBrowserDownloadInterrupted(1);
  assert.deepEqual(resumed, [1]);
  const reports = f.calls.filter(call => call.path.endsWith('/browser-failure'));
  assert.equal(reports.length, 1);
  assert.equal(reports[0].path, `/v1/downloads/${task.id}/browser-failure`);
  assert.equal(reports[0].body.browser_error, 'NETWORK_TIMEOUT');
  assert.equal(f.transfers.length, 1);
});

test('a worker restart keeps the native resume limit across Chrome recovery scans', async () => {
  const first = await harness();
  const task = await first.submitPageDownload({url: URL_A, mediaUrl: PLAY});
  const interruption = {id: 1, state: 'interrupted', error: 'NETWORK_DISCONNECTED', canResume: true};
  const resumed = [];
  first.chrome.downloads.search = (_, done) => done([interruption]);
  first.chrome.downloads.resume = async id => { resumed.push(id); };
  await first.handleBrowserDownloadInterrupted(1);
  const items = {1: [{id: 1, state: 'in_progress'}]};
  const restored = await harness({seed: first.saved, initialJobs: [first.jobs.get(task.id)], downloadItems: items});
  restored.chrome.downloads.resume = async id => { resumed.push(id); };
  items[1] = [interruption];
  await restored.recoverBrowserDownloads();
  await restored.recoverBrowserDownloads();
  assert.deepEqual(resumed, [1]);
  const reports = restored.calls.filter(call => call.path.endsWith('/browser-failure'));
  assert.equal(reports.length, 1);
  assert.equal(reports[0].path, `/v1/downloads/${task.id}/browser-failure`);
  assert.equal(restored.transfers.length, 0);
});

// 先生 2026-11-16：离线拉起失败感知——协议窗弹错扩展无法感知，20s 未上线
// 必须给发起页手动指引。
test('launch attempt notifies manual guidance when desktop never comes online',async()=>{
  const f=await harness({online:false});
  await f.message({type:'shengjian-launch-attempt',videoId:'1234567890123456789'});
  // 触发 20s 监听定时器（夹具收集 setTimeout 不自动跑）。
  const watcher=f.timers.at(-1);
  assert.ok(watcher&&watcher.delay===20000,`expect a 20s watcher timer, got ${watcher&&watcher.delay}`);
  watcher.fn();
  await f.settle();
  const failure=f.sent.filter(m=>m.stage==='failure').at(-1);
  assert.ok(failure,'failure guidance should reach the page');
  assert.match(String(failure.message||failure.text||''),/手动打开 FoilPage|开始菜单/);
});

test('launch attempt stays silent when desktop is already online',async()=>{
  const f=await harness({online:true});
  await f.message({type:'shengjian-launch-attempt',videoId:'1234567890123456789'});
  const watcher=f.timers.at(-1);
  watcher.fn();
  await f.settle();
  assert.equal(f.sent.filter(m=>m.stage==='failure').length,0,'online path must not scare the user');
});

test('unpaired desktop can open without triggering a false launch warning',async()=>{
  const f=await harness({online:false});
  f.setToken('');
  const rejected=await f.message({type:'shengjian-page-submit',url:URL_A,transcribe:true});
  assert.equal(rejected.needs_connection,true);
  assert.equal(rejected.ok,false);
  await f.message({type:'shengjian-launch-attempt',videoId:VIDEO_A});
  f.setOnline(true);
  f.timers.at(-1).fn();
  await f.settle();
  assert.equal(f.sent.filter(m=>m.stage==='failure').length,0);
});

test('Bilibili P2 and P3 persist separately, stripping tracking but preserving part numbers', async () => {
  const url = 'https://www.bilibili.com/video/BV1234567890';
  const f = await harness({online:false});
  const second = await f.submitPageDownload({url:url+'?spm_id_from=fixture&p=2#fragment'});
  const same = await f.submitPageDownload({url:url+'?p=02&from=fixture'});
  const third = await f.submitPageDownload({url:url+'?p=3'});
  assert.equal(second.id, same.id);
  assert.notEqual(second.id, third.id);
  assert.deepEqual(f.saved.shengjianSubmissionQueue.map(item => item.url),[url+'?p=2',url+'?p=3']);
  const resumed = await harness({seed:f.saved});
  assert.deepEqual(resumed.calls.filter(call=>call.path==='/v1/downloads').map(call=>call.body.url), [url+'?p=2',url+'?p=3']);
  assert.equal((await resumed.taskStateForUrl(url+'?p=3')).url,url+'?p=3');
  assert.equal(await resumed.taskStateForUrl(url+'?p=1'),null);
});

test('terminal browser import errors dequeue cleanly and checkExistingDownloads filters audio-only for video download', async () => {
  const f = await harness({
    seed: {
      shengjianPendingImports: [{taskId: 'abc123def456', downloadId: 11, title: '测试', transcribe: false, queuedAt: 1000000}],
    },
    downloadItems: {
      11: [{id: 11, state: 'complete', filename: 'C:/tmp/a.mp4'}],
    },
    initialJobs: [
      {id: 'abc123def456', url: URL_A, status: 'awaiting_browser', options: {mode: 'browser'}},
      {id: '111111111111', url: 'https://youtu.be/audioonly01', status: 'done', options: {audio_only: true, quality: 'audio-only'}},
    ],
    handler: ({path, jobs}) => {
      if (path === '/v1/imports') {
        const j = jobs.get('abc123def456');
        if (j) j.status = 'failed';
        throw Object.assign(new Error('画质不可用'), {code: 'quality_unavailable', status: 400});
      }
      if (path.startsWith('/v1/downloads?') && path.includes('url=')) {
        const target = new URL('http://127.0.0.1' + path).searchParams.get('url');
        return {jobs: [...jobs.values()].filter(j => j.url === target)};
      }
    },
  });
  await f.flushPendingImports();
  assert.equal((f.saved.shengjianPendingImports || []).length, 0, 'terminal import error must not retry forever');

  const dlCheck = await f.message({type: 'shengjian-check-existing', url: 'https://youtu.be/audioonly01', action: 'download'});
  assert.equal(dlCheck.done, false, 'audio-only download must not trigger redownload prompt for full video action');
  assert.equal(dlCheck.active, false);
  const trCheck = await f.message({type: 'shengjian-check-existing', url: 'https://youtu.be/audioonly01', action: 'transcribe'});
  assert.equal(trCheck.done, true, 'audio-only download still counts as existing for transcribe action');
});

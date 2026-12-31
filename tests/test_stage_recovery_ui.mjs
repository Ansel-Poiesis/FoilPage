// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
import {after, before, test} from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import {pathToFileURL} from 'node:url';
import {chromium} from 'playwright';
import installMock from './ui_fixture.cjs';

let browser;
before(async () => { browser = await chromium.launch({headless:true}); });
after(async () => { await browser?.close(); });

async function selected(changes = {}, language = 'zh') {
  const p = await browser.newPage({viewport:{width:1280,height:800}});
  p.setDefaultTimeout(5000);
  p.errors = [];
  p.on('pageerror', e => p.errors.push(e.message));
  await p.addInitScript(installMock, {settings:{theme:'paper', ui_language:language}});
  await p.addInitScript(overrides => {
    const api = window.__MOCK__, bootstrap = api.get_bootstrap;
    const task = {kind:'transcription', task_id:'job:fixture', display_title:'窗外的风声',
      status:'failed', result_category:'未分类', error:'未检测到人声', error_details:{code:'no_speech'},
      progress:0, source_path:'原始视频.mp4', downloaded_path:'原始视频.mp4',
      download_saved:true, can_keep_download:true, ...overrides};
    api.get_bootstrap = () => ({...bootstrap(), tasks:[task]});
    api.get_tasks = () => [task];
    window.actions = [];
    api.play_media = row => { actions.push(['play',row.source_path]); return {ok:true}; };
    api.resolve_failed_transcription = (id, action) => {
      actions.push([id,action]);
      return {ok:true, task_id:id};
    };
    api.retry_refinement_stage = (id,stage) => {
      actions.push([id,stage]);
      return {ok:true, started:true};
    };
    api.retry_downloads = () => { actions.push('unexpected download'); return {ok:false}; };
    api.retranscribe_tasks = (ids,mode) => { actions.push([ids,mode]); return {ok:true, created:['local']}; };
  }, changes);
  await p.goto(pathToFileURL(path.resolve(import.meta.dirname, '../app/webview_ui/index.html')).href);
  await p.waitForSelector('.nav-row[aria-current=page]');
  await p.locator('[data-page=workbench]').click();
  await p.locator('.job-open').first().click();
  await p.locator('#inspector .task-primary-actions').waitFor({state:'attached'});
  return p;
}
const button = (page, name) => page.locator('#inspector').getByRole('button', {name, exact:true});

test('model wait opens the models step without retrying', async () => {
  const p = await selected({status:'queued', download_saved:null, can_keep_download:false,
    error:'等待转写模型 tiny', error_details:{code:'model_missing',model:'tiny'}});
  try {
    assert.match(await p.locator('#inspector').innerText(), /等待转写模型/);
    await button(p,'准备转写模型').click();
    await p.waitForSelector('#page-setup.active #setupPanel-models');
    assert.deepEqual(await p.evaluate(() => actions), []);
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

test('a skipped verification is distinct from a successful transcript and title', async () => {
  const p = await selected({status:'done',download_saved:null,can_keep_download:false,final_path:'intact.md',
    error:'',error_details:null,body_status:'done',title_status:'done',verify_status:'skipped'});
  try {
    assert.match(await p.locator('#inspector').innerText(), /整理完成 · 标题完成 · 核验未完成/);
    assert.match(await p.locator('.job-stages').innerText(), /核验\s*未完成/);
    assert.deepEqual(await p.evaluate(() => actions), []);
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

test('saved media is actionable even when the transcription failed', async () => {
  const p = await selected();
  try {
    assert.match(await p.locator('.job-stages').innerText(), /下载\s*已保存\s*转写\s*无语音/);
    assert.match(await p.locator('#inspector').innerText(), /下载已保存/);
    if (process.env.FOILPAGE_STAGE_SHOTS) await p.screenshot({path:path.join(process.env.FOILPAGE_STAGE_SHOTS,'saved.png')});
    await button(p, '打开文件').click();
    await button(p, '只重试转写').click();
    await button(p, '只保留视频').click();
    assert.deepEqual(await p.evaluate(() => actions), [
      ['play','原始视频.mp4'],['job:fixture','retry'],['job:fixture','keep'],
    ]);
    assert.equal(await button(p, '重试下载').count(), 0);
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

test('noise and incomplete media registrations never advertise a new download', async () => {
  const p = await selected({error_details:{code:'suspected_noise'}, download_saved:null,
    can_keep_download:false, local_asr_only:true, downloaded_path:''});
  try {
    assert.match(await p.locator('#inspector').innerText(), /请先试听/);
    await button(p, '只重试转写').click();
    assert.deepEqual(await p.evaluate(() => actions), [[['job:fixture'],'raw']]);
    assert.equal(await button(p, '只保留视频').count(), 0);
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

test('missing downloaded files do not claim success or offer a transcription from nothing', async () => {
  const p = await selected({download_saved:false, can_keep_download:false});
  try {
    assert.match(await p.locator('#inspector').innerText(), /下载文件缺失/);
    assert.equal(await button(p, '只保留视频').count(), 0);
    assert.equal(await button(p, '只重试转写').count(), 0);
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

for (const stage of ['body','title']) {
  test('refinement needs explicit confirmation and only retries ' + stage, async () => {
    const p = await selected({status:'done', retry_stage:stage, readable_tab:'raw', download_saved:null,
      final_path:'原文.md', raw_path:'原始转写.md', error:'AI 整理未完成',
      error_details:{code:'agent_failed', diagnostic:{transcript_preserved:true,phase:stage}}});
    try {
      assert.equal(await button(p, stage === 'body' ? '阅读原稿' : '在文本库阅读').isVisible(), true);
      await button(p, stage === 'body' ? '只重试整理' : '只重试标题').click();
      assert.match(await p.locator('#inspector').innerText(), /积分.*计费/);
      assert.deepEqual(await p.evaluate(() => actions), []);
      await button(p, '确认重试').click();
      assert.deepEqual(await p.evaluate(() => actions), [['job:fixture',stage]]);
      assert.equal(await button(p,'已提交重试').isDisabled(), true);
      assert.deepEqual(p.errors, []);
    } finally { await p.close(); }
  });
}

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

const query = '.research-panel .research-tools input[type=search]';
const source = '.passage-board > .passage-source';
const checkbox = 'input[type=checkbox]';

async function start(t, width = 1260, language = 'zh-CN') {
  const p = await browser.newPage({viewport:{width, height:width > 900 ? 790 : 620}});
  const errors = [];
  p.on('pageerror', e => errors.push(e.message));
  await p.route(/^https?:\/\//, route => {
    errors.push('Unexpected network request: ' + route.request().url());
    return route.abort();
  });
  t.after(async () => {
    const calls = await p.evaluate(() => window.paidCalls);
    await p.close();
    assert.deepEqual(errors, []);
    assert.deepEqual(calls, [], 'Local comparison must never start an AI task');
  });
  p.setDefaultTimeout(4500);
  await p.addInitScript(installMock, {settings:{ui_language:language, setup_completed:true, theme:'paper'}});
  await p.addInitScript(() => {
    const docs = ['同一篇访谈','同一篇访谈','旧版手记','气象站记录','冰川调查'].map((title, i) => ({
      task_id:'job:' + i, title, status:'done', has_final:true, has_raw:true, has_distill:i === 2,
      updated_at:'2026-12-0' + (8 - i), tags:['田野'],
    }));
    const originals = [
      {final:'🌿东坡的风向变了。', raw:'山谷里的风向每年都不一样。'},
      {final:'西坡的雪线比去年高。', raw:'去年我们记录了海拔。'},
      {final:'最新的整理稿不能冒充旧版。', distill:'秋天的候鸟已经启程。'},
      {final:'这一次潮汐来得早。'},
      {final:'序'.repeat(670000) + '证据上文' + '甲'.repeat(75) + '🗻冰层' + '乙'.repeat(80) + '证据下文' + '后'.repeat(500)},
    ];
    const clips = [
      ['job:0','山谷里的风向每年都不一样。','观察','批注不能用作原声 <img src=x onerror="window.injected=1">'],
      ['job:gone','旧港口的灯还亮着。','观察','已从本地删除来源'],
      ['job:1','去年我们记录了海拔。','测量','另一条记录'],
    ].map(([id,text,topic,note], i) => ({
      id, text, topic, note, clipId:i+1, revision:1, title:docs.find(d => d.task_id === id)?.title || '旧港口',
      tab:'raw', translationView:'off', version:0, versionId:'', index:1, anchor:text,
    }));
    window.paidCalls = []; window.reads = []; window.played = [];
    Object.defineProperty(navigator, 'clipboard', {value:{writeText:async text => { window.copied = text; }}});
    for (const method of ['synthesize_documents','distill_text','translate_text','verify_transcript_text','batch_agent_translate']) {
      __MOCK__[method] = () => { paidCalls.push(method); return {ok:false}; };
    }
    window.Audio = function () { return {play:async()=>{}, load(){}, pause(){}, removeAttribute(){}}; };
    __MOCK__.get_documents = () => docs;
    __MOCK__.get_tag_index = () => [];
    __MOCK__.list_library_clips = () => ({ok:true, clips:structuredClone(clips)});
    __MOCK__.get_reader = (id, tab, full = false, version = '') => {
      reads.push([id, tab, version, full]);
      const i = docs.findIndex(d => d.task_id === id);
      if (i < 0) return {ok:false, error:'任务不存在'};
      const run = version || 'new';
      if (tab === 'distill' && run === 'old' && window.withdrawn)
        return {ok:false, code:'version_missing', task_id:id, error:'旧版已删除'};
      let text = originals[i][tab];
      if (tab === 'distill' && run === 'new') text = '新版删掉了这一段。';
      if (i === 3 && window.withdrawn) text = '另一次潮汐来得迟。';
      const truncated = i === 4 && !full;
      return {ok:true, task_id:id, tab, text:truncated ? text.slice(0,666666) : text,
        title:docs[i].title, full_loaded:full, truncated,
        revision:i === 4 ? null : [id,tab,version,text].join(':'), replay:{code:'source_only', duration:31},
        distill_run_id:tab === 'distill' ? run : '',
        distill_versions:['new','old'].map(run_id => ({run_id, mode:'essence', active:run_id === run})),
      };
    };
    // The search backend clips by Unicode code point but reports offsets in UTF-16.
    __MOCK__.search_documents = (q, offset, limit) => {
      const rows = originals.map((entry, i) => {
        const matches = [];
        for (const [tab,text] of Object.entries(entry)) {
          const start = text.indexOf(q), end = start + q.length;
          if (start < 0) continue;
          const before = Array.from(text.slice(Math.max(0,start - 72), start)).slice(-36).join('');
          const after = Array.from(text.slice(end, end + 84)).slice(0,42).join('');
          matches.push({tab, start, end, snippet:before + q + after, match_start:before.length, match_end:before.length + q.length,
            version_id:tab === 'distill' ? 'old' : '', version_label:tab === 'distill' ? '2026-12-01 12:00' : ''});
        }
        return {task_id:docs[i].task_id, metadata_match:false, matches, has_more_matches:false};
      }).filter(row => row.matches.length);
      return {ok:true, offset, total:rows.length, items:rows.slice(offset,offset + limit), has_more:false};
    };
    __MOCK__.get_transcript_timeline = id => {
      if (id !== 'job:0') return {ok:false, code:'no_timeline'};
      const text = originals[0].raw;
      return {ok:true, task_id:id, tab:'timeline', text, readonly:true, revision:null,
        replay:{code:'ready', timeline:true, duration:31, cues:[[3.125,6.25,text.length]]}};
    };
    __MOCK__.get_transcript_clip = (id, start, end) => {
      played.push([id,start,end]); return {ok:true, audio:'YQ=='};
    };
  });
  await p.goto(pathToFileURL(path.resolve(import.meta.dirname,'../app/webview_ui/index.html')).href);
  await p.waitForSelector('.nav-row[aria-current=page]');
  return p;
}

async function chooseDoc(p, phrase) {
  await p.locator(query).fill(phrase);
  const item = p.locator('.research-item').filter({has:p.locator('.research-link mark', {hasText:phrase})});
  await item.locator(checkbox).check();
}

async function compare(p, count = 2) {
  await p.click('[data-local-compare]');
  await p.locator(source).nth(count - 1).waitFor();
  assert.equal(await p.locator(source).count(), count);
  assert.equal(await p.locator('[data-compare]:visible:enabled').count(), 0);
}

function passage(p, text) {
  return p.locator(source).filter({has:p.locator('.passage-text', {hasText:text})});
}

test('compare: different queries and identical titles keep independent hits and return to the same source', async t => {
  const p = await start(t);
  await p.click('[data-library-action=explore]');
  await chooseDoc(p, '风向');
  assert.equal(await p.locator('[data-local-compare]').isDisabled(), true);
  await chooseDoc(p, '雪线');
  assert.equal(await p.locator('[data-compare]').isEnabled(), true);
  await compare(p);
  const west = passage(p, '西坡');
  assert.equal(await west.locator('mark').textContent(), '雪线');
  const east = passage(p, '🌿东坡');
  assert.equal(await east.locator('mark').textContent(), '风向');
  await east.locator('[data-passage-next]').click();
  const raw = passage(p, '山谷里的风向');
  assert.equal(await raw.locator('mark').textContent(), '风向');
  assert.equal(await west.locator('mark').textContent(), '雪线');
  await raw.locator('[data-passage-open]').click();
  await p.locator('#readerBody').getByText('山谷里的风向每年都不一样。').waitFor();
  assert.equal(await p.evaluate(() => Library.currentTaskId()), 'job:0');
  await p.click('#readerReturnCompare');
  await raw.waitFor();
  assert.equal(await west.locator('mark').textContent(), '雪线');
  await p.click('[data-passage-back]');
  await p.locator(query).waitFor();
  assert.equal(await p.locator('[data-compare]').isEnabled(), true);
});

test('compare: recover full context around UTF-16 offsets past the 2 MB reader preview', async t => {
  const p = await start(t);
  await p.click('[data-library-action=explore]');
  await chooseDoc(p, '冰层');
  assert.doesNotMatch(await p.locator('.research-link').textContent(), /证据上文|证据下文/);
  await chooseDoc(p, '雪线');
  await compare(p);
  const body = passage(p, '冰层').locator('.passage-text');
  assert.equal(await body.locator('mark').textContent(), '冰层');
  const quote = await body.textContent();
  assert.ok(quote.includes('证据上文' + '甲'.repeat(75) + '🗻冰层' + '乙'.repeat(80) + '证据下文'));
  assert.ok(quote.length < 600, 'Use a bounded window, not the whole transcript');
  assert.deepEqual(await p.evaluate(() => reads.find(r => r[0] === 'job:4')), ['job:4','final','',true]);
});

test('compare: matching text alone is insufficient with a mismatched task, tab or version', async t => {
  const p = await start(t);
  await p.click('[data-library-action=explore]');
  for (const q of ['雪线','候鸟','潮汐']) await chooseDoc(p, q);
  await p.evaluate(() => {
    const read = __MOCK__.get_reader;
    __MOCK__.get_reader = (...args) => {
      const result = read(...args);
      if (result.task_id === 'job:1') result.tab = 'raw';
      else if (result.task_id === 'job:2') result.distill_run_id = 'new';
      else if (result.task_id === 'job:3') result.task_id = 'job:1';
      return result;
    };
  });
  await compare(p, 3);
  await p.locator(source + ' .passage-text', {hasText:'重新搜索'}).nth(2).waitFor();
  assert.equal(await p.locator(source + ' mark').count(), 0);
  assert.equal(await p.locator('[data-passage-open]:enabled, [data-passage-listen]:enabled').count(), 0);
});

test('compare: lost version and edited context cannot resolve to the latest text or another occurrence', async t => {
  const p = await start(t);
  await p.click('[data-library-action=explore]');
  await chooseDoc(p, '候鸟');
  await chooseDoc(p, '潮汐');
  await p.evaluate(() => { reads.length = 0; window.withdrawn = true; });
  await compare(p);
  await p.waitForFunction(() => reads.some(r => r[0] === 'job:2') && reads.some(r => r[0] === 'job:3'));
  assert.deepEqual(await p.evaluate(() => reads.filter(r => r[0] === 'job:2')), [['job:2','distill','old',true]]);
  assert.equal(await p.locator('[data-passage-copy]').isDisabled(), true);
  for (const card of await p.locator(source).all()) {
    const message = await card.locator('.passage-text').textContent();
    assert.match(message, /变更|变化|改变|更新|不存在|失效|不可用|已删除|重新|无法|已修改/);
    assert.doesNotMatch(message, /新版删掉|冒充旧版|另一次潮汐/);
    assert.equal(await card.locator('mark').count(), 0);
    assert.equal(await card.locator('[data-passage-open]').isDisabled(), true);
    assert.equal(await card.locator('[data-passage-listen]').isDisabled(), true);
  }
});

test('compare: recheck the displayed quote when returning to a version or looking for audio', async t => {
  const p = await start(t);
  await p.click('[data-library-action=explore]');
  await chooseDoc(p, '候鸟');
  await chooseDoc(p, '潮汐');
  await compare(p);
  await passage(p, '秋天的候鸟').locator('[data-passage-open]').click();
  await p.locator('#readerBody').getByText('秋天的候鸟已经启程。').waitFor();
  assert.equal(await p.evaluate(() => Library.currentTaskId()), 'job:2');
  await p.click('#readerReturnCompare');
  const tide = passage(p, '这一次潮汐');
  await tide.waitFor();
  await p.evaluate(() => { window.withdrawn = true; });
  await tide.locator('[data-passage-listen]').click();
  await p.locator('#readerBody').getByText('另一次潮汐来得迟。').waitFor();
  await p.locator('#readerReturnCompare').waitFor();
  assert.equal(await p.locator('#readerSources, #readerMatches:visible').count(), 0);
  assert.deepEqual(await p.evaluate(() => played), []);
});

test('compare: mixed clips and documents keep notes inert and play only on explicit request', async t => {
  const p = await start(t);
  await p.click('[data-library-action=explore]');
  await chooseDoc(p, '雪线');
  await p.click('[data-research-kind=clips]');
  assert.equal(await p.locator(query).inputValue(), '雪线');
  await p.locator(query).fill('风向');
  await p.locator('.research-item', {hasText:'山谷里的风向'}).locator(checkbox).check();
  await p.click('[data-research-kind=docs]');
  assert.equal(await p.locator('[data-compare]:visible:enabled').count(), 0);
  await compare(p);
  await passage(p, '西坡').waitFor();
  const clip = passage(p, '山谷里的风向');
  assert.match(await clip.locator('.passage-note').textContent(), /批注不能用作原声 <img/);
  assert.doesNotMatch(await clip.locator('.passage-text').textContent(), /批注/);
  assert.equal(await clip.locator('img').count(), 0);
  assert.equal(await p.evaluate(() => !!window.injected), false);
  await p.click('[data-passage-copy]');
  const copied = await p.evaluate(() => window.copied);
  assert.match(copied, /山谷里的风向每年都不一样。/);
  assert.match(copied, /西坡的雪线比去年高。/);
  assert.match(copied, /《同一篇访谈》/);
  assert.doesNotMatch(copied, /批注|<img/);
  await clip.locator('[data-passage-listen]').click();
  await p.waitForSelector('#readerSources .source-cue');
  assert.equal(await p.locator('#readerSources input').inputValue(), '山谷里的风向每年都不一样。');
  assert.deepEqual(await p.evaluate(() => played), []);
  await p.locator('#readerSources .source-cue button').first().click();
  await p.waitForFunction(() => played.length);
  assert.deepEqual(await p.evaluate(() => played), [['job:0',3.125,6.25]]);
});

test('compare: filtered clip library keeps orphan quotations readable on narrow English screens', async t => {
  const p = await start(t, 560, 'en');
  await p.click('[data-library-action=clips]');
  await p.locator('#libClipsPanel .lib-clip-filters input[type=search]').fill('观察');
  assert.equal(await p.locator('#libClipsPanel .lib-clip-list section').count(), 2);
  await p.click('#libClipsPanel [data-clip-action=compare]');
  await p.locator('.research-item').nth(1).waitFor();
  assert.equal(await p.locator('.research-item').count(), 2);
  assert.match(await p.locator('.research-stats').textContent(), /clips/i);
  for (const phrase of ['山谷里的风向','旧港口的灯'])
    await p.locator('.research-item', {hasText:phrase}).locator(checkbox).check();
  await compare(p);
  const missing = passage(p, '旧港口的灯还亮着。');
  assert.equal(await missing.locator('[data-passage-open]').isDisabled(), true);
  assert.equal(await missing.locator('[data-passage-listen]').isDisabled(), true);
  assert.equal(await p.evaluate(() => document.body.scrollWidth <= innerWidth), true);
  assert.equal(await p.locator('[data-passage-back]').isVisible(), true);
});

// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
import {after, before, test} from 'node:test';
import assert from 'node:assert/strict';
import {chromium} from 'playwright';
import installMock from './ui_fixture.cjs';
import {join} from 'node:path';

let browser;
before(async () => { browser = await chromium.launch(); });
after(async () => { await browser?.close(); });

async function viewer(t, {video=true, lang='zh', width=1240}={}) {
  const p = await browser.newPage({viewport:{width, height:760}});
  p.setDefaultTimeout(5000);
  const errors = [];
  p.on('pageerror', e => errors.push(e.message));
  t.after(async () => { await p.close(); assert.deepEqual(errors, []); });
  await p.addInitScript(installMock, {settings:{theme:'paper', ui_language:lang}});
  await p.addInitScript(video => {
    const lines = ['风从坡上来。', '天边泛起了白。'];
    const replay = {code:'ready', cues:[[0, 1, lines[0].length], [2, 3, lines[1].length]], duration:3};
    if (video) replay.frame_revision = 'video-v1';
    window.calls = [];
    __MOCK__.get_documents = () => [{task_id:'job:v', title:'清晨的山坡', status:'done', has_raw:true, has_final:true, tags:[]}];
    __MOCK__.get_reader = (id, tab) => ({ok:true, task_id:id, tab, title:'清晨的山坡', text:lines.join(''), replay});
    __MOCK__.get_transcript_clip = () => ({ok:true, audio:'audio'});
    window.Audio = class {
      constructor() { window.player = this; }
      async play() {}
      pause() { this.paused = true; }
      load() {}
      removeAttribute() {}
    };
    __MOCK__.transcript_excerpt = (...args) => {
      calls.push(args);
      if (args[3]) return {ok:true, count:args[2].length};
      const index = args[2][0];
      const canvas = document.createElement('canvas');
      canvas.width = 800; canvas.height = 450;
      const ctx = canvas.getContext('2d');
      const sky = ctx.createLinearGradient(0, 0, 0, 400);
      sky.addColorStop(0, '#b6d6ea'); sky.addColorStop(1, '#fff8dd');
      ctx.fillStyle = sky; ctx.fillRect(0, 0, 800, 450);
      ctx.fillStyle = '#fffdeb'; ctx.beginPath(); ctx.arc(540, 160, 52, 0, 7); ctx.fill();
      for (const [y, color] of [[290, '#6f9587'], [365, '#315c4b']]) {
        ctx.fillStyle = color; ctx.beginPath(); ctx.moveTo(0, y);
        ctx.bezierCurveTo(250, y-200, 500, y+120, 800, y-80);
        ctx.lineTo(800,450); ctx.lineTo(0,450); ctx.fill();
      }
      return {ok:true, title:'清晨的山坡', entries:[{index, text:lines[index], image:canvas.toDataURL('image/jpeg'),
        range:index ? '00:02–00:03' : '00:00–00:01'}]};
    };
  }, video);
  await p.goto(new URL('../app/webview_ui/index.html', import.meta.url).href);
  await p.waitForFunction(() => window.__appReady);
  await p.click('[data-page=library]');
  if (width < 850) await p.locator('.doc-open').first().click();
  await p.click('#readerTabs [data-version=raw]');
  await p.click('[data-replay-index="1"]');
  await p.waitForSelector('#transcriptReplay[data-state=playing]');
  return p;
}

test('view the exact cue after playback and export selected frames in source order', async t => {
  const p = await viewer(t);
  assert.deepEqual(await p.evaluate(() => calls), []);
  await p.evaluate(() => player.onended());
  await p.click('[data-replay-action=frame]');
  const d = p.locator('dialog.transcript-excerpt');
  await d.locator('img').waitFor();
  assert.equal(await d.locator('time').textContent(), '00:02–00:03');
  assert.equal(await d.locator('p').textContent(), '天边泛起了白。');
  assert.equal(await d.locator('[data-next]').isDisabled(), true);
  await d.locator('[data-prev]').click();
  await d.locator('input').check();
  assert.equal(await d.locator('[data-prev]').isDisabled(), true);
  assert.equal(await d.locator('[data-save]').textContent(), '导出图文稿 (2)');
  if (process.env.FOILPAGE_EXCERPT_SHOTS) await p.screenshot({path:join(process.env.FOILPAGE_EXCERPT_SHOTS, 'excerpt.png')});
  await d.locator('[data-save]').click();
  await d.waitFor({state:'detached'});
  assert.deepEqual(await p.evaluate(() => calls), [
    ['job:v','video-v1',[1],false], ['job:v','video-v1',[0],false], ['job:v','video-v1',[0,1],true],
  ]);
});

test('English narrow view, save cancellation and a changed video keep the reader usable', async t => {
  const p = await viewer(t, {width:550, lang:'en'});
  await p.click('[data-replay-action=frame]');
  const d = p.locator('dialog.transcript-excerpt');
  await d.locator('img').waitFor();
  assert.equal(await d.locator('[data-save]').textContent(), 'Save HTML (1)');
  assert.equal(await d.evaluate(node => node.scrollWidth <= node.clientWidth), true);
  if (process.env.FOILPAGE_EXCERPT_SHOTS) await p.screenshot({path:join(process.env.FOILPAGE_EXCERPT_SHOTS, 'excerpt-en.png')});
  await p.evaluate(() => { __MOCK__.transcript_excerpt = (...args) => args[3]
    ? {ok:false,cancelled:true} : {ok:false,code:'source_changed'}; });
  await d.locator('[data-save]').click();
  await d.locator('[data-prev]').click();
  assert.equal(await d.locator('img').isVisible(), false);
  assert.match(await d.locator('[role=status]').textContent(), /updated source/);
  await p.keyboard.press('Escape');
  await d.waitFor({state:'detached'});
  assert.equal(await p.locator('[data-replay-index="1"]').textContent(), '天边泛起了白。');
});

test('audio-only replay does not expose an image action', async t => {
  const p = await viewer(t, {video:false});
  assert.equal(await p.locator('[data-replay-action=frame]').count(), 0);
  assert.equal(await p.locator('[data-replay-action=copy]').isVisible(), true);
});

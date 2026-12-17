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

function audioFixture() {
  const wave = Buffer.alloc(44 + 16000);
  wave.write('RIFF'); wave.writeUInt32LE(wave.length - 8, 4);
  wave.write('WAVEfmt ', 8); wave.writeUInt32LE(16, 16);
  wave.writeUInt16LE(1, 20); wave.writeUInt16LE(1, 22);
  wave.writeUInt32LE(8000, 24); wave.writeUInt32LE(16000, 28);
  wave.writeUInt16LE(2, 32); wave.writeUInt16LE(16, 34);
  wave.write('data', 36); wave.writeUInt32LE(16000, 40);
  return wave.toString('base64');
}

async function open({width = 1280, language = 'zh', real = false, code = 'ready', timeline = false} = {}) {
  const p = await browser.newPage({viewport:{width, height:780}});
  p.errors = [];
  p.on('pageerror', e => p.errors.push(e.message));
  p.setDefaultTimeout(5000);
  await p.addInitScript(installMock, {settings:{theme:'paper', ui_language:language}});
  await p.addInitScript(({audio, real, code, timeline}) => {
    window.calls = [];
    window.players = [];
    window.sent = [];
    const first = '风轻轻吹过，', second = '树梢动了。';
    window.raw = first + second + '\n\n' + '抬头看。'.repeat(220);
    const cues = [[1, 4, first.length], [4.5, 7.25, second.length],
      ...Array.from({length:220}, (_,i) => [10 + i*2, 12 + i*2, 4])];
    window.__MOCK__.get_documents = () => [
      {task_id:'job:a', title:'夏天的树', status:'done', has_raw:!timeline,
        has_replay_timeline:timeline, has_final:true, tags:[]},
      {task_id:'job:b', title:'其他', status:'done', has_raw:true, has_final:true, tags:[]},
    ];
    window.__MOCK__.get_reader = (id, tab) => ({
      ok:true, task_id:id, title:'夏天的树', tab, text:tab === 'raw' ? raw : '整理过的内容',
      revision:'r1', replay:{code, cues, duration:450},
      verify_status:'done', verify_verdict:'warning', verify_score:71,
      verify_issues:['00:05', '00:00:04.5–00:00:07.25', '2:90', '标签'].map(timestamp =>
        ({timestamp, quote:'树梢', category:'other', description:'请对照录音。'})),
    });
    window.__MOCK__.get_transcript_clip = (...args) => {
      calls.push(args);
      return {ok:true, audio};
    };
    window.__MOCK__.get_transcript_timeline = id => ({
      ok:true, task_id:id, title:'夏天的树', tab:'timeline', revision:null, readonly:true,
      text:'**原话**\n<tag>', replay:{code, timeline:true, cues:[[0, 1, 6],[1, 2, 5]], duration:2},
    });
    const NativeAudio = window.Audio;
    window.Audio = function() {
      const player = new NativeAudio();
      if (!real) {
        player.play = async () => {};
        player.pause = () => { player.stopped = true; };
        player.load = () => {};
      }
      players.push(player);
      return player;
    };
  }, {audio:audioFixture(), real, code, timeline});
  await p.goto(pathToFileURL(path.resolve(import.meta.dirname, '../app/webview_ui/index.html')).href);
  await p.waitForSelector('.nav-row[aria-current=page]');
  await p.locator('[data-page=library]').click();
  if (width < 850) await p.locator('.doc-open').first().click();
  await p.locator(timeline ? '#readerTabs [data-version=timeline]' : '#readerTabs [data-version=raw]').click();
  await p.waitForSelector('#transcriptReplay');
  await p.evaluate(() => { window.copyText = text => sent.push(text); });
  return p;
}

const action = (p, name) => p.locator('[data-replay-action="' + name + '"]');
const cue = (p, idx) => p.locator('[data-replay-index="' + idx + '"]');

test('a missing Markdown transcript exposes literal read-only cues with independent timestamps', async () => {
  const p = await open({timeline:true});
  try {
    assert.equal(await p.locator('#editReaderBtn').isVisible(), false);
    assert.equal(await p.locator('#readerTabs [data-version=raw]').isVisible(), false);
    assert.equal(await p.locator('[data-replay-time]').count(), 2);
    assert.equal(await cue(p, 0).textContent(), '**原话**');
    assert.equal(await cue(p, 1).textContent(), '<tag>');
    await cue(p, 1).click();
    await p.waitForSelector('#transcriptReplay[data-state=playing]');
    assert.deepEqual(await p.evaluate(() => calls), [['job:a', 1, 2]]);
    assert.equal(await action(p, 'after').isDisabled(), true);
    await p.locator('#copyReaderBtn').click();
    assert.deepEqual(await p.evaluate(() => sent), ['**原话**\n<tag>']);
    await p.locator('#readerTabs [data-version=final]').click();
    assert.equal(await p.evaluate(() => players.at(-1).stopped), true);
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

test('raw transcript, search ranges, context expansion, copied attribution and editing', async () => {
  const p = await open();
  try {
    assert.equal(await cue(p, 1).textContent(), '树梢动了。');
    await cue(p, 1).click();
    await p.waitForSelector('#transcriptReplay[data-state=playing]');
    await action(p, 'again').click();
    await action(p, 'before').click();
    await action(p, 'after').click();
    assert.deepEqual(await p.evaluate(() => calls), [
      ['job:a', 4.5, 7.25], ['job:a', 4.5, 7.25], ['job:a', 1.5, 7.25], ['job:a', 1.5, 10.25],
    ]);
    assert.equal(await p.evaluate(() => players.slice(0,-1).every(a => a.stopped && !a.hasAttribute('src'))), true);
    await action(p, 'copy').click();
    assert.deepEqual(await p.evaluate(() => sent), ['「树梢动了。」\n— 夏天的树 [00:04.5–00:07.25]']);
    await action(p, 'stop').click();
    assert.equal(await p.evaluate(() => players.at(-1).stopped), true);
    await p.evaluate(() => {
      const node = document.querySelector('[data-replay-index="0"]');
      const range = new Range();
      range.selectNodeContents(node);
      window.getSelection().removeAllRanges();
      window.getSelection().addRange(range);
      node.click();
    });
    assert.equal(await p.evaluate(() => calls.length), 4);
    assert.equal(await p.evaluate(() => {
      const range = window.getSelection().getRangeAt(0);
      window.getSelection().removeAllRanges();
      return TranscriptReplay.playAt(range.startContainer, range.startOffset);
    }), true);
    assert.deepEqual(await p.evaluate(() => calls.at(-1)), ['job:a', 1, 4]);
    await p.locator('#copyReaderBtn').click();
    assert.equal(await p.evaluate(() => sent.at(-1) === raw), true);
    await p.locator('#editReaderBtn').click();
    assert.equal(await p.locator('.reader-editor').inputValue(), await p.evaluate(() => raw));
    assert.equal(await p.evaluate(() => players.at(-1).stopped && !players.at(-1).hasAttribute('src')), true);
    assert.equal(await p.locator('#transcriptReplay').count(), 0);
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

test('verification points, ranges and invalid labels on the edited document', async () => {
  const p = await open();
  try {
    await p.locator('#readerTabs [data-version=final]').click();
    await p.waitForSelector('#readerBody > p');
    assert.equal(await p.locator('.replay-cue').count(), 0);
    await p.locator('#readerVerifyTrigger').click();
    const timestamps = p.locator('button.verify-issue-ts');
    await timestamps.first().waitFor();
    assert.equal(await timestamps.count(), 2);
    assert.equal(await p.locator('span.verify-issue-ts').count(), 2);
    await timestamps.first().click();
    await timestamps.last().click();
    assert.deepEqual(await p.evaluate(() => calls), [['job:a', 3, 11], ['job:a', 4.5, 7.25]]);
    assert.equal(await action(p, 'copy').isVisible(), false);
    await p.locator('.doc-open').last().click();
    assert.equal(await p.evaluate(() => players.at(-1).stopped), true);
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

test('pending replies are discarded on navigation and playback never follows scrolling', async () => {
  const p = await open({width:560, language:'en'});
  try {
    await cue(p, 0).click();
    await p.waitForSelector('#transcriptReplay[data-state=playing]');
    assert.match(await p.locator('#transcriptReplay').innerText(), /Playing/);
    assert.equal(await p.locator('#transcriptReplay').evaluate(el => el.scrollWidth <= el.clientWidth), true);
    if (process.env.FOILPAGE_LISTEN_SHOTS) await p.screenshot({path:path.join(process.env.FOILPAGE_LISTEN_SHOTS, 'listen.png')});
    const scroll = await p.locator('#readerBody').evaluate(el => (el.scrollTop = 300, el.scrollTop));
    assert.ok(scroll > 0);
    await p.evaluate(() => players.at(-1).onended());
    assert.equal(await p.locator('#readerBody').evaluate(el => el.scrollTop), scroll);
    await p.evaluate(() => { __MOCK__.get_transcript_clip = () => new Promise(resolve => { window.finish = resolve; }); });
    await action(p, 'again').click();
    await p.waitForFunction(() => !!window.finish);
    await p.locator('[data-page=settings]').click();
    await p.waitForFunction(() => !document.querySelector('#transcriptReplay'));
    assert.equal(await p.evaluate(async () => {
      finish({ok:true, audio:'obsolete'});
      await new Promise(resolve => requestAnimationFrame(resolve));
      return players.length;
    }), 1);
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

test('missing files, missing cues, edits and late decode failures preserve readable text', async () => {
  for (const code of ['missing_source', 'no_timeline', 'unaligned', 'ready']) {
    const p = await open({code});
    try {
      if (code === 'ready') {
        await p.evaluate(() => { __MOCK__.get_transcript_clip = () => ({ok:false, code:'source_changed'}); });
        await cue(p, 0).click();
        await p.waitForSelector('#transcriptReplay[data-state=error]');
        assert.match(await p.locator('#transcriptReplay').innerText(), /已改变/);
      } else {
        assert.equal(await p.locator('.replay-cue').count(), 0);
      }
      assert.equal(await p.locator('#readerBody > p').first().textContent(), '风轻轻吹过，树梢动了。');
      assert.equal(await p.evaluate(() => players.length), 0);
      assert.deepEqual(p.errors, []);
    } finally { await p.close(); }
  }
});

test('a real Chromium audio element plays and releases the finite WAV clip', async () => {
  const p = await open({real:true});
  try {
    await cue(p, 0).focus();
    await p.keyboard.press('Enter');
    await p.waitForSelector('#transcriptReplay[data-state=playing]');
    await p.waitForSelector('#transcriptReplay[data-state=ended]');
    assert.equal(await p.evaluate(() => players.at(-1).paused && !players.at(-1).hasAttribute('src')), true);
    assert.deepEqual(p.errors, []);
  } finally { await p.close(); }
});

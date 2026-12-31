// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';
import vm from 'node:vm';

const window = {};
vm.runInNewContext(await readFile(new URL('../app/webview_ui/js/passage-context.js', import.meta.url), 'utf8'), {window});
const preview = (...args) => structuredClone(window.PassageContext.preview(...args));

test('emphasis can span a hit without changing the source range or erasing deletions', () => {
  const original = {before:'早前 ~~81 吨~~。\n\n',focus:'南岸**供水量',after:'**为 86 吨。'};
  const display = tab => structuredClone(window.PassageContext.display(original,tab));
  assert.deepEqual(display('final'),{before:'早前 ~~81 吨~~。\n',focus:'南岸供水量',after:'为 86 吨。'});
  assert.deepEqual(display('raw'),original);
  assert.equal(original.focus,'南岸**供水量');
});

// The index counts characters to take the snippet, then reports both ranges in UTF-16.
function hit(before, focus, after, extra = {}) {
  const prefix = Array.from(before).slice(-36).join('');
  return {tab: 'final', version_id: '', snippet: prefix + focus + Array.from(after).slice(0, 42).join(''),
    start: before.length, end: before.length + focus.length,
    match_start: prefix.length, match_end: prefix.length + focus.length, ...extra};
}

test('the opening is plain, bounded text with a natural sentence ending when available', () => {
  const line = '又一次走进这片林子。';
  const text = line.repeat(80);
  const opening = preview(text);
  assert.equal(opening.start, 0);
  assert.equal(opening.before + opening.focus, '');
  assert(text.startsWith(opening.after) && opening.after.endsWith('。'));
  assert(opening.after.length >= 260 && opening.after.length <= 320);
  assert.deepEqual(preview('<b>原文</b>'), {before: '', focus: '', after: '<b>原文</b>', start: 0});
  assert.equal(preview('').after, '');
});

test('UTF-16 offsets keep emoji, tabs, CRLF and the exact embedded Markdown', () => {
  const before = '😀第一段\r\n\r\n\t  🪶 ', focus = '尾部**关键词', after = '**\u3000与下一行。';
  const match = hit(before, '尾部关键词', '\u3000与下一行。', {end: before.length + focus.length});
  assert.deepEqual(preview(before + focus + after, match), {before, focus, after, start: before.length});
  const raw = '  \t\n🎧\r\n';
  const phrase = '风\t 雨\u00a0\n微光';
  assert.equal(preview(raw + phrase, hit(raw, phrase, '', {tab: 'raw'})).focus, phrase);
});

test('display and literal searches preserve the source even when decorators surround a hit', () => {
  const text = '🪶**风`吹`~~过~~__树__**枝。';
  const focus = '风`吹`~~过~~__树';
  const start = '🪶**'.length;
  const match = hit('🪶', '风吹过树', '枝。', {start, end: start + focus.length});
  assert.deepEqual(preview(text, match), {before: '🪶**', focus, after: '__**枝。', start});
  const literal = hit('🪶**风', '`吹`', '~~过~~__树__**枝。');
  assert.equal(preview(text, literal).focus, '`吹`');
  assert.equal(preview(text, {...match, start: start - 2}), null);
});

test('the selected historical occurrence is never replaced by another occurrence or version', () => {
  const before = '旧稿。风声。第二次，', focus = '风声', after = '更近。';
  const match = hit(before, focus, after, {tab: 'distill', version_id: 'v1'});
  const text = before + focus + after;
  assert.deepEqual(preview(text, match), {before, focus, after, start: before.length});
  for (const stale of ['改' + text, text + '追加。', text.replace('第二次', '第三次'), text.replace('更近', '更远'),
    before + '雨声' + after + '风声', '风声', before + focus]) {
    assert.equal(preview(stale, match), null);
  }
});

test('invalid, split-surrogate and missing ranges fail closed', () => {
  const text = '🎧风声';
  const match = hit('', '🎧', '风声');
  for (const changes of [{start: -1}, {start: 1}, {end: 1}, {end: 5}, {start: 0.5}, {end: undefined},
    {match_start: 1}, {match_end: 1}, {match_end: 0}, {snippet: '🎧'}, {snippet: null}]) {
    assert.equal(preview(text, {...match, ...changes}), null);
  }
  assert.equal(preview(null, match), null);
});

test('long passages retain complete nearby sentences without reformatting or splitting emoji', () => {
  const line = '今天在海边听潮。　';
  const before = line.repeat(60) + '她说，', after = '在这里。' + line.repeat(60);
  const result = preview(before + 'FoilPage' + after, hit(before, 'FoilPage', after));
  assert(before.endsWith(result.before) && result.before.startsWith(line));
  assert(after.startsWith(result.after) && result.after.endsWith(line));
  for (const part of [result.before, result.after]) assert(part.length >= 140 && part.length <= 240);
  const emoji = '👩‍💻'.repeat(320);
  const clipped = preview(emoji + '核心' + emoji, hit(emoji, '核心', emoji));
  assert(/^((👩‍💻)+)$/u.test(clipped.before) && /^((👩‍💻)+)$/u.test(clipped.after));
  assert.equal(clipped.start, emoji.length);
});

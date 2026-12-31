// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';
import vm from 'node:vm';

const window = {};
for (const name of ['reader-sources', 'fact-sources']) {
  const source = await readFile(new URL(`../app/webview_ui/js/${name}.js`, import.meta.url), 'utf8');
  vm.runInNewContext(source, {window});
}

function lookup(text, term, lines) {
  const start = text.indexOf(term);
  assert.notEqual(start, -1);
  const cues = lines.map((_, i) => [i, i + 1]);
  return structuredClone(window.FactSources.find({text, start, end: start + term.length}, lines, cues));
}

test('UTF-16 selection stays within a Chinese sentence and keeps every matching cue range', () => {
  const text = '🎧 前文。收入增长了70.5%。还有后文。';
  const lines = ['开场', '收入增长了', '70.5%。', '收入增长了70.5%。'];
  assert.deepEqual(lookup(text, '70.5%', lines), {
    query: '收入增长了70.5%。',
    matches: [{index: 1, end: 2, exact: true}, {index: 3, end: 3, exact: true}],
  });
});

test('paragraphs without punctuation do not leak into the query', () => {
  const text = '上一段\r\n今年共有70户\n下一段';
  assert.equal(lookup(text, '70', ['今年共有70户']).query, '今年共有70户');
  assert.deepEqual(lookup(text, '70户\n下一段', ['今年共有70户']), {query: '', matches: []});
});

test('English decimals are not sentence breaks, and adjacent English cues keep a space', () => {
  const text = 'Previous. Revenue rose by 70.5 percent. Next.';
  assert.deepEqual(lookup(text, '70.5', ['Revenue rose', 'by 70.5 percent.']), {
    query: 'Revenue rose by 70.5 percent.',
    matches: [{index: 0, end: 1, exact: true}],
  });
});

test('a changed number in a similar sentence is only a lead, never an unrelated digit match', () => {
  const result = lookup('本季度产量达到70万吨。', '70', ['本季度产量达到71万吨。', '无关记录为70。']);
  assert.deepEqual(result.matches, [{index: 0, end: 0, exact: false}]);
  assert.deepEqual(lookup('完全改写后的数值为70。', '70', ['70']).matches, []);
});

test('substring hits are downgraded even when the same number appears elsewhere', () => {
  for (const [text, term, lines] of [
    ['70户', '70', ['170户']],
    ['70元', '70元', ['-70元']],
    ['七十多颗', '七十多颗', ['一百七十多颗']],
    ['实际到账70', '70', ['实际到账70万']],
    ['增长70', '70', ['增长70%']],
    ['实际到账70', '70', ['实际到账70.5，另一个数是70']],
    ['Sales hit 70.', '70', ['Sales hit 70.5 today.']],
    ['实际到账70.', '70', ['实际到账70.', '5万元']],
    ['Visit York', 'York', ['Visit Yorkshire']],
  ]) {
    const result = lookup(text, term, lines);
    assert.equal(result.matches[0]?.exact, false, text);
  }
});

test('long context always contains the entire selected term near the sentence end', () => {
  const text = '前'.repeat(500) + '🎧本地识别费用70元。';
  const {query, matches} = lookup(text, '70元', [text]);
  assert(query.endsWith('🎧本地识别费用70元。'));
  assert(query.length < 240);
  assert.equal(matches[0].exact, true);
  const english = 'Before the meeting '.repeat(16) + 'we lost 70 items ' + 'after the meeting '.repeat(16);
  assert.equal(lookup(english, '70', [english]).matches[0].exact, true);
});

test('an exact group excludes misleading substrings regardless of cue order', () => {
  assert.deepEqual(lookup('70户', '70', ['170户', '70户', '270户', '70户']).matches, [
    {index: 1, end: 1, exact: true}, {index: 3, end: 3, exact: true},
  ]);
});

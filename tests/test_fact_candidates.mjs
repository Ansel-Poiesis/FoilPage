// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
import { test } from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { readFile } from 'node:fs/promises';

const sandbox = { window: {} };
const source = new URL('../app/webview_ui/js/fact-candidates.js', import.meta.url);
vm.runInNewContext(await readFile(source, 'utf8'), sandbox);
const { find } = sandbox.window.FactCandidates;

function matches(text, terms) {
  let cursor = 0;
  return Array.from(find(text, terms), hit => {
    assert.deepEqual(Object.keys(hit).sort(), ['end', 'kind', 'start']);
    assert.ok(hit.start >= cursor && hit.end > hit.start && hit.end <= text.length);
    cursor = hit.end;
    return text.slice(hit.start, hit.end) + '/' + hit.kind;
  });
}

test('quantities retain decimal, sign, magnitude, percent and units', () => {
  assert.deepEqual(matches('七十多颗、几十多颗、九十余人、百分之三点五、负三摄氏度、-2.5％、9.5kg、5 公里、30万公里、120万、42。'), [
    '七十多颗/number', '几十多颗/number', '九十余人/number', '百分之三点五/number',
    '负三摄氏度/number', '-2.5％/number', '9.5kg/number', '5 公里/number',
    '30万公里/number', '120万/number', '42/number',
  ]);
});

test('a whole amount or date takes precedence over embedded numbers', () => {
  assert.deepEqual(matches('¥ 1,299.50、人民币100万元、三百万元、$3.5、99元、4.8亿美元。'), [
    '¥ 1,299.50/money', '人民币100万元/money', '三百万元/money', '$3.5/money',
    '99元/money', '4.8亿美元/money',
  ]);
  assert.deepEqual(matches('2025年12月31日、二〇二四年十一月三十号、1998年、3月5日、2025-05-06、2024/9/1。'), [
    '2025年12月31日/date', '二〇二四年十一月三十号/date', '1998年/date',
    '3月5日/date', '2025-05-06/date', '2024/9/1/date',
  ]);
});

test('ASR spacing inside amounts and dates does not split a fact', () => {
  assert.deepEqual(matches('有 70 多颗牙齿，重量约为 2 万吨。'), ['70 多颗/number','2 万吨/number']);
  assert.deepEqual(matches('2020年 4 月 1 日收人民币 3,000.00 元，另付1.2 万元。'), [
    '2020年 4 月 1 日/date', '人民币 3,000.00 元/money', '1.2 万元/money',
  ]);
});

test('names stay within plausible spans rather than swallowing Chinese clauses', () => {
  assert.deepEqual(matches('山上落下来一层很薄的雾。'), []);
  assert.deepEqual(matches('我在北京大学听埃隆·马斯克对话史蒂夫·乔布斯。中国科学院使用 OpenAI 和 Sam Altman 发布的 GPT-4o。'), [
    '北京大学/name', '埃隆·马斯克/name', '史蒂夫·乔布斯/name', '中国科学院/name',
    'OpenAI/name', 'Sam Altman/name', 'GPT-4o/name',
  ]);
  assert.deepEqual(matches('我觉得这个公司真的好，那个大学也不错。一起看一下，一些人说万一，千万不要慌。'), []);
  assert.deepEqual(matches('请向中国建设银行股份有限公司和腾讯科技有限公司核实。'), [
    '中国建设银行股份有限公司/name', '腾讯科技有限公司/name',
  ]);
});

test('literal glossary terms take precedence, longest first, with UTF-16 offsets', () => {
  const terms = Object.freeze(['三一', ' 三一重工 ', '三一重工', 'AI', 'C++', '问(号)', '[.*]', '我们', null]);
  const text = '🌿三一重工与 OpenAI、AI、C++、问(号)、[.*]，我们了解三一。';
  assert.deepEqual(matches(text, terms), ['三一重工/name', 'OpenAI/name', 'AI/name', 'C++/name',
    '问(号)/name', '[.*]/name', '三一/name']);
  assert.deepEqual({ ...find(text, terms)[0] }, { start: 2, end: 6, kind: 'name' });
  assert.deepEqual(matches('', terms), []);
});

test('timecodes and URLs stay protected even if they contain terms', () => {
  const text = '[00:10:33.450] 00:10:34,000 --> 00:11:00,001 02:40 https://example.com/OpenAI/2026?count=20，www.example.cn/35、foo.ai/12。还有3个。';
  assert.deepEqual(matches(text, ['OpenAI', 'example']), ['3个/number']);
});

test('long unpunctuated and domain-like text does not displace later facts', () => {
  const text = '普通文稿'.repeat(50000) + 'a.'.repeat(60000) + ' 2026年11月1日支付20元';
  assert.deepEqual(matches(text), ['2026年11月1日/date', '20元/money']);
});

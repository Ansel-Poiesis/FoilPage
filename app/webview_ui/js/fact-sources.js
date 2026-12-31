// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
'use strict';

window.FactSources = (() => {
  const sentences = new Intl.Segmenter('zh-CN', {granularity: 'sentence'});
  const words = new Intl.Segmenter('zh-CN', {granularity: 'word'});

  function context({text, start, end}) {
    if (typeof text !== 'string' || !Number.isInteger(start) || !Number.isInteger(end) ||
        start < 0 || start >= end || end > text.length) return '';
    // Both Segmenter and the reader selection use UTF-16 offsets. A newline ends a sentence.
    const {segment, index} = sentences.segment(text).containing(start);
    const term = text.slice(start, end);
    if (!term.trim() || /[\r\n\u2028\u2029]/u.test(term) || end > index + segment.length) return '';
    if (segment.length <= 240) return segment.trim();
    const spans = words.segment(segment);
    const first = spans.containing(Math.max(0, start - index - 100));
    const last = spans.containing(Math.min(segment.length - 1, end - index + 99));
    return segment.slice(first.index, last.index + last.segment.length).trim();
  }

  // Protect token boundaries in a second, local check. A plain substring search
  // could otherwise match "70." inside "170.5", or "York" inside "Yorkshire".
  const guard = text => text.replace(
    /[+\-−]?\p{N}+(?:\n?[.,，]\n?\p{N}+)*(?:[万亿%％‰])?|负?[零〇一二两三四五六七八九十百千万亿几]+(?:点[零一二三四五六七八九]+)?|\p{Script=Latin}+/gu,
    '\u0001$&\u0002');
  function covers(phrase, guarded) {
    if (phrase.length === 1) return guarded.includes(guard(phrase));
    return window.ReaderSources.find(guard(phrase), [guarded], [[]]).some(hit => hit.exact);
  }

  function find(selection, lines, cues) {
    const query = context(selection);
    if (!query || !Array.isArray(lines)) return {query, matches: []};
    const term = selection.text.slice(selection.start, selection.end).trim();
    const hits = window.ReaderSources.find(query, lines, cues);
    const matches = hits.map(({index, end, exact}) => {
      if (exact) {
        // Mirror the reader's inter-cue spaces before guarding a split decimal.
        const quote = lines.slice(index, end + 1).map(line => line.trim()).join('\n')
          .replace(/(?<=[\p{Script=Latin}\d])\n(?=[\p{Script=Latin}\d])/gu, ' ').replaceAll('\n', '');
        // Include decimal continuations in adjacent cues, never their independent hits.
        const guarded = guard([lines[index - 1]?.trim(), quote, lines[end + 1]?.trim()].join('\n')).split('\n')[1];
        exact = covers(query, guarded) && covers(term, guarded);
      }
      return {index, end, exact};
    });
    // The reader labels a result set as a whole, so never mix leads with exact hits.
    const verified = matches.filter(hit => hit.exact);
    return {query, matches: verified.length ? verified : matches};
  }

  return {find};
})();

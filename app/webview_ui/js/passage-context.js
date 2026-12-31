// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
'use strict';

window.PassageContext = (() => {
  const sentences = new Intl.Segmenter('zh-CN', {granularity: 'sentence'});
  const graphemes = new Intl.Segmenter('zh-CN', {granularity: 'grapheme'});

  // Bound work to a small window even when the reader has loaded a full transcript.
  function context(text, anchor, left, min = 140, max = 240) {
    const span = (max + 4) * 2;
    const sample = left ? text.slice(Math.max(0, anchor - span), anchor) : text.slice(anchor, anchor + span);
    const chars = Array.from(sample);
    if (chars.length <= max) return sample;
    const boundary = n => left ? sample.length - chars.slice(-n).join('').length : chars.slice(0, n).join('').length;
    const far = boundary(max), near = boundary(min);
    let cut;
    for (const {index, segment} of sentences.segment(sample)) {
      if (left && index >= far && index <= near) { cut = index; break; }
      if (!left && index + segment.length >= near && index + segment.length <= far) cut = index + segment.length;
    }
    if (cut === undefined) {
      const cluster = graphemes.segment(sample).containing(far);
      cut = left && cluster.index < far ? cluster.index + cluster.segment.length : cluster.index;
    }
    return left ? sample.slice(cut) : sample.slice(0, cut);
  }

  function validRange(text, start, end) {
    return typeof text === 'string' && Number.isInteger(start) && Number.isInteger(end) &&
      start >= 0 && start < end && end <= text.length &&
      !/[\uDC00-\uDFFF]/.test(text[start]) && !/[\uD800-\uDBFF]/.test(text[end - 1]);
  }

  function preview(text, match = null) {
    if (typeof text !== 'string') return null;
    if (match === null) return {before: '', focus: '', after: context(text, 0, false, 260, 320), start: 0};
    const {start, end, snippet, match_start: from, match_end: to} = match;
    if (!validRange(text, start, end) || !validRange(snippet, from, to)) return null;

    // document_search.py reports UTF-16 offsets into two different strings. Only
    // literal markup searches retain decoration in the snippet. Never relocate.
    const needle = snippet.slice(from, to);
    const focus = text.slice(start, end);
    const decoration = /\*+|`+|~~|__/gu;
    const display = needle.search(decoration) < 0 ? part => part.replace(decoration, '') : part => part;
    if (!needle.trim() || display(focus) !== needle || focus[0] !== needle[0] || focus.at(-1) !== needle.at(-1)) return null;
    const before = context(text, start, true);
    const after = context(text, end, false);
    // _Text.hits takes 36 and 42 Unicode code points, not UTF-16 code units.
    const prefix = Array.from(display(before)).slice(-36).join('');
    const suffix = Array.from(display(after)).slice(0, 42).join('');
    if (prefix !== snippet.slice(0, from) || suffix !== snippet.slice(to)) return null;
    return {before, focus, after, start};
  }

  // Remove paired emphasis even if it straddles the hit. Keep the original
  // offsets for reader verification, including literal markup searches.
  function display({before,focus,after},tab) {
    if (tab !== 'final' && tab !== 'distill') return {before,focus,after};
    const text = before+focus+after;
    const omit = new Set();
    for (const match of text.matchAll(/(\*\*|__|`)([^\n]+?)\1/g)) {
      const end = match.index + match[0].length;
      for (let i=0;i<match[1].length;i++) {
        omit.add(match.index+i);
        omit.add(end-1-i);
      }
    }
    function clean(part,base) {
      return part.split('').filter((_,i) => !omit.has(base+i)).join('').replace(/\n{2,}/g,'\n');
    }
    return {before:clean(before,0),focus:clean(focus,before.length) || focus,after:clean(after,before.length+focus.length)};
  }

  function sentence(quote,offset) {
    return sentences.segment(quote).containing(offset)?.segment.trim() || quote;
  }
  return {preview,sentence,display};
})();

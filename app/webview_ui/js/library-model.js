// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
'use strict';

window.LibraryModel = Object.freeze({
  textSignature,
  documentView,
  sortedDocs,
  applyTagFilter,
  stripMarkdown,
});

function stripMarkdown(text) {
  let s = String(text || '').replace(/\r\n?/g, '\n');
  s = s.replace(/```[^\n]*\n([\s\S]*?)```/g, (_, body) => body.replace(/^\n+|\n+$/g, ''));
  s = s.replace(/!\[([^\]]*)\]\([^)]+\)/g, '$1');
  s = s.replace(/\[([^\]]+)\]\([^)]+\)/g, '$1');
  s = s.replace(/^\s{0,3}#{1,6}\s+/gm, '');
  s = s.replace(/^\s{0,3}>\s?/gm, '');
  s = s.replace(/^\s{0,3}[-*+]\s+/gm, '• ');
  s = s.replace(/^\s*(?:[-*_]\s*){3,}$/gm, '');
  s = s.replace(/`([^`]+)`/g, '$1');
  s = s.replace(/\*\*([^*]+)\*\*/g, '$1');
  s = s.replace(/__([^_]+)__/g, '$1');
  s = s.replace(/~~([^~]+)~~/g, '$1');
  s = s.replace(/(?<!\*)\*([^*\n]+)\*(?!\*)/g, '$1');
  return s.replace(/\n{3,}/g, '\n\n').trim();
}

function textSignature(text) {
  let value = 2166136261;
  for (const character of text) value = Math.imul(value ^ character.codePointAt(0), 16777619);
  return value >>> 0;
}

function documentView(doc, saved) {
  const tabs = {final: doc.has_final, raw: doc.has_raw, distill: doc.has_distill,
    timeline: doc.has_replay_timeline && !doc.has_raw};
  return {
    tab: tabs[saved?.tab] ? saved.tab : doc.has_final ? 'final' : doc.has_raw ? 'raw' : 'distill',
    translationView: doc.has_translation && ['off', 'replace', 'segments', 'page'].includes(saved?.translationView)
      ? saved.translationView : 'off',
  };
}

function sortedDocs(docs, order = 'newest') {
  return [...docs].sort((a, b) => {
    const ta = String(a.updated_at || '');
    const tb = String(b.updated_at || '');
    if (!ta && !tb) return 0;
    if (!ta) return 1;
    if (!tb) return -1;
    return order === 'oldest' ? ta.localeCompare(tb) : tb.localeCompare(ta);
  });
}

function applyTagFilter(docs, filter = '') {
  if (!filter) return docs;
  return docs.filter(doc => Array.isArray(doc.tags) && doc.tags.includes(filter));
}

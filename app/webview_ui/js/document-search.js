// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
/* Highlight rendered text without rewriting the reader, selection or audio. */
'use strict';
window.DocumentSearch = (() => {
  const highlighter = 'foilpage-hit';

  async function fetchResults(query, current) {
    const hits = new Map();
    let offset = 0;
    do {
      const page = await AppApi.searchDocuments(query, offset, 200);
      if (!current()) return null;
      if (!page?.ok || !Array.isArray(page.items)) throw new Error('Search unavailable');
      for (const item of page.items) hits.set(item.task_id, item);
      offset += page.items.length;
      if (!page.has_more) return hits;
      if (!page.items.length || offset >= page.total) throw new Error('Invalid search page');
    } while (current());
    return null;
  }

  function label(match) {
    return I18n.t(({final:'整理稿', raw:'原始转写', timeline:'原声时间轴', distill:'精简稿'})[match.tab] || '文稿');
  }

  function preview(row, hit) {
    const match = hit?.matches?.[0];
    if (!match) return;
    const text = match.snippet;
    const start = match.match_start, end = match.match_end;
    const snippet = document.createElement('span');
    snippet.className = 'doc-hit';
    const source = document.createElement('span');
    source.className = 'doc-hit-source';
    source.textContent = label(match);
    const content = document.createElement('span');
    content.dataset.i18nSkip = '';
    const mark = document.createElement('mark');
    mark.textContent = text.slice(start, end);
    const before = Array.from(text.slice(0, start));
    content.append((before.length > 14 ? '…' : '') + before.slice(-14).join(''), mark, text.slice(end));
    snippet.append(source, content);
    row.querySelector('.doc-meta').before(snippet);
  }

  function clear() {
    window.CSS?.highlights?.delete(highlighter);
    const bar = document.getElementById('readerMatches');
    if (bar) { bar.hidden = true; bar.replaceChildren(); }
  }

  // Source offsets include Markdown syntax. Re-anchor each block against
  // a bounded source window before choosing among repeated phrases.
  function find(body, match, text) {
    const needle = match.snippet.slice(match.match_start, match.match_end);
    if (!needle) return null;
    const literal = needle.replace(/[.*+?^{}$()|[\]\\]/g, '\\$&').replace(/\s+/g, '\\s+');
    const pattern = new RegExp(literal, 'giu');
    let best = null, distance = Infinity, sourceOffset = 0;
    for (const block of body.children) {
      if (block.id === 'readerHeading' || block.id === 'distillMetaBar' || block.hidden) continue;
      const value = block.textContent;
      const sample = value.trim().slice(0, 35);
      const pos = sample ? text.slice(sourceOffset, sourceOffset + 1024).indexOf(sample) : -1;
      if (pos > 0) sourceOffset += pos;
      pattern.lastIndex = 0;
      let hit;
      while ((hit = pattern.exec(value))) {
        const delta = Math.abs(sourceOffset + hit.index - match.start);
        if (delta < distance) {
          best = {block, start:hit.index, end:hit.index + hit[0].length};
          distance = delta;
        }
      }
      sourceOffset += value.length;
      if (best && sourceOffset > match.start + distance) break;
    }
    if (!best) {
      const title = body.querySelector('.reader-doc-title');
      pattern.lastIndex = 0;
      const hit = title && pattern.exec(title.textContent);
      if (!hit) return null;
      best = {block:title, start:hit.index, end:hit.index + hit[0].length};
    }
    const walker = document.createTreeWalker(best.block, NodeFilter.SHOW_TEXT);
    const range = document.createRange();
    let offset = 0, node;
    while ((node = walker.nextNode())) {
      const limit = offset + node.length;
      if (best.start >= offset && best.start < limit) range.setStart(node, best.start - offset);
      if (best.end <= limit) { range.setEnd(node, best.end - offset); return range; }
      offset = limit;
    }
    return null;
  }

  function locate(body, text, hit, index, navigate) {
    clear();
    const bar = document.getElementById('readerMatches');
    const match = hit.matches[index];
    if (!bar || !match) return;
    const range = find(body, match, text);
    bar.hidden = false;
    const status = document.createElement('span');
    status.className = 'reader-hit-status';
    status.setAttribute('role', 'status');
    const count = hit.matches.length;
    const resultLabel = label(match) + ' · ' + (index + 1) + ' / ' + count + (hit.has_more_matches ? '+' : '');
    status.textContent = range ? resultLabel : I18n.t('正文未定位，请重新搜索');
    bar.append(status);
    if (count > 1) {
      for (const [direction, name] of [[-1,'上一匹配'],[1,'下一匹配']]) {
        const button = document.createElement('button');
        button.className = 'btn ghost small';
        button.type = 'button';
        button.textContent = I18n.t(name);
        button.onclick = () => navigate((index + count + direction) % count, direction);
        button.dataset.step = direction;
        bar.append(button);
      }
    }
    const close = document.createElement('button');
    close.type = 'button'; close.className = 'icon-btn';
    close.setAttribute('aria-label', I18n.t('关闭定位'));
    close.textContent = '×';
    close.onclick = () => { clear(); body.querySelector('.reader-doc-title')?.focus({preventScroll:true}); };
    bar.append(close);
    if (range) {
      if (window.CSS?.highlights && window.Highlight) CSS.highlights.set(highlighter, new Highlight(range));
      else {
        const selection = window.getSelection();
        selection.removeAllRanges(); selection.addRange(range);
      }
      body.scrollTop += range.getBoundingClientRect().top - body.getBoundingClientRect().top - body.clientHeight * 0.33;
    }
  }

  return {fetchResults, preview, clear, locate};
})();

// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
/* Highlight rendered text without rewriting the reader, selection or audio. */
'use strict';
window.DocumentSearch = (() => {
  const highlighter = 'foilpage-hit';
  let resize;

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
    const meta = row.querySelector('.doc-meta');
    if (meta) meta.before(snippet);
    else row.append(snippet);
  }

  function clear() {
    resize?.disconnect();
    resize = null;
    window.CSS?.highlights?.delete(highlighter);
    const bar = document.getElementById('readerMatches');
    if (bar) { bar.hidden = true; bar.replaceChildren(); }
  }

  // Project the exact UTF-16 source interval through the same renderer as the
  // reader. Markers only enter an inert template, never the live document.
  function project(body, match, text) {
    const {start,end} = match;
    if (!Number.isInteger(start) || !Number.isInteger(end) || start < 0 || start >= end || end > text.length) return;
    const needle = match.snippet.slice(match.match_start, match.match_end);
    if (!needle) return;
    const blocks = Array.from(body.children).filter(b => !['readerHeading','distillMetaBar'].includes(b.id));
    if (match.tab === 'timeline') {
      const before = text.slice(0,start);
      const block = blocks[before.split(/\r?\n/).length-1];
      const offset = start-before.lastIndexOf('\n')-1;
      if (block?.textContent.slice(offset,offset+needle.length) === needle)
        return {block,start:offset,end:offset+needle.length};
      return;
    }
    const left = '\uE000', right = '\uE001';
    if (text.includes(left) || text.includes(right)) return;
    const template = document.createElement('template');
    template.innerHTML = Markdown.render(text.slice(0,start)+left+text.slice(start,end)+right+text.slice(end));
    const rendered = Array.from(template.content.children);
    // The reader folds a redundant leading H1 into its title area.
    if (rendered.length === blocks.length+1 && rendered[0].tagName === 'H1') {
      blocks.unshift(body.querySelector('#readerHeading .reader-doc-title'));
    }
    if (rendered.length !== blocks.length) return;
    const index = rendered.findIndex(el => el.textContent.includes(left));
    const block = blocks[index];
    if (!block || block.hidden) return;
    const marked = rendered[index].textContent;
    const from = marked.indexOf(left), to = marked.indexOf(right);
    if (to <= from || marked.slice(from+1,to) !== needle ||
        marked.replace(left,'').replace(right,'') !== block.textContent) return;
    return {block,start:from,end:to-1};
  }

  function find(body, match, text) {
    const best = project(body,match,text);
    if (!best) return null;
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
    const resultLabel = label(match) + '：' + (index + 1) + ' / ' + count + (hit.has_more_matches ? '+' : '');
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
      const reveal = () => {
        body.scrollTop += range.getBoundingClientRect().top - body.getBoundingClientRect().top - body.clientHeight * 0.33;
      };
      reveal();
      // A transcript panel and then its playback bar can shrink the reader twice.
      // Leave the user's scroll position alone when the hit is still visible.
      resize = new ResizeObserver(() => {
        if (!status.isConnected || !body.contains(range.startContainer)) return;
        const rect = range.getBoundingClientRect(), viewport = body.getBoundingClientRect();
        if (rect.top < viewport.top || rect.bottom > viewport.bottom) reveal();
      });
      resize.observe(body);
    }
  }

  return {fetchResults, preview, clear, locate};
})();

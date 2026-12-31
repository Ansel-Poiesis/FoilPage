// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
'use strict';

window.ReaderFacts = (() => {
  const t = (zh,en) => I18n.language === 'en' ? en : zh;
  const allKey = 'reader-facts', activeKey = 'reader-fact-current';
  let session;

  // Use rendered text offsets. A fact may cross Markdown emphasis or two cue
  // spans. Never insert controls or annotation text into the user's document.
  function collect(root, terms) {
    const items = [];
    for (const block of root.querySelectorAll('p,blockquote,li,td,th,h1,h2,h3,h4,h5,h6')) {
      if (block.closest('#readerHeading,#distillMetaBar,[hidden]')) continue;
      const text = block.textContent;
      const facts = FactCandidates.find(text, terms);
      if (!facts.length) continue;
      const walk = document.createTreeWalker(block, NodeFilter.SHOW_TEXT);
      let node = walk.nextNode(), offset = 0;
      function advance(to) {
        while (offset + node.length < to) {
          offset += node.length;
          node = walk.nextNode();
        }
      }
      for (const item of facts) {
        const range = new Range();
        advance(item.start + 1);
        range.setStart(node, item.start - offset);
        advance(item.end);
        range.setEnd(node, item.end - offset);
        if ([range.startContainer,range.endContainer].some(n => n.parentElement.closest('code,a'))) continue;
        items.push({...item, text, range});
      }
    }
    return items;
  }

  function close() {
    if (!session) return;
    session.events.abort();
    session.bar.remove();
    session.button.setAttribute('aria-expanded','false');
    CSS.highlights?.delete(allKey);
    CSS.highlights?.delete(activeKey);
    session = null;
    ReaderSources.close();
    TranscriptReplay.stop();
  }

  function open({root, button, taskId, title, terms}) {
    close();
    ReaderSources.close();
    TranscriptReplay.stop();
    const words = terms.split(/[\s,，、;；|]+/u).filter(Boolean).slice(0,12);
    const items = collect(root, words);
    const bar = document.createElement('section');
    bar.id = 'readerFacts';
    bar.setAttribute('aria-label',t('核对事实','Check facts'));
    bar.innerHTML = '<select></select><div class="fact-position" role="status" data-i18n-skip>' +
      '<strong data-fact-value></strong><span data-fact-count></span></div>' +
      '<div class="fact-controls"><button type="button" class="icon-btn" data-fact-prev>‹</button>' +
      '<button type="button" class="icon-btn" data-fact-next>›</button>' +
      '<button type="button" class="btn primary" data-fact-play></button>' +
      '<button type="button" class="icon-btn" data-fact-close>×</button></div>';
    const get = key => bar.querySelector('[data-fact-'+key+']');
    const filter = bar.querySelector('select');
    filter.setAttribute('aria-label',t('核对类别','Fact type'));
    const labels = {all:t('全部','All'), money:t('金额','Money'), date:t('日期','Dates'),
      number:t('数字','Numbers'), name:t('专名','Names')};
    for (const [key,label] of Object.entries(labels)) {
      if (key === 'all' || items.some(i => i.kind === key)) filter.add(new Option(label,key));
    }
    for (const [key,name] of [['prev',t('上一处','Previous fact')],['next',t('下一处','Next fact')],
      ['close',t('结束核对','Close fact check')]]) {
      get(key).title = name;
      get(key).setAttribute('aria-label',name);
    }
    get('play').textContent = t('回听','Listen');
    const events = new AbortController();
    session = {bar,button,events};
    button.setAttribute('aria-expanded','true');
    root.before(bar);
    const finish = () => { close(); button.focus({preventScroll:true}); };
    get('close').onclick = finish;
    function escape(e) {
      if (e.key === 'Escape' && !e.defaultPrevented && e.target !== filter) {
        e.preventDefault(); e.stopPropagation(); finish();
      }
    }
    bar.onkeydown = escape;
    root.addEventListener('keydown',escape,{signal:events.signal});
    if (!items.length) {
      for (const el of [filter,get('play'),get('prev'),get('next')]) el.hidden = true;
      get('value').textContent = t('未找到明显的数字、金额、日期或专名','No numbers, amounts, dates or names found');
      get('close').focus({preventScroll:true});
      return;
    }

    const canHighlight = CSS.highlights && window.Highlight;
    let group, index;
    function reveal() {
      const range = group[index].range;
      const rect = range.getBoundingClientRect(), viewport = root.getBoundingClientRect();
      if (rect.top < viewport.top + 12 || rect.bottom > viewport.bottom - 12)
        root.scrollTop += rect.top - viewport.top - root.clientHeight * .34;
      const table = range.startContainer.parentElement.closest('.md-table-wrap');
      if (table) {
        const bounds = table.getBoundingClientRect();
        if (rect.left < bounds.left || rect.right > bounds.right)
          table.scrollLeft += rect.left - bounds.left - table.clientWidth * .3;
      }
    }
    function select(next, scroll = true) {
      ReaderSources.close();
      TranscriptReplay.stop();
      index = (next + group.length) % group.length;
      const {range,kind} = group[index];
      const value = get('value');
      value.textContent = range.toString();
      value.title = labels[kind] + ' ' + value.textContent;
      get('count').textContent = (index+1) + ' / ' + group.length;
      if (canHighlight) {
        const highlight = new Highlight(range);
        highlight.priority = 1;
        CSS.highlights.set(activeKey,highlight);
      } else {
        const selection = window.getSelection();
        selection.removeAllRanges(); selection.addRange(range);
      }
      if (scroll) reveal();
    }
    function filterItems() {
      group = filter.value === 'all' ? items : items.filter(i => i.kind === filter.value);
      get('prev').disabled = get('next').disabled = group.length < 2;
      if (canHighlight) {
        const highlights = new Highlight();
        for (const item of group) highlights.add(item.range);
        CSS.highlights.set(allKey,highlights);
      }
      select(0);
    }
    function listen() {
      const fact = group[index];
      const cue = node => node.parentElement.closest('[data-replay-index]');
      const first = cue(fact.range.startContainer), last = cue(fact.range.endContainer);
      if (first && first.dataset.replayIndex === last?.dataset.replayIndex) {
        ReaderSources.close();
        return TranscriptReplay.playAt(first);
      }
      return ReaderSources.show({root, title, taskId, text:fact.range.toString(), fact});
    }
    filter.onchange = filterItems;
    get('prev').onclick = () => select(index-1);
    get('next').onclick = () => select(index+1);
    get('play').onclick = listen;
    root.addEventListener('click', e => {
      if (e.button || e.detail !== 1 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey ||
          e.target.closest('a,button,input,select') || !window.getSelection().isCollapsed) return;
      const caret = document.caretRangeFromPoint(e.clientX,e.clientY);
      if (!caret) return;
      const hit = group.findIndex(({range}) => range.isPointInRange(caret.startContainer,caret.startOffset) &&
        Array.from(range.getClientRects()).some(r => e.clientX >= r.left && e.clientX <= r.right &&
          e.clientY >= r.top && e.clientY <= r.bottom));
      if (hit < 0) return;
      e.stopPropagation(); // Avoid also triggering the raw cue's normal click handler.
      select(hit,false);
      listen();
    },{capture:true,signal:events.signal});
    filterItems();
    // Opening the transcript panel or playback controls shrinks the reading area.
    const observer = new ResizeObserver(reveal);
    observer.observe(root);
    events.signal.addEventListener('abort', () => observer.disconnect());
    get('play').focus({preventScroll:true});
  }
  return {open,close};
})();

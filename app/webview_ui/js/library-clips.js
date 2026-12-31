// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
// Source text and annotations belong to the current library, never browser preferences.
'use strict';
window.LibraryClips = (() => {
  let clips = [], readSerial = 0, opener;
  const drafts = new Map();
  const t = (zh, en) => I18n.language === 'en' ? en : zh;
  let reader, trigger, context, popup, listeners;

  function element(tag, text, className) {
    const el = document.createElement(tag);
    if (text) el.textContent = text;
    if (className) el.className = className;
    return el;
  }

  function button(action, label, run) {
    const el = element('button', label);
    el.type = 'button';
    el.dataset.clipAction = action;
    if (['copy','cite','all'].includes(action)) el.setAttribute('aria-live', 'polite');
    el.onclick = () => run(el);
    return el;
  }

  function dismiss(restore = false) {
    if (!popup) return;
    const target = popup.id === 'libClipsPanel' && opener?.isConnected ? opener : reader;
    opener?.setAttribute('aria-expanded', 'false');
    opener = null;
    popup.remove();
    popup = null;
    trigger.setAttribute('aria-expanded', 'false');
    if (restore && target.isConnected) target.focus({preventScroll:true});
  }

  function permitted() {
    const s = context?.state;
    return reader?.isConnected && AppState.currentView === 'library' && !window.LibraryReview?.active
      && !s.editing && !s.comparing && !s.selectMode;
  }

  function sync() {
    if (!trigger) return;
    const enabled = permitted();
    trigger.hidden = !clips.length || !enabled;
    trigger.querySelector('span').textContent = t('摘录', 'Clips');
    trigger.querySelector('b').textContent = String(clips.length);
    trigger.title = t('摘录库', 'Clip library');
    trigger.setAttribute('aria-label', trigger.title + ' ' + clips.length);
    if (!enabled || (!context.state.readerReady && popup?.id === 'libClipActions')) dismiss();
  }

  function surface(id, label) {
    dismiss();
    popup = element('div', '', 'lib-clip-surface');
    popup.id = id;
    popup.dataset.i18nSkip = '';
    popup.setAttribute('role', 'group');
    popup.setAttribute('aria-label', label);
    document.body.append(popup);
    return popup;
  }

  function version(c) {
    if (c.id === FirstRead.id) return t('参考稿','Reference');
    if (c.translationView !== 'off') return t('译文', 'Translation');
    if (c.tab === 'raw') return t('原始转写', 'Transcript');
    if (c.tab === 'timeline') return t('原声时间轴', 'Transcript cues');
    if (c.tab !== 'distill') return t('整理稿', 'Edited draft');
    const label = t('精简稿', 'Distilled draft');
    return c.version ? label + t(' 第 ' + c.version + ' 版', ' v' + c.version) : label;
  }

  function cited(c) {
    return c.text + '\n— ' + t('《' + c.title + '》', c.title) + '  ' + version(c);
  }

  async function copy(el, text) {
    if (el.hasAttribute('aria-busy') || el.hasAttribute('data-copied')) return;
    el.setAttribute('aria-busy', 'true');
    const ok = await copyText(text, '', {silent:true});
    el.removeAttribute('aria-busy');
    if (!ok) toast(t('复制失败', 'Could not copy'), 'error');
    if (!ok || !el.isConnected) return;
    const original = el.textContent;
    el.style.minWidth = el.offsetWidth + 'px';
    el.textContent = t('已复制', 'Copied');
    el.dataset.copied = 'true';
    setTimeout(() => {
      delete el.dataset.copied;
      el.style.minWidth = '';
      el.textContent = original;
    }, 1100);
  }

  async function load() {
    const serial = ++readSerial;
    const response = await AppApi.libraryClips().catch(() => null);
    if (serial !== readSerial) return;
    if (!response?.ok) return false;
    clips = response.clips;
    sync();
    return true;
  }

  async function write(el, operation) {
    if (el.disabled) return;
    el.disabled = true;
    el.setAttribute('aria-busy','true');
    const result = await operation().catch(() => null);
    el.disabled = false;
    el.removeAttribute('aria-busy');
    if (result?.ok) {
      ++readSerial;
      return result;
    }
    const error = result?.code === 'revision_conflict'
      ? t('摘录已被修改或移除。请保留批注后重新打开摘录库。', 'Clip changed or removed. Keep your note and reopen the library.')
      : result?.code === 'invalid_clip'
        ? t('无法保存，请检查选段和批注长度。', 'Check the length of the quote and note.')
        : t('摘录库写入失败，请重试。', 'Could not save changes. Please retry.');
    toast(error, 'error');
  }

  async function add(el, source) {
    const result = await write(el, () => AppApi.addLibraryClip(source));
    if (!result) return;
    const i = clips.findIndex(c => c.clipId === result.clip.clipId);
    if (i < 0) clips.push(result.clip); else clips[i] = result.clip;
    sync();
    if (!el.isConnected) return;
    dismiss();
    getSelection().removeAllRanges();
    if (!result.created) { open(); return; }
    trigger.focus({preventScroll:true});
    toast(t('已保存到本地摘录库', 'Saved to your local clip library'), 'success');
  }

  function trace(clip) {
    return button('trace', t('找原声', 'Find audio'), () => {
      dismiss();
      if (clip.id === FirstRead.id) return switchView('start',{sample:true});
      getSelection().removeAllRanges();
      context.onTrace(clip);
    });
  }

  function selected() {
    const selection = getSelection();
    const s = context.state;
    if (!permitted() || !s.readerReady || s.translationView === 'segments' || !reader.clientHeight
      || !selection?.rangeCount || selection.isCollapsed || document.querySelector('.ctx-menu, [aria-modal=true]')) return;
    const range = selection.getRangeAt(0);
    if (!reader.contains(range.commonAncestorContainer)) return;
    const start = range.startContainer;
    const block = (start.nodeType === Node.TEXT_NODE ? start.parentElement : start).closest('#readerBody > *');
    if (!block || block.matches('#readerHeading, #distillMetaBar, .translation-badge, .reader-empty')) return;
    const text = selection.toString().trim();
    const doc = context.currentDoc();
    if (!text || !doc || doc.task_id !== s.selectedId) return;
    const ref = range.cloneRange();
    if (!block.contains(range.endContainer)) ref.setEnd(block, block.childNodes.length);
    const versions = s.distillMeta?.versions || [];
    const idx = versions.findIndex(v => v.run_id === s.distillVersionId);
    const clip = {id:s.selectedId, title:doc.title || doc.task_id, tab:s.tab,
      translationView:s.translationView, versionId:s.distillVersionId, version:idx < 0 ? 0 : versions.length - idx,
      index:Array.prototype.indexOf.call(reader.children, block), anchor:Array.from(ref.toString().trim()).slice(0, 96).join(''), text};
    if (!clip.anchor) return;
    const rect = range.getBoundingClientRect();
    const bounds = reader.getBoundingClientRect();
    if (!rect.width || rect.bottom < bounds.top || rect.top > bounds.bottom) return;
    const bar = surface('libClipActions', t('选中文字', 'Selected text'));
    bar.onmousedown = event => event.preventDefault();
    bar.append(
      button('copy', t('复制', 'Copy'), el => copy(el, text)),
      button('cite', t('带出处复制', 'Copy with source'), el => copy(el, cited(clip))),
      button('add', t('加入摘录', 'Save clip'), el => add(el, clip)),
    );
    if (context.onTrace) bar.append(trace(clip));
    if (doc.has_final || doc.has_raw) {
      bar.append(button('distill', t('AI 提炼', 'Distill'), () => {
        dismiss();
        context.onDistill(text);
      }));
    }
    const center = rect.left + rect.width / 2;
    const inset = bounds.width >= bar.offsetWidth + 16 ? bounds : {left:0, right:innerWidth};
    const left = Math.max(inset.left + 8, Math.min(inset.right - bar.offsetWidth - 8, center - bar.offsetWidth / 2));
    const above = rect.top - bar.offsetHeight - 10;
    const below = above < bounds.top && rect.bottom + 10 + bar.offsetHeight < bounds.bottom;
    bar.style.left = left + 'px';
    bar.style.top = (below ? rect.bottom + 10 : Math.max(bounds.top, above)) + 'px';
    bar.style.setProperty('--clip-tip', Math.max(14, Math.min(center - left, bar.offsetWidth - 14)) + 'px');
    bar.classList.toggle('is-below', below);
  }

  async function jump(c) {
    if (c.id === FirstRead.id) return switchView('start',{sample:true});
    const body = reader;
    dismiss();
    const opened = await context.onOpen(c);
    if (body !== reader || !permitted()) return;
    const s = context.state;
    if (!opened || !s.readerReady || s.selectedId !== c.id || s.tab !== c.tab
      || s.translationView !== c.translationView || (c.versionId && s.distillVersionId !== c.versionId)) {
      toast(t('原文或对应版本不可用', 'Source or version unavailable'), 'error');
      return;
    }
    // The short anchor narrows candidates. Never highlight an edited passage
    // as an exact match just because its first few words stayed unchanged.
    const compact = value => value.replace(/\s/g, '');
    const quote = compact(c.text);
    const matches = block => {
      if (!block?.textContent.includes(c.anchor)) return false;
      let text = compact(block.textContent);
      const start = text.indexOf(compact(c.anchor));
      text = text.slice(start);
      while (text.length < quote.length && block.nextElementSibling) {
        block = block.nextElementSibling;
        text += compact(block.textContent);
      }
      return text.includes(quote);
    };
    let block = reader.children[c.index];
    if (!matches(block)) {
      const candidates = Array.from(reader.children).filter(el => !el.matches('#readerHeading, #distillMetaBar') && matches(el));
      if (candidates.length !== 1) {
        toast(t('未能定位摘录，已打开对应文稿', 'Opened the draft but could not locate the passage'));
        return;
      }
      block = candidates[0];
    }
    reader.focus({preventScroll:true});
    block.scrollIntoView({block:'center'});
    block.classList.add('lib-clip-target');
    setTimeout(() => block.classList.remove('lib-clip-target'), 1900);
    return true;
  }

  function editor(row, clip, render) {
    const draft = drafts.get(clip.clipId) || {topic:clip.topic, note:clip.note, revision:clip.revision};
    const form = element('div', '', 'lib-clip-edit');
    const topic = element('input');
    topic.autocomplete = 'off';
    topic.maxLength = 80;
    topic.placeholder = t('主题（可选）', 'Topic (optional)');
    topic.setAttribute('aria-label', t('主题', 'Topic'));
    topic.value = draft.topic;
    topic.setAttribute('list','libClipTopics');
    const note = element('textarea');
    note.autocomplete = 'off';
    note.rows = 3;
    note.maxLength = 10000;
    note.placeholder = t('写下你的批注', 'Write your note');
    note.setAttribute('aria-label', t('批注', 'Note'));
    note.value = draft.note;
    const remember = () => {
      draft.note = note.value;
      draft.topic = topic.value;
      drafts.set(clip.clipId, draft);
    };
    note.oninput = topic.oninput = remember;
    const controls = element('div', '', 'lib-clip-actions');
    const cancel = button('cancel', t('取消', 'Cancel'), () => {
      drafts.delete(clip.clipId);
      render(clip.clipId);
    });
    const save = button('save', t('保存', 'Save'), async el => {
      remember();
      note.readOnly = topic.readOnly = cancel.disabled = true;
      const result = await write(el, () => AppApi.updateLibraryClip(clip.clipId, clip.revision, draft.topic, draft.note));
      note.readOnly = topic.readOnly = cancel.disabled = false;
      if (!result) return;
      drafts.delete(clip.clipId);
      clips = clips.map(c => c.clipId === clip.clipId ? result.clip : c);
      if (row.isConnected) render(clip.clipId);
    });
    controls.append(cancel,save);
    if (draft.revision !== clip.revision) {
      form.append(element('p', t('这是尚未保存的批注，请与上方最新内容核对。', 'Unsaved draft. Compare it with the current note above.')));
    } else {
      row.querySelector('.lib-clip-note')?.remove();
      row.querySelector('[data-clip-action="topic"]')?.remove();
    }
    form.append(topic, note, controls);
    row.append(form);
    note.focus();
    form.scrollIntoView({block:'nearest'});
  }

  const batchSize = 60;
  let pageState = {query:'',topic:'',top:0};
  function rememberPage(host) {
    const input = host.querySelector('.lib-clip-filters input');
    if (!input || input.closest('.lib-clip-filters').hidden) return;
    pageState = {query:input.value,topic:host.querySelector('select').value,
      top:host.querySelector('.lib-clip-list').scrollTop,
      rendered:host.querySelectorAll('.lib-clip-list > section').length};
  }

  function open(anchor = trigger, page = null) {
    if (!page && !permitted()) return false;
    const title = t('摘录库', 'Clip library');
    const panel = page ? element('div','','lib-clip-surface clip-page') : surface('libClipsPanel', title);
    if (page) {
      panel.id = 'libClipsPanel';
      panel.dataset.i18nSkip = '';
      page.host.replaceChildren(panel);
      panel.addEventListener('keydown', event => {
        if (event.key === 'Escape' && !event.isComposing && !event.target.closest('.lib-clip-edit')) {
          document.querySelector('[data-page=clips]').focus();
        }
      });
    } else {
      opener = anchor instanceof HTMLElement ? anchor : trigger;
      opener.setAttribute('aria-expanded','true');
    }
    const head = element('header');
    const close = button('close', t('收起', 'Close'), () => dismiss(true));
    const count = element('span');
    if (page) head.append(count);
    else head.append(element('strong', title), count, close);
    const filters = element('div', '', 'lib-clip-filters');
    const query = element('input');
    query.type = 'search';
    query.autocomplete = 'off';
    query.placeholder = t('搜索摘录、出处和批注', 'Search clips, sources and notes');
    query.setAttribute('aria-label', query.placeholder);
    const topics = element('select');
    topics.setAttribute('aria-label', t('按主题筛选', 'Filter by topic'));
    const choices = element('datalist');
    choices.id = 'libClipTopics';
    filters.append(query, topics, choices);
    const list = element('div', '', 'lib-clip-list');
    list.tabIndex = 0;
    const foot = element('footer');
    const clear = button('clear', t('清除筛选', 'Clear filters'), () => {
      query.value = topics.value = '';
      render();
      query.focus();
    });
    let shown = [];
    let rendered = 0;
    const all = button('all', t('连出处一起复制', 'Copy all with sources'), el => copy(el, shown.map(cited).join('\n\n')));
    const compare = button('compare', t('选取对照…','Compare clips…'), () => {
      const filter = {query:query.value, topic:topics.value};
      dismiss();
      (page || context).onCompare(filter);
    });
    foot.append(clear, compare, all);
    function render(focusId = null, initial = false) {
      const selectedTopic = initial ? pageState.topic : topics.value;
      const names = [...new Set(clips.map(c => c.topic).filter(Boolean))].sort((a,b) => a.localeCompare(b));
      topics.replaceChildren(new Option(t('全部主题', 'All topics'), ''), ...names.map(name => new Option(name,name)));
      window.NativeSelect?.enhance(topics);
      choices.replaceChildren(...names.map(name => new Option(name,name)));
      topics.value = names.includes(selectedTopic) ? selectedTopic : '';
      const q = query.value.trim().toLowerCase();
      shown = clips.filter(c => (!topics.value || c.topic === topics.value)
        && (!q || [c.text,c.title,version(c),c.note,c.topic].some(s => s.toLowerCase().includes(q))));
      count.textContent = t('共 ' + shown.length + ' 条', shown.length === 1 ? '1 clip' : shown.length + ' clips');
      clear.hidden = !q && !topics.value;
      all.textContent = clear.hidden ? t('全部带出处复制', 'Copy all with sources') : t('复制筛选结果及出处', 'Copy results with sources');
      all.disabled = !shown.length;
      compare.disabled = !shown.length;
      filters.hidden = foot.hidden = !clips.length;
      const limit = initial ? pageState.rendered : focusId !== null ? rendered : batchSize;
      rendered = 0;
      list.replaceChildren();
      if (!shown.length) {
        list.append(element('p', clips.length
          ? t('没有匹配的摘录', 'No matching clips')
          : t('在文稿中选中文字，点「加入摘录」即可保存在本机。', 'Select text in a document and choose Save clip to keep it on this device.'), 'lib-clip-empty'));
        return;
      }
      appendRows(Math.max(batchSize,limit || 0), focusId);
    }

    function appendRows(size, focusId = null) {
      const end = Math.min(shown.length,rendered+size);
      for (;rendered < end;rendered++) {
        const clip = shown[rendered];
        const row = element('section');
        const available = clip.id === FirstRead.id || (page?.all || context.state.allDocsById).has(clip.id);
        const source = button('jump', t('《' + clip.title + '》', clip.title) + '  ' + version(clip), () => page ? page.onClip(clip) : jump(clip));
        source.title = t('返回原段', 'Go to passage');
        source.disabled = !available;
        const meta = element('div', '', 'lib-clip-source');
        meta.append(source);
        if (!available) meta.append(element('span', t('原文不可用', 'Source unavailable')));
        row.append(meta, element('p', clip.text));
        if (clip.topic) {
          const filter = button('topic', clip.topic, () => { topics.value = clip.topic; render(); });
          filter.title = t('只看此主题', 'Show this topic');
          row.append(filter);
        }
        if (clip.note) row.append(element('p', clip.note, 'lib-clip-note'));
        const controls = element('div', '', 'lib-clip-actions');
        const edit = button('edit', drafts.has(clip.clipId) ? t('继续批注', 'Resume note') : t('批注', 'Annotate'), () => {
          controls.remove();
          editor(row, clip, render);
        });
        const remove = button('remove', t('移除', 'Remove'), async el => {
          if (el.dataset.confirm !== 'yes') {
            el.dataset.confirm = 'yes';
            el.textContent = t('确认移除', 'Confirm');
            el.onblur = () => {
              delete el.dataset.confirm;
              el.textContent = t('移除','Remove');
            };
            return;
          }
          const result = await write(el, () => AppApi.removeLibraryClip(clip.clipId, clip.revision));
          if (!result) return;
          drafts.delete(clip.clipId);
          clips = clips.filter(c => c.clipId !== clip.clipId);
          sync();
          if (!panel.isConnected) return;
          if (!clips.length && !page) { dismiss(true); return; }
          const neighbor = shown.indexOf(clip);
          render(shown[neighbor+1]?.clipId ?? shown[neighbor-1]?.clipId ?? null);
          if (!list.contains(document.activeElement)) query.focus({preventScroll:true});
        });
        controls.append(edit,button('cite', t('带出处复制', 'Copy with source'), el => copy(el,cited(clip))));
        if (available && clip.translationView === 'off') {
          if (page) controls.append(button('trace',t('找原声','Find audio'),() => page.onTrace(clip)));
          else if (context.onTrace) controls.append(trace(clip));
        }
        controls.append(remove);
        row.append(controls);
        list.append(row);
        if (focusId === clip.clipId) edit.focus();
      }
      if (rendered < shown.length) {
        const more = button('more', t('显示更多','Show more'), () => {
          const first = rendered;
          more.remove();
          appendRows(batchSize);
          const next = list.children[first]?.querySelector('button:not(:disabled)');
          next?.focus({preventScroll:true});
          next?.scrollIntoView({block:'nearest'});
        });
        more.className = 'btn ghost';
        list.append(more);
      }
    }
    query.oninput = topics.onchange = () => { render(); list.scrollTop = 0; };
    filters.hidden = foot.hidden = true;
    list.append(element('p', t('正在读取摘录…', 'Loading clips…'), 'lib-clip-empty'));
    panel.append(head, filters, list, foot);
    if (!page) close.focus({preventScroll:true});
    else {
      if (page.reset) pageState = {query:'',topic:'',top:0};
      query.value = pageState.query;
    }
    load().then(ok => {
      if (page ? !panel.isConnected : popup !== panel) return;
      if (ok === false) {
        list.replaceChildren(element('p', t('暂时无法读取本地摘录库', 'Could not load your local clips')),
          button('retry', t('重试','Retry'), () => open(opener,page)));
        return;
      }
      render(null, Boolean(page));
      if (page) {
        list.scrollTop = pageState.top;
        if (!pageState.top && !filters.hidden) query.focus({preventScroll:true});
      }
    });
    return true;
  }

  function mount(options) {
    dismiss();
    listeners?.abort();
    listeners = new AbortController();
    const opts = {signal:listeners.signal};
    context = options;
    reader = document.getElementById('readerBody');
    trigger = document.getElementById('libClipsBtn');
    trigger.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 3h12v18l-6-4-6 4z"/></svg><span></span><b></b>';
    trigger.dataset.i18nSkip = '';
    trigger.setAttribute('aria-expanded', 'false');
    trigger.setAttribute('aria-live', 'polite');
    trigger.onclick = () => popup?.id === 'libClipsPanel' ? dismiss(true) : open();
    sync();
    void load();
    document.addEventListener('pointerdown', e => {
      if (!popup?.contains(e.target) && !trigger.contains(e.target)) dismiss();
    }, opts);
    reader.addEventListener('pointerup', e => { if (e.button === 0) selected(); }, opts);
    reader.addEventListener('keyup', e => { if (e.shiftKey) selected(); }, opts);
    reader.addEventListener('scroll', () => { if (popup?.id === 'libClipActions') dismiss(); }, opts);
    reader.addEventListener('contextmenu', () => dismiss(), opts);
    window.addEventListener('resize', () => { if (popup?.id === 'libClipActions') dismiss(); }, opts);
    document.addEventListener('selectionchange', () => {
      if (popup?.id === 'libClipActions' && getSelection().isCollapsed) dismiss();
    }, opts);
    document.addEventListener('focusin', e => {
      if (popup && !popup.contains(e.target) && e.target !== trigger && e.target !== reader && e.target !== opener) dismiss();
    }, opts);
    document.addEventListener('keydown', e => {
      if (!popup) return;
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        dismiss(true);
      } else if (e.key === 'Tab' && popup.id === 'libClipActions' && !popup.contains(e.target)) {
        e.preventDefault();
        popup.querySelector('button').focus({preventScroll:true});
      }
    }, {...opts, capture:true});
  }

  return {mount, sync, open, rememberPage, dismiss, jump, version, get count() { return clips.length; }};
})();

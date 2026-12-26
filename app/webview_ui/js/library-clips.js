// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
// Keep quotes in memory for this window only. Never save private text in reader preferences.
'use strict';
window.LibraryClips = (() => {
  const clips = [];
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
    const target = popup.id === 'libClipsPanel' && trigger.clientWidth ? trigger : reader;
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
    trigger.title = t('本次摘录', 'Session clips');
    trigger.setAttribute('aria-label', trigger.title + ' ' + clips.length);
    if (!enabled || !context.state.readerReady) dismiss();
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

  function add(clip) {
    const existing = clips.some(c => c.id === clip.id && c.tab === clip.tab && c.versionId === clip.versionId
      && c.translationView === clip.translationView && c.text === clip.text && c.index === clip.index);
    dismiss();
    if (existing) { open(); return; }
    clips.push(clip);
    getSelection().removeAllRanges();
    sync();
    trigger.focus({preventScroll:true});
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
      index:Array.prototype.indexOf.call(reader.children, block), anchor:ref.toString().trim().slice(0, 96), text};
    const rect = range.getBoundingClientRect();
    const bounds = reader.getBoundingClientRect();
    if (!rect.width || rect.bottom < bounds.top || rect.top > bounds.bottom) return;
    const bar = surface('libClipActions', t('选中文字', 'Selected text'));
    bar.onmousedown = event => event.preventDefault();
    bar.append(
      button('copy', t('复制', 'Copy'), el => copy(el, text)),
      button('cite', t('带出处复制', 'Copy with source'), el => copy(el, cited(clip))),
      button('add', t('加入摘录', 'Save clip'), () => add(clip)),
    );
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
    const matches = block => block && c.anchor && block.textContent.includes(c.anchor);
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
  }

  function open() {
    if (!permitted() || !clips.length) return false;
    const title = t('本次摘录', 'Session clips');
    const panel = surface('libClipsPanel', title);
    trigger.setAttribute('aria-expanded', 'true');
    const head = element('header');
    const close = button('close', t('收起', 'Close'), () => dismiss(true));
    head.append(element('strong', title), close);
    const list = element('div', '', 'lib-clip-list');
    const foot = element('footer');
    const count = element('span');
    function render() {
      count.textContent = t('共 ' + clips.length + ' 条', clips.length === 1 ? '1 clip' : clips.length + ' clips');
      list.replaceChildren();
      clips.forEach((clip, i) => {
        const row = element('section');
        const source = button('jump', t('《' + clip.title + '》', clip.title) + '  ' + version(clip), () => jump(clip));
        source.title = t('返回原段', 'Go to passage');
        const remove = button('remove', t('移除', 'Remove'), () => {
          clips.splice(i, 1);
          sync();
          if (!clips.length) { dismiss(true); return; }
          render();
          list.children[Math.min(i, clips.length - 1)].querySelector('[data-clip-action="remove"]').focus();
        });
        const controls = element('div');
        controls.append(source, remove);
        row.append(element('p', clip.text), controls);
        list.append(row);
      });
    }
    render();
    foot.append(count, button('all', t('连出处一起复制', 'Copy all with sources'), el => copy(el, clips.map(cited).join('\n\n'))));
    panel.append(head, list, foot);
    const rect = trigger.getBoundingClientRect();
    panel.style.top = Math.max(8, Math.min(rect.bottom + 8, innerHeight - panel.offsetHeight - 8)) + 'px';
    panel.style.right = Math.max(8, Math.min(innerWidth - rect.right, innerWidth - panel.offsetWidth - 8)) + 'px';
    close.focus({preventScroll:true});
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
    document.addEventListener('pointerdown', e => {
      if (!popup?.contains(e.target) && !trigger.contains(e.target)) dismiss();
    }, opts);
    reader.addEventListener('pointerup', e => { if (e.button === 0) selected(); }, opts);
    reader.addEventListener('keyup', e => { if (e.shiftKey) selected(); }, opts);
    reader.addEventListener('scroll', () => dismiss(), opts);
    reader.addEventListener('contextmenu', () => dismiss(), opts);
    window.addEventListener('resize', () => dismiss(), opts);
    document.addEventListener('selectionchange', () => {
      if (popup?.id === 'libClipActions' && getSelection().isCollapsed) dismiss();
    }, opts);
    document.addEventListener('focusin', e => {
      if (popup && !popup.contains(e.target) && e.target !== trigger && e.target !== reader) dismiss();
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

  return {mount, sync, open, dismiss, get count() { return clips.length; }};
})();

// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
'use strict';

// A review is a local queue, not a new verification result. Only explicit edits
// write a document, using the same revision check as the regular editor.
window.LibraryReview = (() => {
  let session = null;
  const t = text => I18n.t(text);
  const progressKey = 'foilpage.reviewState.v1';
  function savedProgress() {
    try {
      const saved = JSON.parse(localStorage.getItem(progressKey));
      if (Array.isArray(saved?.documents)) return saved;
    } catch (_) { /* The current review also works without storage. */ }
    return {documents:[]};
  }
  const node = (tag, className, value) => {
    const el = document.createElement(tag);
    el.className = className;
    if (value != null) el.textContent = value;
    return el;
  };
  function content(tag, className, value) {
    const el = node(tag, className, value);
    el.setAttribute('data-i18n-skip', '');
    return el;
  }
  function close(onLeave) {
    if (!session) return true;
    return session.close(onLeave);
  }

  function open({docs, onExit, onBatch, getReplacement}) {
    if (session || !docs.length) return;
    const host = document.getElementById('page-library');
    const panel = node('div', 'lib-review');
    panel.innerHTML = `
      <section class="review-rail">
        <div class="review-heading">
          <strong><span>本轮待核对</span> <span id="libReviewCount"></span></strong>
          <button type="button" class="btn ghost" id="libReviewBatch">AI 重整</button>
        </div>
        <div id="libReviewList" aria-label="待核对文稿" role="group"></div>
      </section>
      <section class="review-main">
        <div class="review-heading">
          <button class="btn ghost" id="libReviewShowList" type="button">待核对文稿</button>
          <strong id="libReviewPosition"></strong>
          <div class="review-actions">
            <button class="btn ghost" id="libReviewSkip" type="button">暂跳过</button>
            <button class="btn ghost" id="libReviewKeep" type="button">保留原文</button>
            <button class="btn primary" id="libReviewApply" type="button" hidden></button>
          </div>
        </div>
        <div id="libReviewResume" hidden>
          <span></span><button class="btn ghost" type="button" id="libReviewRestart"></button>
        </div>
        <div id="libReviewBody" tabindex="-1"></div>
        <div id="libReviewFeedback" role="status" hidden></div>
      </section>`;
    const commands = node('div', 'review-window-actions');
    commands.innerHTML = `
      <button class="btn ghost" type="button" id="libReviewUndo" title="撤销上一步" hidden>撤销</button>
      <button class="btn ghost" type="button" id="libReviewExit">返回阅读</button>`;
    document.getElementById('windowChrome').before(commands);
    host.append(panel);
    host.classList.add('is-reviewing');
    syncWindowDragRegion();

    const byId = name => document.getElementById('libReview' + name);
    const list = byId('List'), body = byId('Body'), feedback = byId('Feedback');
    const skip = byId('Skip'), keep = byId('Keep'), apply = byId('Apply'), undo = byId('Undo');
    const railToggle = byId('ShowList');
    const resume = byId('Resume'), restart = byId('Restart');
    const english = I18n.language === 'en';
    resume.firstElementChild.textContent = english ? 'Resumed your review' : '已接上次进度';
    restart.textContent = english ? 'Review from the start' : '从头核对';
    const saved = savedProgress();
    const records = new Map(saved.documents.map(item => [item?.id, item]));
    const entries = docs.map(doc => {
      const record = records.get(doc.task_id);
      if (typeof record?.revision === 'string' && record.revision && Number.isInteger(record.signature)
          && Array.isArray(record.done) && record.done.every(Number.isInteger) && Number.isInteger(record.next)) {
        return {doc, revision:record.revision, signature:record.signature, done:new Set(record.done), next:record.next};
      }
      return {doc, done:new Set(), next:0};
    });
    let queue = entries.slice();
    let resumed = entries.some(entry => entry.revision);
    const changedIds = new Set();
    const events = new AbortController();
    const current = session = {close: requestClose};
    let active = null, loaded = null, previous = null, editor = null, original = '';
    let serial = 0, writing = false, noticeTimer;

    function saveProgress() {
      // Only indices and version identifiers belong here. Quotes, drafts and
      // undo history stay in the open review.
      const documents = entries.filter(e => e.revision && (e.done.size || e.next)).map(e => ({
        id:e.doc.task_id, revision:e.revision, signature:e.signature, done:[...e.done], next:e.next,
      }));
      try {
        if (queue.length && documents.length) localStorage.setItem(progressKey,
          JSON.stringify({selectedId:active?.doc.task_id, documents}));
        else localStorage.removeItem(progressKey);
      } catch (_) { /* Keep the in-memory queue when local storage is unavailable. */ }
    }
    function restartReview() {
      previous = null;
      resumed = false;
      for (const entry of entries) { entry.done.clear(); entry.next = 0; }
      queue = entries.slice();
      saveProgress();
      read(queue[0]);
    }
    function release() {
      saveProgress();
      window.TranscriptReplay?.detach();
      clearTimeout(noticeTimer);
      events.abort();
      panel.remove();
      commands.remove();
      host.classList.remove('is-reviewing');
      session = null;
      onExit({changedIds});
    }
    function guard(action) {
      if (writing) return false;
      if (!editor || editor.value === original) return true;
      ConfirmDiscard.run({onDiscard() { if (session === current) action(); }});
      return false;
    }
    function requestClose(onLeave) {
      if (!guard(() => { release(); onLeave?.(); })) return false;
      release();
      return true;
    }
    function report(text, error = false) {
      clearTimeout(noticeTimer);
      feedback.classList.toggle('is-error', error);
      feedback.textContent = text;
      feedback.hidden = !text;
      if (text && !error) noticeTimer = setTimeout(() => { feedback.hidden = true; }, 2400);
    }
    function controls() {
      const editing = Boolean(editor);
      const last = queue.length < 2 && (loaded?.remaining.length || 0) < 2;
      undo.hidden = !previous || editing || Boolean(previous.edit && !previous.edit.revision);
      undo.disabled = writing;
      skip.hidden = editing || !active || last;
      keep.hidden = !loaded;
      keep.textContent = t(editing ? '取消' : '保留原文');
      apply.hidden = !loaded?.editable;
      apply.textContent = t(writing ? '正在保存' : editing ? '保存并继续' :
        loaded?.replacement ? '采纳建议' : '手动修改');
      apply.disabled = writing || (editing && (!editor.value.trim() || editor.value === original));
      keep.disabled = skip.disabled = byId('Batch').disabled = byId('Exit').disabled = writing;
      if (editor) editor.readOnly = writing;
      list.inert = writing;
      railToggle.disabled = writing;
      resume.hidden = editing || (active && (!resumed || !loaded));
      resume.firstElementChild.hidden = !active;
      restart.disabled = writing;
    }
    function renderQueue() {
      byId('Count').textContent = String(queue.length);
      const frag = document.createDocumentFragment();
      let selected;
      for (const entry of queue) {
        const {doc} = entry;
        const button = node('button', 'review-doc');
        button.type = 'button';
        button.append(content('span', 'review-doc-title', doc.title || doc.task_id));
        button.append(node('span', 'review-flag', t(doc.agent_fidelity_fallback ? '保真降级'
          : doc.asr_low_confidence ? '低置信度' : '核验存疑')));
        if (entry === active) {
          button.setAttribute('aria-current', 'true');
          selected = button;
        }
        button.onclick = () => {
          if (active === entry) { showRail(false); body.focus(); }
          else if (guard(() => read(entry))) read(entry);
        };
        frag.append(button);
      }
      list.replaceChildren(frag);
      selected?.scrollIntoView({block:'nearest'});
    }
    function showRail(show) {
      panel.classList.toggle('show-queue', show);
      railToggle.setAttribute('aria-expanded', String(show));
      if (show) (list.querySelector('[aria-current]') || byId('Batch')).focus();
    }
    function heading() {
      const title = content('h2', 'review-title', active.doc.title || active.doc.task_id);
      body.replaceChildren(title);
      body.scrollTop = 0;
    }
    function issueDetails(data, tab) {
      const items = Array.isArray(data.verify_issues) && data.verify_issues.length ? data.verify_issues : [{}];
      const signature = LibraryModel.textSignature(JSON.stringify([tab, data.verify_checked_at,
        data.verify_verdict, data.verify_summary, items]));
      const revision = data.truncated ? null : data.revision;
      if (active.revision !== revision || active.signature !== signature ||
          active.next < 0 || active.next > items.length || [...active.done].some(i => i < 0 || i >= items.length)) {
        active.done.clear();
        active.next = 0;
        if (previous?.entry === active) previous = null;
        if (resumed) resumed = entries.some(e => e.done.size || e.next);
      }
      active.signature = signature;
      active.revision = revision;
      const remaining = items.map((item, index) => ({item, index})).filter(x => !active.done.has(x.index));
      if (!remaining.length) return null;
      const target = remaining.find(x => x.index >= active.next) || remaining[0];
      const quote = target.item.quote?.trim();
      // An excerpt in the appended doubt list is evidence, never a replacement target.
      const notes = tab === 'final' ? data.text.search(/^#{1,6}\s*存疑\s*$/m) : -1;
      const draft = notes < 0 ? data.text : data.text.slice(0, notes);
      const offset = quote ? draft.indexOf(quote) : -1;
      const matched = offset >= 0 && offset === draft.lastIndexOf(quote);
      const editable = tab === 'final' && !data.truncated && Boolean(data.revision);
      const suggestion = matched && editable ? getReplacement(target.item) : '';
      // The original flag can outlive a manual edit. Never expand a previously
      // accepted suggestion such as "五点半" into "五点半半" on the next pass.
      const alreadyApplied = suggestion && suggestion.includes(quote) && draft.includes(suggestion);
      const replacement = suggestion && quote !== suggestion && !alreadyApplied ? suggestion : '';
      return {data, tab, items, remaining, target, quote, draft, offset, matched, editable, replacement};
    }
    async function read(entry, notice = '') {
      const request = ++serial;
      window.TranscriptReplay?.detach();
      active = entry;
      loaded = editor = null;
      showRail(false);
      renderQueue();
      report(notice);
      controls();
      const position = byId('Position');
      position.textContent = t('核对原文');
      position.dataset.count = '';
      if (!active) {
        body.replaceChildren(node('h2', 'review-title', t('本轮已核对完')),
          node('p', 'review-hint', english ? 'Original verification flags are unchanged.' : '原核验标记已保留。'));
        saveProgress();
        byId('Exit').focus({preventScroll:true});
        return;
      }
      heading();
      body.append(node('p', 'review-hint', t('正在读取文本')));
      body.focus({preventScroll:true});
      const {doc} = entry;
      const tab = doc.has_final === false && doc.has_raw ? 'raw' : 'final';
      let data;
      try {
        data = await AppApi.reader(doc.task_id, tab, true);
      } catch (error) {
        data = {error:error.message};
      }
      if (session !== current || request !== serial) return;
      if (!data?.ok || typeof data.text !== 'string' || (data.task_id && data.task_id !== doc.task_id)
          || (data.tab && data.tab !== tab)) {
        heading();
        const retry = node('button', 'btn ghost', t('重新读取'));
        retry.type = 'button';
        retry.onclick = () => read(entry);
        body.append(node('p', 'review-hint', data?.error || t('未能读取文稿')), retry);
        return;
      }
      loaded = issueDetails(data, tab);
      if (!loaded) { advance(); return; }
      const {items, target} = loaded;
      if (items.length > 1) {
        position.dataset.count = (target.index + 1) + ' / ' + items.length;
        position.textContent += '  ' + position.dataset.count;
      }
      window.TranscriptReplay?.attach({taskId:doc.task_id, root:body, title:doc.title, info:data.replay});
      renderPassage();
    }
    function transcript(doc, quote, replacement) {
      const details = node('details', 'review-original');
      const summary = node('summary', '', t('原始转写'));
      details.append(summary);
      details.ontoggle = async () => {
        if (!details.open || details.childElementCount !== 1) return;
        const passage = content('p', 'review-passage', t('正在读取文本'));
        details.append(passage);
        try {
          const raw = await AppApi.reader(doc.task_id, 'raw', true);
          if (!details.isConnected) return;
          if (!raw?.ok || raw.task_id && raw.task_id !== doc.task_id || raw.tab !== 'raw') {
            passage.textContent = raw?.error || t('未能读取文稿');
            return;
          }
          const match = [replacement, quote].find(text => text && raw.text.indexOf(text) >= 0 &&
            raw.text.indexOf(text) === raw.text.lastIndexOf(text));
          if (match) {
            const start = raw.text.indexOf(match);
            passage.replaceChildren(raw.text.slice(0, start), node('mark', '', match), raw.text.slice(start + match.length));
            const hit = passage.querySelector('mark');
            if (details.open) hit.scrollIntoView({block:'nearest'});
          } else passage.textContent = raw.text;
          if (raw.truncated) details.append(node('p', 'review-hint', t('仅显示部分文稿，暂不可编辑。')));
        } catch (error) {
          passage.textContent = error.message || t('未能读取文稿');
        }
      };
      return details;
    }
    function renderPassage() {
      const {data, tab, target, quote, draft, offset, matched, replacement, editable} = loaded;
      const {item} = target;
      heading();
      const label = node('div', 'review-label', t(tab === 'final' ? '整理稿' : '原始转写'));
      const stamp = item.timestamp && window.TranscriptReplay?.timecode(item.timestamp, active.doc.task_id);
      if (stamp) {
        stamp.className = 'review-play';
        label.append(stamp);
      }
      body.append(label);
      if (matched) {
        const passage = content('p', 'review-passage', '');
        const end = offset + quote.length;
        const startAt = Math.max(0, offset - 120);
        const endAt = end + 120;
        passage.append((startAt ? '…' : '') + draft.slice(startAt, offset),
          node('mark', '', quote), draft.slice(end, endAt) + (endAt < draft.length ? '…' : ''));
        body.append(passage);
      } else if (quote) {
        body.append(node('div', 'review-hint', t('未找到唯一对应的原句，请手动核对。')),
          node('div', 'review-label', t('核验摘句')), content('p', 'review-passage', quote));
      }
      const note = item.issue || data.verify_summary || active.doc.verify_summary;
      if (note) body.append(content('p', 'review-note', note));
      if (replacement || item.suggestion) {
        body.append(node('div', 'review-label', t('核验建议')),
          content('p', 'review-suggestion', replacement || item.suggestion));
      }
      if (tab === 'final' && active.doc.has_raw) body.append(transcript(active.doc, quote, replacement));
      if (!editable) body.append(node('p', 'review-hint', t(data.truncated
        ? '仅显示部分文稿，暂不可编辑。' : '仅供核对，当前文稿不可编辑。')));
      if (!matched) {
        if (!quote && !note) body.append(node('p', 'review-hint', t('缺少可定位的原句，请核对全文。')));
        body.append(content('p', 'review-passage', data.text));
      }
      controls();
    }

    function advance() {
      const index = queue.indexOf(active);
      queue.splice(index, 1);
      read(queue[index] || queue[0]);
    }
    function finish(edit = null) {
      const {remaining, target} = loaded;
      previous = {entry:active, rank:queue.indexOf(active), target, edit};
      active.done.add(target.index);
      if (edit) active.revision = edit.revision;
      active.next = target.index + 1;
      if (remaining.length > 1) read(active);
      else advance();
      saveProgress();
      report(t(edit ? '修改已保存' : '已保留原文'));
    }
    function startEditing() {
      const {data, offset, quote} = loaded;
      const field = editor = node('textarea', 'review-editor');
      field.setAttribute('aria-label', t('手动修改'));
      field.value = data.text;
      original = field.value;
      field.oninput = controls;
      body.replaceChildren(field);
      controls();
      field.focus();
      if (offset >= 0) {
        const start = data.text.slice(0, offset).replace(/\r\n?/g, '\n').length;
        field.setSelectionRange(start, start + quote.length);
      }
    }
    async function write(id, text, revision, reverting) {
      writing = true;
      controls();
      report('');
      let result;
      try {
        result = await AppApi.updateReaderText(id, 'final', text, revision);
      } catch (error) {
        result = {error:error.message};
      } finally {
        writing = false;
      }
      if (session !== current) return;
      if (!result?.ok) {
        controls();
        const conflict = result?.code === 'revision_conflict';
        const message = reverting ? '文稿已更新，未撤销之前的修改。' : '文稿已更新，请重新读取后再核对。';
        report(conflict ? t(message) : result?.error || t(reverting ? '未能撤销修改' : '修改尚未写入，可以重试'), true);
        if (conflict && reverting) { previous = null; controls(); }
        if (conflict && !reverting) {
          const retry = node('button', 'btn ghost', t('重新读取'));
          retry.type = 'button';
          retry.onclick = () => { if (guard(() => read(active))) read(active); };
          feedback.append(retry);
        }
        return;
      }
      changedIds.add(id);
      return result;
    }
    async function accept() {
      if (writing || !loaded?.editable) return;
      const {data, offset, quote, replacement} = loaded;
      if (!editor && !replacement) { startEditing(); return; }
      const text = editor ? editor.value :
        data.text.slice(0, offset) + replacement + data.text.slice(offset + quote.length);
      if (!text.trim() || text === data.text) return;
      const result = await write(active.doc.task_id, text, data.revision, false);
      if (result) finish({text:data.text, revision:result.revision});
    }
    async function revert() {
      if (!previous || writing || editor) return;
      const {entry, rank, target, edit} = previous;
      if (edit) {
        if (!edit.revision) return;
        const result = await write(entry.doc.task_id, edit.text, edit.revision, true);
        if (!result) return;
        entry.revision = result.revision;
      }
      previous = null;
      entry.done.delete(target.index);
      entry.next = target.index;
      if (!queue.includes(entry)) queue.splice(rank, 0, entry);
      read(entry, t('已撤销上一步'));
      saveProgress();
    }
    function cancelEdit() {
      editor = null;
      report('');
      renderPassage();
      apply.focus();
    }
    skip.onclick = () => {
      const next = loaded?.remaining.find(i => i.index > loaded.target.index);
      active.next = next?.index ?? 0;
      read(next ? active : queue[(queue.indexOf(active) + 1) % queue.length]);
      saveProgress();
    };
    keep.onclick = () => {
      if (editor) { if (guard(cancelEdit)) cancelEdit(); }
      else finish();
    };
    apply.onclick = accept;
    undo.onclick = revert;
    restart.onclick = restartReview;
    railToggle.onclick = () => showRail(true);
    byId('Exit').onclick = () => requestClose();
    byId('Batch').onclick = () => { if (requestClose(onBatch)) onBatch(); };
    document.addEventListener('keydown', event => {
      if (event.defaultPrevented || event.isComposing || document.querySelector('#modalRoot > *')) return;
      if (event.key === 'Escape') {
        event.preventDefault();
        if (writing) return;
        if (panel.classList.contains('show-queue')) { showRail(false); railToggle.focus(); }
        else if (editor) { if (guard(cancelEdit)) cancelEdit(); }
        else requestClose();
      } else if (!editor && previous && (event.ctrlKey || event.metaKey) && !event.shiftKey &&
          event.key.toLowerCase() === 'z' && (panel.contains(event.target) || commands.contains(event.target))) {
        event.preventDefault();
        revert();
      }
    }, {signal:events.signal});
    const last = resumed && queue.find(e => e.doc.task_id === saved.selectedId);
    read(last || queue[0]);
  }
  return {open, close, get active() { return Boolean(session); }};
})();

// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
/* 文本库页：文档列表、文本操作和 Markdown 阅读器 */
'use strict';

window.Library = (() => {
  const LibraryModel = window.LibraryModel;
  const {textSignature, documentView} = LibraryModel;
  let docsRequest = 0, readerRequest = 0, tagRequest = 0, pageObserver = null;
  const pendingSaves = new Set(), deleting = new Set(), archiving = new Set();
  let menuEvents = null, activeMenu = null;
  const catalogViewKey = 'foilpage.libCatalogView.v1';
  const wrapKey = 'foilpage.readerTitleWrap.v1';
  const wrapModes = {balance: '均衡换行', wrap: '自然换行', nowrap: '单行省略'};
  let titleWrap = 'balance';
  try {
    const saved = localStorage.getItem(wrapKey);
    if (Object.hasOwn(wrapModes, saved)) titleWrap = saved;
  } catch (_) { /* Session only. */ }
  const docRows = new Map();
  let currentRow = null;
  const readingStorageKey = 'foilpage.readerState.v1';
  let reading = {selectedId: null, documents: {}};
  try {
    const saved = JSON.parse(localStorage.getItem(readingStorageKey));
    if (saved && typeof saved.documents === 'object' && saved.documents && !Array.isArray(saved.documents)) reading = saved;
  } catch (_) { /* Reading remains available when browser storage is unavailable. */ }
  let renderedReading = null, saveReadingTimer = null, savedContext = null, targetIds = null, targetTab = '';
  let readingFrame = 0;
  let readerObserver = null;
  let tagIndexRequest = 0;
  let searchTimer = null, searchCache = null;
  const search = window.DocumentSearch;
  const readingSignatures = new WeakMap();
  let state = {
    tagFilter: "",
    query: "",
    sortOrder: "",
    activeDoc: null,
    listError: false,
    listLoading: false,
    selectedId: typeof reading.selectedId === 'string' ? reading.selectedId : null,
    tab: "final",
    docs: [],
    allDocs: [],
    allDocsById: new Map(),
    readerText: "",
    readerRevision: null,
    readerTruncated: false,
    readerFullOverLimit: false,
    editing: false,
    readerReady: false,
    comparing: false,
    // TASK-8.24 翻译视图：off=原文；replace=原文页内替换；segments=逐段对照；
    // page=整页译文。数据懒取自 get_reader(tab=translation)。
    translationView: "off",
    translationData: null,
    translationNotice: "",
    distillMeta: null,
    distillVersionId: "",
    readerVersionParam: "",
    verifyMeta: null,
    verifyOpen: false,
    catalogView: (() => {
      try { return localStorage.getItem(catalogViewKey) === 'topic' ? 'topic' : 'date'; }
      catch (_) { return 'date'; }
    })(),
    selectMode: false,
    selectLayout: (() => {
      try { return localStorage.getItem('foilpage.libSelectLayout.v1') === 'cards' ? 'cards' : 'rows'; }
      catch (_) { return 'rows'; }
    })(),
    selectPreviewOpen: false,
    selectQuickFilter: 'all',
    selectedIds: new Set(),
    selectAnchorId: null,
    selectRangeBaseline: null,
    selectRangeAnchor: null,
    batchBusy: false,
    batchDeleteScope: 'texts',
    batchTagIndex: [],
    batchPopover: null,
    batchShowAllPartialTags: false,
    batchAgentReceipt: null,
  };
  let batchAgentTimer = null, batchAgentChecking = false, batchAgentStarting = false, batchAgentFailures = 0;
  let lastBatchDockKey = '';
  let tagMutationQueue = [], tagMutationProcessing = false;
  let tagQueueStatus = '', tagQueueStatusTimer = null, tagIndexDebounceTimer = null;
  let dragSelectState = null, dragSelectAbort = null, suppressCheckClickId = null;
  let batchPopoverOutsideAbort = null;
  let listResizeObserver = null;
  const SELECT_QUICK_FILTERS = [
    { key: 'all', label: '全部' },
    { key: 'selected', label: '已选' },
    { key: 'doubt', label: '存疑' },
    { key: 'unread', label: '未读' },
    { key: 'untagged', label: '无标签' },
    { key: 'with_source', label: '含视频' },
  ];
  const BATCH_EDITING_LEVELS = [
    { value: '', label: '沿用当前设置' },
    { value: 'auto', label: '智能（按内容自选）' },
    { value: 'light', label: '轻整理（保真）' },
    { value: 'balanced', label: '适度整理（平衡）' },
    { value: 'structured', label: '结构整理（成篇）' },
    { value: 'rewrite', label: '精炼改写（自由）' },
  ];
  const VERIFY_CATEGORY_LABELS = {
    hallucination: '疑似幻听',
    homophone: '同音错词',
    omission: '疑似漏段',
    fabrication: '疑似编造',
    language: '语种异常',
    garbled: '文本乱码',
  };
  const VERIFY_SEVERITY_LABELS = { high: '高', medium: '中', low: '低' };
  const distillPrefsKey = 'foilpage.distillPrefs.v1';
  const DISTILL_STYLE_LABELS = {
    knowledge: '知识干货',
    consulting: '专业咨询',
    emotional_copy: '情绪叙事',
  };
  const DISTILL_QUICK_CHIPS = ['适合口播', '保留数字案例', '结构分点', '通俗直白'];

  function loadDistillPrefs() {
    try {
      const saved = JSON.parse(localStorage.getItem(distillPrefsKey) || '{}');
      return saved && typeof saved === 'object' ? saved : {};
    } catch (_) { return {}; }
  }
  function saveDistillPrefs(prefs) {
    try { localStorage.setItem(distillPrefsKey, JSON.stringify(prefs)); } catch (_) {}
  }
  function readableCharCount(text) {
    return String(text || '').replace(/^\s*# [^\n]+\n*/m, '').replace(/[#*_`>\[\]\(\)\-\s]+/g, '').length;
  }
  function distillProfileLabel(profile, settings = AppState.settings || {}) {
    if (!profile || profile === 'auto') return '';
    if (DISTILL_STYLE_LABELS[profile]) return DISTILL_STYLE_LABELS[profile];
    if (profile.startsWith('custom:')) {
      const id = profile.slice(7);
      const found = (Array.isArray(settings.agent_custom_profiles) ? settings.agent_custom_profiles : [])
        .find(p => p && String(p.id) === id);
      return found?.name ? String(found.name) : '自定义风格';
    }
    return '';
  }
  function shortTimestamp(raw) {
    const m = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}:\d{2})/.exec(String(raw || ''));
    return m ? `${m[2]}/${m[3]} ${m[4]}` : '';
  }
  const translationActivity = new Map(), translationWatches = new Map();
  const distillActivity = new Map(), distillWatches = new Map();
  const verifyActivity = new Map(), verifyWatches = new Map();
  const verifyStarting = new Set();
  function clearActivityPollTimers(dropWatches = false) {
    for (const map of [translationWatches, distillWatches, verifyWatches]) {
      for (const watch of map.values()) {
        if (watch?.timer) { clearTimeout(watch.timer); watch.timer = null; }
      }
      if (dropWatches) map.clear();
    }
  }
  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) {
        clearActivityPollTimers(false);
        clearTimeout(batchAgentTimer); batchAgentTimer = null;
        return;
      }
      if (AppState.currentView !== 'library') return;
      for (const map of [translationWatches, distillWatches, verifyWatches]) {
        for (const watch of [...map.values()]) {
          if (!watch?.timer && !watch?.inFlight && typeof watch?.poll === 'function') watch.poll();
        }
      }
      if (state.batchAgentReceipt?.running && !batchAgentTimer) pollLibraryBatchAgent();
    });
  }
  let translationViewTask = "";
  let translationViewRequest = 0;

  function writeReadingState() {
    clearTimeout(saveReadingTimer);
    try { localStorage.setItem(readingStorageKey, JSON.stringify(reading)); } catch (_) { /* Session navigation still works. */ }
  }

  function blockSignature(block) {
    if (!readingSignatures.has(block)) readingSignatures.set(block, textSignature(block.textContent));
    return readingSignatures.get(block);
  }

  function saveReadingPosition() {
    const body = document.getElementById('readerBody');
    if (!body?.clientHeight || AppState.currentView !== 'library' || !renderedReading || state.editing || state.comparing
        || body.clientWidth !== renderedReading.width) return;
    const {blocks, start} = readingBlocks(body);
    const top = body.getBoundingClientRect().top;
    let low = start, high = blocks.length;
    while (low < high) {
      const middle = (low + high) >>> 1;
      if (blocks[middle].getBoundingClientRect().bottom <= top + 1) low = middle + 1;
      else high = middle;
    }
    const index = Math.min(low, blocks.length - 1) - start;
    const block = index >= 0 ? blocks[index + start] : null;
    const record = reading.documents[renderedReading.id] || {};
    const positions = record.positions || {};
    if (block) {
      const bounds = block.getBoundingClientRect();
      positions[renderedReading.tab + '/' + renderedReading.translationView] = {
        index, signature: blockSignature(block),
        offset: (top - bounds.top) / Math.max(1, bounds.height),
        ratio: body.scrollTop / Math.max(1, body.scrollHeight - body.clientHeight),
      };
    }
    reading.documents[renderedReading.id] = {...record, tab: renderedReading.tab, translationView: renderedReading.translationView, positions};
    reading.selectedId = renderedReading.id;
    reading.open = true;
    clearTimeout(saveReadingTimer); saveReadingTimer = setTimeout(writeReadingState, 200);
  }

  function restoreReadingPosition(taskId) {
    const body = document.getElementById('readerBody');
    renderedReading = {id: taskId, tab: state.tab, translationView: state.translationView, width: body.clientWidth};
    const position = reading.documents[taskId]?.positions?.[state.tab + '/' + state.translationView];
    body.scrollTop = 0;
    if (position && position.ratio !== 0) {
      const {blocks, start} = readingBlocks(body);
      let block = blocks[position.index + start];
      if (!block || blockSignature(block) !== position.signature) {
        block = Array.prototype.find.call(blocks, (node, index) => index >= start && blockSignature(node) === position.signature);
      }
      body.scrollTop = block
        ? block.getBoundingClientRect().top - body.getBoundingClientRect().top + position.offset * block.getBoundingClientRect().height
        : (Number(position.ratio) || 0) * (body.scrollHeight - body.clientHeight);
    }
    saveReadingPosition();
  }

  function readingBlocks(body) {
    const first = body.firstElementChild?.nextElementSibling;
    return first?.classList.contains('translation-segments')
      ? {blocks: first.children, start: 0}
      : {blocks: body.children, start: 1};
  }

  function chooseDocument(doc, preferredTab = '') {
    targetIds = null;
    state.selectedId = doc.task_id;
    state.activeDoc = doc;
    const saved = reading.documents[doc.task_id];
    ({tab: state.tab, translationView: state.translationView} = documentView(doc, saved));
    if (preferredTab === 'distill' && doc.has_distill) {
      state.tab = 'distill'; state.translationView = 'off';
    } else if (preferredTab === 'translation' && doc.has_translation) {
      state.translationView = 'page';
    } else if (preferredTab === 'raw' && doc.has_raw) {
      state.tab = 'raw'; state.translationView = 'off';
    } else if (preferredTab === 'timeline' && doc.has_replay_timeline && !doc.has_raw) {
      state.tab = 'timeline'; state.translationView = 'off';
    } else if (preferredTab === 'final' && doc.has_final) {
      state.tab = 'final'; state.translationView = 'off';
    }
    translationViewTask = doc.task_id;
  }

  window.addEventListener('pagehide', () => { saveReadingPosition(); writeReadingState(); });

  const ICONS = {
    copy: `<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>`,
    close: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m18 6-12 12M6 6l12 12"/></svg>`,
    subtitles: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6M8 14h8M8 18h5"/></svg>`,
    folder: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/></svg>`,
    spark: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3l1.9 5.3L19 10.2l-5.1 1.9L12 17.4l-1.9-5.3L5 10.2l5.1-1.9Z"/><path d="M19 16l.8 2.2L22 19l-2.2.8L19 22l-.8-2.2L16 19l2.2-.8Z"/></svg>`,
    verify: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3 5 6v6c0 4.6 3 8.1 7 9 4-0.9 7-4.4 7-9V6l-7-3Z"/><path d="m9 12 2 2 4-4"/></svg>`,
    tag: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20.59 13.41 13.42 20.58a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.82Z"/><circle cx="7" cy="7" r="1.2"/></svg>`,
    rows: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M4 12h16M4 17h16"/></svg>`,
    cards: `<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="7.5" height="7" rx="1.5"/><rect x="13.5" y="4" width="7.5" height="7" rx="1.5"/><rect x="3" y="13.5" width="7.5" height="7" rx="1.5"/><rect x="13.5" y="13.5" width="7.5" height="7" rx="1.5"/></svg>`,
    eye: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M2.5 12s3.5-6.5 9.5-6.5S21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12Z"/><circle cx="12" cy="12" r="2.6"/></svg>`,
  };

  function hasDraft() {
    const editor = document.querySelector('#readerBody .reader-editor');
    return state.editing && !!editor && editor.value !== state.readerText;
  }

  function discardBefore(next) {
    if (!hasDraft()) { next(); return; }
    ConfirmDiscard.run({onDiscard: () => { state.editing = false; state.readerReady = false; ++readerRequest; next(); }});
  }

  function canLeave(onLeave) {
    if (LibraryReview.active && !LibraryReview.close(onLeave)) return false;
    ReaderFacts.close();
    LibraryClips.dismiss();
    window.ReaderSources?.close();
    if (document.querySelector('#page-library.focus-reading')) setFocusReading(false);
    if (hasDraft()) {
      ConfirmDiscard.run({onDiscard: () => { state.editing = false; ++readerRequest; closeContextMenu(); onLeave?.(); }});
      return false;
    }
    saveReadingPosition(); writeReadingState();
    ++docsRequest; ++readerRequest; closeContextMenu();
    return true;
  }

  function listSortOrder() {
    return state.sortOrder || (AppState.settings?.task_sort_order === 'oldest' ? 'oldest' : 'newest');
  }

  function sortedDocs(docs, order = listSortOrder()) {
    return LibraryModel.sortedDocs(docs, order);
  }

  function applyTagFilter(docs, filter = state.tagFilter) {
    return LibraryModel.applyTagFilter(docs, filter);
  }

  async function loadTagIndex() {
    const select = document.getElementById('libTagFilter');
    if (!select) return;
    const request = ++tagIndexRequest;
    let tags;
    let indexItems = [];
    try {
      const items = await AppApi.tagIndex();
      if (Array.isArray(items)) {
        indexItems = items.filter(item => item && item.tag).map(item => ({tag: String(item.tag), count: Number(item.count) || 0}));
        tags = indexItems.map(item => item.tag);
      }
    } catch (_) { /* The current results still supply available tags. */ }
    if (request !== tagIndexRequest || !select.isConnected) return;
    if (tags) {
      select.dataset.tagIndexLoaded = 'true';
      state.batchTagIndex = indexItems;
    }
    fillTagFilter(tags);
    if (state.selectMode) renderBatchDock();
  }

  function fillTagFilter(tags = state.docs.flatMap(doc => doc.tags || [])) {
    const select = document.getElementById('libTagFilter');
    if (!select) return;
    const options = new Set(tags);
    if (state.tagFilter) options.add(state.tagFilter);
    select.replaceChildren(new Option('全部标签', ''));
    for (const tag of options) if (tag) select.add(new Option(tag, tag));
    select.value = state.tagFilter;
  }

  function catalogDays() {
    const today = new Date(), yesterday = new Date(today);
    yesterday.setDate(today.getDate() - 1);
    const key = date => [date.getFullYear(), String(date.getMonth() + 1).padStart(2, '0'), String(date.getDate()).padStart(2, '0')].join('-');
    return {today: key(today), yesterday: key(yesterday)};
  }

  function catalogDate(doc, days) {
    const timestamp = String(doc.updated_at || '');
    const match = /^(\d{4}-\d{2}-\d{2})(?:[ T](\d{2}:\d{2}))?/.exec(timestamp);
    if (!match) return {key:'', day:I18n.t('日期未知'), time:'', full:'', compact:''};
    const [, key, time = ''] = match;
    const date = (key.slice(0, 4) === days.today.slice(0, 4) ? key.slice(5) : key).replaceAll('-', '/');
    const day = key === days.today ? I18n.t('今天') : key === days.yesterday ? I18n.t('昨天') : date;
    return {key, day, time, full: [date, time].filter(Boolean).join(' '), compact: key === days.today && time ? time : day};
  }

  function topicTags(tags, limit) {
    const query = state.query.toLowerCase();
    const priority = state.tagFilter || (query && tags.find(tag => tag.toLowerCase().includes(query)));
    if (!priority || !tags.includes(priority)) return tags.slice(0, limit);
    return [priority, ...tags.filter(tag => tag !== priority)].slice(0, limit);
  }

  function renderCatalogInfo(host, doc, interactive) {
    host.replaceChildren();
    const line = document.createElement('div');
    line.className = 'catalog-stamp';
    const count = document.createElement('span');
    const n = doc.open_count || 0;
    count.innerHTML = tallyIcon(n ? (n - 1) % 5 + 1 : 0);
    count.append(I18n.t(n ? `已点开 ${n} 次` : '尚未点开'));
    line.append(count);
    const {full} = catalogDate(doc, catalogDays());
    if (full) {
      const time = document.createElement('time');
      time.dateTime = doc.updated_at.replace(' ', 'T');
      time.title = doc.updated_at;
      time.textContent = I18n.t('更新于') + ' ' + full;
      line.append(time);
    }
    host.append(line);
    if (!doc.tags?.length) return;
    const tags = document.createElement('div');
    tags.className = 'catalog-tags';
    tags.setAttribute('data-i18n-skip', '');
    for (const tag of doc.tags) {
      const item = document.createElement(interactive ? 'button' : 'span');
      item.textContent = tag;
      if (interactive) {
        item.type = 'button';
        item.dataset.tag = tag;
        item.setAttribute('aria-pressed', String(state.tagFilter === tag));
        item.title = I18n.t('按标签筛选') + ' ' + tag;
      }
      tags.append(item);
    }
    host.append(tags);
  }

  function syncCatalogInfo() {
    const host = document.getElementById('libDocInfo');
    if (!host) return;
    const doc = !state.selectMode && state.catalogView === 'date' && state.docs.find(d => d.task_id === state.selectedId);
    host.hidden = !doc;
    if (!doc) { host.replaceChildren(); return; }
    const focused = host.contains(document.activeElement) && document.activeElement.dataset.tag;
    renderCatalogInfo(host, doc, true);
    if (focused) Array.from(host.querySelectorAll('button')).find(btn => btn.dataset.tag === focused)?.focus({preventScroll:true});
  }

  function renderDocMetadata(row, doc, stamp = catalogDate(doc, catalogDays())) {
    const grouped = !state.selectMode && state.catalogView === 'date';
    const date = row.querySelector('.doc-date');
    const duplicate = row.classList.contains('same-title');
    date.hidden = !stamp.key || (grouped && (!duplicate || !stamp.time));
    if (stamp.key) {
      date.dateTime = doc.updated_at.replace(' ', 'T');
      date.textContent = state.selectMode ? stamp.full : grouped ? stamp.time : duplicate ? stamp.full : stamp.compact;
      date.title = doc.updated_at;
    }
    const tally = row.querySelector('.doc-tally');
    if (!state.selectMode) renderTally(tally, doc.open_count);
    const verifyBadge = row.querySelector('.doc-verify-flag');
    const sourceFlag = row.querySelector('.doc-source-flag');
    const verdict = doc.verify_status === 'done' ? doc.verify_verdict : '';
    const count = doc.verify_status === 'done' ? Number(doc.verify_issue_count) || 0 : 0;
    const numbered = !state.selectMode && count > 0;
    const warning = verdict === 'fail' ? '建议复核'
      : verdict === 'warning' ? (count > 0 ? `存疑 ${count} 处` : '核验存疑')
      : doc.asr_low_confidence ? '低置信度' : doc.agent_fidelity_fallback ? '保真降级' : '';
    verifyBadge.hidden = !numbered && !warning;
    verifyBadge.className = 'doc-verify-flag ' + (verdict === 'fail' ? 'is-fail' : 'is-warn');
    if (numbered) {
      tally.before(verifyBadge);
      verifyBadge.textContent = String(count);
      verifyBadge.title = I18n.t(verdict === 'fail' ? `核验异常（${count} 处）` : `核验存疑（${count} 处）`);
      verifyBadge.setAttribute('role', 'img');
      verifyBadge.setAttribute('aria-label', verifyBadge.title);
    } else {
      // Do not invent a count for a legacy or unquantified warning.
      if (verifyBadge.parentElement !== sourceFlag.parentElement) {
        sourceFlag.before(verifyBadge);
        verifyBadge.removeAttribute('title');
        verifyBadge.removeAttribute('role');
        verifyBadge.removeAttribute('aria-label');
      }
      verifyBadge.textContent = warning ? I18n.t(warning) : '';
    }
    sourceFlag.hidden = !state.selectMode || !hasSource(doc);
    const tags = doc.tags || [];
    if (!state.selectMode) row.querySelector('.doc-open').setAttribute('aria-description', grouped ? [stamp.full, ...tags].filter(Boolean).join('、') : stamp.full);
    const tagGroup = row.querySelector('.doc-tags');
    tagGroup.querySelectorAll('.doc-tag, .doc-tag-more').forEach(node => node.remove());
    tagGroup.hidden = grouped || tags.length === 0;
    if (!tagGroup.hidden) {
      const allTags = I18n.t('标签：') + tags.join('、');
      tagGroup.title = allTags;
      tagGroup.querySelector('.doc-tag-label').textContent = allTags;
      if (state.selectMode) {
        const summary = document.createElement('span');
        summary.className = 'doc-tag doc-tag-summary';
        summary.textContent = I18n.t(`${tags.length} 标签`);
        summary.setAttribute('aria-hidden', 'true');
        tagGroup.appendChild(summary);
      } else {
        for (const tag of topicTags(tags, verifyBadge.hidden ? 2 : 1)) {
          const chip = document.createElement('span');
          chip.className = 'doc-tag';
          chip.textContent = tag;
          chip.setAttribute('aria-hidden', 'true');
          tagGroup.appendChild(chip);
        }
      }
    }
    const status = row.querySelector('.doc-status');
    status.hidden = doc.has_final || !doc.has_raw;
    const meta = row.querySelector('.doc-meta');
    meta.hidden = tagGroup.hidden && status.hidden && sourceFlag.hidden && date.hidden &&
      (verifyBadge.hidden || numbered);
  }

  function renderListStatus() {
    const host = document.getElementById('libResults');
    if (!host) return;
    const bar = document.getElementById('libResultsBar');
    const retry = document.getElementById('libRetry');
    const filtering = Boolean(state.tagFilter || state.query);
    const excluded = filtering && currentDoc() && !state.docs.some(doc => doc.task_id === state.selectedId);
    const status = state.listLoading ? '正在查找文稿' : state.listError
      ? (state.docs.length ? '读取失败，显示上次结果' : '读取文本列表失败')
      : state.query ? '匹配 ' + state.docs.length + ' 篇文稿'
      : excluded ? '当前文稿不在筛选结果中' : '';
    if (bar) bar.hidden = !status && !state.listError;
    host.classList.toggle('is-message', Boolean(status));
    if (host.dataset.statusText !== status) {
      host.dataset.statusText = status;
      host.textContent = status;
    }
    if (retry) {
      if (!state.listError && document.activeElement === retry) document.getElementById('libFilterToggle')?.focus();
      retry.hidden = !state.listError;
      retry.disabled = state.listLoading;
    }
    const alertBar = document.getElementById('libAlertBar');
    const reorgBtn = document.getElementById('libReorgAlertsBtn');
    if (alertBar && reorgBtn) {
      const alertDocs = state.allDocs.filter(d => d.status === 'done' && hasDocDoubt(d));
      alertBar.hidden = alertDocs.length === 0;
      reorgBtn.disabled = alertDocs.length === 0;
      reorgBtn.querySelector('b').textContent = String(alertDocs.length);
      reorgBtn.title = I18n.t('核对存疑文稿');
    }
  }

  let docRowTemplate = null;
  function createDocRowNode() {
    if (!docRowTemplate) {
      docRowTemplate = document.createElement('template');
      docRowTemplate.innerHTML = '<div class="doc" role="listitem"><button class="doc-open" type="button"><span class="doc-caption"><span class="doc-title" data-i18n-skip></span><span class="doc-tally" role="img" hidden></span></span><span class="doc-meta"><span class="doc-status">仅原始转写</span><span class="doc-verify-flag" hidden></span><span class="doc-source-flag" hidden>含视频</span><span class="doc-tags" data-i18n-skip><span class="doc-tag-label"></span></span><time class="doc-date"></time></span></button></div>';
    }
    return docRowTemplate.content.firstElementChild.cloneNode(true);
  }

  // Soft breaks survive resizing without measuring each row or changing copied text.
  const titleWords = new Intl.Segmenter('zh-CN', {granularity:'word'});
  function setTitleText(title, text) {
    if (text.length < 8 || !/[\p{Script=Han}.-]/u.test(text)) {
      title.textContent = text;
      return;
    }
    const parts = document.createDocumentFragment();
    // Prefer punctuation when the clauses fit typical catalog rows. Avoid
    // leaving a short introductory label on a line of its own.
    const clauses = text.split(/(?<=[：，！？；、])/u);
    if (clauses.length > 1 && clauses[0].length < 6 && clauses[0].length + clauses[1].length <= 14) {
      clauses.splice(0, 2, clauses[0] + clauses[1]);
    }
    const group = clauses.length > 1 && clauses.every(part => part.length >= 4 && part.length <= 14);
    for (const phrase of group ? clauses : [text]) {
      const line = group ? document.createElement('span') : parts;
      if (group) {
        line.className = 'title-phrase';
        parts.append(line);
      }
      // A hyphen in a model name and a punctuation mark inside book
      // brackets are not preferred break positions.
      // Include trailing punctuation in the unit: inline boxes otherwise
      // allow a break immediately before a comma in Chromium.
      const chunks = phrase.split(/((?:《[^《》\n]{1,12}》|[A-Za-z0-9]+(?:[-.][A-Za-z0-9]+)+)[，。！？、：；…）”」》,.!?:;的]*)/u);
      for (const [index, chunk] of chunks.entries()) {
        if (!chunk) continue;
        if (index % 2) {
          const unit = document.createElement('span');
          unit.className = 'title-unit';
          unit.textContent = chunk;
          line.append(unit);
          continue;
        }
        let previous = '';
        for (const {segment, isWordLike} of titleWords.segment(chunk)) {
          if (previous && isWordLike && !/^[的了地得着过]$/u.test(segment) && !/^[在与和及或把从向为]$/u.test(previous)) {
            line.append(document.createElement('wbr'));
          }
          line.append(segment);
          previous = isWordLike ? segment : '';
        }
      }
    }
    title.replaceChildren(parts);
  }

  function setListTitle(title, doc) {
    const text = doc.title || '';
    title.title = doc.tags?.length ? text + '\n' + I18n.t('标签：') + doc.tags.join('、') : text;
    setTitleText(title, text);
  }

  let listRenderSeq = 0;
  let listRenderFrame = 0;

  function cancelPendingDocListRender() {
    listRenderSeq += 1;
    if (listRenderFrame) {
      cancelAnimationFrame(listRenderFrame);
      listRenderFrame = 0;
    }
  }

  function renderDocList() {
    const list = document.getElementById("docList");
    if (!list) return;
    cancelPendingDocListRender();
    const renderSeq = listRenderSeq;
    if (activeMenu && list.contains(activeMenu._returnFocus)) closeContextMenu(true);
    const focused = document.activeElement, oldRow = focused?.closest?.('.doc');
    const focusedId = oldRow?.dataset.docId;
    const focusControl = focused?.classList.contains('doc-check-input') ? '.doc-check-input' : '.doc-open';
    const scroll = list.scrollTop;
    docRows.clear();
    currentRow = null;
    list.innerHTML = "";
    const days = catalogDays();
    list.dataset.today = days.today;
    list.classList.toggle('long-list', state.docs.length >= 60);
    list.dataset.view = state.selectMode ? 'batch' : state.catalogView;
    syncCatalogInfo();
    renderListStatus();
    reconcileLibrarySelection();
    renderSelectionBar();
    if (!state.docs.length) {
      const quickActive = state.selectMode && state.selectQuickFilter !== 'all';
      const filtering = Boolean(state.tagFilter || state.query || quickActive);
      const isSelectedEmpty = state.selectMode && state.selectQuickFilter === 'selected';
      const title = state.listError ? '读取文本失败'
        : isSelectedEmpty ? '暂无已选文稿'
        : filtering ? '没有找到文本'
        : '还没有文稿';
      const emptyBtn = state.listError ? `<button class="btn" type="button" id="retryEmptyLibrary">${I18n.t('重新加载')}</button>`
        : isSelectedEmpty ? '<button class="btn" type="button" id="clearQuickFilter">查看全部</button>'
        : state.query ? `<button class="btn primary" type="button" id="clearEmptyQuery">${I18n.t('清空搜索词')}</button>`
        : filtering ? '<button class="btn" type="button" id="clearEmptyFilter">清除筛选</button>'
        : '<button class="btn" type="button" id="importEmptyLibrary">导入媒体</button>';
      list.innerHTML = `<div class="empty"><span class="empty-symbol" aria-hidden="true">${AppIcons('library')}</span><div class="big">${I18n.t(title)}</div>${emptyBtn}</div>`;
      list.querySelector('#retryEmptyLibrary')?.addEventListener('click', () => { loadTagIndex(); loadDocs(); });
      list.querySelector('#clearQuickFilter')?.addEventListener('click', () => setSelectQuickFilter('all'));
      list.querySelector('#clearEmptyQuery')?.addEventListener('click', () => document.getElementById('libSearchClear').click());
      list.querySelector('#clearEmptyFilter')?.addEventListener('click', clearFilters);
      list.querySelector('#importEmptyLibrary')?.addEventListener('click', () => switchView('import'));
      if (focusedId) document.getElementById('libFilterToggle')?.focus({preventScroll:true});
      if (state.selectMode) renderBatchDock();
      return;
    }
    const docsSnapshot = state.docs;
    const searchHits = state.query ? activeSearchHits() : null;
    // A duplicate title on the same day needs its time even when dates are grouped.
    const seen = new Set(), duplicates = new Set();
    const identity = doc => String(doc.updated_at || '').slice(0, 10) + doc.title;
    for (const doc of docsSnapshot) {
      const key = identity(doc);
      if (seen.has(key)) duplicates.add(key);
      seen.add(key);
    }
    let previousDay;
    const appendChunk = (start, end) => {
      const frag = document.createDocumentFragment();
      for (let idx = start; idx < end; idx++) {
        const doc = docsSnapshot[idx];
        const stamp = catalogDate(doc, days);
        if (list.dataset.view === 'date' && stamp.key !== previousDay) {
          const day = document.createElement('div');
          day.className = 'doc-day';
          day.setAttribute('aria-hidden', 'true');
          day.textContent = stamp.day;
          day.title = stamp.key;
          frag.append(day);
          previousDay = stamp.key;
        }
        const el = createDocRowNode();
        if (duplicates.has(identity(doc))) el.classList.add('same-title');
        const selected = doc.task_id === state.selectedId;
        const checked = state.selectMode && state.selectedIds.has(doc.task_id);
        if (selected) currentRow = el;
        if (selected && !state.selectMode) el.classList.add("selected");
        if (selected && state.selectMode && state.selectPreviewOpen) el.classList.add("is-previewing");
        if (checked) el.classList.add("is-checked");
        el.dataset.docId = doc.task_id;
        el.querySelector('.doc-open').setAttribute('aria-current', String(selected));
        setListTitle(el.querySelector('.doc-title'), doc);
        renderDocMetadata(el, doc, stamp);
        if (searchHits) search.preview(el, searchHits.get(doc.task_id));
        docRows.set(doc.task_id, el);
        bindDocRow(el, doc);
        frag.appendChild(el);
      }
      list.appendChild(frag);
    };

    const CHUNK_THRESHOLD = 120;
    const CHUNK_SIZE = 80;
    if (docsSnapshot.length <= CHUNK_THRESHOLD) {
      appendChunk(0, docsSnapshot.length);
      list.scrollTop = scroll;
      if (focusedId) {
        const row = docRows.get(focusedId) || list.querySelector('.doc');
        row?.querySelector(focusControl)?.focus({preventScroll:true});
      }
      if (state.selectMode) renderBatchDock();
      return;
    }

    // Large libraries (>120 docs): mount the first viewport chunk synchronously,
    // then progressively append remaining chunks per animation frame so the UI stays <16ms responsive.
    const firstEnd = Math.min(docsSnapshot.length, CHUNK_SIZE);
    appendChunk(0, firstEnd);
    list.scrollTop = scroll;
    let focusRestored = false;
    const tryRestoreFocus = () => {
      if (!focusedId || focusRestored) return;
      const row = docRows.get(focusedId);
      if (row) {
        row.querySelector(focusControl)?.focus({preventScroll:true});
        focusRestored = true;
      }
    };
    tryRestoreFocus();
    if (state.selectMode) renderBatchDock();
    let cursor = firstEnd;
    const pump = () => {
      listRenderFrame = 0;
      if (renderSeq !== listRenderSeq || !list.isConnected) return;
      const nextEnd = Math.min(docsSnapshot.length, cursor + CHUNK_SIZE);
      appendChunk(cursor, nextEnd);
      cursor = nextEnd;
      tryRestoreFocus();
      if (cursor < docsSnapshot.length) {
        listRenderFrame = requestAnimationFrame(pump);
      } else {
        if (scroll > 0 && list.scrollTop < scroll) list.scrollTop = scroll;
        if (focusedId && !focusRestored) {
          list.querySelector('.doc')?.querySelector(focusControl)?.focus({preventScroll:true});
          focusRestored = true;
        }
      }
    };
    listRenderFrame = requestAnimationFrame(pump);
  }

  function clearFilters() {
    targetIds = null;
    state.tagFilter = '';
    state.selectQuickFilter = 'all';
    resetQuery();
    const tags = document.getElementById('libTagFilter');
    if (tags) {
      tags.value = '';
      (tags.clientWidth ? tags : document.getElementById('libFilterToggle')).focus({preventScroll:true});
    }
    reloadList();
  }

  function reloadList() {
    return loadDocs(false, true);
  }

  function activeSearchHits(query = state.query) {
    return query && searchCache?.query === query ? searchCache.hits : null;
  }

  function resetQuery() {
    clearTimeout(searchTimer); searchTimer = null;
    state.query = '';
    searchCache = null;
    search.clear();
    document.getElementById('libSearch').value = '';
    document.getElementById('libSearchClear').hidden = true;
  }

  function bindSearch() {
    const field = document.getElementById('libSearch');
    const clear = document.getElementById('libSearchClear');
    field.value = state.query;
    clear.hidden = !field.value;
    const submit = () => {
      clearTimeout(searchTimer); searchTimer = null;
      return reloadList();
    };
    const changed = () => {
      clear.hidden = !field.value;
      const query = field.value.trim();
      if (query === state.query) return;
      ++docsRequest; targetIds = null;
      state.query = query; searchCache = null; search.clear();
      clearTimeout(searchTimer);
      if (query) {
        state.listLoading = true;
        renderListStatus();
        searchTimer = setTimeout(submit, 240);
      } else submit();
    };
    field.oninput = event => { if (!event.isComposing) changed(); };
    field.oncompositionend = changed;
    clear.onclick = () => { resetQuery(); field.focus(); submit(); };
    field.onkeydown = async event => {
      if (window.isImeEnter?.(event)) return;
      if (event.key === 'Escape' && field.value) {
        event.preventDefault(); event.stopPropagation(); clear.click();
      } else if (event.key === 'Enter' && field.value.trim() && !state.selectMode) {
        event.preventDefault();
        const query = field.value.trim();
        if (searchTimer || state.listLoading || state.listError) await submit();
        if (document.activeElement === field && query === state.query && !state.listLoading && !state.listError) {
          document.querySelector('#docList .doc-open')?.click();
        }
      }
    };
  }

  function syncFilters() {
    const btn = document.getElementById('libFilterToggle');
    const filtered = state.tagFilter || listSortOrder() === 'oldest';
    btn.classList.toggle('has-filter', !!filtered);
    btn.title = [!state.selectMode && I18n.t(state.catalogView === 'date' ? '按日期' : '按主题'), state.tagFilter, I18n.t(listSortOrder() === 'oldest' ? '最早更新' : '最近更新')].filter(Boolean).join(' / ');
    btn.querySelector('span').textContent = I18n.t(filtered ? '已筛选' : '筛选');
    btn.hidden = state.selectMode;
    const view = document.getElementById('libCatalogView');
    view.hidden = state.selectMode || btn.getAttribute('aria-expanded') !== 'true';
    for (const choice of view.children) choice.setAttribute('aria-pressed', String(choice.dataset.view === state.catalogView));
    document.getElementById('libFacets').hidden = !state.selectMode && btn.getAttribute('aria-expanded') !== 'true';
  }

  function bindListControls() {
    bindSearch();
    const tags = document.getElementById('libTagFilter');
    const sort = document.getElementById('libSort');
    const retry = document.createElement('button');
    retry.id = 'libRetry'; retry.type = 'button'; retry.className = 'btn ghost small lib-retry';
    retry.textContent = '重新读取'; retry.hidden = true;
    document.getElementById('libResults').after(retry);
    retry.onclick = () => { loadTagIndex(); loadDocs(); };
    sort.value = listSortOrder();
    const filter = document.getElementById('libFilterToggle');
    filter.onclick = () => {
      filter.setAttribute('aria-expanded', String(filter.getAttribute('aria-expanded') !== 'true'));
      syncFilters();
    };
    syncFilters();
    document.getElementById('libCatalogView').onclick = event => {
      const choice = event.target.closest('button[data-view]');
      if (!choice || choice.dataset.view === state.catalogView) return;
      state.catalogView = choice.dataset.view;
      try { localStorage.setItem(catalogViewKey, state.catalogView); } catch (_) { /* Session only. */ }
      syncFilters();
      renderDocList();
      const list = document.getElementById('docList');
      list.querySelector('.doc.selected')?.scrollIntoView({block:'nearest'});
    };
    document.getElementById('libDocInfo').onclick = event => {
      const tag = event.target.closest('button[data-tag]')?.dataset.tag;
      if (!tag) return;
      const next = tag === state.tagFilter ? '' : tag;
      if (next && !Array.from(tags.options).some(option => option.value === next)) tags.add(new Option(next, next));
      tags.value = next;
      tags.onchange();
    };
    tags.onchange = () => { targetIds = null; state.tagFilter = tags.value; reloadList(); };
    sort.onchange = () => {
      state.sortOrder = sort.value;
      syncFilters();
      state.docs = sortedDocs(state.docs);
      renderDocList();
    };
    document.getElementById('libResetFilters').onclick = clearFilters;
    document.getElementById('libSelAll').onclick = () => toggleSelectAllVisibleDocs();
    document.getElementById('libSelInvert').onclick = () => invertVisibleDocs();
    document.getElementById('libSelClear').onclick = () => clearLibrarySelection();
    document.getElementById('libSelPreviewToggle').onclick = () => setSelectPreviewOpen(!state.selectPreviewOpen);
    document.getElementById('libSelectLayoutToggle').onclick = event => {
      const btn = event.target.closest('[data-select-layout]');
      if (!btn) return;
      setSelectLayout(btn.dataset.selectLayout);
    };
    document.getElementById('libSelHiddenPill').onclick = () => setSelectQuickFilter('selected');
    const quickFiltersHost = document.getElementById('libQuickFilters');
    quickFiltersHost.onclick = event => {
      const btn = event.target.closest('[data-quick-filter]');
      if (!btn || btn.disabled) return;
      setSelectQuickFilter(btn.dataset.quickFilter || 'all');
    };
    window.bindRovingKeys?.(quickFiltersHost, '[role="tab"]', btn => {
      setSelectQuickFilter(btn.dataset.quickFilter || 'all');
    });
    document.getElementById('page-library').onkeydown = handleLibrarySelectionKeydown;
  }

  function renderTagEditor() {
    const host = document.getElementById("readerTags");
    if (!host) return;
    const doc = currentDoc();
    if (!doc || doc.status !== "done") {
      host.innerHTML = "";
      return;
    }
    const oldId = host.dataset.docId;
    const wasOpen = oldId === doc.task_id && host.querySelector('details')?.open;
    const oldInput = host.querySelector('#tagInput');
    const inputValue = oldId === doc.task_id ? oldInput?.value || '' : '';
    const wasFocused = oldId === doc.task_id && host.contains(document.activeElement);
    host.dataset.docId = doc.task_id;
    const tags = [...(doc.tags || [])];
    host.innerHTML = `
      <details class="tag-details"><summary>
        <span class="reader-tag-preview" data-i18n-skip${tags.length ? '' : ' hidden'}></span>
        <span class="reader-tag-edit-label">${I18n.t(tags.length ? '编辑标签' : '添加标签')}</span>
      </summary><div class="tag-row">
        <div class="tag-pills"></div>
        <input id="tagInput" class="tag-input" aria-label="添加标签" placeholder="添加标签，回车确认" spellcheck="false">
        <div class="reader-tag-status" role="status"></div>
      </div></details>`;
    const preview = host.querySelector('.reader-tag-preview');
    tags.forEach(tag => {
      const pill = document.createElement('span');
      pill.className = 'reader-tag-pill';
      pill.textContent = pill.title = tag;
      preview.append(pill);
    });
    const pills = host.querySelector(".tag-pills");
    const input = host.querySelector("#tagInput");
    const renderPills = () => {
      pills.innerHTML = "";
      tags.forEach((t) => {
        const p = document.createElement("span");
        p.className = "tag tag-editable";
        const txt = document.createElement("span");
        txt.setAttribute('data-i18n-skip', '');
        txt.textContent = t;
        const x = document.createElement("button");
        x.type = "button";
        x.className = "tag-x";
        x.setAttribute("aria-label", "移除标签 " + t);
        x.textContent = "×";
        x.onclick = () => saveTags(tags.filter((v) => v !== t));
        p.appendChild(txt);
        p.appendChild(x);
        pills.appendChild(p);
      });
    };
    const saveTags = async next => {
      const serial = ++tagRequest, typed = input.value;
      input.disabled = true;
      pills.querySelectorAll('button').forEach(button => button.disabled = true);
      try {
        const result = await AppApi.setTags(doc.task_id, next);
        if (!result?.ok) throw new Error(result?.error || '保存标签失败');
        doc.tags = result.tags || next;
        const cached = state.allDocsById.get(doc.task_id);
        if (cached && cached !== doc) cached.tags = [...doc.tags];
        if (input.value === typed) input.value = '';
        loadTagIndex();
        if (serial === tagRequest && state.selectedId === doc.task_id && AppState.currentView === 'library') {
          patchDocRowsInDom([doc.task_id]);
          renderTagEditor();
          if (state.selectMode) renderBatchDock(true);
          await loadDocs(true);
          if (state.selectedId === doc.task_id && document.activeElement === document.body) document.getElementById('tagInput')?.focus({preventScroll:true});
        }
      } catch (failure) {
        const message = failure.message || '保存标签失败';
        const status = input.closest('.tag-row')?.querySelector('.reader-tag-status');
        if (status?.isConnected) status.textContent = I18n.t(message);
        toast(message, 'error');
      }
      finally {
        if (input.isConnected) {
          input.disabled = false;
          pills.querySelectorAll('button').forEach(button => button.disabled = false);
          input.focus({preventScroll:true});
        }
      }
    };
    input.onkeydown = e => {
      if (window.isImeEnter?.(e) || e.key !== 'Enter' || input.disabled) return;
      e.preventDefault();
      const next = input.value.split(/[,，]/).map(value => value.trim()).filter(Boolean);
      if (next.length) saveTags([...new Set([...tags,...next])]);
    };
    renderPills();
    host.querySelector('details').open = !!wasOpen;
    input.value = inputValue;
    if (wasFocused) (oldInput === document.activeElement || wasOpen ? input : host.querySelector('summary')).focus({preventScroll:true});
  }

  function setFocusReading(on) {
    const page = document.getElementById('page-library');
    if (on && (!state.readerReady || state.selectMode || state.editing || LibraryReview.active)) return;
    saveReadingPosition();
    page.classList.toggle('focus-reading', on);
    document.getElementById('readerExitFocus').hidden = !on;
    document.getElementById('readerBody').focus({preventScroll:true});
  }

  async function readSource({id, tab, versionId, translationView}, hit, matchIndex = 0) {
    const doc = state.allDocsById.get(id);
    if (!doc || state.editing || state.selectMode || LibraryReview.active) return false;
    saveReadingPosition();
    chooseDocument(doc, tab);
    if (translationView && translationView !== 'off' && doc.has_translation) state.translationView = translationView;
    renderDocs(); renderListStatus();
    document.querySelector('#page-library .lib').classList.add('reading');
    const locate = hit ? () => search.locate(document.getElementById('readerBody'), state.readerText, hit, matchIndex,
      next => readSource({id,tab:hit.matches[next].tab,versionId:hit.matches[next].version_id},hit,next)) : undefined;
    await loadReader(id, true, {versionId, full:tab !== 'timeline', locate});
    return state.readerReady && state.selectedId === id && AppState.currentView === 'library';
  }

  async function traceClip(clip) {
    ReaderFacts.close();
    if ((!state.readerReady || state.selectedId !== clip.id || state.translationView !== 'off')
        && !await readSource({id:clip.id,tab:clip.tab,versionId:clip.versionId})) return;
    return ReaderSources.show({taskId:clip.id, title:clip.title, text:clip.text, root:document.getElementById('readerBody')});
  }

  async function readCompared(item, listen) {
    const {id,clip,match,index,hit,tab,versionId,quote} = item;
    const doc = state.allDocsById.get(id);
    const available = doc && ({final:doc.has_final, raw:doc.has_raw, timeline:doc.has_replay_timeline && !doc.has_raw,
      distill:doc.has_distill})[tab];
    const changed = () => toast(I18n.language === 'en' ? 'Source changed. Search again.' : '来源有变化，请重新搜索。','error');
    const back = document.getElementById('readerReturnCompare');
    if (!available || (clip && clip.translationView !== 'off' && !doc.has_translation)) {
      changed(); back.hidden = false; return;
    }
    const opened = clip ? await LibraryClips.jump(clip) : await readSource({id,tab,versionId});
    if (!back.isConnected || AppState.currentView !== 'library' || state.selectedId !== id) return;
    back.hidden = false;
    if (!opened) { if (!clip) changed(); return; }
    if (state.tab !== tab || (versionId && state.distillVersionId !== versionId)) return changed();
    const root = document.getElementById('readerBody');
    let phrase = quote;
    if (!clip) {
      const current = PassageContext.preview(state.readerText,match);
      if (!current || current.before + current.focus + current.after !== quote) return changed();
      phrase = PassageContext.sentence(quote,current.before.length);
      if (tab === 'final' || tab === 'distill') phrase = LibraryModel.stripMarkdown(phrase);
      if (match) search.locate(root,state.readerText,hit,index,
        next => readSource({id,tab:hit.matches[next].tab,versionId:hit.matches[next].version_id},hit,next));
      else root.scrollTop = 0;
    }
    if (listen) return ReaderSources.show({root,taskId:id,title:doc.title || id,text:phrase});
    root.focus({preventScroll:true});
  }

  function setupReadingTools() {
    const body = document.getElementById('readerBody');
    const back = document.getElementById('readerReturnCompare');
    back.textContent = I18n.language === 'en' ? 'Back to comparison' : '返回对照';
    back.onclick = () => workspace('explore',null,{resume:true});
    const facts = document.getElementById('readerFactsBtn');
    facts.textContent = I18n.language === 'en' ? 'Check facts' : '核对事实';
    facts.title = I18n.language === 'en' ? 'Highlight figures, dates and names to check against the recording'
      : '标出数字、金额、日期和专名，点正文标记回听';
    facts.onclick = () => {
      if (facts.getAttribute('aria-expanded') === 'true') return ReaderFacts.close();
      LibraryClips.dismiss();
      search.clear();
      ReaderFacts.open({root:body, button:facts, taskId:state.selectedId, title:currentDoc()?.title || '',
        terms:AppState.settings?.asr_hotwords || ''});
    };
    // Chromium selects the nearest word on a second click even in the gutter.
    body.addEventListener('mousedown', event => {
      if (event.target === body && event.detail === 2 && event.button === 0) event.preventDefault();
    });
    body.addEventListener('dblclick', event => {
      if (event.target !== body || event.button !== 0) return;
      setFocusReading(!document.getElementById('page-library').classList.contains('focus-reading'));
    });
    document.getElementById('readerExitFocus').onclick = () => setFocusReading(false);
    LibraryClips.mount({
      state, currentDoc,
      onDistill: text => showDistillDialog(currentDoc(), {selection: text}),
      onOpen: clip => readSource(clip),
      onTrace: traceClip,
      onCompare: filter => workspace('explore',null,{clips:filter}),
    });
  }

  function startReview() {
    const docs = state.allDocs.filter(d => d.status === 'done' && hasDocDoubt(d));
    if (!docs.length || LibraryReview.active || state.selectMode) return;
    if (document.querySelector('#page-library.focus-reading')) setFocusReading(false);
    discardBefore(() => {
      const pendingList = state.listLoading || !!searchTimer;
      const reload = !state.readerReady || state.editing || state.verifyMeta?.issues?.length || ['timeline','raw'].includes(state.tab);
      ++readerRequest;
      ++docsRequest;
      state.listLoading = false;
      clearTimeout(searchTimer); searchTimer = null;
      state.editing = false;
      saveReadingPosition();
      closeContextMenu();
      LibraryClips.dismiss();
      ReaderFacts.close();
      window.TranscriptReplay?.detach();
      const list = document.getElementById('docList');
      const listTop = list.scrollTop;
      LibraryReview.open({
        docs, getReplacement: inferVerifyReplacement, onBatch: reviewFlaggedDocuments,
        onExit: ({changedIds}) => {
          if (AppState.currentView !== 'library' || !list.isConnected) return;
          list.scrollTop = listTop;
          LibraryClips.sync();
          const doc = currentDoc();
          if (doc && (reload || changedIds.has(doc.task_id))) {
            loadReader(doc.task_id, true, {versionId:state.readerVersionParam});
          }
          if (pendingList) state.query = document.getElementById('libSearch').value.trim();
          if (changedIds.size || pendingList) loadDocs(false, true);
          document.getElementById('libReorgAlertsBtn')?.focus({preventScroll:true});
        },
      });
    });
  }

  function revealSearch() {
    if (LibraryReview.active && !LibraryReview.close(revealSearch)) return;
    if (document.querySelector('#page-library.focus-reading')) setFocusReading(false);
    const field = document.getElementById('libSearch');
    if (!field.getClientRects().length) document.getElementById('readerBack')?.click();
    field.focus(); field.select();
  }

  function commands() {
    if (LibraryReview.active) return [['返回阅读', () => LibraryReview.close()]];
    const show = id => document.getElementById(id)?.click();
    const actions = [['搜索全文、标题或标签', revealSearch]];
    if (state.editing) {
      actions.push(['保存修改', () => show('saveReaderBtn')], ['取消编辑', () => show('cancelReaderBtn')]);
      return actions;
    }
    if (state.selectMode) {
      actions.push(['退出多选', () => exitSelectMode(true)], ['全选', () => show('libSelAll')], ['反选', () => show('libSelInvert')]);
      if (state.selectedIds.size) {
        actions.push(['批量编辑标签', () => show('libDockTagsBtn')], ['批量操作', () => show('libDockMoreBtn')], ['导出', () => show('libBatchExportBtn')]);
      }
      return actions;
    }
    const doc = currentDoc();
    if (doc && state.readerReady) {
      const focus = !!document.querySelector('#page-library.focus-reading');
      const read = fn => {
        if (focus) setFocusReading(false);
        document.querySelector('#page-library .lib').classList.add('reading');
        fn();
      };
      actions.push([focus ? '退出专注阅读' : '专注阅读', () => focus ? setFocusReading(false) : read(() => setFocusReading(true))]);
      if (!document.getElementById('copyReaderBtn').disabled) actions.push(['复制', () => read(() => show('copyReaderBtn'))]);
      if (!document.getElementById('editReaderBtn').disabled) actions.push(['编辑', () => read(beginEditing)]);
      if (doc.has_final || doc.has_raw) actions.push(
        ['AI 提炼 / 按字数改写…', () => showDistillDialog(doc)],
        ['翻译…', () => showTranslateDialog(doc)],
        ['导出转写字幕…', () => read(() => showContextMenu(doc, document.getElementById('readerBody'), null, {subtitles:true}))],
        ['归档语料', () => archiveCorpus(doc).catch(error => toast(error.message,'error'))],
      );
      if (hasSource(doc)) actions.push(['播放源文件', () => show('readerPlaySource')], ['定位源文件', () => locateFile(doc.source_path)]);
    }
    if (!state.comparing) actions.push(['摘录', () => workspace('clips')], ['探索', () => workspace('explore')]);
    actions.push(['多选', () => enterSelectMode()], ['批量清理', openLibraryCleaner]);
    if (!document.getElementById('libAlertBar').hidden) actions.push(['核对存疑文稿', startReview], ['AI 重整存疑文稿', reviewFlaggedDocuments]);
    return actions;
  }

  function buildLayout() {
    const host = document.getElementById("page-library");
    host.innerHTML = `
      <div class="lib">
        <div class="lib-list" id="libList">
          <div class="lib-tools">
            <div class="lib-tools-head">
              <div class="lib-manage" role="group" aria-label="管理文本库">
                <button type="button" id="toggleLibSelect" aria-pressed="false" title="多选文稿批量编辑标签、AI 整理、导出或清理（也支持 Ctrl/Shift 点击）">${AppIcons('select')}<span>多选</span></button>
                <button type="button" id="libFilterToggle" aria-controls="libCatalogView libFacets" aria-expanded="false" title="标签与排序"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 6h18M6 12h12M10 18h4"/></svg><span>筛选</span></button>
                <button type="button" id="openLibraryCleaner" hidden aria-label="批量清理" title="按时间、关键词或是否含本地视频批量清理文稿与空壳记录">${AppIcons('sweep')}<span>批量清理</span></button>
                <div id="libAlertBar" hidden>
                  <button id="libReorgAlertsBtn" type="button">${AppIcons('verify')}<span>存疑</span><b></b></button>
                </div>
              </div>
              <div class="lib-sel-top">
                <div class="lib-sel-meta">
                  <span class="lib-sel-count" id="libSelCount" role="status">已选 0 篇</span>
                  <button class="lib-sel-hidden-pill" id="libSelHiddenPill" type="button" title="点击仅看全部已选文稿" hidden></button>
                </div>
                <div class="lib-sel-actions">
                  <button class="btn ghost tiny" id="libSelAll" type="button">全选</button>
                  <button class="btn ghost tiny" id="libSelInvert" type="button">反选</button>
                  <button class="btn ghost tiny" id="libSelClear" type="button">清空</button>
                </div>
              </div>
              <div id="libCatalogView" role="group" aria-label="列表视图" hidden>
                <button type="button" data-view="date">按日期</button>
                <button type="button" data-view="topic">按主题</button>
              </div>
              <div class="lib-facets" id="libFacets" hidden>
                <select id="libTagFilter" class="lib-tag-filter" title="按标签筛选" aria-label="按标签筛选"><option value="">全部标签</option></select>
                <select id="libSort" aria-label="文稿排序"><option value="newest">最近更新</option><option value="oldest">最早更新</option></select>
                <button id="libResetFilters" class="icon-btn" type="button" aria-label="清空文本筛选" title="清空文本筛选" hidden>${ICONS.close}</button>
              </div>
            </div>
            <div class="lib-results-bar" id="libResultsBar" hidden>
              <span id="libResults" class="lib-results" role="status"></span>
            </div>
            <div class="lib-selection-bar" id="libSelectionBar" hidden>
              <div class="lib-quick-filters" id="libQuickFilters" role="tablist" aria-label="快捷筛选">
                ${SELECT_QUICK_FILTERS.map(item => `<button class="lib-qf-pill${item.key === 'all' ? ' is-active' : ''}" type="button" role="tab" aria-selected="${item.key === 'all'}" aria-controls="docList" tabindex="${item.key === 'all' ? '0' : '-1'}" data-quick-filter="${item.key}">${I18n.t(item.label)}</button>`).join('')}
              </div>
            </div>
          </div>
          <div class="doc-list" id="docList" role="list" aria-label="文本列表"></div>
          <div id="libDocInfo" class="catalog-info" hidden></div>
        </div>
        <div class="lib-resizer" id="libResizer" role="separator" tabindex="0" aria-label="文稿列表宽度" aria-orientation="vertical" aria-controls="libList" title="拖动或按左右方向键调宽，双击恢复"></div>
        <div class="reader">
          <div class="reader-toolbar" id="readerToolbar">
            <button id="readerReturnCompare" class="btn ghost small" type="button" hidden></button>
            <button class="btn ghost small reader-back" id="readerBack" type="button">${AppIcons('back')}<span>文稿列表</span></button>
            <div class="reader-views">
              <div class="reader-tabs" id="readerTabs" role="group" aria-label="文本版本"></div>
              <button class="btn ghost small reader-compare-toggle" id="compareReaderBtn" type="button" aria-pressed="false" disabled hidden>对照改动</button>
              <div class="reader-trans-picker" id="readerTranslationPicker" hidden>
                <button class="btn ghost small" id="readerTranslationBtn" type="button" aria-expanded="false">译文</button>
                <div class="reader-trans-tabs" id="readerTransTabs" role="group" aria-label="译文视图" hidden></div>
              </div>
            </div>
            <button id="readerFactsBtn" class="btn ghost small" type="button" aria-expanded="false" hidden></button>
            <button id="readerPlaySource" class="btn ghost small" type="button" title="播放源文件" aria-label="播放源文件" hidden>${AppIcons('play')}<span>播放源文件</span></button>
            <button id="libClipsBtn" type="button" hidden></button>
          </div>
          <div id="readerMatches" class="reader-matches" hidden></div>
          <div class="reader-preview-notice" id="readerPreviewNotice" hidden>
            <span role="status">当前显示部分文稿</span>
            <div class="reader-preview-actions">
              <button class="btn primary small" id="loadFullDocument" type="button">展开完整文稿</button>
              <button class="btn ghost small" id="copyReaderPreview" type="button">复制可见部分</button>
              <button class="btn ghost small" id="locateFullDocument" type="button">定位完整文稿</button>
            </div>
          </div>
          <div class="reader-body" id="readerBody" tabindex="0" aria-haspopup="menu" aria-expanded="false" data-title-wrap="${titleWrap}" aria-keyshortcuts="Shift+F10">
            <header class="reader-heading" id="readerHeading" hidden>
              <h2 class="reader-doc-title" tabindex="-1" data-i18n-skip></h2>
              <div class="reader-doc-meta">
                <div class="reader-tags" id="readerTags"></div>
                <span class="reader-version-note" id="readerVersionNote" hidden></span>
                <div class="reader-verify-wrap" id="readerVerifyWrap"></div>
              </div>
              <section id="readerVerifyPanel" class="reader-verify-panel" aria-label="转写核验结果" hidden></section>
              <div id="readerTranslationStatus" class="reader-translation-status" hidden></div>
              <div id="readerDistillStatus" class="reader-translation-status" hidden></div>
            </header>
            <div class="reader-empty"><div class="big">选择一篇文本</div></div>
          </div>
        </div>
        <div class="lib-batch-dock-wrap" id="libBatchDockWrap" hidden>
          <div class="lib-batch-receipt" id="libBatchReceipt" hidden></div>
          <section class="lib-batch-popover" id="libBatchPopover" role="dialog" aria-label="批量操作选项" hidden></section>
          <div class="lib-batch-dock" id="libBatchDock" role="toolbar" aria-label="批量操作栏" hidden></div>
        </div>
      </div>`;
    const commands = document.getElementById('libraryCommands');
    commands.innerHTML = `
      <div class="lib-query">
        <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="10" cy="10" r="6.5"/><path d="M15 15l6 6"/></svg>
        <input type="search" id="libSearch" placeholder="搜索全文、标题或标签" aria-label="搜索全文、标题或标签" aria-keyshortcuts="Control+k" maxlength="1000" spellcheck="false" autocomplete="off">
        <button id="libSearchClear" type="button" aria-label="清空搜索词" class="icon-btn" hidden>${ICONS.close}</button>
      </div>
      <div class="lib-layout-actions">
        <div class="lib-layout-seg" id="libSelectLayoutToggle" role="group" aria-label="多选视图切换">
          <button class="lib-layout-btn is-active" type="button" data-select-layout="rows" aria-pressed="true" title="横向详情列表">${ICONS.rows}<span>横向</span></button>
          <button class="lib-layout-btn" type="button" data-select-layout="cards" aria-pressed="false" title="卡片网格">${ICONS.cards}<span>卡片</span></button>
        </div>
        <button class="btn ghost tiny lib-sel-preview" id="libSelPreviewToggle" type="button" aria-pressed="false" title="展开或收起右侧正文预览">${ICONS.eye}<span>预览</span></button>
      </div>
      <button class="btn ghost" id="readerExitFocus" type="button" hidden>退出专注阅读</button>
      <div class="reader-actions" role="group" aria-label="当前文稿操作">
        <div class="reader-copy" id="readerCopy">
          <button id="copyReaderBtn" type="button" disabled>
            <span class="reader-copy-label">${ICONS.copy}复制</span>
            <span class="reader-copy-result" role="status"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m5 12 4 4 10-10"/></svg>已复制</span>
          </button>
          <button id="copyReaderFormat" type="button" aria-label="复制格式" title="复制格式" aria-haspopup="menu" aria-expanded="false" disabled>
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>
          </button>
        </div>
        <button class="btn ghost small" id="editReaderBtn" aria-label="编辑" title="编辑" type="button" disabled>${AppIcons('edit')}<span>编辑</span><span role="status" class="edit-receipt">已保存</span></button>
        <button class="btn ghost small" id="distillReaderBtn" type="button" aria-label="AI 提炼/改写" disabled>${ICONS.spark}<span>AI 提炼</span></button>
        <span class="reader-save-status" id="readerSaveStatus" role="status" hidden></span>
        <button class="btn primary small" id="saveReaderBtn" type="button" hidden>保存修改</button>
        <button class="btn ghost small" id="cancelReaderBtn" type="button" hidden>取消</button>

        <button class="icon-btn lib-preview-close" id="libPreviewClose" type="button" aria-label="关闭预览" title="关闭预览返回全宽多选" hidden>${ICONS.close}</button>
      </div>`;
    commands.onkeydown = handleLibrarySelectionKeydown;
    syncWindowDragRegion();
    bindListControls();
    setupReadingTools();
    document.getElementById('toggleLibSelect').onclick = () => {
      if (state.selectMode) exitSelectMode(true);
      else discardBefore(() => enterSelectMode());
    };
    document.getElementById('openLibraryCleaner').onclick = openLibraryCleaner;
    document.getElementById('readerPlaySource').onclick = async event => {
      const button = event.currentTarget, doc = currentDoc();
      if (!hasSource(doc) || button.getAttribute('aria-busy') === 'true') return;
      button.setAttribute('aria-busy', 'true');
      try {
        await playSource(doc);
      } catch (error) {
        toast(error.message || '源文件无法播放', 'error');
      } finally {
        button.removeAttribute('aria-busy');
      }
    };
    document.getElementById('readerBody').addEventListener('scroll', () => {
      if (readingFrame) return;
      readingFrame = requestAnimationFrame(() => { readingFrame = 0; saveReadingPosition(); });
    }, {passive: true});
    readerObserver?.disconnect();
    readerObserver = new ResizeObserver(() => {
      const body = document.getElementById('readerBody');
      if (body?.clientHeight && renderedReading && !state.editing && !state.comparing
          && body.clientWidth !== renderedReading.width) restoreReadingPosition(renderedReading.id);
    });
    readerObserver.observe(document.getElementById('readerBody'));
    document.getElementById('compareReaderBtn').onclick = () => discardBefore(() => {
      if (state.comparing) loadReader(state.selectedId, false);
      else loadComparison();
    });
    document.getElementById('libReorgAlertsBtn').onclick = startReview;
    document.getElementById('libPreviewClose').onclick = () => setSelectPreviewOpen(false);
    document.getElementById('readerBack').onclick = () => {
      ReaderFacts.close();
      if (state.selectMode && state.selectPreviewOpen) {
        setSelectPreviewOpen(false);
        return;
      }
      window.TranscriptReplay?.stop();
      saveReadingPosition(); host.querySelector('.lib').classList.remove('reading');
      reading.open = false; writeReadingState();
      (host.querySelector('.doc.selected .doc-open') || document.getElementById('libFilterToggle'))?.focus();
    };
    const distill = document.getElementById('distillReaderBtn');
    distill.onmousedown = event => { if (event.button === 0 && readerSelection()) event.preventDefault(); };
    distill.onclick = () => {
      const doc = currentDoc(), selection = readerSelection();
      if (doc && (doc.has_raw || doc.has_final)) showDistillDialog(doc, selection ? {selection} : null);
    };
    const copy = document.getElementById('copyReaderBtn');
    const format = document.getElementById('copyReaderFormat');
    copy.onmousedown = event => {
      if (event.button === 0 && readerSelection()) {
        event.preventDefault();
        copy.focus({preventScroll: true});
      }
    };
    copy.onclick = () => copyReaderText({selection: readerSelection(), inline: true});
    format.onclick = () => {
      if (activeMenu?._anchor === format) closeContextMenu(true);
      else showReaderCopyMenu(format);
    };
    format.onkeydown = event => {
      if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
      event.preventDefault();
      event.stopPropagation();
      showReaderCopyMenu(format);
      if (event.key === 'ArrowUp') activeMenu.querySelector('.ctx-item:last-child').focus();
    };
    document.getElementById("loadFullDocument").onclick = () => {
      if (state.selectedId && !state.editing && !state.comparing) loadReader(state.selectedId, false, {full: true, versionId: state.readerVersionParam});
    };
    document.getElementById("copyReaderPreview").onclick = () => copyReaderText();
    document.getElementById("locateFullDocument").onclick = openReaderFile;
    document.getElementById("editReaderBtn").onclick = beginEditing;
    document.getElementById("saveReaderBtn").onclick = saveEditing;
    document.getElementById("cancelReaderBtn").onclick = cancelEditing;
    const reader = document.getElementById('readerBody');
    function readerContext(event, point) {
      if (event.target.closest('button,input,textarea,select,a,summary,.reader-doc-meta,[contenteditable]')) return;
      const doc = currentDoc();
      if (!doc || state.comparing) return;
      if (state.editing && !hasSource(doc) && !MaterialNavigation.isVideo(doc.source_path)
          && !AppState.tasks.some(task => task.task_id === doc.task_id)) return;
      event.preventDefault();
      event.stopPropagation();
      if (!state.editing && readerSelection()) showReaderCopyMenu(null, point);
      else showContextMenu(doc, reader, point, {forceSingle:true});
    }
    reader.oncontextmenu = event => readerContext(event, event);
    reader.onkeydown = event => {
      if (event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10')) readerContext(event, null);
    };
    loadTagIndex();
    initResizer();
  }

  async function exportSubtitle(doc, fmt) {
    const id = doc.task_id;
    const base = String(doc?.title || '字幕').replace(/[\\/:*?"<>|]+/g, '_').slice(0,60);
    try {
      // Opening the format flyout does not read a file or open a save dialog.
      const read = await AppApi.reader(id, doc.has_raw ? 'raw' : 'final');
      if (!read?.ok || read.has_subtitle_timeline === false) {
        toast(read?.error || '这篇文稿没有转写时间轴，重新转写后可导出字幕', 'error');
        return;
      }
      const picked = await AppApi.pickSaveFile(base + (fmt === 'vtt' ? '.vtt' : '.srt'));
      if (!picked?.ok || !picked.path) {
        if (picked?.error) toast(picked.error, 'error');
        return;
      }
      const result = await AppApi.exportSubtitles(id, fmt, picked.path);
      if (!result?.ok) { toast(result?.error || '导出失败', 'error'); return; }
      toast(`已导出 ${result.count} 条字幕`);
      if (state.selectedId === id && AppState.currentView === 'library') {
        const mask = openModal('字幕已导出', '<p class="export-location" data-i18n-skip></p>', '<button class="btn ghost" id="exportDone" type="button">完成</button><button class="btn" id="exportOpen" type="button">在资源管理器中显示</button>');
        const savedPath = result.path || picked.path;
        mask.querySelector('.export-location').textContent = savedPath;
        mask.querySelector('#exportDone').onclick = closeModal;
        mask.querySelector('#exportOpen').onclick = async () => {
          try { await locateFile(savedPath); }
          catch (error) { toast(error.message || '无法定位字幕文件', 'error'); }
        };
      }
    } catch (_) { toast('导出失败，请重试', 'error'); }
  }

  function initResizer() {
    const list = document.getElementById("libList");
    const rz = document.getElementById("libResizer");
    const library = rz.closest('.lib');
    const min = 220;
    const maximum = () => Math.max(min, Math.floor(library.clientWidth * 0.46));
    const refresh = () => {
      const width = Math.round(list.getBoundingClientRect().width);
      rz.setAttribute('aria-valuemin', min);
      rz.setAttribute('aria-valuemax', maximum());
      rz.setAttribute('aria-valuenow', width);
      if (width > 0) library.style.setProperty('--lib-list-w', width + 'px');
    };
    const resize = width => { list.style.width = Math.min(maximum(), Math.max(min, width)) + 'px'; };
    const persist = () => {
      try {
        if (list.style.width) localStorage.setItem('shengjian.libWidth', String(Math.round(list.getBoundingClientRect().width)));
        else localStorage.removeItem('shengjian.libWidth');
      } catch (_) { /* Width still applies to the current page. */ }
    };
    try {
      const saved = parseInt(localStorage.getItem("shengjian.libWidth"), 10);
      if (saved >= min) list.style.width = saved + 'px';
    } catch (_) { /* Default width remains available. */ }
    listResizeObserver?.disconnect();
    if (typeof ResizeObserver === 'function') {
      listResizeObserver = new ResizeObserver(refresh);
      listResizeObserver.observe(list);
    }
    refresh();
    let drag, frame = 0;
    function applyWidth() {
      frame = 0;
      resize(drag.next);
    }
    rz.addEventListener('pointerdown', e => {
      if (e.button !== 0) return;
      e.preventDefault();
      drag = {x: e.clientX, width: list.getBoundingClientRect().width};
      rz.setPointerCapture(e.pointerId);
    });
    rz.onpointermove = e => {
      if (!drag) return;
      drag.next = drag.width + e.clientX - drag.x;
      if (!frame) frame = requestAnimationFrame(applyWidth);
    };
    rz.onlostpointercapture = () => {
      if (!drag) return;
      if (frame) { cancelAnimationFrame(frame); applyWidth(); }
      drag = null;
      persist();
    };
    const reset = () => { list.style.removeProperty('width'); refresh(); persist(); };
    rz.ondblclick = reset;
    rz.onfocus = refresh;
    rz.onkeydown = e => {
      const width = list.getBoundingClientRect().width;
      const sizes = {ArrowLeft: width - 16, ArrowRight: width + 16, Home: min, End: maximum()};
      if (!Object.hasOwn(sizes, e.key) && e.key !== 'Enter') return;
      e.preventDefault();
      if (e.key === 'Enter') reset();
      else { resize(sizes[e.key]); refresh(); persist(); }
    };
  }

  function positionMenu(menu, anchor, point) {
    const pad = 8, gap = 6;
    const mw = menu.offsetWidth, mh = menu.offsetHeight;
    if (point) {
      const x = point.clientX + mw + pad > window.innerWidth ? point.clientX - mw : point.clientX;
      const y = point.clientY + mh + pad > window.innerHeight ? point.clientY - mh : point.clientY;
      menu.style.left = Math.max(pad, Math.min(x, window.innerWidth - mw - pad)) + 'px';
      menu.style.top = Math.max(pad, Math.min(y, window.innerHeight - mh - pad)) + 'px';
      return;
    }
    const rect = anchor.getBoundingClientRect();
    if (anchor.classList?.contains('doc-open') && rect.right + gap + mw <= window.innerWidth - pad) {
      menu.style.left = (rect.right + gap) + 'px';
      menu.style.top = Math.max(pad, Math.min(rect.top, window.innerHeight - mh - pad)) + 'px';
      return;
    }
    if (anchor.id === 'readerBody') {
      menu.style.left = Math.max(pad, Math.min(rect.left + gap, window.innerWidth - mw - pad)) + 'px';
      menu.style.top = Math.max(pad, Math.min(rect.top + gap, window.innerHeight - mh - pad)) + 'px';
      return;
    }
    const preferBelow = rect.bottom + gap + mh <= window.innerHeight - pad || rect.top - gap - mh < pad;
    const top = preferBelow ? rect.bottom + gap : rect.top - mh - gap;
    const left = rect.right - mw;
    menu.style.left = Math.max(pad, Math.min(left, window.innerWidth - mw - pad)) + 'px';
    menu.style.top = Math.max(pad, Math.min(top, window.innerHeight - mh - pad)) + 'px';
  }

  function closeContextMenu(restoreFocus) {
    const old = activeMenu;
    if (old) {
      menuEvents?.abort(); menuEvents = null;
      activeMenu = null; old.remove();
      old._returnFocus?.closest('[aria-haspopup="menu"]')?.setAttribute('aria-expanded', 'false');
      if (restoreFocus === true && old._returnFocus?.isConnected) old._returnFocus.focus({preventScroll:true});
    }
  }

  function bindMenuKeyboard(menu, returnFocus, anchor = null) {
    menu.setAttribute("role", "menu");
    menu.querySelectorAll('.ctx-item').forEach(item => item.setAttribute('role', 'menuitem'));
    const items = (scope = menu) => [...scope.querySelectorAll(':scope > .menu-list > .ctx-item:enabled:not([hidden])')];
    const onKey = (ev) => {
      if (ev.key === "Escape") { ev.preventDefault(); closeContextMenu(true); return; }
      if (ev.key === "Tab") { closeContextMenu(true); return; }
      if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(ev.key)) return;
      ev.preventDefault();
      const enabled = items(document.activeElement.closest('[role=menu]') || menu);
      const index = enabled.indexOf(document.activeElement);
      const next = ev.key === "Home" ? 0 : ev.key === "End" ? enabled.length - 1
        : (index + (ev.key === "ArrowDown" ? 1 : -1) + enabled.length) % enabled.length;
      enabled[next]?.focus();
    };
    menuEvents = new AbortController();
    const signal = menuEvents.signal;
    document.addEventListener("keydown", onKey, {signal});
    document.addEventListener('pointerdown', ev => {
      if (!menu.contains(ev.target) && !(anchor && anchor.contains(ev.target))) closeContextMenu();
    }, {capture:true,signal});
    window.addEventListener('resize', () => closeContextMenu(), {signal});
    document.addEventListener('scroll', ev => { if (!menu.contains(ev.target)) closeContextMenu(); }, {capture:true,signal});
    menu._returnFocus = returnFocus;
    menu._anchor = anchor;
    activeMenu = menu;
    returnFocus?.closest('[aria-haspopup="menu"]')?.setAttribute('aria-expanded', 'true');
    items()[0]?.focus();
  }

  function hasSource(doc) {
    return !!doc?.source_path && doc.source_available !== false;
  }

  async function playSource(doc) {
    const result = await AppApi.playMedia(doc);
    if (!result?.ok) throw new Error(result?.error || '源文件无法播放');
  }

  function batchMenuGroups(selected, single) {
    const total = selected.length;
    const ids = selected.map(d => d.task_id);
    const sourceCount = selected.filter(d => hasSource(d)).length;
    const doubtCount = selected.filter(d => hasDocDoubt(d)).length;
    return [
      [
        { key: 'batch-tags', label: I18n.t(`批量编辑标签（${total} 篇）…`), icon: ICONS.tag, run: () => setBatchPopover('tags', { focusInput: true }) },
        { key: 'batch-agent', label: I18n.t(`批量 AI 整理（${total} 篇）…`), icon: ICONS.spark, disabled: state.batchBusy || batchAgentStarting || state.batchAgentReceipt?.running, run: () => pickBatchEditingLevel(level => startLibraryBatchAgent(ids, level)) },
        { key: 'batch-doubts', label: I18n.t(doubtCount ? `一键消除存疑（${doubtCount}）` : '批量清除文末存疑'), icon: ICONS.verify, disabled: state.batchBusy, run: () => runBatchClearDoubts() },
        { key: 'batch-export', label: I18n.t(`导出所选 ZIP（${total} 篇）…`), icon: ICONS.folder, disabled: state.batchBusy, run: () => showBatchExportDialog(ids) },
        { key: 'batch-retranscribe', label: I18n.t(`批量重新转写（${sourceCount} 篇）…`), icon: AppIcons('retry'), disabled: state.batchBusy || !sourceCount, run: () => showBatchRetranscribeDialog(selected) },
      ],
      [
        { key: 'batch-delete', label: I18n.t(`批量清理（${total} 篇）…`), icon: AppIcons('trash'), danger: true, disabled: state.batchBusy, run: () => setBatchPopover('delete', { focusDelete: true }) },
      ],
      [
        { key: 'single-doc-menu', label: I18n.t('仅操作此篇 ▸').replace(/\s*▸$/, ''), icon: AppIcons('more'), items: single },
      ],
    ];
  }

  async function archiveCorpus(doc) {
    const id = doc.task_id;
    if (archiving.has(id)) return;
    archiving.add(id);
    try {
      const result = await AppApi.archiveDocumentToCorpus(id);
      if (!result?.ok) throw new Error(result?.error || '归档语料失败');
      toast(I18n.t(`已归档语料：${result.filename || ''}`), 'success');
    } finally {
      archiving.delete(id);
      const item = activeMenu?.querySelector('[data-act="archive-corpus"]');
      if (item?.dataset.taskId === id) item.disabled = false;
    }
  }

  function showContextMenu(doc, anchor, point, { forceSingle = false, subtitles = false } = {}) {
    if (!point && !forceSingle && activeMenu?._anchor === anchor) { closeContextMenu(true); return; }
    closeContextMenu();
    const menu = document.createElement('div');
    menu.className = 'ctx-menu doc-context-menu';
    const inReader = anchor.id === 'readerBody';
    const available = hasSource(doc), hasDocument = doc.has_final || doc.has_raw;
    const selectedId = state.selectedId;
    const selectActions = state.selectMode && !forceSingle && !state.selectedIds.has(doc.task_id)
      ? [{ key: 'add-to-selection', label: I18n.t('加入已选'), icon: ICONS.tag, run: () => toggleLibraryRow(doc.task_id, null, false) }]
      : [];
    const sourceActions = [
      AppState.tasks.some(item => item.task_id === doc.task_id) && {key: 'view-task', label: '查看任务', icon: AppIcons('tasks'), run: () => MaterialNavigation.go('workbench', {taskIds: [doc.task_id]})},
      MaterialNavigation.isVideo(doc.source_path) && {key: 'view-video', label: '在视频库定位', icon: AppIcons('video'), run: button => MaterialNavigation.openVideo(doc.task_id, button, selectedId)},
      available && {key: 'open-video', label: '播放源文件', icon: AppIcons('play'), run: () => playSource(doc)},
    ];
    const related = sourceActions.filter(Boolean);
    const links = related.length > 1
      ? [{key:'related', label:'关联任务与媒体', icon:AppIcons('video'), items:[related]}] : related;
    const fileActions = [
      hasDocument && {key: 'archive-corpus', label: '归档语料', icon: AppIcons('archive'), run: () => archiveCorpus(doc)},
      available && {key: 'locate-source', label: '定位源文件', icon: ICONS.folder, run: () => locateFile(doc.source_path)},
      hasDocument && {key: 'locate-md', label: '定位文稿文件', icon: ICONS.folder, run: () => useDocumentFile(doc, path => locateFile(path))},
      hasDocument && {key: 'copy-md', label: '复制 Markdown 地址', icon: ICONS.copy, run: () => useDocumentFile(doc, path => copyText(path, 'Markdown 地址已复制'))},
      available && {key: 'copy-video-path', label: '复制视频地址', icon: ICONS.copy, run: () => copyText(doc.source_path, '视频地址已复制')},
      {key: 'export-zip', label: '批量导出文稿 (.zip)…', icon: ICONS.folder, run: () => showBatchExportDialog()},
    ];
    const formats = [
      {key:'srt', label:'导出 SRT（通用字幕）', icon:AppIcons('document'), run:() => exportSubtitle(doc, 'srt')},
      {key:'vtt', label:'导出 VTT（Web 字幕）', icon:ICONS.subtitles, run:() => exportSubtitle(doc, 'vtt')},
    ];
    const output = [
      !state.selectMode && !state.editing && state.readerReady && doc.task_id === state.selectedId &&
        {key: 'focus', label: document.querySelector('#page-library.focus-reading') ? '退出专注阅读' : '专注阅读', icon: ICONS.eye, run: () => {
          document.querySelector('#page-library .lib').classList.add('reading');
          setFocusReading(!document.querySelector('#page-library.focus-reading'));
        }},
      inReader && state.readerReady && {key:'copy-all', label:readerCopyLabel(), icon:ICONS.copy, run:() => copyReaderText()},
      !inReader && !state.readerTruncated && !state.comparing && state.readerReady && hasDocument && doc.task_id === state.selectedId && {key: 'copy-plain', label: '复制纯文本（去格式）', icon: ICONS.copy, run: () => copyReaderText({plain: true})},
      hasDocument && {key: 'subtitle', label: '导出转写字幕…', icon: ICONS.subtitles, items:[formats]},
    ];
    const processing = [
      hasDocument && {key: 'distill', label: 'AI 提炼 / 按字数改写…', icon: ICONS.spark, run: () => showDistillDialog(doc)},
      hasDocument && {key: 'verify', label: 'Agent 核验转写…', icon: ICONS.verify, run: () => runVerify(doc)},
      hasDocument && {key: 'translate', label: '翻译…', icon: AppIcons('document'), run: () => showTranslateDialog(doc)},
      available && {key: 'retranscribe', label: '重新转写…', icon: AppIcons('retry'), run: () => showRetranscribeDialog(doc)},
    ];
    const deletion = [
      {key: 'delete-text', label: '仅删除文稿', effects: '原稿、整理稿、译文和转写过程文件将删除。视频和任务记录保留。',
        remove: id => AppApi.deleteTexts([id]), done: '文稿已删除'},
      {key: 'delete-files', label: '删除文稿和下载视频', effects: '文稿、任务生成文件及未被其他任务使用的 FoilPage 下载视频将删除。任务记录和手动导入的源文件保留。',
        remove: id => AppApi.deleteLibraryItems([id], false), done: '文件已删除，任务记录已保留'},
      {key: 'delete-all', label: '删除文件并移除任务', effects: '任务记录、文稿、任务生成文件及未被其他任务使用的 FoilPage 下载视频将删除。手动导入的源文件保留。',
        remove: id => AppApi.deleteLibraryItems([id], true), done: '任务及相关文件已删除'},
    ].map(action => ({...action, icon: AppIcons('trash'), danger: true, run: () => confirmDocumentDelete(doc, action)}));
    const tools = [
      inReader && {key:'wrap', label:'标题换行', icon:ICONS.rows, items:[Object.entries(wrapModes).map(([value, label]) => ({
        key:'wrap-' + value, label, icon:'', checked: titleWrap === value, run:() => {
          titleWrap = value;
          anchor.dataset.titleWrap = value;
          try { localStorage.setItem(wrapKey, value); } catch (_) { /* Session only. */ }
        },
      }))]},
      processing.some(Boolean) && {key:'process', label:'处理文稿', icon:ICONS.spark, items:[processing]},
      {key:'files', label:'文件与导出', icon:ICONS.folder, items:[fileActions]},
      {key:'remove', label:'删除选项', icon:AppIcons('trash'), items:[deletion], danger:true},
    ];
    const groups = inReader && state.editing
      ? [[...sourceActions, ...fileActions.filter(action => action.key === 'locate-source')]]
      : [selectActions, output, [...links, ...tools]];
    const selected = state.selectMode && !forceSingle && state.selectedIds.has(doc.task_id) ? selectedLibraryDocs() : [];
    const root = subtitles ? [formats] : selected.length ? batchMenuGroups(selected, groups) : groups;

    // Each level owns its child. Crossing the gap or an adjacent row briefly
    // must not replace the submenu while the pointer is heading into it.
    function renderLevel(panel, sections, back = null) {
      const list = document.createElement('div');
      list.className = 'menu-list';
      panel.append(list);
      if (!back && !state.selectMode && anchor.closest('.doc')) {
        const details = document.createElement('div');
        details.className = 'catalog-info';
        renderCatalogInfo(details, doc, false);
        list.append(details);
      }
      let opener, child, timer, openedAtScrollTop;
      const cancel = () => clearTimeout(timer);
      function collapse(restore = false) {
        cancel();
        if (!child) return;
        if (restore || child.contains(document.activeElement)) opener.focus({preventScroll: true});
        opener.setAttribute('aria-expanded', 'false');
        child.remove();
        child = opener = null;
      }
      function expand(button, action, focus) {
        cancel();
        if (opener !== button) {
          collapse();
          if (!action.items) return;
          opener = button;
          opener.focus({preventScroll: true});
          opener.setAttribute('aria-expanded', 'true');
          openedAtScrollTop = panel.scrollTop;
          child = document.createElement('div');
          child.className = 'doc-submenu';
          child.setAttribute('role', 'menu');
          child.setAttribute('aria-label', I18n.t(action.label));
          panel.append(child);
          renderLevel(child, action.items, () => collapse(true));
          child.addEventListener('pointerenter', cancel);
        }
        const rect = panel.getBoundingClientRect();
        const right = innerWidth - rect.right - 8, left = rect.left - 8;
        const width = child.offsetWidth;
        const flip = right < width + 4 && left > right;
        opener.classList.toggle('opens-left', flip);
        const x = flip ? rect.left - width - 4 : rect.right + 4;
        child.style.left = Math.max(8, Math.min(x, innerWidth - width - 8)) + 'px';
        child.querySelector('[data-act=back]').hidden = !focus && Math.max(left, right) >= width + 4;
        const top = button.getBoundingClientRect().top - 7;
        child.style.top = Math.max(8, Math.min(top, innerHeight - child.offsetHeight - 8)) + 'px';
        if (focus) child.querySelector('.ctx-item:not([data-act=back]):enabled')?.focus();
      }
      panel.onpointerleave = event => {
        if (!child || event.pointerType !== 'mouse') return;
        cancel();
        timer = setTimeout(() => collapse(), 240);
      };
      // A scroll-into-view event can arrive after pointerenter in WebView2.
      panel.onscroll = () => { if (child && panel.scrollTop !== openedAtScrollTop) collapse(); };
      panel.onkeydown = event => {
        if (event.target.closest('[role=menu]') !== panel) return;
        if (event.key === 'ArrowRight' && event.target.matches('[data-branch]')) {
          event.preventDefault(); event.target.click();
        } else if (event.key === 'ArrowLeft' || event.key === 'Escape') {
          if (!child && !back) return;
          event.preventDefault(); event.stopPropagation();
          if (child) collapse(true);
          else back();
        } else if (['ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) collapse();
      };
      if (back) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'ctx-item menu-item';
        button.dataset.act = 'back';
        button.setAttribute('role', 'menuitem');
        button.innerHTML = AppIcons('back');
        button.append(I18n.t('返回'));
        button.onclick = back;
        list.append(button);
      }
      for (const section of sections) {
        if (!section.some(Boolean)) continue;
        if (list.childElementCount && !list.lastElementChild.matches('[data-act=back]')) {
          const divider = document.createElement('div');
          divider.className = 'menu-sep'; divider.setAttribute('role', 'separator');
          list.append(divider);
        }
        for (const action of section.filter(Boolean)) {
          const button = document.createElement('button');
          button.type = 'button';
          button.setAttribute('role', 'menuitem');
          button.className = 'ctx-item menu-item' + (action.danger ? ' danger' : '');
          button.disabled = Boolean(action.disabled || (action.danger && deleting.has(doc.task_id)));
          button.dataset.act = action.key;
          button.innerHTML = action.icon;
          button.append(I18n.t(action.label));
          if ('checked' in action) {
            button.setAttribute('role', 'menuitemradio');
            button.setAttribute('aria-checked', String(action.checked));
          }
          if (action.key === 'archive-corpus') {
            button.dataset.taskId = doc.task_id;
            button.disabled = archiving.has(doc.task_id);
            button.title = I18n.t('将当前文稿附带 YAML 头信息一键归档到语料目录');
          }
          button.onpointerenter = button.onpointermove = event => {
            if (event.pointerType !== 'mouse') return;
            if (event.type === 'pointermove') {
              if (!child || opener === button) return;
              const towardChild = opener.classList.contains('opens-left') ? event.movementX < 0 : event.movementX > 0;
              if (!towardChild) return;
            }
            cancel();
            if (opener === button || button.disabled) return;
            if (child) timer = setTimeout(() => {
              if (button.matches(':hover')) expand(button, action, false);
            }, 140);
            else if (action.items) expand(button, action, false);
          };
          if (action.items) {
            button.dataset.branch = '';
            button.setAttribute('aria-haspopup', 'menu');
            button.setAttribute('aria-expanded', 'false');
            button.onclick = () => expand(button, action, true);
          } else button.onclick = async () => {
            closeContextMenu(true);
            try { await action.run(button); }
            catch (error) { toast(error.message || '操作失败，请重试', 'error'); }
          };
          list.append(button);
        }
      }
    }
    menu.setAttribute('aria-label', I18n.t(subtitles ? '导出转写字幕' : selected.length ? '批量文本操作' : '文本操作'));
    renderLevel(menu, root);
    document.body.appendChild(menu);
    positionMenu(menu, anchor, point);
    bindMenuKeyboard(menu, anchor, point ? null : anchor);
  }

  async function useDocumentFile(doc, action) {
    const isCurrent = doc.task_id === state.selectedId;
    const tab = isCurrent && ['final', 'raw', 'distill'].includes(state.tab)
      ? state.tab : doc.has_final ? 'final' : doc.has_raw ? 'raw' : 'distill';
    const versionId = isCurrent && tab === 'distill' ? (state.distillVersionId || '') : '';
    const result = await AppApi.reader(doc.task_id, tab, false, versionId);
    if (!result?.ok || !result.path) throw new Error(result?.error || '无法定位文稿文件');
    await action(result.path);
  }

  async function locateFile(path) {
    const result = await AppApi.openPath(path);
    if (!result?.ok) throw new Error(result?.error || '无法打开文件位置');
  }

  function readerSelection() {
    const selection = window.getSelection();
    const body = document.getElementById('readerBody');
    if (!selection || selection.isCollapsed || !body.contains(selection.anchorNode) || !body.contains(selection.focusNode)) return '';
    const text = selection.toString();
    return text.trim() ? text : '';
  }

  function readerCopyLabel() {
    if (state.translationView !== 'off') return '复制译文';
    if (state.tab === 'timeline') return '复制时间轴原句';
    return state.readerTruncated ? '复制可见部分' : '复制全部 Markdown';
  }

  // The format arrow acts on the full version. A selection gets its own copy menu.
  function showReaderCopyMenu(anchor, point = null) {
    closeContextMenu();
    const doc = currentDoc();
    const selection = !anchor && readerSelection();
    const translated = state.translationView !== 'off';
    const preview = !translated && state.readerTruncated;
    const timeline = !translated && state.tab === 'timeline';
    const label = readerCopyLabel();
    const menu = document.createElement('div');
    menu.className = 'ctx-menu doc-context-menu';
    menu.setAttribute('aria-label', I18n.t('复制格式'));
    const list = document.createElement('div');
    list.className = 'menu-list';
    menu.append(list);
    function add(key, label, icon, run) {
      const item = document.createElement('button');
      item.type = 'button';
      item.className = 'ctx-item menu-item';
      item.dataset.act = key;
      item.innerHTML = icon;
      item.append(I18n.t(label));
      item.onclick = e => {
        e.stopPropagation();
        closeContextMenu(true);
        run();
      };
      list.append(item);
    }
    if (selection) add('copy-selection', '复制选中文字', ICONS.copy, () => copyReaderText({selection}));
    add('copy-all', label, AppIcons('document'), () => copyReaderText({inline: !!anchor}));
    if (!preview && !timeline) {
      add('copy-plain', translated ? '复制译文为纯文本' : '复制全文为纯文本', ICONS.rows,
        () => copyReaderText({plain: true, inline: !!anchor}));
    }
    if (!anchor && hasSource(doc)) {
      add('copy-video-path', '复制视频地址', AppIcons('video'), () => copyText(doc.source_path, '视频地址已复制'));
    }
    document.body.appendChild(menu);
    positionMenu(menu, anchor || document.getElementById('readerBody'), point);
    bindMenuKeyboard(menu, anchor || document.activeElement, anchor);
  }

  let lastRecordedOpenId = null;

  const ZHENG_STROKES = [
    'M4.5 5.5H19.5',
    'M12 5.5V19.5',
    'M12 12H18.5',
    'M6.8 10.5V19.5',
    'M3.5 19.5H20.5',
  ];

  function tallyIcon(strokes) {
    const guides = ZHENG_STROKES.map(d => `<path class="zheng-guide" d="${d}"/>`).join('');
    const active = ZHENG_STROKES.slice(0, strokes).map(d => `<path class="zheng-stroke" d="${d}"/>`).join('');
    return `<svg class="doc-tally-svg" viewBox="0 0 24 24" aria-hidden="true">${guides}${active}</svg>`;
  }

  function renderTally(tally, openCount) {
    const n = Math.max(0, Math.floor(Number(openCount) || 0));
    const strokes = n === 0 ? 0 : ((n - 1) % 5) + 1;
    tally.hidden = !n;
    tally.dataset.openCount = String(n);
    tally.title = I18n.t(n ? `已点开 ${n} 次` : '尚未点开');
    tally.setAttribute('aria-label', tally.title);
    tally.innerHTML = n ? tallyIcon(strokes) : '';
  }

  function applyDocOpenCount(taskId, count) {
    const safe = Math.max(0, Math.floor(Number(count) || 0));
    const listed = state.docs.find(d => d.task_id === taskId);
    if (listed) listed.open_count = safe;
    const cached = state.allDocsById.get(taskId);
    if (cached && cached !== listed) cached.open_count = safe;
    if (state.activeDoc?.task_id === taskId) state.activeDoc.open_count = safe;
    const tally = docRows.get(taskId)?.querySelector('.doc-tally');
    if (tally && !state.selectMode) renderTally(tally, safe);
    if (taskId === state.selectedId) syncCatalogInfo();
  }

  function recordDocumentOpen(doc) {
    if (!doc?.task_id) return;
    const liveDoc = state.docs.find(d => d.task_id === doc.task_id) || doc;
    lastRecordedOpenId = liveDoc.task_id;
    const optimistic = Math.max(0, Math.floor(Number(liveDoc.open_count) || 0)) + 1;
    applyDocOpenCount(liveDoc.task_id, optimistic);
    if (typeof AppApi.recordDocumentOpen !== 'function') return;
    Promise.resolve(AppApi.recordDocumentOpen(liveDoc.task_id)).then(res => {
      if (res?.ok && Number.isInteger(res.open_count) && res.open_count >= 0) {
        applyDocOpenCount(liveDoc.task_id, res.open_count);
      }
    }).catch(() => { /* Keep optimistic count in current session; next sync reconciles. */ });
  }

  function abortDragSelect() {
    dragSelectAbort?.abort();
    dragSelectAbort = null;
    dragSelectState = null;
    document.getElementById('docList')?.classList.remove('is-drag-selecting');
  }

  function startDragSelect(docId, event) {
    if (!state.selectMode || state.batchBusy) return;
    if (event.button !== 0 || event.shiftKey || event.ctrlKey || event.metaKey) return;
    abortDragSelect();
    dragSelectState = {
      pointerId: event.pointerId,
      startId: docId,
      lastId: docId,
      targetChecked: !state.selectedIds.has(docId),
      moved: false,
      startY: event.clientY,
    };
    dragSelectAbort = new AbortController();
    const signal = dragSelectAbort.signal;
    const applyRange = (fromId, toId, checked) => {
      const a = state.docs.findIndex(d => d.task_id === fromId);
      const b = state.docs.findIndex(d => d.task_id === toId);
      if (a < 0 || b < 0) return;
      const start = Math.min(a, b), end = Math.max(a, b);
      for (let i = start; i <= end; i++) {
        const id = state.docs[i].task_id;
        if (checked) state.selectedIds.add(id);
        else state.selectedIds.delete(id);
        syncDocCheck(id);
      }
    };
    window.addEventListener('pointermove', moveEvent => {
      if (!dragSelectState || moveEvent.pointerId !== dragSelectState.pointerId) return;
      const hitTarget = document.elementFromPoint(moveEvent.clientX, moveEvent.clientY) || moveEvent.target;
      const hitRow = hitTarget?.closest?.('#docList .doc');
      const hitId = hitRow?.dataset?.docId;
      let justStarted = false;
      if (!dragSelectState.moved) {
        if (!hitId || (hitId === dragSelectState.startId && Math.abs(moveEvent.clientY - dragSelectState.startY) < 10)) return;
        dragSelectState.moved = true;
        justStarted = true;
        document.getElementById('docList')?.classList.add('is-drag-selecting');
        if (dragSelectState.targetChecked) state.selectedIds.add(dragSelectState.startId);
        else state.selectedIds.delete(dragSelectState.startId);
      }
      if (!hitId || hitId === dragSelectState.lastId) {
        if (justStarted) {
          syncDocCheck(hitId);
          renderSelectionBar();
          renderBatchDock();
        }
        return;
      }
      applyRange(dragSelectState.lastId, hitId, dragSelectState.targetChecked);
      dragSelectState.lastId = hitId;
      state.selectAnchorId = hitId;
      state.selectRangeBaseline = null;
      state.selectRangeAnchor = null;
      renderSelectionBar();
      renderBatchDock();
    }, { signal });
    const finish = endEvent => {
      if (!dragSelectState || (endEvent.pointerId !== undefined && endEvent.pointerId !== dragSelectState.pointerId)) return;
      const wasMoved = dragSelectState.moved;
      const startId = dragSelectState.startId;
      const targetChecked = dragSelectState.targetChecked;
      abortDragSelect();
      if (wasMoved) {
        suppressCheckClickId = startId;
        setTimeout(() => { if (suppressCheckClickId === startId) suppressCheckClickId = null; }, 0);
        window.AppSound?.playCheck(targetChecked);
        if (state.selectQuickFilter === 'selected' && !targetChecked) recomputeVisibleDocsFromCache();
      }
    };
    window.addEventListener('pointerup', finish, { signal });
    window.addEventListener('pointercancel', finish, { signal });
  }

  function previewDocumentInSelectMode(doc, el, { openNarrowReader = true, ensureOpen = true } = {}) {
    if (ensureOpen && !state.selectPreviewOpen) {
      state.selectPreviewOpen = true;
      syncReaderWorkspaceVisibility();
    }
    const layout = el?.closest('.lib') || document.querySelector('#page-library .lib');
    const narrow = typeof window.matchMedia === 'function' && window.matchMedia('(max-width: 1000px)').matches;
    if (state.query && !state.listError && !state.listLoading && activeSearchHits()?.get(doc.task_id)?.matches.length) {
      discardBefore(() => {
        if (openNarrowReader && narrow) layout?.classList.add('reading');
        openMatch(doc, 0);
      });
      return;
    }
    if (state.selectedId === doc.task_id && (state.editing || state.readerReady)) {
      if (openNarrowReader && narrow) layout?.classList.add('reading');
      renderDocs();
      return;
    }
    discardBefore(() => {
      saveReadingPosition();
      chooseDocument(doc);
      if (openNarrowReader && narrow) layout?.classList.add('reading');
      renderDocs();
      renderListStatus();
      loadReader(doc.task_id, true);
    });
  }

  function bindDocRow(el, doc) {
    const open = el.querySelector('.doc-open');
    open.setAttribute('aria-keyshortcuts', 'Shift+F10');
    if (state.selectMode) {
      const checkLabel = document.createElement('label');
      checkLabel.className = 'doc-check';
      const checked = state.selectedIds.has(doc.task_id);
      checkLabel.innerHTML = `<input class="doc-check-input" type="checkbox"${checked ? ' checked' : ''}><svg class="doc-check-visual" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path class="doc-check-tick" pathLength="1" d="m6 12 4 4 8-9"/></svg>`;
      const cb = checkLabel.querySelector('input');
      cb.setAttribute('aria-label', I18n.t('选择文稿 ') + (doc.title || '未命名文稿'));
      checkLabel.onpointerdown = e => startDragSelect(doc.task_id, e);
      checkLabel.onclick = e => e.stopPropagation();
      cb.onclick = e => {
        e.stopPropagation();
        if (suppressCheckClickId && suppressCheckClickId === doc.task_id) {
          suppressCheckClickId = null;
          e.preventDefault();
          cb.checked = state.selectedIds.has(doc.task_id);
          return;
        }
        toggleLibraryRow(doc.task_id, e, true);
      };
      el.prepend(checkLabel);
    }
    el.onclick = (e) => {
      if (state.selectMode) {
        if (e.ctrlKey || e.metaKey || e.shiftKey || !state.selectPreviewOpen) {
          e.preventDefault();
          toggleLibraryRow(doc.task_id, e, false);
        } else {
          previewDocumentInSelectMode(doc, el, { openNarrowReader: true, ensureOpen: true });
        }
        return;
      }
      if (e.ctrlKey || e.metaKey || e.shiftKey) {
        e.preventDefault();
        discardBefore(() => {
          const anchor = e.shiftKey && state.docs.some(d => d.task_id === state.selectedId)
            ? state.selectedId : null;
          enterSelectMode({ initialAnchor: anchor, skipRender: true });
          toggleLibraryRow(doc.task_id, e, false);
        });
        return;
      }
      const layout = el.closest('.lib');
      const wasReading = layout.classList.contains('reading');
      if (state.query && !state.listError && !state.listLoading && activeSearchHits()?.get(doc.task_id)?.matches.length) {
        discardBefore(() => {
          layout.classList.add('reading');
          if (!wasReading || lastRecordedOpenId !== doc.task_id) recordDocumentOpen(doc);
          openMatch(doc, 0);
        });
        return;
      }
      const showReader = () => {
        layout.classList.add('reading');
        if (!document.getElementById('libList')?.clientWidth) focusReaderHeading();
      };
      if (state.selectedId === doc.task_id && (state.editing || state.readerReady)) {
        if (!state.editing && (!wasReading || lastRecordedOpenId !== doc.task_id)) {
          recordDocumentOpen(doc);
        }
        showReader();
        return;
      }
      discardBefore(() => {
        saveReadingPosition(); chooseDocument(doc);
        layout.classList.add('reading');
        recordDocumentOpen(doc);
        renderDocs(); renderListStatus(); loadReader(doc.task_id, true); showReader();
      });
    };
    el.onkeydown = e => {
      if (e.key === 'ContextMenu' || (e.shiftKey && e.key === 'F10')) {
        e.preventDefault(); e.stopPropagation();
        showContextMenu(doc, e.target);
      }
    };
    el.oncontextmenu = (e) => {
      e.preventDefault();
      e.stopPropagation();
      showContextMenu(doc, open, e);
    };
    el.ondblclick = (e) => {
      if (!state.selectMode || e.target.closest('button, .doc-check')) return;
      previewDocumentInSelectMode(doc, el, { openNarrowReader: true, ensureOpen: true });
    };
    if (state.selectMode) {
      const cluster = document.createElement('div');
      cluster.className = 'doc-row-actions';
      const previewBtn = document.createElement('button');
      previewBtn.type = 'button';
      previewBtn.className = 'icon-btn doc-preview-btn';
      previewBtn.innerHTML = ICONS.eye;
      previewBtn.setAttribute('aria-label', I18n.t('预览文稿 ') + (doc.title || '未命名文稿'));
      previewBtn.title = I18n.t('预览正文');
      previewBtn.onclick = e => {
        e.stopPropagation();
        previewDocumentInSelectMode(doc, el, { openNarrowReader: true, ensureOpen: true });
      };
      cluster.append(previewBtn);
      el.append(cluster);
    }
  }

  /* ------------------------------------------------------------ 文本库多选编辑与悬浮批量条 */
  function hasDocDoubt(doc) {
    return Boolean(
      (doc?.verify_status === 'done' && (doc.verify_verdict === 'warning' || doc.verify_verdict === 'fail' || (Number(doc.verify_issue_count) || 0) > 0))
      || doc?.asr_low_confidence
      || doc?.agent_fidelity_fallback === true
    );
  }

  function applyQuickFilter(docs, quick = state.selectQuickFilter) {
    if (!state.selectMode || !quick || quick === 'all') return docs;
    if (quick === 'selected') return docs.filter(d => state.selectedIds.has(d.task_id));
    if (quick === 'doubt') return docs.filter(d => hasDocDoubt(d));
    if (quick === 'unread') return docs.filter(d => !(Number(d.open_count) > 0));
    if (quick === 'untagged') return docs.filter(d => !(d.tags && d.tags.length));
    if (quick === 'with_source') return docs.filter(d => hasSource(d));
    return docs;
  }

  function computeMatchingDocs(docs, filter = state.tagFilter, query = state.query) {
    if (state.selectMode && state.selectQuickFilter === 'selected') {
      return sortedDocs(docs.filter(d => state.selectedIds.has(d.task_id)));
    }
    const filtered = applyTagFilter(docs, filter);
    const hits = activeSearchHits(query);
    const searched = query && hits ? filtered.filter(doc => hits.has(doc.task_id)) : filtered;
    const quickFiltered = state.selectMode && state.selectQuickFilter !== 'all'
      ? applyQuickFilter(searched, state.selectQuickFilter)
      : searched;
    return sortedDocs(quickFiltered);
  }

  function recomputeVisibleDocsFromCache() {
    if (!state.allDocs.length) return;
    state.docs = computeMatchingDocs(state.allDocs, state.tagFilter, state.query);
    renderDocList();
  }

  function setSelectQuickFilter(quick) {
    const next = SELECT_QUICK_FILTERS.some(item => item.key === quick) ? quick : 'all';
    if (state.selectQuickFilter === next) return;
    state.selectQuickFilter = next;
    recomputeVisibleDocsFromCache();
    const list = document.getElementById('docList');
    if (list) list.scrollTop = 0;
  }

  function selectedLibraryDocs() {
    if (!state.selectedIds.size) return [];
    const out = [];
    const seen = new Set();
    for (const d of state.docs) {
      if (state.selectedIds.has(d.task_id)) { out.push(d); seen.add(d.task_id); }
    }
    for (const d of state.allDocs) {
      if (state.selectedIds.has(d.task_id) && !seen.has(d.task_id)) { out.push(d); seen.add(d.task_id); }
    }
    return out;
  }

  function reconcileLibrarySelection() {
    if (!state.selectedIds.size) return;
    const known = state.allDocsById.size ? state.allDocsById : new Map(state.docs.map(d => [d.task_id, d]));
    for (const id of [...state.selectedIds]) {
      if (!known.has(id)) state.selectedIds.delete(id);
    }
    const visible = new Set(state.docs.map(d => d.task_id));
    if (state.selectAnchorId && !visible.has(state.selectAnchorId)) {
      state.selectAnchorId = null;
      state.selectRangeBaseline = null;
      state.selectRangeAnchor = null;
    }
  }

  function updateSelectToggleButton() {
    const btn = document.getElementById('toggleLibSelect');
    if (!btn) return;
    btn.classList.toggle('is-active', state.selectMode);
    btn.setAttribute('aria-pressed', String(state.selectMode));
    btn.querySelector('span').textContent = I18n.t(state.selectMode ? '退出多选' : '多选');
  }

  function setSelectLayout(nextLayout) {
    const normalized = nextLayout === 'cards' ? 'cards' : 'rows';
    if (state.selectLayout === normalized) return;
    state.selectLayout = normalized;
    try { localStorage.setItem('foilpage.libSelectLayout.v1', normalized); } catch (_) {}
    syncReaderWorkspaceVisibility();
    renderSelectionBar();
  }

  function setSelectPreviewOpen(open) {
    const next = Boolean(open);
    if (state.selectPreviewOpen === next) return;
    state.selectPreviewOpen = next;
    if (!next) window.TranscriptReplay?.stop();
    if (next && !state.selectedId && state.docs.length) {
      const firstSelected = selectedLibraryDocs()[0] || state.docs[0];
      if (firstSelected) {
        chooseDocument(firstSelected);
        loadReader(firstSelected.task_id, true);
      }
    }
    syncReaderWorkspaceVisibility();
    renderDocs();
    renderSelectionBar();
  }

  function syncReaderWorkspaceVisibility() {
    const lib = document.querySelector('#page-library .lib');
    const toolbar = document.getElementById('readerToolbar');
    const body = document.getElementById('readerBody');
    const previewClose = document.getElementById('libPreviewClose');
    if (lib) {
      lib.classList.toggle('is-selecting', state.selectMode);
      lib.classList.toggle('is-preview-open', state.selectMode && state.selectPreviewOpen);
      if (state.selectMode) lib.dataset.selectLayout = state.selectLayout;
      else delete lib.dataset.selectLayout;
    }
    document.querySelector('#libraryCommands .lib-layout-actions').hidden = !state.selectMode || state.selectPreviewOpen;
    if (toolbar) toolbar.hidden = false;
    if (body) body.hidden = false;
    if (previewClose) previewClose.hidden = !(state.selectMode && state.selectPreviewOpen);
    updateReaderActions();
    updateSelectToggleButton();
    syncFilters();
    renderBatchDock(true);
  }

  function renderSelectionBar() {
    const bar = document.getElementById('libSelectionBar');
    if (!bar) return;
    bar.hidden = !state.selectMode;
    if (!state.selectMode) return;
    const totalVisible = state.docs.length;
    const totalSelected = state.selectedIds.size;
    let visibleSelected = 0;
    for (const doc of state.docs) {
      if (state.selectedIds.has(doc.task_id)) visibleSelected += 1;
    }
    const hiddenSelected = Math.max(0, totalSelected - visibleSelected);
    const countEl = document.getElementById('libSelCount');
    if (countEl) {
      countEl.textContent = I18n.t(`已选 ${totalSelected} 篇`);
      if (!totalSelected) countEl.removeAttribute('title');
    }
    const hiddenPill = document.getElementById('libSelHiddenPill');
    if (hiddenPill) {
      hiddenPill.hidden = hiddenSelected === 0;
      if (hiddenSelected > 0) {
        hiddenPill.textContent = I18n.t(`含筛选外 ${hiddenSelected}`);
      }
    }
    const allChecked = totalVisible > 0 && visibleSelected === totalVisible;
    const allBtn = document.getElementById('libSelAll');
    const invBtn = document.getElementById('libSelInvert');
    const clrBtn = document.getElementById('libSelClear');
    const previewBtn = document.getElementById('libSelPreviewToggle');
    if (allBtn) {
      allBtn.disabled = state.batchBusy || !totalVisible;
      allBtn.textContent = I18n.t(allChecked ? '取消全选' : '全选');
    }
    if (invBtn) invBtn.disabled = state.batchBusy || !totalVisible;
    if (clrBtn) clrBtn.disabled = state.batchBusy || totalSelected === 0;
    if (previewBtn) {
      previewBtn.classList.toggle('is-active', state.selectPreviewOpen);
      previewBtn.setAttribute('aria-pressed', String(state.selectPreviewOpen));
    }
    const layoutToggle = document.getElementById('libSelectLayoutToggle');
    if (layoutToggle) {
      for (const btn of layoutToggle.querySelectorAll('[data-select-layout]')) {
        const active = btn.dataset.selectLayout === state.selectLayout;
        btn.classList.toggle('is-active', active);
        btn.setAttribute('aria-pressed', String(active));
      }
    }
    const qfHost = document.getElementById('libQuickFilters');
    if (qfHost) {
      for (const pill of qfHost.querySelectorAll('[data-quick-filter]')) {
        const key = pill.dataset.quickFilter;
        const active = state.selectQuickFilter === key;
        pill.classList.toggle('is-active', active);
        pill.setAttribute('aria-selected', String(active));
        pill.tabIndex = active ? 0 : -1;
      }
    }
  }

  function syncDocCheck(id) {
    const row = docRows.get(id);
    if (!row) return;
    const checked = state.selectedIds.has(id);
    row.classList.toggle('is-checked', checked);
    const cb = row.querySelector('.doc-check-input');
    if (cb && cb.checked !== checked) cb.checked = checked;
  }

  function syncDocCheckboxes() {
    for (const id of docRows.keys()) syncDocCheck(id);
    renderSelectionBar();
  }

  function patchDocRowsInDom(ids) {
    const list = document.getElementById('docList');
    if (!list || !ids?.length) return;
    const idSet = new Set(ids);
    for (const id of idSet) {
      const row = docRows.get(id);
      if (!row) continue;
      const doc = state.allDocsById.get(id) || state.docs.find(d => d.task_id === id);
      if (!doc) continue;
      setListTitle(row.querySelector('.doc-title'), doc);
      renderDocMetadata(row, doc);
    }
    if (idSet.has(state.selectedId)) syncCatalogInfo();
  }

  function closeBatchPopoverOutsideListener() {
    batchPopoverOutsideAbort?.abort();
    batchPopoverOutsideAbort = null;
  }

  function setBatchPopover(next, { focusInput = false, focusDelete = false, restoreFocus = false } = {}) {
    const prev = state.batchPopover;
    const target = next && next === prev && !focusInput && !focusDelete ? null : (next || null);
    state.batchPopover = target;
    state.batchShowAllPartialTags = false;
    closeBatchPopoverOutsideListener();
    if (target) {
      batchPopoverOutsideAbort = new AbortController();
      const signal = batchPopoverOutsideAbort.signal;
      document.addEventListener('pointerdown', ev => {
        const popover = document.getElementById('libBatchPopover');
        const dock = document.getElementById('libBatchDock');
        if (popover?.contains(ev.target) || dock?.contains(ev.target)) return;
        if (ev.target?.closest?.('.doc-check, .modal, .ctx-menu')) return;
        setBatchPopover(null);
      }, { capture: true, signal });
      document.addEventListener('keydown', ev => {
        if (ev.defaultPrevented || activeMenu || document.querySelector('.modal')) return;
        if (ev.key === 'Escape' && state.selectMode && state.batchPopover) {
          ev.preventDefault();
          ev.stopPropagation();
          setBatchPopover(null, { restoreFocus: true });
        }
      }, { signal });
      const getTriggerBtn = () => {
        const triggerId = state.batchPopover === 'delete' ? 'libDockDeleteBtn'
          : state.batchPopover === 'more' ? 'libDockMoreBtn' : 'libDockTagsBtn';
        return document.getElementById(triggerId);
      };
      const popoverEl = document.getElementById('libBatchPopover');
      popoverEl?.addEventListener('focusout', ev => {
        if (!state.batchPopover || document.querySelector('.modal')) return;
        const nextTarget = ev.relatedTarget;
        if (nextTarget && popoverEl.contains(nextTarget)) return;
        const triggerBtn = getTriggerBtn();
        if (nextTarget && nextTarget === triggerBtn) return;
        if (nextTarget && nextTarget.closest?.('.modal, .ctx-menu')) return;
        if (!nextTarget) {
          requestAnimationFrame(() => {
            if (!state.batchPopover || document.querySelector('.modal')) return;
            const active = document.activeElement;
            if (active && (popoverEl.contains(active) || active === triggerBtn)) return;
            if (!active || active === document.body) return;
            setBatchPopover(null);
          });
          return;
        }
        setBatchPopover(null);
      }, { signal });
      document.addEventListener('focusin', ev => {
        if (!state.batchPopover || document.querySelector('.modal')) return;
        const focusTarget = ev.target;
        if (!focusTarget || focusTarget === document || focusTarget === window) return;
        const activePopover = document.getElementById('libBatchPopover');
        const triggerBtn = getTriggerBtn();
        if (activePopover?.contains(focusTarget) || focusTarget === triggerBtn) return;
        if (focusTarget.closest?.('.modal, .ctx-menu')) return;
        setBatchPopover(null);
      }, { capture: true, signal });
    }
    renderBatchDock(true);
    if (target === 'tags' && focusInput) {
      document.getElementById('libBatchTagInput')?.focus({ preventScroll: true });
    } else if (target === 'delete' && focusDelete) {
      document.getElementById('libBatchDeleteBtn')?.focus({ preventScroll: true });
    } else if (target === 'more') {
      document.querySelector('#libBatchPopover button:enabled')?.focus({preventScroll:true});
    } else if (!target && restoreFocus) {
      const btnId = prev === 'delete' ? 'libDockDeleteBtn' : prev === 'more' ? 'libDockMoreBtn' : 'libDockTagsBtn';
      document.getElementById(btnId)?.focus({ preventScroll: true });
    }
  }

  function enterSelectMode({ initialAnchor = null, skipRender = false } = {}) {
    if (state.selectMode) return;
    LibraryClips.dismiss();
    if (document.querySelector('#page-library.focus-reading')) setFocusReading(false);
    closeContextMenu();
    saveReadingPosition();
    state.selectMode = true;
    state.selectPreviewOpen = false;
    if (!state.selectPreviewOpen) window.TranscriptReplay?.stop();
    state.selectQuickFilter = 'all';
    state.selectAnchorId = initialAnchor;
    state.selectRangeBaseline = null;
    state.selectRangeAnchor = null;
    state.batchPopover = null;
    state.batchShowAllPartialTags = false;
    lastBatchDockKey = '';
    const lib = document.querySelector('#page-library .lib');
    if (lib && !document.getElementById('libList')?.clientWidth) {
      lib.classList.remove('reading');
    }
    syncReaderWorkspaceVisibility();
    renderDocList();
    if (!skipRender) renderBatchDock(true);
  }

  function exitSelectMode(restoreFocus = false) {
    if (!state.selectMode) return;
    const anchor = state.selectAnchorId || [...state.selectedIds].at(-1) || state.selectedId;
    const hadQuickFilter = state.selectQuickFilter !== 'all';
    abortDragSelect();
    closeBatchPopoverOutsideListener();
    state.selectMode = false;
    state.selectPreviewOpen = false;
    state.selectQuickFilter = 'all';
    state.selectedIds.clear();
    state.selectAnchorId = null;
    state.selectRangeBaseline = null;
    state.selectRangeAnchor = null;
    state.batchPopover = null;
    state.batchShowAllPartialTags = false;
    lastBatchDockKey = '';
    if (hadQuickFilter && state.allDocs.length) {
      state.docs = computeMatchingDocs(state.allDocs, state.tagFilter, state.query);
    }
    syncReaderWorkspaceVisibility();
    renderDocList();
    if (restoreFocus) {
      const row = [...document.querySelectorAll('#docList .doc')].find(el => el.dataset.docId === anchor);
      (row?.querySelector('.doc-open') || document.getElementById('toggleLibSelect'))?.focus({ preventScroll: true });
    }
  }

  function toggleLibraryRow(docId, event, fromCheckbox) {
    const rows = state.docs;
    const cur = rows.findIndex(d => d.task_id === docId);
    if (cur < 0) return;
    const beforeSize = state.selectedIds.size;
    const wasSelected = state.selectedIds.has(docId);
    const list = document.getElementById('docList');
    if (list) list.dataset.selectionInput = event?.detail === 0 ? 'keyboard' : 'pointer';
    const anchorIdx = rows.findIndex(d => d.task_id === state.selectAnchorId);
    if (event?.shiftKey && anchorIdx >= 0) {
      if (state.selectRangeAnchor !== state.selectAnchorId || !state.selectRangeBaseline) {
        state.selectRangeAnchor = state.selectAnchorId;
        state.selectRangeBaseline = new Set(state.selectedIds);
      }
      const rangeIds = rows.slice(Math.min(anchorIdx, cur), Math.max(anchorIdx, cur) + 1).map(d => d.task_id);
      const selecting = !fromCheckbox || state.selectRangeBaseline.has(state.selectAnchorId);
      state.selectedIds = new Set(state.selectRangeBaseline);
      rangeIds.forEach(id => selecting ? state.selectedIds.add(id) : state.selectedIds.delete(id));
    } else {
      if (state.selectedIds.has(docId)) state.selectedIds.delete(docId);
      else state.selectedIds.add(docId);
      state.selectAnchorId = docId;
      state.selectRangeBaseline = null;
      state.selectRangeAnchor = null;
    }
    const isNowSelected = state.selectedIds.has(docId);
    if (isNowSelected !== wasSelected || state.selectedIds.size !== beforeSize) {
      window.AppSound?.playCheck(isNowSelected || state.selectedIds.size > beforeSize);
    }
    if (state.selectQuickFilter === 'selected' && !isNowSelected) {
      recomputeVisibleDocsFromCache();
      return;
    }
    if (event?.shiftKey) syncDocCheckboxes();
    else {
      syncDocCheck(docId);
      renderSelectionBar();
    }
    renderBatchDock();
  }

  function selectAllVisibleDocs() {
    if (!state.docs.length) return;
    if (!state.selectMode) enterSelectMode({ skipRender: true });
    const list = document.getElementById('docList');
    if (list) list.dataset.selectionInput = 'keyboard';
    for (const doc of state.docs) state.selectedIds.add(doc.task_id);
    state.selectAnchorId ||= state.docs[0]?.task_id || null;
    state.selectRangeBaseline = null;
    state.selectRangeAnchor = null;
    syncDocCheckboxes();
    renderBatchDock();
  }

  function toggleSelectAllVisibleDocs() {
    if (!state.docs.length) return;
    const allChecked = state.docs.every(d => state.selectedIds.has(d.task_id));
    if (!allChecked) {
      selectAllVisibleDocs();
      return;
    }
    for (const doc of state.docs) state.selectedIds.delete(doc.task_id);
    state.selectRangeBaseline = null;
    state.selectRangeAnchor = null;
    if (state.selectQuickFilter === 'selected' && !state.selectedIds.size) {
      state.selectQuickFilter = 'all';
      recomputeVisibleDocsFromCache();
      renderBatchDock();
      return;
    }
    syncDocCheckboxes();
    renderBatchDock();
  }

  function invertVisibleDocs() {
    if (!state.docs.length) return;
    for (const doc of state.docs) {
      if (state.selectedIds.has(doc.task_id)) state.selectedIds.delete(doc.task_id);
      else state.selectedIds.add(doc.task_id);
    }
    state.selectRangeBaseline = null;
    state.selectRangeAnchor = null;
    if (state.selectQuickFilter === 'selected') {
      recomputeVisibleDocsFromCache();
      renderBatchDock();
      return;
    }
    syncDocCheckboxes();
    renderBatchDock();
  }

  function clearLibrarySelection() {
    state.selectedIds.clear();
    state.selectAnchorId = null;
    state.selectRangeBaseline = null;
    state.selectRangeAnchor = null;
    if (state.batchPopover) setBatchPopover(null);
    if (state.selectQuickFilter === 'selected') {
      state.selectQuickFilter = 'all';
      recomputeVisibleDocsFromCache();
      renderBatchDock();
      return;
    }
    syncDocCheckboxes();
    renderBatchDock();
  }

  function handleLibrarySelectionKeydown(event) {
    if (event.defaultPrevented || LibraryReview.active || activeMenu || document.querySelector('.modal')) return;
    if (event.key === 'Escape' && !state.selectMode && !state.editing && !event.target.closest('textarea, input, select')) {
      const filter = document.getElementById('libFilterToggle');
      if (document.querySelector('#page-library.focus-reading')) {
        event.preventDefault(); setFocusReading(false);
      } else if (filter.getAttribute('aria-expanded') === 'true') {
        event.preventDefault(); filter.click(); filter.focus();
      }
      return;
    }
    if (event.key === 'Escape' && state.selectMode && state.batchPopover) {
      event.preventDefault();
      event.stopPropagation();
      setBatchPopover(null, { restoreFocus: true });
      return;
    }
    if (event.target.isContentEditable || event.target.closest('textarea,select,input:not([type="checkbox"])')) return;
    if (event.key === 'Escape' && state.selectMode) {
      event.preventDefault();
      event.stopPropagation();
      if (state.selectPreviewOpen) setSelectPreviewOpen(false);
      else exitSelectMode(true);
    } else if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === 'a'
        && (event.target.closest('#docList') || state.selectMode)) {
      event.preventDefault();
      discardBefore(() => selectAllVisibleDocs());
    } else if (state.selectMode && (event.key === 'Delete' || event.key === 'Backspace') && state.selectedIds.size > 0) {
      event.preventDefault();
      if (state.batchPopover === 'delete') runBatchDeleteFromLibrary();
      else setBatchPopover('delete', { focusDelete: true });
    } else if (state.selectMode && event.key === ' ' && event.target.closest('#docList .doc-open')) {
      const row = event.target.closest('.doc');
      if (row?.dataset.docId) {
        event.preventDefault();
        toggleLibraryRow(row.dataset.docId, event, false);
      }
    } else if (state.selectMode && (event.key === 'ArrowDown' || event.key === 'ArrowUp') && event.target.closest('#docList')) {
      const list = document.getElementById('docList');
      const rows = [...(list?.querySelectorAll('.doc') || [])];
      const curRow = event.target.closest('.doc');
      const curIdx = rows.indexOf(curRow);
      if (curIdx >= 0) {
        const nextIdx = Math.max(0, Math.min(rows.length - 1, curIdx + (event.key === 'ArrowDown' ? 1 : -1)));
        if (nextIdx !== curIdx) {
          event.preventDefault();
          const nextRow = rows[nextIdx];
          const selector = event.target.classList.contains('doc-check-input') ? '.doc-check-input' : '.doc-open';
          nextRow.querySelector(selector)?.focus();
          nextRow.scrollIntoView({ block: 'nearest' });
          const nextDoc = state.docs[nextIdx];
          if (nextDoc && state.selectPreviewOpen) previewDocumentInSelectMode(nextDoc, nextRow, { openNarrowReader: false, ensureOpen: true });
        }
      }
    }
  }

  function pickBatchEditingLevel(onPick) {
    const mask = openModal(
      '选择整理力度',
      '<div class="task-action-list" id="libEditingLevelList"></div>',
      '<button class="btn ghost" id="dlgCancel" type="button">取消</button>',
    );
    const list = mask.querySelector('#libEditingLevelList');
    BATCH_EDITING_LEVELS.forEach(item => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'btn ghost small';
      btn.textContent = I18n.t(item.label);
      btn.onclick = () => { closeModal(); onPick(item.value); };
      list.appendChild(btn);
    });
    mask.querySelector('#dlgCancel').onclick = closeModal;
  }

  function applyOptimisticTagsToMemory(ids, { addTags = [], removeTags = [], replaceTags = null }) {
    const removeSet = new Set(removeTags);
    const affectedActive = state.activeDoc && ids.includes(state.activeDoc.task_id);
    for (const id of ids) {
      const targets = new Set();
      const cached = state.allDocsById.get(id);
      if (cached) targets.add(cached);
      const listed = state.docs.find(d => d.task_id === id);
      if (listed) targets.add(listed);
      if (state.activeDoc?.task_id === id) targets.add(state.activeDoc);
      if (!targets.size) continue;
      const baseDoc = cached || listed || state.activeDoc;
      let next;
      if (replaceTags !== null) {
        next = [...new Set(replaceTags)];
      } else {
        next = (baseDoc.tags || []).filter(t => !removeSet.has(t));
        for (const t of addTags) if (!next.includes(t)) next.push(t);
      }
      for (const obj of targets) obj.tags = [...next];
    }
    patchDocRowsInDom(ids);
    if (affectedActive) renderTagEditor();
  }

  function reconcileServerTags(mergedMap) {
    const updatedIds = Object.keys(mergedMap);
    if (!updatedIds.length) return;
    let affectedActive = false;
    for (const id of updatedIds) {
      const next = mergedMap[id];
      const cached = state.allDocsById.get(id);
      if (cached) cached.tags = [...next];
      const listed = state.docs.find(d => d.task_id === id);
      if (listed && listed !== cached) listed.tags = [...next];
      if (state.activeDoc?.task_id === id) {
        state.activeDoc.tags = [...next];
        affectedActive = true;
      }
    }
    patchDocRowsInDom(updatedIds);
    if (affectedActive) renderTagEditor();
  }

  function enqueueBatchTagUpdate({ addTags = [], removeTags = [], replaceTags = null } = {}) {
    const ids = [...state.selectedIds];
    if (!ids.length || typeof AppApi.batchUpdateTags !== 'function') return;
    clearTimeout(tagQueueStatusTimer);
    tagQueueStatusTimer = null;
    applyOptimisticTagsToMemory(ids, { addTags, removeTags, replaceTags });
    tagQueueStatus = 'saving';
    renderBatchDock(true);
    tagMutationQueue.push({ ids, addTags, removeTags, replaceTags });
    processTagMutationQueue();
  }

  async function processTagMutationQueue() {
    if (tagMutationProcessing) return;
    tagMutationProcessing = true;
    let hadError = false;
    try {
      while (tagMutationQueue.length) {
        const op = tagMutationQueue.shift();
        const mergedMap = {};
        for (let offset = 0; offset < op.ids.length; offset += 500) {
          const chunk = op.ids.slice(offset, offset + 500);
          const res = await AppApi.batchUpdateTags(chunk, op.addTags, op.removeTags, op.replaceTags);
          if (!res?.ok) throw new Error(res?.error || '批量编辑标签失败');
          if (res.tags_by_id && typeof res.tags_by_id === 'object') {
            Object.assign(mergedMap, res.tags_by_id);
          }
        }
        if (tagMutationQueue.length === 0) {
          reconcileServerTags(mergedMap);
        }
      }
    } catch (error) {
      hadError = true;
      tagMutationQueue = [];
      tagQueueStatus = 'error';
      toast(error?.message || '批量编辑标签失败，请重试', 'error');
      loadDocs(true);
    } finally {
      tagMutationProcessing = false;
      if (tagMutationQueue.length) {
        processTagMutationQueue();
        return;
      }
      if (!hadError) {
        tagQueueStatus = 'saved';
        clearTimeout(tagQueueStatusTimer);
        tagQueueStatusTimer = setTimeout(() => {
          if (tagQueueStatus === 'saved') {
            tagQueueStatus = '';
            renderBatchDock(true);
          }
        }, 1800);
        clearTimeout(tagIndexDebounceTimer);
        tagIndexDebounceTimer = setTimeout(() => { loadTagIndex(); }, 350);
      }
      renderBatchDock(true);
    }
  }

  async function runBatchClearDoubts() {
    const ids = [...state.selectedIds];
    if (!ids.length || state.batchBusy || typeof AppApi.batchClearDoubts !== 'function') return;
    state.batchBusy = true;
    renderSelectionBar();
    renderBatchDock(true);
    try {
      let updated = 0, stripped = 0, skipped = 0;
      for (let offset = 0; offset < ids.length; offset += 500) {
        const chunk = ids.slice(offset, offset + 500);
        const res = await AppApi.batchClearDoubts(chunk);
        if (!res?.ok) throw new Error(res?.error || '批量消除存疑失败');
        updated += Number(res.updated) || 0;
        stripped += Number(res.stripped) || 0;
        skipped += Number(res.skipped) || 0;
      }
      if (!updated && !stripped) {
        toast('所选文稿当前没有待处理的存疑项或文末存疑清单');
      } else {
        const parts = [];
        if (updated > 0) parts.push(`已处理 ${updated} 篇文稿`);
        if (stripped > 0) parts.push(`清除 ${stripped} 份文末存疑清单`);
        if (skipped > 0) parts.push(`跳过 ${skipped} 篇处理中文稿`);
        toast(parts.join('，'), 'success');
      }
      await loadDocs(true);
      if (state.selectedId && ids.includes(state.selectedId) && state.readerReady && !state.editing) {
        loadReader(state.selectedId, false);
      }
    } catch (error) {
      toast(error?.message || '批量消除存疑失败，请重试', 'error');
    } finally {
      state.batchBusy = false;
      renderSelectionBar();
      renderBatchDock(true);
    }
  }

  function reviewFlaggedDocuments() {
    const docs = state.allDocs.filter(d => d.status === 'done' && hasDocDoubt(d));
    if (!docs.length || batchAgentStarting || state.batchAgentReceipt?.running) return;
    const mask = openModal(
      'AI 重整存疑文稿',
      '<div id="libReorgList"></div>',
      `<button type="button" class="btn ghost" id="libReorgToggle"></button>
       <button type="button" class="btn ghost" id="dlgCancel" autofocus>取消</button>
       <button type="button" class="btn primary" id="libReorgConfirm" aria-live="polite"></button>`,
    );
    const list = mask.querySelector('#libReorgList');
    const toggle = mask.querySelector('#libReorgToggle');
    const confirm = mask.querySelector('#libReorgConfirm');
    // Keep the scope tied to the documents shown, even if the list refreshes.
    const boxes = docs.map(doc => {
      const row = document.createElement('label');
      row.innerHTML = '<input type="checkbox" checked><span data-i18n-skip></span><span></span>';
      row.children[1].textContent = doc.title || doc.task_id;
      row.children[2].textContent = I18n.t(doc.agent_fidelity_fallback ? '保真降级' : doc.asr_low_confidence ? '低置信度' : '核验存疑');
      list.append(row);
      return row.firstElementChild;
    });
    const update = () => {
      const count = boxes.filter(box => box.checked).length;
      toggle.textContent = I18n.t(count === boxes.length ? '取消全选' : '全选');
      confirm.textContent = I18n.t(`重整 ${count} 篇`);
      confirm.disabled = count === 0;
    };
    toggle.onclick = () => {
      const select = boxes.some(box => !box.checked);
      boxes.forEach(box => { box.checked = select; });
      update();
    };
    list.onchange = update;
    mask.querySelector('#dlgCancel').onclick = closeModal;
    confirm.onclick = () => {
      if (!mask.isConnected || batchAgentStarting || state.batchAgentReceipt?.running) return;
      const ids = docs.filter((_, i) => boxes[i].checked).map(doc => doc.task_id);
      closeModal();
      startLibraryBatchAgent(ids, '');
    };
    update();
  }

  async function startLibraryBatchAgent(ids, level) {
    if (batchAgentStarting || !ids.length) return;
    batchAgentStarting = true;
    renderBatchDock(true);
    try {
      const result = await AppApi.batchAgentTranslate(ids, level);
      if (!result?.ok) throw new Error(result?.error || '批量整理启动失败');
      clearTimeout(batchAgentTimer); batchAgentTimer = null;
      batchAgentFailures = 0;
      state.batchAgentReceipt = {
        runId: result.run_id || '',
        taskIds: ids.slice(),
        running: true,
        done: 0,
        skipped: 0,
        failed: 0,
        errors: [],
        failedIds: [],
        message: `正在整理 ${result.count || ids.length} 篇文稿…`,
      };
      toast(`已开始批量 AI 整理（${result.count || ids.length} 篇）`);
      renderBatchDock(true);
      pollLibraryBatchAgent();
    } catch (error) {
      toast(error?.message || '批量整理启动失败', 'error');
    } finally {
      batchAgentStarting = false;
      renderBatchDock(true);
    }
  }

  async function pollLibraryBatchAgent() {
    if (batchAgentChecking || !state.batchAgentReceipt?.running) return;
    if (AppState.currentView !== 'library' || document.hidden) {
      clearTimeout(batchAgentTimer); batchAgentTimer = null;
      return;
    }
    clearTimeout(batchAgentTimer); batchAgentTimer = null;
    batchAgentChecking = true;
    const receipt = state.batchAgentReceipt;
    try {
      const status = await AppApi.batchAgentStatus();
      if (state.batchAgentReceipt?.runId !== receipt.runId) return;
      batchAgentFailures = 0;
      if (!status || (receipt.runId && status.run_id && status.run_id !== receipt.runId)) {
        state.batchAgentReceipt = { ...receipt, running: false, queryFailed: false, message: '该批次的进度已更新，请查看文稿列表。' };
        renderBatchDock(true);
        return;
      }
      state.batchAgentReceipt = {
        ...receipt,
        running: status.running === true,
        queryFailed: false,
        done: Number(status.done) || 0,
        skipped: Number(status.skipped) || 0,
        failed: Number(status.failed) || 0,
        message: status.message || '',
        errors: Array.isArray(status.errors) ? status.errors : [],
        failedIds: (Array.isArray(status.failed_ids) ? status.failed_ids : []).filter(id => receipt.taskIds.includes(id)),
      };
      renderBatchDock(true);
      if (status.running) {
        if (AppState.currentView === 'library' && !document.hidden) {
          clearTimeout(batchAgentTimer);
          batchAgentTimer = setTimeout(pollLibraryBatchAgent, 2500);
        }
      } else {
        await loadDocs(true);
      }
    } catch (_) {
      if (state.batchAgentReceipt?.runId === receipt.runId) {
        batchAgentFailures += 1;
        if (batchAgentFailures >= 10) {
          state.batchAgentReceipt = {
            ...receipt,
            running: false,
            queryFailed: true,
            message: '连续获取进度失败，请稍后重试',
          };
          renderBatchDock(true);
          toast('连续获取批量整理进度失败，请稍后重试', 'error');
        } else if (AppState.currentView === 'library' && !document.hidden) {
          clearTimeout(batchAgentTimer);
          batchAgentTimer = setTimeout(pollLibraryBatchAgent, Math.min(10000, 3000 + batchAgentFailures * 1000));
        }
      }
    } finally {
      batchAgentChecking = false;
    }
  }

  function showBatchRetranscribeDialog(docs) {
    const eligible = docs.filter(d => hasSource(d));
    if (!eligible.length) {
      toast('所选文稿均缺少本机源文件，无法重新转写', 'error');
      return;
    }
    retranscribeDialog(eligible, docs.length - eligible.length, true);
  }

  function batchDeleteScopeCopy(scope, count, recycle) {
    const mode = recycle ? '（移入回收站）' : '（永久删除，不可恢复）';
    if (scope === 'videos') {
      return `仅删除选中的 ${count} 篇文稿对应的托管原视频？文稿正文与任务记录完整保留，手动导入的外部文件不受影响${mode}。`;
    }
    if (scope === 'files') {
      return `删除选中的 ${count} 篇文稿及其关联的托管下载视频？任务记录与手动导入的外部源文件保留${mode}。`;
    }
    if (scope === 'all') {
      return `删除选中的 ${count} 篇文稿、关联托管视频并移除任务记录？手动导入的外部源文件保留${mode}。`;
    }
    return `仅删除选中的 ${count} 篇文稿正文（原稿、整理稿、译文与精简稿）？原视频与任务记录完整保留${mode}。`;
  }

  function runBatchDeleteFromLibrary() {
    const ids = [...state.selectedIds];
    if (!ids.length || state.batchBusy) return;
    if (state.editing && ids.includes(state.selectedId)) {
      toast('请先保存或取消当前文稿的修改', 'error');
      return;
    }
    const scope = state.batchDeleteScope || 'texts';
    const recycle = AppState.settings?.delete_to_recycle_bin !== false;
    ConfirmDelete.run({
      message: batchDeleteScopeCopy(scope, ids.length, recycle),
      onConfirm: async () => {
        state.batchBusy = true;
        renderSelectionBar();
        renderBatchDock(true);
        try {
          const removedIds = [];
          let skippedCount = 0;
          let freedBytes = 0;
          let allOk = true;
          let lastError = '';
          for (let offset = 0; offset < ids.length; offset += 500) {
            const chunk = ids.slice(offset, offset + 500);
            const res = scope === 'texts'
              ? await AppApi.deleteTexts(chunk)
              : scope === 'videos'
                ? await AppApi.deleteTaskVideos(chunk)
                : await AppApi.deleteLibraryItems(chunk, scope === 'all');
            if (Array.isArray(res?.removed)) removedIds.push(...res.removed);
            if (Number.isFinite(Number(res?.skipped))) skippedCount += Number(res.skipped);
            if (Number.isFinite(Number(res?.freed_bytes))) freedBytes += Number(res.freed_bytes);
            if (!res?.ok) {
              allOk = false;
              if (res?.error) lastError = res.error;
            }
          }
          const removedSet = new Set(removedIds.map(id => String(id).startsWith('job:') ? String(id) : `job:${id}`));
          if (scope === 'videos') {
            if (!removedIds.length) {
              toast(lastError || '所选文稿没有可删除的托管下载视频（外部导入或已删除）');
            } else {
              const freedText = freedBytes > 0 ? `，释放 ${formatLibBytes(freedBytes)}` : '';
              toast(skippedCount > 0
                ? `已删除 ${removedIds.length} 个托管视频${freedText}，跳过 ${skippedCount} 篇（文稿已保留）`
                : `已删除 ${removedIds.length} 个托管视频${freedText}（文稿已保留）`, 'success');
              for (const rid of removedSet) state.selectedIds.delete(rid);
            }
          } else {
            const removed = removedIds.length;
            const failed = ids.length - removed;
            if (!allOk && !removed) {
              toast(lastError || '批量清理失败，请重试', 'error');
            } else if (!allOk || failed > 0) {
              for (const rid of removedSet) state.selectedIds.delete(rid);
              toast(`已清理 ${removed} 篇，仍有 ${failed} 篇未能处理。${lastError || ''}`, 'error');
            } else {
              state.selectedIds.clear();
              toast(`已清理 ${removed} 篇文稿`, 'success');
            }
            if (state.selectedId && removedSet.has(state.selectedId)) {
              state.activeDoc = null;
              state.selectedId = null;
              state.readerReady = false;
              state.readerText = '';
            }
          }
          setBatchPopover(null);
          await loadTagIndex();
          await loadDocs(false, true);
        } catch (error) {
          toast(error?.message || '批量清理失败，请重试', 'error');
        } finally {
          state.batchBusy = false;
          renderSelectionBar();
          renderBatchDock(true);
        }
      },
    });
  }

  function renderBatchReceipt(receiptBox) {
    const receipt = state.batchAgentReceipt;
    if (!receiptBox) return;
    if (!receipt) {
      receiptBox.hidden = true;
      receiptBox.innerHTML = '';
      return;
    }
    receiptBox.hidden = false;
    const summary = receipt.running
      ? (receipt.message || `正在整理 ${receipt.taskIds.length} 篇文稿…`)
      : receipt.queryFailed
        ? (receipt.message || '连续获取进度失败，请稍后重试')
        : `批量整理结束：成功 ${receipt.done || 0}，跳过 ${receipt.skipped || 0}，失败 ${receipt.failed || 0}`;
    const textEl = document.createElement('span');
    textEl.className = 'lib-batch-receipt-text';
    textEl.setAttribute('role', 'status');
    textEl.textContent = summary;
    receiptBox.replaceChildren(textEl);
    if (receipt.queryFailed) {
      const retryPollBtn = document.createElement('button');
      retryPollBtn.type = 'button';
      retryPollBtn.className = 'btn ghost tiny';
      retryPollBtn.textContent = I18n.t('重新查询进度');
      retryPollBtn.onclick = () => {
        batchAgentFailures = 0;
        state.batchAgentReceipt = { ...receipt, running: true, queryFailed: false, message: `正在整理 ${receipt.taskIds.length} 篇文稿…` };
        renderBatchDock(true);
        pollLibraryBatchAgent();
      };
      receiptBox.append(retryPollBtn);
    }
    if (!receipt.running && receipt.failedIds?.length) {
      const retryBtn = document.createElement('button');
      retryBtn.type = 'button';
      retryBtn.className = 'btn ghost tiny';
      retryBtn.textContent = I18n.t(`重试失败项（${receipt.failedIds.length}）`);
      retryBtn.onclick = () => pickBatchEditingLevel(level => startLibraryBatchAgent([...receipt.failedIds], level));
      receiptBox.append(retryBtn);
    }
    if (!receipt.running) {
      const dismissBtn = document.createElement('button');
      dismissBtn.type = 'button';
      dismissBtn.className = 'btn ghost tiny';
      dismissBtn.textContent = I18n.t('关闭');
      dismissBtn.onclick = () => { state.batchAgentReceipt = null; renderBatchDock(true); };
      receiptBox.append(dismissBtn);
    }
  }

  function renderBatchPopover(popover, selected) {
    if (!popover) return;
    const mode = state.selectMode && selected.length ? state.batchPopover : null;
    if (!mode) {
      popover.hidden = true;
      popover.innerHTML = '';
      return;
    }
    const oldInput = popover.querySelector('#libBatchTagInput');
    const draftTagInput = oldInput ? oldInput.value : '';
    const keepInputFocus = oldInput && document.activeElement === oldInput;
    const selStart = keepInputFocus ? oldInput.selectionStart : null;
    const selEnd = keepInputFocus ? oldInput.selectionEnd : null;
    const total = selected.length;
    popover.hidden = false;
    popover.dataset.popover = mode;

    if (mode === 'more') {
      const sourceCount = selected.filter(hasSource).length;
      const doubtCount = selected.filter(hasDocDoubt).length;
      popover.innerHTML = `
        <button class="dock-btn" id="libBatchSynthesizeBtn" type="button"${state.batchBusy || total < 2 || total > 10 ? ' disabled' : ''} title="${I18n.t(total < 2 || total > 10 ? '请选择 2–10 篇文稿进行跨篇联合提炼' : `对所选 ${total} 篇执行跨篇对比、选题素材卡或跨篇问答`)}">${ICONS.spark}<span>${I18n.t('联合提炼')}</span></button>
        <button class="dock-btn" id="libBatchClearDoubtsBtn" type="button"${state.batchBusy ? ' disabled' : ''} title="${I18n.t(doubtCount ? `一键消除 ${doubtCount} 篇存疑` : '批量清除文末存疑清单')}">${ICONS.verify}<span>${I18n.t(doubtCount ? `消存疑 (${doubtCount})` : '清存疑')}</span></button>
        <button class="dock-btn" id="libBatchArchiveBtn" type="button"${state.batchBusy ? ' disabled' : ''} title="${I18n.t(`将所选 ${total} 篇批量归档到语料目录`)}">${ICONS.folder}<span>${I18n.t('归档语料')}</span></button>
        <button class="dock-btn" id="libBatchRetranscribeBtn" type="button"${state.batchBusy || !sourceCount ? ' disabled' : ''} title="${I18n.t(sourceCount ? `批量重新转写（${sourceCount} 篇含源文件）` : '所选文稿均缺少本机源文件')}">${AppIcons('retry')}<span>${I18n.t('重转写')}</span></button>`;
      popover.querySelector('#libBatchSynthesizeBtn').onclick = () => {
        setBatchPopover(null);
        openBatchSynthesisModal(selected);
      };
      popover.querySelector('#libBatchClearDoubtsBtn').onclick = () => {
        setBatchPopover(null);
        runBatchClearDoubts();
      };
      popover.querySelector('#libBatchArchiveBtn').onclick = () => {
        setBatchPopover(null);
        runBatchArchiveCorpus(selected.map(d => d.task_id));
      };
      popover.querySelector('#libBatchRetranscribeBtn').onclick = () => {
        setBatchPopover(null);
        showBatchRetranscribeDialog(selected);
      };
      return;
    }
    if (mode === 'tags') {
      const tagCounts = new Map();
      for (const doc of selected) {
        for (const tag of (doc.tags || [])) {
          tagCounts.set(tag, (tagCounts.get(tag) || 0) + 1);
        }
      }
      const sharedTags = [...tagCounts.entries()].filter(([, c]) => c === total).map(([t]) => t);
      const partialTags = [...tagCounts.entries()].filter(([, c]) => c < total).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
      const sharedSet = new Set(sharedTags);
      const suggestions = state.batchTagIndex
        .map(item => item.tag)
        .filter(tag => tag && !sharedSet.has(tag))
        .slice(0, 8);
      const statusText = tagQueueStatus === 'saving' ? I18n.t('保存中…')
        : tagQueueStatus === 'saved' ? I18n.t('已保存')
        : tagQueueStatus === 'error' ? I18n.t('保存失败')
        : I18n.t('不改排序');

      popover.innerHTML = `
        <div class="lib-pop-head">
          <span class="lib-pop-title">${I18n.t(`批量标签（已选 ${total} 篇）`)}</span>
          <div class="lib-pop-head-right">
            <span class="lib-pop-status${tagQueueStatus ? ' is-' + tagQueueStatus : ''}" role="status">${statusText}</span>
            <button class="icon-btn lib-pop-close" type="button" aria-label="关闭">${ICONS.close}</button>
          </div>
        </div>
        <div class="lib-batch-tag-compose">
          <input id="libBatchTagInput" class="ctrl lib-batch-tag-input" type="text" placeholder="${I18n.t('输入标签，逗号或顿号分隔，回车添加')}" aria-label="批量标签输入" spellcheck="false">
          <button class="btn primary small" id="libBatchTagAdd" type="button">${I18n.t('添加')}</button>
          <button class="btn ghost small" id="libBatchTagReplace" type="button">${I18n.t('替换')}</button>
        </div>
        <div class="lib-batch-tag-suggest" id="libBatchTagSuggest"${suggestions.length ? '' : ' hidden'}></div>
        <div class="lib-batch-tag-matrix" id="libBatchTagMatrix"></div>`;

      popover.querySelector('.lib-pop-close').onclick = () => setBatchPopover(null, { restoreFocus: true });

      const suggestBox = popover.querySelector('#libBatchTagSuggest');
      if (suggestions.length) {
        const label = document.createElement('span');
        label.className = 'lib-batch-suggest-label';
        label.textContent = I18n.t('常用：');
        suggestBox.append(label);
        suggestions.forEach(tag => {
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'lib-batch-suggest-chip';
          btn.dataset.i18nSkip = '';
          btn.textContent = '+ ' + tag;
          btn.title = I18n.t(`批量添加标签「${tag}」`);
          btn.onclick = () => enqueueBatchTagUpdate({ addTags: [tag] });
          suggestBox.append(btn);
        });
      }

      const matrix = popover.querySelector('#libBatchTagMatrix');
      if (!sharedTags.length && !partialTags.length) {
        const none = document.createElement('span');
        none.className = 'lib-batch-tag-none';
        none.textContent = I18n.t('所选文稿暂无标签');
        matrix.append(none);
      } else {
        sharedTags.forEach(tag => {
          const pill = document.createElement('span');
          pill.className = 'tag tag-editable lib-batch-tag-shared';
          const txt = document.createElement('span');
          txt.dataset.i18nSkip = '';
          txt.textContent = tag;
          const rm = document.createElement('button');
          rm.type = 'button';
          rm.className = 'tag-x';
          rm.title = I18n.t(`从全部 ${total} 篇移除「${tag}」`);
          rm.setAttribute('aria-label', `从全部所选移除标签 ${tag}`);
          rm.textContent = '×';
          rm.onclick = () => enqueueBatchTagUpdate({ removeTags: [tag] });
          pill.append(txt, rm);
          matrix.append(pill);
        });
        const partialLimit = 8;
        const shownPartial = state.batchShowAllPartialTags ? partialTags : partialTags.slice(0, partialLimit);
        shownPartial.forEach(([tag, count]) => {
          const pill = document.createElement('span');
          pill.className = 'tag tag-editable lib-batch-tag-partial';
          const txt = document.createElement('span');
          txt.dataset.i18nSkip = '';
          txt.textContent = tag;
          const badge = document.createElement('span');
          badge.className = 'lib-batch-tag-ratio';
          badge.textContent = `${count}/${total}`;
          const addBtn = document.createElement('button');
          addBtn.type = 'button';
          addBtn.className = 'tag-x lib-batch-tag-promote';
          addBtn.title = I18n.t(`补齐「${tag}」到全部 ${total} 篇`);
          addBtn.setAttribute('aria-label', `将标签 ${tag} 应用到全部所选`);
          addBtn.textContent = '+';
          addBtn.onclick = () => enqueueBatchTagUpdate({ addTags: [tag] });
          const rm = document.createElement('button');
          rm.type = 'button';
          rm.className = 'tag-x';
          rm.title = I18n.t(`从这 ${count} 篇移除「${tag}」`);
          rm.setAttribute('aria-label', `从所选移除标签 ${tag}`);
          rm.textContent = '×';
          rm.onclick = () => enqueueBatchTagUpdate({ removeTags: [tag] });
          pill.append(txt, badge, addBtn, rm);
          matrix.append(pill);
        });
        if (partialTags.length > partialLimit) {
          const moreBtn = document.createElement('button');
          moreBtn.type = 'button';
          moreBtn.className = 'lib-batch-chip-toggle';
          moreBtn.id = 'libBatchTogglePartialTags';
          moreBtn.textContent = state.batchShowAllPartialTags
            ? I18n.t('收起部分标签')
            : I18n.t(`展开其余 ${partialTags.length - partialLimit} 个`);
          moreBtn.onclick = () => {
            state.batchShowAllPartialTags = !state.batchShowAllPartialTags;
            renderBatchDock(true);
          };
          matrix.append(moreBtn);
        }
      }

      const tagInput = popover.querySelector('#libBatchTagInput');
      if (draftTagInput) tagInput.value = draftTagInput;
      if (keepInputFocus) {
        tagInput.focus({ preventScroll: true });
        if (selStart !== null && selEnd !== null) {
          try { tagInput.setSelectionRange(selStart, selEnd); } catch (_) {}
        }
      }
      const parseInputTags = () => tagInput.value.split(/[,，、;；]/).map(v => v.trim()).filter(Boolean);
      const submitAddTags = () => {
        const next = parseInputTags();
        if (!next.length) { toast('请先输入至少一个标签', 'error'); tagInput.focus(); return; }
        tagInput.value = '';
        enqueueBatchTagUpdate({ addTags: next });
        document.getElementById('libBatchTagInput')?.focus({ preventScroll: true });
      };
      tagInput.onkeydown = e => {
        if (window.isImeEnter?.(e)) return;
        if (e.key === 'Escape') {
          e.preventDefault(); e.stopPropagation();
          setBatchPopover(null, { restoreFocus: true });
          return;
        }
        if (e.key === 'Enter') {
          e.preventDefault();
          submitAddTags();
        }
      };
      popover.querySelector('#libBatchTagAdd').onclick = submitAddTags;
      popover.querySelector('#libBatchTagReplace').onclick = () => {
        const next = parseInputTags();
        const msg = next.length
          ? `将选中的 ${total} 篇文稿的标签全部替换为「${next.join('、')}」？原有其他标签会被覆盖。`
          : `清空选中的 ${total} 篇文稿的全部标签？`;
        ConfirmDelete.run({
          message: msg,
          onConfirm: () => { tagInput.value = ''; enqueueBatchTagUpdate({ replaceTags: next }); },
        });
      };
      return;
    }

    if (mode === 'delete') {
      const recycle = AppState.settings?.delete_to_recycle_bin !== false;
      const scopeNotes = {
        texts: '删除文稿正文（原稿、整理稿、译文与精简稿），原视频与任务记录保留。',
        videos: '仅删除关联的托管下载视频，文稿与任务记录保留；外部导入文件不受影响。',
        files: '删除文稿及关联的托管下载视频，保留任务记录与外部导入文件。',
        all: '删除文稿、托管下载视频并移除任务记录；外部导入文件不受影响。',
      };
      popover.innerHTML = `
        <div class="lib-pop-head">
          <span class="lib-pop-title">${I18n.t(`批量清理（已选 ${total} 篇）`)}</span>
          <div class="lib-pop-head-right">
            <span class="lib-pop-status">${I18n.t(recycle ? '优先移入系统回收站' : '当前为永久删除模式')}</span>
            <button class="icon-btn lib-pop-close" type="button" aria-label="关闭">${ICONS.close}</button>
          </div>
        </div>
        <div class="lib-batch-scopes" id="libBatchScopes" role="radiogroup" aria-label="批量清理范围">
          <button class="seg${state.batchDeleteScope === 'texts' ? ' active' : ''}" type="button" role="radio" aria-checked="${state.batchDeleteScope === 'texts'}" tabindex="${state.batchDeleteScope === 'texts' ? '0' : '-1'}" data-scope="texts">${I18n.t('仅删文稿')}</button>
          <button class="seg${state.batchDeleteScope === 'videos' ? ' active' : ''}" type="button" role="radio" aria-checked="${state.batchDeleteScope === 'videos'}" tabindex="${state.batchDeleteScope === 'videos' ? '0' : '-1'}" data-scope="videos">${I18n.t('仅删原视频')}</button>
          <button class="seg${state.batchDeleteScope === 'files' ? ' active' : ''}" type="button" role="radio" aria-checked="${state.batchDeleteScope === 'files'}" tabindex="${state.batchDeleteScope === 'files' ? '0' : '-1'}" data-scope="files">${I18n.t('删文稿和视频')}</button>
          <button class="seg${state.batchDeleteScope === 'all' ? ' active' : ''}" type="button" role="radio" aria-checked="${state.batchDeleteScope === 'all'}" tabindex="${state.batchDeleteScope === 'all' ? '0' : '-1'}" data-scope="all">${I18n.t('彻底删除')}</button>
        </div>
        <div class="lib-batch-danger-foot">
          <p class="lib-batch-scope-note">${I18n.t(scopeNotes[state.batchDeleteScope] || scopeNotes.texts)}</p>
          <button class="btn danger small" id="libBatchDeleteBtn" type="button"${state.batchBusy ? ' disabled' : ''}>${I18n.t(`执行清理（${total} 篇）`)}</button>
        </div>`;
      popover.querySelector('.lib-pop-close').onclick = () => setBatchPopover(null, { restoreFocus: true });
      const scopesHost = popover.querySelector('#libBatchScopes');
      const selectDeleteScope = (nextScope, keepFocus = false) => {
        if (state.batchBusy) return;
        state.batchDeleteScope = nextScope || 'texts';
        renderBatchDock(true);
        if (keepFocus) {
          document.querySelector(`#libBatchScopes [data-scope="${state.batchDeleteScope}"]`)?.focus({ preventScroll: true });
        }
      };
      scopesHost.querySelectorAll('[data-scope]').forEach(btn => {
        btn.onclick = () => selectDeleteScope(btn.dataset.scope, false);
      });
      window.bindRovingKeys?.(scopesHost, '[role="radio"]', btn => selectDeleteScope(btn.dataset.scope, true));
      popover.querySelector('#libBatchDeleteBtn').onclick = () => runBatchDeleteFromLibrary();
    }
  }

  function renderBatchDock(force = false) {
    const wrap = document.getElementById('libBatchDockWrap');
    const dock = document.getElementById('libBatchDock');
    const popover = document.getElementById('libBatchPopover');
    const receiptBox = document.getElementById('libBatchReceipt');
    const lib = document.querySelector('#page-library .lib');
    if (!wrap || !dock) return;

    const selected = state.selectMode ? selectedLibraryDocs() : [];
    const hasReceipt = Boolean(state.batchAgentReceipt);
    const showDock = state.selectMode && selected.length > 0;
    document.getElementById('openLibraryCleaner').hidden = !state.selectMode || showDock;
    const showWrap = showDock || hasReceipt;

    wrap.hidden = !showWrap;
    if (lib) lib.classList.toggle('has-batch-dock', showWrap);
    renderBatchReceipt(receiptBox);

    if (!showDock) {
      dock.hidden = true;
      dock.innerHTML = '';
      if (state.batchPopover) {
        state.batchPopover = null;
        closeBatchPopoverOutsideListener();
      }
      if (popover) { popover.hidden = true; popover.innerHTML = ''; }
      lastBatchDockKey = '';
      return;
    }

    const key = JSON.stringify([
      state.batchPopover && selected.map(d => [d.task_id, d.tags, d.has_final, d.has_raw, d.source_available, d.verify_status, d.verify_verdict, d.verify_issue_count, d.asr_low_confidence]),
      state.batchBusy,
      state.batchDeleteScope,
      state.batchPopover,
      state.batchShowAllPartialTags,
      tagQueueStatus,
      batchAgentStarting,
      Boolean(state.batchAgentReceipt?.running),
      state.batchTagIndex.slice(0, 10),
    ]);
    const total = selected.length;
    const finalCount = selected.filter(d => d.has_final).length;
    const rawOnlyCount = selected.filter(d => !d.has_final && d.has_raw).length;
    const sourceCount = selected.filter(d => hasSource(d)).length;
    const doubtCount = selected.filter(d => hasDocDoubt(d)).length;
    const breakdown = [
      `整理稿 ${finalCount}`,
      rawOnlyCount ? `仅原稿 ${rawOnlyCount}` : '',
      `含源文件 ${sourceCount}`,
      doubtCount ? `存疑 ${doubtCount}` : '',
    ].filter(Boolean).join('，');

    document.getElementById('libSelCount').title = breakdown;
    const exportTitle = I18n.t(`导出所选 ${total} 篇为 ZIP`);
    if (!force && key === lastBatchDockKey) {
      dock.querySelector('#libBatchExportBtn').title = exportTitle;
      return;
    }
    lastBatchDockKey = key;
    dock.hidden = false;
    if (!dock.querySelector('#libDockTagsBtn')) {
      dock.innerHTML = `
      <div class="lib-dock-actions">
        <button class="dock-btn${state.batchPopover === 'tags' ? ' is-active' : ''}" id="libDockTagsBtn" type="button" aria-expanded="${state.batchPopover === 'tags'}" title="${I18n.t('批量添加、移除或替换标签')}">${ICONS.tag}<span>${I18n.t('标签')}</span></button>
        <button class="dock-btn" id="libBatchAgentBtn" type="button"${state.batchBusy || batchAgentStarting || state.batchAgentReceipt?.running ? ' disabled' : ''} title="${I18n.t('批量 AI 整理所选文稿')}">${ICONS.spark}<span>${I18n.t('AI 整理')}</span></button>
        <button class="dock-btn" id="libBatchExportBtn" type="button"${state.batchBusy ? ' disabled' : ''} title="${exportTitle}">${ICONS.folder}<span>${I18n.t('导出')}</span></button>
        <button class="dock-btn" id="libDockMoreBtn" type="button" aria-expanded="${state.batchPopover === 'more'}" aria-controls="libBatchPopover">${AppIcons('more')}<span>${I18n.t('更多')}</span></button>
      </div>
      <span class="lib-dock-sep" aria-hidden="true"></span>
      <div class="lib-dock-tail">
        <button class="dock-btn is-danger${state.batchPopover === 'delete' ? ' is-active' : ''}" id="libDockDeleteBtn" type="button" aria-expanded="${state.batchPopover === 'delete'}"${state.batchBusy ? ' disabled' : ''} title="${I18n.t('按范围批量清理所选（快捷键 Delete）')}">${AppIcons('trash')}<span>${I18n.t('删除')}</span></button>
      </div>`;

      dock.querySelector('#libDockTagsBtn').onclick = () => setBatchPopover('tags', { focusInput: state.batchPopover !== 'tags' });
      dock.querySelector('#libBatchAgentBtn').onclick = () => {
        setBatchPopover(null);
        const ids = selectedLibraryDocs().map(d => d.task_id);
        pickBatchEditingLevel(level => startLibraryBatchAgent(ids, level));
      };
      dock.querySelector('#libBatchExportBtn').onclick = () => {
        setBatchPopover(null);
        showBatchExportDialog(selectedLibraryDocs().map(d => d.task_id));
      };
      dock.querySelector('#libDockDeleteBtn').onclick = () => setBatchPopover('delete', { focusDelete: state.batchPopover !== 'delete' });
      dock.querySelector('#libDockMoreBtn').onclick = () => setBatchPopover('more');
    } else {
      const tagsBtn = dock.querySelector('#libDockTagsBtn');
      const agentBtn = dock.querySelector('#libBatchAgentBtn');
      const exportBtn = dock.querySelector('#libBatchExportBtn');
      const moreBtn = dock.querySelector('#libDockMoreBtn');
      const deleteBtn = dock.querySelector('#libDockDeleteBtn');
      tagsBtn.classList.toggle('is-active', state.batchPopover === 'tags');
      tagsBtn.setAttribute('aria-expanded', String(state.batchPopover === 'tags'));
      agentBtn.disabled = Boolean(state.batchBusy || batchAgentStarting || state.batchAgentReceipt?.running);
      exportBtn.disabled = Boolean(state.batchBusy);
      exportBtn.title = exportTitle;
      moreBtn.setAttribute('aria-expanded', String(state.batchPopover === 'more'));
      deleteBtn.classList.toggle('is-active', state.batchPopover === 'delete');
      deleteBtn.setAttribute('aria-expanded', String(state.batchPopover === 'delete'));
      deleteBtn.disabled = Boolean(state.batchBusy);
    }

    renderBatchPopover(popover, selected);
  }

  async function runBatchArchiveCorpus(ids) {
    if (state.batchBusy || !ids.length) return;
    state.batchBusy = true;
    renderBatchDock(true);
    try {
      const res = await AppApi.batchArchiveToCorpus(ids);
      if (!res?.ok) {
        toast(res?.error || '批量归档语料失败', 'error');
        return;
      }
      const n = Number(res.archived) || 0;
      const skipped = Number(res.skipped) || 0;
      const failed = Number(res.failed) || 0;
      const extra = [];
      if (skipped) extra.push(`跳过 ${skipped}`);
      if (failed) extra.push(`失败 ${failed}`);
      toast(I18n.t(`已归档 ${n} 篇语料`) + (extra.length ? `（${extra.join('，')}）` : ''));
    } catch (error) {
      toast(error?.message || '批量归档语料失败', 'error');
    } finally {
      state.batchBusy = false;
      renderBatchDock(true);
    }
  }

  let lastStudy = null;

  function workspace(action, anchor, options) {
    if (AppState.currentView !== 'library') return;
    switchView(action,options);
  }

  // These are independent destinations. Do not mount a hidden reader or
  // record a document open just to show a list of clips or search results.
  function leaveCollection(key) {
    const host = document.getElementById('page-'+key);
    if (key === 'clips') LibraryClips.rememberPage(host);
    else LibraryExplore.rememberPage(host);
    host.replaceChildren();
  }

  function fromCollection(id, tab, afterRead) {
    if (id === FirstRead.id) return switchView('start',{sample:true});
    return switchView('library',{target:{taskIds:[id],tab},afterRead});
  }

  async function collection(key, options) {
    const root = document.getElementById('page-'+key);
    const host = document.createElement('div');
    host.className = 'collection-main';
    host.setAttribute('aria-busy','true');
    root.replaceChildren(host);
    let docs;
    try {
      docs = await AppApi.documents('', '全部');
      if (!Array.isArray(docs)) throw new Error('Invalid documents');
    } catch {
      if (!host.isConnected) return;
      host.removeAttribute('aria-busy');
      const retry = document.createElement('button');
      retry.className = 'btn';
      retry.textContent = I18n.language === 'en' ? 'Retry loading documents' : '读取文稿失败，点此重试';
      retry.onclick = () => collection(key,options);
      host.append(retry);
      return;
    }
    if (!host.isConnected) return;
    const all = new Map(docs.map(d => [d.task_id,d]));
    host.removeAttribute('aria-busy');
    const onClip = clip => fromCollection(clip.id,clip.tab,() => LibraryClips.jump(clip));
    if (key === 'clips') {
      LibraryClips.open(null, {
        host,all,onClip,reset:options?.reset,
        onTrace:clip => fromCollection(clip.id,clip.tab,() => traceClip(clip)),
        onCompare:filter => switchView('explore',{clips:filter}),
      });
      return;
    }
    LibraryExplore.open({
      host,docs:sortedDocs(docs),options,onClip,
      onPassage:(item,listen) => fromCollection(item.id,item.tab,() => readCompared(item,listen)),
      onRead:(doc,hit) => {
        const tab = hit?.matches[0]?.tab;
        fromCollection(doc.task_id,tab,() => readSource({id:doc.task_id,tab,versionId:hit?.matches[0]?.version_id},hit));
      },
      onSynthesize:openBatchSynthesisModal,
      onResume:lastStudy && lastStudy.ids.every(id => all.has(id))
        ? () => openBatchSynthesisModal(lastStudy.ids.map(id => all.get(id)),lastStudy) : null,
    });
  }

  function openBatchSynthesisModal(selectedDocs, resume = null) {
    const docs = (selectedDocs || []).slice(0, 10);
    if (docs.length < 2) {
      toast('请至少选择 2 篇文稿进行联合提炼', 'error');
      return;
    }
    const ids = docs.map(d => d.task_id);
    let chosenMode = 'compare';
    let pollTimer = null;
    let lastResult = null;
    const mask = openModal(
      I18n.t(`跨篇联合提炼（${docs.length} 篇）`),
      `<div class="synth-dialog">
        <div class="synth-mode-bar" role="radiogroup" aria-label="联合提炼模式">
          <button type="button" class="btn ghost small synth-mode-btn is-active" data-synth-mode="compare" aria-checked="true">${I18n.t('跨篇对比')}</button>
          <button type="button" class="btn ghost small synth-mode-btn" data-synth-mode="brief" aria-checked="false">${I18n.t('选题素材卡')}</button>
          <button type="button" class="btn ghost small synth-mode-btn" data-synth-mode="qa" aria-checked="false">${I18n.t('跨篇问答')}</button>
        </div>
        <div class="modal-field">
          <label for="synthQuestionInput" id="synthQuestionLabel">${I18n.t('补充聚焦方向（可选）')}</label>
          <textarea id="synthQuestionInput" class="ctrl synth-question" rows="2" maxlength="1000" placeholder="${I18n.t('例如：各视频对成本与落地难度的观点有何分歧？')}"></textarea>
        </div>
        <small class="synth-notice"></small>
        <div class="synth-status" id="synthStatus" role="status" hidden></div>
        <article class="reader-body guide-markdown-view synth-result" id="synthResult" hidden></article>
      </div>`,
      `<button class="btn ghost" id="synthCloseBtn" type="button">${I18n.t('关闭')}</button>`
      + `<button class="btn ghost" id="synthCopyBtn" type="button" hidden>${I18n.t('复制结果')}</button>`
      + `<button class="btn ghost" id="synthArchiveBtn" type="button" hidden>${I18n.t('归档语料')}</button>`
      + `<button class="btn primary" id="synthStartBtn" type="button">${I18n.t('开始提炼')}</button>`,
    );
    const modeBtns = [...mask.querySelectorAll('[data-synth-mode]')];
    mask.querySelector('.synth-notice').textContent = I18n.language === 'en'
      ? 'Starting sends selected text to your configured AI service. Usage charges may apply.'
      : '开始后将把所选文稿内容发给当前配置的 AI 服务，可能产生费用。';
    const qLabel = mask.querySelector('#synthQuestionLabel');
    const qInput = mask.querySelector('#synthQuestionInput');
    const statusEl = mask.querySelector('#synthStatus');
    const resultEl = mask.querySelector('#synthResult');
    const startBtn = mask.querySelector('#synthStartBtn');
    const copyBtn = mask.querySelector('#synthCopyBtn');
    const archiveBtn = mask.querySelector('#synthArchiveBtn');
    const closeBtn = mask.querySelector('#synthCloseBtn');

    const cleanup = () => {
      if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
    };
    const syncMode = (nextMode) => {
      chosenMode = nextMode;
      modeBtns.forEach(btn => {
        const active = btn.dataset.synthMode === chosenMode;
        btn.classList.toggle('is-active', active);
        btn.setAttribute('aria-checked', String(active));
      });
      qLabel.textContent = I18n.t(chosenMode === 'qa' ? '请输入跨篇问题（必填）' : '补充聚焦方向（可选）');
    };
    modeBtns.forEach(btn => { btn.onclick = () => syncMode(btn.dataset.synthMode); });

    function present(st) {
      lastResult = st;
      lastStudy = {ids,mode:chosenMode,question:qInput.value,result:st};
      resultEl.innerHTML = Markdown.render(st.markdown);
      const refs = (st.source_refs || []).filter(r => ids.includes(r.id) && ['raw','final'].includes(r.tab));
      LibraryExplore.citations(resultEl,refs,async ref => {
        if (state.selectMode) exitSelectMode();
        const open = async () => {
          if (!await readSource(ref)) toast(I18n.t('文稿不存在或已删除'), 'error');
        };
        if (AppState.currentView === 'explore') fromCollection(ref.id,ref.tab,open);
        else await open();
      });
      resultEl.hidden = false;
      startBtn.textContent = I18n.language === 'en' ? 'Run again' : '重新提炼';
      copyBtn.hidden = false;
      archiveBtn.hidden = false;
    }
    if (resume) {
      syncMode(resume.mode);
      qInput.value = resume.question;
      present(resume.result);
    }

    const setRunning = (running, msg = '') => {
      startBtn.disabled = running;
      modeBtns.forEach(b => { b.disabled = running; });
      qInput.disabled = running;
      statusEl.hidden = !msg;
      statusEl.textContent = msg;
    };

    const runStart = async () => {
      const q = qInput.value.trim();
      if (chosenMode === 'qa' && !q) {
        toast('跨篇问答需要输入具体问题', 'error');
        qInput.focus();
        return;
      }
      lastResult = null;
      resultEl.hidden = true;
      copyBtn.hidden = true;
      archiveBtn.hidden = true;
      setRunning(true, I18n.t(`正在联合提炼 ${docs.length} 篇文稿…`));
      try {
        const res = await AppApi.synthesizeDocuments(ids, chosenMode, q);
        if (!res?.ok) {
          setRunning(false, res?.error || '联合提炼启动失败');
          return;
        }
        const runId = res.run_id || '';
        const poll = async () => {
          if (!mask.isConnected) { cleanup(); return; }
          try {
            const st = await AppApi.synthesisStatus();
            if (!mask.isConnected) { cleanup(); return; }
            if (st?.running && (!runId || st.run_id === runId)) {
              pollTimer = setTimeout(poll, 1400);
              return;
            }
            if (st?.status === 'done' && st.markdown && (!runId || st.run_id === runId)) {
              present(st);
              setRunning(false, '');
              return;
            }
            setRunning(false, st?.error || '联合提炼未完成，请重试');
          } catch (err) {
            if (mask.isConnected) setRunning(false, err?.message || '读取联合提炼状态失败');
          }
        };
        poll();
      } catch (err) {
        setRunning(false, err?.message || '联合提炼启动失败');
      }
    };

    startBtn.onclick = runStart;
    qInput.onkeydown = (e) => {
      if (window.isImeEnter?.(e) || e.key !== 'Enter' || e.shiftKey) return;
      if (e.ctrlKey || e.metaKey) { e.preventDefault(); runStart(); }
    };
    copyBtn.onclick = async () => {
      if (!lastResult?.markdown) return;
      try {
        await navigator.clipboard.writeText(lastResult.markdown);
        toast('已复制联合提炼结果');
      } catch (_) {
        toast('复制失败，请手动选中复制', 'error');
      }
    };
    archiveBtn.onclick = async () => {
      if (!lastResult?.markdown || archiveBtn.disabled) return;
      archiveBtn.disabled = true;
      try {
        const res = await AppApi.archiveSynthesisToCorpus(
          lastResult.title || '跨篇联合提炼',
          lastResult.markdown,
          lastResult.source_titles || [],
        );
        if (!res?.ok) {
          toast(res?.error || '归档语料失败', 'error');
          return;
        }
        toast(I18n.t(`已归档语料：${res.filename || ''}`));
      } catch (err) {
        toast(err?.message || '归档语料失败', 'error');
      } finally {
        archiveBtn.disabled = false;
      }
    };
    closeBtn.onclick = () => { cleanup(); closeModal(); };
  }

  function renderTabs(task) {
    const wrap = document.getElementById("readerTabs");
    if (!wrap) return;
    const tabs = [
      { key: "final", label: "整理稿", enabled: !!(task && task.has_final) },
      { key: "raw", label: "原始转写", enabled: !!(task && task.has_raw) },
      { key: "timeline", label: "原声时间轴", enabled: !!(task?.has_replay_timeline && !task.has_raw) },
      { key: "distill", label: "精简稿", enabled: !!(task && task.has_distill) },
    ];
    tabs.forEach((t) => {
      let el = wrap.querySelector('[data-version="' + t.key + '"]');
      if (!el) {
        el = document.createElement('button');
        el.type = 'button';
        el.dataset.version = t.key;
        el.textContent = I18n.t(t.label);
        el.onclick = () => {
          if (el.disabled || (state.tab === t.key && state.readerReady && !state.comparing)) return;
          discardBefore(() => { state.tab = t.key; state.translationView = 'off'; loadReader(state.selectedId, true); });
        };
        wrap.appendChild(el);
      }
      el.hidden = !t.enabled;
      el.disabled = !t.enabled;
      el.setAttribute("aria-pressed", String(t.key === state.tab));
      el.className = "seg" + (t.key === state.tab ? " active" : "");
    });
    wrap.hidden = !tabs.some(t => t.enabled);
  }

  async function loadDocs(light = false, keepReader = false) {
    const list = document.getElementById("docList");
    if (!list || AppState.currentView !== 'library' || LibraryReview.active || (light && state.listLoading)) return;
    const serial = ++docsRequest, filter = state.tagFilter, query = state.query;
    syncFilters();
    const reset = document.getElementById('libResetFilters'); if (reset) reset.hidden = !filter;
    if (!light) { state.listLoading = true; renderListStatus(); }
    const currentRequest = () => serial === docsRequest && AppState.currentView === 'library' && list.isConnected;
    let docs, hitsChanged = false;
    try {
      docs = await AppApi.documents("", "全部");
      if (!Array.isArray(docs)) throw new Error('Invalid document list');
      if (!currentRequest()) return;
      if (query) {
        const key = JSON.stringify(docs.map(d => [d.task_id, d.updated_at, d.title, d.tags, d.has_final, d.has_raw, d.has_replay_timeline, d.distill_count]));
        if (!light || searchCache?.query !== query || searchCache.key !== key || performance.now() - searchCache.time > 60000) {
          const hits = await search.fetchResults(query, currentRequest);
          if (!hits || !currentRequest()) return;
          hitsChanged = !light || JSON.stringify([...hits]) !== JSON.stringify([...(searchCache?.hits || [])]);
          searchCache = {query, key, hits, time:performance.now()};
        }
      } else searchCache = null;
    } catch (_) {
      if (serial === docsRequest && AppState.currentView === 'library' && list.isConnected) {
        const hadError = state.listError;
        state.listLoading = false; state.listError = true;
        if (!hadError || !list.childElementCount) renderDocList();
        else renderListStatus();
      }
      return;
    }
    if (serial !== docsRequest || AppState.currentView !== 'library' || !list.isConnected) return;
    const repeat = !state.listError && !state.listLoading;
    state.listLoading = false; state.listError = false;
    state.allDocs = docs;
    state.allDocsById = new Map(docs.map(doc => [doc.task_id, doc]));
    const selection = docs.find(doc => doc.task_id === state.selectedId);
    const matching = computeMatchingDocs(docs, filter, query);
    const fingerprint = arr => JSON.stringify(arr.map(d => d && [d.task_id,d.title,d.status,d.updated_at,d.tags,d.has_final,d.has_raw,d.has_replay_timeline,d.has_distill,d.distill_mode,d.distill_target_chars,d.distill_count,d.verify_status,d.verify_verdict,d.verify_score,d.verify_auto_fixed_count,d.verify_vision_used,d.verify_issue_count,d.agent_doubts_resolved,d.agent_vision_notes_count,d.agent_fidelity_fallback,d.speaker_count,d.subtitle_anchor_used,d.asr_low_confidence,d.open_count,d.source_path,d.source_available,d.has_translation,d.translation_lang,d.translation_source_tab]));
    const previous = currentDoc();
    // A tag filter cannot prove a document was removed. Keep the open record even when the results exclude it.
    state.activeDoc = selection || ((filter || state.editing) ? previous : null);
    if (light && repeat && !hitsChanged && list.dataset.today === catalogDays().today && fingerprint(matching) === fingerprint(state.docs)
        && fingerprint([state.activeDoc]) === fingerprint([previous])) {
      if (state.selectMode) { reconcileLibrarySelection(); renderSelectionBar(); renderBatchDock(); }
      return;
    }
    state.docs = matching;
    if (!document.getElementById('libTagFilter')?.dataset.tagIndexLoaded) fillTagFilter(docs.flatMap(doc => doc.tags || []));
    const sort = document.getElementById('libSort');
    if (sort && sort !== document.activeElement) sort.value = listSortOrder();
    const requestedTarget = Boolean(targetIds);
    const openVerify = requestedTarget && targetTab === 'verify';
    if (requestedTarget) {
      const target = sortedDocs(matching, 'newest').find(doc => targetIds.includes(doc.task_id));
      const wantedTab = targetTab;
      targetTab = '';
      if (target) {
        chooseDocument(target, openVerify ? (target.has_final ? 'final' : 'raw') : wantedTab);
        recordDocumentOpen(target);
      }
      else {
        state.activeDoc = null; state.selectedId = null; state.readerReady = false;
        renderDocList(); renderTabs(null); updateReaderActions();
        replaceReaderContent('<div class="reader-empty" role="status"><div class="big">关联文本暂不可用</div><p>转写尚未产出文本，或文稿已经移除。</p></div>');
        return;
      }
    }
    const current = currentDoc();
    const versionRemoved = current && ((state.tab === 'raw' && !current.has_raw) || (state.tab === 'final' && !current.has_final)
      || (state.tab === 'distill' && !current.has_distill) || (state.tab === 'timeline' && (!current.has_replay_timeline || current.has_raw)));
    const needReader = current && ((!keepReader && !state.readerReady) || versionRemoved);
    if (!state.editing && !current) {
      if (matching.length && !filter && !query && !(state.selectMode && state.selectQuickFilter !== 'all')) chooseDocument(matching[0]);
      else {
        state.selectedId = null; state.readerReady = false; state.readerText = ''; ++readerRequest;
        renderTabs(null); updateReaderActions();
        replaceReaderContent(`<div class="reader-empty"><div class="big">${I18n.t('选择一篇文本开始阅读')}</div></div>`);
        document.querySelector('#page-library .lib')?.classList.remove('reading');
      }
    } else if (!state.editing && needReader && !requestedTarget) {
      chooseDocument(current);
    }
    renderDocList();
    if (keepReader) list.scrollTop = 0;
    if (!state.editing && state.selectedId) {
      if (needReader || !current) loadReader(state.selectedId, true, {openVerify});
      else if (fingerprint([current]) !== fingerprint([previous])) {
        renderTabs(current); renderTranslationTabs(); renderReaderHeader();
      }
    }
  }

  /* ------------------------------------------------------------ 译文视图（TASK-8.24）
     三种阅读方式（先生 2026-10-25）：replace=原文页内替换；segments=逐段对照；
     page=整页译文。控制条只在当前文本已有译文时出现。 */
  const TRANSLATION_VIEWS = [
    { key: "off", label: "原文" },
    { key: "replace", label: "替换原文" },
    { key: "segments", label: "逐段对照" },
    { key: "page", label: "整页译文" },
  ];

  function currentDoc() {
    return state.docs.find((d) => d.task_id === state.selectedId)
      || (state.activeDoc?.task_id === state.selectedId ? state.activeDoc : null);
  }

  function translationSourceLabel(tab) {
    if (tab === 'final') return I18n.t('译自整理稿');
    if (tab === 'raw') return I18n.t('译自原始转写');
    return I18n.t('译文来源版本未知');
  }

  function renderTranslationStatus() {
    const host = document.getElementById('readerTranslationStatus');
    if (!host) return;
    const doc = currentDoc(), run = translationActivity.get(state.selectedId);
    const inTranslation = state.translationView !== 'off' && !state.comparing && !state.editing;
    const messages = [];
    let action = null;
    if (inTranslation) messages.push(translationSourceLabel(state.translationData?.sourceTab));
    if (state.translationNotice) messages.push(I18n.t(state.translationNotice));
    if (run?.status === 'running') messages.push(I18n.t('正在翻译，可继续阅读'));
    if (run?.status === 'unknown') {
      messages.push(I18n.t('暂不能确认翻译结果'));
      action = ['刷新翻译状态', () => refreshTranslationStatus(doc.task_id, true)];
    }
    if (run?.status === 'failed') {
      messages.push(I18n.t(doc?.has_translation || run.hasTranslation ? '本次翻译失败，仍可查看上次译文' : '翻译失败'));
      if (run.error && run.error !== '翻译失败') messages.push(run.error);
      action = ['重新翻译', () => showTranslateDialog(doc)];
    }
    if (run?.status === 'done' && run.preferred) {
      messages.push(I18n.t(run.hasTranslation ? '翻译已完成' : '翻译已完成，译文文件不可用'));
      if (run.hasTranslation) action = ['查看译文', () => discardBefore(() => setTranslationView(run.preferred, true))];
    }
    host.hidden = !doc || !messages.length;
    const message = messages.join('，');
    if (host.dataset.taskId === doc?.task_id && host.dataset.message === message
        && host.dataset.action === (action?.[0] || '')) return;
    host.dataset.taskId = doc?.task_id || '';
    host.dataset.message = message;
    host.dataset.action = action?.[0] || '';
    const status = document.createElement('span');
    status.setAttribute('role', 'status');
    status.textContent = message;
    host.replaceChildren(status);
    if (!host.hidden && action) {
      const button = document.createElement('button');
      button.type = 'button'; button.className = 'btn ghost small';
      button.textContent = I18n.t(action[0]); button.onclick = action[1];
      host.append(button);
    }
  }

  function renderTranslationTabs() {
    const picker = document.getElementById('readerTranslationPicker');
    if (!picker) return;
    const host = document.getElementById('readerTransTabs');
    const toggle = document.getElementById('readerTranslationBtn');
    const doc = currentDoc(), run = translationActivity.get(state.selectedId);
    const available = !!(doc?.has_translation || run?.hasTranslation) && state.readerReady && !state.comparing && state.tab !== 'timeline';
    picker.hidden = !available;
    const show = (open) => {
      host.hidden = !open;
      toggle.setAttribute('aria-expanded', String(open));
    };
    if (!available) { show(false); renderTranslationStatus(); return; }
    if (!host.childElementCount) {
      toggle.onclick = () => show(host.hidden);
      picker.onfocusout = event => { if (!picker.contains(event.relatedTarget)) show(false); };
      picker.onkeydown = event => {
        if (event.key === 'Escape' && !host.hidden) {
          event.stopPropagation(); show(false); toggle.focus(); return;
        }
        const items = [...host.querySelectorAll('button')];
        if (!items.length) return;
        if (host.hidden && event.target === toggle && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
          event.preventDefault(); show(true);
          (host.querySelector('.active') || items[0]).focus();
          return;
        }
        if (host.hidden || !['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
        event.preventDefault();
        const index = items.indexOf(document.activeElement);
        const next = event.key === 'Home' ? 0 : event.key === 'End' ? items.length - 1
          : (index + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
        items[next]?.focus();
      };
      for (const view of TRANSLATION_VIEWS) {
        const button = document.createElement('button');
        button.type = 'button'; button.className = 'seg';
        button.dataset.view = view.key;
        button.textContent = I18n.t(view.label);
        button.onclick = () => {
          show(false); toggle.focus({preventScroll: true});
          discardBefore(() => setTranslationView(view.key));
        };
        host.append(button);
      }
    }
    for (const button of host.children) {
      const selected = state.translationView === button.dataset.view;
      button.classList.toggle('active', selected);
      button.setAttribute('aria-pressed', String(selected));
    }
    toggle.setAttribute('aria-label', I18n.t('译文阅读方式'));
    toggle.setAttribute('aria-controls', host.id);
    toggle.classList.toggle('active', state.translationView !== 'off');
    toggle.title = translationSourceLabel(state.translationData?.sourceTab || doc?.translation_source_tab);
    renderTranslationStatus();
  }

  async function readTranslationData(refresh) {
    const doc = currentDoc();
    const run = translationActivity.get(state.selectedId);
    if (!doc || !(doc.has_translation || run?.hasTranslation)) return null;
    if (!refresh && !run?.refresh && state.translationData?.task_id === state.selectedId) return state.translationData;
    const serial = readerRequest;
    try {
      const data = await AppApi.reader(state.selectedId, "translation");
      if (serial !== readerRequest || state.selectedId !== doc.task_id || AppState.currentView !== 'library') return null;
      if (!data?.ok) throw new Error(data?.error || "译文不可用");
      return {
        task_id: doc.task_id,
        text: String(data.text || ""),
        segments: Array.isArray(data.segments) ? data.segments : [],
        lang: String(data.lang || ""),
        direction: String(data.direction || ""),
        sourceTab: String(data.source_tab || doc.translation_source_tab || ""),
      };
    } catch (error) {
      if (serial === readerRequest && state.selectedId === doc.task_id) toast(error.message || "译文读取失败", "error");
      return null;
    }
  }

  function renderTranslationBody() {
    const data = state.translationData;
    if (!data) return;
    if (state.translationView === "segments") {
      const box = document.createElement("div");
      box.className = "translation-segments";
      data.segments.forEach((pair) => {
        const item = document.createElement("div");
        item.className = "seg-pair";
        const src = document.createElement("div");
        src.className = "seg-src";
        src.innerHTML = Markdown.render(pair.src || "");
        const dst = document.createElement("div");
        dst.className = "seg-dst";
        dst.innerHTML = Markdown.render(pair.dst || "");
        for (const [node, text] of [[src, '原文'], [dst, '译文']]) {
          const label = document.createElement('span');
          label.className = 'translation-pair-label'; label.textContent = I18n.t(text);
          node.prepend(label);
        }
        item.append(src, dst);
        box.appendChild(item);
      });
      replaceReaderContent(box.outerHTML);
      return;
    }
    // replace 与 page 同渲染整篇译文；page 顶部带方向徽标，replace 保持正文原样。
    if (state.translationView === "page") {
      const badge = document.createElement("div");
      badge.className = "translation-badge";
      const dirLabel = data.direction === "zh-en" ? "中 → 英"
        : data.direction === "en-zh" ? "英 → 中" : (data.lang === "en" ? "中 → 英" : "英 → 中");
      badge.textContent = `${I18n.t('译文')}（${dirLabel}）`;
      replaceReaderContent(badge.outerHTML + Markdown.render(data.text));
    } else {
      replaceReaderContent(Markdown.render(data.text));
    }
  }

  async function setTranslationView(view, refresh = false) {
    const viewRequest = ++translationViewRequest;
    if (view === state.translationView && !refresh) return;
    saveReadingPosition();
    const serial = readerRequest, taskId = state.selectedId;
    if (view === "off") {
      state.translationView = "off";
      state.translationNotice = '';
      renderTranslationTabs(); updateReaderActions();
      loadReader(state.selectedId, false);
      return;
    }
    const data = await readTranslationData(refresh);
    if (!data || viewRequest !== translationViewRequest || serial !== readerRequest || taskId !== state.selectedId
        || AppState.currentView !== 'library' || state.comparing || state.editing) return;
    state.translationData = data;
    const withoutSegments = view === 'segments' && !data.segments.length;
    state.translationNotice = withoutSegments ? '缺少逐段对照数据，正在显示整页译文' : '';
    state.translationView = withoutSegments ? 'page' : view;
    const run = translationActivity.get(taskId);
    if (run?.status === 'done') { run.preferred = ''; run.refresh = false; }
    translationViewTask = state.selectedId;
    state.editing = false;
    renderTranslationTabs(); updateReaderActions();
    renderTranslationBody();
    restoreReadingPosition(taskId);
  }

  function applyTranslationStatus(taskId, status) {
    const previous = translationActivity.get(taskId);
    const phase = status?.running ? 'running' : status?.status;
    if (!['running', 'failed', 'done', 'unknown'].includes(phase)) return;
    if (!previous && phase === 'done') return;
    const ready = phase === 'done' && ['running', 'unknown'].includes(previous?.status);
    translationActivity.set(taskId, {
      ...previous, status: phase, error: status.error,
      hasTranslation: status.has_translation ?? previous?.hasTranslation ?? false,
      refresh: ready || previous?.refresh,
    });
    if (AppState.currentView !== 'library') return;
    if (taskId === state.selectedId) renderTranslationTabs();
    if (ready) void loadDocs(true);
  }

  async function refreshTranslationStatus(taskId, manual = false) {
    if (translationWatches.has(taskId)) return;
    const context = translationActivity.get(taskId);
    try {
      const status = await AppApi.translationStatus(taskId);
      if (translationWatches.has(taskId) || translationActivity.get(taskId) !== context) return;
      if (status?.running) {
        startTranslationPoll(taskId, context?.preferred || 'page');
      } else {
        applyTranslationStatus(taskId, status);
      }
    } catch (_) {
      if (manual && translationActivity.get(taskId) === context) toast('暂不能确认翻译结果', 'error');
    }
  }

  function startTranslationPoll(taskId, preferred) {
    const prev = translationWatches.get(taskId);
    if (prev?.timer) clearTimeout(prev.timer);
    const watch = {ticks: 0, misses: 0, timer: null, poll: null, inFlight: false};
    translationWatches.set(taskId, watch);
    translationActivity.set(taskId, {...translationActivity.get(taskId), status: 'running', preferred});
    if (state.selectedId === taskId) renderTranslationStatus();
    const poll = async () => {
      clearTimeout(watch.timer); watch.timer = null;
      if (watch.inFlight || translationWatches.get(taskId) !== watch || AppState.currentView !== 'library') return;
      if (document.hidden) return;
      watch.inFlight = true;
      let status;
      try {
        try { status = await AppApi.translationStatus(taskId); } catch (_) { /* Retry a temporary bridge failure. */ }
        if (translationWatches.get(taskId) !== watch) return;
        const terminal = !status?.running && ['done', 'failed'].includes(status?.status);
        if (status?.running || status?.status === 'running') watch.misses = 0;
        else watch.misses += 1;
        if (terminal || ++watch.ticks >= 300 || watch.misses >= 5) {
          translationWatches.delete(taskId);
          applyTranslationStatus(taskId, terminal ? status : {status: 'unknown'});
          return;
        }
        if (!document.hidden && AppState.currentView === 'library') {
          clearTimeout(watch.timer);
          watch.timer = setTimeout(poll, 2000);
        }
      } finally {
        watch.inFlight = false;
      }
    };
    watch.poll = poll;
    if (!document.hidden && AppState.currentView === 'library') {
      clearTimeout(watch.timer);
      watch.timer = setTimeout(poll, 2000);
    }
  }

  function renderDistillStatus() {
    const host = document.getElementById('readerDistillStatus');
    if (!host) return;
    const doc = currentDoc(), run = distillActivity.get(state.selectedId);
    const messages = [];
    let action = null;
    if (run?.status === 'running') {
      const label = run.mode === 'rewrite_length' && run.targetChars
        ? `正在 AI 改写（目标约 ${run.targetChars} 字），可继续阅读`
        : '正在提取精华要点，可继续阅读';
      messages.push(I18n.t(label));
    }
    if (run?.status === 'unknown') {
      messages.push(I18n.t('暂不能确认 AI 提炼结果'));
      action = ['刷新状态', () => refreshDistillStatus(doc.task_id, true)];
    }
    if (run?.status === 'failed') {
      messages.push(I18n.t(doc?.has_distill || run.hasDistill ? '本次 AI 提炼失败，仍可查看上次精简稿' : 'AI 提炼/改写失败'));
      if (run.error && run.error !== 'AI 提炼/改写失败') messages.push(run.error);
      action = ['重试', () => showDistillDialog(doc, run.preset)];
    }
    if (run?.status === 'done' && run.notify) {
      messages.push(I18n.t(run.hasDistill ? '精简稿已生成' : '生成已完成，但精简稿暂不可用'));
      if (run.hasDistill) action = ['查看精简稿', () => discardBefore(() => {
        run.notify = false;
        state.tab = 'distill';
        state.translationView = 'off';
        loadReader(doc.task_id, true);
      })];
    }
    host.hidden = !doc || !messages.length;
    const message = messages.join('，');
    if (host.dataset.taskId === doc?.task_id && host.dataset.message === message
        && host.dataset.action === (action?.[0] || '')) return;
    host.dataset.taskId = doc?.task_id || '';
    host.dataset.message = message;
    host.dataset.action = action?.[0] || '';
    const status = document.createElement('span');
    status.setAttribute('role', 'status');
    status.textContent = message;
    host.replaceChildren(status);
    if (!host.hidden && action) {
      const button = document.createElement('button');
      button.type = 'button'; button.className = 'btn ghost small';
      button.textContent = I18n.t(action[0]); button.onclick = action[1];
      host.append(button);
    }
  }

  function applyDistillStatus(taskId, status) {
    const previous = distillActivity.get(taskId);
    const phase = status?.running ? 'running' : status?.status;
    if (!['running', 'failed', 'done', 'unknown'].includes(phase)) return;
    if (!previous && phase === 'done') return;
    const ready = phase === 'done' && ['running', 'unknown'].includes(previous?.status);
    distillActivity.set(taskId, {
      ...previous,
      status: phase,
      preset: phase === 'done' ? undefined : previous?.preset,
      error: status?.error || '',
      mode: status?.mode || previous?.mode || '',
      targetChars: status?.target_chars ?? previous?.targetChars ?? 0,
      hasDistill: status?.has_distill ?? previous?.hasDistill ?? false,
      notify: ready || previous?.notify,
    });
    if (AppState.currentView !== 'library') return;
    if (taskId === state.selectedId) renderDistillStatus();
    if (ready) {
      if (taskId !== state.selectedId) toast('精简稿已生成');
      void loadDocs(true);
    }
  }

  async function refreshDistillStatus(taskId, manual = false) {
    if (distillWatches.has(taskId) || typeof AppApi.distillStatus !== 'function') return;
    const context = distillActivity.get(taskId);
    try {
      const status = await AppApi.distillStatus(taskId);
      if (distillWatches.has(taskId) || distillActivity.get(taskId) !== context) return;
      if (status?.running) {
        startDistillPoll(taskId, status.mode || context?.mode || 'essence', status.target_chars || context?.targetChars || 0);
      } else {
        applyDistillStatus(taskId, status);
      }
    } catch (_) {
      if (manual && distillActivity.get(taskId) === context) toast('暂不能确认 AI 提炼状态', 'error');
    }
  }

  function startDistillPoll(taskId, mode, targetChars) {
    const prev = distillWatches.get(taskId);
    if (prev?.timer) clearTimeout(prev.timer);
    const watch = {ticks: 0, misses: 0, timer: null, poll: null, inFlight: false};
    distillWatches.set(taskId, watch);
    distillActivity.set(taskId, {...distillActivity.get(taskId), status: 'running', mode, targetChars, notify: false});
    if (state.selectedId === taskId) renderDistillStatus();
    const poll = async () => {
      clearTimeout(watch.timer); watch.timer = null;
      if (watch.inFlight || distillWatches.get(taskId) !== watch || AppState.currentView !== 'library') return;
      if (document.hidden) return;
      watch.inFlight = true;
      let status;
      try {
        try { status = await AppApi.distillStatus(taskId); } catch (_) { /* Retry temporary bridge failure. */ }
        if (distillWatches.get(taskId) !== watch) return;
        const terminal = !status?.running && ['done', 'failed'].includes(status?.status);
        if (status?.running || status?.status === 'running') watch.misses = 0;
        else watch.misses += 1;
        if (terminal || ++watch.ticks >= 300 || watch.misses >= 5) {
          distillWatches.delete(taskId);
          applyDistillStatus(taskId, terminal ? status : {status: 'unknown'});
          return;
        }
        if (!document.hidden && AppState.currentView === 'library') {
          clearTimeout(watch.timer);
          watch.timer = setTimeout(poll, 2000);
        }
      } finally {
        watch.inFlight = false;
      }
    };
    watch.poll = poll;
    if (!document.hidden && AppState.currentView === 'library') {
      clearTimeout(watch.timer);
      watch.timer = setTimeout(poll, 2000);
    }
  }

  let verifyActionBusy = false;

  const DOUBT_HEADING_RE = /^#{1,6}\s*存疑\s*$/m;

  function inferVerifyReplacement(item) {
    const explicit = String(item?.replacement || '').trim();
    if (explicit) return explicit;
    const sug = String(item?.suggestion || '').trim();
    const match = sug.match(/^(?:建议)?(?:改为|替换为|修正为|改作)[「『"“]([^」』"”]{1,60})[」』"”]$/);
    return match ? match[1].trim() : '';
  }

  function syncDocVerifyFields(taskId, meta) {
    const count = Array.isArray(meta.issues) ? meta.issues.length : 0;
    const patch = {
      verify_status: meta.status || 'done',
      verify_verdict: meta.verdict || 'pass',
      verify_score: Number(meta.score) || 0,
      verify_summary: meta.summary || '',
      verify_issue_count: count,
    };
    const match = state.docs.find(d => d.task_id === taskId);
    if (match) Object.assign(match, patch);
    if (state.activeDoc?.task_id === taskId) Object.assign(state.activeDoc, patch);
  }

  function refreshFinalBodyText(text, revision, hasDoubt) {
    const body = document.getElementById('readerBody');
    const prevScroll = body ? body.scrollTop : 0;
    state.readerText = text;
    if (typeof revision === 'string' && revision) state.readerRevision = revision;
    state.hasDoubtSection = Boolean(hasDoubt);
    replaceReaderContent(Markdown.render(text));
    window.TranscriptReplay?.attach({taskId:state.selectedId, root:body});
    if (body) body.scrollTop = prevScroll;
  }

  async function resolveVerify(doc, issueIndex, action, replacement = '') {
    if (!doc?.task_id || verifyActionBusy || typeof AppApi.resolveVerifyIssue !== 'function') return;
    verifyActionBusy = true;
    renderVerifyUi();
    try {
      const res = await AppApi.resolveVerifyIssue(doc.task_id, issueIndex, action, replacement);
      if (state.selectedId !== doc.task_id || AppState.currentView !== 'library') return;
      if (!res?.ok) {
        toast(res?.error || '操作失败，请重试', 'error');
        return;
      }
      state.verifyMeta = {
        ...(state.verifyMeta || {}),
        taskId: doc.task_id,
        status: String(res.verify_status || 'done'),
        verdict: String(res.verify_verdict || 'pass'),
        score: Number(res.verify_score) || 0,
        summary: String(res.verify_summary || ''),
        issues: Array.isArray(res.verify_issues) ? res.verify_issues : [],
      };
      syncDocVerifyFields(doc.task_id, state.verifyMeta);
      if (typeof res.text === 'string' && state.tab === 'final' && !state.editing && !state.comparing) {
        refreshFinalBodyText(res.text, res.revision, res.has_doubt_section);
      }
      renderDocList();
      if (action === 'apply') toast('已采纳替换并更新文稿');
      else if (action === 'dismiss_all') toast('已忽略全部存疑项');
      else toast('已忽略该条存疑');
      void loadDocs(true);
    } catch (error) {
      toast(error?.message || '操作失败，请重试', 'error');
    } finally {
      verifyActionBusy = false;
      renderVerifyUi();
    }
  }

  async function stripDoubtSection(doc) {
    if (!doc?.task_id || verifyActionBusy || typeof AppApi.stripDoubtSection !== 'function') return;
    verifyActionBusy = true;
    renderVerifyUi();
    try {
      const res = await AppApi.stripDoubtSection(doc.task_id);
      if (state.selectedId !== doc.task_id || AppState.currentView !== 'library') return;
      if (!res?.ok) {
        toast(res?.error || '清除失败，请重试', 'error');
        return;
      }
      if (typeof res.text === 'string' && state.tab === 'final' && !state.editing && !state.comparing) {
        refreshFinalBodyText(res.text, res.revision, false);
      } else {
        state.hasDoubtSection = false;
      }
      toast(res.removed ? '已清除文末存疑清单' : '当前文稿不含存疑清单');
      void loadDocs(true);
    } catch (error) {
      toast(error?.message || '清除失败，请重试', 'error');
    } finally {
      verifyActionBusy = false;
      renderVerifyUi();
    }
  }

  async function runVerify(doc) {
    if (!doc?.task_id || verifyStarting.has(doc.task_id) || verifyWatches.has(doc.task_id)
        || typeof AppApi.verifyText !== 'function') return;
    verifyStarting.add(doc.task_id);
    if (state.selectedId === doc.task_id) renderVerifyUi();
    try {
      const result = await AppApi.verifyText(doc.task_id);
      if (!result?.ok) throw new Error(result?.error || '转写核验未能开始');
      toast('已开始 Agent 二次核验，完成后将标注结果');
      startVerifyPoll(doc.task_id, true);
    } catch (error) {
      toast(error.message || '转写核验未能开始', 'error');
    } finally {
      verifyStarting.delete(doc.task_id);
      if (state.selectedId === doc.task_id) renderVerifyUi();
    }
  }

  function applyVerifyStatus(taskId, status, autoOpen = false) {
    const previous = verifyActivity.get(taskId);
    const phase = status?.running ? 'running' : status?.status;
    if (!['running', 'failed', 'done', 'unknown'].includes(phase)) return;
    if (!previous && phase === 'done') return;
    const ready = phase === 'done' && ['running', 'unknown'].includes(previous?.status);
    verifyActivity.set(taskId, {
      ...previous,
      status: phase,
      error: status?.error || '',
      verdict: status?.verdict || previous?.verdict || '',
      score: Number(status?.score) || previous?.score || 0,
      summary: status?.summary || previous?.summary || '',
      issues: Array.isArray(status?.issues) ? status.issues : (previous?.issues || []),
      checkedAt: status?.checked_at || previous?.checkedAt || '',
      model: status?.model || previous?.model || '',
    });
    if (AppState.currentView !== 'library') return;
    if (taskId === state.selectedId) {
      if (ready && status?.verdict) {
        state.verifyMeta = {
          status: 'done',
          verdict: status.verdict,
          score: Number(status.score) || 0,
          summary: status.summary || '',
          issues: Array.isArray(status.issues) ? status.issues : [],
          checkedAt: status.checked_at || '',
          model: status.model || '',
          error: '',
          lowConfidence: Boolean(state.verifyMeta?.lowConfidence),
        };
        if (autoOpen || status.verdict !== 'pass') state.verifyOpen = true;
      }
      renderVerifyUi();
    }
    if (ready) void loadDocs(true);
  }

  async function refreshVerifyStatus(taskId) {
    if (verifyWatches.has(taskId) || typeof AppApi.verifyStatus !== 'function') return;
    const context = verifyActivity.get(taskId);
    try {
      const status = await AppApi.verifyStatus(taskId);
      if (verifyWatches.has(taskId) || verifyActivity.get(taskId) !== context) return;
      if (status?.running) {
        startVerifyPoll(taskId, false);
      } else {
        applyVerifyStatus(taskId, status, false);
      }
    } catch (_) { /* Keep current manifest verification state. */ }
  }

  function startVerifyPoll(taskId, autoOpen = false) {
    const prev = verifyWatches.get(taskId);
    if (prev?.timer) clearTimeout(prev.timer);
    const watch = {ticks: 0, misses: 0, timer: null, poll: null, inFlight: false};
    verifyWatches.set(taskId, watch);
    verifyActivity.set(taskId, {...verifyActivity.get(taskId), status: 'running', error: ''});
    if (state.selectedId === taskId) renderVerifyUi();
    const poll = async () => {
      clearTimeout(watch.timer); watch.timer = null;
      if (watch.inFlight || verifyWatches.get(taskId) !== watch || AppState.currentView !== 'library') return;
      if (document.hidden) return;
      watch.inFlight = true;
      let status;
      try {
        try { status = await AppApi.verifyStatus(taskId); } catch (_) { /* Retry temporary bridge failure. */ }
        if (verifyWatches.get(taskId) !== watch) return;
        const terminal = !status?.running && ['done', 'failed'].includes(status?.status);
        if (status?.running || status?.status === 'running') watch.misses = 0;
        else watch.misses += 1;
        if (terminal || ++watch.ticks >= 240 || watch.misses >= 5) {
          verifyWatches.delete(taskId);
          applyVerifyStatus(taskId, terminal ? status : {status: 'unknown'}, autoOpen);
          return;
        }
        if (!document.hidden && AppState.currentView === 'library') {
          clearTimeout(watch.timer);
          watch.timer = setTimeout(poll, 1800);
        }
      } finally {
        watch.inFlight = false;
      }
    };
    watch.poll = poll;
    if (!document.hidden && AppState.currentView === 'library') {
      clearTimeout(watch.timer);
      watch.timer = setTimeout(poll, 1800);
    }
  }

  function renderVerifyUi() {
    const wrap = document.getElementById('readerVerifyWrap');
    const panel = document.getElementById('readerVerifyPanel');
    if (!wrap || !panel) return;
    const doc = currentDoc();
    if (!doc || doc.status !== 'done' || state.editing || state.comparing) {
      wrap.replaceChildren();
      panel.hidden = true;
      panel.replaceChildren();
      return;
    }
    const run = verifyActivity.get(doc.task_id);
    const meta = state.verifyMeta || {
      status: doc.verify_status || '',
      verdict: doc.verify_verdict || '',
      score: Number(doc.verify_score) || 0,
      autoFixed: Number(doc.verify_auto_fixed_count) || 0,
      verifyVisionUsed: doc.verify_vision_used === true,
      verifyVisionFrames: Number(doc.verify_vision_frames) || 0,
      doubtsResolved: Number(doc.agent_doubts_resolved) || 0,
      visionNotesCount: Number(doc.agent_vision_notes_count) || 0,
      fidelityFallback: doc.agent_fidelity_fallback === true,
      speakerCount: Number(doc.speaker_count) || 0,
      subtitleAnchorUsed: doc.subtitle_anchor_used === true,
      summary: doc.verify_summary || '',
      issues: [],
      checkedAt: doc.verify_checked_at || '',
      model: '',
      error: '',
      lowConfidence: doc.asr_low_confidence === true,
    };
    const running = run?.status === 'running' || verifyStarting.has(doc.task_id);
    const done = meta.status === 'done' && Boolean(meta.verdict);
    const failed = run?.status === 'failed' || meta.status === 'skipped';

    const btn = document.createElement('button');
    btn.type = 'button';
    btn.id = 'readerVerifyTrigger';
    btn.className = 'reader-verify-pill';
    if (running) {
      btn.classList.add('is-running');
      btn.disabled = true;
      btn.textContent = I18n.t('正在核验转写…');
    } else if (done) {
      const verdict = meta.verdict;
      const issueCount = Array.isArray(meta.issues) ? meta.issues.length : (Number(doc.verify_issue_count) || 0);
      btn.classList.add(`is-${verdict}`);
      btn.setAttribute('aria-expanded', String(state.verifyOpen));
      btn.setAttribute('aria-controls', 'readerVerifyPanel');
      if (verdict === 'pass') {
        btn.textContent = meta.score ? I18n.t(`已核验：准确（${meta.score}）`) : I18n.t('已核验：准确');
      } else if (verdict === 'warning') {
        btn.textContent = issueCount > 0 ? I18n.t(`核验存疑（${issueCount} 处）`) : I18n.t('核验存疑');
      } else {
        btn.textContent = issueCount > 0 ? I18n.t(`核验异常（${issueCount} 处）`) : I18n.t('核验异常（建议复核）');
      }
      btn.onclick = () => {
        state.verifyOpen = !state.verifyOpen;
        renderVerifyUi();
      };
    } else if (failed) {
      btn.classList.add('is-idle');
      btn.textContent = I18n.t('重新核验');
      btn.title = run?.error || meta.error || I18n.t('上次转写核验未完成');
      btn.onclick = () => runVerify(doc);
    } else {
      btn.classList.add('is-idle');
      btn.textContent = I18n.t('核验转写');
      btn.title = I18n.t('由 Agent 对照原始转写二次核验是否存在幻听、错词、漏段或编造');
      btn.onclick = () => runVerify(doc);
    }
    const wrapNodes = [btn];
    const addReceiptPill = (text, extraClass = '', titleText = '') => {
      const pill = document.createElement('span');
      pill.className = 'reader-receipt-pill' + (extraClass ? ' ' + extraClass : '');
      pill.textContent = I18n.t(text);
      if (titleText) pill.title = I18n.t(titleText);
      wrapNodes.push(pill);
    };
    const autoFixedCount = Number(meta.autoFixed ?? doc.verify_auto_fixed_count) || 0;
    const doubtsResolved = Number(meta.doubtsResolved ?? doc.agent_doubts_resolved) || 0;
    const visionNotesCount = Number(meta.visionNotesCount ?? doc.agent_vision_notes_count) || 0;
    const verifyVisionUsed = Boolean(meta.verifyVisionUsed || doc.verify_vision_used);
    const speakerCount = Number(meta.speakerCount ?? doc.speaker_count) || 0;
    const subtitleAnchorUsed = Boolean(meta.subtitleAnchorUsed || doc.subtitle_anchor_used);
    const fidelityFallback = Boolean(meta.fidelityFallback || doc.agent_fidelity_fallback);
    if (autoFixedCount > 0) addReceiptPill(`自动修正 ${autoFixedCount} 处`, 'is-ok');
    if (doubtsResolved > 0) addReceiptPill(`校准 ${doubtsResolved} 处`, 'is-ok');
    if (verifyVisionUsed || visionNotesCount > 0) {
      addReceiptPill(
        visionNotesCount > 0 ? `视觉校对 ${visionNotesCount} 条` : '视觉校对',
        'is-info',
        verifyVisionUsed ? '复核阶段已抽帧视觉核实存疑词' : '整理阶段已抽取视频帧字幕校对',
      );
    }
    if (speakerCount >= 2) addReceiptPill(`${speakerCount} 位说话人`, 'is-info');
    if (subtitleAnchorUsed) addReceiptPill('软字幕锚点', 'is-info');
    if (fidelityFallback) addReceiptPill('保真降级', 'is-warn', '整理稿未通过保真校验，已保留原话排版，可点击重新整理');
    const showStripDoubt = state.tab === 'final'
      && state.hasDoubtSection
      && !state.readerTruncated
      && typeof AppApi.stripDoubtSection === 'function';
    if (showStripDoubt) {
      const stripBtn = document.createElement('button');
      stripBtn.type = 'button';
      stripBtn.id = 'readerStripDoubtBtn';
      stripBtn.className = 'reader-verify-pill is-idle';
      stripBtn.disabled = verifyActionBusy || running;
      stripBtn.textContent = I18n.t('清除文末存疑');
      stripBtn.onclick = () => stripDoubtSection(doc);
      wrapNodes.push(stripBtn);
    }
    wrap.replaceChildren(...wrapNodes);

    if (!done || !state.verifyOpen) {
      panel.hidden = true;
      panel.replaceChildren();
      return;
    }
    panel.hidden = false;
    panel.className = `reader-verify-panel is-${meta.verdict}`;
    const issues = Array.isArray(meta.issues) ? meta.issues : [];
    const verdictLabel = I18n.t(meta.verdict === 'pass' ? '核验通过' : meta.verdict === 'warning' ? '存在存疑项' : '建议重点复核');
    const timeLabel = shortTimestamp(meta.checkedAt);

    const head = document.createElement('div');
    head.className = 'verify-panel-head';
    const left = document.createElement('div');
    left.className = 'verify-panel-title';
    const badge = document.createElement('span');
    badge.className = `verify-verdict-chip is-${meta.verdict}`;
    badge.textContent = verdictLabel;
    left.append(badge);
    if (meta.score) {
      const scoreEl = document.createElement('span');
      scoreEl.className = 'verify-score';
      scoreEl.textContent = `${meta.score} 分`;
      left.append(scoreEl);
    }
    if (timeLabel) {
      const timeEl = document.createElement('span');
      timeEl.className = 'verify-time';
      timeEl.textContent = timeLabel;
      left.append(timeEl);
    }
    const right = document.createElement('div');
    right.className = 'verify-panel-actions';
    if (issues.length && typeof AppApi.resolveVerifyIssue === 'function') {
      const dismissAll = document.createElement('button');
      dismissAll.type = 'button';
      dismissAll.id = 'verifyDismissAllBtn';
      dismissAll.className = 'btn ghost small';
      dismissAll.disabled = verifyActionBusy;
      dismissAll.textContent = I18n.t('全部忽略');
      dismissAll.onclick = () => resolveVerify(doc, -1, 'dismiss_all');
      right.append(dismissAll);
    }
    const rerun = document.createElement('button');
    rerun.type = 'button'; rerun.className = 'btn ghost small';
    rerun.disabled = verifyActionBusy;
    rerun.textContent = I18n.t('重新核验');
    rerun.onclick = () => runVerify(doc);
    const collapse = document.createElement('button');
    collapse.type = 'button'; collapse.className = 'btn ghost small';
    collapse.textContent = I18n.t('收起');
    collapse.onclick = () => { state.verifyOpen = false; renderVerifyUi(); };
    right.append(rerun, collapse);
    head.append(left, right);

    const summary = document.createElement('p');
    summary.className = 'verify-panel-summary';
    summary.textContent = meta.summary || I18n.t(meta.verdict === 'pass' ? '已对照原始转写核查，未发现明显幻听、错词或事实偏差。' : '请结合下方问题列表对照原文复核。');

    panel.replaceChildren(head, summary);
    if (issues.length) {
      const list = document.createElement('div');
      list.className = 'verify-issue-list';
      issues.forEach((item, idx) => {
        const card = document.createElement('div');
        card.className = `verify-issue-item is-${item.severity || 'medium'}`;
        const metaRow = document.createElement('div');
        metaRow.className = 'verify-issue-meta';
        const cat = document.createElement('span');
        cat.className = 'verify-issue-cat';
        cat.textContent = I18n.t(VERIFY_CATEGORY_LABELS[item.category] || item.category || '待确认');
        const sev = document.createElement('span');
        sev.className = `verify-issue-sev is-${item.severity || 'medium'}`;
        sev.textContent = `${I18n.t('风险：')}${I18n.t(VERIFY_SEVERITY_LABELS[item.severity] || '中')}`;
        metaRow.append(cat, sev);
        if (item.timestamp) {
          const ts = window.TranscriptReplay?.timecode(item.timestamp, doc.task_id) || document.createElement('span');
          ts.className = 'verify-issue-ts';
          if (!ts.textContent) ts.textContent = '[' + item.timestamp + ']';
          metaRow.append(ts);
        }
        card.append(metaRow);
        if (item.quote) {
          const quote = document.createElement('div');
          quote.className = 'verify-issue-quote';
          quote.textContent = `「${item.quote}」`;
          card.append(quote);
        }
        const desc = document.createElement('div');
        desc.className = 'verify-issue-desc';
        desc.textContent = item.issue || '';
        card.append(desc);
        if (item.suggestion) {
          const sug = document.createElement('div');
          sug.className = 'verify-issue-sug';
          sug.textContent = `${I18n.t('建议：')}${item.suggestion}`;
          card.append(sug);
        }
        if (typeof AppApi.resolveVerifyIssue === 'function') {
          const actions = document.createElement('div');
          actions.className = 'verify-issue-actions';
          const rep = inferVerifyReplacement(item);
          const canApply = state.tab === 'final'
            && !state.readerTruncated
            && Boolean(item.quote && rep && rep !== item.quote);
          if (canApply) {
            const applyBtn = document.createElement('button');
            applyBtn.type = 'button';
            applyBtn.className = 'btn small verify-apply-btn';
            applyBtn.disabled = verifyActionBusy;
            applyBtn.textContent = I18n.t('采纳替换');
            applyBtn.title = `替换为「${rep}」`;
            applyBtn.onclick = () => resolveVerify(doc, idx, 'apply', rep);
            actions.append(applyBtn);
          }
          const dismissBtn = document.createElement('button');
          dismissBtn.type = 'button';
          dismissBtn.className = 'btn ghost small verify-dismiss-btn';
          dismissBtn.disabled = verifyActionBusy;
          dismissBtn.textContent = I18n.t('忽略');
          dismissBtn.onclick = () => resolveVerify(doc, idx, 'dismiss');
          actions.append(dismissBtn);
          card.append(actions);
        }
        list.append(card);
      });
      panel.append(list);
    }
  }

  function showDistillDialog(doc, preset = null) {
    const settings = AppState.settings || {};
    const billing = settings.agent_billing_mode === "hosted";
    const prefs = loadDistillPrefs();
    const initialMode = (preset?.mode || prefs.mode) === "rewrite_length" ? "rewrite_length" : "essence";
    const rawInitialChars = Number(preset?.targetChars || prefs.targetChars || 800);
    const initialChars = Number.isFinite(rawInitialChars) && rawInitialChars >= 100 && rawInitialChars <= 10000 ? Math.round(rawInitialChars) : 800;
    const initialProfile = typeof (preset?.profile ?? prefs.profile) === "string" ? (preset?.profile ?? prefs.profile) : "";
    const initialInstruction = typeof preset?.instruction === "string" ? preset.instruction : "";
    const customProfiles = Array.isArray(settings.agent_custom_profiles) ? settings.agent_custom_profiles : [];
    const customOptions = customProfiles
      .filter(p => p && p.id && p.name)
      .map(p => `<option value="custom:${String(p.id).replace(/"/g, '&quot;')}">${String(p.name).replace(/[<>&]/g, '')}</option>`)
      .join("");
    const selection = preset?.selection;
    const sourceChars = selection ? readableCharCount(selection) : doc.task_id === state.selectedId && state.tab !== 'distill' && state.readerText
      ? readableCharCount(state.readerText) : 0;
    const safeTitle = String(doc.title || '当前文稿').replace(/[<>&"]/g, ch => ({'<':'&lt;','>':'&gt;','&':'&amp;','"':'&quot;'}[ch]));
    const modeIcons = {
      essence: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3l1.8 4.8L18.6 9.6l-4.8 1.8L12 16.2l-1.8-4.8-4.8-1.8 4.8-1.8Z"/><path d="M19 15.5l.7 1.8 1.8.7-1.8.7-.7 1.8-.7-1.8-1.8-.7 1.8-.7Z"/></svg>',
      rewrite: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 7h16M4 12h11M4 17h8"/><path d="m17 15 3 3-3 3"/></svg>',
    };
    const quickChipHtml = DISTILL_QUICK_CHIPS
      .map(chip => `<button type="button" class="distill-chip" data-chip="${chip}">${chip}</button>`)
      .join("");
    const mask = openModal(
      selection ? I18n.t("仅提炼选中文字") : I18n.t("AI 提炼与改写"),
      `<div class="distill-dialog-content">
         <div class="distill-doc-strip" title="${safeTitle}">
           <span class="distill-doc-strip-title" data-i18n-skip>${safeTitle}</span>
           ${sourceChars ? `<span class="distill-doc-strip-chars">原文约 ${sourceChars.toLocaleString('zh-CN')} 字</span>` : ''}
         </div>
         <div class="modal-field distill-field">
           <label>处理方式</label>
           <div class="distill-mode-grid" role="radiogroup" aria-label="AI 提炼方式">
             <button type="button" class="distill-mode-card${initialMode === 'essence' ? ' active' : ''}" data-distill-mode="essence" role="radio" aria-checked="${initialMode === 'essence'}" tabindex="${initialMode === 'essence' ? '0' : '-1'}">
               <span class="distill-mode-head">${modeIcons.essence}<strong>提取精华</strong></span>
               <span>结论 + 关键要点 + 行动项</span>
             </button>
             <button type="button" class="distill-mode-card${initialMode === 'rewrite_length' ? ' active' : ''}" data-distill-mode="rewrite_length" role="radio" aria-checked="${initialMode === 'rewrite_length'}" tabindex="${initialMode === 'rewrite_length' ? '0' : '-1'}">
               <span class="distill-mode-head">${modeIcons.rewrite}<strong>按字数重写</strong></span>
               <span>改写为指定篇幅成篇中文稿</span>
             </button>
           </div>
         </div>
         <div id="distillLengthFields" class="distill-length-panel"${initialMode !== 'rewrite_length' ? ' hidden' : ''}>
           <div class="modal-field distill-field">
             <label for="distillTargetChars">目标字数</label>
             <div class="distill-presets">
               <button type="button" class="btn ghost small" data-chars="300">300 字</button>
               <button type="button" class="btn ghost small" data-chars="800">800 字</button>
               <button type="button" class="btn ghost small" data-chars="1500">1500 字</button>
               <button type="button" class="btn ghost small" data-chars="3000">3000 字</button>
               <label class="distill-chars-wrap">
                 <input id="distillTargetChars" class="ctrl distill-chars-input" type="number" min="100" max="10000" step="50" value="${initialChars}" aria-label="自定义目标字数" />
                 <span>字</span>
               </label>
             </div>
           </div>
           <div class="modal-field distill-field">
             <label for="distillProfile">写作风格</label>
             <select id="distillProfile" class="ctrl" style="width:100%">
               <option value="">默认平衡风格</option>
               <option value="knowledge">知识干货（原理与方法）</option>
               <option value="consulting">专业咨询（结论先行）</option>
               <option value="emotional_copy">情绪叙事（细腻有画面感）</option>
               ${customOptions}
             </select>
           </div>
         </div>
         <div class="modal-field distill-field">
           <label for="distillInstruction">补充要求（可选）</label>
           <textarea id="distillInstruction" class="ctrl distill-instruction-input" rows="2" maxlength="300" placeholder="例如：突出真实案例与数据，改成适合口播的节奏"></textarea>
           <div class="distill-chip-row">${quickChipHtml}</div>
         </div>
       </div>`,
      `<span class="distill-foot-hint">保留多版历史（${billing ? "托管积分" : "BYOK 密钥"}）</span><div class="distill-foot-actions"><button class="btn ghost" id="distillCancel" type="button">取消</button><button class="btn primary" id="distillStart" type="button">开始生成</button></div>`,
    );
    mask.querySelector(".modal")?.classList.add("is-distill-dialog");
    if (selection) {
      const strip = mask.querySelector('.distill-doc-strip-title');
      strip.textContent = selection;
      strip.parentElement.title = selection;
    }
    let selectedMode = initialMode;
    const lengthBox = mask.querySelector("#distillLengthFields");
    const charsInput = mask.querySelector("#distillTargetChars");
    const profileSelect = mask.querySelector("#distillProfile");
    const instructionInput = mask.querySelector("#distillInstruction");
    const presetButtons = [...mask.querySelectorAll(".distill-presets [data-chars]")];
    const modeCards = [...mask.querySelectorAll("[data-distill-mode]")];
    const quickChips = [...mask.querySelectorAll(".distill-chip")];
    if (profileSelect && [...profileSelect.options].some(o => o.value === initialProfile)) {
      profileSelect.value = initialProfile;
    }
    instructionInput.value = initialInstruction;
    const syncPresets = () => {
      const current = String(charsInput.value || "").trim();
      presetButtons.forEach(btn => btn.classList.toggle("active", btn.dataset.chars === current));
    };
    const syncChips = () => {
      const text = instructionInput.value;
      quickChips.forEach(chip => chip.classList.toggle("active", text.includes(chip.dataset.chip)));
    };
    syncPresets();
    syncChips();
    const applyDistillMode = (card) => {
      selectedMode = card.dataset.distillMode;
      modeCards.forEach(c => {
        const on = c === card;
        c.classList.toggle("active", on);
        c.setAttribute("aria-checked", String(on));
        c.tabIndex = on ? 0 : -1;
      });
      lengthBox.hidden = selectedMode !== "rewrite_length";
    };
    modeCards.forEach(card => {
      card.onclick = () => applyDistillMode(card);
    });
    window.bindRovingKeys?.(mask.querySelector(".distill-mode-grid"), '[role="radio"]', applyDistillMode);
    presetButtons.forEach(btn => {
      btn.onclick = () => { charsInput.value = btn.dataset.chars; syncPresets(); };
    });
    quickChips.forEach(chip => {
      chip.onclick = () => {
        const token = chip.dataset.chip;
        const parts = instructionInput.value.split(/[；;，,]/).map(s => s.trim()).filter(Boolean);
        const idx = parts.indexOf(token);
        if (idx >= 0) parts.splice(idx, 1);
        else parts.push(token);
        instructionInput.value = parts.join("；").slice(0, 300);
        syncChips();
        instructionInput.focus();
      };
    });
    instructionInput.oninput = syncChips;
    charsInput.oninput = syncPresets;
    mask.querySelector("#distillCancel").onclick = closeModal;
    mask.querySelector("#distillStart").onclick = async () => {
      const targetChars = selectedMode === "rewrite_length" ? parseInt(charsInput.value, 10) : 0;
      if (selectedMode === "rewrite_length" && (!Number.isFinite(targetChars) || targetChars < 100 || targetChars > 10000)) {
        toast("目标字数需在 100–10000 字之间", "error");
        charsInput.focus();
        return;
      }
      const profile = selectedMode === "rewrite_length" ? profileSelect.value : "";
      const instruction = instructionInput.value.trim();
      saveDistillPrefs({
        mode: selectedMode,
        targetChars: selectedMode === "rewrite_length" ? targetChars : (prefs.targetChars || 800),
        profile: selectedMode === "rewrite_length" ? profile : (prefs.profile || ""),
      });
      const startBtn = mask.querySelector("#distillStart");
      startBtn.disabled = true;
      try {
        const result = await AppApi.distillText(doc.task_id, selectedMode, targetChars, profile, instruction, selection);
        if (!result?.ok) throw new Error(result?.error || "生成未能开始");
        closeModal();
        if (doc.task_id !== state.selectedId || AppState.currentView !== "library") toast(selectedMode === "essence" ? "已开始提取精华，完成后可在「精简稿」查看" : `已开始 AI 改写（约 ${targetChars} 字），完成后可在「精简稿」查看`);
        startDistillPoll(doc.task_id, selectedMode, targetChars);
        distillActivity.get(doc.task_id).preset = {selection, mode:selectedMode, targetChars, profile, instruction};
      } catch (error) {
        if (startBtn.isConnected) startBtn.disabled = false;
        toast(error.message || "生成未能开始", "error");
      }
    };
  }

  /* 重新转写…（TASK-8.24：可选模式）与 翻译… 弹窗 */
  const retranscribing = new Set();

  function showRetranscribeDialog(doc) {
    const settings = AppState.settings || {};
    if (settings.reorganize_no_remind === true) {
      submitRetranscription([doc], settings.reorganize_last_mode || 'article', settings.reorganize_last_level ?? 'auto');
    } else retranscribeDialog([doc], 0, false);
  }

  function retranscribeDialog(docs, omitted, batch) {
    const settings = AppState.settings || {};
    const id = batch ? 'batchRetranscribe' : 'retranscribe';
    const title = batch ? `批量重新转写（${docs.length} 篇）` : '重新转写';
    const mask = openModal(title,
      `${batch ? '' : '<p class="transcribe-target" data-i18n-skip></p>'}
       <div class="modal-field"><label for="${id}Mode">转写模式</label>
        <select id="${id}Mode" class="ctrl">
          <option value="default">沿用当前设置</option>
          <option value="raw">仅原稿</option>
          <option value="article">原稿与 AI 整理稿</option>
        </select></div>
       <div class="modal-field"><label for="${id}Level">整理力度</label>
        <select id="${id}Level" class="ctrl">
          <option value="">沿用当前设置</option>
          <option value="auto">智能（按内容自选）</option>
          <option value="light">轻整理（保真）</option>
          <option value="balanced">适度整理（平衡）</option>
          <option value="structured">结构整理（成篇）</option>
          <option value="rewrite">精炼改写（自由）</option>
        </select></div>
       ${batch ? '' : '<label class="check-row"><input type="checkbox" id="retranscribeNoRemind">下次直接使用本次选择</label>'}
       <p class="modal-note" role="status"></p>
       ${omitted ? `<p class="modal-note">已跳过 ${omitted} 篇缺少本机源文件的文稿。</p>` : ''}`,
      `<button class="btn ghost" id="${id}Cancel" type="button">取消</button>
       <button class="btn primary" id="${id}Start" type="button">${batch ? '开始批量转写' : '开始转写'}</button>`);
    if (!batch) mask.querySelector('.transcribe-target').textContent = docs[0].title || '当前文本';
    const mode = mask.querySelector('#' + id + 'Mode');
    const level = mask.querySelector('#' + id + 'Level');
    const start = mask.querySelector('#' + id + 'Start');
    mode.value = settings.reorganize_last_mode || 'article';
    level.value = settings.reorganize_last_level ?? 'auto';
    mask.querySelector('#' + id + 'Cancel').onclick = closeModal;
    const sync = () => {
      const withAI = mode.value === 'article' || (mode.value === 'default' && !!settings.agent_enabled);
      level.parentElement.hidden = !withAI;
      level.disabled = !withAI;
      mask.querySelector('[role=status]').textContent = I18n.t(withAI
        ? '生成原稿和整理稿，AI 整理会消耗额度。' : '仅生成原稿，不使用 AI 整理。');
    };
    mode.onchange = sync;
    sync();
    start.onclick = () => submitRetranscription(docs, mode.value, level.value, mask, batch);
  }

  async function submitRetranscription(docs, mode, level, mask = null, batch = false) {
    const ids = docs.map(doc => doc.task_id);
    if (ids.some(id => retranscribing.has(id))) {
      toast('正在提交转写任务');
      return;
    }
    ids.forEach(id => retranscribing.add(id));
    const start = mask?.querySelector('.modal-foot .primary');
    if (start) start.disabled = true;
    try {
      if (!batch && mask) {
        const skip = mask.querySelector('#retranscribeNoRemind').checked;
        const patch = {reorganize_no_remind:skip, reorganize_last_mode:mode, reorganize_last_level:level};
        const saved = await AppApi.saveSettings(patch);
        if (saved?.ok === false) throw new Error(saved.error || '保存失败');
        AppState.settings = {...AppState.settings, ...patch};
        if (!mask.isConnected) return;
      }
      const result = await AppApi.retranscribe(ids, mode, mode === 'raw' ? '' : level);
      if (!result?.ok) throw new Error(result?.error || '重新转写失败');
      if (!result.created?.length) throw new Error('已在队列中或原文件不可用');
      if (mask?.isConnected) closeModal();
      const taskIds = result.created.map(id => 'job:' + id);
      const skipped = result.skipped?.length || 0;
      const detail = batch ? `已提交 ${taskIds.length} 篇重新转写` + (skipped ? `，跳过 ${skipped} 篇` : '') : '已提交重新转写';
      toast(I18n.t(detail), 'success', {
        title: batch ? I18n.t('批量重新转写') : docs[0].title,
        targetKey: taskIds,
        actionLabel: '查看任务',
        onAction: () => MaterialNavigation.go('workbench', {taskIds}),
      });
      await Workbench.refreshAll();
    } catch (error) {
      toast(error.message || '重新转写失败', 'error');
    } finally {
      ids.forEach(id => retranscribing.delete(id));
      if (start?.isConnected) start.disabled = false;
    }
  }

  function showTranslateDialog(doc) {
    const billing = (AppState.settings || {}).agent_billing_mode === "hosted";
    const mask = openModal(
      `翻译「${doc.title || '当前文本'}」`,
      `<div class="modal-field"><label for="translateDirection">翻译方向</label>
        <select id="translateDirection" class="ctrl" style="width:100%">
          <option value="auto">自动检测（中文→英文 / 英文→中文）</option>
          <option value="zh-en">中文 → 英文</option>
          <option value="en-zh">英文 → 中文</option>
        </select></div>
       <div class="modal-field"><label for="translateDisplay">首选阅读方式</label>
        <select id="translateDisplay" class="ctrl" style="width:100%">
          <option value="replace">原文替换（译文直接替换正文显示）</option>
          <option value="segments">逐段对照（每段原文下附译文）</option>
          <option value="page">整页翻译（完整译文单独成页）</option>
        </select></div>
       <p class="modal-note">${billing ? "托管模式：翻译按 AI 积分计费（与整理同口径）。" : "BYOK 模式：使用自配 API Key 翻译。"}优先翻译整理稿，整理稿不可用时使用原始转写。新译文完成后替换旧译文。</p>`,
      `<button class="btn ghost" id="translateCancel" type="button">取消</button><button class="btn primary" id="translateStart" type="button">开始翻译</button>`,
    );
    mask.querySelector("#translateCancel").onclick = closeModal;
    mask.querySelector("#translateStart").onclick = async () => {
      const direction = mask.querySelector("#translateDirection").value;
      const display = mask.querySelector("#translateDisplay").value;
      mask.querySelector("#translateStart").disabled = true;
      try {
        const result = await AppApi.translateText(doc.task_id, direction);
        if (!result?.ok) throw new Error(result?.error || "翻译未能开始");
        closeModal();
        toast(I18n.t('翻译已开始，完成后可在文稿中查看'));
        startTranslationPoll(doc.task_id, display);
      } catch (error) {
        mask.querySelector("#translateStart").disabled = false;
        toast(error.message || "翻译未能开始", "error");
      }
    };
  }

  function renderDocs() {
    syncCatalogInfo();
    const next = docRows.get(state.selectedId);
    if (currentRow && next !== currentRow) {
      currentRow.classList.remove('selected', 'is-previewing');
      currentRow.querySelector('.doc-open').setAttribute('aria-current', 'false');
    }
    if (next) {
      next.classList.toggle('selected', !state.selectMode);
      next.classList.toggle('is-previewing', state.selectMode && state.selectPreviewOpen);
      if (next !== currentRow) next.querySelector('.doc-open').setAttribute('aria-current', 'true');
    }
    currentRow = next;
  }

  function openMatch(doc, index, direction = 0) {
    const hit = activeSearchHits()?.get(doc.task_id);
    const match = hit?.matches[index];
    if (!match || !state.query) return;
    const query = state.query;
    const locate = () => {
      if (state.query !== query || state.selectedId !== doc.task_id || state.editing) return;
      const body = document.getElementById('readerBody');
      search.locate(body, state.readerText, hit, index, (next, step) => openMatch(doc, next, step));
      if (direction) document.querySelector('#readerMatches [data-step="' + direction + '"]')?.focus({preventScroll:true});
      else if (!document.getElementById('libList')?.clientWidth) focusReaderHeading();
      saveReadingPosition();
    };
    if (direction && state.tab === match.tab && (!match.version_id || state.distillVersionId === match.version_id)) {
      locate();
      return;
    }
    saveReadingPosition(); chooseDocument(doc, match.tab);
    renderDocs(); renderListStatus();
    loadReader(doc.task_id, true, {full:true, versionId:match.version_id, locate});
  }

  async function loadReader(taskId, rebuildTabs, options = {}) {
    const body = document.getElementById("readerBody");
    if (!body) return;
    saveReadingPosition(); renderedReading = null;
    state.comparing = false; body.classList.remove('is-comparing');
    const requestedTab = state.tab, serial = ++readerRequest;
    const requestFull = options?.full === true;
    const requestVersion = requestedTab === 'distill' && typeof options?.versionId === 'string' ? options.versionId : '';
    state.editing = false; state.readerReady = false;
    state.readerText = "";
    state.readerRevision = null;
    state.readerTruncated = false;
    state.translationData = null;
    state.translationNotice = '';
    if (taskId !== translationViewTask) state.translationView = "off";
    updateReaderActions();
    renderTranslationTabs();
    if (rebuildTabs) renderTabs(currentDoc());
    replaceReaderContent('<div class="reader-empty" role="status"><div class="big">正在读取文本</div></div>');
    try {
      const data = await (requestedTab === 'timeline' ? AppApi.transcriptTimeline(taskId) : requestFull || requestVersion
        ? AppApi.reader(taskId, requestedTab, requestFull, requestVersion)
        : AppApi.reader(taskId, requestedTab));
      if (serial !== readerRequest || taskId !== state.selectedId || requestedTab !== state.tab || AppState.currentView !== "library" || !body.isConnected) return;
      if (!data || !data.ok) {
        showReaderError(data?.error || '文件不可用', taskId, data?.code === 'version_missing' ? {} : options);
        updateReaderActions();
        return;
      }
      state.tab = ['final', 'raw', 'distill'].includes(data.tab) ? data.tab : requestedTab;
      state.readerReady = true;
      state.readerText = data.text || "";
      state.readerRevision = typeof data.revision === "string" ? data.revision : null;
      state.readerTruncated = !!data.truncated;
      state.readerFullOverLimit = Boolean(data.full_loaded && !data.revision);
      state.hasDoubtSection = data.has_doubt_section === true
        || (state.tab === 'final' && DOUBT_HEADING_RE.test(state.readerText));
      const prevVerifyTask = state.verifyMeta?.taskId;
      state.verifyMeta = {
        taskId,
        status: String(data.verify_status || ''),
        verdict: String(data.verify_verdict || ''),
        score: Number(data.verify_score) || 0,
        autoFixed: Number(data.verify_auto_fixed_count) || 0,
        verifyVisionUsed: data.verify_vision_used === true,
        verifyVisionFrames: Number(data.verify_vision_frames) || 0,
        doubtsResolved: Number(data.agent_doubts_resolved) || 0,
        visionNotesCount: Number(data.agent_vision_notes_count) || 0,
        fidelityFallback: data.agent_fidelity_fallback === true,
        speakerCount: Number(data.speaker_count) || 0,
        subtitleAnchorUsed: data.subtitle_anchor_used === true,
        summary: String(data.verify_summary || ''),
        issues: Array.isArray(data.verify_issues) ? data.verify_issues : [],
        checkedAt: String(data.verify_checked_at || ''),
        model: String(data.verify_model || ''),
        error: String(data.verify_error || ''),
        lowConfidence: data.asr_low_confidence === true,
      };
      if (options.openVerify) state.verifyOpen = true;
      else if (prevVerifyTask !== taskId) state.verifyOpen = false;
      // Revision tokens include the lookup key. The default lookup and an
      // explicit selection of the newest version intentionally differ.
      state.readerVersionParam = requestVersion;
      state.distillVersionId = state.tab === 'distill' ? (requestVersion || String(data.distill_run_id || '')) : '';
      state.distillMeta = state.tab === 'distill' ? {
        mode: data.distill_mode || '',
        targetChars: data.distill_target_chars || '',
        actualChars: Number(data.distill_actual_chars) || readableCharCount(data.text || ''),
        profile: data.distill_profile || '',
        instruction: data.distill_instruction || '',
        createdAt: data.distill_created_at || '',
        runId: String(data.distill_run_id || ''),
        versions: Array.isArray(data.distill_versions) ? data.distill_versions : [],
      } : null;
      const html = state.tab === 'timeline' ? '' : Markdown.render(data.text);
      let distillBar = null;
      if (state.tab === 'distill') {
        const meta = state.distillMeta;
        const isRewrite = meta.mode === 'rewrite_length';
        const modeText = I18n.t(isRewrite ? 'AI 按字数改写' : '精华速读');
        const charsText = isRewrite && meta.targetChars
          ? `约 ${meta.actualChars.toLocaleString('zh-CN')} 字 / 目标 ${meta.targetChars} 字`
          : `约 ${meta.actualChars.toLocaleString('zh-CN')} 字`;
        const styleText = distillProfileLabel(meta.profile);
        const timeText = shortTimestamp(meta.createdAt);

        const bar = document.createElement('div');
        bar.className = 'distill-meta-bar';
        bar.id = 'distillMetaBar';

        const info = document.createElement('div');
        info.className = 'distill-meta-info';
        const modeEl = document.createElement('span');
        modeEl.className = 'distill-meta-mode';
        modeEl.textContent = data.distill_source_tab === "selection" ? I18n.t("选段") + " / " + modeText : modeText;
        const charsEl = document.createElement('span');
        charsEl.className = 'distill-meta-chars';
        charsEl.textContent = charsText;
        info.append(modeEl, charsEl);

        if (styleText) {
          const styleEl = document.createElement('span');
          styleEl.className = 'distill-meta-pill';
          styleEl.dataset.i18nSkip = '';
          styleEl.textContent = styleText;
          info.append(styleEl);
        }
        if (timeText && meta.versions.length < 2) {
          const timeEl = document.createElement('span');
          timeEl.className = 'distill-meta-time';
          timeEl.textContent = timeText;
          info.append(timeEl);
        }
        if (meta.versions.length >= 2) {
          const versionSelect = document.createElement('select');
          versionSelect.id = 'distillVersionSelect';
          versionSelect.className = 'distill-version-select';
          versionSelect.setAttribute('aria-label', I18n.t('切换精简稿历史版本'));
          meta.versions.forEach((v, idx) => {
            const opt = document.createElement('option');
            const num = meta.versions.length - idx;
            const safeTarget = Number(v.target_chars) || 0;
            const vMode = v.mode === 'rewrite_length' && safeTarget ? `${safeTarget} 字改写` : '精华速读';
            const vTime = shortTimestamp(v.created_at);
            const suffix = idx === 0 ? '（最新）' : (vTime ? `（${vTime}）` : '');
            opt.value = String(v.run_id || '');
            opt.selected = opt.value === meta.runId;
            opt.textContent = `第 ${num} 版：${v.source_tab === "selection" ? I18n.t("选段") + " " : ""}${vMode}${suffix}`;
            versionSelect.append(opt);
          });
          versionSelect.onchange = () => {
            const chosen = versionSelect.value;
            if (chosen && chosen !== state.distillVersionId) {
              discardBefore(() => loadReader(taskId, false, {versionId: chosen}));
            }
          };
          info.append(versionSelect);
        }

        const actions = document.createElement('div');
        actions.className = 'distill-meta-actions';
        const rerunBtn = document.createElement('button');
        rerunBtn.type = 'button';
        rerunBtn.className = 'btn ghost small';
        rerunBtn.id = 'distillRerunBtn';
        rerunBtn.textContent = I18n.t(data.distill_source_tab === 'selection' ? '提炼全文' : '微调重跑');
        rerunBtn.onclick = () => {
          const doc = currentDoc();
          if (doc) showDistillDialog(doc, {
            mode: state.distillMeta?.mode,
            targetChars: Number(state.distillMeta?.targetChars) || 800,
            profile: state.distillMeta?.profile || '',
            instruction: state.distillMeta?.instruction || '',
          });
        };
        const copyPlainBtn = document.createElement('button');
        copyPlainBtn.type = 'button';
        copyPlainBtn.className = 'btn ghost small';
        copyPlainBtn.id = 'distillCopyPlainBtn';
        copyPlainBtn.textContent = I18n.t('复制纯文本');
        copyPlainBtn.onclick = () => copyReaderText({plain: true, inline: true});
        actions.append(rerunBtn, copyPlainBtn);

        bar.append(info, actions);
        if (meta.instruction) {
          const instEl = document.createElement('div');
          instEl.className = 'distill-meta-inst';
          instEl.dataset.i18nSkip = '';
          instEl.textContent = `要求：${meta.instruction}`;
          bar.append(instEl);
        }
        distillBar = bar;
      }
      replaceReaderContent(html, distillBar);
      if (state.tab === 'timeline') {
        // Subtitle text is literal and immutable. Keep it out of Markdown and
        // never recreate a raw file that the user's cleanup policy removed.
        const fragment = document.createDocumentFragment();
        for (const line of state.readerText.split(/\r?\n/)) {
          if (!line.trim()) continue;
          const paragraph = document.createElement('p');
          paragraph.textContent = line;
          fragment.append(paragraph);
        }
        body.append(fragment);
      }
      window.TranscriptReplay?.attach({
        taskId, root:body, text:state.readerText, title:currentDoc()?.title || data.title || taskId,
        info:data.replay, raw:(state.tab === 'raw' || state.tab === 'timeline') && !data.truncated,
      });
      if (['raw','timeline'].includes(state.tab) && !data.truncated)
        window.TranscriptExcerpts?.attach({taskId, root:body, info:data.replay});
      await document.fonts.ready;
      if (serial !== readerRequest || taskId !== state.selectedId || AppState.currentView !== 'library') return;
      updateReaderActions(state.tab);
      renderTranslationTabs();
      refreshTranslationStatus(taskId);
      refreshDistillStatus(taskId);
      refreshVerifyStatus(taskId);
      if (state.translationView !== "off") {
        const desired = state.translationView; state.translationView = 'off';
        await setTranslationView(desired);
      }
      if (serial !== readerRequest || taskId !== state.selectedId || AppState.currentView !== 'library') return;
      restoreReadingPosition(taskId);
      options.locate?.();
      if (options.openVerify) document.getElementById('readerVerifyPanel')?.scrollIntoView({block:'nearest'});
      if (rebuildTabs) {
        renderTabs(currentDoc());
      }
    } catch (_) {
      if (serial !== readerRequest || taskId !== state.selectedId || requestedTab !== state.tab || AppState.currentView !== 'library' || !body.isConnected) return;
      state.readerReady = false;
      showReaderError('读取失败', taskId, options);
      updateReaderActions();
    }
  }

  function updateReaderActions() {
    LibraryClips.sync();
    const distill = document.getElementById("distillReaderBtn");
    const copy = document.getElementById("copyReaderBtn");
    const edit = document.getElementById("editReaderBtn");
    const save = document.getElementById("saveReaderBtn");
    const cancel = document.getElementById("cancelReaderBtn");
    const ready = state.readerReady && !!state.selectedId;
    const inTranslation = state.translationView !== "off";
    const editable = ready && state.tab !== 'timeline' && !state.readerTruncated && !state.readerFullOverLimit && !inTranslation && !state.comparing;
    const preview = ready && state.readerTruncated && !inTranslation && !state.comparing;
    const selected = currentDoc();
    const facts = document.getElementById('readerFactsBtn');
    facts.hidden = !ready || !state.readerText || state.editing || state.comparing || inTranslation || preview || state.selectMode;
    if (facts.hidden) ReaderFacts.close();
    document.getElementById('readerPlaySource').hidden = !hasSource(selected) || state.editing || state.comparing;
    document.querySelector('#libraryCommands .reader-actions').hidden = state.selectMode ? !state.selectPreviewOpen : !selected;
    if (distill) {
      distill.hidden = state.editing || state.comparing;
      distill.disabled = !selected || !(selected.has_raw || selected.has_final);
      distill.title = I18n.t('提取精华或按指定字数 AI 改写（单独存放，不覆盖原整理稿）');
    }
    if (copy) {
      const group = document.getElementById('readerCopy');
      const format = document.getElementById('copyReaderFormat');
      group.hidden = preview || state.editing;
      copy.disabled = !ready || state.comparing || !(inTranslation ? state.translationData?.text : state.readerText);
      format.disabled = copy.disabled;
      format.hidden = !inTranslation && state.tab === 'timeline';
      if (group.hidden || copy.disabled || copyView !== state.translationView) {
        resetCopyFeedback(copy);
        if (activeMenu?._anchor === format) closeContextMenu();
      }
      copyView = state.translationView;
      copy.title = I18n.t(inTranslation ? '复制译文' : state.tab === 'timeline' ? '复制时间轴原句' : state.tab === 'raw' ? '复制原始转写' : state.tab === 'distill' ? '复制精简稿' : '复制整理稿');
    }
    document.getElementById("readerPreviewNotice").hidden = !preview;
    if (edit) {
      edit.hidden = state.editing || state.tab === 'timeline'; edit.disabled = !editable;
      if (!editable) delete edit.dataset.saved;
    }
    const editor = document.querySelector('#readerBody .reader-editor');
    const saving = pendingSaves.has(state.selectedId + '@' + state.tab);
    if (save) { save.hidden = !state.editing; save.disabled = saving || editor?.dataset.needsLatest === 'true'; }
    if (cancel) cancel.hidden = !state.editing;
    const status = document.getElementById('readerSaveStatus');
    status.hidden = !state.editing;
    if (state.editing) {
      const label = saving ? '正在保存' : editor?.dataset.needsLatest === 'true' ? '待核对版本' : hasDraft() ? '未保存' : '未改动';
      const translated = I18n.t(label);
      if (status.textContent !== translated) status.textContent = translated;
    }
    const compare = document.getElementById('compareReaderBtn');
    if (compare) {
      const doc = currentDoc();
      compare.hidden = !state.comparing && !(doc?.has_final && doc?.has_raw);
      compare.disabled = !state.comparing && (!ready || compare.hidden);
      compare.textContent = I18n.t(state.comparing ? '退出对照' : '对照改动');
      compare.setAttribute('aria-pressed', String(state.comparing));
      compare.title = doc?.has_final && doc?.has_raw ? '对照原稿与整理稿' : '需要同时存在原稿和整理稿';
    }
  }

  let copyView = 'off', copyResetTimer, copyRequest = 0;
  function resetCopyFeedback(button) {
    ++copyRequest;
    clearTimeout(copyResetTimer);
    button.removeAttribute('aria-busy');
    delete button.dataset.copied;
  }

  async function copyReaderText({selection = '', plain = false, inline = false} = {}) {
    if (!state.readerReady || state.editing || state.comparing) return;
    const translated = state.translationView !== 'off';
    const raw = translated ? state.translationData?.text : state.readerText;
    if (!raw) return;
    const text = selection || (plain ? LibraryModel.stripMarkdown(raw) : raw);
    const tip = selection ? '已复制选中文字' : plain ? '纯文本已复制（已去除 Markdown 符号）'
      : translated ? '译文已复制' : state.readerTruncated ? '已复制可见部分'
      : state.tab === 'timeline' ? '已复制时间轴原句' : 'Markdown 已复制';
    if (!inline) return copyText(text, tip);
    const button = document.getElementById('copyReaderBtn');
    if (button.hasAttribute('aria-busy')) return;
    resetCopyFeedback(button);
    const request = copyRequest;
    button.setAttribute('aria-busy', 'true');
    const copied = await copyText(text, tip, {silent: true});
    if (request !== copyRequest || !button.isConnected) return;
    button.removeAttribute('aria-busy');
    if (!copied || state.editing || state.comparing) return;
    button.dataset.copied = 'true';
    copyResetTimer = setTimeout(() => resetCopyFeedback(button), 1350);
  }

  function formatLibBytes(bytes) {
    const num = Number(bytes) || 0;
    if (num <= 0) return "0 B";
    if (num >= 1024 ** 3) return (num / (1024 ** 3)).toFixed(2) + " GB";
    if (num >= 1024 ** 2) return (num / (1024 ** 2)).toFixed(1) + " MB";
    if (num >= 1024) return Math.round(num / 1024) + " KB";
    return num + " B";
  }

  function formatAgeDays(days) {
    const num = Number(days);
    if (!Number.isFinite(num) || num < 1) return "今天";
    const rounded = Math.round(num);
    return rounded === 1 ? "昨天" : `${rounded} 天前`;
  }

  function openLibraryCleaner() {
    closeContextMenu();
    const mask = openModal(
      "批量清理文稿",
      `<div class="cleaner-panel" id="libraryCleaner">
         <div class="cleaner-summary" id="lcSummary" role="status">正在统计文稿与关联视频…</div>
         <div class="cleaner-banner" id="lcShellBanner" hidden>
           <span id="lcShellText"></span>
           <button class="btn ghost small" id="lcCleanShellBtn" type="button">清理空壳记录</button>
         </div>
         <div class="cleaner-toolbar">
           <div class="cleaner-filters" id="lcFilters" role="group" aria-label="筛选条件">
             <button class="seg active" type="button" data-filter="all">全部文稿</button>
             <button class="seg" type="button" data-filter="older_7d">7 天前</button>
             <button class="seg" type="button" data-filter="older_30d">30 天前</button>
             <button class="seg" type="button" data-filter="older_90d">90 天前</button>
             <button class="seg" type="button" data-filter="with_video">含托管视频</button>
           </div>
           <select id="lcSort" class="ctrl cleaner-sort" aria-label="排序方式">
             <option value="oldest">最旧优先</option>
             <option value="newest">最新优先</option>
             <option value="size_desc">占用最大</option>
           </select>
         </div>
         <div class="cleaner-tier cleaner-tier-row">
           <input id="lcSearch" class="ctrl cleaner-search" type="search" placeholder="搜索标题或标签…" aria-label="搜索待清理文稿" spellcheck="false">
           <select id="lcTagSelect" class="ctrl cleaner-tag-select" aria-label="按标签筛选待清理文稿">
             <option value="">全部标签</option>
           </select>
           <select id="lcTier" class="ctrl cleaner-tier-select" aria-label="清理范围">
             <option value="texts">仅删除文稿（保留视频与任务记录）</option>
             <option value="files">删除文稿和托管下载视频（保留任务记录）</option>
             <option value="all">删除文件并移除任务记录</option>
           </select>
         </div>
         <div class="cleaner-list" id="lcList" role="list" aria-label="可批量清理的文稿"></div>
       </div>`,
      `<div class="cleaner-foot">
         <div class="cleaner-foot-left">
           <button class="btn ghost small" id="lcSelectAll" type="button" disabled>全选当前</button>
           <button class="btn ghost small" id="lcInvert" type="button" disabled>反选</button>
           <button class="btn ghost small" id="lcSelectNone" type="button" disabled>清空选择</button>
           <span class="cleaner-sel-info" id="lcSelInfo" role="status">已选 0 篇</span>
         </div>
         <div class="cleaner-foot-right">
           <button class="btn ghost" id="lcClose" type="button">关闭</button>
           <button class="btn danger" id="lcDelete" type="button" disabled>清理所选</button>
         </div>
       </div>`
    );
    mask.querySelector(".modal")?.classList.add("cleaner-modal");
    const summaryEl = mask.querySelector("#lcSummary");
    const shellBanner = mask.querySelector("#lcShellBanner");
    const shellText = mask.querySelector("#lcShellText");
    const cleanShellBtn = mask.querySelector("#lcCleanShellBtn");
    const filtersEl = mask.querySelector("#lcFilters");
    const sortEl = mask.querySelector("#lcSort");
    const searchEl = mask.querySelector("#lcSearch");
    const tagSelectEl = mask.querySelector("#lcTagSelect");
    const tierEl = mask.querySelector("#lcTier");
    const listEl = mask.querySelector("#lcList");
    const selAllBtn = mask.querySelector("#lcSelectAll");
    const invertBtn = mask.querySelector("#lcInvert");
    const selNoneBtn = mask.querySelector("#lcSelectNone");
    const selInfo = mask.querySelector("#lcSelInfo");
    const delBtn = mask.querySelector("#lcDelete");
    mask.querySelector("#lcClose").onclick = closeModal;

    let filterMode = "all";
    let sortBy = "oldest";
    let modalTagFilter = state.tagFilter || "";
    let searchQuery = "";
    let items = [];
    let visibleItems = [];
    let recycleBin = true;
    const selected = new Set();
    let lastCheckedIndex = -1;
    let busy = false;
    let loadSeq = 0;

    // Populate tag dropdown from cached tag index + current docs
    const populateCleanerTags = (sourceItems = []) => {
      const set = new Set(state.batchTagIndex.map(x => x.tag));
      for (const it of sourceItems) (it.tags || []).forEach(t => set.add(t));
      if (modalTagFilter) set.add(modalTagFilter);
      const prev = modalTagFilter;
      tagSelectEl.replaceChildren(new Option("全部标签", ""));
      for (const tag of set) if (tag) tagSelectEl.add(new Option(tag, tag));
      tagSelectEl.value = prev;
    };
    populateCleanerTags();

    function applySearchFilter() {
      const q = searchQuery.trim().toLowerCase();
      visibleItems = q
        ? items.filter(it => (it.title || "").toLowerCase().includes(q)
          || (it.tags || []).some(t => String(t).toLowerCase().includes(q)))
        : items.slice();
    }

    function syncSelection() {
      let bytes = 0;
      let count = 0;
      const includeVideo = tierEl.value !== "texts";
      for (const item of items) {
        if (selected.has(item.task_id)) {
          count += 1;
          bytes += (Number(item.size_bytes) || 0) + (includeVideo ? (Number(item.video_size_bytes) || 0) : 0);
        }
      }
      const visibleSelected = visibleItems.filter(it => selected.has(it.task_id)).length;
      selAllBtn.disabled = busy || !visibleItems.length || visibleSelected === visibleItems.length;
      invertBtn.disabled = busy || !visibleItems.length;
      selNoneBtn.disabled = busy || count === 0;
      delBtn.disabled = busy || count === 0;
      sortEl.disabled = tierEl.disabled = tagSelectEl.disabled = searchEl.disabled = busy;
      cleanShellBtn.disabled = busy || shellBanner.hidden;
      const modeHint = recycleBin ? "（移入回收站）" : "（永久删除）";
      selInfo.textContent = count > 0
        ? `已选 ${count} 篇，${formatLibBytes(bytes)}${modeHint}`
        : `已选 0 篇${modeHint}`;
    }

    function renderList() {
      applySearchFilter();
      lastCheckedIndex = -1;
      listEl.replaceChildren();
      if (!visibleItems.length) {
        const empty = document.createElement("div");
        empty.className = "cleaner-empty";
        empty.textContent = searchQuery.trim() ? "没有匹配该关键词的文稿。" : "当前筛选条件下没有匹配的文稿。";
        listEl.append(empty);
        syncSelection();
        return;
      }
      const frag = document.createDocumentFragment();
      visibleItems.forEach((item, idx) => {
        const row = document.createElement("label");
        row.className = "cleaner-row";
        row.setAttribute("role", "listitem");
        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.checked = selected.has(item.task_id);
        cb.addEventListener("click", (e) => {
          if (e.shiftKey && lastCheckedIndex >= 0 && lastCheckedIndex < visibleItems.length) {
            const targetState = cb.checked;
            const lo = Math.min(lastCheckedIndex, idx);
            const hi = Math.max(lastCheckedIndex, idx);
            const boxes = listEl.querySelectorAll('input[type="checkbox"]');
            for (let i = lo; i <= hi; i++) {
              const id = visibleItems[i].task_id;
              if (targetState) selected.add(id);
              else selected.delete(id);
              if (boxes[i]) boxes[i].checked = targetState;
            }
            syncSelection();
          } else {
            if (cb.checked) selected.add(item.task_id);
            else selected.delete(item.task_id);
            syncSelection();
          }
          lastCheckedIndex = idx;
          resetArm();
        });
        const info = document.createElement("div");
        info.className = "cleaner-row-main";
        const title = document.createElement("div");
        title.className = "cleaner-row-title";
        title.textContent = item.title || "未命名文稿";
        title.title = title.textContent;
        const meta = document.createElement("div");
        meta.className = "cleaner-row-meta";
        if (item.has_video) {
          const badge = document.createElement("span");
          badge.className = "cleaner-badge is-video";
          badge.textContent = `含视频 ${formatLibBytes(item.video_size_bytes)}`;
          meta.append(badge);
        }
        const detail = document.createElement("span");
        detail.textContent = [
          String(item.updated_at || "").slice(0, 10),
          formatAgeDays(item.age_days),
          item.tags?.length ? item.tags.slice(0, 3).join("/") : "",
        ].filter(Boolean).join("，");
        meta.append(detail);
        info.append(title, meta);
        const size = document.createElement("span");
        size.className = "cleaner-row-size";
        size.textContent = formatLibBytes(item.size_bytes);
        row.append(cb, info, size);
        frag.append(row);
      });
      listEl.append(frag);
      syncSelection();
    }

    let armedConfirmKey = "";
    const resetArm = () => {
      if (!armedConfirmKey) return;
      armedConfirmKey = "";
      if (delBtn.isConnected && !busy) {
        delBtn.textContent = I18n.t("清理所选");
        window.unlockButtonWidth?.(delBtn);
      }
    };

    async function load(preserveSelection = false) {
      resetArm();
      const seq = ++loadSeq;
      summaryEl.textContent = "正在统计文稿与关联视频…";
      const keptSelection = preserveSelection ? new Set(selected) : new Set();
      items = [];
      visibleItems = [];
      selected.clear();
      shellBanner.hidden = true;
      listEl.replaceChildren();
      syncSelection();
      try {
        const res = await AppApi.listCleanupCandidates("documents", filterMode, sortBy, modalTagFilter);
        if (seq !== loadSeq || !mask.isConnected) return;
        if (!res?.ok) throw new Error(res?.error || "统计失败");
        items = Array.isArray(res.items) ? res.items : [];
        if (preserveSelection && keptSelection.size) {
          const present = new Set(items.map(it => it.task_id));
          for (const id of keptSelection) if (present.has(id)) selected.add(id);
        }
        recycleBin = res.delete_to_recycle_bin !== false;
        populateCleanerTags(items);
        summaryEl.textContent = `在库文稿共 ${res.all_count || 0} 篇（${formatLibBytes(res.total_bytes)}），当前筛选 ${items.length} 篇` + (modalTagFilter ? `（标签：${modalTagFilter}）` : "") + "。";
        const shells = Number(res.empty_shell_count) || 0;
        shellBanner.hidden = shells <= 0;
        if (shells > 0) shellText.textContent = `${shells} 条任务缺少正文，仅清理记录，保留文件。`;
        renderList();
      } catch (err) {
        if (seq !== loadSeq || !mask.isConnected) return;
        summaryEl.textContent = err?.message || "读取失败，请重试";
      }
    }

    filtersEl.querySelectorAll("button[data-filter]").forEach(btn => {
      btn.onclick = () => {
        if (busy) return;
        filterMode = btn.dataset.filter || "all";
        filtersEl.querySelectorAll("button").forEach(b => b.classList.toggle("active", b === btn));
        load(false);
      };
    });
    sortEl.onchange = () => { sortBy = sortEl.value; load(true); };
    tagSelectEl.onchange = () => { modalTagFilter = tagSelectEl.value; load(false); };
    searchEl.oninput = () => { searchQuery = searchEl.value; resetArm(); renderList(); };
    selAllBtn.onclick = () => {
      visibleItems.forEach(item => selected.add(item.task_id));
      listEl.querySelectorAll('input[type="checkbox"]').forEach(cb => { cb.checked = true; });
      syncSelection();
    };
    invertBtn.onclick = () => {
      const boxes = listEl.querySelectorAll('input[type="checkbox"]');
      visibleItems.forEach((item, i) => {
        if (selected.has(item.task_id)) { selected.delete(item.task_id); if (boxes[i]) boxes[i].checked = false; }
        else { selected.add(item.task_id); if (boxes[i]) boxes[i].checked = true; }
      });
      syncSelection();
      resetArm();
    };
    selNoneBtn.onclick = () => {
      selected.clear();
      listEl.querySelectorAll('input[type="checkbox"]').forEach(cb => { cb.checked = false; });
      syncSelection();
    };
    cleanShellBtn.onclick = async () => {
      if (busy) return;
      busy = true; cleanShellBtn.disabled = true; syncSelection();
      try {
        const res = await AppApi.cleanEmptyShellJobs();
        if (!res?.ok) throw new Error(res?.error || "清理空壳记录失败");
        if (Array.isArray(res.tasks)) AppState.tasks = res.tasks;
        toast(res.removed > 0 ? `已清理 ${res.removed} 条空壳任务记录` : "没有可清理的空壳记录", "success");
        await load(true);
      } catch (err) {
        toast(err?.message || "清理失败", "error");
      } finally {
        busy = false;
        if (cleanShellBtn.isConnected) cleanShellBtn.disabled = false;
        syncSelection();
      }
    };
    delBtn.onclick = async () => {
      if (busy || !selected.size) return;
      const ids = [...selected];
      const tier = tierEl.value;
      if (state.editing && ids.includes(state.selectedId)) {
        toast("请先保存或取消当前文稿的修改", "error");
        return;
      }
      const needPermanentConfirm = !recycleBin && AppState.settings?.confirm_delete !== false;
      const confirmKey = `${tier}:${ids.length}:${ids[0]}:${ids[ids.length - 1]}`;
      if (needPermanentConfirm && armedConfirmKey !== confirmKey) {
        armedConfirmKey = confirmKey;
        window.lockButtonWidth?.(delBtn);
        delBtn.textContent = `确认永久清理 ${ids.length} 篇`;
        return;
      }
      armedConfirmKey = "";
      window.lockButtonWidth?.(delBtn);
      busy = true; delBtn.textContent = I18n.t("正在清理…"); syncSelection();
      try {
        const removedIds = [];
        let allOk = true;
        let lastError = "";
        for (let offset = 0; offset < ids.length; offset += 500) {
          const chunk = ids.slice(offset, offset + 500);
          const res = tier === "texts"
            ? await AppApi.deleteTexts(chunk)
            : await AppApi.deleteLibraryItems(chunk, tier === "all");
          if (Array.isArray(res?.removed)) removedIds.push(...res.removed);
          if (!res?.ok) {
            allOk = false;
            if (res?.error) lastError = res.error;
          }
        }
        const removed = removedIds.length;
        const failed = ids.length - removed;
        const removedSet = new Set(removedIds.map(id => String(id).startsWith("job:") ? String(id) : `job:${id}`));
        if (!allOk && !removed) throw new Error(lastError || "清理失败");
        if (allOk && failed === 0) {
          selected.clear();
          toast(`已清理 ${removed} 篇文稿`, "success");
        } else {
          for (const rid of removedSet) selected.delete(rid);
          toast(`已清理 ${removed} 篇，仍有 ${failed} 篇未能清理。${lastError || ""}`, "error");
        }
        if (state.selectedId && removedSet.has(state.selectedId)) {
          state.activeDoc = null;
          state.selectedId = null;
          state.readerReady = false;
          state.readerText = "";
        }
        await loadTagIndex();
        await loadDocs(false, true);
        await load(!allOk || failed > 0);
      } catch (err) {
        toast(err?.message || "清理失败，请重试", "error");
      } finally {
        busy = false;
        if (delBtn.isConnected) {
          delBtn.textContent = I18n.t("清理所选");
          window.unlockButtonWidth?.(delBtn);
        }
        syncSelection();
      }
    };
    tierEl.addEventListener("change", resetArm);
    selAllBtn.addEventListener("click", resetArm);
    selNoneBtn.addEventListener("click", resetArm);
    load(false);
  }

  function showBatchExportDialog(explicitIds = null) {
    const visibleIds = (Array.isArray(explicitIds) && explicitIds.length
      ? explicitIds
      : (state.docs || []).map(d => d.task_id)
    ).filter(Boolean);
    const isSelection = Array.isArray(explicitIds) && explicitIds.length > 0;
    if (!visibleIds.length) { toast("当前没有可导出的文稿", "error"); return; }
    const mask = openModal(
      isSelection ? `导出已选文稿（${visibleIds.length} 篇）` : "批量导出文稿",
      `<div class="modal-field">
         <label for="batchExportFormat">导出格式</label>
         <select id="batchExportFormat" class="ctrl" style="width:100%">
           <option value="md">Markdown 原格式（.md，保留标题与加粗）</option>
           <option value="txt">纯文本（.txt，去除 Markdown 符号，适合直接粘贴）</option>
         </select>
       </div>
       <p class="modal-note">将打包${isSelection ? "已选中的" : "当前列表中的"} ${visibleIds.length} 篇文稿（含已生成的精简稿）为一个 ZIP 压缩包。</p>`,
      `<button class="btn ghost" id="batchExportCancel" type="button">取消</button><button class="btn primary" id="batchExportConfirm" type="button">选择保存位置</button>`
    );
    mask.querySelector("#batchExportCancel").onclick = closeModal;
    const confirmBtn = mask.querySelector("#batchExportConfirm");
    confirmBtn.onclick = async () => {
      const plain = mask.querySelector("#batchExportFormat").value === "txt";
      confirmBtn.disabled = true;
      try {
        const picked = await AppApi.pickSaveFile(plain ? "FoilPage-纯文本导出.zip" : "FoilPage-文稿导出.zip");
        if (!picked?.ok || !picked.path) { confirmBtn.disabled = false; return; }
        const res = await AppApi.exportDocumentsZip(visibleIds, picked.path, plain);
        if (!res?.ok) throw new Error(res?.error || "导出失败，请重试");
        closeModal();
        toast(`已导出 ${res.count || visibleIds.length} 份文稿到 ZIP`);
      } catch (error) {
        if (confirmBtn.isConnected) confirmBtn.disabled = false;
        toast(error.message || "导出失败，请重试", "error");
      }
    };
  }

  function beginEditing() {
    if (state.tab === 'timeline') return;
    if (!state.readerReady || !state.selectedId || deleting.has(state.selectedId) || state.translationView !== 'off' || state.readerTruncated || state.comparing) return;
    saveReadingPosition();
    renderedReading = null;
    const body = document.getElementById("readerBody");
    if (!body) return;
    state.editing = true;
    replaceReaderContent('<section class="reader-edit-feedback" hidden><p role="status"></p><div></div></section>');
    const editor = document.createElement("textarea");
    editor.className = "reader-editor";
    editor.value = state.readerText;
    editor.setAttribute("aria-label", "Markdown 编辑器");
    editor.oninput = () => updateReaderActions();
    body.appendChild(editor);
    updateReaderActions();
    editor.focus();
  }

  async function saveEditing() {
    const editor = document.querySelector('#readerBody .reader-editor');
    if (!editor || !state.selectedId || !state.readerReady) return;
    const id = state.selectedId, tab = state.tab, text = editor.value, revision = state.readerRevision, key = id + '@' + tab;
    const versionParam = state.readerVersionParam;
    if (pendingSaves.has(key) || editor.dataset.needsLatest === 'true') return;
    if (!revision) {
      const msg = '缺少文稿版本校验信息，请重新加载最新稿件后再保存';
      showEditFeedback(editor, msg, true);
      toast(msg, 'error');
      updateReaderActions();
      return;
    }
    const current = () => AppState.currentView === 'library' && state.selectedId === id && state.tab === tab
      && state.editing && document.querySelector('#readerBody .reader-editor') === editor;
    pendingSaves.add(key); editor.readOnly = true; updateReaderActions();
    try {
      let result;
      try {
        result = await AppApi.updateReaderText(id, tab, text, revision, versionParam);
      }
      catch (_) {
        const latest = await AppApi.reader(id, tab, false, versionParam).catch(() => null);
        if (latest?.ok && !latest.truncated && latest.text === text) result = {ok: true};
        else if (latest?.ok && latest.revision === revision) result = {ok: false, error: '修改尚未写入，可以重试'};
        else result = {ok: false, code: 'revision_unknown', error: '保存结果待确认，请查看当前稿件'};
      }
      if (!result?.ok) {
        const review = ['revision_conflict', 'revision_unknown', 'revision_required'].includes(result?.code);
        const message = result?.error || '保存失败';
        if (current()) showEditFeedback(editor, message, review);
        toast(message, 'error');
        return;
      }
      if (current()) {
        state.readerText = text; state.editing = false;
        await loadReader(id, false, {versionId: versionParam});
        if (state.selectedId === id && state.tab === tab && !state.editing) {
          const button = document.getElementById('editReaderBtn');
          button.focus({preventScroll:true});
          button.dataset.saved = 'true';
          setTimeout(() => { delete button.dataset.saved; }, 1450);
        }
      } else toast('修改已保存');
      if (state.query && AppState.currentView === 'library') loadDocs(false, true);
    } finally {
      pendingSaves.delete(key);
      editor.readOnly = false;
      if (AppState.currentView === 'library') updateReaderActions();
    }
  }

  function showEditFeedback(editor, message, review = false) {
    const box = editor.previousElementSibling;
    box.hidden = false;
    box.querySelector('p').textContent = I18n.t(message);
    const actions = box.querySelector('div');
    actions.replaceChildren();
    editor.dataset.needsLatest = String(review);
    if (!review) return;
    const id = state.selectedId, tab = state.tab;
    const add = (label, run) => {
      const button = document.createElement('button');
      button.type = 'button'; button.className = 'btn ghost small';
      button.textContent = I18n.t(label); button.onclick = run;
      actions.append(button);
    };
    add('复制草稿', () => copyText(editor.value));
    add('查看最新稿', async event => {
      const button = event.currentTarget;
      button.disabled = true;
      const latest = await AppApi.reader(id, tab, false, state.readerVersionParam).catch(() => null);
      button.disabled = false;
      if (!editor.isConnected || !state.editing || AppState.currentView !== 'library') return;
      if (!latest?.ok || !latest.revision || latest.truncated) {
        box.querySelector('p').textContent = I18n.t('暂时无法读取完整的最新稿，草稿仍在');
        return;
      }
      const dialog = openModal(I18n.t('最新稿件'),
        '<textarea class="reader-latest-draft" rows="12" readonly aria-label="最新稿件"></textarea><p>当前草稿已保留。回到编辑器合并后再保存。</p>',
        '<button class="btn ghost" id="dlgCancel" type="button">关闭</button><button class="btn" id="mergeReaderDraft" type="button">返回编辑并合并</button>');
      dialog.querySelector('textarea').value = latest.text;
      dialog.querySelector('#dlgCancel').onclick = closeModal;
      dialog.querySelector('#mergeReaderDraft').onclick = () => {
        closeModal();
        if (!editor.isConnected || !state.editing || state.selectedId !== id || state.tab !== tab || AppState.currentView !== 'library') return;
        state.readerRevision = latest.revision;
        state.readerText = latest.text;
        showEditFeedback(editor, '请合并所需改动后保存');
        updateReaderActions();
        editor.focus();
      };
    });
  }

  function cancelEditing() {
    if (!state.editing || !state.selectedId) return;
    discardBefore(() => { state.editing = false; loadReader(state.selectedId, false, {versionId: state.readerVersionParam}); });
  }

  async function performDelete(doc, action) {
    const id = doc.task_id;
    if (deleting.has(id)) return;
    if ((state.selectedId === id && state.editing) || pendingSaves.has(id + '@raw') || pendingSaves.has(id + '@final') || pendingSaves.has(id + '@distill')) {
      toast('请先保存或取消当前文稿的修改', 'error');
      return;
    }
    deleting.add(id); ++docsRequest;
    try {
      const result = await action.remove(id);
      const removed = Boolean(result?.removed?.length);
      if (removed && state.selectedId === id) {
        ++readerRequest;
        const index = state.docs.findIndex(item => item.task_id === id);
        const neighbor = index < 0 ? null : state.docs[index + 1] || state.docs[index - 1];
        state.activeDoc = null; state.selectedId = null;
        if (neighbor) chooseDocument(neighbor);
        state.readerReady = false; state.editing = false;
      }
      await loadDocs(!removed);
      if (!result?.ok || !removed) toast(result?.error || '删除未完成，请检查文件是否被占用后重试', 'error');
      else toast(result.message || action.done);
      if (AppState.currentView === 'library' && document.activeElement === document.body) (document.querySelector('.doc.selected .doc-open') || document.getElementById('libTagFilter'))?.focus({preventScroll:true});
    } catch (_) { toast('删除未完成，请检查文件是否被占用后重试', 'error'); }
    finally { deleting.delete(id); }
  }

  function confirmDocumentDelete(doc, action) {
    if (deleting.has(doc.task_id)) return;
    if (state.selectedId === doc.task_id && state.editing) {
      toast('请先保存或取消当前文稿的修改', 'error');
      return;
    }
    ConfirmDelete.run({
      message: `「${doc.title}」\n${I18n.t(action.effects)}`,
      onConfirm: () => performDelete(doc, action),
    });
  }

  async function openReaderFile() {
    if (!state.readerReady || !state.selectedId) return;
    const {selectedId, tab} = state;
    const versionId = tab === 'distill' ? (state.distillVersionId || '') : '';
    const serial = readerRequest;
    const current = () => serial === readerRequest && state.readerReady && selectedId === state.selectedId
      && tab === state.tab && AppState.currentView === "library";
    const reportError = message => {
      if (current()) toast(message || "无法定位文稿文件", "error");
    };
    try {
      // Agent reorganization can replace a document's file while the reader stays open.
      const data = await AppApi.reader(selectedId, tab, false, versionId);
      if (!current()) return;
      if (!data?.ok || !data.path) { reportError(data?.error); return; }
      const result = await AppApi.openPath(data.path);
      if (!result?.ok) reportError(result?.error);
    } catch (_) {
      reportError();
    }
  }

  /* tick 轻刷新：仅重拉列表（后端带指纹），不打断阅读 */
  async function refreshLight() {
    if (AppState.currentView === 'library' && !LibraryReview.active) await loadDocs(true);
  }

  function renderReaderHeader() {
    const heading = document.getElementById('readerHeading');
    if (!heading) return;
    const doc = currentDoc();
    heading.hidden = !doc;
    if (!doc) return;
    const title = heading.querySelector('.reader-doc-title');
    if (title.textContent !== doc.title) setTitleText(title, doc.title || '');
    title.title = doc.title;
    const versionNote = document.getElementById('readerVersionNote');
    versionNote.hidden = state.tab !== 'timeline' && (doc.has_raw === doc.has_final || doc.has_replay_timeline);
    versionNote.textContent = I18n.t(state.tab === 'timeline' ? '字幕原句（只读）' : doc.has_final ? '仅有整理稿' : '仅有原始转写');
    renderTagEditor();
    renderVerifyUi();
    renderTranslationStatus();
    renderDistillStatus();
  }

  function normalizeTitleText(value) {
    return String(value || '').replace(/[\s\p{P}\p{S}]+/gu, '').toLowerCase();
  }

  function replaceReaderContent(html, leadingNode = null) {
    ReaderFacts.close();
    window.ReaderSources?.close();
    window.TranscriptReplay?.detach();
    search.clear();
    const body = document.getElementById('readerBody');
    const heading = document.getElementById('readerHeading');
    while (heading.nextSibling) heading.nextSibling.remove();
    if (leadingNode) heading.after(leadingNode);
    body.insertAdjacentHTML('beforeend', html);
    const title = heading.querySelector('.reader-doc-title'), first = heading.nextElementSibling;
    const wasFocused = document.activeElement === title;
    const docTitle = currentDoc()?.title?.trim() || '';
    const firstText = first?.tagName === 'H1' ? first.textContent.trim() : '';
    const exactMatch = Boolean(firstText && docTitle && firstText === docTitle);
    const normFirst = normalizeTitleText(firstText), normDoc = normalizeTitleText(docTitle);
    const prefixOrDuplicate = Boolean(
      firstText && normFirst && normDoc && (
        normFirst === normDoc
        || (normFirst.length >= 3 && normDoc.startsWith(normFirst))
        || (normDoc.length >= 3 && normFirst.startsWith(normDoc))
      )
    );
    if (exactMatch) {
      if (!first.childElementCount) setTitleText(first, docTitle);
      first.className = 'reader-doc-title';
      first.title = docTitle;
      first.tabIndex = -1;
      first.dataset.i18nSkip = '';
      title.replaceWith(first);
    } else if (prefixOrDuplicate) {
      first.remove();
      if (title.tagName !== 'H1') {
        const nextTitle = document.createElement('h1');
        nextTitle.className = title.className;
        nextTitle.title = docTitle;
        nextTitle.tabIndex = -1;
        nextTitle.dataset.i18nSkip = '';
        title.replaceWith(nextTitle);
      }
    } else if (title.tagName !== 'H2') {
      const nextTitle = document.createElement('h2');
      nextTitle.className = title.className;
      nextTitle.tabIndex = -1;
      nextTitle.dataset.i18nSkip = '';
      title.replaceWith(nextTitle);
    }
    renderReaderHeader();
    if (wasFocused) focusReaderHeading();
  }

  function focusReaderHeading() {
    document.querySelector('#readerHeading:not([hidden]) .reader-doc-title')?.focus({preventScroll:true});
  }

  function showReaderError(message, taskId, options = {}) {
    replaceReaderContent('<div class="reader-empty reader-retry"><div class="big" role="alert"></div><button class="btn small" type="button">重新读取</button></div>');
    const retry = document.querySelector('#readerBody .reader-retry');
    retry.querySelector('.big').textContent = I18n.t(message);
    retry.querySelector('button').onclick = async () => { await loadReader(taskId, true, options); focusReaderHeading(); };
  }

  async function loadComparison() {
    saveReadingPosition(); renderedReading = null;
    const taskId = state.selectedId, serial = ++readerRequest;
    const body = document.getElementById('readerBody');
    state.comparing = true; state.editing = false;
    body.classList.add('is-comparing');
    replaceReaderContent('<div class="reader-empty" role="status"><div class="big">正在对照原稿与整理稿</div></div>');
    updateReaderActions(); renderTranslationTabs();
    try {
      const [raw, final] = await Promise.all([AppApi.reader(taskId, 'raw'), AppApi.reader(taskId, 'final')]);
      if (serial !== readerRequest || taskId !== state.selectedId || AppState.currentView !== 'library' || !state.comparing) return;
      if (!raw?.ok || !final?.ok) throw new Error(raw?.error || final?.error || '文稿暂不可用');
      const groups = TextDiff.compare(raw.text || '', final.text || '');
      replaceReaderContent('<div class="reader-diff"><div class="diff-summary" role="status"></div><div class="diff-controls"><button class="btn ghost small" id="diffPrevious" type="button">上一处</button><button class="btn ghost small" id="diffNext" type="button">下一处</button><button class="btn ghost small" id="diffShowContext" type="button" aria-pressed="false">显示相同段落</button></div><div class="diff-groups"></div><button class="btn ghost small diff-more" type="button" hidden>继续显示</button></div>');
      const box = body.querySelector('.diff-groups'), more = body.querySelector('.diff-more');
      const counts = {added: 0, removed: 0, changed: 0};
      groups.forEach(group => { if (group.kind !== 'same') ++counts[group.kind]; });
      const summary = body.querySelector('.diff-summary');
      const partial = raw.truncated || final.truncated;
      const changes = counts.added || counts.removed || counts.changed;
      summary.textContent = changes
        ? `新增 ${counts.added} 组，删减 ${counts.removed} 组，调整 ${counts.changed} 组`
        : partial ? '已读取的部分文稿内容一致' : '原稿与整理稿内容一致';
      if (partial && changes) summary.textContent += '（当前仅对照已读取的部分文稿）';
      const ctx = box.parentElement.querySelector('#diffShowContext');
      const prev = box.parentElement.querySelector('#diffPrevious'), next = box.parentElement.querySelector('#diffNext');
      const changed = groups.filter(group => group.kind !== 'same');
      let visible = changed, rendered = 0, selected = -1;
      const updateNavigation = () => {
        prev.disabled = selected <= 0;
        next.disabled = selected >= changed.length - 1;
      };
      const appendGroups = () => {
        const chunk = visible.slice(rendered, rendered + 80);
        chunk.forEach(group => {
          const row = document.createElement('section'); row.className = 'diff-row diff-' + group.kind;
          const label = {same: '相同', added: '新增', removed: '删减', changed: '调整'}[group.kind];
          row.tabIndex = -1;
          row.setAttribute('aria-label', I18n.t(label));
          group.element = row;
          for (const side of group.kind === 'same' ? ['before'] : ['before', 'after']) {
            const cell = document.createElement('div'); cell.className = 'diff-cell';
            const heading = document.createElement('span'); heading.className = 'diff-cell-label';
            heading.textContent = group.kind === 'same' ? I18n.t('两版相同')
              : I18n.t(side === 'before' ? '原始转写' : '整理稿') + '：' + I18n.t(label);
            const text = document.createElement('div'); text.textContent = group[side].join('\n\n') || '—';
            cell.append(heading, text); row.append(cell);
          }
          box.append(row);
        });
        rendered += chunk.length;
        more.hidden = rendered >= visible.length;
        more.textContent = I18n.t('继续显示') + '（' + (visible.length - rendered) + '）';
      };
      const navigateChange = offset => {
        selected += offset;
        const group = changed[selected];
        while (rendered < visible.length && !group.element?.isConnected) appendGroups();
        updateNavigation();
        group.element.focus({preventScroll:true});
        group.element.scrollIntoView({block:'nearest'});
      };
      prev.onclick = () => navigateChange(-1);
      next.onclick = () => navigateChange(1);
      ctx.hidden = changed.length === groups.length;
      ctx.onclick = () => {
        visible = visible === changed ? groups : changed;
        ctx.setAttribute('aria-pressed', String(visible === groups));
        ctx.textContent = I18n.t(visible === groups ? '仅看改动' : '显示相同段落');
        box.replaceChildren(); rendered = 0; selected = -1;
        appendGroups(); updateNavigation();
      };
      more.onclick = appendGroups;
      appendGroups(); updateNavigation(); body.scrollTop = 0;
    } catch (error) {
      if (serial !== readerRequest || taskId !== state.selectedId || AppState.currentView !== 'library' || !state.comparing) return;
      replaceReaderContent('<div class="reader-empty reader-retry"><div class="big" role="alert">对照读取失败</div><p></p><button class="btn small" type="button">重新读取</button></div>');
      const failure = body.querySelector('.reader-retry');
      failure.querySelector('p').textContent = I18n.t(error.message);
      failure.querySelector('button').onclick = loadComparison;
    }
  }

  function snapshot() {
    saveReadingPosition();
    reading.open = Boolean(document.getElementById('readerBody')?.clientHeight);
    writeReadingState();
    savedContext = {tagFilter: state.tagFilter, sortOrder: state.sortOrder, query:state.query,
      selectedId: state.selectedId, activeDoc: currentDoc(),
      listScroll: document.getElementById('docList')?.scrollTop || 0,
      reading: reading.open};
    return savedContext;
  }

  async function render(context = savedContext) {
    if (LibraryReview.active && !LibraryReview.close(() => render(context))) return;
    ReaderFacts.close();
    document.getElementById('page-library').classList.remove('focus-reading');
    if (state.editing && !context?.taskIds && document.querySelector('#readerBody .reader-editor')) { await refreshLight(); return; }
    if (context?.taskIds) state.editing = false;
    window.TranscriptReplay?.detach();
    renderedReading = null; state.comparing = false;
    clearTimeout(searchTimer); searchTimer = null;
    search.clear(); searchCache = null;
    state.query = context?.taskIds ? '' : (context?.query || '');
    if (context?.taskIds) {
      targetIds = context.taskIds; targetTab = context.tab || ''; state.tagFilter = '';
    } else if (context) {
      targetIds = null; targetTab = ''; state.tagFilter = context.tagFilter || '';
      state.selectedId = context.selectedId;
      state.activeDoc = context.activeDoc || null;
      state.sortOrder = context.sortOrder || '';
    } else {
      targetIds = null; targetTab = '';
    }
    state.readerReady = false;
    abortDragSelect();
    closeBatchPopoverOutsideListener();
    state.selectMode = false;
    state.selectPreviewOpen = false;
    state.selectQuickFilter = 'all';
    state.selectedIds.clear();
    state.selectAnchorId = null;
    state.selectRangeBaseline = null;
    state.selectRangeAnchor = null;
    state.batchPopover = null;
    state.batchShowAllPartialTags = false;
    lastBatchDockKey = '';
    buildLayout(); updateReaderActions(); syncReaderWorkspaceVisibility();
    if (context?.taskIds || context?.reading || (!context && reading.selectedId && reading.open !== false)) {
      document.querySelector('#page-library .lib').classList.add('reading');
    }
    if (!pageObserver) {
      const host = document.getElementById('page-library');
      pageObserver = new MutationObserver(() => {
        if (!host.classList.contains('active')) {
          ReaderFacts.close();
          cancelPendingDocListRender();
          window.TranscriptReplay?.detach();
          LibraryClips.dismiss();
          ++docsRequest; ++readerRequest;
          clearTimeout(searchTimer); searchTimer = null;
          search.clear(); searchCache = null;
          state.listLoading = false;
          lastRecordedOpenId = null;
          clearTimeout(batchAgentTimer); batchAgentTimer = null;
          clearActivityPollTimers(true);
          clearTimeout(tagQueueStatusTimer); tagQueueStatusTimer = null;
          clearTimeout(tagIndexDebounceTimer); tagIndexDebounceTimer = null;
          abortDragSelect();
          closeBatchPopoverOutsideListener();
          if (state.selectMode) {
            state.selectMode = false;
            state.selectPreviewOpen = false;
            state.selectQuickFilter = 'all';
            state.selectedIds.clear();
            state.selectAnchorId = null;
            state.selectRangeBaseline = null;
            state.selectRangeAnchor = null;
            state.batchPopover = null;
            state.batchShowAllPartialTags = false;
          }
          closeContextMenu();
        }
      });
      pageObserver.observe(host,{attributes:true,attributeFilter:['class']});
    }
    await loadDocs();
    if (AppState.currentView === 'library' && state.batchAgentReceipt?.running && !batchAgentTimer) pollLibraryBatchAgent();
    if (context?.taskIds || (context?.reading && state.selectedId)) document.querySelector('#page-library .lib')?.classList.add('reading');
    if (context?.listScroll) document.getElementById('docList').scrollTop = context.listScroll;
  }

  return { render, refreshLight, canLeave, snapshot, commands, revealSearch, workspace, collection, leaveCollection,
    canResume: () => Boolean(reading.selectedId && reading.open), currentTaskId: () => state.selectedId };
})();

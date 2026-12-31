// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
/* FoilPage 工作台页：导入、批量选择、筛选、任务列表、详情 inspector */
'use strict';

window.Workbench = (() => {
  const {TERMINAL, percent: taskPercent, rowStatusText} = globalThis.FoilPageContract;
  const FILTERS = ["全部", "处理中", "需处理", "已完成"];
  const IMPORT_FILTER = '本次导入';
  let importTaskIds = new Set();
  let query = '', reasonFilter = '', queryTimer;
  const ACTIVE = ["queued", "running", "retryable", "received", "resolving", "awaiting_browser", "downloading", "imported", "transcribing"];
  const PROCESSING = ACTIVE.filter(status => !['retryable', 'awaiting_browser'].includes(status));
  const NEED = ["failed", "retryable", "awaiting_browser"];
  let rangeBaseline = null, rangeAnchor = null, visibleSelectionKey = "", tasksRequest = 0;
  let jobDragState = null, jobDragAbort = null, suppressJobCheckClickId = null;
  let savedContext = null;
  let visibleRows = [];
  let inspectorAction = null;
  const receiptStorageKey = 'foilpage.batchReceipt.v1';
  let batchReceipt = null, batchTimer = null, batchChecking = false, batchStarting = false, batchSubmitting = false, batchCancelling = false;
  const taskActionBusy = new Set();
  const MAX_MEDIA_CACHE = 300;
  function setBoundedCache(map, key, value) {
    if (map.has(key)) map.delete(key);
    else if (map.size >= MAX_MEDIA_CACHE) {
      const oldest = map.keys().next().value;
      if (oldest !== undefined) map.delete(oldest);
    }
    map.set(key, value);
  }
  try {
    const saved = JSON.parse(localStorage.getItem(receiptStorageKey));
    if (saved && Array.isArray(saved.taskIds)) batchReceipt = saved;
  } catch (_) { /* The in-session receipt remains available without storage. */ }

  /* TASK-8.17 平台封面：会话级缓存（本地预览服务器的 token 地址），按任务
     懒取；cover_path 变化（重试后重下）会重新取。 */
  const coverCache = new Map();
  function coverUrlFor(task) {
    if (!task.cover_path) return "";
    const hit = coverCache.get(task.task_id);
    return hit && hit.path === task.cover_path ? hit.url : "";
  }
  function ensureCover(task) {
    if (!task.cover_path) return;
    const hit = coverCache.get(task.task_id);
    if (hit && hit.path === task.cover_path) {
      setBoundedCache(coverCache, task.task_id, hit);
      return;
    }
    setBoundedCache(coverCache, task.task_id, { path: task.cover_path, url: "" });
    AppApi.taskCover(task.task_id).then((res) => {
      if (!res || !res.ok || !res.url) return;
      const entry = coverCache.get(task.task_id);
      if (!entry || entry.path !== task.cover_path) return;
      entry.url = res.url;
      const thumb = document.querySelector(`.job[data-task-id="${CSS.escape(task.task_id)}"] .job-cover`);
      if (thumb) thumb.style.backgroundImage = `url("${res.url}")`;
      const big = document.querySelector(".inspector-cover");
      if (big && big.dataset.coverTask === task.task_id) big.style.backgroundImage = `url("${res.url}")`;
    }).catch(() => {});
  }

  function percent(task) {
    return taskPercent(task);
  }

  /* TASK-8.18 图集：检查器网格懒取（token URL 会话缓存，目录变更重取）。 */
  const galleryCache = new Map();
  function ensureGallery(task, host) {
    if (!task.is_gallery || task.status !== "done") return;
    host.dataset.galleryTask = task.task_id;
    const key = `${task.task_id}@${task.downloaded_path || ""}`;
    if (galleryCache.has(key)) {
      const cached = galleryCache.get(key);
      setBoundedCache(galleryCache, key, cached);
      if (cached.length) renderGallery(host, cached);
      return;
    }
    setBoundedCache(galleryCache, key, []);
    AppApi.taskGallery(task.task_id).then((res) => {
      if (!res || !res.ok || !Array.isArray(res.urls) || !res.urls.length) return;
      setBoundedCache(galleryCache, key, res.urls);
      // 异步回来时检查器可能已切到别的任务：按任务令牌校验后再渲染。
      if (host.dataset.galleryTask === task.task_id) renderGallery(host, res.urls);
    }).catch(() => {});
  }

  function renderGallery(host, urls) {
    let grid = host.querySelector(".inspector-grid");
    if (!grid) {
      grid = document.createElement("div");
      grid.className = "inspector-grid";
      host.querySelector(".inspector")?.prepend(grid);
    }
    grid.innerHTML = "";
    urls.slice(0, 60).forEach((url) => {
      const cell = document.createElement("span");
      cell.className = "inspector-grid-cell";
      cell.setAttribute("role", "img");
      cell.setAttribute("aria-label", "图集图片");
      cell.style.backgroundImage = `url("${url}")`;
      grid.appendChild(cell);
    });
  }

  function pipeline(task) {
    return stageLines(task).map(line => ({
      label: line.label, detail: line.text,
      state: { on: "done", cur: "active", idle: "pending", fail: "failed" }[line.state],
    }));
  }

  function sorted(tasks) {
    const order = (AppState.settings || {}).task_sort_order || "newest";
    return [...tasks].sort((a, b) => {
      const ta = String(a.updated_at || "");
      const tb = String(b.updated_at || "");
      if (!ta && !tb) return 0;
      if (!ta) return 1;
      if (!tb) return -1;
      return order === "oldest" ? ta.localeCompare(tb) : tb.localeCompare(ta);
    });
  }

  function filtered(tasks) {
    const f = AppState.filter;
    let rows;
    if (f === IMPORT_FILTER) rows = tasks.filter(task => importTaskIds.has(task.task_id));
    else if (f === "全部") rows = tasks;
    else if (f === "处理中") rows = tasks.filter((t) => PROCESSING.includes(t.status));
    else if (f === "需处理") rows = tasks.filter((t) => NEED.includes(t.status));
    else if (f === "已完成") rows = tasks.filter((t) => t.status === "done");
    else rows = tasks;
    if (reasonFilter) rows = rows.filter(t => TaskOverview.reason(t) === reasonFilter);
    if (query) rows = rows.filter(TaskOverview.matcher(query));
    return sorted(rows);
  }

  function countFor(filter) {
    const tasks = AppState.tasks || [];
    if (filter === IMPORT_FILTER) return tasks.filter(task => importTaskIds.has(task.task_id)).length;
    if (filter === "全部") return tasks.length;
    if (filter === "处理中") return tasks.filter((t) => PROCESSING.includes(t.status)).length;
    if (filter === "需处理") return tasks.filter((t) => NEED.includes(t.status)).length;
    if (filter === "已完成") return tasks.filter((t) => t.status === "done").length;
    return 0;
  }

  function buildLayout() {
    const host = document.getElementById("page-workbench");
    // Keep the input (including an in-progress IME composition) alive on pushes.
    if (host.querySelector('#taskQuery')) return;
    host.innerHTML = `
      <div class="wb-split">
        <div class="wb-left">
          <div class="filters" id="jobFilters"></div>
          <div class="task-find">
            <svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2"><circle cx="10" cy="10" r="7"/><path d="m15 15 6 6"/></svg>
            <input id="taskQuery" type="search" placeholder="搜标题、平台或任务编号" aria-label="搜索任务" maxlength="240" autocomplete="off" spellcheck="false">
            <kbd>Ctrl+F</kbd><span id="taskMatches" role="status"></span>
            <button id="taskReason" type="button" hidden><span></span> ×</button>
          </div>
          <div class="job-list" id="jobList" role="list" aria-label="任务列表"></div>
          <div class="wb-batch-dock" id="wbBatchDock" role="toolbar" aria-label="任务批量操作栏" hidden></div>
        </div>
        <aside class="wb-right" id="inspector" aria-label="任务详情"></aside>
      </div>`;
    host.onkeydown = selectionKeydown;
    const input = host.querySelector('#taskQuery');
    input.oninput = event => {
      clearTimeout(queryTimer);
      if (!event.isComposing) queryTimer = setTimeout(() => applyQuery(input.value), 100);
    };
    input.onkeydown = event => {
      if (window.isImeEnter?.(event)) return;
      if (event.key === 'Escape' && input.value) {
        event.preventDefault(); event.stopPropagation(); applyQuery('');
      } else if (event.key === 'Enter') {
        event.preventDefault(); applyQuery(input.value);
        host.querySelector('.job-open')?.focus();
      }
    };
    host.querySelector('#taskReason').onclick = () => { setReason(''); input.focus(); };
  }

  function applyQuery(value) {
    clearTimeout(queryTimer);
    query = value;
    document.getElementById('taskQuery').value = query;
    render();
    document.getElementById('jobList').scrollTop = 0;
  }

  function setReason(key) {
    reasonFilter = key;
    AppState.filter = '全部';
    applyQuery('');
  }

  function showSearch(rows) {
    const reason = document.getElementById('taskReason');
    reason.hidden = !reasonFilter;
    const label = reason.querySelector('span');
    const matches = document.getElementById('taskMatches');
    const title = TaskOverview.groups[reasonFilter] || '';
    const count = query || reasonFilter ? String(rows.length) : '';
    if (label.textContent !== title) label.textContent = title;
    if (matches.textContent !== count) matches.textContent = count;
  }

  function renderFilters() {
    const wrap = document.getElementById("jobFilters");
    if (!wrap) return;
    const filters = AppState.filter === IMPORT_FILTER ? [...FILTERS, IMPORT_FILTER] : FILTERS;
    const counts = filters.map(countFor);
    const key = JSON.stringify([AppState.filter, counts, AppState.summary]);
    if (key === wrap._filterKey) return;
    wrap._filterKey = key;
    wrap.innerHTML = "";
    filters.forEach((f, index) => {
      const el = document.createElement("button");
      el.type = 'button';
      el.className = "filter" + (f === AppState.filter ? " active" : "");
      el.setAttribute("aria-pressed", String(f === AppState.filter));
      el.dataset.filter = f;
      el.innerHTML = `${f}<span class="filter-count">${counts[index]}</span>`;
      el.onclick = () => { AppState.filter = f; reasonFilter = ''; render(); };
      wrap.appendChild(el);
    });
    const summary = AppState.summary || {};
    if (summary.total) {
      const progress = document.createElement("span");
      progress.className = "filters-progress";
      progress.title = `${summary.completed ?? summary.terminal ?? 0}/${summary.total} 项已完成`;
      const label = document.createElement("span");
      label.className = "fp-label";
      label.textContent = "完成度 ";
      const value = document.createElement("b");
      value.textContent = Math.round((summary.progress || 0) * 100) + "%";
      label.appendChild(value);
      progress.append(label);
      wrap.appendChild(progress);
    }
    const clearBtn = document.createElement("button");
    clearBtn.className = "icon-btn clear-completed";
    clearBtn.innerHTML = AppIcons('archive');
    clearBtn.setAttribute('aria-label', '归档已完成转写');
    clearBtn.title = "归档选中或当前列表中的已完成转写";
    clearBtn.onclick = clearCompleted;
    const cleanFailedBtn = document.createElement("button");
    cleanFailedBtn.id = "cleanFailedTasksBtn";
    cleanFailedBtn.className = "icon-btn clean-failed-tasks";
    cleanFailedBtn.innerHTML = AppIcons('trash');
    cleanFailedBtn.setAttribute('aria-label', '清理失败与取消任务');
    cleanFailedBtn.title = "清理选中或当前列表中的失败和取消记录";
    cleanFailedBtn.onclick = cleanFailedTasks;
    wrap.append(clearBtn, cleanFailedBtn);
  }

  // The confirmation owns a snapshot of visible IDs. A state push or a new
  // failed task while the dialog is open must not broaden that scope.
  const archivable = task => task.status === 'done' && task.kind === 'transcription';
  const cleanable = task => task.status === 'failed' || task.status === 'cancelled';

  function cleanupScope(eligible) {
    const selected = AppState.selected;
    const ids = filtered(AppState.tasks || []).filter(t =>
      (!selected.size || selected.has(t.task_id)) && eligible(t)).map(t => t.task_id);
    return {ids, label: selected.size ? '所选任务' : '当前列表'};
  }

  function cleanFailedTasks() {
    const {ids, label} = cleanupScope(cleanable);
    const failedCount = ids.length;
    if (failedCount === 0) { toast("没有可清理的失败或取消任务"); return; }
    ConfirmDelete.run({
      message: `清理${label}中的 ${failedCount} 条失败或取消记录？保留文稿和媒体文件。`,
      onConfirm: () => {
        AppApi.cleanFailedTasks(ids).then((res) => {
          if (res?.ok === false) { toast(res.error || '清理失败，请重试', 'error'); return; }
          if (Array.isArray(res?.tasks)) AppState.tasks = res.tasks;
          const n = Number(res?.removed_visible ?? res?.removed) || 0;
          refreshAll();
          toast(n > 0 ? `已清理 ${n} 条失败/取消任务` : '没有可清理的失败或取消任务');
        }).catch(() => toast('清理失败，请重试', 'error'));
      },
    });
  }

  function formatBytesCompact(bytes) {
    const num = Number(bytes) || 0;
    if (num >= 1024 ** 3) return (num / (1024 ** 3)).toFixed(2) + " GB";
    if (num >= 1024 ** 2) return (num / (1024 ** 2)).toFixed(1) + " MB";
    if (num >= 1024) return Math.round(num / 1024) + " KB";
    return num + " B";
  }

  function deleteTaskVideosOnly(ids, label = "") {
    if (!ids.length) return;
    const recycle = AppState.settings?.delete_to_recycle_bin !== false;
    ConfirmDelete.run({
      message: label
        ? `仅删除「${label}」对应的托管原视频？已生成的文稿和任务记录会完整保留${recycle ? "，视频将移入回收站" : ""}。`
        : `仅删除选中的 ${ids.length} 个任务对应的托管原视频？文稿和任务记录保留，手动导入的外部原文件不受影响${recycle ? "（移入回收站）" : ""}。`,
      onConfirm: () => {
        AppApi.deleteTaskVideos(ids).then((res) => {
          if (res?.ok === false) { toast(res.error || "删除视频失败", "error"); return; }
          const n = Array.isArray(res?.removed) ? res.removed.length : 0;
          if (Array.isArray(res?.tasks)) AppState.tasks = res.tasks;
          refreshAll();
          if (!n) {
            toast("选中任务没有可删除的托管下载视频（外部导入或已删除）");
            return;
          }
          const freed = Number(res?.freed_bytes) || 0;
          toast(freed > 0 ? `已删除 ${n} 个托管视频，释放 ${formatBytesCompact(freed)}（文稿已保留）` : `已删除 ${n} 个托管视频（文稿已保留）`, "success");
        }).catch(() => toast("删除视频失败，请重试", "error"));
      },
    });
  }

  function clearCompleted() {
    const {ids, label} = cleanupScope(archivable);
    const doneCount = ids.length;
    if (doneCount === 0) { toast("没有可清除的完成记录"); return; }
    ConfirmDelete.run({
      message: `归档${label}中的 ${doneCount} 条已完成转写？保留文稿和媒体文件。`,
      onConfirm: () => {
        AppApi.clearCompleted(ids).then((res) => {
          const n = Array.isArray(res?.removed) ? res.removed.length : Number(res?.removed) || 0;
          if (res?.ok === false) { toast(res.error || '清除失败，请重试', 'error'); return; }
          refreshAll();
          toast(n > 0 ? `已归档 ${n} 条完成记录` : '没有可清除的完成记录', n > 0 ? '' : 'error');
        }).catch(() => toast('清除失败，请重试', 'error'));
      },
    });
  }

  function selectedTasks() {
    const tasks = AppState.tasks || [];
    return tasks.filter((t) => AppState.selected.has(t.task_id));
  }

  function deleteTask(task) {
    ConfirmDelete.run({
      message: `确定要删除「${task.display_title || "该任务"}」吗？相关文件将一并移除，删除后不可恢复。`,
      onConfirm: () => AppApi.deleteTasks([task.task_id]).then((res) => {
        const n = res && Array.isArray(res.removed) ? res.removed.length : 0;
        if (!n) { toast(res?.error || '删除失败', 'error'); return; }
        refreshAll(); toast('已删除');
      }).catch(() => toast('删除失败，请重试', 'error')),
    });
  }

  function deleteSelectedTasks() {
    const ids = [...AppState.selected];
    if (!ids.length) return;
    if (ids.length === 1) {
      const only = (AppState.tasks || []).find(t => t.task_id === ids[0]);
      if (only) { deleteTask(only); return; }
    }
    ConfirmDelete.run({
      message: `确定要删除选中的 ${ids.length} 个任务吗？相关文件将一并移除，删除后不可恢复。`,
      onConfirm: () => {
        AppApi.deleteTasks(ids).then((res) => {
          const n = res && Array.isArray(res.removed) ? res.removed.length : 0;
          if (!n) { toast(res?.error || '删除失败', 'error'); return; }
          setReceipt({kind: 'request', title: '批量删除回执', taskIds: ids,
            message: '已删除 ' + n + ' 项' + (n < ids.length ? '，其余 ' + (ids.length - n) + ' 项未确认。' : '。')});
          refreshAll(); toast(`已删除 ${n} 项`);
        }).catch(() => toast('删除失败，请重试', 'error'));
      },
    });
  }

  function deleteSelectedTextsOnly() {
    const ids = selectedTasks().filter(archivable).map(t => t.task_id);
    if (!ids.length) return;
    ConfirmDelete.run({
      message: `仅删除选中的 ${ids.length} 个任务生成的文稿？原视频与任务记录保留。`,
      onConfirm: () => {
        AppApi.deleteTexts(ids).then((res) => {
          const n = Array.isArray(res?.removed) ? res.removed.length : 0;
          if (!n) { toast(res?.error || '未能删除文稿', 'error'); return; }
          setReceipt({kind: 'request', title: '批量删文稿回执', taskIds: ids, message: `已删除 ${n} 份文稿，原视频与任务记录保留。`});
          refreshAll(); toast(`已删除 ${n} 份文稿`);
        }).catch(() => toast('删除文稿失败，请重试', 'error'));
      },
    });
  }

  function syncTaskSelectionControls() {
    const count = AppState.selected.size;
    const dock = document.getElementById('wbBatchDock');
    if (!dock) return;
    const rows = visibleRows;
    const scope = count ? rows.filter(task => AppState.selected.has(task.task_id)) : rows;
    document.querySelector('#jobFilters .clear-completed').hidden = !scope.some(archivable);
    document.getElementById('cleanFailedTasksBtn').hidden = !scope.some(cleanable);
    // Inspecting a single title should not summon bulk deletion controls.
    const list = document.getElementById('jobList');
    if (count < 2 && (!count || list.dataset.batch !== [...AppState.selected][0])) {
      delete list.dataset.batch;
      if (!dock.hidden) { dock.hidden = true; dock.replaceChildren(); }
      return;
    }
    const allChecked = rows.length === count;
    const canDelVideos = scope.some(task => !task.is_gallery && TERMINAL.includes(task.status));
    const canDelTexts = scope.some(archivable);
    // Keep the active scope and keyboard focus intact during progress updates.
    const key = JSON.stringify([scope.map(t => t.task_id), allChecked, canDelVideos, canDelTexts, I18n.language]);
    if (!dock.hidden && dock.dataset.scope === key) return;
    dock.dataset.scope = key;
    dock.hidden = false;
    dock.innerHTML = `
      <div class="wb-batch-dock-bar">
        <span class="lib-dock-count" data-count="${count}" title="${I18n.t(`已选 ${count} 项`)}"><span>${I18n.t(`已选 ${count} 项`)}</span></span>
        <span class="lib-dock-sep" aria-hidden="true"></span>
        <div class="lib-dock-actions" id="wbDockMain">
          <button class="dock-btn" id="wbDockSelectAll" type="button" title="${I18n.t('全选')}" aria-label="${I18n.t('全选')}"${allChecked ? ' hidden' : ''}>${AppIcons('select')}<span>${I18n.t('全选')}</span></button>
          <button class="dock-btn" id="wbDockInvert" type="button"${allChecked ? ' hidden' : ''}>${I18n.t('反选')}</button>
          <span class="lib-dock-sep" aria-hidden="true"${allChecked ? ' hidden' : ''}></span>
          <button class="dock-btn is-danger" id="wbDockDelete" type="button" aria-label="${I18n.t('删除所选')}" title="${I18n.t('删除所选任务及相关文件（快捷键 Delete）')}" aria-keyshortcuts="Delete">${AppIcons('trash')}<span>${I18n.t('删除所选')}</span></button>
          <button class="dock-btn" id="wbDockScope" type="button" aria-label="${I18n.t('删除选项')}" aria-controls="wbDockPartial" title="${I18n.t('删除选项')}"${canDelVideos || canDelTexts ? '' : ' hidden'}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg></button>
        </div>
        <div class="lib-dock-actions" id="wbDockPartial" hidden>
          <button class="dock-btn" id="wbDockBack" type="button" title="${I18n.t('返回')}" aria-label="${I18n.t('返回')}">${AppIcons('back')}<span>${I18n.t('返回')}</span></button>
          <button class="dock-btn" id="wbDockDelVideos" type="button"${canDelVideos ? '' : ' hidden'} title="${I18n.t('仅删除所选任务对应的托管原视频，保留文稿')}">${AppIcons('video')}<span>${I18n.t('仅删视频')}</span></button>
          <button class="dock-btn" id="wbDockDelTexts" type="button"${canDelTexts ? '' : ' hidden'} title="${I18n.t('仅删除所选任务生成的文稿，保留视频与记录')}">${AppIcons('document')}<span>${I18n.t('仅删文稿')}</span></button>
        </div>
        <button class="dock-btn dock-icon-only" id="wbDockClear" type="button" aria-label="${I18n.t('取消选择')}" title="${I18n.t('取消选择')}" aria-keyshortcuts="Escape"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m18 6-12 12M6 6l12 12"/></svg></button>
      </div>`;
    const showScope = partial => {
      dock.querySelector('#wbDockMain').hidden = partial;
      dock.querySelector('#wbDockPartial').hidden = !partial;
      dock.querySelector(partial ? '#wbDockBack' : '#wbDockScope').focus();
    };
    dock.querySelector('#wbDockScope').onclick = () => showScope(true);
    dock.querySelector('#wbDockBack').onclick = () => showScope(false);
    dock.querySelector('#wbDockSelectAll').onclick = () => {
      const visibleRows = filtered(AppState.tasks || []);
      document.getElementById('jobList').dataset.selectionInput = 'keyboard';
      AppState.selected = new Set(visibleRows.map(t => t.task_id));
      AppState.anchorId ||= visibleRows[0]?.task_id || null;
      rangeBaseline = null; rangeAnchor = null;
      render();
      dock.querySelector('#wbDockClear').focus({preventScroll: true});
    };
    dock.querySelector('#wbDockInvert').onclick = () => {
      const visibleRows = filtered(AppState.tasks || []);
      list.dataset.selectionInput = 'pointer';
      const next = new Set();
      for (const row of visibleRows) {
        if (!AppState.selected.has(row.task_id)) next.add(row.task_id);
      }
      AppState.selected = next;
      if (next.size === 1) list.dataset.batch = [...next][0];
      rangeBaseline = null; rangeAnchor = null;
      render();
      dock.querySelector('#wbDockInvert').focus({preventScroll: true});
    };
    dock.querySelector('#wbDockDelVideos').onclick = () => {
      const ids = selectedTasks().filter(t => !t.is_gallery && TERMINAL.includes(t.status)).map(t => t.task_id);
      deleteTaskVideosOnly(ids);
    };
    dock.querySelector('#wbDockDelTexts').onclick = () => deleteSelectedTextsOnly();
    dock.querySelector('#wbDockDelete').onclick = () => deleteSelectedTasks();
    dock.querySelector('#wbDockClear').onclick = () => clearSelection(false);
  }

  // A completed download must be promoted, not downloaded again. A retryable
  // job still owns its source, so a new job would always be deduplicated.
  function retryRoute(task) {
    if (task.download_saved === false || task.retry_stage) return '';
    if (task.kind === 'download') {
      if (task.status === 'done') return task.is_gallery || !(task.downloaded_path || task.source_path) ? '' : 'promote';
      return ['failed', 'cancelled', 'retryable'].includes(task.status) ? 'download' : '';
    }
    if (task.status === 'retryable') return 'requeue';
    if (!TERMINAL.includes(task.status)) return '';
    if (task.can_keep_download) return 'recover';
    return task.local_asr_only ? 'raw' : 'default';
  }

  async function submitRetries(tasks, title) {
    const ids = route => tasks.filter(task => retryRoute(task) === route).map(task => task.task_id);
    const receipt = {kind: 'retry', title, taskIds: tasks.map(t => t.task_id),
      done: 0, skipped: 0, needsPage: 0, unconfirmed: 0, errors: [], failedIds: []};
    async function submit(group, invoke) {
      if (!group.length) return;
      try {
        const res = await invoke(group);
        if (res?.already) { receipt.skipped += group.length; return; }
        if (!res?.ok) throw new Error(res?.error || '重试未确认');
        const done = (res.retried || res.requeued || res.created)?.length || (res.task_id ? 1 : 0);
        const needs = res.needs_page?.length || 0;
        const skipped = Array.isArray(res.skipped) ? res.skipped.length : res.skipped || 0;
        receipt.done += done;
        receipt.needsPage += needs;
        receipt.skipped += skipped;
        receipt.unconfirmed += Math.max(0, group.length - done - needs - skipped);
        if (needs) receipt.errors.push('部分下载需要回到视频页面重新点击下载。');
        if (res.error) receipt.errors.push(res.error);
      } catch (error) {
        receipt.unconfirmed += group.length;
        if (!receipt.errors.includes(error.message)) receipt.errors.push(error.message);
      }
    }
    await submit(ids('download'), AppApi.retryDownloads);
    await submit(ids('requeue'), AppApi.requeue);
    await submit(ids('default'), AppApi.retranscribe);
    await submit(ids('raw'), group => AppApi.retranscribe(group, 'raw'));
    // These APIs take one ID at a time and perform their own media checks.
    for (const id of ids('recover')) await submit([id], () => AppApi.resolveFailedTranscription(id, 'retry'));
    for (const id of ids('promote')) await submit([id], () => AppApi.transcribeDownload(id));
    return receipt;
  }

  // Keep processing actions in the inspector and selection controls in the dock.
  function renderMultiInspector(host) {
    const sel = selectedTasks();
    const activeN = sel.filter((t) => PROCESSING.includes(t.status)).length;
    const doneN = sel.filter((t) => t.status === "done").length;
    const failedN = sel.filter(cleanable).length;
    const attentionN = sel.filter(t => t.status === 'awaiting_browser' || t.status === 'retryable').length;
    const retryTasks = sel.filter(retryRoute);
    const retryLabel = retryTasks.some(t => retryRoute(t) === 'promote')
      ? retryTasks.every(t => retryRoute(t) === 'promote') ? '批量转写' : '重试与转写'
      : '重试/重新转写';
    const canCancel = sel.some(task => ACTIVE.includes(task.status));
    const canAgent = sel.some(archivable);
    const stats = [['进行中', activeN], ['已完成', doneN], ['需处理', attentionN], ['失败/取消', failedN]];
    host.innerHTML = `
      <div class="inspector inspector-selection">
        <div class="t">${I18n.t('批量处理')}</div>
        <div class="inspector-meta selection-stats">
          ${stats.filter(([,n]) => n).map(([label,n]) => `<div class="meta-line"><span>${I18n.t(label)}</span><span>${n}</span></div>`).join('')}
        </div>
        <div class="actions"></div>
      </div>`;
    const actions = host.querySelector(".actions");
    const addBtn = (label, css, disabled, fn) => {
      const b = document.createElement("button");
      b.className = "btn " + css;
      b.textContent = label;
      b.disabled = disabled;
      b.onclick = () => fn();
      actions.appendChild(b);
      return b;
    };
    if (retryTasks.length) {
      const retryButton = addBtn(batchSubmitting ? '正在提交…' : retryLabel, "ghost small", batchSubmitting, async () => {
        if (batchSubmitting) return;
        const selection = [...AppState.selected].sort().join(',');
        batchSubmitting = true;
        retryButton.disabled = true;
        retryButton.setAttribute('aria-busy', 'true');
        retryButton.textContent = I18n.t('正在提交…');
        const receipt = await submitRetries(retryTasks, retryLabel === '批量转写' ? retryLabel : '重试提交回执');
        batchSubmitting = false;
        if ([...AppState.selected].sort().join(',') === selection) AppState.selected.clear();
        if (AppState.currentView === 'workbench') render();
        setReceipt(receipt);
        refreshAll();
      });
    }
    if (canAgent) addBtn("批量整理", "ghost small", batchStarting, () => {
      const ids = selectedTasks().filter(task => task.kind === 'transcription' && task.status === 'done').map(task => task.task_id);
      pickEditingLevel(level => startBatchAgent(ids, level));
    });
    if (!canCancel) return;
    const cancelBtn = addBtn("停止任务", "ghost small", batchCancelling, async () => {
      if (batchCancelling) return;
      const ids = selectedTasks().filter(task => ACTIVE.includes(task.status)).map(task => task.task_id);
      if (!ids.length) return;
      batchCancelling = true;
      cancelBtn.disabled = true;
      try {
        const result = await AppApi.cancel(ids);
        if (!result?.ok) throw new Error(result?.error || '取消请求未确认');
        setReceipt({kind: 'request', title: '批量取消回执', taskIds: ids, message: '已提交 ' + ids.length + ' 项取消请求，处理结果见任务列表。'});
        refreshAll();
      } catch (error) { toast(error?.message || '取消请求未确认', 'error'); }
      finally {
        batchCancelling = false;
        if (cancelBtn.isConnected) cancelBtn.disabled = !selectedTasks().some(task => ACTIVE.includes(task.status));
        else if (AppState.currentView === 'workbench') render();
      }
    });
  }

  function setReceipt(receipt) {
    if (batchReceipt?.running && receipt.kind !== 'agent') receipt = {...batchReceipt, submission: receipt};
    batchReceipt = receipt;
    try { localStorage.setItem(receiptStorageKey, JSON.stringify(receipt)); } catch (_) { /* Keep the visible receipt. */ }
    renderReceipt();
  }

  function renderReceipt() {
    if (AppState.currentView !== 'workbench') return;
    const host = document.getElementById('inspector');
    const existing = host?.querySelector('.batch-receipt');
    if (!host || !batchReceipt) { existing?.remove(); return; }
    const key = JSON.stringify(batchReceipt);
    if (existing?.dataset.receipt === key) return;
    existing?.remove();
    const receipt = batchReceipt;
    const panel = document.createElement('section'); panel.className = 'batch-receipt'; panel.setAttribute('aria-label', '最近的批量操作'); panel.dataset.receipt = key;
    if (receipt.dismissed) {
      const show = document.createElement('button'); show.type = 'button'; show.className = 'btn ghost small'; show.textContent = '查看最近批次回执';
      show.onclick = () => setReceipt({...batchReceipt, dismissed: false}); panel.append(show); host.prepend(panel); return;
    }
    const heading = document.createElement('strong'); heading.textContent = receipt.title;
    const close = document.createElement('button'); close.type = 'button'; close.className = 'icon-btn receipt-close'; close.textContent = '×'; close.setAttribute('aria-label', '收起批量回执');
    close.onclick = () => setReceipt({...batchReceipt, dismissed: true});
    const summary = document.createElement('p'); summary.className = 'receipt-summary'; summary.setAttribute('role', 'status');
    if (receipt.unknown || receipt.kind === 'request') summary.textContent = receipt.message;
    else if (receipt.running) summary.textContent = receipt.message || '正在整理 ' + receipt.taskIds.length + ' 项';
    else if (receipt.kind === 'retry') summary.textContent = `已提交 ${receipt.done}，跳过 ${receipt.skipped}，等待浏览器 ${receipt.needsPage}，未确认 ${receipt.unconfirmed}`;
    else summary.textContent = `成功 ${receipt.done || 0}，跳过 ${receipt.skipped || 0}，失败 ${receipt.failed || 0}`;
    panel.append(heading, close, summary);
    if (receipt.submission) {
      const note = document.createElement('p');
      note.textContent = receipt.submission.message || `最近重试提交 ${receipt.submission.done} 项，跳过 ${receipt.submission.skipped} 项，等待浏览器 ${receipt.submission.needsPage} 项，未确认 ${receipt.submission.unconfirmed} 项`;
      panel.append(note);
    }
    const errors = [...(receipt.errors || []), ...(receipt.submission?.errors || [])];
    if (errors.length) {
      const details = document.createElement('details'), title = document.createElement('summary'), list = document.createElement('ul');
      title.textContent = '查看诊断信息';
      errors.forEach(error => { const item = document.createElement('li'); item.textContent = error; list.append(item); });
      details.append(title, list); panel.append(details);
    }
    if (receipt.queryFailed) {
      const retry = document.createElement('button'); retry.type = 'button'; retry.className = 'btn ghost small'; retry.textContent = '重新查询进度'; retry.onclick = pollBatchAgent; panel.append(retry);
    }
    if (!receipt.running && receipt.failedIds?.length) {
      const retry = document.createElement('button'); retry.type = 'button'; retry.className = 'btn ghost small'; retry.textContent = '仅重试失败项（' + receipt.failedIds.length + '）';
      retry.onclick = () => { const ids = [...receipt.failedIds]; pickEditingLevel(level => startBatchAgent(ids, level)); }; panel.append(retry);
    }
    host.prepend(panel);
  }

  async function startBatchAgent(ids, level) {
    if (batchStarting) return;
    batchStarting = true;
    try {
      const result = await AppApi.batchAgentTranslate(ids, level);
      if (!result?.ok) throw new Error(result?.error || '批量整理启动失败');
      clearTimeout(batchTimer); batchTimer = null;
      setReceipt({kind: 'agent', title: '批量整理回执', taskIds: ids, runId: result.run_id || '', level,
        running: true, done: 0, skipped: 0, failed: 0, errors: [], failedIds: [], message: '正在整理 ' + result.count + ' 项'});
      pollBatchAgent();
    } catch (error) { toast(error.message || '批量整理启动失败', 'error'); }
    finally { batchStarting = false; }
  }

  async function pollBatchAgent() {
    if (batchChecking || !batchReceipt?.running) return;
    if (AppState.currentView !== 'workbench' || document.hidden) {
      clearTimeout(batchTimer); batchTimer = null;
      return;
    }
    clearTimeout(batchTimer); batchTimer = null; batchChecking = true;
    const receipt = batchReceipt;
    try {
      const status = await AppApi.batchAgentStatus();
      if (batchReceipt?.runId !== receipt.runId || batchReceipt?.kind !== 'agent') return;
      if (!status || (receipt.runId && status.run_id !== receipt.runId)) {
        setReceipt({...batchReceipt, running: false, unknown: true, message: '该批次的进度已不可读取，请检查对应文稿。'});
        return;
      }
      setReceipt({...batchReceipt, running: status.running === true, done: status.done || 0, skipped: status.skipped || 0,
        failed: status.failed || 0, message: status.message || '', errors: status.errors || [], queryFailed: false,
        failedIds: (status.failed_ids || []).filter(id => receipt.taskIds.includes(id))});
      if (status.running) {
        if (AppState.currentView === 'workbench' && !document.hidden) {
          batchTimer = setTimeout(pollBatchAgent, 2500);
        }
      } else refreshAll();
    } catch (_) {
      if (batchReceipt?.runId === receipt.runId) setReceipt({...batchReceipt, queryFailed: true, message: '暂时无法读取批量进度'});
    } finally {
      batchChecking = false;
      if (batchReceipt?.running && !batchTimer && !batchReceipt.queryFailed && batchReceipt.runId !== receipt.runId
          && AppState.currentView === 'workbench' && !document.hidden) {
        batchTimer = setTimeout(pollBatchAgent, 0);
      }
    }
  }
  function leave() {
    abortJobDragSelect();
    clearTimeout(queryTimer);
    clearTimeout(batchTimer); batchTimer = null;
  }
  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) {
        clearTimeout(batchTimer); batchTimer = null;
      } else if (AppState.currentView === 'workbench' && batchReceipt?.running && !batchTimer) {
        pollBatchAgent();
      }
    });
  }

  function reconcileSelection(rows) {
    const ids = rows.map(task => task.task_id);
    const visible = new Set(ids);
    AppState.selected = new Set([...AppState.selected].filter(id => visible.has(id)));
    if (!visible.has(AppState.anchorId)) AppState.anchorId = null;
    const key = ids.join("|");
    if (key !== visibleSelectionKey) {
      visibleSelectionKey = key;
      rangeBaseline = null;
      rangeAnchor = null;
    }
  }

  function selectTask(rows, currentId, event, checkbox) {
    const cur = rows.findIndex(task => task.task_id === currentId);
    if (cur < 0) return;
    const beforeSize = AppState.selected.size;
    const wasSelected = AppState.selected.has(currentId);
    document.getElementById('jobList').dataset.selectionInput = event.detail === 0 ? 'keyboard' : 'pointer';
    const anchor = rows.findIndex(task => task.task_id === AppState.anchorId);
    if (event.shiftKey && anchor >= 0) {
      if (rangeAnchor !== AppState.anchorId || !rangeBaseline) {
        rangeAnchor = AppState.anchorId;
        rangeBaseline = new Set(AppState.selected);
      }
      const ids = rows.slice(Math.min(anchor, cur), Math.max(anchor, cur) + 1).map(task => task.task_id);
      const additive = checkbox || event.ctrlKey || event.metaKey;
      AppState.selected = additive ? new Set(rangeBaseline) : new Set();
      const selecting = !checkbox || rangeBaseline.has(AppState.anchorId);
      ids.forEach(id => selecting ? AppState.selected.add(id) : AppState.selected.delete(id));
    } else {
      if (checkbox || event.ctrlKey || event.metaKey) {
        AppState.selected.has(currentId) ? AppState.selected.delete(currentId) : AppState.selected.add(currentId);
      } else {
        if (AppState.selected.has(currentId)) AppState.selected.delete(currentId);
        else AppState.selected = new Set([currentId]);
      }
      AppState.anchorId = currentId;
      rangeBaseline = null;
      rangeAnchor = null;
    }
    const isNowSelected = AppState.selected.has(currentId);
    const list = document.getElementById('jobList');
    if (checkbox || event.ctrlKey || event.metaKey || event.shiftKey) {
      list.dataset.batch = [...AppState.selected][0] || '';
    } else delete list.dataset.batch;
    if (isNowSelected !== wasSelected || AppState.selected.size !== beforeSize) {
      window.AppSound?.playCheck(isNowSelected || AppState.selected.size > beforeSize);
    }
    render();
  }

  function clearSelection(instant = true) {
    const focus = document.activeElement, anchor = AppState.anchorId || [...AppState.selected].at(-1);
    document.getElementById('jobList').dataset.selectionInput = instant ? 'keyboard' : 'pointer';
    AppState.selected.clear(); AppState.anchorId = null;
    rangeBaseline = null; rangeAnchor = null;
    render();
    if (focus && !focus.isConnected) {
      [...document.querySelectorAll('#jobList .job')].find(row => row.dataset.taskId === anchor)
        ?.querySelector('.job-open')?.focus({preventScroll: true});
    }
  }

  function selectionKeydown(event) {
    if (event.defaultPrevented || document.querySelector('.modal') || event.target.isContentEditable || event.target.closest('textarea,select,input:not([type="checkbox"])')) return;
    const partial = document.querySelector('#wbDockPartial:not([hidden])');
    if (partial && ['Escape', 'Delete', 'Backspace'].includes(event.key)) {
      event.preventDefault(); event.stopPropagation();
      if (event.key === 'Escape') partial.querySelector('#wbDockBack').click();
      return;
    }
    if (event.key === 'Escape' && AppState.selected.size) {
      event.preventDefault(); event.stopPropagation(); clearSelection();
    } else if ((event.key === 'Delete' || event.key === 'Backspace') && AppState.selected.size) {
      event.preventDefault();
      deleteSelectedTasks();
    } else if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === 'a' && event.target.closest('#jobList')) {
      event.preventDefault();
      const rows = filtered(AppState.tasks || []);
      document.getElementById('jobList').dataset.selectionInput = 'keyboard';
      AppState.selected = new Set(rows.map(task => task.task_id));
      AppState.anchorId ||= rows[0]?.task_id || null;
      rangeBaseline = null; rangeAnchor = null; render();
    }
  }

  function abortJobDragSelect() {
    jobDragAbort?.abort();
    jobDragAbort = null;
    jobDragState = null;
    document.getElementById('jobList')?.classList.remove('is-drag-selecting');
  }

  function startJobDragSelect(rows, taskId, event) {
    if (event.button !== 0 || event.shiftKey || event.ctrlKey || event.metaKey) return;
    abortJobDragSelect();
    jobDragState = {
      pointerId: event.pointerId,
      startId: taskId,
      lastId: taskId,
      targetChecked: !AppState.selected.has(taskId),
      moved: false,
      startY: event.clientY,
    };
    jobDragAbort = new AbortController();
    const signal = jobDragAbort.signal;
    const applyRange = (fromId, toId, checked) => {
      const a = rows.findIndex(t => t.task_id === fromId);
      const b = rows.findIndex(t => t.task_id === toId);
      if (a < 0 || b < 0) return;
      for (let i = Math.min(a, b); i <= Math.max(a, b); i++) {
        const id = rows[i].task_id;
        if (checked) AppState.selected.add(id);
        else AppState.selected.delete(id);
      }
    };
    window.addEventListener('pointermove', moveEvent => {
      if (!jobDragState || moveEvent.pointerId !== jobDragState.pointerId) return;
      const hitTarget = document.elementFromPoint(moveEvent.clientX, moveEvent.clientY) || moveEvent.target;
      const hitId = hitTarget?.closest?.('#jobList .job')?.dataset?.taskId;
      let justStarted = false;
      if (!jobDragState.moved) {
        if (!hitId || (hitId === jobDragState.startId && Math.abs(moveEvent.clientY - jobDragState.startY) < 10)) return;
        jobDragState.moved = true;
        justStarted = true;
        document.getElementById('jobList')?.classList.add('is-drag-selecting');
        if (jobDragState.targetChecked) AppState.selected.add(jobDragState.startId);
        else AppState.selected.delete(jobDragState.startId);
      }
      if (!hitId || hitId === jobDragState.lastId) {
        if (justStarted) syncSelection();
        return;
      }
      applyRange(jobDragState.lastId, hitId, jobDragState.targetChecked);
      jobDragState.lastId = hitId;
      AppState.anchorId = hitId;
      rangeBaseline = null; rangeAnchor = null;
      syncSelection();
    }, { signal });
    const finish = endEvent => {
      if (!jobDragState || (endEvent.pointerId !== undefined && endEvent.pointerId !== jobDragState.pointerId)) return;
      const wasMoved = jobDragState.moved;
      const startId = jobDragState.startId;
      const targetChecked = jobDragState.targetChecked;
      abortJobDragSelect();
      if (wasMoved) {
        suppressJobCheckClickId = startId;
        setTimeout(() => { if (suppressJobCheckClickId === startId) suppressJobCheckClickId = null; }, 0);
        window.AppSound?.playCheck(targetChecked);
        render();
      }
    };
    window.addEventListener('pointerup', finish, { signal });
    window.addEventListener('pointercancel', finish, { signal });
  }

  /* 单个任务右侧的双阶段进度：每个百分比只属于当前阶段，完成后显示语义化状态。 */
  function stageLines(task) {
    const st = task.status, isDownload = task.kind === "download";
    const error = ["failed", "retryable"].includes(st), cancelled = st === "cancelled";
    const downloaded = !isDownload || ["imported", "queued", "transcribing", "running", "done"].includes(st) || !!task.downloaded_path;
    let download = { label: isDownload || task.downloaded_path ? "下载" : "导入", state: "idle", text: "未开始" };
    if (downloaded) download = { ...download, state: "on", text: "完成" };
    else if (error) download = { ...download, state: "fail", text: st === "retryable" ? "待重试" : "失败" };
    else if (cancelled) download.text = "已取消";
    else if (st === "downloading") download = { ...download, state: "cur", text: percent(task) + "%" };
    else if (["received", "resolving", "awaiting_browser"].includes(st)) {
      const recovery = task.error_details?.diagnostic?.recovery_stage;
      const waiting = task.error_details?.code === 'desktop_pending' || recovery === 'capture'
        ? '等待扩展' : recovery === 'verify' ? '等待原视频' : '等待下载';
      download = { ...download, state: "cur", text: { received: "已接收", resolving: "解析中", awaiting_browser: waiting }[st] };
    }
    const onlyDownloaded = isDownload && st === "done" && !task.final_path && !task.raw_path;
    let transcribe = { label: "转写", state: "idle", text: "未开始" };
    if (onlyDownloaded) transcribe.text = "未选择";
    else if (st === "done") transcribe = { ...transcribe, state: "on", text: "完成" };
    else if (error && downloaded) transcribe = { ...transcribe, state: "fail", text: st === "retryable" ? "待重试" : "失败" };
    else if (cancelled && downloaded) transcribe.text = "已取消";
    else if (st === 'queued' && task.error_details?.code === 'model_missing') transcribe = { ...transcribe, state: 'cur', text: '等待模型' };
    else if (["queued", "imported"].includes(st)) transcribe = { ...transcribe, state: "cur", text: "排队中" };
    else if (["transcribing", "running"].includes(st)) transcribe = { ...transcribe, state: "cur", text: percent(task) + "%" };
    if (task.download_saved === true) {
      download.text = "已保存";
      transcribe.text = task.error_details?.code === 'no_speech' ? '无语音'
        : task.error_details?.code === 'suspected_noise' ? '疑似噪声' : '未完成';
    } else if (task.download_saved === false) {
      download.state = 'fail';
      download.text = '文件缺失';
    }
    if (task.retry_stage && st === 'done') {
      return [transcribe, {label:task.retry_stage === 'title' ? '标题' : '整理', state:'fail', text:'未完成'}];
    }
    if (task.verify_status === 'skipped' && st === 'done') {
      return [transcribe, {label:'核验',state:'fail',text:'未完成'}];
    }
    return [download, transcribe];
  }

  function readingTarget(task) {
    if (task.kind !== 'transcription' || !(task.final_path || task.raw_path)
        || (task.retry_stage && !task.readable_tab)) return null;
    const target = {taskIds: [task.task_id]};
    if (task.retry_stage === 'body') target.tab = task.readable_tab;
    return target;
  }

  // Starting the OS player can take longer than a task refresh. Keep the
  // acknowledgement on the same task across refreshes and both entry points.
  const playback = new Map();
  function paintPlayback(button, state) {
    const pending = state === 'pending';
    button.setAttribute('aria-busy', String(pending));
    button.dataset.result = state || '';
    button.querySelector('svg').outerHTML = AppIcons(pending ? 'pending' : state === 'ok' ? 'check' : state === 'error' ? 'retry' : 'play');
  }

  async function playTask(task) {
    const id = task.task_id;
    if (playback.get(id)?.state === 'pending') return;
    const action = {};
    playback.set(id, action);
    const paint = state => {
      action.state = state;
      for (const button of document.querySelectorAll(`[data-play-task="${CSS.escape(id)}"]`)) {
        paintPlayback(button, state);
      }
    };
    paint('pending');
    let result;
    try {
      result = await AppApi.playMedia(task);
    } catch {
      result = {ok: false, error: '无法打开，请重试'};
    }
    paint(result?.ok ? 'ok' : 'error');
    setTimeout(() => {
      if (playback.get(id) !== action) return;
      playback.delete(id);
      paint('');
    }, 1500);
    return result;
  }

  function bindPlayback(button, task) {
    button.dataset.playTask = task.task_id;
    const action = playback.get(task.task_id);
    if (action) paintPlayback(button, action.state);
  }

  function playbackPath(task) {
    return task.kind === 'download' ? task.downloaded_path : task.source_path;
  }

  function quickAction(task) {
    const target = readingTarget(task);
    const canPlay = !task.is_gallery && task.download_saved !== false &&
      (task.status === 'done' || task.download_saved) && playbackPath(task);
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'job-quick';
    const label = target ? (target.tab ? '阅读原稿' : '在文本库阅读') : canPlay ? '播放' : '任务详情';
    button.title = I18n.t(label);
    button.setAttribute('aria-label', button.title + ' ' + (task.display_title || task.task_id));
    button.dataset.action = target ? 'read' : canPlay ? 'play' : 'details';
    button.innerHTML = AppIcons(target ? 'read' : canPlay ? 'play' : 'tasks');
    if (!target && canPlay) bindPlayback(button, task);
    // Detail and range clicks keep the usual row selection semantics.
    if (target || canPlay) button.onclick = async event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey) return;
      event.stopPropagation();
      if (target) {
        MaterialNavigation.go('library', target);
      } else {
        const result = await playTask(task);
        if (result && !result.ok) toast(result.error || '无法打开，请重试', 'error');
      }
    };
    return button;
  }

  function renderList(force, rowKeys) {
    const list = document.getElementById("jobList");
    if (!list) return;
    const rows = visibleRows;
    showSearch(rows);
    list.classList.toggle('has-rows', !!rows.length);
    if (!rows.length) {
      if (query || reasonFilter) {
        list.innerHTML = '<div class="empty"><div class="big">没有匹配的任务</div><button class="btn ghost small" type="button">清除筛选</button></div>';
        list.querySelector('button').onclick = () => { setReason(''); document.getElementById('taskQuery').focus(); };
        return;
      }
      const filteredEmpty = (AppState.tasks || []).length > 0;
      list.innerHTML = `<div class="empty"><span class="empty-symbol" aria-hidden="true">${AppIcons('tasks')}</span><div class="big">${filteredEmpty ? '这里暂时没有任务' : '留下第一段声音'}</div><div class="sub">${filteredEmpty ? '切换筛选，查看其他任务。' : '导入本地媒体，或粘贴视频链接。'}</div>${filteredEmpty ? '' : '<div class="empty-actions"><button class="btn primary small" data-goto="import">导入媒体</button><button class="btn ghost small" data-goto="links">粘贴链接</button></div>'}</div>`;
      list.querySelectorAll("[data-goto]").forEach(b => {
        b.onclick = () => openQuickAdd(b.dataset.goto);
      });
      if (!filteredEmpty) {
        const tryIt = document.createElement('button');
        tryIt.type = 'button';
        tryIt.className = 'btn ghost small';
        tryIt.textContent = I18n.language === 'en' ? 'Try a sample' : '试读示例';
        tryIt.onclick = () => switchView('start',{sample:true});
        list.querySelector('.empty-actions').append(tryIt);
      }
      return;
    }
    // A progress update belongs to one row. Reuse the other rows, even if the
    // updated timestamp moves the active task above them in the sorted list.
    const previous = new Map();
    if (force) list.replaceChildren();
    const ids = new Set(rows.map(task => task.task_id));
    for (const row of [...list.children]) {
      const id = row.dataset.taskId;
      if (ids.has(id)) previous.set(id, row);
      else row.remove();
    }
    let next = list.firstElementChild;
    rows.forEach(task => {
      const prior = previous.get(task.task_id);
      const key = rowKeys.get(task.task_id);
      if (prior && prior._taskKey === key) {
        if (prior !== next) list.insertBefore(prior, next);
        next = prior.nextElementSibling;
        return;
      }
      if (prior) {
        if (prior === next) next = prior.nextElementSibling;
        prior.remove();
      }
      const el = document.createElement("div");
      el._taskKey = key;
      const isActive = ACTIVE.includes(task.status);
      el.className = "job" + (AppState.selected.has(task.task_id) ? " selected" : "") + (isActive ? " active" : "");
      el.dataset.status = task.status;
      el.dataset.taskId = task.task_id;
      el.setAttribute("role", "listitem");
      el.innerHTML = `
        <label class="job-check"><input class="job-check-input" type="checkbox" ${AppState.selected.has(task.task_id) ? "checked" : ""} aria-label="选择任务"><svg class="job-check-visual" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path class="job-check-tick" pathLength="1" d="m6 12 4 4 8-9"/></svg></label>
        <button class="job-body job-open" type="button" aria-pressed="${AppState.selected.has(task.task_id)}">
          <span class="job-title"></span>
        </button>
        <div class="job-stages"></div>`;
      if (task.cover_path) {
        const cover = document.createElement("span");
        cover.className = "job-cover";
        cover.setAttribute("aria-hidden", "true");
        const coverUrl = coverUrlFor(task);
        if (coverUrl) cover.style.backgroundImage = `url("${coverUrl}")`;
        el.querySelector(".job-open").prepend(cover);
        ensureCover(task);
      }
      el.querySelector(".job-title").textContent = task.display_title || "未命名";
      if (task.is_gallery) {
        const badge = document.createElement("span");
        badge.className = "job-kind-badge";
        badge.textContent = "图文";
        el.querySelector(".job-body").insertBefore(badge, el.querySelector(".job-title"));
      }
      el.querySelector(".job-title").title = task.display_title || '';
      const stagesBox = el.querySelector(".job-stages");
      const stages = stageLines(task);
      // Keep both outcomes when media was saved but speech recognition failed.
      const [first, last] = stages;
      const current = last.state !== 'idle' || last.text === '已取消' ? last : first;
      const visible = task.download_saved != null || task.retry_stage || task.verify_status === 'skipped' ? stages : [current];
      stagesBox.title = stages.map(line => line.label + ' ' + line.text).join('，');
      visible.forEach((line) => {
        const row = document.createElement("div");
        row.className = "job-stage " + line.state;
        const dot = document.createElement("span");
        dot.className = "st-dot";
        const label = document.createElement("span");
        label.textContent = line.label;
        const val = document.createElement("span");
        val.textContent = line.text;
        row.append(dot, label, val);
        stagesBox.appendChild(row);
      });
      el.append(quickAction(task));
      const checkLabel = el.querySelector(".job-check");
      checkLabel.onpointerdown = (e) => startJobDragSelect(visibleRows, task.task_id, e);
      const checkbox = el.querySelector(".job-check input");
      checkbox.setAttribute("aria-label", "选择任务 " + (task.display_title || "未命名"));
      checkbox.onclick = (e) => {
        e.stopPropagation();
        if (suppressJobCheckClickId && suppressJobCheckClickId === task.task_id) {
          suppressJobCheckClickId = null;
          e.preventDefault();
          checkbox.checked = AppState.selected.has(task.task_id);
          return;
        }
        selectTask(visibleRows, task.task_id, e, true);
      };
      el.onclick = (e) => {
        // A label forwards its own click to the checkbox; do not select twice.
        if (e.target.closest(".job-check")) return;
        selectTask(visibleRows, task.task_id, e, false);
        if (!e.target.closest('button')) el.querySelector('.job-open').focus({preventScroll: true});
      };
      list.insertBefore(el, next);
    });
  }

  function renderInspectorAction() {
    const feedback = document.querySelector('#inspector .task-action-feedback');
    if (!feedback) return;
    const action = inspectorAction;
    feedback.classList.toggle('is-error', Boolean(action?.error));
    feedback.textContent = action?.pending ? I18n.t('正在打开…')
      : action?.error ? `${I18n.t(action.label)}：${I18n.t(action.error)}` : '';
  }

  async function runInspectorAction(taskId, label, invoke) {
    if (inspectorAction?.taskId === taskId && inspectorAction.pending) return;
    const action = {taskId, label, pending: true, error: ''};
    inspectorAction = action;
    renderInspectorAction();
    try {
      const result = await invoke();
      if (!result?.ok) action.error = result?.error || '无法打开，请重试';
    } catch {
      action.error = '无法打开，请重试';
    } finally {
      action.pending = false;
      if (inspectorAction === action) renderInspectorAction();
    }
  }

  function renderInspector() {
    const host = document.getElementById("inspector");
    if (!host) return;
    delete host.dataset.galleryTask;
    const selectedId = AppState.selected.size === 1 ? [...AppState.selected][0] : null;
    if (inspectorAction?.taskId !== selectedId) inspectorAction = null;
    if (AppState.selected.size > 1) {
      renderMultiInspector(host);
      return;
    }
    const tasks = AppState.tasks || [];
    const task = tasks.find((t) => t.task_id === selectedId) || null;
    if (!task) {
      TaskOverview.render(host, tasks, {narrow: setReason,
        activeGroup: reasonFilter, processing: PROCESSING, locate: id => enter({taskIds: [id]})});
      return;
    }
    const expanded = host.querySelector('.task-extra[open]');
    const keepExpanded = expanded && expanded.dataset.taskId === task.task_id;
    const steps = pipeline(task);
    const err = task.error || "";
    const errorDetails = task.error_details || null;
    const waitingExtension = task.status === 'awaiting_browser' && errorDetails?.code === 'desktop_pending';
    const recovery = waitingExtension ? 'capture' : task.status === 'awaiting_browser' ? errorDetails?.diagnostic?.recovery_stage : '';
    const saved = task.download_saved === true;
    const missing = task.download_saved === false;
    const completed = task.status === 'done' && task.kind === 'transcription';
    const localRecovery = saved || missing || task.local_asr_only;
    const foldError = localRecovery && errorDetails && (missing || ['no_speech','suspected_noise','repetitive_hallucination'].includes(errorDetails.code));
    const hasCategory = task.result_category && task.result_category !== '未分类';
    const incompleteRefinement = errorDetails?.diagnostic?.transcript_preserved;
    const errorCode = String(errorDetails?.code || "unknown").replace(/[^a-zA-Z0-9_.-]/g, "_").slice(0, 64);
    host.innerHTML = `
      <div class="inspector">
        ${task.cover_path ? '<div class="inspector-cover" role="img" aria-label="任务封面"></div>' : ""}
        ${completed ? `<div class="task-result-heading">
          <p class="task-result-status${incompleteRefinement ? ' is-partial' : ''}"></p>
          <h2 class="t"></h2>
        </div>` : `<div class="t"></div>
        <div class="pct"></div>
        <div class="prog-track"><i></i></div>
        <div class="pipeline"></div>`}
        <div class="inspector-meta task-result-meta">
          ${hasCategory ? '<div class="meta-line"><span>分类</span><span class="ml-cat"></span></div>' : ''}
          ${task.updated_at ? '<div class="meta-line"><span>更新时间</span><span class="ml-time"></span></div>' : ''}
        </div>
        ${err && !foldError ? '<div class="err"></div>' : ''}
        ${err && errorDetails ? `<details class="task-error-details"><summary>诊断详情（${errorCode}）</summary>${foldError ? '<div class="err"></div>' : ''}<div class="task-error-tools"></div><pre class="task-error-json"></pre></details>` : ""}
        <div class="actions task-detail-actions">
          <div class="task-action-group task-primary-actions" role="group" aria-label="主要操作"></div>
          <div class="task-action-group task-media-actions" role="group" aria-label="媒体操作"></div>
          <div class="task-action-feedback" role="status" aria-atomic="true"></div>
          <details class="task-extra">
            <summary>文件与管理</summary>
            <div class="task-action-group task-file-actions" role="group" aria-label="文件操作"></div>
            <div class="task-action-group task-management-actions" role="group" aria-label="任务管理"></div>
          </details>
        </div>
      </div>`;
    const extra = host.querySelector('.task-extra');
    extra.dataset.taskId = task.task_id;
    extra.open = !!keepExpanded;
    if (completed) {
      const statusNode = host.querySelector('.task-result-status');
      if (statusNode) {
        statusNode.textContent = incompleteRefinement ? rowStatusText(task) : '转写完成';
        const labels = I18n.language === 'en' ? ['Body','Title','Verification'] : ['整理','标题','核验'];
        const marks = [task.body_status,task.title_status,task.verify_status].map((value,i) => {
          if (value === 'done') return labels[i] + (I18n.language === 'en' ? ' complete' : '完成');
          if (['failed','skipped','cancelled'].includes(value)) return labels[i] + (I18n.language === 'en' ? ' incomplete' : '未完成');
          return '';
        }).filter(Boolean);
        if (marks.length) {
          const note = document.createElement('div');
          note.className = 'task-next-action';
          note.textContent = marks.join(' · ');
          if (task.verify_status === 'skipped') {
            statusNode.classList.add('is-partial');
            note.textContent += I18n.language === 'en'
              ? '. Open the document and choose Verify again to retry verification only.'
              : '。打开文稿后点「重新核验」，只补做核验。';
          }
          host.querySelector('.inspector-meta').before(note);
        }
      }
    }
    if (task.cover_path) {
      const bigCover = host.querySelector(".inspector-cover");
      if (bigCover) {
        bigCover.dataset.coverTask = String(task.task_id || "");
        const coverUrl = coverUrlFor(task);
        if (coverUrl) bigCover.style.backgroundImage = `url("${coverUrl}")`;
      }
      ensureCover(task);
    }
    host.querySelector(".t").setAttribute('data-i18n-skip','');
    host.querySelector(".t").textContent = task.display_title;
    host.querySelector(".t").title = task.display_title || "";
    if (!completed) {
      const pctEl = host.querySelector(".pct");
      const measurable = ["downloading", "running", "transcribing"].includes(task.status);
      pctEl.classList.toggle("is-status", !measurable);
      pctEl.textContent = measurable ? String(percent(task)) : recovery ? steps[0].detail
        : saved ? '下载已保存' : missing ? '下载文件缺失' : rowStatusText(task);
      if (measurable) {
        const unit = document.createElement("small");
        unit.textContent = "%";
        pctEl.appendChild(unit);
      }
      host.querySelector('.prog-track').hidden = !measurable;
      host.querySelector('.pipeline').hidden = task.status === 'done' || !!recovery || localRecovery;
      host.querySelector(".prog-track i").style.width = percent(task) + "%";
      const pipe = host.querySelector(".pipeline");
      steps.forEach((s) => {
        const row = document.createElement("div");
        const safeState = String(s.state || "").replace(/[^a-zA-Z0-9_-]/g, "");
        row.className = safeState ? "pstep " + safeState : "pstep";
        const dot = document.createElement("span");
        dot.className = "dot";
        const label = document.createElement("span");
        label.textContent = String(s.label ?? "");
        const detail = document.createElement("span");
        detail.style.marginLeft = "auto";
        detail.textContent = String(s.detail ?? "");
        row.append(dot, label, detail);
        pipe.appendChild(row);
      });
    }
    if (hasCategory) host.querySelector(".ml-cat").textContent = task.result_category;
    if (task.updated_at) host.querySelector(".ml-time").textContent = task.updated_at;
    if (err) host.querySelector(".err").textContent = err;
    ensureGallery(task, host);
    if (err && errorDetails) {
      const errorJson = JSON.stringify(errorDetails, null, 2);
      host.querySelector(".task-error-json").textContent = errorJson;
      const copyButton = document.createElement("button");
      copyButton.type = "button";
      copyButton.className = "btn ghost small";
      copyButton.textContent = "复制诊断";
      copyButton.onclick = async () => {
        try {
          await navigator.clipboard.writeText(errorJson);
          toast("已复制失败诊断");
        } catch {
          toast("无法访问剪贴板，可选中下方诊断文本复制", "error");
        }
      };
      host.querySelector(".task-error-tools").appendChild(copyButton);
    }

    const actions = host.querySelector(".actions");
    const primaryActions = actions.querySelector('.task-primary-actions');
    const mediaActions = actions.querySelector('.task-media-actions');
    const fileActions = actions.querySelector('.task-file-actions');
    const managementActions = actions.querySelector('.task-management-actions');
    function addBtn(label, css, fn, group = managementActions, icon = '') {
      const b = document.createElement("button");
      b.type = 'button';
      b.className = "btn " + css;
      if (icon) b.innerHTML = AppIcons(icon);
      b.append(document.createTextNode(label));
      b.onclick = () => fn();
      group.appendChild(b);
      return b;
    }
    function addTaskAction(action, label, css, invoke, group, icon) {
      const key = task.task_id + ':' + action;
      const paint = (button, busy) => {
        button.disabled = busy;
        button.setAttribute('aria-busy', String(busy));
        button.querySelector('svg').outerHTML = AppIcons(busy ? 'pending' : icon);
      };
      const button = addBtn(label, css, async () => {
        if (taskActionBusy.has(key)) return;
        taskActionBusy.add(key);
        paint(button, true);
        try { await invoke(); }
        finally {
          taskActionBusy.delete(key);
          // A push or round trip to a different row can replace the inspector
          // before the bridge replies. Re-enable only this task's action.
          document.querySelectorAll(`[data-task-action="${CSS.escape(key)}"]`).forEach(b => paint(b, false));
        }
      }, group, icon);
      button.dataset.taskAction = key;
      if (taskActionBusy.has(key)) paint(button, true);
    }
    function addFileAction(label, invoke, group, icon) {
      return addBtn(label, 'ghost small', () => runInspectorAction(task.task_id, label, invoke), group, icon);
    }
    if (task.status === 'queued' && errorDetails?.code === 'model_missing') {
      addBtn(I18n.language === 'en' ? 'Prepare model' : '准备转写模型', 'primary small', () => {
        switchView('setup',{target:{step:'models'}});
      },primaryActions);
    }
    const playLabel = saved ? '打开文件' : '播放';
    const play = addBtn(playLabel, 'ghost small', () => {
      if (playback.get(task.task_id)?.state !== 'pending') {
        runInspectorAction(task.task_id, playLabel, () => playTask(task));
      }
    }, saved ? primaryActions : mediaActions, 'play');
    bindPlayback(play, task);
    if (missing || task.is_gallery || !playbackPath(task)) play.remove();
    const mediaPath = task.kind === 'download'
      ? task.downloaded_path || task.source_path : task.source_path || task.downloaded_path;
    if (mediaPath) addFileAction('定位媒体文件', () => AppApi.openPath(mediaPath), fileActions, 'folder');
    const resultPath = task.final_path || task.raw_path;
    const target = readingTarget(task);
    if (target) {
      const read = addBtn(target.tab ? '阅读原稿' : '在文本库阅读', 'primary small',
        () => MaterialNavigation.go('library', target), primaryActions, 'read');
      read.classList.add('task-read');
    }
    if (MaterialNavigation.isVideo(mediaPath, task.media_type)) {
      const videoButton = addBtn('在视频库定位', 'ghost small', () => MaterialNavigation.openVideo(task.task_id, videoButton), mediaActions, 'video');
    }
    if (resultPath) addFileAction('定位文稿文件', () => AppApi.openPath(resultPath), fileActions, 'document');
    if (task.status === 'awaiting_browser') {
      const next = document.createElement('div'); next.className = 'task-next-action';
      next.textContent = waitingExtension ? '已保存链接。打开已配对的浏览器，连接后自动继续。' : recovery === 'capture'
        ? '请打开已配对的浏览器。扩展连接后会自动获取视频地址。'
        : recovery === 'verify'
          ? '正在获取视频地址。如果需要登录或验证，请在原视频页完成。视频播放后会自动续下，无需再次提交。'
          : '等待浏览器提供视频地址，请回到视频页面继续下载。';
      host.querySelector('.inspector-meta').before(next);
      if (recovery !== 'capture') {
        const openLabel = recovery === 'verify' ? '打开原视频验证' : '前往视频页面';
        addBtn(openLabel, 'primary small', () => runInspectorAction(task.task_id, openLabel,
          () => AppApi.openVideoPage(task.task_id)), primaryActions, 'browser');
      }
    }
    if (localRecovery) {
      const note = document.createElement('div');
      note.className = 'task-next-action';
      note.textContent = missing ? '下载文件已移走，请先核对文件位置。'
        : errorCode === 'no_speech' ? '没有识别到语音。可以直接保留文件，或从原文件重试转写。'
        : ['suspected_noise','repetitive_hallucination'].includes(errorCode)
          ? '声音不清或重复过多。请先试听，确认有人声再重试。'
          : '原文件仍在本机，重试转写无需重新下载。';
      host.querySelector('.inspector-meta').before(note);
      const resolve = async action => {
        const result = await AppApi.resolveFailedTranscription(task.task_id, action);
        if (!result?.ok) return result;
        if (AppState.selected.size === 1 && AppState.selected.has(task.task_id)) {
          AppState.selected.clear();
          AppState.selected.add(result.task_id);
        }
        await refreshAll();
        return result;
      };
      if (missing && task.platform && task.platform !== 'unknown') {
        addBtn('回到原视频页', 'primary small', () => runInspectorAction(task.task_id, '回到原视频页',
          () => AppApi.openVideoPage(task.task_id)), primaryActions, 'browser');
      } else if (saved && task.can_keep_download) {
        const keep = MaterialNavigation.isVideo(mediaPath, task.media_type) ? '只保留视频' : '只保留音频';
        addBtn(keep, 'primary small', () => runInspectorAction(task.task_id, keep,
          () => resolve('keep')), primaryActions, 'download');
        addBtn('只重试转写', 'ghost small', () => runInspectorAction(task.task_id, '只重试转写',
          () => resolve('retry')), primaryActions, 'retry');
      } else if (task.local_asr_only) {
        addBtn('只重试转写', 'primary small', () => runInspectorAction(task.task_id, '只重试转写', async () => {
          const result = await AppApi.retranscribe([task.task_id], 'raw');
          if (!result?.created?.length) return {ok:false, error:result?.error || '没有可重建的转写任务'};
          await refreshAll();
          return result;
        }), primaryActions, 'retry');
      }
    } else if (task.retry_stage && task.status === 'done') {
      const label = task.retry_stage === 'title' ? '只重试标题' : '只重试整理';
      const note = document.createElement('div');
      note.className = 'task-next-action';
      note.hidden = true;
      actions.before(note);
      const retry = addBtn(label, 'ghost small', () => {
        if (note.hidden) {
          note.textContent = '仅重试未完成的步骤。托管模式消耗 AI 积分，自带密钥按服务商计费。';
          note.hidden = false;
          retry.textContent = I18n.t('确认重试');
          return;
        }
        runInspectorAction(task.task_id, label, async () => {
          const result = await AppApi.retryRefinement(task.task_id, task.retry_stage);
          if (result?.ok) {
            retry.disabled = true;
            retry.textContent = I18n.t('已提交重试');
            note.textContent = '处理完成后可在文本库查看结果。';
          }
          return result;
        });
      }, primaryActions, 'retry');
    } else if (retryRoute(task) === 'promote') {
      addTaskAction('transcribe', "转写", "primary small", async () => {
        try {
          const res = await AppApi.transcribeDownload(task.task_id);
          if (res && res.ok) toast("已加入转写队列");
          else if (res && res.already) toast(res.error || "该任务已在转写队列中，无需重复提交");
          else toast((res && res.error) || "无法开始转写", "error");
          refreshAll();
        } catch (err) {
          toast(err?.message || "无法开始转写，请重试", "error");
        }
      }, primaryActions, 'document');
    } else if (task.kind === "download" && ["failed", "retryable", "cancelled"].includes(task.status)) {
      if (task.platform === 'douyin' && task.status === 'failed' && !task.is_gallery && !task.downloaded_path) {
        addBtn('恢复原任务', 'primary small', () => runInspectorAction(task.task_id, '恢复原任务', async () => {
          const result = await AppApi.retryDownloads([task.task_id]);
          if (result?.needs_page?.length) return AppApi.openVideoPage(task.task_id);
          if (!result?.retried?.length) return {ok: false, error: result?.error || '该任务当前不可重试'};
          await refreshAll();
          return {ok: true};
        }), primaryActions, 'retry');
      } else if (task.platform === "douyin") {
        addTaskAction('open-page', "回视频页重下", "primary small", async () => {
          try {
            const res = await AppApi.openVideoPage(task.task_id);
            if (res && res.ok) toast("已打开视频页：请点页面上的下载按钮（视频地址有时效，建议先收藏）");
            else toast((res && res.error) || "无法打开视频页", "error");
          } catch (_) {
            toast("无法打开视频页", "error");
          }
        }, primaryActions, 'browser');
      } else {
        addTaskAction('retry-dl', "重试下载", "primary small", async () => {
          try {
            const res = await AppApi.retryDownloads([task.task_id]);
            const n = res && res.retried ? res.retried.length : 0;
            const need = res && res.needs_page ? res.needs_page.length : 0;
            if (n) toast(`已重新提交 ${n} 个下载`);
            if (need) toast("该任务需回视频页重新点击下载（地址有时效）", "error");
            if (!n && !need) toast((res && res.error) || "该任务当前不可重试", "error");
            refreshAll();
          } catch (_) {
            toast("重试失败", "error");
          }
        }, primaryActions, 'retry');
      }
    } else if (task.kind === "transcription" && retryRoute(task)) {
      const retryGroup = task.status === 'done' || resultPath ? managementActions : primaryActions;
      addTaskAction('retranscribe', task.status === "done" ? "重新转写" : "重试转写", retryGroup === primaryActions ? 'primary small' : 'ghost small', async () => {
        try {
          const res = task.status === 'retryable'
            ? await AppApi.requeue([task.task_id])
            : await AppApi.retranscribe([task.task_id]);
          if (res?.created?.length || res?.requeued?.length) toast("已加入转写队列");
          else toast(res?.error || "已在队列中或原文件不可用", "error");
          refreshAll();
        } catch (err) {
          toast(err?.message || "重新转写失败，请重试", "error");
        }
      }, retryGroup, 'retry');
    }
    if (ACTIVE.includes(task.status)) {
      addTaskAction('cancel', "取消", "ghost small", async () => {
        try {
          const res = await AppApi.cancel([task.task_id]);
          if (res && res.ok === false) toast(res.error || "取消请求未确认", "error");
          refreshAll();
        } catch (err) {
          toast(err?.message || "取消请求未确认", "error");
        }
      }, primaryActions, 'stop');
    }
    if (!task.is_gallery && TERMINAL.includes(task.status) && ((task.kind === "download" && task.downloaded_path) || task.final_path || task.raw_path)) {
      addBtn("仅删原视频（保留文稿）", "ghost small", () => deleteTaskVideosOnly([task.task_id], task.display_title || "该任务"), managementActions, 'video');
    }
    addBtn("删除", "danger small", () => deleteTask(task), managementActions, 'trash');
    const secondary = [...actions.querySelectorAll('button')].filter(button => !primaryActions.contains(button) && button !== play);
    secondary.forEach(button => button.classList.add('task-secondary-action'));
    if (secondary.length) {
      const more = addBtn('更多操作', 'ghost small task-more-trigger', () => {
        const mask = openModal('任务操作', '<div class="task-action-list"></div>');
        const list = mask.querySelector('.task-action-list');
        secondary.forEach(original => {
          const button = original.cloneNode(true);
          button.classList.remove('task-secondary-action');
          button.onclick = () => {
            closeModal();
            if (original.isConnected) original.click();
            else toast('任务状态已改变，请刷新后重试', 'error');
          };
          list.append(button);
        });
      }, actions);
      more.setAttribute('aria-haspopup', 'dialog');
    }
    renderInspectorAction();
  }

  function refreshAll() {
    const serial = ++tasksRequest, before = AppState.tasks;
    return AppApi.tasks().then((tasks) => {
      if (serial !== tasksRequest || before !== AppState.tasks) return;
      if (!Array.isArray(tasks)) throw new Error('Invalid task list');
      AppState.tasks = tasks;
      const valid = new Set(tasks.map(t => t.task_id));
      AppState.selected = new Set([...AppState.selected].filter(id => valid.has(id)));
      render();
    }).catch(() => { if (serial === tasksRequest && AppState.currentView === 'workbench') toast('刷新任务失败，请重试', 'error'); });
  }

  function taskKey(t) {
    return JSON.stringify([
      t.task_id, t.kind, t.status, Math.round((Number(t.progress) || 0) * 100), t.progress_text, t.error,
      t.display_title, t.platform, t.result_category, t.updated_at,
      t.final_path, t.raw_path, t.downloaded_path, t.source_path,
      t.download_saved, t.can_keep_download, t.local_asr_only, t.retry_stage, t.readable_tab, t.body_status, t.title_status, t.verify_status,
      t.cover_path, t.is_gallery, t.error_details,
    ]);
  }

  function dataKey(state, rowKeys) {
    const s = state || AppState;
    const tasks = s.tasks || [];
    const parts = tasks.map(t => {
      const key = taskKey(t);
      rowKeys?.set(t.task_id, key);
      return key;
    });
    return [
      s.currentView, s.filter, query, reasonFilter, new Date().toDateString(), (s.settings || {}).task_sort_order || "newest",
      tasks.length, parts.join(";"),
      JSON.stringify(s.summary || {}),
      s.worker && s.worker.running ? 1 : 0,
    ].join("#");
  }

  function syncSelection() {
    const list = document.getElementById("jobList");
    if (!list) return;
    list.querySelectorAll(".job").forEach((el) => {
      const on = AppState.selected.has(el.dataset.taskId);
      if (el.classList.contains("selected") === on) return;
      el.classList.toggle("selected", on);
      el.querySelector(".job-open")?.setAttribute("aria-pressed", String(on));
      const cb = el.querySelector(".job-check-input");
      if (cb && cb.checked !== on) cb.checked = on;
    });
    syncTaskSelectionControls();
  }

  function render(force) {
    const focused = document.activeElement;
    const overviewFocus = focused?.dataset?.overview;
    const previousOverview = document.querySelector('#inspector .task-overview');
    const inspectorTop = document.getElementById('inspector')?.scrollTop || 0;
    const filterFocus = focused?.closest?.('#jobFilters .filter')?.dataset.filter;
    const clearFocus = focused?.closest?.('#jobFilters .clear-completed');
    const inspectorFocus = focused?.closest?.('#inspector button')?.textContent;
    const detailFocus = focused?.matches?.('#inspector .task-extra summary') ? '.task-extra'
      : focused?.matches?.('#inspector .task-error-details summary') ? '.task-error-details' : '';
    const detailOpen = document.querySelector('#inspector .task-error-details')?.open &&
      AppState.selected.has(document.querySelector('#inspector .task-extra')?.dataset.taskId);
    visibleRows = filtered(AppState.tasks || []);
    reconcileSelection(visibleRows);
    const rowKeys = new Map();
    const key = dataKey(AppState, rowKeys);
    const structural = Boolean(force) || key !== render._lastKey;
    if (structural) {
      render._lastKey = key;
      const list = document.getElementById("jobList");
      const scrollTop = list ? list.scrollTop : 0;
      const focused = document.activeElement;
      const focusedRow = focused?.closest?.(".job");
      const focusTaskId = focusedRow?.dataset.taskId;
      const focusControl = focused?.classList?.contains("job-open") ? ".job-open"
        : focused?.classList?.contains("job-quick") ? ".job-quick"
        : focused?.classList?.contains("job-check-input") ? ".job-check-input" : null;
      buildLayout();
      renderFilters();
      renderList(force, rowKeys);
      const fresh = document.getElementById("jobList");
      if (fresh && scrollTop > 0) fresh.scrollTop = scrollTop;
      if (focusTaskId && focusControl && fresh) {
        [...fresh.querySelectorAll(".job")].find(row => row.dataset.taskId === focusTaskId)
          ?.querySelector(focusControl)?.focus({ preventScroll:true });
      }
    }
    syncSelection();
    // Keep pending confirmations, focus and disclosure state during unrelated
    // downloads. Only the overview depends on every task.
    const selectionKey = AppState.selected.size
      ? [batchSubmitting, batchCancelling, ...[...AppState.selected].map(id => rowKeys.get(id))].join(";")
      : key;
    if (force || selectionKey !== render._lastSelectionKey) {
      render._lastSelectionKey = selectionKey;
      renderInspector();
      const inspector = document.getElementById('inspector');
      if (inspector) {
        const samePane = (previousOverview && inspector.querySelector('.task-overview')) || inspector.querySelector('.task-extra[open]');
        inspector.scrollTop = samePane ? inspectorTop : 0;
      }
    }
    renderReceipt();
    if (filterFocus) [...document.querySelectorAll('#jobFilters .filter')].find(button => button.dataset.filter === filterFocus)?.focus({preventScroll:true});
    else if (clearFocus) document.querySelector('#jobFilters .clear-completed')?.focus({preventScroll:true});
    else if (overviewFocus) [...document.querySelectorAll('[data-overview]')].find(button => button.dataset.overview === overviewFocus)?.focus({preventScroll:true});
    else if (inspectorFocus) [...document.querySelectorAll('#inspector button')].find(button => button.textContent === inspectorFocus)?.focus({preventScroll:true});
    const details = document.querySelector('#inspector .task-error-details');
    if (details && detailOpen) details.open = true;
    if (detailFocus) document.querySelector('#inspector ' + detailFocus + ' summary')?.focus({preventScroll:true});
  }

  function snapshot() {
    const context = {
      query, reasonFilter, overviewFocus: document.activeElement?.dataset?.overview,
      filter: AppState.filter, selected: [...AppState.selected], anchorId: AppState.anchorId,
      scrollTop: document.getElementById('jobList')?.scrollTop || 0,
      inspectorScrollTop: document.getElementById('inspector')?.scrollTop || 0,
      quickFocus: document.activeElement?.closest('.job-quick')?.closest('.job')?.dataset.taskId,
      restoreReadingFocus: document.activeElement?.matches('#inspector .task-read'),
    };
    if (context.filter !== IMPORT_FILTER) savedContext = context;
    return context;
  }

  function enter(context = savedContext) {
    abortJobDragSelect();
    clearTimeout(queryTimer);
    query = context?.query || '';
    reasonFilter = context?.reasonFilter || '';
    let locatedId = '';
    if (context?.importTaskIds) {
      importTaskIds = new Set(context.importTaskIds);
      AppState.filter = IMPORT_FILTER;
      const rows = filtered(AppState.tasks || []);
      locatedId = rows[0]?.task_id || '';
      AppState.selected = new Set(rows.length === 1 ? [locatedId] : []);
      AppState.anchorId = rows.length === 1 ? locatedId : null;
    } else if (context?.taskIds) {
      const task = sorted(AppState.tasks || []).find(item => context.taskIds.includes(item.task_id));
      AppState.filter = '全部';
      AppState.selected = new Set(task ? [task.task_id] : []);
      AppState.anchorId = task?.task_id || null;
      locatedId = task?.task_id || '';
      if (!task) toast('关联任务已归档或移除，可在文本库查看已有结果', 'error');
    } else if (context) {
      AppState.filter = context.filter;
      AppState.selected = new Set(context.selected);
      AppState.anchorId = context.anchorId;
    } else if (AppState.filter === IMPORT_FILTER) {
      AppState.filter = '全部';
      AppState.selected.clear();
      AppState.anchorId = null;
    }
    render(true);
    document.getElementById('taskQuery').value = query;
    if (batchReceipt?.running && !batchTimer) pollBatchAgent();
    if (locatedId) {
      const row = [...document.querySelectorAll('.job')].find(node => node.dataset.taskId === locatedId);
      row?.scrollIntoView({block: 'center'});
      row?.querySelector('.job-open')?.focus({preventScroll: true});
    } else if (context) {
      document.getElementById('jobList').scrollTop = context.scrollTop;
      document.getElementById('inspector').scrollTop = context.inspectorScrollTop;
      if (context.quickFocus) {
        document.querySelector(`#jobList .job[data-task-id="${CSS.escape(context.quickFocus)}"] .job-quick`)?.focus({preventScroll:true});
      }
      if (context.restoreReadingFocus) document.querySelector('#inspector .task-read')?.focus({preventScroll: true});
      if (context.overviewFocus) [...document.querySelectorAll('[data-overview]')].find(btn => btn.dataset.overview === context.overviewFocus)?.focus({preventScroll:true});
    }
  }

  const EDITING_LEVELS = [
    { value: "", label: "沿用当前设置" },
    { value: "auto", label: "智能（按内容自选）" },
    { value: "light", label: "轻整理（保真）" },
    { value: "balanced", label: "适度整理（平衡）" },
    { value: "structured", label: "结构整理（成篇）" },
    { value: "rewrite", label: "精炼改写（自由）" },
  ];
  function levelLabel(value) {
    return (EDITING_LEVELS.find((item) => item.value === value) || {}).label || value;
  }
  function pickEditingLevel(onPick) {
    const mask = openModal(
      "选择整理力度",
      '<div class="task-action-list" id="editingLevelList"></div>',
      '<button class="btn ghost" id="dlgCancel" type="button">取消</button>',
    );
    const list = mask.querySelector("#editingLevelList");
    EDITING_LEVELS.forEach((item) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn ghost small";
      btn.textContent = item.label;
      btn.onclick = () => { closeModal(); onPick(item.value); };
      list.appendChild(btn);
    });
    mask.querySelector("#dlgCancel").onclick = closeModal;
  }

  function openQuickAdd(initialTab = "links") {
    const directPick = initialTab === "files" || initialTab === "folder";
    let tab = initialTab === "import" || directPick ? "import" : "links";
    let busy = false;
    const mask = openModal(
      "添加内容",
      `<div class="quick-add-tabs" role="tablist" aria-label="添加方式">
         <button class="quick-add-tab" id="quickAddTabLinks" type="button" role="tab" aria-controls="quickAddPanelLinks" data-tab="links">粘贴链接</button>
         <button class="quick-add-tab" id="quickAddTabImport" type="button" role="tab" aria-controls="quickAddPanelImport" data-tab="import">导入本地媒体</button>
       </div>
       <div class="quick-add-panel" id="quickAddPanelLinks" role="tabpanel" aria-labelledby="quickAddTabLinks" data-panel="links">
         <textarea id="quickLinkUrl" placeholder="粘贴 B 站、YouTube、X 或抖音链接（Ctrl+Enter 快速提交）" rows="3"></textarea>
         <label class="quick-add-check"><input id="quickLinkTranscribe" type="checkbox" checked><span>下载后自动转写</span></label>
       </div>
       <div class="quick-add-panel" id="quickAddPanelImport" role="tabpanel" aria-labelledby="quickAddTabImport" data-panel="import" hidden>
         <div class="quick-add-import-box">
           <p>选择本机视频或录音文件加入转写队列；原媒体保留在原位置。</p>
           <div class="quick-add-import-actions">
             <button class="btn primary small" type="button" id="quickPickFiles">选择文件</button>
             <button class="btn ghost small" type="button" id="quickPickFolder">选择文件夹</button>
           </div>
         </div>
       </div>
       <p class="quick-add-status" id="quickAddStatus" role="status" aria-live="polite"></p>
       <div id="quickAddResults"></div>
       <div class="quick-add-browser-row">
         <span>想直接在视频页一键采集？</span>
         <button class="btn ghost tiny" type="button" id="quickOpenBrowser">前往浏览器配对</button>
       </div>`,
      `<button class="btn ghost" id="dlgCancel" type="button">关闭</button>
       <button class="btn primary" id="quickAddSubmit" type="button">加入任务</button>`,
    );
    const tablist = mask.querySelector(".quick-add-tabs");
    const tabs = [...mask.querySelectorAll(".quick-add-tab")];
    const panels = [...mask.querySelectorAll(".quick-add-panel")];
    const urlInput = mask.querySelector("#quickLinkUrl");
    urlInput.placeholder = I18n.language === "en" ? "Paste video links, one per line" : "粘贴视频链接，每行一个";
    const results = mask.querySelector("#quickAddResults");
    const transcribeBox = mask.querySelector("#quickLinkTranscribe");
    const statusEl = mask.querySelector("#quickAddStatus");
    const submitBtn = mask.querySelector("#quickAddSubmit");
    const cancelBtn = mask.querySelector("#dlgCancel");

    const setStatus = (text, isError = false) => {
      statusEl.textContent = text;
      statusEl.classList.toggle("is-error", isError);
    };
    const paintTab = (focusInput = true) => {
      tabs.forEach((btn) => {
        const active = btn.dataset.tab === tab;
        btn.classList.toggle("is-active", active);
        btn.setAttribute("aria-selected", String(active));
        btn.tabIndex = active ? 0 : -1;
      });
      panels.forEach((p) => { p.hidden = p.dataset.panel !== tab; });
      submitBtn.hidden = tab !== "links";
      results.replaceChildren();
      setStatus("");
      if (focusInput && tab === "links") urlInput.focus({ preventScroll: true });
    };
    tabs.forEach((btn) => {
      btn.onclick = () => { if (!busy) { tab = btn.dataset.tab; paintTab(true); } };
    });
    window.bindRovingKeys?.(tablist, '[role="tab"]', (btn) => {
      if (!busy) { tab = btn.dataset.tab; paintTab(false); }
    });
    cancelBtn.onclick = closeModal;
    mask.querySelector("#quickOpenBrowser").onclick = () => { closeModal(); switchView("browser"); };

    const submitLink = async () => {
      if (busy) return;
      const raw = urlInput.value.trim();
      if (!raw) { setStatus("请先粘贴视频链接", true); urlInput.focus(); return; }
      busy = true;
      submitBtn.disabled = true;
      urlInput.disabled = true;
      setStatus("正在提交…");
      try {
        const res = await Tools.submitLinks({url:raw, transcribe:transcribeBox.checked}, "已加入任务队列");
        if (!res.ok) {
          urlInput.value = res.remaining;
          setStatus(res.message, true);
          Tools.showItems(results, res.items);
          if (res.ids.length) refreshAll();
          return;
        }
        if (mask.isConnected) closeModal();
        toast(res.message);
        refreshAll();
      } catch (error) {
        setStatus(error?.message || "提交失败，请重试", true);
      } finally {
        busy = false;
        if (submitBtn.isConnected) submitBtn.disabled = false;
        if (urlInput.isConnected) urlInput.disabled = false;
      }
    };
    submitBtn.onclick = submitLink;
    urlInput.addEventListener("keydown", (event) => {
      if (window.isImeEnter?.(event)) return;
      if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
        event.preventDefault();
        submitLink();
      }
    });

    const runImport = async (invoke) => {
      if (busy) return;
      busy = true;
      setStatus("正在读取媒体，加入转写队列…");
      mask.querySelectorAll("#quickPickFiles, #quickPickFolder").forEach((b) => { b.disabled = true; });
      try {
        const res = await invoke();
        if (res?.cancelled) {
          setStatus("");
          if (directPick && mask.isConnected) closeModal();
          return;
        }
        if (!res?.ok) {
          setStatus(res?.error || "导入未完成，请重试", true);
          Tools.showItems(results, res?.items);
          return;
        }
        const count = Array.isArray(res.enqueued) ? res.enqueued.length : (res.imported || 0);
        if ((res.failed || res.skipped) && res.items?.length) {
          setStatus(Tools.importReceipt(res, count), !!res.failed);
          Tools.showItems(results, res.items);
          refreshAll();
          return;
        }
        if (mask.isConnected) closeModal();
        toast(Tools.importReceipt(res, count), res.failed ? "error" : undefined);
        refreshAll();
      } catch (_) {
        setStatus("导入未完成，请检查文件后重试", true);
      } finally {
        busy = false;
        mask.querySelectorAll("#quickPickFiles, #quickPickFolder").forEach((b) => { if (b.isConnected) b.disabled = false; });
      }
    };
    mask.querySelector("#quickPickFiles").onclick = () => runImport(() => AppApi.pickImport());
    mask.querySelector("#quickPickFolder").onclick = () => runImport(() => AppApi.pickFolderImport());

    paintTab();
    if (directPick) runImport(() => initialTab === "files" ? AppApi.pickImport() : AppApi.pickFolderImport());
  }

  return { render, enter, leave, snapshot, refreshAll, openQuickAdd, __progressInternals: { stageLines, pipeline, percent, dataKey } };
})();

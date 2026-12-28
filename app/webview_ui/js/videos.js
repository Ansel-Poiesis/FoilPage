// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
/* Downloaded media stays local; preview URLs are issued by the desktop bridge. */
'use strict';
window.Videos = (() => {
  let request = 0, playRequest = 0, lastTaskKey = "", lastItemsKey = "", lastVideoRevision = -1;
  let contextMenu = null, menuAnchor = null, menuEvents = null, pageObserver = null, activePlayer = null;
  let scanTimer = null, scanGeneration = 0, scanVisibilityHandler = null;
  const deleting = new Set();
  const deinterlacing = new Set();
  const transcribing = new Set();
  const expandedGroups = new Set();
  let cleaningMissing = false;
  let currentItems = new Map();
  let savedScroll = 0, savedReadId = '', pendingContext = null;
  let locatedVideoId = null, locateFrame = 0;
  let catalogLoaded = false;
  const playIcon = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m8 5 11 7-11 7Z"/></svg>';
  const stackIcon = '<svg class="video-stack-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m12 3 9 4.5-9 4.5-9-4.5L12 3Z"/><path d="m3 12 9 4.5 9-4.5"/><path d="m3 16.5 9 4.5 9-4.5"/></svg>';
  const chevronIcon = '<svg class="video-stack-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>';
  function stopLocating() {
    locatedVideoId = null;
    cancelAnimationFrame(locateFrame); locateFrame = 0;
  }
  function findVideoNode(grid, videoId) {
    if (!grid || !videoId) return null;
    const card = [...grid.querySelectorAll('.video-card')].find(node => node.dataset.videoId === videoId);
    if (card) return { card, stackItem: null };
    const stackItem = [...grid.querySelectorAll('.video-stack-item')].find(node => node.dataset.videoId === videoId);
    if (stackItem) return { card: stackItem.closest('.video-card'), stackItem };
    return null;
  }
  function setCardGroupExpanded(card, expanded) {
    if (!card?.classList?.contains('is-repair-group')) return;
    const key = card.dataset.groupKey || "";
    const next = Boolean(expanded);
    if (key) {
      if (next) expandedGroups.add(key);
      else expandedGroups.delete(key);
    }
    card.classList.toggle('is-expanded', next);
    const toggle = card.querySelector('.video-stack-toggle');
    const drawer = card.querySelector('.video-stack-drawer');
    if (toggle) {
      toggle.setAttribute('aria-expanded', String(next));
      const labelNode = toggle.querySelector('.video-stack-toggle-text');
      const copy = next ? toggle.dataset.labelExpanded : toggle.dataset.labelCollapsed;
      if (labelNode && copy) labelNode.textContent = window.I18n?.t ? I18n.t(copy) : copy;
    }
    if (drawer) drawer.hidden = !next;
  }
  function settleLocatedVideo() {
    if (!locatedVideoId || locateFrame) return;
    locateFrame = requestAnimationFrame(() => {
      locateFrame = 0;
      if (AppState.currentView !== 'videos' || !locatedVideoId) return;
      const grid = document.getElementById('videoGrid');
      const hit = findVideoNode(grid, locatedVideoId);
      if (!hit) return;
      if (hit.stackItem) {
        setCardGroupExpanded(hit.card, true);
        hit.stackItem.classList.add('is-located');
        hit.stackItem.scrollIntoView({block: 'center'});
      } else if (hit.card) {
        hit.card.classList.add('is-located');
        hit.card.scrollIntoView({block: 'center'});
      }
    });
  }
  function mediaUrl(value) {
    if (typeof value !== "string") return "";
    if (/^data:image\/(?:png|jpeg|webp);base64,[A-Za-z0-9+/=]+$/.test(value)) return value;
    try {
      const url = new URL(value);
      return url.protocol === "http:" && ["127.0.0.1", "localhost", "[::1]"].includes(url.hostname) && !url.username && !url.password ? url.href : "";
    } catch (_) { return ""; }
  }
  function duration(value) {
    const seconds = Math.floor(Number(value));
    if (!Number.isFinite(seconds) || seconds < 1) return "";
    return (seconds >= 3600 ? Math.floor(seconds / 3600) + ":" : "")
      + (seconds >= 3600 ? String(Math.floor(seconds / 60) % 60).padStart(2,"0") : Math.floor(seconds / 60))
      + ":" + String(seconds % 60).padStart(2,"0");
  }
  function setStatus(message, error) {
    const node = document.getElementById("videosStatus");
    const toolbar = node?.closest(".videos-toolbar");
    if (node) { node.textContent = message; node.setAttribute("role",error ? "alert" : "status"); }
    if (toolbar) toolbar.hidden = !message;
  }
  function stopScanPoll() {
    ++scanGeneration;
    clearTimeout(scanTimer); scanTimer = null;
    if (scanVisibilityHandler) {
      document.removeEventListener('visibilitychange', scanVisibilityHandler);
      scanVisibilityHandler = null;
    }
  }
  function updateCancelButton(scan) {
    const button = document.getElementById('cancelVideoScan');
    if (!button) return;
    const running = scan?.running === true;
    const cancelling = running && scan?.state === 'cancelling';
    if (cancelling) window.lockButtonWidth?.(button);
    else window.unlockButtonWidth?.(button);
    button.hidden = !running;
    button.disabled = cancelling;
    button.textContent = cancelling ? '正在取消…' : '取消扫描';
    button.setAttribute('aria-label', cancelling ? '正在取消视频扫描' : '取消视频扫描');
  }
  function scanStatus(scan) {
    if (!scan || scan.running !== true) return;
    const visited = Math.max(0, Number(scan.visited) || 0);
    updateCancelButton(scan);
    setStatus(scan.state === 'cancelling'
      ? '正在取消扫描（已读取 ' + visited + ' 个视频）'
      : '正在扫描（已读取 ' + visited + ' 个视频）');
    document.getElementById('videoGrid')?.setAttribute('aria-busy', 'true');
    if (!currentItems.size) {
      listState('正在读取视频');
      const detail = document.querySelector('#videosReadState p');
      if (detail) detail.textContent = '已读取 ' + visited + ' 个视频';
    }
  }
  function followScan(scan) {
    stopScanPoll();
    if (scan?.running !== true || typeof AppApi.videoScanStatus !== 'function') return;
    const generation = scanGeneration;
    let pollAttempts = 0;
    let pollInFlight = false;
    const pollDelays = [250, 400, 750, 1000];
    function failed() {
      if (currentItems.size) {
        setStatus('扫描暂时中断，可重新刷新', true);
        document.getElementById('videoGrid')?.setAttribute('aria-busy', 'false');
      } else listState('扫描暂时中断', true);
    }
    async function poll() {
      clearTimeout(scanTimer); scanTimer = null;
      if (pollInFlight || generation !== scanGeneration || AppState.currentView !== 'videos') return;
      if (document.hidden) return;
      pollInFlight = true;
      try {
        const result = await AppApi.videoScanStatus();
        if (generation !== scanGeneration || AppState.currentView !== 'videos') return;
        if (!result?.ok) { failed(); return; }
        if (result.scan?.running === true) {
          scanStatus(result.scan);
          if (!document.hidden && generation === scanGeneration && AppState.currentView === 'videos') {
            const delay = pollDelays[Math.min(pollAttempts++, pollDelays.length - 1)];
            clearTimeout(scanTimer);
            scanTimer = setTimeout(poll, delay);
          }
        } else {
          stopScanPoll();
          updateCancelButton(result.scan);
          // Discovery completion may add records without changing task progress.
          // Skip the redundant second catalog fetch when backend confirms no changes.
          if (result.scan?.changed === false && currentItems.size > 0) {
            document.getElementById('videoGrid')?.setAttribute('aria-busy', 'false');
            setStatus(result.scan?.state === 'cancelled' ? '扫描已取消，已登记的视频保留' : '');
          } else {
            await refresh(false);
            if (result.scan?.state === 'cancelled') {
              setStatus('扫描已取消，已登记的视频保留');
            }
          }
        }
      } catch (_) {
        if (generation === scanGeneration && AppState.currentView === 'videos') failed();
      } finally {
        pollInFlight = false;
      }
    }
    scanVisibilityHandler = () => {
      if (generation !== scanGeneration || AppState.currentView !== 'videos') {
        stopScanPoll();
        return;
      }
      if (document.hidden) {
        clearTimeout(scanTimer); scanTimer = null;
      } else {
        clearTimeout(scanTimer); scanTimer = null;
        if (!pollInFlight) poll();
      }
    };
    document.addEventListener('visibilitychange', scanVisibilityHandler);
    if (!document.hidden) {
      clearTimeout(scanTimer);
      scanTimer = setTimeout(poll, pollDelays[pollAttempts++]);
    }
  }
  async function cancelScan() {
    const button = document.getElementById('cancelVideoScan');
    if (!button || button.disabled || typeof AppApi.cancelVideoScan !== 'function') return;
    window.lockButtonWidth?.(button);
    button.disabled = true;
    button.textContent = '正在取消…';
    setStatus('正在停止扫描，已登记的视频会保留');
    try {
      const result = await AppApi.cancelVideoScan();
      if (!result?.ok) throw new Error(result?.error || result?.message || '无法取消扫描');
      if (result.scan?.running === true) {
        scanStatus(result.scan);
        followScan(result.scan);
      } else {
        updateCancelButton(result.scan);
        await refresh(false);
        if (result.scan?.state === 'cancelled') {
          setStatus('扫描已取消，已登记的视频保留');
        }
      }
    } catch (error) {
      updateCancelButton({running:true,state:'scanning'});
      setStatus(error?.message || '无法取消扫描，请重试', true);
    }
  }
  function closeMenu(restoreFocus = false) {
    menuEvents?.abort(); menuEvents = null;
    contextMenu?.remove(); contextMenu = null;
    const anchor = menuAnchor; menuAnchor = null;
    anchor?.classList.remove("is-menu-target");
    if (restoreFocus && anchor?.isConnected) anchor.focus({preventScroll:true});
  }
  function stopPlayer() {
    ++playRequest;
    if (activePlayer?.node.isConnected) closeModal();
    activePlayer = null;
  }
  async function openLocation(item) {
    try {
      const result = await AppApi.openVideoLocation(item.id);
      if (!result?.ok) toast(result?.error || result?.message || "暂时无法打开视频位置", "error");
    } catch (_) { toast("暂时无法打开视频位置，请重试", "error"); }
  }
  async function openExternalPlayer(item) {
    if (!item.source_path) { toast("找不到本地视频路径", "error"); return; }
    try {
      const result = await AppApi.playMedia({ kind: "video", source_path: item.source_path });
      if (!result?.ok) toast(result?.error || "暂时无法用系统播放器打开", "error");
    } catch (_) { toast("暂时无法用系统播放器打开，请重试", "error"); }
  }
  async function deinterlaceVideo(item, mode = "") {
    if (!item?.id || deinterlacing.has(item.id)) return false;
    deinterlacing.add(item.id);
    try {
      const result = await AppApi.deinterlaceVideo(item.id, mode);
      if (result?.ok) {
        toast(result.message || "已开始去横纹修复，完成后将自动加入视频库并通知你");
        return true;
      }
      toast(result?.error || "暂时无法启动去横纹修复，请重试", "error");
      return false;
    } catch (_) {
      toast("暂时无法启动去横纹修复，请重试", "error");
      return false;
    } finally {
      deinterlacing.delete(item.id);
    }
  }
  async function repairVideo(item, options = {}) {
    if (!item?.id || deinterlacing.has(item.id)) return false;
    if (typeof AppApi.repairVideo !== "function") return deinterlaceVideo(item);
    deinterlacing.add(item.id);
    try {
      const result = await AppApi.repairVideo(item.id, options || {});
      if (result?.ok) {
        toast(result.message || "已开始视频修复，完成后将自动加入视频库并通知你");
        return true;
      }
      toast(result?.error || "暂时无法启动视频修复，请重试", "error");
      return false;
    } catch (_) {
      toast("暂时无法启动视频修复，请重试", "error");
      return false;
    } finally {
      deinterlacing.delete(item.id);
    }
  }
  function parsePathParts(sourcePath) {
    if (typeof sourcePath !== "string" || !sourcePath.trim()) return { dir: "", stem: "" };
    const normalized = sourcePath.trim().replace(/\\/g, "/");
    const slash = normalized.lastIndexOf("/");
    const dir = (slash >= 0 ? normalized.slice(0, slash) : "").toLowerCase();
    const base = slash >= 0 ? normalized.slice(slash + 1) : normalized;
    const dot = base.lastIndexOf(".");
    const stem = (dot > 0 ? base.slice(0, dot) : base).toLowerCase();
    return { dir, stem };
  }
  function stripRepairStemSuffix(stem) {
    if (typeof stem !== "string" || !stem) return "";
    const match = stem.match(/^(.+?)-(?:去拉丝|去横纹|已修复)(?:-(?:\d+|[a-f0-9]{8}))?$/i);
    return match ? match[1] : "";
  }
  function isRepairedItem(item) {
    if (!item || typeof item !== "object") return false;
    if (item.is_repaired_copy === true) return true;
    if (typeof item.repair_source_id === "string" && item.repair_source_id.trim()) return true;
    return Boolean(stripRepairStemSuffix(parsePathParts(item.source_path).stem));
  }
  function repairedLabelOf(item) {
    const explicit = typeof item?.repair_label === "string" ? item.repair_label.trim() : "";
    if (explicit) return explicit;
    const stem = parsePathParts(item?.source_path).stem;
    const title = typeof item?.title === "string" ? item.title : "";
    if (/-(?:去拉丝|去横纹)(?:-(?:\d+|[a-f0-9]{8}))?$/i.test(stem) || /（(?:去横纹|去拉丝)）$/.test(title)) {
      return "已去横纹";
    }
    return "已修复";
  }
  function groupPlayableVideos(items) {
    const byId = new Map();
    const indexById = new Map();
    const originByDirStem = new Map();
    items.forEach((item, idx) => {
      byId.set(item.id, item);
      indexById.set(item.id, idx);
      if (!isRepairedItem(item)) {
        const parts = parsePathParts(item.source_path);
        if (parts.stem) {
          const key = `${parts.dir}\0${parts.stem}`;
          if (!originByDirStem.has(key)) originByDirStem.set(key, item.id);
        }
      }
    });
    const parentMap = new Map();
    items.forEach(item => {
      const explicit = typeof item.repair_source_id === "string" ? item.repair_source_id.trim() : "";
      if (explicit && explicit !== item.id && byId.has(explicit)) {
        parentMap.set(item.id, explicit);
        return;
      }
      const parts = parsePathParts(item.source_path);
      const baseStem = stripRepairStemSuffix(parts.stem);
      if (baseStem) {
        const candidate = originByDirStem.get(`${parts.dir}\0${baseStem}`);
        if (candidate && candidate !== item.id) {
          parentMap.set(item.id, candidate);
        }
      }
    });
    const rootOf = (id) => {
      let cur = id;
      const seen = new Set([cur]);
      while (parentMap.has(cur)) {
        const next = parentMap.get(cur);
        if (!next || seen.has(next)) break;
        seen.add(next);
        cur = next;
      }
      return cur;
    };
    const buckets = new Map();
    items.forEach((item, idx) => {
      const rootId = rootOf(item.id);
      let bucket = buckets.get(rootId);
      if (!bucket) {
        bucket = { key: rootId, members: [], firstIndex: idx };
        buckets.set(rootId, bucket);
      }
      bucket.members.push(item);
      if (idx < bucket.firstIndex) bucket.firstIndex = idx;
    });
    const compareNewest = (a, b) => {
      const ta = String(a.downloaded_at || "");
      const tb = String(b.downloaded_at || "");
      if (ta !== tb) return ta > tb ? -1 : 1;
      return (indexById.get(a.id) ?? 0) - (indexById.get(b.id) ?? 0);
    };
    const groups = [];
    for (const bucket of buckets.values()) {
      if (bucket.members.length === 1) {
        groups.push({ key: bucket.key, primary: bucket.members[0], folded: [], firstIndex: bucket.firstIndex });
        continue;
      }
      const repaired = bucket.members.filter(m => isRepairedItem(m) || parentMap.has(m.id)).sort(compareNewest);
      const originals = bucket.members.filter(m => !repaired.includes(m)).sort(compareNewest);
      const primary = repaired[0] || originals[0] || bucket.members[0];
      const folded = [...repaired.slice(repaired[0] === primary ? 1 : 0), ...originals.filter(m => m !== primary)];
      groups.push({ key: bucket.key, primary, folded, firstIndex: bucket.firstIndex });
    }
    groups.sort((a, b) => a.firstIndex - b.firstIndex);
    return groups;
  }
  function stackToggleCopy(folded, expanded) {
    const count = folded.length;
    const hasOriginal = folded.some(sub => !isRepairedItem(sub));
    if (count === 1 && hasOriginal) {
      return expanded ? "收起原片" : "原片已折叠";
    }
    if (hasOriginal) {
      return expanded ? "收起旧版本" : `原片等 ${count} 个版本`;
    }
    return expanded ? "收起旧版本" : `${count} 个旧版本已折叠`;
  }
  function cardHealthBadge(item, group = null) {
    if (item.deinterlacing === true || group?.folded?.some(sub => sub.deinterlacing === true)) {
      return { text: "修复中…", busy: true, repaired: false };
    }
    if (item.combing_detected === true) {
      return { text: "检测到横纹", busy: false, repaired: false };
    }
    const h = item.video_health && typeof item.video_health === "object" ? item.video_health : {};
    const issues = Array.isArray(item.video_issues) ? item.video_issues : [];
    if (h.hdr || issues.includes("hdr")) return { text: "HDR 泛白", busy: false, repaired: false };
    if (h.audio_one_sided || issues.includes("audio_one_sided")) return { text: "单边声道", busy: false, repaired: false };
    if (h.audio_low_volume || issues.includes("audio_low_volume")) return { text: "音量偏小", busy: false, repaired: false };
    if (h.black_bars || issues.includes("black_bars")) return { text: "检测到黑边", busy: false, repaired: false };
    if (isRepairedItem(item)) {
      return { text: repairedLabelOf(item), busy: false, repaired: true };
    }
    return null;
  }
  async function submitTranscription(item, jobIds, button) {
    if (transcribing.has(item.id)) return;
    transcribing.add(item.id);
    button.setAttribute("aria-busy", "true");
    const retry = jobIds.length > 0;
    const previousTasks = AppState.tasks;
    try {
      const result = retry ? await AppApi.retranscribe(jobIds) : await AppApi.transcribeVideo(item.id);
      if (Array.isArray(result?.tasks) && previousTasks === AppState.tasks) AppState.tasks = result.tasks;
      if (result?.already) {
        toast(result.error || "该视频已在转写队列中");
      } else if (result?.ok && result.created?.length) {
        // The video API returns prefixed IDs. Retranscribe returns bare job IDs.
        const taskIds = result.created.map(id => retry ? 'job:' + id : id);
        toast(I18n.t(retry ? "已提交重新转写" : "已加入转写队列"), "success", {
          title: item.title,
          targetKey: taskIds,
          actionLabel: "查看任务",
          onAction: () => window.openNativeTarget({view: 'workbench', taskIds}),
        });
      } else {
        toast(result?.error || (retry ? "未能重新转写，请在任务页查看状态" : "无法开始转写，请重试"), "error");
        return;
      }
      if (AppState.currentView === "videos") await refresh();
    } catch (_) { toast(retry ? "重新转写失败，请重试" : "无法开始转写，请重试", "error"); }
    finally { transcribing.delete(item.id); button.removeAttribute("aria-busy"); }
  }
  async function relinkMissingVideo(item) {
    try {
      const picked = await AppApi.pickOpenFile();
      if (!picked?.ok || !picked.path) return;
      const result = await AppApi.relinkVideo(item.id, picked.path);
      if (!result?.ok) { toast(result?.error || "重新定位失败，请确认选择的是原视频文件", "error"); return; }
      if (Array.isArray(result.tasks)) AppState.tasks = result.tasks;
      if (AppState.currentView === "videos") {
        if (Array.isArray(result.items)) { ++request; applyItems(result.items); }
        else await refresh();
      }
      toast(result.message || "已重新关联原视频文件");
    } catch (_) { toast("重新定位失败，请重试", "error"); }
  }
  function formatSize(bytes) {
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
  function openSpaceCleaner(onChanged = null) {
    closeMenu(); stopPlayer();
    const mask = openModal(
      "视频空间清理",
      `<div class="cleaner-panel" id="videoSpaceCleaner">
         <div class="cleaner-summary" id="vcSummary" role="status">正在扫描托管下载视频…</div>
         <div class="cleaner-banner" id="vcMissingBanner" hidden>
           <span id="vcMissingText"></span>
           <button class="btn ghost small" id="vcCleanMissingBtn" type="button">清理失效索引</button>
         </div>
         <div class="cleaner-toolbar">
           <div class="cleaner-filters" id="vcFilters" role="group" aria-label="筛选条件">
             <button class="seg active" type="button" data-filter="all">全部托管</button>
             <button class="seg" type="button" data-filter="transcribed">已转写完成</button>
             <button class="seg" type="button" data-filter="older_7d">7 天前</button>
             <button class="seg" type="button" data-filter="older_30d">30 天前</button>
             <button class="seg" type="button" data-filter="large_100m">大于 100 MB</button>
           </div>
           <div class="cleaner-toolbar-right">
             <input id="vcSearch" class="ctrl cleaner-search" type="search" placeholder="搜索标题或来源…" aria-label="搜索待清理视频" spellcheck="false">
             <select id="vcSort" class="ctrl cleaner-sort" aria-label="排序方式">
               <option value="size_desc">体积最大</option>
               <option value="oldest">最旧优先</option>
               <option value="newest">最新优先</option>
             </select>
           </div>
         </div>
         <div class="cleaner-list" id="vcList" role="list" aria-label="可清理的托管视频"></div>
       </div>`,
      `<div class="cleaner-foot">
         <div class="cleaner-foot-left">
           <button class="btn ghost small" id="vcSelectAll" type="button" disabled>全选当前</button>
           <button class="btn ghost small" id="vcInvert" type="button" disabled>反选</button>
           <button class="btn ghost small" id="vcSelectNone" type="button" disabled>清空选择</button>
           <span class="cleaner-sel-info" id="vcSelInfo" role="status">已选 0 项</span>
         </div>
         <div class="cleaner-foot-right">
           <button class="btn ghost" id="vcClose" type="button">关闭</button>
           <button class="btn danger" id="vcDelete" type="button" disabled>删除所选</button>
         </div>
       </div>`
    );
    mask.querySelector(".modal")?.classList.add("cleaner-modal");
    const summaryEl = mask.querySelector("#vcSummary");
    const cleaner = mask.querySelector("#videoSpaceCleaner");
    const missingBanner = mask.querySelector("#vcMissingBanner");
    const missingText = mask.querySelector("#vcMissingText");
    const cleanMissingBtn = mask.querySelector("#vcCleanMissingBtn");
    const filtersEl = mask.querySelector("#vcFilters");
    const searchEl = mask.querySelector("#vcSearch");
    const sortEl = mask.querySelector("#vcSort");
    const listEl = mask.querySelector("#vcList");
    const selAllBtn = mask.querySelector("#vcSelectAll");
    const invertBtn = mask.querySelector("#vcInvert");
    const selNoneBtn = mask.querySelector("#vcSelectNone");
    const selInfo = mask.querySelector("#vcSelInfo");
    const delBtn = mask.querySelector("#vcDelete");
    mask.querySelector("#vcClose").onclick = closeModal;

    let filterMode = "all";
    let sortBy = "size_desc";
    let searchQuery = "";
    let items = [];
    let visibleItems = [];
    let recycleBin = true;
    const selected = new Set();
    let lastCheckedIndex = -1;
    let busy = false;
    let loadSeq = 0;

    function applySearchFilter() {
      const q = searchQuery.trim().toLowerCase();
      visibleItems = q
        ? items.filter(it => (it.title || it.filename || "").toLowerCase().includes(q)
          || (it.source || "").toLowerCase().includes(q))
        : items.slice();
    }

    function syncSelection() {
      let bytes = 0;
      let count = 0;
      for (const item of items) {
        if (selected.has(item.id)) {
          count += 1;
          bytes += Number(item.size_bytes) || 0;
        }
      }
      const visibleSelected = visibleItems.filter(it => selected.has(it.id)).length;
      selAllBtn.disabled = busy || !visibleItems.length || visibleSelected === visibleItems.length;
      invertBtn.disabled = busy || !visibleItems.length;
      selNoneBtn.disabled = busy || count === 0;
      delBtn.disabled = busy || count === 0;
      sortEl.disabled = searchEl.disabled = busy;
      cleanMissingBtn.disabled = busy || missingBanner.hidden;
      const modeHint = recycleBin ? "（移入回收站）" : "（永久删除）";
      selInfo.textContent = count > 0
        ? `已选 ${count} 项，${formatSize(bytes)}${modeHint}`
        : `已选 0 项${modeHint}`;
    }

    function renderList() {
      applySearchFilter();
      lastCheckedIndex = -1;
      listEl.replaceChildren();
      if (!visibleItems.length) {
        const empty = document.createElement("div");
        empty.className = "cleaner-empty";
        empty.textContent = searchQuery.trim()
          ? "没有匹配该关键词的托管视频。"
          : filterMode === "all"
            ? "当前没有可清理的托管下载视频（外部手动导入的文件受保护，不会出现在此列表）。"
            : "当前筛选条件下没有匹配的托管视频。";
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
        cb.checked = selected.has(item.id);
        cb.addEventListener("click", (e) => {
          if (e.shiftKey && lastCheckedIndex >= 0 && lastCheckedIndex < visibleItems.length) {
            const targetState = cb.checked;
            const lo = Math.min(lastCheckedIndex, idx);
            const hi = Math.max(lastCheckedIndex, idx);
            const boxes = listEl.querySelectorAll('input[type="checkbox"]');
            for (let i = lo; i <= hi; i++) {
              const id = visibleItems[i].id;
              if (targetState) selected.add(id);
              else selected.delete(id);
              if (boxes[i]) boxes[i].checked = targetState;
            }
            syncSelection();
          } else {
            if (cb.checked) selected.add(item.id);
            else selected.delete(item.id);
            syncSelection();
          }
          lastCheckedIndex = idx;
          resetArm();
        });
        const info = document.createElement("div");
        info.className = "cleaner-row-main";
        const title = document.createElement("div");
        title.className = "cleaner-row-title";
        title.textContent = item.title || item.filename || "未命名视频";
        title.title = item.source_path || title.textContent;
        const meta = document.createElement("div");
        meta.className = "cleaner-row-meta";
        const badge = document.createElement("span");
        badge.className = "cleaner-badge" + (item.transcribed ? " is-done" : "");
        badge.textContent = item.transcribed ? "已转写" : "未转写";
        const detail = document.createElement("span");
        detail.textContent = [item.source || "下载", item.modified_at, formatAgeDays(item.age_days)].filter(Boolean).join("，");
        meta.append(badge, detail);
        info.append(title, meta);
        const size = document.createElement("span");
        size.className = "cleaner-row-size";
        size.textContent = formatSize(item.size_bytes);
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
        delBtn.textContent = I18n.t("删除所选");
        window.unlockButtonWidth?.(delBtn);
      }
    };

    async function load(preserveSelection = false) {
      resetArm();
      const seq = ++loadSeq;
      summaryEl.textContent = "正在扫描托管下载视频…";
      cleaner.classList.remove("is-empty");
      const keptSelection = preserveSelection ? new Set(selected) : new Set();
      items = [];
      visibleItems = [];
      selected.clear();
      missingBanner.hidden = true;
      listEl.replaceChildren();
      syncSelection();
      try {
        const res = await AppApi.listCleanupCandidates("videos", filterMode, sortBy);
        if (seq !== loadSeq || !mask.isConnected) return;
        if (!res?.ok) throw new Error(res?.error || "扫描失败");
        items = Array.isArray(res.items) ? res.items : [];
        if (preserveSelection && keptSelection.size) {
          const present = new Set(items.map(it => it.id));
          for (const id of keptSelection) if (present.has(id)) selected.add(id);
        }
        recycleBin = res.delete_to_recycle_bin !== false;
        summaryEl.textContent = `托管视频 ${res.all_count || 0} 个（${formatSize(res.total_bytes)}），当前筛选 ${items.length} 个（${formatSize(res.matched_bytes)}）。保留外部原件。`;
        // Only remove the controls when the whole collection is empty. Filters
        // and search must remain available when a narrower query has no matches.
        if (!items.length && !res.all_count && filterMode === "all" && !searchQuery.trim()) {
          const needsFocus = mask.querySelector(".modal-foot").contains(document.activeElement)
            || filtersEl.closest(".cleaner-toolbar").contains(document.activeElement);
          cleaner.classList.add("is-empty");
          if (needsFocus) mask.querySelector(".modal-x").focus({preventScroll:true});
        }
        const miss = Number(res.missing_count) || 0;
        missingBanner.hidden = miss <= 0;
        if (miss > 0) missingText.textContent = `${miss} 条索引缺少原文件，仅清理索引，保留任务与文稿。`;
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
    searchEl.oninput = () => { searchQuery = searchEl.value; resetArm(); renderList(); };
    selAllBtn.onclick = () => {
      visibleItems.forEach(item => selected.add(item.id));
      listEl.querySelectorAll('input[type="checkbox"]').forEach(cb => { cb.checked = true; });
      syncSelection();
    };
    invertBtn.onclick = () => {
      const boxes = listEl.querySelectorAll('input[type="checkbox"]');
      visibleItems.forEach((item, i) => {
        if (selected.has(item.id)) { selected.delete(item.id); if (boxes[i]) boxes[i].checked = false; }
        else { selected.add(item.id); if (boxes[i]) boxes[i].checked = true; }
      });
      syncSelection();
      resetArm();
    };
    selNoneBtn.onclick = () => {
      selected.clear();
      listEl.querySelectorAll('input[type="checkbox"]').forEach(cb => { cb.checked = false; });
      syncSelection();
    };
    cleanMissingBtn.onclick = async () => {
      if (busy) return;
      busy = true; cleanMissingBtn.disabled = true; syncSelection();
      try {
        const res = await AppApi.removeMissingVideos();
        if (!res?.ok) throw new Error(res?.error || "清理失败");
        if (Array.isArray(res.tasks)) AppState.tasks = res.tasks;
        if (AppState.currentView === "videos" && Array.isArray(res.items)) { ++request; applyItems(res.items); }
        toast(res.message || "已清理失效索引", "success");
        if (typeof onChanged === "function") onChanged();
        await load(true);
      } catch (err) {
        toast(err?.message || "清理失败", "error");
      } finally {
        busy = false;
        if (cleanMissingBtn.isConnected) cleanMissingBtn.disabled = false;
        syncSelection();
      }
    };
    delBtn.onclick = async () => {
      if (busy || !selected.size) return;
      const ids = [...selected];
      const needPermanentConfirm = !recycleBin && AppState.settings?.confirm_delete !== false;
      const confirmKey = `${ids.length}:${ids[0]}:${ids[ids.length - 1]}`;
      if (needPermanentConfirm && armedConfirmKey !== confirmKey) {
        armedConfirmKey = confirmKey;
        window.lockButtonWidth?.(delBtn);
        delBtn.textContent = `确认永久删除 ${ids.length} 个`;
        return;
      }
      armedConfirmKey = "";
      window.lockButtonWidth?.(delBtn);
      busy = true; delBtn.textContent = I18n.t("正在清理…"); syncSelection();
      try {
        let removed = 0;
        let skipped = 0;
        let recycled = 0;
        let freed = 0;
        let firstError = "";
        let lastItems = null;
        let lastTasks = null;
        for (let offset = 0; offset < ids.length; offset += 500) {
          const chunk = ids.slice(offset, offset + 500);
          const res = await AppApi.batchDeleteVideos(chunk);
          if (!res?.ok && !(Number(res?.removed) > 0)) {
            if (!firstError) firstError = res?.error || "批量删除未完成";
            skipped += chunk.length;
            continue;
          }
          removed += Number(res.removed) || 0;
          skipped += Number(res.skipped) || 0;
          recycled += Number(res.recycled) || 0;
          freed += Number(res.freed_bytes) || 0;
          if (!firstError && res.errors?.[0]) firstError = res.errors[0];
          if (Array.isArray(res.items)) lastItems = res.items;
          if (Array.isArray(res.tasks)) lastTasks = res.tasks;
        }
        if (removed === 0 && firstError) throw new Error(firstError);
        if (lastTasks) AppState.tasks = lastTasks;
        if (AppState.currentView === "videos") {
          if (lastItems) { ++request; applyItems(lastItems); }
          else await refresh(false);
        }
        const detail = recycled > 0 ? `，其中 ${recycled} 个已移入回收站`
          : freed > 0 ? `，释放约 ${formatSize(freed)}` : "";
        toast(
          skipped > 0
            ? `已清理 ${removed} 个视频${detail}，跳过 ${skipped} 个。${firstError || ""}`
            : `已清理 ${removed} 个视频${detail}`,
          removed > 0 ? "success" : "info"
        );
        selected.clear();
        if (typeof onChanged === "function") onChanged();
        await load(false);
      } catch (err) {
        toast(err?.message || "批量删除失败，请重试", "error");
      } finally {
        busy = false;
        if (delBtn.isConnected) {
          delBtn.textContent = I18n.t("删除所选");
          window.unlockButtonWidth?.(delBtn);
        }
        syncSelection();
      }
    };
    selAllBtn.addEventListener("click", resetArm);
    selNoneBtn.addEventListener("click", resetArm);
    load(false);
  }
  function confirmCleanMissing() {
    if (cleaningMissing) return;
    const missingItems = [...currentItems.values()].filter(item => item.available !== true && item.deletable !== false);
    if (!missingItems.length) { toast("没有可清理的失效视频记录"); return; }
    stopPlayer();
    const mask = openModal(
      "清理全部失效记录",
      `<p class="video-delete-title">将移除 ${missingItems.length} 条文件已缺失的视频记录</p><p class="video-delete-note">仅清理视频库中已失效的本地路径索引，不会删除磁盘上的任何文件，转写任务与文本库全部保留。</p><div class="video-delete-error" role="alert"></div>`,
      '<button class="btn ghost" id="videoCleanCancel" type="button">取消</button><button class="btn danger" id="videoCleanConfirm" type="button">确认清理</button>'
    );
    const cancel = mask.querySelector("#videoCleanCancel"), confirm = mask.querySelector("#videoCleanConfirm"), error = mask.querySelector(".video-delete-error");
    cancel.onclick = closeModal;
    confirm.onclick = async () => {
      if (cleaningMissing) return;
      cleaningMissing = true; confirm.disabled = true; cancel.disabled = true; error.textContent = "";
      try {
        const result = await AppApi.removeMissingVideos();
        if (!result?.ok) throw new Error(result?.error || "清理失败，请重试");
        if (mask.isConnected) closeModal();
        if (Array.isArray(result.tasks)) AppState.tasks = result.tasks;
        if (AppState.currentView === "videos") {
          if (Array.isArray(result.items)) { ++request; applyItems(result.items); }
          else await refresh();
        }
        toast(result.message || "已清理失效视频记录");
      } catch (failure) {
        const message = failure.message || "清理失败，请重试";
        if (mask.isConnected) error.textContent = message;
        else toast(message, "error");
      } finally {
        cleaningMissing = false;
        if (mask.isConnected) { confirm.disabled = false; cancel.disabled = false; }
      }
    };
  }
  function confirmDelete(item) {
    if (item.deletable !== true || deleting.has(item.id)) return;
    stopPlayer();
    const mask = openModal(item.delete_label || "删除视频", '<p class="video-delete-title"></p><p class="video-delete-note"></p><div class="video-delete-error" role="alert"></div>', '<button class="btn" id="videoDeleteCancel" type="button">取消</button><button class="btn danger" id="videoDeleteConfirm" type="button">删除</button>');
    mask.querySelector(".video-delete-title").textContent = item.title || "未命名视频";
    mask.querySelector(".video-delete-note").textContent = item.deletion_note || "该操作将移除 FoilPage 中的视频，无法撤销。请确认后继续。";
    const cancel = mask.querySelector("#videoDeleteCancel"), confirm = mask.querySelector("#videoDeleteConfirm"), error = mask.querySelector(".video-delete-error");
    confirm.textContent = item.delete_label || "删除";
    cancel.onclick = closeModal;
    confirm.onclick = async () => {
      if (deleting.has(item.id)) return;
      deleting.add(item.id); confirm.disabled = true; cancel.disabled = true; error.textContent = "";
      const index = [...document.querySelectorAll(".video-card")].findIndex(
        card => card.dataset.videoId === item.id
          || [...card.querySelectorAll(".video-stack-item")].some(node => node.dataset.videoId === item.id)
      );
      try {
        const result = await AppApi.deleteVideo(item.id);
        if (!result?.ok) throw new Error(result?.error || result?.message || "视频未删除，请重试");
        if (activePlayer?.id === item.id) stopPlayer();
        if (mask.isConnected) closeModal();
        if (Array.isArray(result.tasks)) AppState.tasks = result.tasks;
        else {
          try { const tasks = await AppApi.tasks(); if (Array.isArray(tasks)) AppState.tasks = tasks; } catch (_) { /* The next task snapshot will reconcile the list. */ }
        }
        if (AppState.currentView === "videos") {
          if (Array.isArray(result.items)) { ++request; applyItems(result.items); }
          else await refresh();
          const anchors = [...document.querySelectorAll("#videoGrid .video-cover")];
          (anchors[Math.min(Math.max(index,0),anchors.length-1)] || document.getElementById("refreshVideos"))?.focus({preventScroll:true});
        }
        toast(result.message || "视频已删除");
      } catch (failure) {
        const message = failure.message || "视频未删除，请重试";
        if (mask.isConnected) error.textContent = message;
        else toast(message,"error");
      } finally {
        deleting.delete(item.id);
        if (mask.isConnected) { confirm.disabled = false; cancel.disabled = false; }
      }
    };
  }
  // Delegate to the closest version. A folded original and its repaired copy
  // share a card, but must never share their delete or transcription target.
  function openVideoMenu(event) {
    const keyboard = event.type === "keydown";
    if (keyboard && event.key !== "ContextMenu" && !(event.shiftKey && event.key === "F10")) return;
    const row = event.target.closest(".video-stack-item, .video-card");
    const item = row && currentItems.get(row.dataset.videoId);
    if (!item) return;
    const anchor = event.target.closest("button") || row.querySelector(".video-cover, .video-stack-play");
    event.preventDefault();
    event.stopPropagation();
    showMenu(item, anchor, keyboard ? null : {x: event.clientX, y: event.clientY});
  }
  function showMenu(item, anchor, point) {
    if (!point && contextMenu && menuAnchor === anchor) { closeMenu(true); return; }
    closeMenu();
    menuAnchor = anchor; anchor.classList.add("is-menu-target");
    const menu = document.createElement("div"); contextMenu = menu;
    menu.className = "ctx-menu video-context-menu"; menu.setAttribute("role","menu"); menu.setAttribute("aria-label", "视频操作"); menu.tabIndex = -1;
    const taskIds = Array.isArray(item.task_ids) ? item.task_ids : [];
    const jobIds = taskIds.filter(id => id.startsWith('job:'));
    const linked = new Set(taskIds);
    const tasks = new Map();
    if (linked.size) for (const task of AppState.tasks) {
      if (linked.has(task.task_id)) tasks.set(task.task_id, task);
    }
    const activeJobs = jobIds.filter(id => ['queued', 'running', 'retryable'].includes(tasks.get(id)?.status));
    // Archived documents are absent from the workbench. Keep them searchable,
    // but don't link to jobs known to be queued, failed or missing their text.
    const results = jobIds.filter(id => !tasks.has(id) || hasTranscript(tasks.get(id)));
    const visibleTasks = activeJobs.length ? activeJobs : [...tasks.keys()];
    const coverButton = anchor.closest('.video-stack-item')?.querySelector('.video-stack-play')
      || anchor.closest('.video-card')?.querySelector('.video-cover');
    const sourceUrl = typeof item.source_url === 'string' ? item.source_url.trim() : '';
    const httpSourceUrl = /^https?:\/\//i.test(sourceUrl) ? sourceUrl : '';
    const groups = [];

    const primaryGroup = [];
    if (item.available === true) {
      primaryGroup.push({
        label: "播放视频",
        icon: '<polygon points="6 4 20 12 6 20 6 4"/>',
        run: () => play(item, coverButton || anchor),
      });
      if (!activeJobs.length && item.deletable !== false) {
        const busy = transcribing.has(item.id);
        primaryGroup.push({
          label: busy ? "正在提交…" : jobIds.length ? "重新转写" : "开始转写",
          icon: jobIds.length
            ? '<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/>'
            : '<path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><path d="M12 19v3"/>',
          disabled: busy,
          run: () => submitTranscription(item, jobIds, coverButton),
        });
      }
      if (item.source_path) {
        primaryGroup.push({
          label: "用系统播放器打开",
          icon: '<path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><path d="M15 3h6v6"/><path d="M10 14 21 3"/>',
          run: () => openExternalPlayer(item),
        });
      }
      primaryGroup.push({
        label: item.deinterlacing ? "正在去横纹…" : "去横纹修复（导出副本）",
        icon: '<path d="M4 7h16M4 12h16M4 17h16"/><path d="m16 4 3 3-3 3"/>',
        disabled: Boolean(item.deinterlacing || deinterlacing.has(item.id)),
        run: () => deinterlaceVideo(item),
      });
      const nonCombingIssues = (Array.isArray(item.video_issues) ? item.video_issues : []).filter(k => k !== "combing");
      if (nonCombingIssues.length > 0 && typeof AppApi.repairVideo === "function") {
        primaryGroup.push({
          label: item.deinterlacing ? "正在修复…" : "一键画质修复（导出副本）",
          icon: '<path d="M12 3l1.9 4.2L18 9l-4.1 1.8L12 15l-1.9-4.2L6 9l4.1-1.8L12 3z"/>',
          disabled: Boolean(item.deinterlacing || deinterlacing.has(item.id)),
          run: () => repairVideo(item, {}),
        });
      }
    }
    if (primaryGroup.length) groups.push(primaryGroup);

    const locateGroup = [];
    if (item.available !== true) {
      locateGroup.push({
        label: "重新定位文件…",
        icon: '<circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/>',
        run: () => relinkMissingVideo(item),
      });
    }
    locateGroup.push({
      label: "打开所在位置",
      icon: '<path d="M3 7h7l2 2h9v10H3z"/><path d="M3 7V5h7l2 2"/>',
      disabled: item.available !== true,
      run: () => openLocation(item),
    });
    if (visibleTasks.length) {
      locateGroup.push({
        label: activeJobs.length ? '查看任务' : '在任务中定位',
        icon: '<path d="M9 6h11M9 12h11M9 18h11M3 6h1M3 12h1M3 18h1"/>',
        run: () => MaterialNavigation.go('workbench', {taskIds: visibleTasks}),
      });
    }
    if (results.length) {
      locateGroup.push({
        label: '查看转写结果',
        icon: '<path d="M4 4h16v16H4zM8 8h8M8 12h8M8 16h5"/>',
        run: () => MaterialNavigation.go('library', {taskIds: results}),
      });
    }
    groups.push(locateGroup);

    const copyGroup = [];
    if (httpSourceUrl) {
      copyGroup.push({
        label: "打开原视频网页",
        icon: '<circle cx="12" cy="12" r="9"/><path d="M3.6 9h16.8M3.6 15h16.8"/><path d="M12 3a13 13 0 0 1 0 18M12 3a13 13 0 0 0 0 18"/>',
        run: () => AppApi.openUrl(httpSourceUrl).then(res => { if (res?.ok === false) toast(res.error || "无法打开网页", "error"); }).catch(() => toast("无法打开网页", "error")),
      });
    }
    if (sourceUrl) {
      copyGroup.push({
        label: "复制原视频链接",
        icon: '<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>',
        run: () => copyText(sourceUrl, "已复制原视频链接"),
      });
    }
    if (item.source_path) {
      copyGroup.push({
        label: "复制文件路径",
        icon: '<rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>',
        run: () => copyText(item.source_path, "已复制文件路径"),
      });
    }
    if (copyGroup.length) groups.push(copyGroup);

    groups.push([{
      label: item.delete_label || "删除",
      icon: '<path d="M3 6h18M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7M14 10v7"/>',
      disabled: item.deletable !== true || deleting.has(item.id),
      danger: true,
      run: () => confirmDelete(item),
    }]);

    const list = document.createElement("div");
    list.className = "menu-list";
    groups.forEach((group, groupIndex) => {
      if (groupIndex > 0) {
        const sep = document.createElement("div");
        sep.className = "menu-sep";
        sep.setAttribute("role", "separator");
        list.append(sep);
      }
      group.forEach(action => {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "ctx-item menu-item" + (action.danger ? " danger" : "");
        button.setAttribute("role", "menuitem");
        button.disabled = Boolean(action.disabled);
        button.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'+action.icon+'</svg>';
        const label = document.createElement("span");
        label.textContent = action.label;
        button.append(label);
        button.onclick = () => { closeMenu(true); action.run(); };
        list.append(button);
      });
    });
    menu.append(list);
    if (item.deletable !== true && item.deletion_note) { const note = document.createElement("div"); note.className = "video-menu-note"; note.textContent = item.deletion_note; menu.append(note); }
    document.body.append(menu);
    const pad = 12, gap = 6;
    const r = anchor.getBoundingClientRect(), box = menu.getBoundingClientRect();
    if (point) {
      const x = point.x + box.width + pad > innerWidth ? point.x - box.width : point.x;
      const y = point.y + box.height + pad > innerHeight ? point.y - box.height : point.y;
      menu.style.left = Math.max(pad, Math.min(x, innerWidth - box.width - pad)) + "px";
      menu.style.top = Math.max(pad, Math.min(y, innerHeight - box.height - pad)) + "px";
    } else {
      const preferBelow = r.bottom + gap + box.height <= innerHeight - pad || r.top - gap - box.height < pad;
      const top = preferBelow ? r.bottom + gap : r.top - box.height - gap;
      menu.style.left = Math.max(pad, Math.min(r.right - box.width, innerWidth - box.width - pad)) + "px";
      menu.style.top = Math.max(pad, Math.min(top, innerHeight - box.height - pad)) + "px";
    }
    const buttons = [...menu.querySelectorAll("button:not(:disabled)")];
    menuEvents = new AbortController(); const signal = menuEvents.signal;
    document.addEventListener("pointerdown", event => { if (!menu.contains(event.target)) closeMenu(); }, {capture:true,signal});
    document.addEventListener("keydown", event => {
      if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); closeMenu(true); return; }
      if (event.key === "Tab") { closeMenu(true); return; }
      if (!["ArrowDown","ArrowUp","Home","End"].includes(event.key)) return;
      event.preventDefault();
      const index = buttons.indexOf(document.activeElement);
      const next = event.key === "Home" ? 0 : event.key === "End" ? buttons.length-1 : (index + (event.key === "ArrowDown" ? 1 : -1) + buttons.length) % buttons.length;
      buttons[next]?.focus();
    }, {capture:true,signal});
    window.addEventListener("resize",()=>closeMenu(),{signal});
    const initialScroll = new WeakMap();
    for (let node = anchor; node && node !== document; node = node.parentElement) {
      initialScroll.set(node, `${node.scrollTop}:${node.scrollLeft}`);
    }
    initialScroll.set(document, `${window.scrollY}:${window.scrollX}`);
    document.addEventListener("scroll",event=>{
      if(menu.contains(event.target)) return;
      const target = event.target;
      const current = target === document ? `${window.scrollY}:${window.scrollX}` : `${target?.scrollTop}:${target?.scrollLeft}`;
      if (initialScroll.has(target) && initialScroll.get(target) === current) return;
      closeMenu();
    },{capture:true,signal});
    (buttons[0] || menu).focus({preventScroll:true});
  }
  async function play(item, button) {
    if (button.disabled || item.available !== true || deleting.has(item.id)) return;
    closeMenu(); stopPlayer();
    const serial = ++playRequest;
    button.disabled = true;
    setStatus("正在打开视频…");
    try {
      const result = await AppApi.videoPreview(item.id);
      if (serial !== playRequest || AppState.currentView !== "videos" || currentItems.get(item.id)?.available !== true) return;
      const url = result?.ok && mediaUrl(result.preview_url);
      if (!url || url.startsWith("data:")) { setStatus(result?.error || "视频暂时无法打开",true); return; }
      const compatUrl = result?.compat_url ? mediaUrl(result.compat_url) : "";
      const decombBaseUrl = result?.decomb_url ? mediaUrl(result.decomb_url) : "";
      const repairBaseUrl = result?.repair_url ? mediaUrl(result.repair_url) : "";
      const needsCompat = result?.needs_compat === true && Boolean(compatUrl);
      const mask = openModal(
        result.title || item.title || "视频",
        '<div class="video-stage"><video class="video-player" controls playsinline preload="metadata"></video><div class="video-player-state" role="status"></div></div>'
      );
      mask.classList.add("is-video-player");
      const dialog = mask.querySelector(".modal");
      dialog.classList.add("is-video-player");
      const modalHead = dialog.querySelector(".modal-head");
      const closeBtn = modalHead?.querySelector(".modal-x");
      const stage = mask.querySelector(".video-stage");
      const video = mask.querySelector("video"), status = mask.querySelector(".video-player-state");
      const playerEvents = new AbortController();
      const { signal } = playerEvents;
      let watchdogTimer = null, idleTimer = null;

      const buildHealthFromSources = (rawReport, itemData) => {
        if (rawReport && typeof rawReport === "object") {
          return {
            checked: true,
            detected: Boolean(rawReport.detected),
            kind: rawReport.kind || "none",
            period_px: Number(rawReport.period_px) || 0,
            hdr: rawReport.hdr && typeof rawReport.hdr === "object"
              ? { detected: Boolean(rawReport.hdr.detected), transfer: rawReport.hdr.transfer || "" }
              : { detected: false, transfer: "" },
            black_bars: rawReport.black_bars && typeof rawReport.black_bars === "object"
              ? { detected: Boolean(rawReport.black_bars.detected), crop: rawReport.black_bars.crop || "", bar_ratio: Number(rawReport.black_bars.bar_ratio) || 0 }
              : { detected: false, crop: "", bar_ratio: 0 },
            audio: rawReport.audio && typeof rawReport.audio === "object"
              ? {
                  one_sided: Boolean(rawReport.audio.one_sided),
                  active_channel: rawReport.audio.active_channel || "",
                  low_volume: Boolean(rawReport.audio.low_volume),
                  lufs: rawReport.audio.lufs ?? null,
                }
              : { one_sided: false, active_channel: "", low_volume: false, lufs: null },
          };
        }
        const vh = itemData?.video_health && typeof itemData.video_health === "object" ? itemData.video_health : null;
        if (vh && vh.checked) {
          return {
            checked: true,
            detected: Boolean(vh.combing || itemData.combing_detected),
            kind: vh.combing_kind || itemData.combing_kind || (itemData.combing_detected ? "interlaced" : "none"),
            period_px: Number(vh.combing_period_px || itemData.combing_period_px) || 0,
            hdr: { detected: Boolean(vh.hdr), transfer: vh.hdr_transfer || "" },
            black_bars: { detected: Boolean(vh.black_bars), crop: vh.crop_rect || "", bar_ratio: 0 },
            audio: {
              one_sided: Boolean(vh.audio_one_sided),
              active_channel: vh.audio_channel || "",
              low_volume: Boolean(vh.audio_low_volume),
              lufs: vh.lufs ?? null,
            },
          };
        }
        if (itemData?.combing_detected) {
          return {
            checked: true,
            detected: true,
            kind: itemData.combing_kind || "interlaced",
            period_px: Number(itemData.combing_period_px) || 0,
            hdr: { detected: false, transfer: "" },
            black_bars: { detected: false, crop: "", bar_ratio: 0 },
            audio: { one_sided: false, active_channel: "", low_volume: false, lufs: null },
          };
        }
        return null;
      };

      let combingInfo = buildHealthFromSources(result?.health || result?.combing, item);
      let userToggledRepair = false;
      const repairState = {
        decomb: Boolean(decombBaseUrl && combingInfo?.detected === true),
        hdr_to_sdr: Boolean(repairBaseUrl && combingInfo?.hdr?.detected === true),
        crop_bars: false,
        audio_mono_fix: Boolean(repairBaseUrl && combingInfo?.audio?.one_sided === true),
        audio_loudnorm: Boolean(repairBaseUrl && combingInfo?.audio?.low_volume === true),
        rotate: 0,
        flip_h: false,
        aspect: "",
      };
      const hasBackendRepair = () => Boolean(
        repairState.decomb || repairState.hdr_to_sdr || repairState.crop_bars
        || repairState.audio_mono_fix || repairState.audio_loudnorm
      );
      const hasAnyActiveRepair = () => Boolean(
        hasBackendRepair() || repairState.rotate !== 0 || repairState.flip_h || Boolean(repairState.aspect)
      );
      const isDecombOnly = () => Boolean(
        repairState.decomb
        && !repairState.hdr_to_sdr && !repairState.crop_bars
        && !repairState.audio_mono_fix && !repairState.audio_loudnorm
        && repairState.rotate === 0 && !repairState.flip_h && !repairState.aspect
      );
      const hasDetectedIssue = () => Boolean(
        combingInfo?.detected || combingInfo?.hdr?.detected || combingInfo?.black_bars?.detected
        || combingInfo?.audio?.one_sided || combingInfo?.audio?.low_volume
      );
      let usingDecomb = hasBackendRepair();
      let usingCompat = !usingDecomb && needsCompat;
      let compatAttempted = needsCompat;
      let pendingSeekTime = null;
      let pendingAutoPlay = false;

      const buildDecombUrl = () => {
        if (!decombBaseUrl) return "";
        try {
          const parsed = new URL(decombBaseUrl);
          if (combingInfo?.detected && combingInfo.kind === "rescaled_combing" && Number(combingInfo.period_px) > 0) {
            parsed.searchParams.set("mode", "rescaled");
            parsed.searchParams.set("period", String(Number(combingInfo.period_px).toFixed(2)));
          } else {
            parsed.searchParams.set("mode", "auto");
          }
          return parsed.href;
        } catch (_) {
          return decombBaseUrl;
        }
      };

      const buildStreamRepairUrl = () => {
        const onlyDecombStream = repairState.decomb
          && !repairState.hdr_to_sdr && !repairState.crop_bars
          && !repairState.audio_mono_fix && !repairState.audio_loudnorm;
        if (onlyDecombStream) return buildDecombUrl();
        const base = repairBaseUrl || decombBaseUrl;
        if (!base) return "";
        try {
          const parsed = new URL(base);
          parsed.searchParams.delete("decomb");
          parsed.searchParams.set("repair", "1");
          if (repairState.decomb) {
            parsed.searchParams.set("decomb", "1");
            if (combingInfo?.detected && combingInfo.kind === "rescaled_combing" && Number(combingInfo.period_px) > 0) {
              parsed.searchParams.set("mode", "rescaled");
              parsed.searchParams.set("period", String(Number(combingInfo.period_px).toFixed(2)));
            } else {
              parsed.searchParams.set("mode", "auto");
            }
          }
          if (repairState.hdr_to_sdr) {
            parsed.searchParams.set("hdr", "1");
            parsed.searchParams.set("hdr_trc", combingInfo?.hdr?.transfer || "smpte2084");
          }
          if (repairState.crop_bars && combingInfo?.black_bars?.crop) {
            parsed.searchParams.set("crop", combingInfo.black_bars.crop);
          }
          if (repairState.audio_mono_fix) {
            parsed.searchParams.set("audio_mono", "1");
            parsed.searchParams.set("audio_ch", combingInfo?.audio?.active_channel || "left");
          }
          if (repairState.audio_loudnorm) {
            parsed.searchParams.set("audio_loud", "1");
          }
          return parsed.href;
        } catch (_) {
          return base;
        }
      };

      const buildExportPayload = () => ({
        decomb: Boolean(repairState.decomb),
        decomb_mode: (combingInfo?.detected && combingInfo.kind === "rescaled_combing") ? "rescaled" : "auto",
        decomb_period_px: Number(combingInfo?.period_px) || 0,
        hdr_to_sdr: Boolean(repairState.hdr_to_sdr),
        hdr_transfer: combingInfo?.hdr?.transfer || "smpte2084",
        crop_bars: Boolean(repairState.crop_bars && combingInfo?.black_bars?.crop),
        crop_rect: combingInfo?.black_bars?.crop || "",
        audio_mono_fix: Boolean(repairState.audio_mono_fix),
        audio_channel: combingInfo?.audio?.active_channel || "left",
        audio_loudnorm: Boolean(repairState.audio_loudnorm),
        rotate: repairState.rotate,
        flip_h: Boolean(repairState.flip_h),
        aspect: repairState.aspect || "",
      });

      let liveItem = item;
      let exportPending = Boolean(item.deinterlacing || deinterlacing.has(item.id));
      let decombBtn = null, repairBtn = null, exportBtn = null;
      let repairPopover = null, popExportBtn = null, popResetBtn = null;
      let popControls = {};

      const triggerExportCopy = async () => {
        if (exportPending || deinterlacing.has(liveItem.id)) return;
        exportPending = true;
        if (exportBtn) window.lockButtonWidth?.(exportBtn);
        if (popExportBtn) window.lockButtonWidth?.(popExportBtn);
        syncDecombControls();
        let started = false;
        if (isDecombOnly() || (!hasAnyActiveRepair() && combingInfo?.detected)) {
          started = await deinterlaceVideo(liveItem);
        } else if (hasAnyActiveRepair()) {
          started = await repairVideo(liveItem, buildExportPayload());
        } else {
          started = await repairVideo(liveItem, {});
        }
        if (!video.isConnected) return;
        if (!started) {
          exportPending = false;
          if (exportBtn) window.unlockButtonWidth?.(exportBtn);
          if (popExportBtn) window.unlockButtonWidth?.(popExportBtn);
          syncDecombControls();
        }
      };

      const closeRepairPopover = (restoreFocus = false) => {
        if (!repairPopover || repairPopover.hidden) return;
        repairPopover.hidden = true;
        dialog.classList.remove("has-repair-popover");
        repairBtn?.setAttribute("aria-expanded", "false");
        if (restoreFocus && repairBtn?.isConnected) repairBtn.focus({ preventScroll: true });
      };

      const positionRepairPopover = () => {
        if (!repairPopover || repairPopover.hidden || !repairBtn?.isConnected) return;
        const margin = 12;
        const rect = repairBtn.getBoundingClientRect();
        const popW = repairPopover.offsetWidth || 288;
        const left = Math.max(margin, Math.min(rect.right - popW, window.innerWidth - popW - margin));
        repairPopover.style.maxHeight = "";
        const naturalH = repairPopover.scrollHeight || repairPopover.offsetHeight || 380;
        const popH = Math.min(naturalH, Math.max(180, window.innerHeight - margin * 2));
        const belowTop = rect.bottom + 8;
        const spaceBelow = window.innerHeight - belowTop - margin;
        const spaceAbove = rect.top - 8 - margin;
        let top;
        if (spaceBelow >= popH) {
          top = belowTop;
        } else if (spaceAbove >= popH) {
          top = Math.max(margin, rect.top - popH - 8);
        } else {
          top = Math.max(margin, window.innerHeight - popH - margin);
        }
        const availH = Math.max(180, window.innerHeight - top - margin);
        repairPopover.style.left = Math.round(left) + "px";
        repairPopover.style.top = Math.round(top) + "px";
        repairPopover.style.maxHeight = Math.round(availH) + "px";
      };

      const openRepairPopover = () => {
        if (!repairPopover) return;
        repairPopover.hidden = false;
        dialog.classList.add("has-repair-popover");
        repairBtn?.setAttribute("aria-expanded", "true");
        syncDecombControls();
        positionRepairPopover();
        const firstFocus = repairPopover.querySelector('input:not(:disabled), button:not(:disabled)');
        firstFocus?.focus({ preventScroll: true });
      };

      if (modalHead && decombBaseUrl) {
        const headActions = document.createElement("div");
        headActions.className = "video-player-actions";

        decombBtn = document.createElement("button");
        decombBtn.id = "videoDecombToggle";
        decombBtn.type = "button";
        decombBtn.className = "video-head-btn";
        decombBtn.setAttribute("aria-pressed", String(repairState.decomb));
        decombBtn.setAttribute("aria-label", "切换去横纹播放");
        decombBtn.innerHTML = '<span class="video-head-dot" aria-hidden="true"></span><span>去横纹</span>';

        repairBtn = document.createElement("button");
        repairBtn.id = "videoRepairToggle";
        repairBtn.type = "button";
        repairBtn.className = "video-head-btn";
        repairBtn.setAttribute("aria-expanded", "false");
        repairBtn.setAttribute("aria-haspopup", "dialog");
        repairBtn.setAttribute("aria-label", "打开画面修复面板");
        repairBtn.innerHTML = '<span class="video-head-dot" aria-hidden="true"></span><span>画面修复</span>';
        repairBtn.onclick = (e) => {
          e.stopPropagation();
          if (repairPopover && !repairPopover.hidden) closeRepairPopover(true);
          else openRepairPopover();
        };

        exportBtn = document.createElement("button");
        exportBtn.id = "videoDecombExport";
        exportBtn.type = "button";
        exportBtn.className = "video-head-btn";
        exportBtn.textContent = "导出副本";
        exportBtn.title = "导出修复后的 MP4 副本（保留原视频）";
        exportBtn.hidden = !(hasAnyActiveRepair() || hasDetectedIssue());
        exportBtn.onclick = triggerExportCopy;

        headActions.append(decombBtn, repairBtn, exportBtn);
        if (closeBtn) modalHead.insertBefore(headActions, closeBtn);
        else modalHead.append(headActions);

        // Build floating glass repair popover inside modal-mask so small videos never clip it.
        repairPopover = document.createElement("div");
        repairPopover.id = "videoRepairPopover";
        repairPopover.className = "video-repair-popover";
        repairPopover.setAttribute("role", "dialog");
        repairPopover.setAttribute("aria-label", "画面修复");
        repairPopover.hidden = true;
        repairPopover.innerHTML = `
          <div class="video-repair-section">
            <div class="video-repair-heading">画质与声音</div>
            <label class="video-repair-row">
              <span class="video-repair-name"><span>去横纹</span><em class="video-repair-tag" data-tag="combing" hidden>已检出</em></span>
              <input id="vrDecomb" type="checkbox">
            </label>
            <label class="video-repair-row">
              <span class="video-repair-name"><span>HDR 转 SDR</span><em class="video-repair-tag" data-tag="hdr" hidden>已检出</em></span>
              <input id="vrHdr" type="checkbox">
            </label>
            <label class="video-repair-row">
              <span class="video-repair-name"><span>裁去黑边</span><em class="video-repair-tag" data-tag="black_bars" hidden>已检出</em></span>
              <input id="vrCrop" type="checkbox">
            </label>
            <label class="video-repair-row">
              <span class="video-repair-name"><span>单边声道修复</span><em class="video-repair-tag" data-tag="audio_one_sided" hidden>已检出</em></span>
              <input id="vrAudioMono" type="checkbox">
            </label>
            <label class="video-repair-row">
              <span class="video-repair-name"><span>音量增强</span><em class="video-repair-tag" data-tag="audio_low_volume" hidden>已检出</em></span>
              <input id="vrAudioLoud" type="checkbox">
            </label>
          </div>
          <div class="video-repair-section">
            <div class="video-repair-heading">画面几何</div>
            <div class="video-repair-geo">
              <button id="vrRotate" class="video-repair-chip" type="button">旋转 90°</button>
              <button id="vrFlipH" class="video-repair-chip" type="button" aria-pressed="false">左右镜像</button>
            </div>
            <div class="video-repair-seg" role="group" aria-label="画面比例">
              <button type="button" class="video-repair-seg-btn is-active" data-aspect="">原始比例</button>
              <button type="button" class="video-repair-seg-btn" data-aspect="4:3">4:3</button>
              <button type="button" class="video-repair-seg-btn" data-aspect="16:9">16:9</button>
            </div>
          </div>
          <div class="video-repair-foot">
            <button id="vrReset" class="video-repair-chip" type="button">重置</button>
            <button id="vrExport" class="video-repair-primary" type="button">导出修复副本</button>
          </div>
        `;
        // Keep repairPopover inside dialog so modal focus trap reaches every control;
        // position: fixed still renders cleanly above small videos without clipping.
        dialog.append(repairPopover);
        popControls = {
          decomb: repairPopover.querySelector("#vrDecomb"),
          hdr: repairPopover.querySelector("#vrHdr"),
          crop: repairPopover.querySelector("#vrCrop"),
          audioMono: repairPopover.querySelector("#vrAudioMono"),
          audioLoud: repairPopover.querySelector("#vrAudioLoud"),
          rotate: repairPopover.querySelector("#vrRotate"),
          flipH: repairPopover.querySelector("#vrFlipH"),
          aspects: [...repairPopover.querySelectorAll(".video-repair-seg-btn")],
          tags: {
            combing: repairPopover.querySelector('[data-tag="combing"]'),
            hdr: repairPopover.querySelector('[data-tag="hdr"]'),
            black_bars: repairPopover.querySelector('[data-tag="black_bars"]'),
            audio_one_sided: repairPopover.querySelector('[data-tag="audio_one_sided"]'),
            audio_low_volume: repairPopover.querySelector('[data-tag="audio_low_volume"]'),
          },
        };
        popResetBtn = repairPopover.querySelector("#vrReset");
        popExportBtn = repairPopover.querySelector("#vrExport");
        popExportBtn.onclick = triggerExportCopy;
      }

      const syncDecombControls = () => {
        const busyExport = Boolean(exportPending || liveItem.deinterlacing || deinterlacing.has(liveItem.id));
        const activeCount = [
          repairState.decomb, repairState.hdr_to_sdr, repairState.crop_bars,
          repairState.audio_mono_fix, repairState.audio_loudnorm,
          repairState.rotate !== 0, repairState.flip_h, Boolean(repairState.aspect),
        ].filter(Boolean).length;
        const nonDecombActive = activeCount > (repairState.decomb ? 1 : 0);
        if (decombBtn) {
          decombBtn.classList.toggle("is-active", repairState.decomb);
          decombBtn.setAttribute("aria-pressed", String(repairState.decomb));
          decombBtn.title = repairState.decomb
            ? (combingInfo?.kind === "rescaled_combing"
              ? "已开启强力去横纹预览（点击切回原画面）"
              : "已开启去横纹预览（点击切回原画面）")
            : "开启去横纹实时预览（不改动原视频）";
        }
        if (repairBtn) {
          const hasNonCombingIssue = Boolean(
            combingInfo?.hdr?.detected || combingInfo?.black_bars?.detected
            || combingInfo?.audio?.one_sided || combingInfo?.audio?.low_volume
          );
          repairBtn.classList.toggle("is-active", nonDecombActive || Boolean(repairPopover && !repairPopover.hidden));
          repairBtn.classList.toggle("has-alert", !nonDecombActive && hasNonCombingIssue);
        }
        if (exportBtn) {
          exportBtn.hidden = !(hasAnyActiveRepair() || hasDetectedIssue() || busyExport);
          exportBtn.disabled = busyExport;
          const label = busyExport ? "导出中…" : "导出副本";
          exportBtn.textContent = window.I18n?.t ? I18n.t(label) : label;
        }
        if (repairPopover) {
          if (popControls.decomb) popControls.decomb.checked = repairState.decomb;
          if (popControls.hdr) popControls.hdr.checked = repairState.hdr_to_sdr;
          if (popControls.crop) popControls.crop.checked = repairState.crop_bars;
          if (popControls.audioMono) popControls.audioMono.checked = repairState.audio_mono_fix;
          if (popControls.audioLoud) popControls.audioLoud.checked = repairState.audio_loudnorm;
          if (popControls.rotate) {
            const rotTxt = repairState.rotate ? `旋转 ${repairState.rotate}°` : "旋转 90°";
            popControls.rotate.textContent = window.I18n?.t ? I18n.t(rotTxt) : rotTxt;
            popControls.rotate.classList.toggle("is-active", repairState.rotate !== 0);
          }
          if (popControls.flipH) {
            popControls.flipH.classList.toggle("is-active", repairState.flip_h);
            popControls.flipH.setAttribute("aria-pressed", String(repairState.flip_h));
          }
          if (Array.isArray(popControls.aspects)) {
            popControls.aspects.forEach(btn => {
              btn.classList.toggle("is-active", (btn.dataset.aspect || "") === (repairState.aspect || ""));
            });
          }
          if (popControls.tags) {
            if (popControls.tags.combing) popControls.tags.combing.hidden = !combingInfo?.detected;
            if (popControls.tags.hdr) popControls.tags.hdr.hidden = !combingInfo?.hdr?.detected;
            if (popControls.tags.black_bars) popControls.tags.black_bars.hidden = !combingInfo?.black_bars?.detected;
            if (popControls.tags.audio_one_sided) popControls.tags.audio_one_sided.hidden = !combingInfo?.audio?.one_sided;
            if (popControls.tags.audio_low_volume) popControls.tags.audio_low_volume.hidden = !combingInfo?.audio?.low_volume;
          }
          if (popResetBtn) popResetBtn.disabled = !hasAnyActiveRepair();
          if (popExportBtn) {
            popExportBtn.disabled = busyExport || (!hasAnyActiveRepair() && !hasDetectedIssue());
            const pLabel = busyExport ? "导出中…" : "导出修复副本";
            popExportBtn.textContent = window.I18n?.t ? I18n.t(pLabel) : pLabel;
          }
        }
      };
      syncDecombControls();

      const cleanup = () => {
        clearTimeout(watchdogTimer); watchdogTimer = null;
        clearTimeout(idleTimer); idleTimer = null;
        if (repairPopover) { repairPopover.remove(); repairPopover = null; }
        playerEvents.abort();
        if (activePlayer?.node === video) activePlayer = null;
      };
      mask._onClose = cleanup;
      activePlayer = {
        id: item.id,
        node: video,
        onItemUpdate(updated) {
          if (!updated || !video.isConnected || serial !== playRequest) return;
          liveItem = updated;
          if (updated.deinterlacing === true) {
            exportPending = true;
          } else if (exportPending && !deinterlacing.has(item.id)) {
            exportPending = false;
            if (exportBtn) window.unlockButtonWidth?.(exportBtn);
            if (popExportBtn) window.unlockButtonWidth?.(popExportBtn);
          }
          const updatedHealth = buildHealthFromSources(null, updated);
          if (updatedHealth && (!combingInfo || !combingInfo.checked)) {
            combingInfo = updatedHealth;
          }
          syncDecombControls();
        },
      };

      const setPlayerState = (message, { alert = false, showExternal = false, action = null } = {}) => {
        if (!status.isConnected) return;
        status.replaceChildren();
        status.classList.toggle("is-alert", Boolean(alert));
        status.setAttribute("role", alert ? "alert" : "status");
        if (!message) {
          dialog.classList.remove("has-player-state");
          return;
        }
        dialog.classList.add("has-player-state");
        const copy = document.createElement("span");
        copy.className = "video-player-state-text";
        copy.textContent = message;
        status.append(copy);
        if (action?.label && typeof action.run === "function") {
          const actBtn = document.createElement("button");
          actBtn.type = "button";
          actBtn.className = "btn small video-external-btn";
          actBtn.textContent = action.label;
          actBtn.onclick = action.run;
          status.append(actBtn);
        }
        if (showExternal && item.source_path) {
          const extBtn = document.createElement("button");
          extBtn.type = "button";
          extBtn.className = "btn small video-external-btn";
          extBtn.textContent = "用系统播放器打开";
          extBtn.onclick = () => openExternalPlayer(item);
          status.append(extBtn);
        }
      };

      const viewportBounds = () => ({
        maxW: Math.max(160, Math.floor(window.innerWidth - 44)),
        maxH: Math.max(120, Math.floor(window.innerHeight - 44)),
      });

      const fitStagePlaceholder = (vw, vh) => {
        if (!vw || !vh || !stage.isConnected) return;
        const { maxW, maxH } = viewportBounds();
        const scale = Math.min(1, maxW / vw, maxH / vh);
        stage.style.width = Math.max(240, Math.round(vw * scale)) + "px";
        stage.style.height = Math.max(136, Math.round(vh * scale)) + "px";
      };

      // 无边框自适应比例：按实际画面比例贴合当前视口，支持即时旋转/镜像/比例预览。
      const fitPlayer = () => {
        const vw = video.videoWidth, vh = video.videoHeight;
        if (!vw || !vh || !video.isConnected) return;
        dialog.classList.add("has-video-frame");
        let dispW = vw, dispH = vh;
        if (repairState.aspect === "4:3") {
          dispW = Math.round(vh * 4 / 3);
          video.style.objectFit = "fill";
        } else if (repairState.aspect === "16:9") {
          dispW = Math.round(vh * 16 / 9);
          video.style.objectFit = "fill";
        } else {
          video.style.objectFit = "";
        }
        const swapped = repairState.rotate === 90 || repairState.rotate === 270;
        const boxW = swapped ? dispH : dispW;
        const boxH = swapped ? dispW : dispH;
        const { maxW, maxH } = viewportBounds();
        const scale = Math.min(1, maxW / boxW, maxH / boxH);
        const width = Math.max(1, Math.round(dispW * scale));
        const height = Math.max(1, Math.round(dispH * scale));
        if (swapped) {
          stage.style.width = Math.max(1, Math.round(boxW * scale)) + "px";
          stage.style.height = Math.max(1, Math.round(boxH * scale)) + "px";
        } else {
          stage.style.width = "";
          stage.style.height = "";
        }
        video.style.width = width + "px";
        video.style.height = height + "px";
        const transforms = [];
        // CSS applies right-to-left: rotate first, then horizontal flip in final display coords (matches FFmpeg).
        if (repairState.flip_h) transforms.push("scaleX(-1)");
        if (repairState.rotate) transforms.push(`rotate(${repairState.rotate}deg)`);
        video.style.transform = transforms.join(" ");
        positionRepairPopover();
      };

      const revealChrome = () => {
        clearTimeout(idleTimer);
        dialog.classList.remove("is-ui-idle");
        if (!video.paused && !video.ended) {
          idleTimer = setTimeout(() => {
            if (dialog.isConnected && !video.paused && !video.ended) {
              dialog.classList.add("is-ui-idle");
            }
          }, 1600);
        }
      };

      const syncPlayChrome = () => {
        const playing = !video.paused && !video.ended;
        dialog.classList.toggle("is-playing", playing);
        clearTimeout(idleTimer);
        // 开播即进入纯净无边框画面，避免遮挡竖屏视频顶部字幕；移动指针、暂停或键盘聚焦关闭按钮时再浮现顶栏。
        dialog.classList.toggle("is-ui-idle", playing);
      };

      const reloadBackendRepairStream = (reasonLabel = "") => {
        if (!video.isConnected || serial !== playRequest) return;
        const needBackend = hasBackendRepair();
        pendingSeekTime = Number.isFinite(video.currentTime) && video.currentTime > 0 ? video.currentTime : null;
        pendingAutoPlay = !video.paused && !video.ended;
        usingDecomb = needBackend;
        clearTimeout(watchdogTimer);
        syncDecombControls();
        video.pause();
        video.removeAttribute("poster");
        if (needBackend) {
          usingCompat = false;
          setPlayerState(reasonLabel || (isDecombOnly() ? "正在生成去横纹预览，请稍候…" : "正在生成修复预览，请稍候…"));
          video.src = buildStreamRepairUrl();
        } else {
          usingCompat = needsCompat;
          setPlayerState(needsCompat ? "正在切回兼容原画面…" : "");
          video.src = needsCompat ? compatUrl : url;
        }
        video.load();
        if (pendingAutoPlay && pendingSeekTime === null) {
          pendingAutoPlay = false;
          video.play().catch(() => {
            if (video.isConnected && !video.error) setPlayerState("点击播放开始观看");
          });
        }
      };

      const applyDecomb = (enable) => {
        if (!decombBaseUrl || !video.isConnected || serial !== playRequest) return;
        const next = Boolean(enable);
        if (next === repairState.decomb) return;
        userToggledRepair = true;
        repairState.decomb = next;
        reloadBackendRepairStream(next ? "正在生成去横纹预览，请稍候…" : "");
      };

      const ensureCropRectAndEnable = async () => {
        if (combingInfo?.black_bars?.crop) {
          repairState.crop_bars = true;
          reloadBackendRepairStream("正在裁剪黑边预览，请稍候…");
          return;
        }
        if (typeof AppApi.detectVideoCombing !== "function") {
          toast("当前视频未检测到明显黑边");
          syncDecombControls();
          return;
        }
        setPlayerState("正在检测画面黑边…");
        try {
          const probe = await AppApi.detectVideoCombing(item.id, false);
          if (!video.isConnected || serial !== playRequest) return;
          if (probe?.ok) {
            combingInfo = buildHealthFromSources(probe, liveItem);
          }
          if (combingInfo?.black_bars?.crop) {
            repairState.crop_bars = true;
            reloadBackendRepairStream("正在裁剪黑边预览，请稍候…");
          } else {
            setPlayerState("");
            toast("当前视频未检测到明显黑边");
            syncDecombControls();
          }
        } catch (_) {
          setPlayerState("");
          syncDecombControls();
        }
      };

      if (decombBtn) {
        decombBtn.onclick = () => applyDecomb(!repairState.decomb);
      }
      if (repairPopover) {
        popControls.decomb.onchange = () => applyDecomb(popControls.decomb.checked);
        popControls.hdr.onchange = () => {
          userToggledRepair = true;
          repairState.hdr_to_sdr = Boolean(popControls.hdr.checked);
          reloadBackendRepairStream(repairState.hdr_to_sdr ? "正在生成 HDR 转 SDR 预览，请稍候…" : "");
        };
        popControls.crop.onchange = () => {
          userToggledRepair = true;
          if (popControls.crop.checked) {
            ensureCropRectAndEnable();
          } else {
            repairState.crop_bars = false;
            reloadBackendRepairStream("");
          }
        };
        popControls.audioMono.onchange = () => {
          userToggledRepair = true;
          repairState.audio_mono_fix = Boolean(popControls.audioMono.checked);
          reloadBackendRepairStream(repairState.audio_mono_fix ? "正在生成双声道修复预览…" : "");
        };
        popControls.audioLoud.onchange = () => {
          userToggledRepair = true;
          repairState.audio_loudnorm = Boolean(popControls.audioLoud.checked);
          reloadBackendRepairStream(repairState.audio_loudnorm ? "正在生成音量增强预览…" : "");
        };
        popControls.rotate.onclick = () => {
          userToggledRepair = true;
          repairState.rotate = (repairState.rotate + 90) % 360;
          syncDecombControls();
          fitPlayer();
        };
        popControls.flipH.onclick = () => {
          userToggledRepair = true;
          repairState.flip_h = !repairState.flip_h;
          syncDecombControls();
          fitPlayer();
        };
        popControls.aspects.forEach(btn => {
          btn.onclick = () => {
            userToggledRepair = true;
            repairState.aspect = btn.dataset.aspect || "";
            syncDecombControls();
            fitPlayer();
          };
        });
        popResetBtn.onclick = () => {
          const hadBackend = hasBackendRepair();
          userToggledRepair = true;
          repairState.decomb = false;
          repairState.hdr_to_sdr = false;
          repairState.crop_bars = false;
          repairState.audio_mono_fix = false;
          repairState.audio_loudnorm = false;
          repairState.rotate = 0;
          repairState.flip_h = false;
          repairState.aspect = "";
          syncDecombControls();
          fitPlayer();
          if (hadBackend) reloadBackendRepairStream("");
        };
        mask.addEventListener("pointerdown", (ev) => {
          if (repairPopover && !repairPopover.hidden && !repairPopover.contains(ev.target) && !repairBtn?.contains(ev.target)) {
            closeRepairPopover();
          }
        }, { signal });
      }

      const switchToCompat = () => {
        if (usingDecomb) {
          const resumeTime = pendingSeekTime !== null
            ? pendingSeekTime
            : (Number.isFinite(video.currentTime) && video.currentTime > 0 ? video.currentTime : null);
          const resumePlay = pendingAutoPlay || (!video.paused && !video.ended);
          pendingSeekTime = resumeTime;
          pendingAutoPlay = resumePlay;
          repairState.decomb = false;
          repairState.hdr_to_sdr = false;
          repairState.crop_bars = false;
          repairState.audio_mono_fix = false;
          repairState.audio_loudnorm = false;
          usingDecomb = false;
          usingCompat = needsCompat;
          syncDecombControls();
          setPlayerState("修复预览暂时不可用，已切回原画面");
          video.pause();
          video.src = needsCompat ? compatUrl : url;
          video.load();
          if (resumePlay && resumeTime === null) {
            pendingAutoPlay = false;
            video.play().catch(() => {});
          }
          return true;
        }
        if (compatAttempted || !compatUrl || !video.isConnected || serial !== playRequest) return false;
        compatAttempted = true;
        usingCompat = true;
        clearTimeout(watchdogTimer);
        setPlayerState("当前视频编码不兼容，正在准备兼容画面…");
        video.pause();
        video.removeAttribute("poster");
        video.src = compatUrl;
        video.load();
        video.play().catch(() => {
          if (video.isConnected && !video.error) setPlayerState("点击播放开始观看");
        });
        return true;
      };

      const checkBlackOrFrozen = () => {
        if (!video.isConnected || serial !== playRequest) return;
        const missingFrame = video.readyState >= 1 && (video.videoWidth === 0 || video.videoHeight === 0);
        const frozenFrame = (
          !video.paused && !video.ended && video.currentTime > 0.6 && video.readyState >= 2 &&
          typeof video.getVideoPlaybackQuality === "function" &&
          video.getVideoPlaybackQuality().totalVideoFrames === 0
        );
        if (!missingFrame && !frozenFrame) return;
        if (switchToCompat()) return;
        if (usingCompat && missingFrame) {
          const msg = item.source_path
            ? "未检测到可显示的视频画面，可尝试用系统播放器打开"
            : "未检测到可显示的视频画面";
          setPlayerState(msg, { alert: true, showExternal: true });
        }
      };

      // 优先用后端探测尺寸（或卡片封面比例）在转码/首帧前稳住舞台比例，消除跳动。
      const hintW = Number(result.width) || 0, hintH = Number(result.height) || 0;
      if (hintW > 0 && hintH > 0) {
        fitStagePlaceholder(hintW, hintH);
      } else if (needsCompat) {
        const coverImg = button.querySelector("img");
        if (coverImg?.naturalWidth && coverImg?.naturalHeight) {
          const factor = Math.max(1, 720 / Math.max(coverImg.naturalWidth, coverImg.naturalHeight));
          fitStagePlaceholder(Math.round(coverImg.naturalWidth * factor), Math.round(coverImg.naturalHeight * factor));
        }
      }

      video.addEventListener("loadedmetadata", () => {
        if (pendingSeekTime !== null && Number.isFinite(video.duration) && video.duration > 0) {
          const targetTime = Math.min(pendingSeekTime, Math.max(0, video.duration - 0.1));
          pendingSeekTime = null;
          try { video.currentTime = targetTime; } catch (_) {}
        } else {
          pendingSeekTime = null;
        }
        if (video.videoWidth > 0 && video.videoHeight > 0) {
          fitPlayer();
        } else {
          checkBlackOrFrozen();
        }
      }, { signal });
      video.addEventListener("loadeddata", () => {
        if (video.videoWidth > 0 && video.videoHeight > 0) {
          fitPlayer();
          if (usingCompat || usingDecomb) setPlayerState("");
          if (pendingAutoPlay) {
            pendingAutoPlay = false;
            video.play().catch(() => {});
          }
        } else {
          checkBlackOrFrozen();
        }
      }, { signal });
      video.addEventListener("playing", () => {
        syncPlayChrome();
        if (video.videoWidth > 0 && video.videoHeight > 0) {
          fitPlayer();
          setPlayerState("");
        }
        clearTimeout(watchdogTimer);
        watchdogTimer = setTimeout(checkBlackOrFrozen, 900);
      }, { signal });
      video.addEventListener("timeupdate", checkBlackOrFrozen, { signal });
      video.addEventListener("pause", syncPlayChrome, { signal });
      video.addEventListener("ended", syncPlayChrome, { signal });
      video.addEventListener("error", () => {
        if (switchToCompat()) return;
        if (!video.videoWidth || !video.videoHeight) dialog.classList.remove("has-video-frame");
        const msg = item.source_path
          ? "视频暂时无法在内置播放器解码，可尝试用系统播放器打开"
          : "视频暂时无法播放，请检查文件";
        setPlayerState(msg, { alert: true, showExternal: true });
      }, { signal });

      window.addEventListener("resize", () => {
        if (video.videoWidth > 0 && video.videoHeight > 0) fitPlayer();
        else if (hintW > 0 && hintH > 0 && stage.style.width) fitStagePlaceholder(hintW, hintH);
        positionRepairPopover();
      }, { signal });
      dialog.addEventListener("pointermove", revealChrome, { signal });
      dialog.addEventListener("focusin", revealChrome, { signal });
      document.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && repairPopover && !repairPopover.hidden) {
          event.preventDefault();
          event.stopPropagation();
          closeRepairPopover(true);
        }
      }, { capture: true, signal });
      dialog.addEventListener("keydown", (event) => {
        if (event.code === "Space" && document.activeElement === dialog) {
          event.preventDefault();
          if (video.paused) video.play().catch(() => {});
          else video.pause();
        }
      }, { signal });

      const poster = mediaUrl(result.thumbnail_url || item.thumbnail_url);
      if (poster) video.poster = poster;
      video.setAttribute("aria-label", result.title || item.title || "视频播放");
      if (usingDecomb) {
        setPlayerState(isDecombOnly() ? "检测到横纹，正在准备去横纹预览…" : "检测到画质问题，正在准备修复预览…");
        video.src = buildStreamRepairUrl();
      } else if (needsCompat) {
        setPlayerState("正在准备兼容画面，请稍候…");
        video.src = compatUrl;
      } else {
        video.src = url;
      }
      if (!usingDecomb && combingInfo?.black_bars?.detected && combingInfo.black_bars.crop) {
        setPlayerState("检测到视频黑边", {
          action: {
            label: "裁去黑边",
            run: () => {
              userToggledRepair = true;
              repairState.crop_bars = true;
              reloadBackendRepairStream("正在裁剪黑边预览，请稍候…");
            },
          },
        });
      }
      video.play().catch(() => {
        if (video.isConnected && !video.error && !needsCompat && !usingDecomb) setPlayerState("点击播放开始观看");
      });
      if (
        combingInfo === null
        && decombBaseUrl
        && typeof AppApi.detectVideoCombing === "function"
        && AppState.settings?.video_combing_policy !== "manual"
      ) {
        AppApi.detectVideoCombing(item.id).then((probe) => {
          if (!probe?.ok || !video.isConnected || serial !== playRequest) return;
          combingInfo = buildHealthFromSources(probe, liveItem);
          syncDecombControls();
          if (userToggledRepair || hasBackendRepair()) return;
          if (combingInfo?.detected) {
            setPlayerState("检测到视频横纹", {
              action: { label: "开启去横纹", run: () => applyDecomb(true) },
            });
          } else if (combingInfo?.hdr?.detected) {
            setPlayerState("检测到 HDR 画面泛白", {
              action: {
                label: "HDR 转 SDR",
                run: () => {
                  userToggledRepair = true;
                  repairState.hdr_to_sdr = true;
                  reloadBackendRepairStream("正在生成 HDR 转 SDR 预览，请稍候…");
                },
              },
            });
          } else if (combingInfo?.audio?.one_sided || combingInfo?.audio?.low_volume) {
            const label = combingInfo.audio.one_sided ? "检测到单边声道静音" : "检测到视频音量偏小";
            setPlayerState(label, {
              action: {
                label: "一键音频修复",
                run: () => {
                  userToggledRepair = true;
                  repairState.audio_mono_fix = Boolean(combingInfo.audio.one_sided);
                  repairState.audio_loudnorm = Boolean(combingInfo.audio.low_volume);
                  reloadBackendRepairStream("正在生成音频修复预览…");
                },
              },
            });
          } else if (combingInfo?.black_bars?.detected && combingInfo.black_bars.crop) {
            setPlayerState("检测到视频黑边", {
              action: {
                label: "裁去黑边",
                run: () => {
                  userToggledRepair = true;
                  repairState.crop_bars = true;
                  reloadBackendRepairStream("正在裁剪黑边预览，请稍候…");
                },
              },
            });
          }
        }).catch(() => {});
      }
      setStatus("");
    } catch (_) { if (serial === playRequest) setStatus("视频暂时无法打开，请重试",true); }
    finally { if (button.isConnected) button.disabled = item.available !== true || deleting.has(item.id); }
  }
  function cards(items, readableIds) {
    const grid = document.getElementById("videoGrid");
    if (!grid) return;
    const active = contextMenu?.contains(document.activeElement) ? menuAnchor : document.activeElement;
    const previousStack = active?.closest?.('.video-stack-item');
    const previous = active?.closest?.('.video-card');
    const focusId = previousStack?.dataset.videoId || previous?.dataset.videoId;
    const focusGroupKey = previous?.dataset.groupKey || "";
    const focusRead = active?.classList.contains('video-read');
    const focusToggle = active?.classList.contains('video-stack-toggle');
    const allCards = () => [...grid.querySelectorAll('.video-card')];
    const oldIndex = allCards().indexOf(previous), scroll = grid.scrollTop;
    closeMenu(); grid.replaceChildren();
    if (!items.length) {
      expandedGroups.clear();
      const missingCount = [...currentItems.values()].filter(item => item.available !== true && item.deletable !== false).length;
      if (missingCount > 0) {
        grid.innerHTML = `<div class="empty"><span class="empty-symbol" aria-hidden="true">${playIcon}</span><div class="big">视频会留在这里</div><div class="sub">当前没有可播放的本地视频；另有 ${missingCount} 条原文件已移走的失效索引。</div><div class="empty-actions"><button class="btn primary small" type="button" data-act="download">下载视频</button><button class="btn ghost small" type="button" data-act="clean">清理失效记录</button></div></div>`;
        grid.querySelector('[data-act="download"]').onclick = () => switchView("links");
        grid.querySelector('[data-act="clean"]').onclick = confirmCleanMissing;
        return;
      }
      grid.innerHTML = '<div class="empty"><span class="empty-symbol" aria-hidden="true">'+playIcon+'</span><div class="big">视频会留在这里</div><div class="sub">下载完成后，点击封面即可播放。</div><div class="empty-actions"><button class="btn primary small" type="button">下载视频</button></div></div>';
      grid.querySelector("button").onclick = () => switchView("links");
      return;
    }
    const groups = groupPlayableVideos(items);
    const activeGroupKeys = new Set(groups.filter(g => g.folded.length > 0).map(g => g.key));
    for (const key of [...expandedGroups]) {
      if (!activeGroupKeys.has(key)) expandedGroups.delete(key);
    }
    const built = [];
    const yearPrefix = new Date().getFullYear() + "-";
    groups.forEach(group => {
      const item = group.primary;
      const folded = group.folded;
      const card = document.createElement("article"); card.className = "video-card"; card.dataset.videoId = item.id;
      card.classList.toggle("is-unavailable", item.available !== true);
      if (folded.length > 0) {
        card.classList.add("is-repair-group");
        card.dataset.groupKey = group.key;
      }
      // 封面区：图片自然比例撑高（先生 2026-10-23：混合比例瀑布流），
      // 标题/来源/日期收进悬停信息层。
      const wrap = document.createElement("div"); wrap.className = "video-cover-wrap";
      const button = document.createElement("button"); button.className = "video-cover"; button.type = "button";
      button.disabled = item.available !== true || deleting.has(item.id); button.setAttribute("aria-label", "播放 " + (item.title || "未命名视频"));
      const thumbnail = mediaUrl(item.thumbnail_url);
      card.classList.toggle("has-no-cover", !thumbnail);
      const coverNote = document.createElement("span"); coverNote.className = "video-cover-note";
      coverNote.textContent = "暂无封面";
      coverNote.setAttribute("aria-hidden", "true"); coverNote.hidden = !!thumbnail || item.available !== true;
      if (thumbnail) {
        const image = document.createElement("img"); image.src = thumbnail; image.alt = ""; image.loading = "lazy"; image.decoding = "async";
        // 列归属在初配时定死，图片后载只影响列的自然高度，不重排
        // （重排会挪卡丢焦点）。
        image.onload = () => { image.classList.add("is-loaded"); settleLocatedVideo(); };
        image.onerror = () => {
          image.remove();
          button.classList.add("no-thumb");
          card.classList.add("has-no-cover");
          coverNote.hidden = item.available !== true;
          settleLocatedVideo();
        };
        button.append(image);
      } else {
        button.classList.add("no-thumb");
      }
      const glyph = document.createElement("span"); glyph.className = "video-play";
      glyph.innerHTML = item.available === true ? playIcon : '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9zM14 3v6h6M8 15h8"/></svg>';
      button.append(glyph, coverNote);
      const time = duration(item.duration_seconds);
      if (time) { const badge = document.createElement("span"); badge.className = "video-duration"; badge.textContent = time; button.append(badge); }
      const badgeInfo = cardHealthBadge(item, group);
      if (badgeInfo) {
        const combBadge = document.createElement("span");
        combBadge.className = "video-combing-badge"
          + (badgeInfo.busy ? " is-busy" : "")
          + (badgeInfo.repaired ? " is-repaired" : "");
        combBadge.textContent = badgeInfo.text;
        button.append(combBadge);
      }
      button.onclick = () => play(item, button);
      button.setAttribute("aria-keyshortcuts", "Shift+F10");
      const info = document.createElement("div"); info.className = "video-info";
      const title = document.createElement("h2"); title.className = "video-name"; title.textContent = item.title || "未命名视频"; title.title = title.textContent;
      const meta = document.createElement("div"); meta.className = "video-meta";
      const source = document.createElement("span"); source.textContent = item.available === true ? (item.source || "本地视频") : "文件不可用";
      const date = document.createElement("span");
      const day = String(item.downloaded_at || "").slice(0, 10);
      date.textContent = day.startsWith(yearPrefix) ? day.slice(5).replace("-", "/") : day;
      if (day) button.setAttribute("aria-description", day);
      meta.append(source,date);
      if (time) {
        const length = document.createElement("span");
        length.className = "video-meta-duration";
        length.textContent = time;
        meta.append(length);
      }
      info.append(title,meta);
      if (item.available !== true && item.source_path) {
        const path = document.createElement('div'); path.className = 'video-path';
        path.textContent = item.source_path; path.title = item.source_path; info.append(path);
      }
      wrap.append(button);
      const linkedDocs = (item.task_ids || []).filter(id => readableIds.has(id));
      if (linkedDocs.length) {
        const read = document.createElement("button");
        read.type = "button";
        read.className = "video-read";
        read.textContent = I18n.t('阅读');
        read.title = I18n.t('在文本库阅读');
        read.setAttribute("aria-label", read.textContent + " " + title.textContent);
        read.onclick = () => MaterialNavigation.go('library', {taskIds: linkedDocs});
        wrap.append(read);
      }
      const captionBar = document.createElement("div");
      captionBar.className = "video-caption-bar";
      captionBar.setAttribute("aria-hidden", "true");
      captionBar.setAttribute("data-i18n-skip", "");
      captionBar.dataset.caption = title.textContent;
      wrap.append(captionBar, info); card.append(wrap);

      if (folded.length > 0) {
        const isExpanded = expandedGroups.has(group.key);
        card.classList.toggle("is-expanded", isExpanded);
        const shell = document.createElement("div");
        shell.className = "video-stack-shell";
        const toggle = document.createElement("button");
        toggle.type = "button";
        toggle.className = "video-stack-toggle";
        toggle.setAttribute("aria-expanded", String(isExpanded));
        const collapsedCopy = stackToggleCopy(folded, false);
        const expandedCopy = stackToggleCopy(folded, true);
        toggle.dataset.labelCollapsed = collapsedCopy;
        toggle.dataset.labelExpanded = expandedCopy;
        toggle.innerHTML = `<span class="video-stack-toggle-label">${stackIcon}<span class="video-stack-toggle-text"></span></span>${chevronIcon}`;
        const labelSpan = toggle.querySelector(".video-stack-toggle-text");
        labelSpan.textContent = isExpanded ? expandedCopy : collapsedCopy;
        const drawer = document.createElement("div");
        drawer.className = "video-stack-drawer";
        drawer.setAttribute("role", "list");
        drawer.setAttribute("aria-label", "已折叠的旧版本");
        drawer.hidden = !isExpanded;
        toggle.onclick = () => {
          closeMenu();
          setCardGroupExpanded(card, drawer.hidden);
        };
        folded.forEach(sub => {
          const subRow = document.createElement("div");
          subRow.className = "video-stack-item";
          subRow.setAttribute("role", "listitem");
          subRow.dataset.videoId = sub.id;
          const subIsRepaired = isRepairedItem(sub);
          const roleText = subIsRepaired ? repairedLabelOf(sub) : "原片";
          const subPlay = document.createElement("button");
          subPlay.type = "button";
          subPlay.className = "video-stack-play";
          subPlay.disabled = sub.available !== true || deleting.has(sub.id);
          subPlay.setAttribute("aria-label", `播放 ${roleText} ${sub.title || "未命名视频"}`);
          const subThumbWrap = document.createElement("span");
          subThumbWrap.className = "video-stack-thumb";
          const subThumbUrl = mediaUrl(sub.thumbnail_url);
          if (subThumbUrl) {
            const subImg = document.createElement("img");
            subImg.src = subThumbUrl;
            subImg.alt = "";
            subImg.loading = "lazy";
            subImg.decoding = "async";
            subImg.onerror = () => subImg.remove();
            subThumbWrap.append(subImg);
          }
          const subPlayGlyph = document.createElement("span");
          subPlayGlyph.className = "video-stack-play-icon";
          subPlayGlyph.innerHTML = playIcon;
          subThumbWrap.append(subPlayGlyph);

          const subCopy = document.createElement("span");
          subCopy.className = "video-stack-copy";
          const subTop = document.createElement("span");
          subTop.className = "video-stack-top";
          const subRole = document.createElement("span");
          subRole.className = "video-stack-role";
          subRole.textContent = roleText;
          subTop.append(subRole);
          const subBadge = cardHealthBadge(sub);
          if (subBadge && !subBadge.repaired) {
            const subIssue = document.createElement("span");
            subIssue.className = "video-stack-issue" + (subBadge.busy ? " is-busy" : "");
            subIssue.textContent = subBadge.text;
            subTop.append(subIssue);
          }
          const subTime = duration(sub.duration_seconds);
          if (subTime) {
            const subDur = document.createElement("span");
            subDur.className = "video-stack-dur";
            subDur.textContent = subTime;
            subTop.append(subDur);
          }
          const subTitle = document.createElement("span");
          subTitle.className = "video-stack-title";
          subTitle.textContent = sub.title || "未命名视频";
          subTitle.title = subTitle.textContent;
          subCopy.append(subTop, subTitle);
          subPlay.append(subThumbWrap, subCopy);
          subPlay.onclick = () => play(sub, subPlay);

          subPlay.setAttribute("aria-keyshortcuts", "Shift+F10");
          subRow.append(subPlay);
          drawer.append(subRow);
        });
        shell.append(toggle, drawer);
        card.append(shell);
      }

      built.push(card);
    });
    layoutMasonry(grid, built);
    watchGrid(grid);
    grid.scrollTop = scroll;
    if (focusId) {
      const hit = findVideoNode(grid, focusId);
      if (hit?.stackItem) {
        hit.stackItem.querySelector('.video-stack-play')?.focus({preventScroll:true});
      } else if (hit?.card) {
        const control = focusToggle ? hit.card.querySelector('.video-stack-toggle')
          : focusRead ? hit.card.querySelector('.video-read') : null;
        (control || hit.card.querySelector('.video-cover'))?.focus({preventScroll:true});
      } else {
        const rows = allCards();
        const sameGroup = focusGroupKey ? rows.find(card => card.dataset.groupKey === focusGroupKey) : null;
        const row = sameGroup || rows[Math.min(Math.max(oldIndex,0),rows.length-1)];
        (row?.querySelector('.video-cover') || document.getElementById('refreshVideos'))?.focus({preventScroll:true});
      }
    }
  }
  // 瀑布流改列分配：CSS 多列在定高容器里会向右溢出成横向滚动（先生 2026-10-25
  // 实机复现），改为 JS 把卡片分进等宽列、容器纵向滚动，保留混排与填充。
  let masonryCards = [], masonryFrame = 0, gridObserver = null, lastGridWidth = 0;
  function scheduleMasonry() {
    if (masonryFrame) return;
    masonryFrame = requestAnimationFrame(() => { masonryFrame = 0; const grid = document.getElementById("videoGrid"); if (grid?.querySelector(".video-col")) layoutMasonry(grid, masonryCards); });
  }
  function layoutMasonry(grid, cardsList) {
    if (!cardsList.length) return;
    masonryCards = cardsList;
    const gap = 20, minCol = 240;
    const inner = grid.clientWidth - 8; // 左右 padding 4px
    lastGridWidth = inner;
    const count = Math.max(1, Math.min(cardsList.length, Math.floor((inner + gap) / (minCol + gap))));
    const colWidth = (inner - (count - 1) * gap) / count;
    const previousColumns = [...grid.children].filter(node => node.classList.contains('video-col'));
    // 等列数缩放由 flex 调整宽度，保留原节点和浏览器的滚动锚点。
    if (previousColumns.length === count && cardsList.every(card => previousColumns.includes(card.parentElement))) return;
    const focused = grid.contains(document.activeElement) ? document.activeElement : null;
    const focusedCard = focused?.closest('.video-card');
    const gridTop = grid.getBoundingClientRect().top, gridBottom = gridTop + grid.clientHeight;
    let anchor = null, anchorOffset = 0, nearest = Infinity;
    for (const card of cardsList) {
      if (!grid.contains(card)) continue;
      const rect = card.getBoundingClientRect();
      if (rect.bottom <= gridTop || rect.top >= gridBottom) continue;
      const distance = card === focusedCard ? -1 : Math.abs(rect.top - gridTop);
      if (distance < nearest) { anchor = card; anchorOffset = rect.top - gridTop; nearest = distance; }
    }
    const scrollTop = grid.scrollTop;
    const columns = Array.from({length: count}, () => document.createElement("div"));
    columns.forEach(column => column.className = "video-col");
    const heights = new Array(count).fill(0);
    cardsList.forEach(card => {
      // 首次分列或列数改变时按封面高度分配，等列数缩放已在上方返回。
      let index = 0;
      for (let i = 1; i < count; i++) if (heights[i] < heights[index]) index = i;
      columns[index].append(card);
      const image = card.querySelector(".video-cover img");
      const ratio = image?.naturalWidth && image?.naturalHeight ? image.naturalHeight / image.naturalWidth : 9 / 16;
      const stackExtra = card.classList.contains("is-repair-group")
        ? (card.classList.contains("is-expanded") ? 36 + card.querySelectorAll(".video-stack-item").length * 52 : 36)
        : 0;
      heights[index] += colWidth * ratio + 24 + stackExtra;
    });
    grid.replaceChildren(...columns);
    // 换列时恢复可见卡片的相对位置，避免整列替换把长列表送回顶部。
    if (anchor) grid.scrollTop += anchor.getBoundingClientRect().top - grid.getBoundingClientRect().top - anchorOffset;
    else grid.scrollTop = scrollTop;
    focused?.focus({preventScroll: true});
  }
  // ResizeObserver 初次 observe 必回调：只能在渲染时挂一次且按宽度变化
  // 门禁，否则初次回调就会挪卡丢焦点。
  function watchGrid(grid) {
    if (gridObserver) gridObserver.disconnect();
    gridObserver = new ResizeObserver(entries => {
      const width = entries[entries.length - 1]?.contentRect.width || 0;
      if (Math.abs(width - lastGridWidth) > 1) scheduleMasonry();
    });
    gridObserver.observe(grid);
  }
  function hasTranscript(task) {
    return task.kind === 'transcription' && (task.final_path || task.raw_path) && (!task.retry_stage || task.readable_tab);
  }
  function applyItems(items) {
    listState('');
    const safeItems = items.filter(item => item && typeof item.id === "string");
    currentItems = new Map(safeItems.map(item=>[item.id,item]));
    if (activePlayer) {
      const latest = currentItems.get(activePlayer.id);
      if (latest?.available !== true) stopPlayer();
      else activePlayer.onItemUpdate?.(latest);
    }
    const playable = safeItems.filter(item => item.available === true);
    const readableIds = new Set((AppState.tasks || []).filter(hasTranscript).map(task => task.task_id));
    // Unrelated transcription completions must not recreate every cover or
    // dismiss a menu while the user is reading it.
    const linkedDocs = playable.flatMap(item => (item.task_ids || []).filter(id => readableIds.has(id)));
    const key = JSON.stringify([playable, linkedDocs]);
    if (key !== lastItemsKey || !document.querySelector('#videoGrid > *')) { lastItemsKey = key; cards(playable, readableIds); }
    setStatus('');
    if (pendingContext) {
      const target = pendingContext;
      pendingContext = null;
      const grid = document.getElementById('videoGrid');
      grid.scrollTop = target.scrollTop || 0;
      if (target.readId) {
        const card = findVideoNode(grid, target.readId)?.card;
        (card?.querySelector('.video-read') || card?.querySelector('.video-cover'))?.focus({preventScroll:true});
      }
      if (target.videoId) {
        const hit = findVideoNode(grid, target.videoId);
        if (hit?.stackItem) {
          locatedVideoId = target.videoId;
          setCardGroupExpanded(hit.card, true);
          hit.stackItem.classList.add('is-located');
          hit.stackItem.scrollIntoView({block: 'center'});
          hit.stackItem.querySelector('.video-stack-play')?.focus({preventScroll: true});
        } else if (hit?.card) {
          locatedVideoId = target.videoId;
          hit.card.classList.add('is-located'); hit.card.scrollIntoView({block: 'center'});
          hit.card.querySelector('.video-cover')?.focus({preventScroll: true});
        } else if (currentItems.has(target.videoId)) {
          toast('该视频原文件已移走或不可用', 'error');
        } else {
          toast('该视频记录已移除，请刷新列表', 'error');
        }
      }
    }
  }
  function snapshot() {
    const grid = document.getElementById('videoGrid');
    if (grid?.childElementCount) {
      savedScroll = grid.scrollTop;
      savedReadId = document.activeElement?.closest('.video-read')?.closest('.video-card')?.dataset.videoId || '';
    }
    return {scrollTop: savedScroll, readId: savedReadId};
  }
  function listState(message, failed = false) {
    const node = document.getElementById('videosReadState');
    if (!node) return;
    node.hidden = !message;
    node.classList.toggle('is-error', failed);
    node.setAttribute('role', failed ? 'alert' : 'status');
    node.querySelector('h2').textContent = message || '';
    node.querySelector('p').textContent = failed ? '请重试，或在准备页检查本地服务。' : '正在整理本地视频与封面';
    node.querySelector('button').hidden = !failed;
    document.getElementById('videoGrid')?.setAttribute('aria-busy', String(!!message && !failed));
    document.querySelector('.videos-content')?.classList.toggle('is-reading', !!message && !failed);
  }
  async function refresh(forceScan = false) {
    const serial = ++request;
    stopScanPoll();
    setStatus('');
    // Existing media remains usable while discovery runs or a refresh fails.
    if (!currentItems.size) listState('正在读取视频');
    try {
      const result = await AppApi.videos(forceScan === true);
      if (serial !== request || AppState.currentView !== "videos") return;
      if (!result?.ok || !Array.isArray(result.items)) {
        if (currentItems.size) setStatus(result?.error || '暂时无法读取视频', true);
        else listState(result?.error || "暂时无法读取视频",true);
        return;
      }
      listState('');
      catalogLoaded = true;
      applyItems(result.items);
      scanStatus(result.scan); followScan(result.scan);
    } catch (_) {
      if (serial === request && AppState.currentView === 'videos') {
        if (currentItems.size) setStatus('暂时无法读取视频', true);
        else listState("暂时无法读取视频",true);
      }
    }
  }
  function render(context) {
    const host = document.getElementById("page-videos");
    stopLocating();
    pendingContext = context || {scrollTop: savedScroll};
    closeMenu(); stopPlayer(); stopScanPoll();
    if (!pageObserver) {
      pageObserver = new MutationObserver(() => {
        if (!host.classList.contains("active")) { ++request; closeMenu(); stopPlayer(); stopScanPoll(); stopLocating(); leave(); }
      });
      pageObserver.observe(host,{attributes:true,attributeFilter:["class"]});
    }
    currentItems = new Map(); lastItemsKey = '';
    catalogLoaded = false;
    host.innerHTML = '<div class="videos-layout"><div class="videos-toolbar" hidden><span id="videosStatus" class="videos-status" role="status" aria-live="polite"></span></div><div class="videos-content"><div id="videoGrid" class="video-grid" aria-label="已下载的视频"></div><div id="videosReadState" class="media-read-state" role="status" aria-live="polite" hidden><span class="media-read-symbol" aria-hidden="true">'+playIcon+'</span><h2>正在读取视频</h2><p>正在整理本地视频与封面</p><button class="btn small" type="button" hidden>重新读取</button></div></div></div>';
    const grid = document.getElementById('videoGrid');
    for (const event of ['wheel', 'pointerdown', 'keydown']) grid.addEventListener(event, stopLocating, {passive: true});
    grid.addEventListener('contextmenu', openVideoMenu);
    grid.addEventListener('keydown', openVideoMenu);
    // 刷新按钮上移顶栏：位于「视频」标题右侧的动作区（先生 2026-10-25）。
    const actions = document.getElementById("viewActions");
    actions.replaceChildren();
    const refreshButton = document.createElement("button");
    refreshButton.id = "refreshVideos"; refreshButton.type = "button"; refreshButton.className = "btn ghost small";
    refreshButton.textContent = "刷新";
    refreshButton.onclick = () => refresh(true);
    const cleanerButton = document.createElement("button");
    cleanerButton.id = "openVideoCleaner"; cleanerButton.type = "button"; cleanerButton.className = "btn ghost small";
    cleanerButton.textContent = "空间清理";
    cleanerButton.title = "按体积、天数或已转写状态批量清理托管视频";
    cleanerButton.onclick = () => openSpaceCleaner();
    const cancelButton = document.createElement("button");
    cancelButton.id = "cancelVideoScan"; cancelButton.type = "button";
    cancelButton.className = "btn ghost small"; cancelButton.hidden = true;
    cancelButton.textContent = "取消扫描";
    cancelButton.onclick = cancelScan;
    actions.append(cleanerButton, refreshButton, cancelButton);
    document.querySelector('#videosReadState button').onclick = () => refresh(true);
    refresh(false);
  }
  function taskListKey() {
    return (AppState.tasks || []).map(task => [task.task_id, task.status, task.display_title, task.downloaded_path,
      task.final_path, task.raw_path, task.readable_tab, task.retry_stage].join("|")).join(";");
  }
  function leave() {
    // MaterialNavigation asks for this snapshot after the grid is emptied.
    snapshot();
    ++request; closeMenu(); stopPlayer(); stopScanPoll(); stopLocating();
    if (document.getElementById("refreshVideos")?.closest("#viewActions"))
      document.getElementById("viewActions")?.replaceChildren();
    if (gridObserver) { gridObserver.disconnect(); gridObserver = null; }
    cancelAnimationFrame(masonryFrame); masonryFrame = 0;
    masonryCards = [];
    currentItems = new Map();
    expandedGroups.clear();
    lastItemsKey = '';
    catalogLoaded = false;
    document.getElementById("videoGrid")?.replaceChildren();
  }
  function refreshLight() {
    const key = taskListKey();
    const rev = Number(AppState.videoRevision) || 0;
    if (key !== lastTaskKey || rev !== lastVideoRevision) {
      lastTaskKey = key;
      lastVideoRevision = rev;
      refresh();
    }
  }
  return {render,leave,refreshLight,snapshot,openSpaceCleaner};
})();

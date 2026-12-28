// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
// FoilPage YouTube 视频页助手：在 YouTube 播放页提供「下载 / 转写」按钮。
// 与 B 站轨同一隐私姿态：只把当前视频 canonical URL 交给后台，以 mode=local
// 走桌面 yt-dlp 下载轨；不读取任何登录凭据，不触碰播放器媒体地址。
// YouTube 完整解析依赖桌面端 yt-dlp[default] + JavaScript 运行时（见 README）。
(function () {
  "use strict";

  // 只在顶层页面运行（iframe 内不注入，与抖音/B 站脚本一致）。
  if (window.top !== window) return;

  const PLATFORM = "youtube";
  const SCRIPT_EPOCH = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
  const INITIAL_RUNTIME_ID = String(chrome?.runtime?.id || "");
  let disposed = false;
  const isContextInvalidated = () => Boolean(INITIAL_RUNTIME_ID && !chrome?.runtime?.id);
  const activeTeardowns = (globalThis.__fpActiveTeardown && typeof globalThis.__fpActiveTeardown === "object")
    ? globalThis.__fpActiveTeardown
    : (globalThis.__fpActiveTeardown = Object.create(null));
  try {
    const prevTeardown = activeTeardowns[PLATFORM];
    if (typeof prevTeardown === "function") prevTeardown();
  } catch { /* ignore */ }
  try { globalThis.__shengjianYoutubeCleanup?.(); } catch { /* ignore */ }
  try {
    document.querySelectorAll?.(".shengjian-yt-host, .shengjian-yt-pill, .shengjian-yt-feedback")?.forEach?.((el) => el.remove());
  } catch { /* ignore */ }

  const HOST_CLASS = "shengjian-yt-host";

  function videoIdFromLocation() {
    // /watch?v=ID（含 preview/live 等共用路径）、/shorts/ID、youtu.be/ID。
    try {
      const url = new URL(location.href);
      if (url.pathname === "/watch") {
        return String(url.searchParams.get("v") || "").trim();
      }
      const shorts = url.pathname.match(/^\/(?:shorts|live|embed)\/([A-Za-z0-9_-]{6,})/);
      if (shorts) return shorts[1];
      if (url.hostname === "youtu.be") {
        const id = url.pathname.replace(/^\/+/, "").split("/")[0];
        return /^[A-Za-z0-9_-]{6,}$/.test(id) ? id : "";
      }
      return "";
    } catch {
      return "";
    }
  }

  function canonicalUrl(videoId) {
    // 统一为桌面端 detect_platform 可识别的 watch 形态（去掉 list/ t 等噪音参数）。
    return `https://www.youtube.com/watch?v=${encodeURIComponent(videoId)}`;
  }

  function pageTitle() {
    return String(document.title || "")
      .replace(/\s*-\s*YouTube\s*$/u, "")
      .replace(/\s+$/u, "")
      .trim()
      .slice(0, 240);
  }

  // ---------------------------------------------------------------------------
  // 反馈 pill：与 B 站脚本同一状态语言（百分比爬升/完成勾/错误文案），
  // 但挂载方式不同——YouTube 播放器 DOM 被 SPA 频繁重建，这里用固定定位的
  // 浮动控件簇（按钮 + pill 一体），对站点改版最鲁棒。
  // ---------------------------------------------------------------------------

  const {pillStatusFor, pillHoldFor, PILL_HOLD_MS} = globalThis.FoilPageContract;

  const pillTimers = { hide: 0, fade: 0 };
  function findHost() {
    return document.querySelector(`.${HOST_CLASS}`);
  }
  function findPill() {
    return document.querySelector(".shengjian-yt-pill");
  }

  function findVisibleYoutubePlayer() {
    // YouTube SPA 从 /watch 切到 /shorts 或剧场模式时，旧容器可能保留在 DOM 中
    // 但处于隐藏态；按优先级选当前可见的播放器外框，剧场模式下插在 #full-bleed-container
    // 之后避免被固定高度裁切或压住播放器画面。
    const selectors = [
      "#full-bleed-container",
      "#player-container-outer",
      "#player-container",
      "ytd-player",
    ];
    for (const sel of selectors) {
      const nodes = Array.from(document.querySelectorAll?.(sel) || []);
      const visible = nodes.find((el) => {
        try {
          const cs = typeof getComputedStyle === "function" ? getComputedStyle(el) : null;
          if (cs && cs.display === "none") return false;
          const r = el.getBoundingClientRect?.();
          return r && r.width > 160 && r.height > 120;
        } catch {
          return false;
        }
      });
      if (visible) return visible;
    }
    return document.querySelector?.("#player-container-outer, #player-container, ytd-player") || null;
  }

  let feedbackRow = null;
  let resizeObserver = null;
  let watched = [];
  function watchControls(nodes) {
    if (typeof ResizeObserver !== "function") return;
    if (nodes.length === watched.length && nodes.every((node, i) => node === watched[i])) return;
    resizeObserver?.disconnect();
    watched = nodes;
    if (!nodes.length) return;
    resizeObserver = new ResizeObserver(queueCheck);
    for (const node of nodes) resizeObserver.observe(node);
  }

  // Only use a verified gap inside the native control strip. A narrow watch
  // column can coexist with a wide viewport (playlist, chat, split screen).
  function compactSlot(player) {
    const bar = player?.querySelector?.(".ytp-chrome-controls");
    const left = bar?.querySelector(".ytp-left-controls");
    const right = bar?.querySelector(".ytp-right-controls");
    if (!bar || !left || !right) {
      watchControls(player ? [player] : []);
      return null;
    }
    const controls = [...bar.children].filter(el => !el.classList.contains(HOST_CLASS));
    // The left flex group often fills all remaining width. Its actual
    // children (including time and volume) determine where free space starts.
    const occupied = controls.flatMap(el => el === left && el.childElementCount ? [...el.children] : [el]);
    watchControls([bar, ...occupied]);
    const bounds = bar.getBoundingClientRect();
    if (bounds.width > 760 || bounds.height < 30 || !right.offsetWidth || !left.offsetWidth) return null;
    const edge = Math.min(innerWidth, bounds.right, right.getBoundingClientRect().left);
    const x = edge - 8 - 60; // Two 28px buttons with a 4px gap.
    if (x < Math.max(0, bounds.left) + 8) return null;
    for (const control of occupied) {
      const rect = control.getBoundingClientRect();
      if (rect.width && rect.height && rect.bottom > bounds.top && rect.top < bounds.bottom &&
          rect.left < edge && rect.right > x - 8) return null;
    }
    return {bar, x, y: bounds.top + (bounds.height - 28) / 2};
  }

  function mountHost(host) {
    const player = /^\/shorts\//.test(String(location.pathname || "")) ? null : findVisibleYoutubePlayer();
    const slot = compactSlot(player);
    const focused = host.contains?.(document.activeElement) && document.activeElement;
    host.classList.toggle("in-controls", Boolean(slot));
    host.classList.toggle("fp-compact", Boolean(slot));
    if (player?.parentElement) {
      host.classList.remove("fallback-floating");
      if (slot) {
        if (host.parentElement !== slot.bar) slot.bar.append(host);
        const parent = host.offsetParent || slot.bar;
        const rect = parent.getBoundingClientRect();
        host.style.left = slot.x - rect.left - parent.clientLeft + "px";
        host.style.top = slot.y - rect.top - parent.clientTop + "px";
        // Keep long errors and library links outside the progress bar.
        if (!feedbackRow) {
          feedbackRow = document.createElement("div");
          feedbackRow.className = "shengjian-yt-feedback";
        }
        for (const info of host.querySelectorAll(".shengjian-yt-pill, .foilpage-library")) feedbackRow.append(info);
      }
      const row = slot ? feedbackRow : host;
      if (row.previousElementSibling !== player) player.parentElement.insertBefore(row, player.nextSibling);
    } else {
      const body = document.body || document.documentElement;
      if (body && host.parentElement !== body) body.append(host);
      host.classList.add("fallback-floating");
      globalThis.FoilPageActions?.dockInGutter(host);
    }
    if (!slot && feedbackRow) {
      host.style.removeProperty("left");
      host.style.removeProperty("top");
      host.prepend(...feedbackRow.children);
      feedbackRow.remove();
      feedbackRow = null;
    }
    if (focused && document.activeElement !== focused) focused.focus({preventScroll:true});
  }

  function clearControls() {
    watchControls([]);
    feedbackRow?.remove();
    feedbackRow = null;
    findHost()?.remove();
  }

  function ensureHost() {
    let host = findHost();
    if (host) {
      mountHost(host);
      return host;
    }
    // A player rebuild can detach the native bar but leave its sibling.
    if (feedbackRow) clearControls();
    host = document.createElement("div");
    host.className = HOST_CLASS;
    const pill = document.createElement("div");
    // is-hidden：控件簇先就位，pill 等第一条反馈再显示，避免空泡常驻。
    pill.className = "shengjian-yt-pill is-hidden";
    const stage = document.createElement("span");
    stage.className = "sj-stage";
    const num = document.createElement("span");
    num.className = "sj-num";
    num.setAttribute("role", "progressbar");
    num.setAttribute("aria-label", "视频下载进度");
    const numValue = document.createElement("b");
    numValue.textContent = "0";
    const numUnit = document.createElement("i");
    numUnit.textContent = "%";
    num.append(numValue, numUnit);
    const svgNS = "http://www.w3.org/2000/svg";
    const check = document.createElementNS(svgNS, "svg");
    check.setAttribute("class", "sj-check");
    check.setAttribute("viewBox", "0 0 16 16");
    check.setAttribute("aria-hidden", "true");
    const path = document.createElementNS(svgNS, "path");
    path.setAttribute("d", "M3.4 8.3l3 3.1 6.2-6.9");
    path.setAttribute("pathLength", "1");
    check.append(path);
    const text = document.createElement("span");
    text.className = "sj-text";
    text.setAttribute("role", "status");
    const launch = document.createElement("a");
    launch.className = "sj-launch";
    launch.href = "foilpage://launch";
    launch.textContent = "打开 FoilPage";
    launch.addEventListener("click", (event) => {
      event.stopPropagation();
      showPillText("正在打开 FoilPage…", { launch: true });
      sendRuntimeMessage({ type: "shengjian-launch-attempt", source: "page" }, () => {});
    });
    const close = document.createElement("button");
    close.type = "button";
    close.className = "sj-dismiss";
    close.textContent = "×";
    close.setAttribute("aria-label", "关闭提示");
    stage.append(num, check, text, launch);
    pill.append(stage, close);
    pill.addEventListener("click", () => dismissPill());
    pill.addEventListener("keydown", (event) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      event.stopPropagation();
      dismissPill();
    });
    pill.addEventListener("focusout", () => {
      if (pill.inert || pill.classList.contains("has-launch")) return;
      clearTimeout(pillTimers.hide);
      armPillHide(2400);
    });
    host.append(pill);
    mountHost(host);
    return host;
  }

  function dismissPill() {
    const pill = findPill();
    if (!pill) return;
    for (const key of ["hide", "fade"]) clearTimeout(pillTimers[key]);
    if (pill.contains(document.activeElement)) {
      findHost()?.querySelector(".shengjian-yt-button:not(:disabled)")?.focus({ preventScroll: true });
    }
    pill.inert = true;
    pill.classList.add("is-fading");
    pillTimers.fade = setTimeout(() => pill.classList.add("is-hidden"), 240);
  }

  function armPillHide(ms) {
    pillTimers.hide = setTimeout(() => {
      const pill = findPill();
      if (!pill) return;
      if (pill.matches(":hover, :focus-within")) {
        armPillHide(2400);
        return;
      }
      dismissPill();
    }, ms);
  }

  function showPillText(text, options = {}) {
    globalThis.FoilPageActions?.clearTaskReceipt?.();
    if (!findPill()) ensureHost();
    const pill = findPill();
    if (!pill) return;
    for (const key of ["hide", "fade"]) clearTimeout(pillTimers[key]);
    pill.inert = false;
    pill.classList.remove("is-fading", "is-done", "is-percent", "is-hidden");
    pill.classList.toggle("is-error", Boolean(options.error));
    const launch = options.launch || (options.error && /FoilPage|未连接|转写失败|下载失败/.test(text));
    pill.classList.toggle("has-launch", Boolean(launch));
    pill.querySelector(".sj-text").textContent = String(text || "");
    pill.title = String(options.title || text || "");
    if (!launch) {
      armPillHide(options.autoHideMs || pillHoldFor(text, options.error ? "error" : "text"));
    }
  }

  function applyPillStatus(message, error = false) {
    const status = pillStatusFor(message, error);
    if (globalThis.FoilPageActions?.showTaskReceipt?.(message, status)) {
      const previous = findPill();
      if (previous && !previous.classList.contains("is-hidden") && !previous.inert) dismissPill();
      return;
    }
    const pill = findPill();
    if (!pill) {
      // 后台广播到达时控件可能尚未创建（如任务页完成回调）：只显错误/完成。
      if (status.mode === "error") showPillText(status.text, { error: true, autoHideMs: 7000 });
      return;
    }
    if (status.mode === "done") {
      pill.inert = false;
      pill.classList.remove("is-error", "is-fading", "is-hidden", "has-launch");
      pill.classList.add("is-percent", "is-done");
      const valueEl = pill.querySelector(".sj-num b");
      if (valueEl) valueEl.textContent = "100";
      pill.title = String(message);
      pill.querySelector('.sj-text').textContent = String(message);
      for (const key of ["hide", "fade"]) clearTimeout(pillTimers[key]);
      armPillHide(PILL_HOLD_MS.done);
      return;
    }
    if (status.mode === "percent") {
      for (const key of ["hide", "fade"]) clearTimeout(pillTimers[key]);
      pill.inert = false;
      pill.classList.remove("is-fading", "is-done", "is-error", "is-hidden", "has-launch");
      pill.classList.add("is-percent");
      const valueEl = pill.querySelector(".sj-num b");
      if (valueEl) valueEl.textContent = String(status.percent);
      globalThis.FoilPageActions?.setProgress(pill, status.percent, message);
      armPillHide(60000);
      return;
    }
    showPillText(status.text, { error: status.mode === "error", title: message });
  }

  function sendRuntimeMessage(message, callback) {
    try {
      chrome.runtime.sendMessage(message, callback);
    } catch {
      callback?.({ __contextInvalidated: true });
    }
  }

  function makeButton(action, label) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "shengjian-yt-button";
    button.title = action === "download" ? "用 FoilPage 下载当前视频" : "用 FoilPage 下载并转写当前视频";
    button.setAttribute("aria-label", button.title);
    button.dataset.shengjianAction = action;
    const icon = document.createElement("span");
    icon.className = "shengjian-yt-glyph";
    button.dataset.foilpage = action;
    globalThis.FoilPageActions?.drawIcon(icon, action);
    const text = document.createElement("span");
    text.setAttribute("aria-live", "polite");
    text.textContent = label;
    button.append(icon, text);
    button.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
      if (button.getAttribute("aria-disabled") !== "true") submit(button, action, event.isTrusted);
    });
    return button;
  }

  let pendingSubmit = null;
  function submit(button, action, trusted) {
    const report = (message, error) => showPillText(message, { error });
    if (action === "transcribe" && globalThis.FoilPageActions?.readDocument?.(button, trusted, report)) return;
    const videoId = videoIdFromLocation();
    if (!videoId) {
      showPillText("未识别当前视频，请在视频播放页重试", { error: true });
      return;
    }
    const targetUrl = canonicalUrl(videoId);
    if (pendingSubmit && pendingSubmit.target === targetUrl) return;
    pendingSubmit?.restore?.();
    const revision = ++feedbackRevision;
    const siblings = Array.from(findHost()?.querySelectorAll?.(".shengjian-yt-button") || [button]);
    siblings.forEach(btn => btn.setAttribute("aria-disabled", "true"));
    globalThis.FoilPageActions?.clearTaskReceipt?.();
    button.setAttribute("aria-busy", "true");
    const restore = () => {
      if (pendingSubmit?.restore === restore) pendingSubmit = null;
      siblings.forEach(btn => btn.removeAttribute("aria-disabled"));
      button.removeAttribute("aria-busy");
    };
    pendingSubmit = { target: targetUrl, restore };
    const beginSubmission = () => {
      sendRuntimeMessage({
        type: "shengjian-page-submit",
        url: canonicalUrl(videoId),
        title: pageTitle(),
        transcribe: action === "transcribe",
      }, (response) => {
        restore();
        if (videoIdFromLocation() !== videoId) return;
        if (chrome.runtime.lastError || response?.__contextInvalidated) {
          showPillText("扩展已更新，请刷新页面后重试", { error: true });
          return;
        }
        if (response?.ok && (response.job?.queued || response.job?.waiting_connection)) {
          showPillText("任务已保留，等待 FoilPage 连接", { launch: true });
          return;
        }
        if (response?.ok && feedbackRevision === revision) {
          const job = response.job;
          if (job?.status === "failed") showPillText("任务失败，请在 FoilPage 查看", { error: true, launch: true });
          else if (job?.status === "done") applyPillStatus(job.transcription_label || (job.job_id ? "转写成功" : "下载成功"), Boolean(job.transcription_error));
          else applyPillStatus(job?.download_complete && action === "transcribe" ? "已复用下载，正在转写"
            : action === "transcribe" ? "已提交转写" : "已提交下载");
          return;
        }
        if (!response?.ok) {
          if (response?.needs_connection === true) {
            showPillText("FoilPage 未连接，请连接后重试", { error: true, launch: true, title: response.message });
            return;
          }
          if (response?.feedback_sent && revision !== feedbackRevision) return;
          showPillText(response?.message || "FoilPage 下载任务未能创建", { error: true });
          return;
        }
        // Background reports desktop acceptance separately.
      });
    };
    sendRuntimeMessage({ type: "shengjian-check-existing", url: canonicalUrl(videoId), action }, async (check) => {
      if (videoIdFromLocation() !== videoId) { restore(); return; }
      if (check?.__contextInvalidated) {
        restore();
        showPillText("扩展已更新，请刷新页面后重试", { error: true });
        return;
      }
      if (chrome.runtime.lastError || !check?.ok) { beginSubmission(); return; }
      if (action === "transcribe" && check.document) {
        restore();
        globalThis.FoilPageActions?.readDocument?.(button, trusted, report, canonicalUrl(videoId));
        return;
      }
      if (check.active && (action === "download" || check.activeTranscribing)) {
        restore();
        applyPillStatus(check.activeTranscribing && action === "transcribe"
          ? "已在处理中，转写会自动接续"
          : "已在处理中");
        return;
      }
      if (check.done && action === "download") {
        const accepted = await globalThis.FoilPageActions.confirmDownload(button);
        if (disposed || !button.isConnected || videoIdFromLocation() !== videoId) { restore(); return; }
        if (!accepted) {
          restore();
          button.focus({ preventScroll: true });
          showPillText("已取消提交");
          return;
        }
      }
      beginSubmission();
    });
  }

  function ensureControls() {
    const id = videoIdFromLocation();
    if (!id) { globalThis.FoilPageActions?.clearLibrary?.(); return false; }
    const host = ensureHost();
    globalThis.FoilPageActions?.watchLibrary?.(host, canonicalUrl(id), () => id === videoIdFromLocation());
    if (!host.querySelector(".shengjian-yt-button[data-shengjian-action='download']")) {
      host.append(makeButton("download", "下载"));
    }
    if (!host.querySelector(".shengjian-yt-button[data-shengjian-action='transcribe']")) {
      host.append(makeButton("transcribe", "转写"));
    }
    return true;
  }

  // YouTube 是 SPA：路径切换后整个页面重渲染，浮动簇是 body 级节点通常
  // 存活，但保险起见在非视频页主动移除，避免残留到首页/搜索页。
  let feedbackRevision = 0;
  let restoredVideoId = "";
  function restoreTaskFeedback() {
    const videoId = videoIdFromLocation();
    if (!videoId || videoId === restoredVideoId) return;
    restoredVideoId = videoId;
    const revision = ++feedbackRevision;
    sendRuntimeMessage({type:"shengjian-task-state",url:canonicalUrl(videoId)}, response => {
      if (revision !== feedbackRevision || videoIdFromLocation() !== videoId || !response?.job) return;
      const job = response.job;
      if (job.status === "done") return; // Only a verified desktop asset can restore a saved indicator.
      else if (job.status === "failed") showPillText(job.download_complete ? "转写失败，请在 FoilPage 查看" : "下载失败，请在 FoilPage 查看",{error:true});
      else if (job.status === "cancelled") showPillText("任务已取消");
      else if (job.queued || job.waiting_connection) showPillText("任务已保留，等待 FoilPage 连接", { launch: true });
      else if (job.status === "transcribing") applyPillStatus("正在转写");
      else applyPillStatus(globalThis.FoilPageContract.progressLabelFor(job));
    });
  }
  let lastKey = location.pathname + location.search;
  let checkTimer = null;
  let observer = null;
  let checkScheduled = false;
  const teardown = () => {
    if (disposed) return;
    pendingSubmit?.restore?.();
    globalThis.FoilPageActions?.clearLibrary?.();
    disposed = true;
    for (const k of ["hide", "fade"]) clearTimeout(pillTimers[k]);
    if (checkTimer != null) clearInterval(checkTimer);
    observer?.disconnect?.();
    clearControls();
    globalThis.FoilPageActions?.closeConfirmDialogs?.();
    window.removeEventListener?.("popstate", queueCheck);
    window.removeEventListener?.("yt-navigate-finish", queueCheck);
    window.removeEventListener?.("resize", queueCheck);
    chrome.runtime?.onMessage?.removeListener?.(onRuntimeMessage);
    if (activeTeardowns[PLATFORM] === teardown) delete activeTeardowns[PLATFORM];
    if (globalThis.__shengjianYoutubeCleanup === teardown) delete globalThis.__shengjianYoutubeCleanup;
  };
  const check = () => {
    checkScheduled = false;
    if (disposed || isContextInvalidated()) { teardown(); return; }
    const key = location.pathname + location.search;
    if (key !== lastKey) {
      lastKey = key;
      pendingSubmit?.restore?.();
      restoredVideoId = "";
      for (const k of ["hide", "fade"]) clearTimeout(pillTimers[k]);
      globalThis.FoilPageActions?.closeConfirmDialogs?.();
      clearControls();
    }
    if (!ensureControls() && !videoIdFromLocation()) {
      clearControls();
    }
    restoreTaskFeedback();
  };
  const queueCheck = () => {
    if (disposed || isContextInvalidated()) { teardown(); return; }
    if (checkScheduled) return;
    checkScheduled = true;
    if (typeof requestAnimationFrame === "function") requestAnimationFrame(check);
    else setTimeout(check, 16);
  };
  const onRuntimeMessage = (message, sender, sendResponse) => {
    if (disposed || isContextInvalidated()) { teardown(); return undefined; }
    if (message?.type === "shengjian-content-superseded") {
      if ((!INITIAL_RUNTIME_ID || sender?.id === INITIAL_RUNTIME_ID)
          && (!message.platform || message.platform === PLATFORM)
          && message.epoch !== SCRIPT_EPOCH) {
        teardown();
        sendResponse?.({ ok: true });
      }
      return undefined;
    }
    if (message?.type === "shengjian-toast") {
      if (message.taskUrl && message.taskUrl !== canonicalUrl(videoIdFromLocation())) return undefined;
      if (["submitted", "download", "transcribe", "failure"].includes(message.stage)) globalThis.FoilPageActions?.refreshLibrary?.(message.taskUrl);
      feedbackRevision++;
      applyPillStatus(String(message?.message || ""), Boolean(message?.error));
      sendResponse?.({ ok: true });
    }
    return undefined;
  };
  check();
  checkTimer = setInterval(check, 1200);
  observer = new MutationObserver(queueCheck);
  observer.observe(document.documentElement, {
    childList: true,
    subtree: true,
  });
  window.addEventListener("popstate", queueCheck, { passive: true });
  window.addEventListener("yt-navigate-finish", queueCheck, { passive: true });
  window.addEventListener("resize", queueCheck, { passive: true });
  chrome.runtime.onMessage.addListener(onRuntimeMessage);
  activeTeardowns[PLATFORM] = teardown;
  globalThis.__shengjianYoutubeCleanup = teardown;

  // Test/diagnostics hook（与 content.js / content-bili.js 一致，Node vm 可用）。
  globalThis.__shengjianYoutubeInternals = {
    videoIdFromLocation,
    canonicalUrl,
    pageTitle,
    ensureControls,
    pillStatusFor,
    applyPillStatus,
    dismissPill,
    pillHoldFor,
  };
})();

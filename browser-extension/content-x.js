// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
// FoilPage X (Twitter) 视频页助手：在 x.com / twitter.com 推文视频页提供「下载 / 转写」按钮。
// 与 B 站 / YouTube 轨同一隐私姿态：只把当前规范推文 URL 交给后台，以 mode=local
// 走桌面 yt-dlp 下载轨；不读取任何站点登录凭据，不触碰页面内媒体流。
(function () {
  "use strict";

  if (window.top !== window) return;

  const PLATFORM = "x";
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
  try { globalThis.__shengjianXCleanup?.(); } catch { /* ignore */ }
  try {
    document.querySelectorAll?.(".shengjian-x-host, .shengjian-x-pill")?.forEach?.((el) => el.remove());
  } catch { /* ignore */ }

  const HOST_CLASS = "shengjian-x-host";
  const STATUS_PATH_RE = /^\/(i\/web|i|[A-Za-z0-9_]{1,32})\/status(?:es)?\/(\d{5,24})(?:\/video\/(\d{1,2}))?\/?$/i;

  function statusInfoFromLocation() {
    try {
      const url = new URL(location.href);
      const host = url.hostname.toLowerCase();
      if (!(host === "x.com" || host.endsWith(".x.com") || host === "twitter.com" || host.endsWith(".twitter.com"))) {
        return null;
      }
      const match = url.pathname.match(STATUS_PATH_RE);
      if (!match) return null;
      return {
        prefix: match[1],
        tweetId: match[2],
        videoIndex: match[3] || "",
      };
    } catch {
      return null;
    }
  }

  function videoIdFromLocation() {
    const info = statusInfoFromLocation();
    if (!info) return "";
    return info.videoIndex ? `${info.tweetId}/video/${info.videoIndex}` : info.tweetId;
  }

  function canonicalUrl(info = statusInfoFromLocation()) {
    if (!info) return "";
    if (typeof info === "string") {
      const cur = statusInfoFromLocation();
      if (cur) return canonicalUrl(cur);
      return `https://x.com/i/status/${encodeURIComponent(info)}`;
    }
    const suffix = info.videoIndex ? `/video/${info.videoIndex}` : "";
    return `https://x.com/${info.prefix}/status/${info.tweetId}${suffix}`;
  }

  function pageTitle() {
    return String(document.title || "")
      .replace(/\s*(?:\/|\bon)\s*(?:X|Twitter)\s*$/iu, "")
      .replace(/\s+$/u, "")
      .trim()
      .slice(0, 240);
  }

  function isGifMedia(node) {
    if (!node) return false;
    const player = node.closest?.('[data-testid="videoPlayer"], [data-testid="videoComponent"]') || node;
    const label = String(player.getAttribute?.("aria-label") || node.getAttribute?.("aria-label") || "");
    if (/\bgif\b/i.test(label)) return true;
    for (const span of Array.from(player.querySelectorAll?.("span") || [])) {
      if (String(span.textContent || "").trim().toUpperCase() === "GIF") return true;
    }
    return false;
  }

  // 回复、推荐和引用也会含有视频。只认主帖自己的时间链接及媒体（排除引用卡片与 GIF）。
  function primaryVideoArticle(tweetId) {
    const articles = document.querySelectorAll?.('article[data-testid="tweet"]') || [];
    const status = `/status/${tweetId}`;
    for (const article of articles) {
      // Collect status links belonging directly to this article (skip nested quoteTweet links).
      const statusLinks = Array.from(article.querySelectorAll?.('a[href*="/status/"]') || []).filter((link) => {
        if (link.closest?.('[data-testid="quoteTweet"]')) return false;
        if (link.closest && link.closest("article") !== article) return false;
        return true;
      });
      const matchesOwnStatus = statusLinks.some((link) => {
        const href = String(link.getAttribute?.("href") || "").split(/[?#]/)[0].replace(/\/$/, "");
        return href.endsWith(status);
      });
      if (!matchesOwnStatus) {
        // Fallback for synthetic fixtures where querySelectorAll is stubbed or status link lacks time.
        const time = article.querySelector?.('a[href*="/status/"] time');
        const ownLink = time?.closest?.('a[href]')?.getAttribute("href");
        if (ownLink) {
          if (!ownLink.split(/[?#]/)[0].replace(/\/$/, "").endsWith(status)) continue;
        } else if (!article.querySelector?.(`a[href$="${status}"], a[href$="${status}/"], a[href*="${status}?"]`)) {
          continue;
        }
      }
      const mediaNodes = Array.from(article.querySelectorAll?.('[data-testid="videoPlayer"], [data-testid="videoComponent"], video') || []);
      const fallbackMedia = !mediaNodes.length
        ? article.querySelector?.('[data-testid="videoPlayer"], [data-testid="videoComponent"], video')
        : null;
      const candidates = mediaNodes.length ? mediaNodes : (fallbackMedia ? [fallbackMedia] : []);
      const hasOwnVideo = candidates.some((media) => {
        if (!media || media.closest?.('[data-testid="quoteTweet"]')) return false;
        if (media.closest && media.closest("article") !== article) return false;
        if (isGifMedia(media)) return false;
        return true;
      });
      if (!hasOwnVideo) continue;
      return article;
    }
    return null;
  }

  function hasVideoOnStatusPage(info) {
    return Boolean(info && (info.videoIndex || primaryVideoArticle(info.tweetId)));
  }

  function findPrimaryTweetActionGroup(tweetId) {
    const article = primaryVideoArticle(tweetId);
    if (!article) return null;
    const groups = Array.from(article.querySelectorAll?.('div[role="group"]') || []);
    const group = groups.at(-1);
    if (!group?.parentElement) return null;
    const r = group.getBoundingClientRect?.();
    return r && (r.width < 120 || r.height <= 0) ? null : group;
  }

  const { pillStatusFor, pillHoldFor, PILL_HOLD_MS } = globalThis.FoilPageContract;

  const pillTimers = { hide: 0, fade: 0 };
  function findHost() {
    return document.querySelector(`.${HOST_CLASS}`);
  }
  function findPill() {
    return document.querySelector(".shengjian-x-pill");
  }

  function mountHost(host, info) {
    // /video/1 灯箱态没有常规推文操作栏行流，使用右下角安全悬浮簇（避开底栏进度条）。
    const isLightbox = Boolean(info?.videoIndex) || Boolean(document.querySelector?.('[aria-modal="true"] [data-testid="videoPlayer"]'));
    const actionGroup = isLightbox ? null : findPrimaryTweetActionGroup(info?.tweetId || "");
    if (actionGroup?.parentElement) {
      host.classList.remove("fallback-floating");
      if (host.parentElement !== actionGroup.parentElement || host.nextElementSibling !== actionGroup) {
        actionGroup.parentElement.insertBefore(host, actionGroup);
      }
      return;
    }
    const body = document.body || document.documentElement;
    if (body && host.parentElement !== body) body.append(host);
    host.classList.add("fallback-floating");
    globalThis.FoilPageActions?.dockInGutter(host);
  }

  function ensureHost(info) {
    let host = findHost();
    if (host) {
      mountHost(host, info);
      return host;
    }
    host = document.createElement("div");
    host.className = HOST_CLASS;
    const pill = document.createElement("div");
    pill.className = "shengjian-x-pill is-hidden";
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
    mountHost(host, info);
    return host;
  }

  function dismissPill() {
    const pill = findPill();
    if (!pill) return;
    for (const key of ["hide", "fade"]) clearTimeout(pillTimers[key]);
    if (pill.contains(document.activeElement)) {
      findHost()?.querySelector(".shengjian-x-button:not(:disabled)")?.focus({ preventScroll: true });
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
    const info = statusInfoFromLocation();
    const pill = findPill() || (info ? ensureHost(info).querySelector(".shengjian-x-pill") : null);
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
      pill.querySelector(".sj-text").textContent = String(message);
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
    button.className = "shengjian-x-button";
    button.title = action === "download" ? "用 FoilPage 下载当前 X 视频" : "用 FoilPage 下载并转写当前 X 视频";
    button.setAttribute("aria-label", button.title);
    button.dataset.shengjianAction = action;
    const icon = document.createElement("span");
    icon.className = "shengjian-x-glyph";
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
    const info = statusInfoFromLocation();
    if (!hasVideoOnStatusPage(info)) {
      showPillText("未识别当前推文，请打开具体视频推文页后重试", { error: true });
      return;
    }
    const targetUrl = canonicalUrl(info);
    const targetKey = videoIdFromLocation();
    if (pendingSubmit && pendingSubmit.target === targetUrl) return;
    pendingSubmit?.restore?.();
    const revision = ++feedbackRevision;
    const siblings = Array.from(findHost()?.querySelectorAll?.(".shengjian-x-button") || [button]);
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
        url: targetUrl,
        title: pageTitle(),
        transcribe: action === "transcribe",
      }, (response) => {
        restore();
        if (videoIdFromLocation() !== targetKey) return;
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
      });
    };
    sendRuntimeMessage({ type: "shengjian-check-existing", url: targetUrl, action }, async (check) => {
      if (videoIdFromLocation() !== targetKey) { restore(); return; }
      if (check?.__contextInvalidated) {
        restore();
        showPillText("扩展已更新，请刷新页面后重试", { error: true });
        return;
      }
      if (chrome.runtime.lastError || !check?.ok) { beginSubmission(); return; }
      if (action === "transcribe" && check.document) {
        restore();
        globalThis.FoilPageActions?.readDocument?.(button, trusted, report, targetUrl);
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
        if (disposed || !button.isConnected || videoIdFromLocation() !== targetKey || !hasVideoOnStatusPage(statusInfoFromLocation())) { restore(); return; }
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
    const info = statusInfoFromLocation();
    if (!info || !hasVideoOnStatusPage(info)) { globalThis.FoilPageActions?.clearLibrary?.(); return false; }
    const host = ensureHost(info);
    const targetUrl = canonicalUrl(info);
    globalThis.FoilPageActions?.watchLibrary?.(host, targetUrl, () => canonicalUrl() === targetUrl && hasVideoOnStatusPage(statusInfoFromLocation()));
    if (!host.querySelector(".shengjian-x-button[data-shengjian-action='download']")) {
      host.append(makeButton("download", "下载"));
    }
    if (!host.querySelector(".shengjian-x-button[data-shengjian-action='transcribe']")) {
      host.append(makeButton("transcribe", "转写"));
    }
    return true;
  }

  let feedbackRevision = 0;
  let restoredKey = "";
  function restoreTaskFeedback() {
    const info = statusInfoFromLocation();
    const key = videoIdFromLocation();
    if (!info || !key || !hasVideoOnStatusPage(info) || key === restoredKey) return;
    restoredKey = key;
    const revision = ++feedbackRevision;
    sendRuntimeMessage({ type: "shengjian-task-state", url: canonicalUrl(info) }, (response) => {
      if (revision !== feedbackRevision || videoIdFromLocation() !== key || !response?.job) return;
      const job = response.job;
      if (job.status === "done") return; // Only a verified desktop asset can restore a saved indicator.
      else if (job.status === "failed") showPillText(job.download_complete ? "转写失败，请在 FoilPage 查看" : "下载失败，请在 FoilPage 查看", { error: true });
      else if (job.status === "cancelled") showPillText("任务已取消");
      else if (job.queued || job.waiting_connection) showPillText("任务已保留，等待 FoilPage 连接", { launch: true });
      else if (job.status === "transcribing") applyPillStatus("正在转写");
      else applyPillStatus(globalThis.FoilPageContract.progressLabelFor(job));
    });
  }

  let lastKey = location.pathname;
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
    globalThis.FoilPageActions?.closeConfirmDialogs?.();
    window.removeEventListener?.("popstate", queueCheck);
    window.removeEventListener?.("resize", queueCheck);
    chrome.runtime?.onMessage?.removeListener?.(onRuntimeMessage);
    if (activeTeardowns[PLATFORM] === teardown) delete activeTeardowns[PLATFORM];
    if (globalThis.__shengjianXCleanup === teardown) delete globalThis.__shengjianXCleanup;
  };
  const check = () => {
    checkScheduled = false;
    if (disposed || isContextInvalidated()) { teardown(); return; }
    const key = location.pathname;
    if (key !== lastKey) {
      lastKey = key;
      pendingSubmit?.restore?.();
      restoredKey = "";
      for (const k of ["hide", "fade"]) clearTimeout(pillTimers[k]);
      globalThis.FoilPageActions?.closeConfirmDialogs?.();
      findHost()?.remove();
    }
    if (!ensureControls()) {
      findHost()?.remove();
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
  const sameTweetUrl = (left, right) => {
    if (!left || !right) return false;
    if (left === right) return true;
    const strip = (u) => String(u).replace(/\/video\/\d+$/i, "");
    return strip(left) === strip(right);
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
    if (message?.type === "shengjian-current-x-video") {
      const info = statusInfoFromLocation();
      sendResponse?.({ url: hasVideoOnStatusPage(info) ? canonicalUrl(info) : "" });
      return undefined;
    }
    if (message?.type === "shengjian-toast") {
      const current = canonicalUrl();
      if (!current || !hasVideoOnStatusPage(statusInfoFromLocation()) || (message.taskUrl && !sameTweetUrl(message.taskUrl, current))) return undefined;
      if (["submitted", "download", "transcribe", "failure"].includes(message.stage)) globalThis.FoilPageActions?.refreshLibrary?.(current);
      feedbackRevision++;
      applyPillStatus(String(message?.message || ""), Boolean(message?.error));
      sendResponse?.({ ok: true });
    }
    return undefined;
  };
  check();
  checkTimer = setInterval(check, 1000);
  observer = new MutationObserver(queueCheck);
  observer.observe(document.documentElement, {
    childList: true,
    subtree: true,
  });
  window.addEventListener("popstate", queueCheck, { passive: true });
  window.addEventListener("resize", queueCheck, { passive: true });
  chrome.runtime.onMessage.addListener(onRuntimeMessage);
  activeTeardowns[PLATFORM] = teardown;
  globalThis.__shengjianXCleanup = teardown;

  globalThis.__shengjianXInternals = {
    statusInfoFromLocation,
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

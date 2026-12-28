// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
// FoilPage B 站视频页助手：在 bilibili 播放页提供「下载 / 转写」按钮。
// B 站防盗链需要 Referer，不适合浏览器下载管理器直提；这里只把当前视频页
// canonical URL 交给后台，以 mode=local 走桌面 yt-dlp 下载轨（带 Referer，
// 公开视频免登录）。本脚本不读取任何站点登录凭据。
(function () {
  "use strict";

  // 只在顶层页面运行（iframe 内不注入，与抖音 content.js 一致）。
  if (window.top !== window) return;

  const PLATFORM = "bilibili";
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
  try { globalThis.__shengjianBiliCleanup?.(); } catch { /* ignore */ }
  try {
    document.querySelectorAll?.(".shengjian-bili-host, .shengjian-bili-pill")?.forEach?.((el) => el.remove());
  } catch { /* ignore */ }

  const VIDEO_PATH = /^\/(?:video|bangumi\/play)\/([A-Za-z0-9]+)/;
  const LIST_PATH = /^\/(?:list|medialist\/play)\//;
  const BVID_RE = /\b(BV[0-9A-Za-z]{10})\b/;
  const PILL_CLASS = "shengjian-bili-pill";

  function extractBvidFromText(value) {
    const m = String(value || "").match(BVID_RE);
    return m ? m[1] : "";
  }

  function videoIdFromListDom() {
    // 收藏夹/稍后再看/合集「播放全部」首集刚进入时 URL 可能尚未写入 ?bvid=，
    // 按优先级从 canonical/og:url、当前激活播单项、标题区链接提取当前 BV 号。
    try {
      const canonical = document.querySelector?.('link[rel="canonical"]')?.getAttribute?.("href")
        || document.querySelector?.('meta[property="og:url"]')?.getAttribute?.("content")
        || "";
      const fromMeta = extractBvidFromText(canonical);
      if (fromMeta) return fromMeta;

      const activeSelectors = [
        ".action-list-item.action-list-item-active",
        ".action-list-item[class*='active']",
        "[class*='action-list-item'][class*='active']",
        ".action-list-inner .active",
        ".video-pod__item.active",
        ".playlist-item.active",
        ".list-item.active",
        "[data-key^='BV'].active",
        "[data-bvid].active",
      ];
      for (const selector of activeSelectors) {
        const el = document.querySelector?.(selector);
        if (!el) continue;
        const attrId = extractBvidFromText(
          el.getAttribute?.("data-key") || el.getAttribute?.("data-bvid")
          || el.dataset?.key || el.dataset?.bvid || "",
        );
        if (attrId) return attrId;
        const aidAttr = String(el.getAttribute?.("data-aid") || el.dataset?.aid || "").trim();
        if (/^\d{4,}$/.test(aidAttr)) return `av${aidAttr}`;
        const link = el.querySelector?.('a[href*="/video/BV"]') || (el.matches?.('a[href*="/video/BV"]') ? el : null);
        const linkId = extractBvidFromText(link?.getAttribute?.("href") || link?.href || "");
        if (linkId) return linkId;
      }

      const infoLink = document.querySelector?.(
        '.video-info-container a[href*="/video/BV"], .video-info-title a[href*="/video/BV"], .left-container-under-player a[href*="/video/BV"]',
      );
      if (infoLink) {
        const infoId = extractBvidFromText(infoLink.getAttribute?.("href") || infoLink.href || "");
        if (infoId) return infoId;
      }
    } catch {
      /* ignore DOM probe errors in minimal test sandboxes */
    }
    return "";
  }

  function videoIdFromLocation() {
    const pathname = String(location.pathname || "");
    const m = pathname.match(VIDEO_PATH);
    if (m) return m[1];
    if (LIST_PATH.test(pathname)) {
      try {
        const params = new URLSearchParams(String(location.search || ""));
        const bvid = extractBvidFromText(params.get("bvid") || "");
        if (bvid) return bvid;
        const aid = String(params.get("aid") || params.get("oid") || "").trim();
        if (/^\d{4,}$/.test(aid)) return `av${aid}`;
      } catch {
        /* ignore malformed search */
      }
      return videoIdFromListDom();
    }
    return "";
  }

  function canonicalUrl(videoId) {
    // 普通视频与收藏夹/稍后再看/合集播单中提取到的 BV/av 号统一规范为
    // /video/<id>，确保后端精准下载当前单集而非误拉整个播单。
    if (/^(?:BV[0-9A-Za-z]+|av\d+)$/i.test(String(videoId || "")) || location.pathname.startsWith("/video/")) {
      return `https://www.bilibili.com/video/${videoId}${globalThis.FoilPageContract.biliPartQuery(location.search)}`;
    }
    return `${location.origin}${location.pathname}`;
  }

  function pageTitle() {
    if (LIST_PATH.test(String(location.pathname || ""))) {
      try {
        const heading = document.querySelector?.(
          "h1.video-title, .video-info-title-inner, .video-title, .playlist-video-title",
        );
        const hText = String(heading?.textContent || "").trim();
        if (hText) return hText.slice(0, 240);
      } catch {
        /* fallback to document.title */
      }
    }
    return String(document.title || "")
      .replace(/\s*_哔哩哔哩_bilibili\s*$/u, "")
      .replace(/\s*-\s*哔哩哔哩\s*$/u, "")
      .replace(/\s+$/u, "")
      .trim()
      .slice(0, 240);
  }

  // ---------------------------------------------------------------------------
  // 反馈弹窗（pill）：替代过去的整行横幅。点击按钮后在按钮上方弹出，
  // 下载期间显示平滑爬升的百分比，完成时数字收缩、勾勾划入；点击可关闭。
  // ---------------------------------------------------------------------------

  const {pillStatusFor, pillHoldFor, PILL_HOLD_MS} = globalThis.FoilPageContract;

  const pillTimers = { hide: 0, stall: 0, done: 0, fade: 0, raf: 0 };
  let pillPercentShown = 0;

  function findPill() {
    return document.querySelector(`.${PILL_CLASS}`);
  }

  function findOuterPlayerAnchor(player) {
    // B 站 #playerWrap / .player-wrap 往往带有固定高度和深色底；
    // 绝不把 above-player 或反馈 pill 插进 #playerWrap 内部（会把 #bilibili-player
    // 往下顶出外框，把弹幕条压到点赞/投币栏上），统一挂在最外层包裹框之前。
    if (!player) return null;
    const wrap = player.closest?.("#playerWrap, .player-wrap");
    if (wrap?.parentElement) return wrap;
    return player;
  }

  function pillMount() {
    const floatingHost = document.querySelector('.shengjian-bili-host.fallback-floating');
    if (floatingHost) return floatingHost;
    const player = findPlayerMount();
    if (!player) return null;
    const controls = document.querySelector('.shengjian-bili-host.above-player');
    if (controls) return controls;
    const outer = findOuterPlayerAnchor(player);
    return outer?.parentElement || player.parentElement;
  }

  function ensurePill() {
    let pill = findPill();
    if (pill) return pill;
    const mount = pillMount();
    if (!mount) return null;
    pill = document.createElement("div");
    pill.className = PILL_CLASS;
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
    const player = findPlayerMount();
    const outer = findOuterPlayerAnchor(player);
    if (outer?.parentElement === mount) mount.insertBefore(pill, outer);
    else if (player?.parentElement === mount) mount.insertBefore(pill, player);
    else mount.prepend(pill);
    return pill;
  }

  function clearPillTimers() {
    for (const key of ["hide", "stall", "done", "fade"]) clearTimeout(pillTimers[key]);
    if (pillTimers.raf) cancelAnimationFrame(pillTimers.raf);
    pillTimers.raf = 0;
  }

  function dismissPill() {
    const pill = findPill();
    if (!pill) return;
    clearPillTimers();
    if (pill.contains(document.activeElement)) {
      document.querySelector(".shengjian-bili-button:not(:disabled)")?.focus({ preventScroll: true });
    }
    pill.inert = true;
    pill.classList.add("is-fading");
    pillTimers.fade = setTimeout(() => pill.remove(), 240);
  }

  function armPillHide(ms) {
    clearTimeout(pillTimers.hide);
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
    const pill = ensurePill();
    if (!pill) return;
    clearPillTimers();
    pill.inert = false;
    pill.classList.remove("is-fading", "is-done", "is-percent");
    pill.classList.toggle("is-error", Boolean(options.error));
    const launch = options.launch || (options.error && /FoilPage|未连接|转写失败|下载失败/.test(text));
    pill.classList.toggle("has-launch", Boolean(launch));
    const textEl = pill.querySelector(".sj-text");
    textEl.textContent = String(text || "");
    pill.title = String(options.title || textEl.textContent);
    if (!launch) armPillHide(options.autoHideMs || pillHoldFor(text, options.error ? "error" : "text"));
  }

  function tweenPillPercent(target, duration, onDone) {
    const pill = findPill();
    if (!pill) return;
    const valueEl = pill.querySelector(".sj-num b");
    if (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      valueEl.textContent = String(target);
      pillPercentShown = target;
      onDone?.();
      return;
    }
    const from = pillPercentShown;
    const start = performance.now();
    if (pillTimers.raf) cancelAnimationFrame(pillTimers.raf);
    const step = (now) => {
      const t = Math.min(1, (now - start) / duration);
      const eased = 1 - Math.pow(1 - t, 3);
      const value = Math.round(from + (target - from) * eased);
      valueEl.textContent = String(value);
      pillPercentShown = value;
      if (t < 1) {
        pillTimers.raf = requestAnimationFrame(step);
      } else {
        pillTimers.raf = 0;
        onDone?.();
      }
    };
    pillTimers.raf = requestAnimationFrame(step);
  }

  function showPillPercent(target, message) {
    const pill = ensurePill();
    if (!pill) return;
    clearPillTimers();
    pill.inert = false;
    pill.classList.remove("is-fading", "is-done", "is-error", "has-launch");
    pill.classList.add("is-percent");
    pill.querySelector(".sj-text").textContent = "";
    globalThis.FoilPageActions?.setProgress(pill, target, message);
    tweenPillPercent(target, 480);
    // 进度消息停更（页面后台/任务卡住）时安静淡出，不常驻遮挡。
    clearTimeout(pillTimers.stall);
    pillTimers.stall = setTimeout(dismissPill, 60000);
  }

  function showPillDone(message = "下载成功") {
    const pill = ensurePill();
    if (!pill) return;
    const finish = () => {
      pill.inert = false;
      pill.classList.remove("is-error", "has-launch", "is-fading");
      pill.classList.add("is-percent", "is-done");
      pill.title = String(message);
      pill.querySelector('.sj-text').textContent = String(message);
      armPillHide(PILL_HOLD_MS.done);
    };
    if (pill.classList.contains("is-percent")) {
      // 先把数字补满到 100，再让它收缩成勾。
      clearPillTimers();
      tweenPillPercent(100, 240, finish);
    } else {
      clearPillTimers();
      pillPercentShown = 100;
      const valueEl = pill.querySelector(".sj-num b");
      if (valueEl) valueEl.textContent = "100";
      finish();
    }
  }

  function applyPillStatus(message, error = false) {
    const status = pillStatusFor(message, error);
    if (globalThis.FoilPageActions?.showTaskReceipt?.(message, status)) {
      const previous = findPill();
      if (previous && !previous.classList.contains("is-hidden") && !previous.inert) dismissPill();
      return;
    }
    if (status.mode === "done") showPillDone(message);
    else if (status.mode === "percent") showPillPercent(status.percent, message);
    else showPillText(status.text, { error: status.mode === "error", title: message });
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
    button.className = "shengjian-bili-button";
    button.title = action === "download" ? "用 FoilPage 下载当前视频" : "用 FoilPage 下载并转写当前视频";
    button.setAttribute?.("aria-label", button.title);
    button.dataset.shengjianAction = action;
    const icon = document.createElement("span");
    icon.className = "shengjian-bili-glyph";
    button.dataset.foilpage = action;
    globalThis.FoilPageActions?.drawIcon(icon, action);
    const text = document.createElement("span");
    text.setAttribute?.("aria-live", "polite");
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
    const siblings = Array.from(document.querySelectorAll?.(".shengjian-bili-button") || [button]);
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
        if (canonicalUrl(videoIdFromLocation()) !== targetUrl) return;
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
    sendRuntimeMessage({ type: "shengjian-check-existing", url: targetUrl, action }, async (check) => {
      if (canonicalUrl(videoIdFromLocation()) !== targetUrl) { restore(); return; }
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
        if (disposed || !button.isConnected || canonicalUrl(videoIdFromLocation()) !== targetUrl) { restore(); return; }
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

  function findPlayerMount() {
    // 按精确优先级查找播放器本体容器：绝不能把外层 .player-wrap 与
    // #bilibili-player 放进同一次 querySelectorAll（DOM 文档序会先命中祖先
    // .player-wrap，导致按钮错位到播放器外框之上）。
    const selectorGroups = [
      "#bilibili-player, #bilibiliPlayer",
      "#playerWrap, .bpx-player-container",
      ".player-wrap",
    ];
    for (const selector of selectorGroups) {
      const candidates = Array.from(document.querySelectorAll(selector));
      const visible = candidates.find((el) => {
        const rect = el.getBoundingClientRect?.();
        return rect && rect.width > 300 && rect.height > 160;
      });
      if (visible) return visible;
    }
    return document.querySelector("#bilibili-player, #bilibiliPlayer, #playerWrap, .bpx-player-container, .player-wrap");
  }

  function collectOccupiedIntervals(bottom, left, right, host) {
    const obstacles = [];
    const pushRect = (r) => {
      if (r && r.width > 1 && r.height > 1) obstacles.push([r.left, r.right]);
    };
    const isRendered = (el) => {
      if (!el || el === host) return false;
      try {
        const cs = typeof getComputedStyle === "function" ? getComputedStyle(el) : null;
        if (cs && cs.display === "none") return false;
      } catch { /* ignore */ }
      return true;
    };
    const collectGroup = (group) => {
      if (!isRendered(group)) return;
      pushRect(group.getBoundingClientRect?.());
      const sub = Array.from(group.children || []);
      for (const child of sub) {
        if (!isRendered(child)) continue;
        pushRect(child.getBoundingClientRect?.());
      }
    };
    const collectObstacleSubtree = (node, depth = 0) => {
      if (!isRendered(node) || depth > 4) return;
      const r = node.getBoundingClientRect?.();
      if (!r || r.width <= 1 || r.height <= 1) return;
      const children = Array.from(node.children || []);
      if (!children.length) {
        // 仅空白占位节点不视为障碍；带文本或表单/按钮控件才计入占用区间。
        const tag = String(node.tagName || "").toUpperCase();
        const text = String(node.textContent || "").trim();
        if (text || ["INPUT", "BUTTON", "SVG", "CANVAS", "IMG", "A", "SELECT", "TEXTAREA"].includes(tag)) {
          obstacles.push([r.left, r.right]);
        }
        return;
      }
      for (const child of children) collectObstacleSubtree(child, depth + 1);
    };
    collectGroup(left);
    collectGroup(right);
    for (const child of Array.from(bottom?.children || [])) {
      if (child === left || child === right || child === host) continue;
      collectObstacleSubtree(child, 0);
    }
    obstacles.sort((a, b) => a[0] - b[0]);
    const merged = [];
    for (const interval of obstacles) {
      if (!merged.length || interval[0] > merged[merged.length - 1][1]) {
        merged.push([interval[0], interval[1]]);
      } else {
        merged[merged.length - 1][1] = Math.max(merged[merged.length - 1][1], interval[1]);
      }
    }
    return merged;
  }

  function findBottomFreeSlot(bottom, left, right, host) {
    if (!bottom || !left || !right) return null;
    const bottomStyle = typeof getComputedStyle === "function" ? getComputedStyle(bottom) : null;
    // B 站原生控件栏自动隐藏时会切换 visibility:hidden；这里只排除 display:none，
    // 让按钮随原生底栏自然显隐，不再在鼠标移出时跳出到播放器上方或页面角落。
    if (bottomStyle && bottomStyle.display === "none") return null;
    const br = bottom.getBoundingClientRect?.();
    const lr = left.getBoundingClientRect?.();
    const rr = right.getBoundingClientRect?.();
    if (!br || !lr || !rr) return null;
    // 拦截尚未完成布局的 0 高度/0 宽度瞬态（如 B 站水合首帧）。
    if (br.width <= 0 || br.height < 27 || lr.width <= 0 || rr.width <= 0) return null;
    // 两个固定宽度的操作和中间 4px 间隔。不能用当前形态的宽度判断下一档，
    // 否则图标、文字及外置行会在同一空隙反复切换。
    const fullWidth = 2 * 60 + 4;
    const compactWidth = 2 * 28 + 4;
    const pad = 8;
    const minLeft = Math.max(0, br.left) + pad;
    const maxRight = Math.min(window.innerWidth || br.right, br.right) - pad;
    const occupied = collectOccupiedIntervals(bottom, left, right, host);
    let cursor = minLeft;
    let best = null;
    // 优先保留文字，同档选最靠右的一处。末端边界参与同一轮空隙判断。
    occupied.push([maxRight + pad, maxRight + pad]);
    for (const [oLeft, oRight] of occupied) {
      const gapEnd = Math.min(maxRight, oLeft - pad);
      const space = gapEnd - cursor;
      if (space >= fullWidth || (space >= compactWidth && (!best || best.compact))) {
        best = { rightOffset: br.right - gapEnd, compact: space < fullWidth, bottomStyle };
      }
      cursor = Math.max(cursor, oRight + pad);
    }
    return best;
  }

  let resizeObserver = null;
  let observedTargets = [];
  function observePlayerLayout(player, bottom, left, right) {
    if (typeof ResizeObserver !== "function") return;
    // 画质、时长和弹幕框都可能在播放器尺寸不变时挤占中间空位。
    const center = bottom?.querySelectorAll?.(".bpx-player-control-bottom-center, input, textarea") || [];
    const targets = [player, bottom, left, right, ...center].filter(Boolean);
    if (targets.length === observedTargets.length && targets.every((t, i) => t === observedTargets[i])) return;
    resizeObserver?.disconnect?.();
    observedTargets = targets;
    if (!targets.length) return;
    resizeObserver = new ResizeObserver(() => queueCheck());
    for (const target of targets) {
      try { resizeObserver.observe(target); } catch { /* ignore */ }
    }
  }

  function ensureControls() {
    const videoId = videoIdFromLocation();
    if (!videoId) { globalThis.FoilPageActions?.clearLibrary?.(); return false; }
    const player = findPlayerMount();
    let host = document.querySelector(".shengjian-bili-host");
    if (!host) {
      host = document.createElement("div");
      host.className = "shengjian-bili-host";
    }
    const targetUrl = canonicalUrl(videoId);
    globalThis.FoilPageActions?.watchLibrary?.(host, targetUrl, () => canonicalUrl(videoIdFromLocation()) === targetUrl);
    if (!host.querySelector?.(".shengjian-bili-button[data-shengjian-action='download']")) {
      host.append?.(makeButton("download", "下载"));
    }
    if (!host.querySelector?.(".shengjian-bili-button[data-shengjian-action='transcribe']")) {
      host.append?.(makeButton("transcribe", "转写"));
    }
    const pill = findPill();
    if (!player?.parentElement) {
      // 播放器容器尚未挂载或结构改版时，在视频/播单页保留固定浮动入口，
      // 播放器就绪后下一次同步会自动迁回原位。
      const body = document.body || document.documentElement;
      if (!body) return false;
      if (host.parentElement !== body) body.append?.(host);
      host.className = "shengjian-bili-host fallback-floating";
      host.style?.removeProperty?.("left");
      host.style?.removeProperty?.("right");
      host.style?.removeProperty?.("width");
      host.style?.removeProperty?.("margin-left");
      return true;
    }
    const outerAnchor = findOuterPlayerAnchor(player);
    const outerMount = outerAnchor?.parentElement || player.parentElement;
    const bottom = player.querySelector(".bpx-player-control-bottom");
    const left = bottom?.querySelector(".bpx-player-control-bottom-left");
    const right = bottom?.querySelector(".bpx-player-control-bottom-right");
    observePlayerLayout(player, bottom, left, right);
    const slot = findBottomFreeSlot(bottom, left, right, host);
    if (slot) {
      if (pill?.parentElement === host && outerMount) outerMount.insertBefore(pill, outerAnchor);
      if (host.parentElement !== bottom) bottom.insertBefore(host, right.parentElement === bottom ? right : null);
      host.className = slot.compact ? "shengjian-bili-host in-controls fp-compact" : "shengjian-bili-host in-controls";
      host.style.removeProperty("width");
      host.style.removeProperty("margin-left");
      host.style.removeProperty("left");
      if (slot.bottomStyle?.position === "static") bottom.style.position = "relative";
      host.style.right = slot.rightOffset + "px";
      return true;
    }
    if (host.parentElement !== outerMount || host.nextElementSibling !== outerAnchor) outerMount.insertBefore(host, outerAnchor);
    if (pill?.parentElement === outerMount || pill?.parentElement === player.parentElement) host.prepend(pill);
    host.className = "shengjian-bili-host above-player";
    host.style.removeProperty("left");
    host.style.removeProperty("right");
    const rect = player.getBoundingClientRect();
    const parentRect = outerMount.getBoundingClientRect();
    const inset = parseFloat(getComputedStyle(outerMount).paddingLeft) || 0;
    if (rect.width > 0) {
      host.style.setProperty("width", Math.round(rect.width) + "px", "important");
      host.style.setProperty("margin-left", Math.max(0, Math.round(rect.left - parentRect.left - inset)) + "px", "important");
    } else {
      host.style.removeProperty("width");
      host.style.removeProperty("margin-left");
    }
    // 仅在播放器可见且 above-player 确实被父容器 overflow/高度压扁成不可见时，
    // 才降级到页面级浮动位；绝不对 in-controls 触发误降级。
    try {
      const bodyW = document.body?.getBoundingClientRect?.().width || 0;
      const playerOnScreen = rect && rect.width >= 160 && rect.height >= 120
        && rect.bottom > 0 && rect.top < (window.innerHeight || 9999);
      if (bodyW > 0 && playerOnScreen) {
        const hr = host.getBoundingClientRect();
        if (hr.width < 16 || hr.height < 12) {
          const body = document.body || document.documentElement;
          if (body && host.parentElement !== body) body.append(host);
          host.className = "shengjian-bili-host fallback-floating";
          host.style.removeProperty("left");
          host.style.removeProperty("right");
          host.style.removeProperty("width");
          host.style.removeProperty("margin-left");
        }
      }
    } catch { /* ignore in test sandboxes without layout */ }
    return true;
  }

  // B 站是 SPA：路径与播单查询参数（如 /list/ml... 切 ?bvid=）变化后均重新挂载。
  let feedbackRevision = 0;
  let restoredVideoId = "";
  function restoreTaskFeedback() {
    const videoId = videoIdFromLocation();
    if (!videoId) return;
    const targetUrl = canonicalUrl(videoId);
    if (targetUrl === restoredVideoId) return;
    restoredVideoId = targetUrl;
    const revision = ++feedbackRevision;
    sendRuntimeMessage({type:"shengjian-task-state",url:targetUrl}, response => {
      if (revision !== feedbackRevision || canonicalUrl(videoIdFromLocation()) !== targetUrl || !response?.job) return;
      const job = response.job;
      if (job.status === "done") return; // Only a verified desktop asset can restore a saved indicator.
      else if (job.status === "failed") showPillText(job.download_complete ? "转写失败，请在 FoilPage 查看" : "下载失败，请在 FoilPage 查看",{error:true});
      else if (job.status === "cancelled") showPillText("任务已取消");
      else if (job.queued || job.waiting_connection) showPillText("任务已保留，等待 FoilPage 连接", { launch: true });
      else if (job.status === "transcribing") applyPillStatus("正在转写");
      else applyPillStatus(globalThis.FoilPageContract.progressLabelFor(job));
    });
  }
  let lastKey = `${location.pathname || ""}${location.search || ""}|${videoIdFromLocation()}`;
  let checkScheduled = false;
  let checkTimer = null;
  let observer = null;
  const teardown = () => {
    if (disposed) return;
    pendingSubmit?.restore?.();
    globalThis.FoilPageActions?.clearLibrary?.();
    disposed = true;
    clearPillTimers();
    if (checkTimer != null) clearInterval(checkTimer);
    observer?.disconnect?.();
    resizeObserver?.disconnect?.();
    globalThis.FoilPageActions?.closeConfirmDialogs?.();
    observedTargets = [];
    window.removeEventListener?.("popstate", queueCheck);
    window.removeEventListener?.("hashchange", queueCheck);
    window.removeEventListener?.("pageshow", queueCheck);
    window.removeEventListener?.("resize", queueCheck);
    document.removeEventListener?.("visibilitychange", onVisibilityChange);
    chrome.runtime?.onMessage?.removeListener?.(onRuntimeMessage);
    if (activeTeardowns[PLATFORM] === teardown) delete activeTeardowns[PLATFORM];
    if (globalThis.__shengjianBiliCleanup === teardown) delete globalThis.__shengjianBiliCleanup;
  };
  const check = () => {
    checkScheduled = false;
    if (disposed || isContextInvalidated()) { teardown(); return; }
    const currentId = videoIdFromLocation();
    // Ignore transient tracking query changes (spm_id_from / vd_source / t) while preserving ?p=N part switches.
    const key = currentId ? canonicalUrl(currentId) : (location.pathname || "");
    if (key !== lastKey) {
      lastKey = key;
      pendingSubmit?.restore?.();
      restoredVideoId = "";
      pillPercentShown = null;
      clearPillTimers();
      globalThis.FoilPageActions?.closeConfirmDialogs?.();
      document.querySelectorAll(".shengjian-bili-host, .shengjian-bili-pill").forEach((el) => el.remove());
    }
    if (!ensureControls()) {
      document.querySelectorAll(".shengjian-bili-host").forEach((el) => el.remove());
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
  const onVisibilityChange = () => {
    if (!document.hidden) queueCheck();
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
  checkTimer = setInterval(check, 1000);
  observer = new MutationObserver(queueCheck);
  observer.observe(document.documentElement, {
    childList: true,
    subtree: true,
  });
  window.addEventListener("popstate", queueCheck, { passive: true });
  window.addEventListener("hashchange", queueCheck, { passive: true });
  window.addEventListener("pageshow", queueCheck, { passive: true });
  window.addEventListener("resize", queueCheck, { passive: true });
  document.addEventListener?.("visibilitychange", onVisibilityChange, { passive: true });
  chrome.runtime.onMessage.addListener(onRuntimeMessage);
  activeTeardowns[PLATFORM] = teardown;
  globalThis.__shengjianBiliCleanup = teardown;

  // Test/diagnostics hook（与 content.js 一致，Node vm 可用）。
  globalThis.__shengjianBiliInternals = {
    videoIdFromLocation,
    canonicalUrl,
    pageTitle,
    ensureControls,
    findOuterPlayerAnchor,
    pillStatusFor,
    applyPillStatus,
    dismissPill,
    pillHoldFor,
  };
})();

// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
(function () {
  "use strict";

  if (window.top !== window) return;

  const PLATFORM = "douyin";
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
  try { globalThis.__shengjianDouyinCleanup?.(); } catch { /* ignore */ }
  try {
    document.querySelectorAll?.(".shengjian-player-control, .shengjian-feedback-host")?.forEach?.((el) => el.remove());
  } catch { /* ignore */ }

  const CONTROL_CLASS = "shengjian-player-control";
  const EXTENSION_VERSION = "0.4.1";
  const CAPTURE_RETRY_GUIDE = "若这次未完成：留在当前抖音视频页，按 F5 刷新；等待视频画面加载后，再点「下载」。";
  const captureRetryGuides = new Map();
  let syncQueued = false;

  function rememberCaptureRetryGuide(videoId) {
    const id = String(videoId || "");
    if (!id) return;
    const now = Date.now();
    for (const [key, expiresAt] of captureRetryGuides) {
      if (expiresAt <= now) captureRetryGuides.delete(key);
    }
    captureRetryGuides.set(id, now + 10 * 60 * 1000);
    while (captureRetryGuides.size > 32) captureRetryGuides.delete(captureRetryGuides.keys().next().value);
  }

  function decorateCaptureRetryNotice(message, videoId, stage) {
    const id = String(videoId || "");
    const expiresAt = captureRetryGuides.get(id);
    if (!id || !expiresAt) return String(message || "");
    if (expiresAt <= Date.now()) {
      captureRetryGuides.delete(id);
      return String(message || "");
    }
    if (stage === "download") {
      captureRetryGuides.delete(id);
      return String(message || "");
    }
    if (stage !== "failure") return String(message || "");
    captureRetryGuides.delete(id);
    return `${String(message || "下载未成功")}（${CAPTURE_RETRY_GUIDE}）`;
  }

  function mainWorldStatus() {
    // MAIN 在 document_start 写 dataset；MV3 自更新后旧页常无标记或版本不一致。
    const dataset = (document.documentElement && document.documentElement.dataset) || {};
    const version = String(dataset.shengjianMain || "");
    return {
      present: Boolean(version),
      version,
      current: EXTENSION_VERSION,
      stale: Boolean(version) && version !== EXTENSION_VERSION,
      apiRequests: readMainCount(dataset.shengjianMainApiRequests),
      apiResponses: readMainCount(dataset.shengjianMainApiResponses),
      jsonResponses: readMainCount(dataset.shengjianMainJsonResponses),
      jsonFailures: readMainCount(dataset.shengjianMainJsonFailures),
      mediaItems: readMainCount(dataset.shengjianMainMediaItems),
      awemeNodes: readMainCount(dataset.shengjianMainAwemeNodes),
      videoNodes: readMainCount(dataset.shengjianMainVideoNodes),
      playAddrNodes: readMainCount(dataset.shengjianMainPlayAddrNodes),
      urlCandidates: readMainCount(dataset.shengjianMainUrlCandidates),
      httpsCandidates: readMainCount(dataset.shengjianMainHttpsCandidates),
      allowedUrls: readMainCount(dataset.shengjianMainAllowedUrls),
      coverNodes: readMainCount(dataset.shengjianMainCoverNodes),
      coverAccepted: readMainCount(dataset.shengjianMainCoverAccepted),
    };
  }

  function readMainCount(value) {
    const parsed = Number(value || 0);
    return Number.isFinite(parsed) ? Math.max(0, Math.min(1000000, Math.floor(parsed))) : 0;
  }

  function gateReason(status, capture = {}) {
    if (!status.present) {
      return "main_world_missing";
    }
    if (status.stale) {
      return "extension_stale";
    }
    if (status.mediaItems > 0 && !capture.targetCaptured) return "captured_video_mismatch";
    if (status.apiRequests > 0 && status.apiResponses === 0) return "detail_response_unavailable";
    if (status.apiResponses > 0 && status.jsonResponses === 0 && status.jsonFailures > 0) return "detail_response_invalid_json";
    if (status.jsonResponses > 0 && status.awemeNodes === 0) return "detail_payload_unrecognized";
    if (status.urlCandidates > 0 && status.allowedUrls === 0) return "detail_media_url_rejected";
    if (status.apiResponses > 0 && status.mediaItems === 0) return "detail_response_without_media";
    if (status.apiRequests === 0) return "detail_request_not_seen";
    return "player_url_not_ready";
  }

  function gateMessage(status = mainWorldStatus(), capture = {}) {
    switch (gateReason(status, capture)) {
      case "main_world_missing":
        return "抖音采集脚本未加载；请刷新当前页面后重试";
      case "extension_stale":
        return `扩展已更新到 ${status.current}，当前页面仍在使用旧脚本；请刷新页面后重试`;
      case "captured_video_mismatch":
        return "抖音已返回播放信息，但未匹配当前视频；请重新打开该视频并等待播放稳定后重试";
      case "detail_response_invalid_json":
        return "抖音详情响应无法解析；本次采集已记录，请刷新页面并播放视频后重试";
      case "detail_payload_unrecognized":
        return "抖音已返回详情，但响应结构未被识别；诊断数据已记录，需要更新媒体解析适配";
      case "detail_media_url_rejected":
        return "抖音已返回媒体地址候选，但当前格式未被接受；诊断数据已记录，需要更新地址规则";
      case "detail_response_without_media":
        return "详情响应中暂未找到可用播放地址；请让当前视频播放 2 秒后重试，本次采集已记录";
      case "detail_response_unavailable":
        return "已观察到抖音详情请求，但响应未能读取；本次采集已记录，请刷新页面后重试";
      case "detail_request_not_seen":
        return "采集脚本已加载，但未观察到当前视频详情请求；请在视频详情页播放 2 秒后重试";
      default:
        return "播放器暂未提供可用视频地址；本次采集已记录，请播放 2 秒后重试";
    }
  }

  function cleanTitle(value) {
    return String(value || "")
      .replace(/\s*展开\s*$/u, "")
      .replace(/\s+/gu, " ")
      .trim()
      .slice(0, 240);
  }

  function activeFeedRoot() {
    const roots = Array.from(document.querySelectorAll('[data-e2e="feed-active-video"]'));
    const visible = roots.filter(isVisible);
    const candidates = visible.length ? visible : roots;
    return candidates.sort((left, right) => feedScore(right) - feedScore(left))[0] || null;
  }

  function isVisible(element) {
    const rect = element.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0
      && rect.bottom > 0 && rect.top < window.innerHeight;
  }

  function feedScore(root) {
    const rect = root.getBoundingClientRect();
    const center = Math.abs((rect.top + rect.bottom) / 2 - window.innerHeight / 2);
    const video = root.querySelector("video");
    let score = Math.max(0, rect.width) * Math.max(0, rect.height) - center * 20;
    if (video && !video.paused && video.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA) score += 10_000_000;
    if (root.getAttribute("data-e2e-vid")) score += 100_000;
    return score;
  }

  function visibleVideo() {
    const vw = window.innerWidth || 9999;
    const vh = window.innerHeight || 9999;
    const all = Array.from(document.querySelectorAll("video")).filter((element) => {
      const rect = element.getBoundingClientRect();
      return rect.width > 160 && rect.height > 120 && rect.bottom > 0 && rect.top < vh;
    });
    const substantiallyVisible = all.filter((element) => {
      const rect = element.getBoundingClientRect();
      const visW = Math.min(rect.right, vw) - Math.max(rect.left, 0);
      const visH = Math.min(rect.bottom, vh) - Math.max(rect.top, 0);
      return visW > 120 && visH > 120;
    });
    const candidates = substantiallyVisible.length ? substantiallyVisible : all;
    return candidates.sort((left, right) => videoScore(right) - videoScore(left))[0] || null;
  }

  function videoScore(video) {
    const rect = video.getBoundingClientRect();
    const visibleWidth = Math.max(0, Math.min(rect.right, window.innerWidth) - Math.max(rect.left, 0));
    const visibleHeight = Math.max(0, Math.min(rect.bottom, window.innerHeight) - Math.max(rect.top, 0));
    let score = visibleWidth * visibleHeight;
    if (!video.paused && video.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA) score += 10_000_000;
    if (video.closest('[data-e2e="feed-active-video"]')) score += 5_000_000;
    return score;
  }

  function visibleVideoIdLink(scope) {
    const links = Array.from(scope.querySelectorAll?.('a[href*="/video/"]') || []);
    const visible = links.find((link) => {
      const rect = link.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0 && rect.bottom > 0 && rect.top < window.innerHeight;
    });
    return visible?.getAttribute("href")?.match(/\/video\/(\d{10,24})/)?.[1] || "";
  }

  function feedVideoId(root) {
    if (!root) return "";
    return root.getAttribute("data-e2e-vid")
      || root.querySelector('[data-e2e-vid]')?.getAttribute("data-e2e-vid")
      || visibleVideoIdLink(root);
  }

  function activeVideo() {
    const direct = location.pathname.match(/\/(?:video|share\/video|note|share\/note)\/(\d{10,24})/)
      // 收藏夹弹窗形态：/user/self?...&modal_id=<aweme_id>&showTab=favorite_collection
      // 路径里没有 /video/<id>，视频号只能从 modal_id 取（先生按「先收藏」
      // 指引操作后必经此形态，识别缺失即守门拦截）。/note/ 是图集（TASK-8.18）。
      || (location.search || "").match(/[?&]modal_id=(\d{10,24})/)
      || undefined;
    const explicitId = direct?.[1] || "";
    const active = activeFeedRoot();
    const activeId = feedVideoId(active);
    // 在收藏夹弹窗里，底层信息流仍可能保留一个“活跃视频”。URL 上的
    // video/modal_id 是用户实际选中的目标，不能被底层视频编号覆盖；若
    // 编号冲突，也绝不能把底层播放器的签名地址交给弹窗目标。
    const activeMatchesTarget = !explicitId || !activeId || activeId === explicitId;
    const mediaRoot = activeMatchesTarget ? active : null;
    const playerVideo = mediaRoot?.querySelector("video") || (activeMatchesTarget ? visibleVideo() : null);
    // Feed 容器的 data-e2e 值随改版变动（feed-active-video / feed-video / …），
    // 直接沿祖先链找带 data-e2e-vid 的节点最稳——id 属性本身从未变过。
    const root = mediaRoot
      || playerVideo?.closest('[data-e2e="feed-active-video"], [data-e2e="feed-video"], [data-e2e-vid]')
      || playerVideo?.parentElement
      || null;
    const nearbyId = feedVideoId(root) || visibleVideoIdLink(root || document);
    const videoId = explicitId || nearbyId;
    const desc = root?.querySelector('[data-e2e="video-desc"]')
      || Array.from(document.querySelectorAll('[data-e2e="video-desc"]')).find(isVisible);
    const title = cleanTitle(desc?.textContent)
      || cleanTitle(document.title.replace(/\s*-\s*抖音.*$/u, ""));
    return {
      root,
      videoId: /^\d{10,24}$/.test(videoId) ? videoId : "",
      title,
      playerMatchesTarget: activeMatchesTarget,
    };
  }

  // 主机白名单来自 douyin-hosts.js（两个世界共享的单一事实源）。
  const _hosts = globalThis.SHENGJIAN_DOUYIN_HOSTS;
  const DOUYIN_CDN_HOST_SUFFIXES = _hosts.cdnSuffixes;
  const DOUYIN_PLAY_HOST_SUFFIXES = _hosts.playSuffixes;
  const DOUYIN_PLAY_PATH = new RegExp(_hosts.playPathSource, _hosts.playPathFlags);

  function isDouyinMediaHint(value) {
    try {
      const parsed = new URL(value);
      if (parsed.protocol !== "https:") return false;
      const host = parsed.hostname.toLowerCase();
      // 与 MAIN 世界捕获口径一致：.m3u8 主清单放行（桌面端走 yt-dlp 分片
      // 下载）；分片本体与图片/配置仍拒绝。
      if (/(?:\.jpg|\.jpeg|\.png|\.gif|\.webp|\.json|\.js|\.css|\.mpd|\.ts|\.m4s)(?:$|\?)/i.test(parsed.pathname)) {
        return false;
      }
      if (DOUYIN_CDN_HOST_SUFFIXES.some((suffix) => host === suffix || host.endsWith(`.${suffix}`))) {
        return true;
      }
      if (
        host === "douyin.com" || host.endsWith(".douyin.com")
        || DOUYIN_PLAY_HOST_SUFFIXES.some((suffix) => host === suffix || host.endsWith(`.${suffix}`))
      ) {
        return DOUYIN_PLAY_PATH.test(`${parsed.pathname}${parsed.search}`);
      }
      return false;
    } catch {
      return false;
    }
  }

  function activeMediaUrl(active = activeVideo()) {
    if (active.playerMatchesTarget === false) return "";
    const video = active.root?.querySelector("video") || visibleVideo();
    const candidates = [];
    const direct = video?.currentSrc || video?.src || "";
    if (direct) candidates.push(direct);
    if (video) {
      for (const source of video.querySelectorAll("source")) {
        const src = source.src || source.getAttribute("src") || "";
        if (src) candidates.push(src);
      }
    }
    for (const candidate of candidates) {
      if (isDouyinMediaHint(candidate)) return candidate;
    }
    return "";
  }

  // 页面 SSR 标记自带可直提的播放地址（合成 MP4 与带 target=<视频id> 的
  // /aweme/v1/play/ 链接），但播放器水合后会把这份标记换掉——长视频切换到
  // blob 分轨流后，实时 DOM 里可能什么都不剩。于是在标记还在时就记下来，
  // 提交时复用；带 target= 的地址可精确归属到视频，未绑定的只在详情页
  // （整页只有一个视频）兜底使用，信息流里预加载会使其归属不可信。
  // 有效期 2 小时（2026-10-14 实机：长会话页面回看早前视频时 10 分钟
  // TTL 让采集数据过早过期，目标落入 resolver 又被平台校验拦截）。
  // 直链签名通常数小时内有效；即便个别过期，下载失败仍走既有回退。
  const CAPTURE_TTL_MS = 120 * 60 * 1000;
  // 签名新鲜度分层（先生 2026-11-18 风控波复盘）：CDN 签名实际时效是分钟
  // 级，2 小时档案里的旧签名大概率已死。≤FRESH_HINT_MS 视为新鲜优先使
  // 用；>STALE_HINT_DEMOTE_MS 降到队尾只做兜底；提交时最新候选过龄则先
  // 请求主世界刷新（页面自己的 detail 请求重放，拿全新签名）。
  const FRESH_HINT_MS = 3 * 60 * 1000;
  const STALE_HINT_DEMOTE_MS = 10 * 60 * 1000;
  const MAX_TRACKED_TARGETS = 20;
  // 隔离侧维持 3：新快照替换旧 rendition 是既有契约（测试与实机取证都
  // 按此语义）；候选面扩大放在 MAIN 档案（MAX_ARCHIVE_CANDIDATES），配
  // 合刷新链路回灌，提交侧仍以新鲜度优先取前几条。
  const MAX_CAPTURED_PROGRESSIVE = 3;
  const MAX_CAPTURED_HLS = 1;
  const MAX_PERFORMANCE_ENTRIES = 240;
  const capturedByTarget = new Map();
  let latestUnboundCapture = { url: "", at: 0 };
  let performanceScanIndex = 0;

  function captureTargetId(url) {
    try {
      const target = new URL(url).searchParams.get("target") || "";
      return /^\d{10,24}$/.test(target) ? target : "";
    } catch {
      return "";
    }
  }

  function rankMediaHint(value) {
    if (!isDouyinMediaHint(value)) return 0;
    if (/\.m3u8(?:$|\?)/i.test(value)) return 1;
    try {
      const parsed = new URL(value);
      const host = parsed.hostname.toLowerCase();
      const isCdn = DOUYIN_CDN_HOST_SUFFIXES.some(
        (suffix) => host === suffix || host.endsWith(`.${suffix}`)
      );
      const isPlay = DOUYIN_PLAY_PATH.test(`${parsed.pathname}${parsed.search}`);
      if (isCdn && !isPlay) return 3;
      return 2;
    } catch {
      return 2;
    }
  }

  function mediaHintIdentity(value) {
    try {
      const parsed = new URL(value);
      return `${parsed.origin}${parsed.pathname}`;
    } catch {
      return value;
    }
  }

  // TASK-8.17 封面：与 MAIN 世界钩子、桌面 engine.downloader 同源的抖音
  // 图片 CDN 白名单——封面地址只进这个域，不与媒体直链混用。
  const COVER_HOST_SUFFIXES = ["douyinpic.com", "byteimg.com", "pstatp.com"];
  function isDouyinCoverUrl(value) {
    const raw = String(value || "");
    if (!raw || raw.length > 4096) return false;
    try {
      const parsed = new URL(raw.startsWith("//") ? `https:${raw}` : raw);
      if (parsed.protocol !== "https:") return false;
      const host = parsed.hostname.toLowerCase();
      return COVER_HOST_SUFFIXES.some((suffix) => host === suffix || host.endsWith(`.${suffix}`));
    } catch {
      return false;
    }
  }

  function rememberCover(videoId, coverUrl, now = Date.now()) {
    if (!/^\d{10,24}$/.test(videoId) || !isDouyinCoverUrl(coverUrl)) return;
    const existing = capturedByTarget.get(videoId);
    if (existing) {
      if (existing.coverUrl !== coverUrl || now - (existing.coverAt || 0) > CAPTURE_TTL_MS) {
        existing.coverUrl = coverUrl;
        existing.coverAt = now;
      }
      return;
    }
    capturedByTarget.set(videoId, {
      url: "", at: now, playUrl: "", playAt: 0, candidates: [],
      coverUrl, coverAt: now,
    });
  }

  function coverUrlFor(videoId) {
    const hit = capturedByTarget.get(String(videoId || ""));
    if (!hit || !hit.coverUrl) return "";
    return Date.now() - (hit.coverAt || 0) <= CAPTURE_TTL_MS ? hit.coverUrl : "";
  }

  // TASK-8.18 图集档案：每图 {urls:[候选…]}，候选已由 MAIN 世界按配置
  // 白名单/水印排序收窄；这里再做一道固定图片域复核（与桌面校验同口径）。
  function rememberGallery(videoId, images, now = Date.now(), minimumCount = 0) {
    if (!/^\d{10,24}$/.test(videoId) || !Array.isArray(images) || !images.length) return;
    const clean = images
      .filter((image) => image && Array.isArray(image.urls) && image.urls.length
        && image.urls.every((url) => isDouyinCoverUrl(url)))
      .slice(0, 60);
    if (clean.length <= minimumCount) return;
    const existing = capturedByTarget.get(videoId);
    if (existing) {
      existing.gallery = clean;
      existing.galleryAt = now;
      return;
    }
    capturedByTarget.set(videoId, {
      url: "", at: now, playUrl: "", playAt: 0, candidates: [],
      coverUrl: "", coverAt: 0, gallery: clean, galleryAt: now,
    });
  }

  function galleryFor(videoId) {
    const hit = capturedByTarget.get(String(videoId || ""));
    if (!hit || !Array.isArray(hit.gallery) || !hit.gallery.length) return null;
    return Date.now() - (hit.galleryAt || 0) <= CAPTURE_TTL_MS ? hit.gallery : null;
  }

  // TASK-8.18：从 chrome.storage 读 8.16 热切换配置并中继给 MAIN 钩子
  // （nonce 握手同捕获消息；storage 不可用或形状缺失时 MAIN 保持默认禁用）。
  function relayGalleryConfig() {
    try {
      chrome.storage.local.get("shengjianClientConfig", (stored) => {
        const entry = stored?.shengjianClientConfig;
        const flags = entry?.config?.flags || {};
        const gallery = entry?.config?.douyin_gallery || {};
        const nonce = String(document.documentElement?.dataset?.shengjianMainNonce || "");
        if (!nonce) return;
        window.postMessage({
          source: "shengjian-client-config",
          nonce,
          config: {
            enabled: flags.douyin_gallery_enabled === true,
            imagesFieldNames: gallery.images_field_names,
            imageCdnSuffixes: gallery.image_cdn_suffixes,
            watermarkMarkers: gallery.watermark_markers,
            maxImagesPerTask: gallery.max_images_per_task,
          },
        }, window.location.origin);
      });
    } catch { /* MAIN 维持默认禁用 */ }
  }
  relayGalleryConfig();
  try {
    chrome.storage.onChanged?.addListener?.((changes, area) => {
      if (area === "local" && changes.shengjianClientConfig) relayGalleryConfig();
    });
  } catch { /* storage 监听不可用时 MAIN 维持已中继的配置 */ }

  function isPlayEndpointMedia(value) {
    try {
      const parsed = new URL(value);
      const host = parsed.hostname.toLowerCase();
      const isPlayHost = host === "douyin.com" || host.endsWith(".douyin.com")
        || host.endsWith(".snssdk.com") || host.endsWith(".amemv.com");
      return isPlayHost && /\/aweme\/v1\/play|\/video\/play|\/video\/download/i.test(parsed.pathname);
    } catch { return false; }
  }

  function rememberBoundMedia(target, urls, fromMain, observedAt = Date.now()) {
    const now = Date.now();
    const existing = capturedByTarget.get(target);
    const previous = (existing?.candidates || []).filter(entry => now - entry.at < CAPTURE_TTL_MS);
    const candidates = new Map();
    if (!fromMain) {
      for (const entry of previous) candidates.set(mediaHintIdentity(entry.url), entry);
    }
    const hasPlay = existing?.playUrl && now - existing.playAt < CAPTURE_TTL_MS;
    let playUrl = hasPlay ? existing.playUrl : "";
    let playAt = hasPlay ? existing.playAt : 0;
    let newPlay = false;
    let accepted = false;
    for (const url of urls) {
      if (typeof url !== "string" || url.length > 4096) continue;
      const rank = rankMediaHint(url);
      if (!rank) continue;
      const identified = captureTargetId(url);
      if (identified && identified !== target) continue;
      accepted = true;
      if (isPlayEndpointMedia(url)) {
        if (!playUrl || (fromMain && !newPlay)) {
          playUrl = url;
          playAt = observedAt;
          newPlay = true;
        }
      } else {
        const key = mediaHintIdentity(url);
        const known = candidates.get(key);
        // SSR and resource timing may repeatedly expose an older signature.
        if (!known || (!fromMain && !known.fromMain)) {
          candidates.set(key, { url, at: observedAt, rank, fromMain });
        }
      }
    }
    if (!accepted) return;
    if (fromMain) {
      // Preserve the latest complete response's ordering. Older entries only fill free slots.
      for (const entry of previous) {
        const key = mediaHintIdentity(entry.url);
        if (!candidates.has(key)) candidates.set(key, entry);
      }
    }
    const ordered = [...candidates.values()];
    // 组内分层新鲜优先（先生 2026-11-18 风控波）：MAIN（响应观测）条目始
    // 终排在 SSR/资源时序补充之前——SSR 可能反复暴露旧签名，只能补位不
    // 能领衔；同层内越新越好，容量有限时旧签名垫底。
    const byTieredFresh = (left, right) => {
      const tier = value => (value.fromMain ? 1 : 0);
      if (tier(left) !== tier(right)) return tier(right) - tier(left);
      return right.at - left.at;
    };
    const retained = [
      ...ordered.filter((entry) => entry.rank === 3).sort(byTieredFresh).slice(0, MAX_CAPTURED_PROGRESSIVE),
      ...ordered.filter((entry) => entry.rank === 1).sort(byTieredFresh).slice(0, MAX_CAPTURED_HLS),
    ];
    capturedByTarget.set(target, {
      ...existing, url: retained[0]?.url || playUrl, at: now, playUrl, playAt, candidates: retained,
    });
    while (capturedByTarget.size > MAX_TRACKED_TARGETS) {
      const selected = activeVideo().videoId;
      let oldest = "";
      for (const [id, hit] of capturedByTarget) {
        if (id === selected) continue;
        if (!oldest || hit.at < capturedByTarget.get(oldest).at) oldest = id;
      }
      if (!oldest) break;
      capturedByTarget.delete(oldest);
    }
  }

  function rememberCapture(url, boundTarget = "") {
    const target = boundTarget || captureTargetId(url);
    if (target) {
      rememberBoundMedia(target, [url], false);
      return;
    }
    const rank = rankMediaHint(url);
    if (!rank) return;
    if (rankMediaHint(latestUnboundCapture.url) > rank && Date.now() - latestUnboundCapture.at < CAPTURE_TTL_MS) {
      return;
    }
    latestUnboundCapture = { url, at: Date.now() };
  }

  // MAIN-world partner (content-main.js) observes the aweme detail/feed JSON
  // the page itself consumes and forwards {videoId, candidates, playUrl} data. A
  // logged-in player often plays an MSE blob whose segment URLs are filtered
  // media types, so this API observation is the most reliable progressive-MP4
  // source in that state. Only same-origin messages with our source marker are
  // accepted, and every URL still passes the shared allowlist below.
  const MAX_CAPTURE_REVISION = 1_000_000;
  const MAX_CAPTURE_REVISION_JUMP = 64;
  let highestRevisionNonce = "";
  let highestObservedRevision = 0;

  function acceptMainWorldCapture(event) {
    const data = event?.data;
    if (!data || data.source !== "shengjian-media-capture") return;
    if (event.origin !== window.location.origin) return;
    // MAIN↔ISOLATED nonce 握手（00-待办 #7 / F07）：MAIN 注入时把一次性
    // nonce 写进 documentElement dataset 并随每条捕获消息携带；dataset
    // 尚未就绪、消息缺 nonce 或不匹配一律丢弃——页内盲喷的伪造捕获不再
    // 进入档案。同页两个世界同版本注入，nonce 天然一致。
    const expectedNonce = String(document.documentElement?.dataset?.shengjianMainNonce || "");
    if (!expectedNonce || String(data.nonce || "") !== expectedNonce) return;
    if (expectedNonce !== highestRevisionNonce) {
      highestRevisionNonce = expectedNonce;
      highestObservedRevision = 0;
    }
    const items = Array.isArray(data.items) ? data.items : [];
    for (const item of items.slice(0, 24)) {
      const videoId = String(item?.videoId || "");
      const url = String(item?.url || "");
      if (!/^\d{10,24}$/.test(videoId)) continue;
      const existing = capturedByTarget.get(videoId);
      const hasRevision = item?.captureRevision !== undefined && item?.captureRevision !== null;
      let revision = 0;
      if (hasRevision) {
        if (!Number.isSafeInteger(item.captureRevision)
            || item.captureRevision < 1
            || item.captureRevision > MAX_CAPTURE_REVISION) {
          continue;
        }
        revision = item.captureRevision;
        const baseline = Math.max(
          highestObservedRevision,
          existing?.captureNonce === expectedNonce && existing.captureRevision ? existing.captureRevision : 0,
        );
        if (revision > baseline + MAX_CAPTURE_REVISION_JUMP) continue;
      }
      const now = Date.now();
      const observedAt = Number.isSafeInteger(item.capturedAt) ? Math.min(now, item.capturedAt) : now;
      if (now - observedAt >= CAPTURE_TTL_MS) continue;
      if (existing?.captureNonce === expectedNonce && existing.captureRevision) {
        if (revision < existing.captureRevision) continue;
        if (revision === existing.captureRevision) {
          // A short archive replay can arrive before the same snapshot's full gallery.
          rememberGallery(videoId, item.gallery, observedAt, existing.gallery?.length || 0);
          continue;
        }
      }
      const candidates = Array.isArray(item?.candidates) ? item.candidates.slice(0, 8) : [];
      rememberBoundMedia(videoId, [...candidates, item.playUrl, url], true, observedAt);
      // TASK-8.17：封面独立于媒体地址入库（媒体地址过期不影响封面）。
      const coverUrl = String(item?.coverUrl || "");
      if (coverUrl.length <= 4096) rememberCover(videoId, coverUrl, observedAt);
      // TASK-8.18：图集整组入库（候选已由 MAIN 按配置收窄）。
      if (Array.isArray(item?.gallery) && item.gallery.length) rememberGallery(videoId, item.gallery, observedAt);
      const stored = capturedByTarget.get(videoId);
      if (stored) {
        stored.captureNonce = expectedNonce;
        stored.captureRevision = revision;
      }
      if (revision > highestObservedRevision) highestObservedRevision = revision;
    }
  }

  function scanPerformanceSources() {
    // Douyin's current player often keeps only a blob: URL on <video> while
    // fetching the signed MP4 through MSE. Resource Timing still exposes the
    // request URL to the content script, so retain only the same allow-listed
    // media origins used by activeMediaUrl().
    const entries = globalThis.performance?.getEntriesByType?.("resource") || [];
    if (entries.length < performanceScanIndex) performanceScanIndex = 0;
    const start = Math.max(performanceScanIndex, entries.length - MAX_PERFORMANCE_ENTRIES);
    for (let index = start; index < entries.length; index += 1) {
      const value = String(entries[index]?.name || "");
      if (value && isDouyinMediaHint(value)) rememberCapture(value);
    }
    performanceScanIndex = entries.length;
  }

  function scanEmbeddedStates() {
    // SSR/hydration JSON 可能仍挂着 play_addr；只扫带媒体痕迹的 script。
    let scripts;
    try {
      scripts = document.querySelectorAll("script");
    } catch {
      return;
    }
    for (const script of scripts) {
      const text = String(script.textContent || "");
      if (text.length < 40 || text.length > 1500000) continue;
      if (!text.includes("play_addr") && !text.includes("douyinvod") && !text.includes("url_list")) continue;
      let payload;
      try {
        payload = JSON.parse(text);
      } catch {
        // An arbitrary script may mention several works. Only the URL's own target can bind it.
        const urlMatch = text.match(/https:\/\/[^"\s\\]+(?:douyinvod|snssdk|amemv)[^"\s\\]*/);
        if (urlMatch && captureTargetId(urlMatch[0])) rememberCapture(urlMatch[0]);
        continue;
      }
      for (const hit of collectPlayAddrs(payload)) rememberCapture(hit.url, hit.videoId);
    }
  }

  function collectPlayAddrs(root) {
    const out = [];
    const seen = new Set();
    const visit = (node, depth) => {
      if (!node || typeof node !== "object" || depth > 8 || out.length >= 24) return;
      if (Array.isArray(node)) {
        for (const item of node) visit(item, depth + 1);
        return;
      }
      const id = String(node.aweme_id || node.id || "");
      if (/^\d{10,24}$/.test(id) && node.video && typeof node.video === "object") {
        const play = node.video.play_addr || node.video.play_addr_h264;
        if (play && typeof play === "object") {
          const list = Array.isArray(play.url_list) ? play.url_list : [];
          for (const raw of list) {
            const url = String(raw || "");
            if (url && isDouyinMediaHint(url) && !seen.has(`${id}|${url}`)) {
              seen.add(`${id}|${url}`);
              out.push({ videoId: id, url });
            }
          }
        }
      }
      for (const value of Object.values(node)) visit(value, depth + 1);
    };
    visit(root, 0);
    return out;
  }

  function scanCapturedSources() {
    // video[src] only matches the attribute, so blob: assignments made via the
    // property (MSE players) never enter the archive. Read both properties and
    // attributes, then supplement them with the page's resource timing buffer.
    for (const element of document.querySelectorAll("video, source")) {
      const value = String(element.currentSrc || element.src || element.getAttribute?.("src") || "");
      if (value && isDouyinMediaHint(value)) rememberCapture(value);
    }
    scanPerformanceSources();
    scanEmbeddedStates();
  }

  function capturedMediaUrl(videoId, allowUnbound = true) {
    if (videoId) {
      const hit = capturedByTarget.get(String(videoId));
      if (hit && Date.now() - hit.at < CAPTURE_TTL_MS) {
        const candidate = hit.candidates?.find((entry) => Date.now() - entry.at < CAPTURE_TTL_MS)?.url;
        if (candidate && isDouyinMediaHint(candidate)) return candidate;
        if (hit.playAt && Date.now() - hit.playAt < CAPTURE_TTL_MS
            && hit.playUrl && isDouyinMediaHint(hit.playUrl)) return hit.playUrl;
      }
    }
    if (!allowUnbound) return "";
    if (/\/(?:video|share\/video)\/\d{10,24}/.test(location.pathname)) {
      const { url, at } = latestUnboundCapture;
      if (url && Date.now() - at < CAPTURE_TTL_MS && isDouyinMediaHint(url)) return url;
    }
    // TASK-8.28（先生 2026-10-27「博主主页往回下载较早条目恒失败」）：弹窗
    // 形态补未绑定兜底——modal_id 是用户显式点开的目标，弹窗打开时页面唯
    // 一在播的就是它（信息流/主页网格不会在弹窗后面继续播放）。目标已滚出
    // 20 槽采集档案且重放未命中时，此前只能落 yt-dlp 解析并撞平台校验墙。
    // 归因收紧：地址必须是弹窗播放期间新产生的（≤90 秒，远严于 2 小时档
    // 案 TTL），且页面上确有正在播放的视频。
    const modalId = ((location.search || "").match(/[?&]modal_id=(\d{10,24})/) || [])[1] || "";
    if (videoId && modalId === String(videoId) && _playerActivelyPlaying()) {
      const { url, at } = latestUnboundCapture;
      if (url && Date.now() - at <= 90_000 && isDouyinMediaHint(url)) return url;
    }
    return "";
  }

  function _playerActivelyPlaying() {
    try {
      const video = document.querySelector("video");
      return !!video && video.readyState === 4 && video.paused === false;
    } catch {
      return false;
    }
  }

  function capturedMediaEntries(videoId) {
    if (!videoId) return [];
    const hit = capturedByTarget.get(String(videoId));
    if (!hit || Date.now() - hit.at >= CAPTURE_TTL_MS) return [];
    return (hit.candidates || [])
      .filter((entry) => Date.now() - entry.at < CAPTURE_TTL_MS && isDouyinMediaHint(entry.url))
      .sort((left, right) => {
        // 新鲜优先：过龄候选降到队尾只做兜底；新鲜层内 MAIN（响应观测）
        // 条目优先于 SSR/资源时序补充（SSR 可能反复暴露旧签名，只补位不
        // 领衔），同层内 rank 高者（渐进 MP4 优先于 HLS）与更近观测优先。
        const leftStale = Date.now() - left.at > STALE_HINT_DEMOTE_MS ? 1 : 0;
        const rightStale = Date.now() - right.at > STALE_HINT_DEMOTE_MS ? 1 : 0;
        if (leftStale !== rightStale) return leftStale - rightStale;
        const tier = value => (value.fromMain ? 1 : 0);
        if (tier(left) !== tier(right)) return tier(right) - tier(left);
        if ((right.rank || 0) !== (left.rank || 0)) return (right.rank || 0) - (left.rank || 0);
        return right.at - left.at;
      });
  }

  function capturedMediaCandidates(videoId) {
    return capturedMediaEntries(videoId).map((entry) => entry.url);
  }

  function capturedCandidateAgesMs(videoId) {
    return capturedMediaEntries(videoId)
      .map((entry) => Math.max(0, Math.round(Date.now() - entry.at)))
      .slice(0, 8);
  }

  function newestCandidateAgeMs(videoId) {
    const ages = capturedCandidateAgesMs(videoId);
    return ages.length ? ages[0] : Infinity;
  }

  function mediaCandidatesFor(videoId, ...preferred) {
    const values = [
      ...preferred,
      ...capturedMediaCandidates(videoId),
    ];
    const unique = [];
    const seen = new Set();
    for (const candidate of values) {
      const value = String(candidate || "");
      if (!value || isPlayEndpointMedia(value) || !isDouyinMediaHint(value) || seen.has(value)) continue;
      seen.add(value);
      unique.push(value);
    }
    // The page-world hook already bounds quality variants; this is a final
    // cap for SSR/resource-timing captures so one click stays quick and bounded.
    return unique.slice(0, MAX_CAPTURED_PROGRESSIVE + MAX_CAPTURED_HLS);
  }

  function playEndpointFor(videoId, ...preferred) {
    const hit = capturedByTarget.get(String(videoId || ""));
    const freshPlayUrl = hit?.playAt && Date.now() - hit.playAt < CAPTURE_TTL_MS
      ? (hit.playUrl || "")
      : "";
    const values = [freshPlayUrl, ...preferred];
    return values.map((value) => String(value || ""))
      .find((value) => value.length <= 4096 && isPlayEndpointMedia(value) && isDouyinMediaHint(value)) || "";
  }

  function resolveMediaUrl(active) {
    return activeMediaUrl(active) || capturedMediaUrl(active.videoId);
  }

  // On a slow or flaky network the player may not have assigned currentSrc yet
  // when the user clicks. Waiting a short moment usually lets the video start
  // buffering, so the extension can hand the real player URL straight to the
  // downloader instead of falling back to the fragile cookie-bridge resolve
  // path (which is what used to surface as a fake Chrome-authorization error).
  // Lock the click to its original video. A feed switch never borrows the
  // new player's media or resets the original bounded capture budget.

  // 收藏夹弹窗常在信息流批次送达之后才打开：送达时刻没有 modal_id，
  // capturedByTarget 的 20 槽档案可能已把目标挤出（2026-10-12 实机：
  // media_items=51 / captured_targets=20 / target_captured=false）。
  // MAIN 世界按 aweme_id 留有更长档案；等待开始时定向请求一次重放，
  // 回包沿用 acceptMainWorldCapture 的 nonce+同源+白名单验证，不新增信任面。
  function requestCaptureReplay(videoId) {
    const id = String(videoId || "");
    const nonce = String(document.documentElement?.dataset?.shengjianMainNonce || "");
    if (!id || !nonce) return;
    try {
      window.postMessage({ source: "shengjian-capture-replay", nonce, videoId: id }, window.location.origin);
    } catch { /* MAIN 世界缺席时后台解析兜底，不影响任务 */ }
  }

  // 主动刷新捕获（先生 2026-11-18）：请 MAIN 世界用页面自己的 detail 请求
  // 原样再取一次，新签名经既有捕获消息管线回流档案。回执只报成败；地址
  // 永不直接走 postMessage，白名单验证管线不变。
  function requestCaptureRefresh(videoId, timeoutMs = 9000) {
    const id = String(videoId || "");
    const nonce = String(document.documentElement?.dataset?.shengjianMainNonce || "");
    if (!id || !nonce || typeof window.postMessage !== "function") {
      return Promise.resolve({ ok: false, reason: "no_nonce" });
    }
    return new Promise((resolve) => {
      let settled = false;
      const finish = (value) => {
        if (settled) return;
        settled = true;
        try { window.removeEventListener("message", onResult); } catch { /* noop */ }
        // 捕获消息经 flush 有 ~150ms 批处理延迟，稍候再放行读档。
        setTimeout(() => resolve(value), value.ok ? 350 : 0);
      };
      const onResult = (event) => {
        const data = event?.data;
        if (!data || data.source !== "shengjian-capture-refresh-result") return;
        if (event.origin !== window.location.origin) return;
        if (String(data.nonce || "") !== nonce || String(data.videoId || "") !== id) return;
        finish({ ok: Boolean(data.ok), reason: String(data.reason || (data.ok ? "" : "main_rejected")) });
      };
      window.addEventListener("message", onResult);
      setTimeout(() => finish({ ok: false, reason: "timeout" }), timeoutMs);
      try {
        window.postMessage({ source: "shengjian-capture-refresh", nonce, videoId: id }, window.location.origin);
      } catch {
        finish({ ok: false, reason: "post_failed" });
      }
    });
  }

  // 最新候选过龄才刷新（有新鲜签名就不多打一次平台请求）。返回可观测结果。
  async function maybeRefreshCapture(videoId, { skipWhenFresh = true } = {}) {
    if (!videoId) return { attempted: false, ok: false, reason: "no_video" };
    if (skipWhenFresh && newestCandidateAgeMs(videoId) <= FRESH_HINT_MS) {
      return { attempted: false, ok: true, reason: "fresh_skip" };
    }
    const outcome = await requestCaptureRefresh(videoId);
    return { attempted: true, ok: Boolean(outcome.ok), reason: outcome.reason || (outcome.ok ? "ok" : "unknown") };
  }

  function waitForMediaUrl(active, tries = 10, gapMs = 300) {
    scanCapturedSources();
    const first = resolveMediaUrl(active);
    if (first) return Promise.resolve(first);
    if (active.videoId && !capturedMediaUrl(active.videoId, false)) requestCaptureReplay(active.videoId);
    return new Promise((resolve) => {
      let remaining = tries;
      const lastVideoId = active.videoId;
      const initialStatus = mainWorldStatus();
      let lastResponseCount = initialStatus.apiResponses;
      let noMediaSince = lastResponseCount > 0 && initialStatus.mediaItems === 0 ? Date.now() : null;
      const waitStartedAt = Date.now();
      let noRequestSince = initialStatus.apiRequests === 0 ? waitStartedAt : null;
      // 点击时锁定的播放器 root 是最可靠的媒体来源；连播切换后它属于
      // 旧视频，改用新视频自己的 root，避免把旧视频的地址套在新 id 上。
      let probeRoot = active.root;
      let playerMatchesTarget = active.playerMatchesTarget;
      const timer = setInterval(() => {
        const nowActive = activeVideo();
        if (nowActive.videoId && nowActive.videoId !== lastVideoId) {
          clearInterval(timer);
          resolve(capturedMediaUrl(lastVideoId));
          return;
        }
        scanCapturedSources();
        const status = mainWorldStatus();
        if (status.apiRequests > 0) noRequestSince = null;
        if (status.apiResponses > lastResponseCount) {
          lastResponseCount = status.apiResponses;
          noMediaSince = status.mediaItems === 0 ? Date.now() : null;
        } else if (status.mediaItems > 0) {
          noMediaSince = null;
        }
        const value = resolveMediaUrl({ root: probeRoot, videoId: lastVideoId, playerMatchesTarget });
        // Once a readable detail response produces no media, wait briefly for a
        // follow-up rendition response; do not burn the full retry budget on a
        // paused player or an API payload with no usable address.
        const responseSettledWithoutMedia = noMediaSince !== null
          && status.mediaItems === 0
          && Date.now() - noMediaSince >= 1800;
        // 若点击后仍未观察到详情请求，最多等 1.2 秒；继续空等 6 秒只会
        // 拉长失败体感。后台解析会使用规范详情 URL 与本次授权 Cookie 重试。
        const detailRequestNotSeen = noRequestSince !== null
          && Date.now() - noRequestSince >= 1200;
        if (value || responseSettledWithoutMedia || detailRequestNotSeen || --remaining <= 0) {
          clearInterval(timer);
          resolve(value);
        }
      }, gapMs);
    });
  }

  function sendRuntimeMessage(message, callback) {
    try {
      chrome.runtime.sendMessage(message, callback);
    } catch {
      callback(null);
    }
  }

  function captureDiagnostic(outcome, reason, elapsedMs, target, urlSource = "", refreshOutcome = "") {
    const status = mainWorldStatus();
    const video = target.root?.querySelector("video") || visibleVideo();
    return {
      outcome,
      reason,
      elapsed_ms: Math.max(0, Math.min(30000, Math.round(elapsedMs))),
      main_world_present: status.present,
      main_world_stale: status.stale,
      main_world_version: status.version,
      detail_requests: status.apiRequests,
      detail_responses: status.apiResponses,
      detail_json_responses: status.jsonResponses,
      detail_json_failures: status.jsonFailures,
      media_items: status.mediaItems,
      response_aweme_nodes: status.awemeNodes,
      response_video_nodes: status.videoNodes,
      response_play_addr_nodes: status.playAddrNodes,
      response_url_candidates: status.urlCandidates,
      response_https_candidates: status.httpsCandidates,
      response_allowed_urls: status.allowedUrls,
      // 封面取证（2026-11-01）：cover_nodes>0 而 cover_accepted=0 即白名单
      // 漂移；两者>0 但 target_cover_held=false 即提交时封面已过期/未命中。
      response_cover_nodes: status.coverNodes,
      response_cover_accepted: status.coverAccepted,
      captured_targets: capturedByTarget.size,
      target_captured: Boolean(target.videoId && capturedMediaUrl(target.videoId, false)),
      // 签名年龄观测（先生 2026-11-18 风控波定责）：>10min 的候选在抽签里
      // 几乎必死；无新鲜候选即刷新信号。
      newest_candidate_age_ms: target.videoId && Number.isFinite(newestCandidateAgeMs(target.videoId))
        ? newestCandidateAgeMs(target.videoId) : null,
      candidate_ages_ms: target.videoId ? capturedCandidateAgesMs(target.videoId) : [],
      capture_refresh: refreshOutcome,
      target_cover_held: Boolean(target.videoId && coverUrlFor(String(target.videoId))),
      unbound_capture: Boolean(latestUnboundCapture.url),
      player_present: Boolean(video),
      player_ready_state: Number.isFinite(Number(video?.readyState))
        ? Math.max(0, Math.min(4, Number(video.readyState)))
        : 0,
      player_paused: video ? Boolean(video.paused) : null,
      url_source: urlSource,
    };
  }

  function reportCaptureDiagnostic(event) {
    // Record only capture stages and player state. Never send the page URL,
    // title, video ID, cookies or signed media URL to the local diagnostics log.
    sendRuntimeMessage({ type: "shengjian-capture-diagnostic", diagnostic: event }, () => {});
  }

  // 提交和自动重试只更新按钮。下载结果与需要用户处理的操作共用提示窗。
  let feedbackHideTimer = null;
  function ensureFeedbackWindow() {
    const mount = document.body || document.documentElement;
    if (!mount || typeof mount.appendChild !== 'function') return null;
    let host = document.querySelector('.shengjian-feedback-host');
    if (host) return host.shadowRoot || null;
    host = document.createElement('div');
    host.className = 'shengjian-feedback-host';
    host.style.cssText = 'position:fixed;left:50%;bottom:88px;transform:translateX(-50%);z-index:2147483646;pointer-events:none;';
    const root = host.attachShadow({ mode: 'open' });
    root.innerHTML = `
      <style>
        .card{font:14px/1.55 system-ui,-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
          width:max-content;min-width:min(200px,calc(100vw - 16px));max-width:min(356px,calc(100vw - 16px));box-sizing:border-box;
          background:#17382f;
          color:var(--fp-content-text);border:1px solid var(--fp-content-border);border-radius:12px;padding:11px 14px 12px;
          box-shadow:0 6px 20px rgba(0,0,0,.2);
          visibility:hidden;opacity:0;transform:translateY(3px);
          transition:opacity .2s ease,transform .24s cubic-bezier(.23,1,.32,1),visibility 0s .24s;
          cursor:pointer;pointer-events:none}
        .card.done{min-width:0;padding:6px 12px;background:#d4f4e1;border-color:#8accac}
        .card.done .x{display:none}
        .card.done :is(.main,.text,.x,.hint){color:#154933}
        .card.done .dot{width:10px;height:5px;border:solid currentColor;border-width:0 0 2px 2px;
          transform:rotate(-45deg);background:none;box-shadow:none;border-radius:0;margin-top:5px}
        .card.show{visibility:visible;transition-delay:0s;opacity:1;transform:none;pointer-events:auto}
        .card.show.done{pointer-events:none}
        .main{display:flex;align-items:flex-start;gap:9px;font-weight:600;color:var(--fp-content-text)}
        .dot{width:9px;height:9px;border-radius:50%;background:var(--fp-content-dot);flex:none;margin-top:6px;
          box-shadow:none}
        .text{flex:1;min-width:0;overflow-wrap:anywhere}
        .x{flex:none;cursor:pointer;width:26px;height:26px;margin:-2px -4px 0 0;border:0;border-radius:6px;background:transparent;color:#c0d0c4;font-size:19px;line-height:1;padding:0}
        .x:hover,.actions .no:hover{background:rgba(255,255,255,.09)}
        .card.error .dot{background:#f0909a;box-shadow:none}
        .card.error{background:var(--fp-content-error-bg);border-color:var(--fp-content-error-border)}
        .hint{margin:5px 0 0 18px;color:var(--fp-content-hint);font-size:14px;line-height:1.6;overflow-wrap:anywhere}
        .hint.actionable{color:var(--fp-content-text);font-size:13px;font-weight:600}
        .actions{display:none;flex-wrap:wrap;gap:8px;margin:10px 0 0 18px}
        .actions button{font:inherit;min-height:36px;border-radius:8px;padding:5px 12px;cursor:pointer;border:1px solid transparent}
        .actions .ok{background:var(--fp-content-dot);color:var(--fp-content-on-accent);border-color:var(--fp-content-dot);font-weight:600}
        .actions .no{background:transparent;color:var(--fp-content-secondary-text);border-color:var(--fp-content-button-border)}
        button:focus-visible{outline:2px solid var(--fp-content-focus);outline-offset:2px}
        @media(prefers-reduced-motion:reduce){.card{transition:none}}
      </style>
      <div class="card" inert>
        <div class="main"><span class="dot" aria-hidden="true"></span><span class="text" id="feedback-text" role="status" aria-live="polite"></span>
          <button class="x" type="button" aria-label="关闭提示">×</button></div>
        <div class="hint" id="feedback-hint" hidden></div>
        <div class="actions"><button class="no" type="button">取消</button><button class="ok" type="button">确认</button></div>
      </div>`;
    const card = root.querySelector('.card');
    const close = () => {
      pendingConfirmResolver?.cancel();
      card.classList.remove('show');
      card.inert = true;
      if (feedbackHideTimer) clearTimeout(feedbackHideTimer);
    };
    root.querySelector('.x').onclick = (e) => { e.stopPropagation(); close(); };
    card.onclick = close;
    card.addEventListener('keydown', event => {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      event.stopPropagation();
      close();
    });
    mount.appendChild(host);
    return root;
  }

  function showFeedbackWindow(message, error, holdMs) {
    try {
      pendingConfirmResolver?.cancel();
      const root = ensureFeedbackWindow();
      if (!root) return;
      const card = root.querySelector('.card');
      card.classList.toggle('error', Boolean(error));
      card.classList.toggle('done', !error && /下载成功|转写成功|图文已保存|^已下载/.test(String(message || '').trim()));
      // 括号提示自动拆为弱化次行，主句保持一行（先生裁决的排版口径）。
      const match = String(message).match(/^(.+?)（(.+?)）$/);
      const mainText = root.querySelector('.text');
      const hint = root.querySelector('.hint');
      if (match && match[1] && match[2]) {
        mainText.textContent = match[1].trim();
        hint.textContent = match[2].trim();
        hint.hidden = false;
        hint.classList.toggle("actionable", match[2].includes("F5 刷新"));
      } else {
        mainText.textContent = String(message);
        hint.hidden = true;
        hint.classList.remove("actionable");
      }
      positionFeedbackCard(root);
      card.inert = false;
      card.classList.add('show');
      clearTimeout(feedbackHideTimer);
      feedbackHideTimer = setTimeout(function hideAfterReading() {
        if (root.activeElement || card.matches(":hover")) {
          feedbackHideTimer = setTimeout(hideAfterReading, 2400);
          return;
        }
        card.classList.remove('show');
        card.inert = true;
      }, holdMs);
    } catch { /* 受限环境退回按钮文字 */ }
  }

  let feedbackAction = "download";
  let feedbackButton = null;
  let buttonResetTimer = null;
  const receiptLabels = {
    submitting: ["提交中", "提交"], submitted: ["已提交", "已收"], active: ["处理中", "处理"],
    existing: ["有文稿", "文稿"], fallback: ["重试中", "重试"], waiting: ["已暂存", "暂存"],
  };
  function renderButtonReceipt() {
    const stage = feedbackButton?.dataset?.feedback;
    if (!stage) return;
    const compact = feedbackButton.closest?.("[data-shengjian-compact]");
    const text = (receiptLabels[stage] || receiptLabels.active)[compact ? 1 : 0];
    const label = feedbackButton.lastElementChild;
    if (label.textContent !== text) label.textContent = text;
  }
  function resetButtonFeedback() {
    clearTimeout(buttonResetTimer);
    buttonResetTimer = null;
    if (!feedbackButton) return;
    delete feedbackButton.dataset.feedback;
    feedbackButton.lastElementChild.textContent = feedbackButton.dataset.reader ? "阅读"
      : feedbackButton.dataset.foilpage === "transcribe" ? "转写" : "下载";
    feedbackButton.title = feedbackButton.getAttribute("aria-label");
    feedbackButton = null;
  }

  function showToast(message, error = false, stage = "") {
    resetButtonFeedback();
    const buttons = document.querySelectorAll(".shengjian-player-button");
    if (error || stage === "failure" || stage === "download" || stage === "launch") {
      // 最终结果属于当前视频，两个入口都保留详情供悬停查看。
      for (const button of buttons) button.title = String(message);
      showFeedbackWindow(message, error, stage === "download" && !error ? 1500 : holdForMessage(message, error));
      return;
    }
    if (stage === "submitting" || stage === "submitted") {
      // 新点击不沿用上次的错误；桌面接收任务后收起离线引导。
      pendingConfirmResolver?.cancel();
      clearTimeout(feedbackHideTimer);
      document.querySelector(".shengjian-feedback-host")?.remove();
    }
    const button = Array.from(buttons).find(item => !item.dataset?.foilpage || item.dataset.foilpage === feedbackAction);
    if (!button || button.dataset?.reader) return;
    button.title = String(message);
    if (!button.lastElementChild) return;
    feedbackButton = button;
    // 按钮宽度固定，短状态临时占用图标位置，避免挤动原生播放器控件。
    button.dataset.feedback = stage || "active";
    renderButtonReceipt();
    if (stage !== "submitting") buttonResetTimer = setTimeout(resetButtonFeedback, 1800);
  }

  // 进度条上方居中定位（先生 2026-10-08 裁决）：showFeedbackWindow 与
  // showConfirmWindow 共用；优先锚定当前活跃播放器画面，无可见播放器时
  // 居中停靠在视口底部安全区（不再退回右上角遮挡顶栏/评论抽屉）。
  function feedbackAnchorRect() {
    const vh = window.innerHeight || 9999;
    const vw = window.innerWidth || 9999;
    const pickVisibleRect = (el) => {
      if (!el?.getBoundingClientRect) return null;
      const r = el.getBoundingClientRect();
      if (!r || r.width <= 160 || r.height <= 120) return null;
      const visW = Math.min(r.right, vw) - Math.max(r.left, 0);
      const visH = Math.min(r.bottom, vh) - Math.max(r.top, 0);
      if (visW <= 120 || visH <= 120) return null;
      return {
        left: Math.max(0, r.left),
        right: Math.min(vw, r.right),
        top: Math.max(0, r.top),
        bottom: Math.min(vh, r.bottom),
        width: visW,
        height: visH,
      };
    };
    const fromVideo = pickVisibleRect(visibleVideo());
    if (fromVideo) return fromVideo;
    const active = activeVideo();
    const playerEl = findDouyinPlayerRoot(active.root?.querySelector?.("video"), active.root)
      || document.querySelector?.(".xgplayer");
    const fromStage = resolveDouyinStageRect(playerEl, active.root);
    if (fromStage) return fromStage;
    const fromPlayer = pickVisibleRect(playerEl);
    if (fromPlayer) return fromPlayer;
    return null;
  }

  function positionFeedbackCard(root) {
    const videoRect = feedbackAnchorRect();
    const host = root.host;
    if (!host) return;
    if (videoRect) {
      const cardRect = root.querySelector('.card').getBoundingClientRect();
      const cardW = cardRect.width || 280;
      const centered = Math.round(videoRect.left + (videoRect.width - cardW) / 2);
      const left = Math.min(Math.max(8, centered), Math.max(8, innerWidth - cardW - 8));
      const hasActionableHint = root.querySelector('.hint')?.classList.contains('actionable');
      const bottomOffset = hasActionableHint ? 205 : 88;
      const offset = Math.max(bottomOffset, cardRect.height + (cardRect.height > 80 ? 118 : 36));
      let top = Math.max(8, Math.min(Math.round(videoRect.bottom - offset), innerHeight - cardRect.height - 8));
      // Keep the bottom-centre anchor unless a visible subtitle or floating action occupies it.
      const player = visibleVideo()?.closest?.(".xgplayer") || activeVideo().root;
      const obstacles = player?.querySelectorAll?.(
        ".caption, .xgplayer-subtitle, .xgplayer-subtitles, xg-subtitle, [data-e2e='video-subtitle'], .shengjian-floating-control",
      ) || [];
      for (const obstacle of obstacles) {
        const rect = obstacle.getBoundingClientRect();
        if (!rect.width || !rect.height || rect.left >= left + cardW || rect.right <= left
            || rect.top >= top + cardRect.height + 6 || rect.bottom <= top - 6) continue;
        top = Math.max(8, Math.floor(rect.top - cardRect.height - 8));
      }
      host.style.cssText = `position:fixed;left:${left}px;top:${top}px;z-index:2147483646;pointer-events:none;`;
    } else {
      host.style.cssText = 'position:fixed;left:50%;bottom:88px;transform:translateX(-50%);z-index:2147483646;pointer-events:none;';
    }
  }

  // 确认卡（先生 2026-10-08：同一视频重复下载须先确认）：主句+弱化次行+
  // 两个动作按钮；确认回调由调用方给出，取消/15 秒超时不提交。
  let pendingConfirmResolver = null;
  function showConfirmWindow(mainText, hintText, confirmLabel, onConfirm, trigger = null, timeoutMs = 15000) {
    resetButtonFeedback();
    pendingConfirmResolver?.cancel();
    // 待决动作先登记（测试/诊断钩子可见），渲染失败时它就是「未决＝不提交」。
    let confirmTimer = null;
    let close = () => {};
    const done = (confirmed) => {
      if (pendingConfirmResolver?.done !== done) return;
      pendingConfirmResolver = null;
      clearTimeout(confirmTimer);
      close();
      if (confirmed && typeof onConfirm === 'function') onConfirm();
    };
    pendingConfirmResolver = { confirm: () => done(true), cancel: () => done(false), done };
    try {
      const root = ensureFeedbackWindow();
      // 宿主不可用（受限环境）时默认取消：宁可少一次下载，不可静默重下。
      if (!root) return;
      const card = root.querySelector('.card');
      const actions = root.querySelector('.actions');
      const ok = actions.querySelector('.ok');
      const no = actions.querySelector('.no');
      clearTimeout(feedbackHideTimer);
      card.classList.remove('error', 'done');
      card.setAttribute('role', 'dialog');
      card.setAttribute('aria-labelledby', 'feedback-text');
      card.setAttribute('aria-describedby', 'feedback-hint');
      root.querySelector('.text').textContent = String(mainText);
      const hint = root.querySelector('.hint');
      hint.textContent = String(hintText || '');
      hint.hidden = !hintText;
      hint.classList.remove('actionable');
      ok.textContent = String(confirmLabel || '确认');
      close = () => {
        actions.style.display = 'none';
        ok.onclick = null;
        no.onclick = null;
        const returnFocus = root.activeElement;
        card.classList.remove('show');
        card.inert = true;
        card.removeAttribute('role');
        card.removeAttribute('aria-labelledby');
        card.removeAttribute('aria-describedby');
        if (returnFocus && trigger?.isConnected) trigger.focus({ preventScroll: true });
      };
      ok.onclick = (event) => { event.stopPropagation(); done(true); };
      no.onclick = (event) => { event.stopPropagation(); done(false); };
      actions.style.display = 'flex';
      positionFeedbackCard(root);
      card.inert = false;
      card.classList.add('show');
      if (trigger?.isConnected) no.focus({ preventScroll: true });
      if (timeoutMs) confirmTimer = setTimeout(() => done(false), timeoutMs);
    } catch { /* 受限环境默认取消，不提交 */ }
  }

  // 测试/诊断钩子：当前确认卡的确认与取消动作（无确认卡时为 null）。
  function pendingConfirm() { return pendingConfirmResolver; }

  // 驻留按内容长度伸缩（中文 ≈220ms/字 + 基线驻留；错误需读完指引，
  // 上限更高）。短确认 ~2.2s 即走，长错误最长 8s——替代一刀切时长。
  function holdForMessage(message, error) {
    const len = Math.max(1, String(message).replace(/（[^）]*）/g, "").length);
    const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
    if (String(message).includes(CAPTURE_RETRY_GUIDE)) return 9000;
    if (error) return clamp(2600 + 280 * len, 4000, 8000);
    if (/完成/.test(message)) return 4500;
    if (/\d+%/.test(message)) return 4000;
    return clamp(1200 + 220 * len, 2000, 4000);
  }

  let pendingClick = null;
  function submit(button, action, trusted) {
    const video = activeVideo();
    if (pendingClick && pendingClick.videoId === video.videoId) return;
    pendingClick?.restore();
    const report = (message, error) => {
      if (error) showToast(message, true);
      else showFeedbackWindow(message, false, 1500);
    };
    if (action === "transcribe" && globalThis.FoilPageActions?.readDocument?.(button, trusted, report)) return;
    feedbackAction = action;
    if (!video.videoId) {
      reportCaptureDiagnostic(captureDiagnostic("url_missing", "video_id_unrecognized", 0, video));
      showToast("未识别当前视频，请停留在视频画面后重试", true);
      return;
    }
    const initialStatus = mainWorldStatus();
    const controls = document.querySelectorAll(".shengjian-player-button");
    const restore = () => {
      if (pendingClick?.restore !== restore) return;
      pendingClick = null;
      controls.forEach(item => item.removeAttribute?.("aria-disabled"));
      button.removeAttribute?.("aria-busy");
      // 复用任务可能不再发送已读回执。释放“提交中”，保留先到的短时状态。
      if (button === feedbackButton && buttonResetTimer === null) resetButtonFeedback();
    };
    const busy = () => {
      pendingClick = {videoId: video.videoId, restore};
      controls.forEach(item => item.setAttribute?.("aria-disabled", "true"));
      button.setAttribute?.("aria-busy", "true");
    };
    const detailUrl = `https://www.douyin.com/video/${video.videoId}`;
    // 预检已知「进行中未带转写」时，提交会被服务端就地并入既有任务——
    // 该任务的首次回执早已展示过，showTaskFeedbackOnce 会静默；此时改用
    // 直达提示告知合并结果（先生 2026-10-18：重复点击必须有反馈）。
    let mergedSubmitNotice = false;
    // 媒体读取与提交主体：确认（如需）通过后执行。
    const beginSubmission = async () => {
      if (!pendingClick) {
        busy();
        showToast("正在提交…", false, "submitting");
      }
      const readStartedAt = Date.now();
      // 提交前刷新（先生 2026-11-18）：候选过龄且播放器没有在播本视频时，
      // 用当前页面已发出的详情请求更新签名。下载被拒时后台仍可在原任务中重取。
      let captureRefreshOutcome = "skip:player_active";
      try {
        if (!activeMediaUrl(video)) {
          const outcome = await maybeRefreshCapture(video.videoId);
          captureRefreshOutcome = `${outcome.attempted ? (outcome.ok ? "ok" : "fail") : "skip"}:${outcome.reason}`;
        }
      } catch { captureRefreshOutcome = "fail:exception"; }
      // A swipe during refresh may have reassigned the same player element.
      const current = activeVideo();
      const sameVideo = current.videoId === video.videoId;
      const initialPlayerUrl = sameVideo ? activeMediaUrl(current) : "";
      const immediateMedia = initialPlayerUrl || capturedMediaUrl(video.videoId, sameVideo);
      const initialCandidates = mediaCandidatesFor(video.videoId, initialPlayerUrl, immediateMedia);
      const initialPlayUrl = playEndpointFor(video.videoId, initialPlayerUrl, immediateMedia);
      const canWaitForPlayer = Boolean(sameVideo && initialStatus.present && !initialStatus.stale && !immediateMedia);
      // Keep the captured candidates bound to the original video.
      const mediaPromise = immediateMedia
        ? Promise.resolve(immediateMedia)
        : canWaitForPlayer ? waitForMediaUrl(video) : Promise.resolve("");
      mediaPromise.then((mediaUrl) => {
      const target = video;
      const stillActive = activeVideo().videoId === video.videoId;
      const activeUrl = stillActive ? activeMediaUrl(target) : "";
      const mediaCandidates = [...new Set([...initialCandidates, ...mediaCandidatesFor(target.videoId, activeUrl, mediaUrl)])].slice(0,8);
      const playUrl = initialPlayUrl || playEndpointFor(target.videoId, activeUrl, mediaUrl);
      // TASK-8.18：图集整组提交（无媒体地址/无播放端点/无 Cookie——桌面
      // 按图片签名直链逐张下载，取证④）。图集优先于视频回退 resolver。
      const gallery = (!immediateMedia && !mediaUrl && !playUrl)
        ? galleryFor(target.videoId) : null;
      if (gallery) {
        reportCaptureDiagnostic(captureDiagnostic("url_captured", "", Date.now() - readStartedAt, target, "gallery"));
        sendRuntimeMessage({
          type: "shengjian-page-submit",
          kind: "gallery",
          url: `https://www.douyin.com/note/${target.videoId}`,
          title: target.title,
          videoId: target.videoId,
          galleryImages: gallery.map((image) => image.urls.slice(0, 8)),
          coverUrl: coverUrlFor(target.videoId) || (gallery[0] && gallery[0].urls[0]) || "",
          transcribe: false,
        }, (response) => {
          restore();
          if (activeVideo().videoId !== target.videoId) return;
          if (chrome.runtime.lastError) {
            showToast(decorateCaptureRetryNotice("扩展已更新，请刷新页面后重试", target.videoId, "failure"), true);
            return;
          }
          if (!response?.ok) {
            if (response?.needs_connection) { showOfflineLaunchCard(target.videoId, false, button); return; }
            if (response?.feedback_sent) return;
            showToast(decorateCaptureRetryNotice(response?.message || "图集任务未能创建：请确认 FoilPage 桌面端正在运行", target.videoId, "failure"), true);
            return;
          }
          const acceptedJob = response.job;
          if (acceptedJob?.queued || acceptedJob?.waiting_connection) { showOfflineLaunchCard(target.videoId, true, button); return; }
          if (acceptedJob?.id) showTaskFeedbackOnce(acceptedJob.id, "submitted", "已提交图集下载", false, target.videoId);
        });
        return;
      }
      if (!mediaUrl && !playUrl) {
        // 记录页面采集阶段的缺失，但仍交给后台 resolver：后端已具备本次
        // 点击的一次性 Cookie 读取与规范详情页解析，页面守门不能截断任务。
        const status = mainWorldStatus();
        const targetCaptured = Boolean(target.videoId && capturedMediaUrl(target.videoId, false));
        const reasonCode = gateReason(status, { targetCaptured });
        const reason = gateMessage(status, { targetCaptured });
        rememberCaptureRetryGuide(target.videoId);
        reportCaptureDiagnostic(captureDiagnostic("url_missing", reasonCode, Date.now() - readStartedAt, target, "", captureRefreshOutcome));
        try {
          console.warn(`[FoilPage] 抖音未捕获播放地址，转交后台解析：${JSON.stringify({
            reason: reasonCode,
            message: reason,
            main: {
              present: status.present,
              stale: status.stale,
              apiRequests: status.apiRequests,
              apiResponses: status.apiResponses,
              jsonResponses: status.jsonResponses,
              mediaItems: status.mediaItems,
              urlCandidates: status.urlCandidates,
              allowedUrls: status.allowedUrls,
            },
            targetCaptured,
            unboundCaptured: Boolean(latestUnboundCapture.url),
          })}`);
        } catch { /* console may be restricted */ }
      }
      if (mediaUrl || playUrl) {
        const urlSource = activeMediaUrl(target) ? "player" : mediaUrl ? "captured_media" : "play_endpoint";
        reportCaptureDiagnostic(captureDiagnostic("url_captured", "", Date.now() - readStartedAt, target, urlSource, captureRefreshOutcome));
      }
        sendRuntimeMessage({
          type: "shengjian-page-submit",
          url: `https://www.douyin.com/video/${target.videoId}`,
          title: target.title,
          mediaUrl: mediaCandidates[0] || playUrl || mediaUrl,
          mediaCandidates,
          candidateAgesMs: capturedCandidateAgesMs(target.videoId),
          playUrl,
          coverUrl: coverUrlFor(target.videoId),
          transcribe: action === "transcribe",
        }, (response) => {
          restore();
          if (activeVideo().videoId !== target.videoId) return;
          if (chrome.runtime.lastError) {
            showToast(decorateCaptureRetryNotice("扩展已更新，请刷新页面后重试", target.videoId, "failure"), true);
            return;
          }
          if (!response?.ok) {
            if (response?.needs_connection) { showOfflineLaunchCard(target.videoId, false, button); return; }
            if (response?.feedback_sent) return;
            showToast(decorateCaptureRetryNotice(response?.message || "下载任务未能创建：请确认 FoilPage 桌面端正在运行；留在本页让视频播放 2 秒后重试", target.videoId, "failure"), true);
            return;
          }
          const acceptedJob = response.job;
          // The background broadcast is best-effort (the tab may be navigating
          // or its listener may not yet be ready). The initiating page has an
          // authoritative acceptance response, so use it as a one-time
          // fallback when no receipt arrived. A merely queued request is not
          // reported as accepted——但必须告知去向（先生 2026-10-19：桌面端
          // 未连接时点击不能无反馈）：已暂存＋一键拉起 FoilPage。
          if (!acceptedJob?.id) return;
          if (acceptedJob.queued || acceptedJob.waiting_connection) {
            showOfflineLaunchCard(target.videoId, true, button);
            return;
          }
          if (mergedSubmitNotice) {
            mergedSubmitNotice = false;
            showToast("已并入进行中的任务：下载完成后自动转写（进度见 FoilPage 任务页）", false, "active");
            return;
          }
          const reusedForTranscribe = Boolean(acceptedJob.download_complete)
            && Boolean(acceptedJob.options?.transcribe_after_download);
          if (acceptedJob.download_complete && !reusedForTranscribe) {
            showTaskFeedbackOnce(acceptedJob.id, "download", "下载成功", false, target.videoId);
          } else {
            showTaskFeedbackOnce(acceptedJob.id, "submitted",
              reusedForTranscribe ? "已复用已下载的视频，直接开始转写" : "已提交下载",
              false, target.videoId);
          }
        });
      });
    };

    // 先生 2026-10-08：同一视频重复提交先确认——「下载」命中已有任务时弹
    // 确认卡；「转写」不加确认（服务端复用已下载媒体/合并进行中任务）。
    // 先生 2026-10-18：「转写」重复点击虽不确认、但必须即时反馈——
    // 进行中且已带转写 → 提示后不再提交；进行中未带转写 → 照常提交
    // （服务端补置转写旗标），回执走合并直达提示。
    busy();
    feedbackVideoId = video.videoId;
    feedbackRevision++;
    showToast("正在提交…", false, "submitting");
    if (action === "download") {
      sendRuntimeMessage({ type: "shengjian-check-existing", url: detailUrl, action }, (check) => {
        if (activeVideo().videoId !== video.videoId) { restore(); return; }
        if (chrome.runtime.lastError || !check?.ok) { beginSubmission(); return; }
        if (check.active) {
          restore();
          showToast("该视频正在处理中，无需重复提交（进度见 FoilPage 任务页）", false, "active");
          return;
        }
        if (check.done) {
          restore();
          showConfirmWindow(
            "该视频已下载完成",
            "重新下载会多保存一份文件。",
            "重新下载",
            beginSubmission,
            button,
          );
          return;
        }
        beginSubmission();
      });
      return;
    }
    sendRuntimeMessage({ type: "shengjian-check-existing", url: detailUrl, action }, (check) => {
      if (activeVideo().videoId !== video.videoId) { restore(); return; }
      if (chrome.runtime.lastError || !check?.ok) { beginSubmission(); return; }
      if (check.document) {
        restore();
        globalThis.FoilPageActions?.readDocument?.(button, trusted, report, detailUrl);
        return;
      }
      if (check.active && check.activeTranscribing) {
        restore();
        showToast("该视频已在处理中，转写会自动接续（进度见 FoilPage 任务页）", false, "active");
        return;
      }
      if (check.active) mergedSubmitNotice = true;
      beginSubmission();
    });
  }

  function createControl(action, label) {
    const control = document.createElement("xg-icon");
    control.className = `${CONTROL_CLASS} shengjian-${action}`;
    control.dataset.shengjianAction = action;
    control.dataset.shengjianVersion = EXTENSION_VERSION;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "shengjian-player-button";
    button.title = action === "download" ? "下载当前视频" : "转写当前视频";
    button.setAttribute("aria-label", button.title);
    const icon = document.createElement("span");
    icon.className = "shengjian-player-glyph";
    button.setAttribute("data-foilpage", action);
    globalThis.FoilPageActions?.drawIcon(icon, action);
    const text = document.createElement("span");
    text.setAttribute("aria-live", "polite");
    text.textContent = label;
    button.append(icon, text);
    button.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
      submit(button, action, event.isTrusted);
    });
    control.append(button);
    return control;
  }

  // 避免窄屏宽度与视频未变时每 4 秒周期性重试触发闪烁：宽度变化与视频切换已主动解禁容器。
  const CONTAINER_REJECT_TTL_MS = 60000;
  const rejectedContainers = new WeakMap();

  function isContainerRejected(element, videoId = "") {
    if (!element) return false;
    const entry = rejectedContainers.get(element);
    if (!entry) return false;
    if (Date.now() >= entry.until || (videoId && entry.videoId && entry.videoId !== videoId)) {
      rejectedContainers.delete(element);
      return false;
    }
    return true;
  }

  function rejectContainer(element, videoId = "", ttlMs = CONTAINER_REJECT_TTL_MS) {
    if (!element) return;
    rejectedContainers.set(element, {
      until: Date.now() + Math.max(200, Number(ttlMs) || CONTAINER_REJECT_TTL_MS),
      videoId: String(videoId || ""),
    });
  }

  function findDouyinPlayerRoot(video, root) {
    if (video?.parentElement) {
      let cur = video.parentElement;
      for (let depth = 0; cur && cur !== document.body && cur !== document.documentElement && depth < 10; depth += 1) {
        if (cur.querySelector?.(".xg-right-grid, .xgplayer-controls, xg-controls")) return cur;
        cur = cur.parentElement;
      }
    }
    return video?.closest?.(".xgplayer")
      || root?.querySelector?.(".xgplayer")
      || root
      || video?.parentElement
      || null;
  }

  function rectsOverlap(a, b, minX = 4, minY = minX) {
    if (!a || !b) return false;
    const xOverlap = Math.min(a.right, b.right) - Math.max(a.left, b.left);
    const yOverlap = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
    return xOverlap > minX && yOverlap > minY;
  }

  function elementHasVisibleContent(el) {
    if (!el) return false;
    try {
      const cs = typeof getComputedStyle === "function" ? getComputedStyle(el) : null;
      if (cs && (cs.display === "none" || cs.visibility === "hidden" || Number(cs.opacity || 1) <= 0.05)) return false;
    } catch { /* ignore */ }
    const rect = el.getBoundingClientRect?.();
    if (!rect || rect.width <= 1 || rect.height <= 1) return false;
    if (el.matches?.("button, input, textarea, [contenteditable], [role=button], svg, canvas")) return true;
    if (String(el.textContent || "").trim()) return true;
    const children = Array.from(el.children || []);
    return children.some((child) => {
      const cr = child.getBoundingClientRect?.();
      return cr && cr.width > 1 && cr.height > 1;
    });
  }

  function isElementVisiblyRendered(el) {
    if (!el) return false;
    try {
      const cs = typeof getComputedStyle === "function" ? getComputedStyle(el) : null;
      if (cs && (cs.display === "none" || cs.visibility === "hidden" || Number(cs.opacity || 1) <= 0.05)) return false;
    } catch { /* ignore */ }
    const rect = el.getBoundingClientRect?.();
    if (!rect) return true;
    return rect.width > 1 && rect.height > 1;
  }

  function resolveDouyinGridAnchor(grid) {
    if (!grid?.querySelector) return null;
    let candidate = grid.querySelector("xg-icon.xgplayer-autoplay-setting");
    if (!candidate) return null;
    while (candidate && candidate.parentElement && candidate.parentElement !== grid) {
      candidate = candidate.parentElement;
    }
    if (candidate.parentElement && candidate.parentElement !== grid) return null;
    if (!isElementVisiblyRendered(candidate)) return null;
    try {
      const gRect = grid.getBoundingClientRect?.();
      const cRect = candidate.getBoundingClientRect?.();
      if (gRect && cRect && gRect.height > 1 && cRect.bottom > gRect.bottom + 3) {
        return null;
      }
    } catch { /* ignore */ }
    // 在 row-reverse 栏里，若 autoplay-setting 之后仍有其它可见原生图标（如
    // 窄屏折叠出的 xgplayer-setting-list），不要插在它们中间，交由 row-reverse
    // 末尾挂载自然落到最左侧空白边。
    let next = candidate.nextElementSibling;
    while (next) {
      if (!next.classList?.contains?.(CONTROL_CLASS) && isElementVisiblyRendered(next)) {
        return null;
      }
      next = next.nextElementSibling;
    }
    return candidate;
  }

  function resolveDouyinStageRect(player, root = null, video = null) {
    const vw = window.innerWidth || 0;
    const vh = window.innerHeight || 0;
    const clampViewport = (rect) => {
      if (!rect || !Number.isFinite(rect.left) || !Number.isFinite(rect.right)
          || !Number.isFinite(rect.top) || !Number.isFinite(rect.bottom)) return null;
      const left = vw > 0 ? Math.max(0, rect.left) : rect.left;
      const right = vw > 0 ? Math.min(vw, rect.right) : rect.right;
      const top = vh > 0 ? Math.max(0, rect.top) : rect.top;
      const bottom = vh > 0 ? Math.min(vh, rect.bottom) : rect.bottom;
      const width = right - left;
      const height = bottom - top;
      if (width < 120 || height < 80) return null;
      return { left, right, top, bottom, width, height };
    };
    const readBox = (el, minW = 120, minH = 20) => {
      if (!el?.getBoundingClientRect) return null;
      try {
        const cs = typeof getComputedStyle === "function" ? getComputedStyle(el) : null;
        if (cs && cs.display === "none") return null;
        const r = el.getBoundingClientRect();
        if (!r || r.width < minW || r.height < minH) return null;
        if (vw > 0 && (r.right <= 0 || r.left >= vw)) return null;
        if (vh > 0 && (r.bottom <= 0 || r.top >= vh)) return null;
        return r;
      } catch {
        return null;
      }
    };

    const scope = player || root;
    const activeVid = video || scope?.querySelector?.("video") || visibleVideo();
    const playerBox = readBox(player, 140, 100);
    const rootBox = readBox(root, 140, 100);
    const videoBox = readBox(activeVid, 140, 100);
    const videoContainer = activeVid?.closest?.("xg-video-container, .xg-video-container")
      || scope?.querySelector?.("xg-video-container, .xg-video-container");
    const vcBox = readBox(videoContainer, 140, 100);
    const controlsEl = scope?.querySelector?.(".xg-inner-controls, xg-controls, .xgplayer-controls");
    const controlsBox = readBox(controlsEl, 140, 16);
    const rightGridEl = scope?.querySelector?.(".xg-right-grid");
    const rightGridBox = readBox(rightGridEl, 16, 12);

    // 纵向以完整播放器（含底栏）为主，横向剥离外层包裹的右侧评论/推荐抽屉。
    const base = clampViewport(playerBox) || clampViewport(vcBox) || clampViewport(videoBox) || clampViewport(rootBox);
    if (!base) return null;

    let { left, right, top, bottom } = base;
    if (controlsBox) {
      const cLeft = vw > 0 ? Math.max(0, controlsBox.left) : controlsBox.left;
      const cRight = vw > 0 ? Math.min(vw, controlsBox.right) : controlsBox.right;
      const cBottom = vh > 0 ? Math.min(vh, controlsBox.bottom) : controlsBox.bottom;
      if (cRight - cLeft >= 140) {
        if (cRight < right - 8) right = cRight;
        if (cLeft > left + 8 && cLeft < right - 120) left = cLeft;
      }
      if (cBottom > bottom && (!vh || cBottom <= vh)) {
        bottom = cBottom;
      }
    }
    if (vcBox) {
      const vcRight = vw > 0 ? Math.min(vw, vcBox.right) : vcBox.right;
      const vcLeft = vw > 0 ? Math.max(0, vcBox.left) : vcBox.left;
      if (vcRight - vcLeft >= 140 && vcRight < right - 8) {
        right = vcRight;
      }
    }
    // 即使外层控制条通过 padding-right 给评论抽屉留白，.xg-right-grid 右边仍紧贴画面区全屏图标。
    if (rightGridBox && rightGridBox.right >= left + 120 && rightGridBox.right < right - 40) {
      right = Math.min(right, rightGridBox.right + 16);
    }
    // 显式避让展开在视频右侧的评论/侧边抽屉，绝不让浮动按钮落入评论区。
    const sideSelectors = '#videoSideBar, [id*="videoSideBar"], .video-side-bar, [data-e2e="video-comment-list"], [data-e2e="comment-list"], [data-e2e="comment-container"]';
    const sidePanels = new Set();
    for (const hostScope of [root, player, document]) {
      if (!hostScope?.querySelectorAll) continue;
      try {
        for (const panel of Array.from(hostScope.querySelectorAll(sideSelectors) || [])) {
          sidePanels.add(panel);
        }
      } catch { /* ignore */ }
    }
    for (const panel of sidePanels) {
      const pr = readBox(panel, 160, 200);
      if (!pr) continue;
      const overlapsVertically = pr.top < bottom - 80 && pr.bottom > top + 80;
      const dockedOnRight = pr.left >= left + 160 && pr.left < right && pr.right >= right - 40;
      if (overlapsVertically && dockedOnRight) {
        right = pr.left;
      }
    }
    if (right - left < 120) return base;
    const controlsTop = controlsBox && Number.isFinite(controlsBox.top)
      ? Math.max(top, controlsBox.top)
      : null;
    return { left, right, top, bottom, width: right - left, height: bottom - top, controlsTop };
  }

  function isUsableFloatingHost(el) {
    if (!el || el === document.body) return false;
    if (!el.getBoundingClientRect) return true;
    try {
      const bodyW = document.body?.getBoundingClientRect?.()?.width || 0;
      if (bodyW <= 0) return true;
      const r = el.getBoundingClientRect();
      if (!r || r.width < 120 || r.height < 80) return false;
      const vh = window.innerHeight || 9999;
      return r.bottom > 40 && r.top < vh;
    } catch {
      return true;
    }
  }

  function clearFloatingInlineOffsets(download, transcribe) {
    for (const node of [download, transcribe]) {
      try {
        node?.style?.removeProperty?.("bottom");
        node?.style?.removeProperty?.("right");
      } catch { /* ignore */ }
    }
  }

  function applyFloatingPosition(host, download, transcribe, stageRect = null) {
    try {
      const vw = window.innerWidth || 0;
      const vh = window.innerHeight || 0;
      const pageLevel = !host || host === document.body;
      const active = activeVideo();
      const stage = stageRect || resolveDouyinStageRect(pageLevel ? null : host, active.root);
      if (pageLevel) {
        if (!stage || vw <= 0 || vh <= 0) {
          clearFloatingInlineOffsets(download, transcribe);
          return;
        }
        const rightGap = Math.min(78, Math.max(8, Math.floor(stage.width - 112)));
        const trRight = Math.max(8, Math.round(vw - stage.right) + rightGap);
        const dlRight = trRight + 54;
        const defaultBottom = Math.max(0, Math.round(vh - stage.bottom)) + 52;
        const desiredBottom = stage.controlsTop && stage.controlsTop > stage.top + 48
          ? Math.min(stage.controlsTop - 10, vh - 52)
          : vh - defaultBottom;
        const rawBottom = Math.max(8, Math.round(vh - desiredBottom));
        const maxBottom = Math.max(52, vh - Math.max(8, Math.round(stage.top)) - 40);
        const bottom = Math.max(8, Math.min(rawBottom, maxBottom));
        download?.style?.setProperty?.("right", `${dlRight}px`, "important");
        transcribe?.style?.setProperty?.("right", `${trRight}px`, "important");
        download?.style?.setProperty?.("bottom", `${bottom}px`, "important");
        transcribe?.style?.setProperty?.("bottom", `${bottom}px`, "important");
        return;
      }
      const pRect = host.getBoundingClientRect?.();
      if (!pRect || pRect.width < 120 || pRect.height < 80) {
        clearFloatingInlineOffsets(download, transcribe);
        return;
      }
      const anchor = stage || {
        left: vw > 0 ? Math.max(0, pRect.left) : pRect.left,
        right: vw > 0 ? Math.min(vw, pRect.right) : pRect.right,
        top: vh > 0 ? Math.max(0, pRect.top) : pRect.top,
        bottom: vh > 0 ? Math.min(vh, pRect.bottom) : pRect.bottom,
        width: pRect.width,
        height: pRect.height,
        controlsTop: null,
      };
      // 横向锚定真实视频画面区右边缘（剥离右侧展开的评论抽屉），并防止超窄屏左溢。
      const rightGap = Math.min(78, Math.max(8, Math.floor(anchor.width - 112)));
      const rightInset = Math.max(0, Math.round(pRect.right - anchor.right));
      const trRight = rightInset + rightGap;
      const dlRight = trRight + 54;
      // 纵向：若存在可见控制栏，统一停靠在控制栏顶边上方 10px（无论宿主包含还是不含底栏，
      // 位置恒定不上下漂移）；无底栏时沿用画面底边上方 52px。
      let bottomPx = 52;
      if (anchor.controlsTop && anchor.controlsTop > anchor.top + 48) {
        const desiredBottom = Math.min(anchor.controlsTop - 10, vh > 0 ? vh - 52 : anchor.controlsTop - 10);
        const maxHostBottom = Math.max(8, Math.round(pRect.height - 40));
        bottomPx = Math.max(8, Math.min(Math.round(pRect.bottom - desiredBottom), maxHostBottom));
      } else {
        const targetBottom = vh > 0 ? Math.min(anchor.bottom, vh) : anchor.bottom;
        const extraBottom = targetBottom < pRect.bottom
          ? Math.min(Math.round(pRect.bottom - targetBottom), Math.max(0, Math.round(pRect.height - 110)))
          : 0;
        bottomPx = 52 + extraBottom;
      }

      if (trRight !== 78) transcribe?.style?.setProperty?.("right", `${trRight}px`, "important");
      else transcribe?.style?.removeProperty?.("right");
      if (dlRight !== 132) download?.style?.setProperty?.("right", `${dlRight}px`, "important");
      else download?.style?.removeProperty?.("right");

      if (bottomPx !== 52) {
        download?.style?.setProperty?.("bottom", `${bottomPx}px`, "important");
        transcribe?.style?.setProperty?.("bottom", `${bottomPx}px`, "important");
      } else {
        download?.style?.removeProperty?.("bottom");
        transcribe?.style?.removeProperty?.("bottom");
      }
    } catch { /* ignore */ }
  }

  function hasDirectVisibleText(el) {
    try {
      for (const node of Array.from(el.childNodes || [])) {
        if (node.nodeType === 3 && String(node.nodeValue || "").trim()) return true;
      }
    } catch { /* ignore */ }
    return false;
  }

  function collectLeftGridObstacles(leftGrid, depth = 0) {
    const kids = Array.from(leftGrid.children || []);
    if (!kids.length) {
      return elementHasVisibleContent(leftGrid) ? [leftGrid] : [];
    }
    const obstacles = [];
    for (const child of kids) {
      let cs = null;
      try {
        cs = typeof getComputedStyle === "function" ? getComputedStyle(child) : null;
        if (cs && (cs.display === "none" || cs.visibility === "hidden" || Number(cs.opacity || 1) <= 0.05)) continue;
        if (cs && (cs.position === "absolute" || cs.position === "fixed")) continue;
      } catch { /* ignore */ }
      const tag = String(child.tagName || "").toUpperCase();
      const childKids = Array.from(child.children || []);
      const isInteractiveLeaf = tag === "INPUT" || tag === "TEXTAREA" || tag === "BUTTON" || tag === "SVG" || tag === "CANVAS";
      const hasPaint = Boolean(
        cs && (
          (cs.backgroundColor && cs.backgroundColor !== "transparent" && cs.backgroundColor !== "rgba(0, 0, 0, 0)")
          || (parseFloat(cs.borderTopWidth || "0") > 0 && cs.borderTopStyle !== "none")
        )
      );
      // 透明的弹幕容器可以被 flex 压到零宽，内部开关仍可见且必须能点击。
      if (depth < 3 && !isInteractiveLeaf && childKids.length > 0 && !hasDirectVisibleText(child) && !hasPaint) {
        const nested = collectLeftGridObstacles(child, depth + 1);
        if (nested.length) {
          obstacles.push(...nested);
          continue;
        }
      }
      if (elementHasVisibleContent(child)) obstacles.push(child);
    }
    return obstacles.length ? obstacles : (depth === 0 && elementHasVisibleContent(leftGrid) ? [leftGrid] : []);
  }

  function controlBarHasCollision(container, download, transcribe, player) {
    try {
      const style = typeof getComputedStyle === "function" ? getComputedStyle(container) : null;
      // 控件栏处于自动隐藏态（visibility:hidden / opacity≈0）时不做遮挡判定，保留原位。
      if (style && (style.visibility === "hidden" || Number(style.opacity || 1) <= 0.05)) return false;
      const vh = window.innerHeight || 9999;
      const cRect = container.getBoundingClientRect?.();
      if (!cRect || cRect.width <= 0 || cRect.height <= 0 || cRect.bottom <= 0 || cRect.top >= vh) {
        return false;
      }
      const dRect = download.getBoundingClientRect?.();
      const tRect = transcribe.getBoundingClientRect?.();
      if (!dRect || !tRect || dRect.width < 8 || tRect.width < 8) return false;
      // 0) 按钮被挤换到控件栏下方第二行或向底边溢出（包含容器自身高度被撑高或掉出视口底部）
      if (dRect.top >= cRect.bottom - 4 || tRect.top >= cRect.bottom - 4
          || dRect.bottom > cRect.bottom + 5 || tRect.bottom > cRect.bottom + 5
          || dRect.top < cRect.top - 6 || tRect.top < cRect.top - 6) {
        return true;
      }
      if (cRect.bottom <= vh + 2 && (dRect.bottom > vh + 1 || tRect.bottom > vh + 1)) {
        return true;
      }
      // 1) 与同栏兄弟原生图标发生实质重叠，或相对原生首行中线发生纵向下掉（换行）
      let nativeRowMidY = null;
      for (const sibling of Array.from(container.children || [])) {
        if (sibling === download || sibling === transcribe) continue;
        const sStyle = typeof getComputedStyle === "function" ? getComputedStyle(sibling) : null;
        if (sStyle && (sStyle.display === "none" || sStyle.visibility === "hidden"
            || Number(sStyle.opacity || 1) <= 0.05
            || sStyle.position === "absolute" || sStyle.position === "fixed")) {
          continue;
        }
        const sRect = sibling.getBoundingClientRect?.();
        if (!sRect || sRect.width <= 1 || sRect.height <= 1) continue;
        if (nativeRowMidY === null && sRect.top >= cRect.top - 6 && sRect.bottom <= cRect.bottom + 6) {
          nativeRowMidY = (sRect.top + sRect.bottom) / 2;
        }
        if (rectsOverlap(dRect, sRect, 1, 12) || rectsOverlap(tRect, sRect, 1, 12)) return true;
      }
      if (nativeRowMidY !== null) {
        const dMidY = (dRect.top + dRect.bottom) / 2;
        const tMidY = (tRect.top + tRect.bottom) / 2;
        if (Math.abs(dMidY - nativeRowMidY) > 12 || Math.abs(tMidY - nativeRowMidY) > 12) {
          return true;
        }
      }
      // 2) 向左挤占并遮挡 .xg-left-grid（播放/时间/弹幕输入条）。
      // 实机取证：抖音 .xg-center-grid 是横跨整栏上方的进度条（bottom 覆盖
      // .xg-right-grid 顶部约 7px），绝不可把它当作同排横向障碍误判！
      const bar = container.closest?.(".xg-inner-controls, .xgplayer-controls, xg-controls") || container.parentElement;
      if (bar?.querySelectorAll) {
        const leftGrids = bar.querySelectorAll(".xg-left-grid");
        for (const leftGrid of leftGrids) {
          if (leftGrid === container || leftGrid.contains?.(container)) continue;
          for (const obstacle of collectLeftGridObstacles(leftGrid)) {
            const nRect = obstacle.getBoundingClientRect?.();
            if (rectsOverlap(dRect, nRect, 1, 12) || rectsOverlap(tRect, nRect, 1, 12)) return true;
          }
        }
      }
      // 3) 按钮或被挤动的同栏原生图标溢出真实视频画面区左右或上下边界
      const pRect = resolveDouyinStageRect(player) || player?.getBoundingClientRect?.();
      if (pRect && pRect.width >= 160) {
        if (dRect.left < pRect.left - 4 || tRect.left < pRect.left - 4
            || dRect.right > pRect.right + 4 || tRect.right > pRect.right + 4) {
          return true;
        }
        for (const sibling of Array.from(container.children || [])) {
          if (sibling === download || sibling === transcribe) continue;
          if (!isElementVisiblyRendered(sibling)) continue;
          const sr = sibling.getBoundingClientRect?.();
          if (sr && sr.width > 1 && (sr.left < pRect.left - 4 || sr.right > pRect.right + 4)) return true;
        }
        // 仅当原生底栏自身位于播放器纵框内时校验上下界；抖音外挂底栏（bottom 探出 xgplayer 下方）不得误判。
        if (pRect.height >= 120 && cRect.bottom <= pRect.bottom + 6 && cRect.top >= pRect.top - 6
            && (dRect.bottom > pRect.bottom + 4 || tRect.bottom > pRect.bottom + 4
                || dRect.top < pRect.top - 4 || tRect.top < pRect.top - 4)) {
          return true;
        }
      }
    } catch { /* ignore in minimal test sandboxes */ }
    return false;
  }

  // 半屏/中等窗口（如 1260px 推荐流）下，抖音原生底栏里的弹幕输入框常占满 400px+ 宽度，
  // 留给按钮的空隙只有 30–40px。优先把过宽的弹幕输入框可逆收窄到仍完整显示占位词与「发送」
  // 的安全宽度（>= 140px），让「下载 / 转写」稳稳留在底栏内，不飘到画面上。
  const DANMAKU_MIN_PILL_WIDTH = 140;
  const compactedDanmakuRecords = new Map();

  function saveInlineStyle(el, bar, props) {
    if (!el?.style) return;
    let rec = compactedDanmakuRecords.get(el);
    if (!rec) {
      rec = { bar, saved: new Map(), applied: new Map() };
      compactedDanmakuRecords.set(el, rec);
    }
    rec.bar = bar;
    for (const prop of props) {
      if (rec.saved.has(prop)) continue;
      rec.saved.set(prop, {
        value: el.style.getPropertyValue?.(prop) || "",
        priority: el.style.getPropertyPriority?.(prop) || "",
      });
    }
  }

  function restoreCompactedDanmaku(keepBar = null) {
    for (const [el, rec] of Array.from(compactedDanmakuRecords.entries())) {
      if (keepBar && rec.bar === keepBar) continue;
      try {
        for (const [prop, prev] of rec.saved.entries()) {
          // 若站点自身已改写该行内属性，绝不用旧快照覆盖站点新值。
          const current = el.style?.getPropertyValue?.(prop) || "";
          const applied = rec.applied?.get?.(prop);
          if (applied !== undefined && current !== applied) continue;
          if (prev.value) el.style?.setProperty?.(prop, prev.value, prev.priority);
          else el.style?.removeProperty?.(prop);
        }
      } catch { /* ignore */ }
      compactedDanmakuRecords.delete(el);
    }
  }

  function isDanmakuInputCandidate(el) {
    if (!el) return false;
    try {
      if (el.matches?.("input, textarea, [contenteditable]")) return true;
      if (el.querySelector?.("input, textarea, [contenteditable]")) return true;
      const text = String(el.textContent || "");
      if (/弹幕|发送/.test(text)) return true;
      const attrs = `${el.getAttribute?.("placeholder") || ""} ${el.getAttribute?.("data-placeholder") || ""} ${el.getAttribute?.("aria-label") || ""} ${el.getAttribute?.("data-e2e") || ""} ${el.id || ""} ${el.className || ""}`;
      if (/弹幕|发送|danmu|danmaku|barrage/i.test(attrs)) return true;
    } catch { /* ignore */ }
    return false;
  }

  function findCompactableDanmakuPill(bar, container) {
    if (!bar?.querySelectorAll) return null;
    const cRect = container?.getBoundingClientRect?.();
    if (!cRect || cRect.height <= 0) return null;
    const cMidY = (cRect.top + cRect.bottom) / 2;
    let nativeRightLeft = cRect.right;
    for (const sibling of Array.from(container.children || [])) {
      if (sibling.classList?.contains?.(CONTROL_CLASS)) continue;
      if (!isElementVisiblyRendered(sibling)) continue;
      const sr = sibling.getBoundingClientRect?.();
      if (sr && sr.width > 1 && sr.left < nativeRightLeft) nativeRightLeft = sr.left;
    }
    const candidates = [];
    const fallbackWide = [];
    const seen = new Set();
    const visit = (el) => {
      if (!el || seen.has(el) || el === bar || el === container || container.contains?.(el)) return;
      seen.add(el);
      try {
        if (el.matches?.("xg-progress, .xgplayer-progress, xg-progress-outer, xg-progress-inner")) return;
        const cs = typeof getComputedStyle === "function" ? getComputedStyle(el) : null;
        if (cs && (cs.display === "none" || cs.visibility === "hidden" || Number(cs.opacity || 1) <= 0.05)) return;
        const r = el.getBoundingClientRect?.();
        if (!r || r.width < 180 || r.height < 18 || r.height > 64) return;
        const midY = (r.top + r.bottom) / 2;
        if (Math.abs(midY - cMidY) > 22) return;
        if (r.left >= nativeRightLeft - 20) return;
        // 跳过包住播放时间（01:42 / 10:01）的大外层容器，精准定位到弹幕输入胶囊本体。
        if (/\d{1,2}:\d{2}\s*\/\s*\d{1,2}:\d{2}/.test(String(el.textContent || ""))) return;
        if (isDanmakuInputCandidate(el)) {
          candidates.push({ el, rect: r });
        } else if (r.width >= 240 && r.height >= 22 && r.height <= 48) {
          const hasBg = Boolean(cs && cs.backgroundColor && cs.backgroundColor !== "transparent" && cs.backgroundColor !== "rgba(0, 0, 0, 0)");
          if (hasBg) fallbackWide.push({ el, rect: r });
        }
      } catch { /* ignore */ }
    };
    // 扫描整条控制栏（含 xg-controls 外层），兼容抖音混淆类名、伪元素占位符与 Shadow/懒挂载结构。
    for (const node of Array.from(bar.querySelectorAll?.("*") || [])) {
      visit(node);
    }
    const allHits = candidates.length ? candidates : fallbackWide;
    if (!allHits.length) return null;
    // 若存在嵌套命中，优先选择含「发送」按钮或最贴近完整输入胶囊的最小外层容器。
    const hasSendBtn = (el) => {
      try {
        const text = String(el.textContent || "");
        return text.includes("发送");
      } catch { return false; }
    };
    const withSend = allHits.filter((item) => hasSendBtn(item.el));
    const pool = withSend.length ? withSend : allHits;
    pool.sort((a, b) => a.rect.width - b.rect.width);
    // 若最小元素刚好被一个同宽（差 ≤ 24px）的胶囊外壳包住，优先控外壳。
    let picked = pool[0];
    for (const item of pool) {
      if (item.el.contains?.(picked.el) && item.rect.width <= picked.rect.width + 24) {
        picked = item;
      }
    }
    return picked.el;
  }

  function tryCompactDouyinDanmakuInput(container, download, transcribe, player) {
    try {
      const bar = container?.closest?.("xg-controls, .xgplayer-controls")
        || container?.closest?.(".xg-inner-controls")
        || container?.parentElement;
      if (!bar) return false;
      const pill = findCompactableDanmakuPill(bar, container);
      if (!pill) return false;
      const pillRect = pill.getBoundingClientRect?.();
      const dRect = download.getBoundingClientRect?.();
      const tRect = transcribe.getBoundingClientRect?.();
      const stage = resolveDouyinStageRect(player) || player?.getBoundingClientRect?.();
      if (!pillRect || !dRect || !tRect || pillRect.width < 180) return false;

      const computeNeeded = () => {
        const curPill = pill.getBoundingClientRect?.();
        const curD = download.getBoundingClientRect?.();
        const curT = transcribe.getBoundingClientRect?.();
        const curC = container.getBoundingClientRect?.();
        if (!curPill || !curD || !curT) return 0;
        const btnLeft = Math.min(curD.left, curT.left);
        let rightmostInGrid = Math.max(curD.right, curT.right, curC?.right || 0);
        for (const sibling of Array.from(container.children || [])) {
          if (!isElementVisiblyRendered(sibling)) continue;
          const sr = sibling.getBoundingClientRect?.();
          if (sr && sr.right > rightmostInGrid) rightmostInGrid = sr.right;
        }
        const overlapNeeded = curPill.right > btnLeft - 12 ? Math.ceil(curPill.right - btnLeft) + 12 : 0;
        const overflowNeeded = stage && rightmostInGrid > stage.right + 2 ? Math.ceil(rightmostInGrid - stage.right) + 12 : 0;
        return Math.max(overlapNeeded, overflowNeeded);
      };

      const needed = computeNeeded() || 116;
      let targetW = Math.floor(pillRect.width - needed);
      if (targetW < DANMAKU_MIN_PILL_WIDTH) return false;

      const setProp = (el, prop, value) => {
        if (!el?.style?.setProperty) return;
        saveInlineStyle(el, bar, [prop]);
        el.style.setProperty(prop, value, "important");
        const rec = compactedDanmakuRecords.get(el);
        if (rec) rec.applied.set(prop, el.style.getPropertyValue?.(prop) || value);
      };

      const applyWidthCap = (w) => {
        setProp(pill, "box-sizing", "border-box");
        setProp(pill, "max-width", `${w}px`);
        setProp(pill, "width", `${w}px`);
        setProp(pill, "min-width", "0");
        setProp(pill, "flex", `0 1 ${w}px`);
      };
      applyWidthCap(targetW);

      // 让胶囊与控制栏之间的内层包装协同收缩（绝不改写 .xg-inner-controls / xg-controls 外框宽度）。
      let anc = pill.parentElement;
      for (let depth = 0; anc && anc !== bar && depth < 8; depth += 1) {
        if (anc.matches?.(".xg-inner-controls, xg-controls, .xgplayer-controls")) break;
        setProp(anc, "min-width", "0");
        setProp(anc, "flex-shrink", "1");
        if (!anc.matches?.(".xg-left-grid")) {
          setProp(anc, "width", "auto");
          setProp(anc, "max-width", "100%");
        }
        anc = anc.parentElement;
      }

      // 胶囊内部的输入文本框同步允许弹性压缩，确保右侧「发送」按钮不被挤出。
      for (const inner of Array.from(pill.querySelectorAll?.("*") || [])) {
        try {
          const ir = inner.getBoundingClientRect?.();
          if (!ir || ir.width < 110) continue;
          const tag = String(inner.tagName || "").toUpperCase();
          if (tag === "BUTTON" || tag === "SVG" || tag === "PATH") continue;
          if (/^\s*发送\s*$/.test(String(inner.textContent || ""))) continue;
          setProp(inner, "min-width", "0");
          setProp(inner, "max-width", "100%");
          setProp(inner, "width", "auto");
          setProp(inner, "flex", "1 1 auto");
        } catch { /* ignore */ }
      }

      // 若因 padding/gap 残余几像素仍判定冲突，且离安全底线尚有余量，补收一次再复验。
      let afterPill = pill.getBoundingClientRect?.();
      if (afterPill && afterPill.width < pillRect.width - 2
          && controlBarHasCollision(container, download, transcribe, player)) {
        const extra = computeNeeded();
        const refinedW = extra > 0 ? Math.floor(afterPill.width - extra) : 0;
        if (refinedW >= DANMAKU_MIN_PILL_WIDTH && refinedW < targetW) {
          targetW = refinedW;
          applyWidthCap(targetW);
          afterPill = pill.getBoundingClientRect?.();
        }
      }

      const sendOverflow = afterPill && Array.from(pill.querySelectorAll?.("button, span, div") || []).some((node) => {
        if (node.childElementCount > 0) return false;
        if (!/^\s*发送\s*$/.test(String(node.textContent || ""))) return false;
        const nr = node.getBoundingClientRect?.();
        return Boolean(nr && nr.width > 1 && nr.right > afterPill.right + 4);
      });

      if (afterPill && afterPill.width >= DANMAKU_MIN_PILL_WIDTH && !sendOverflow
          && !controlBarHasCollision(container, download, transcribe, player)) {
        // Remember our own change so the next sync doesn't undo it.
        clearRejectedOnLayoutChange(player, null, null, true);
        return true;
      }
      // 未能解决碰撞或会挤坏「发送」按钮时，立刻完整回滚，绝不留下半残样式。
      restoreCompactedDanmaku();
      return false;
    } catch {
      restoreCompactedDanmaku();
      return false;
    }
  }

  const lastLayoutMetrics = new WeakMap();
  // A drawer or split view can resize the bar without resizing the window.
  const barObserver = typeof ResizeObserver === "function" ? new ResizeObserver(queueSync) : null;
  let observedBar = null;
  function clearRejectedOnLayoutChange(player, root = null, video = null, rememberOnly = false) {
    if (!player) return;
    try {
      const stage = resolveDouyinStageRect(player, root, video);
      const pRect = player.getBoundingClientRect?.();
      const stageW = Math.round(stage?.width || pRect?.width || 0);
      if (stageW < 120) return;
      const grid = player.querySelector?.(".xg-right-grid") || root?.querySelector?.(".xg-right-grid");
      let nativeRightW = 0;
      let nativeCount = 0;
      if (grid?.children) {
        for (const child of Array.from(grid.children)) {
          if (child.classList?.contains?.(CONTROL_CLASS)) continue;
          if (!isElementVisiblyRendered(child)) continue;
          const r = child.getBoundingClientRect?.();
          if (r && r.width > 1) {
            nativeRightW += Math.round(r.width);
            nativeCount += 1;
          }
        }
      }
      let leftEdge = 0;
      const bar = grid?.closest?.(".xg-inner-controls, .xgplayer-controls, xg-controls")
        || player.querySelector?.(".xg-inner-controls, xg-controls, .xgplayer-controls");
      if (barObserver && bar !== observedBar) {
        barObserver.disconnect();
        observedBar = bar;
        if (bar) barObserver.observe(bar);
      }
      if (bar?.querySelectorAll) {
        for (const lg of bar.querySelectorAll(".xg-left-grid")) {
          for (const obs of collectLeftGridObstacles(lg)) {
            const r = obs.getBoundingClientRect?.();
            if (r && r.right > leftEdge) leftEdge = Math.round(r.right);
          }
        }
      }
      const prev = lastLayoutMetrics.get(player);
      const barW = Math.round(bar?.getBoundingClientRect?.().width || 0);
      const next = { stageW, barW, nativeRightW, nativeCount, leftEdge };
      lastLayoutMetrics.set(player, next);
      if (!rememberOnly && prev && (
        next.stageW !== prev.stageW || next.barW !== prev.barW
        || Math.abs(next.nativeRightW - prev.nativeRightW) > 1
        || next.nativeCount !== prev.nativeCount
        || Math.abs(next.leftEdge - prev.leftEdge) > 1
      )) {
        restoreCompactedDanmaku();
        rejectedContainers.delete(player);
        for (const g of Array.from(player.querySelectorAll?.(".xg-right-grid") || [])) {
          rejectedContainers.delete(g);
        }
        if (grid) {
          rejectedContainers.delete(grid);
          delete grid.dataset?.shengjianCompact;
          renderButtonReceipt();
        }
      }
    } catch { /* ignore */ }
  }

  function playerControlTarget() {
    const active = activeVideo();
    const root = active.root;
    const video = root?.querySelector("video") || visibleVideo();
    const player = findDouyinPlayerRoot(video, root);
    clearRejectedOnLayoutChange(player, root, video);
    const inPlayer = Array.from(player?.querySelectorAll?.(".xg-right-grid") || []);
    const inRoot = !inPlayer.length && root && root !== player
      ? Array.from(root.querySelectorAll?.(".xg-right-grid") || [])
      : [];
    const grids = inPlayer.length
      ? inPlayer
      : inRoot.length
        ? inRoot
        : (!player && !root ? Array.from(document.querySelectorAll?.(".xg-right-grid") || []) : []);
    const videoOnScreen = Boolean(video && isVisible(video));
    const isGridUsable = (item) => {
      if (!item || isContainerRejected(item, active.videoId)) return false;
      try {
        const style = typeof getComputedStyle === "function" ? getComputedStyle(item) : null;
        if (style && style.display === "none") return false;
      } catch { /* ignore */ }
      if (isVisible(item)) return true;
      // 抖音原生底栏在首次切到新视频或鼠标移出后会短暂淡出/收起；属于当前活跃
      // 播放器的 .xg-right-grid 只要未 display:none 就优先挂载其内，避免误弹浮动遮挡画面。
      if (item.querySelector?.(`.${CONTROL_CLASS}`)) return true;
      if (videoOnScreen && (inPlayer.includes(item) || inRoot.includes(item))) return true;
      return false;
    };
    const grid = grids.find(isGridUsable);
    if (grid) return { container: grid, anchor: resolveDouyinGridAnchor(grid), floating: false, player };
    const host = player || video?.parentElement || root;
    if (host && !isContainerRejected(host, active.videoId) && isUsableFloatingHost(host)) {
      return { container: host, anchor: null, floating: true, player: host };
    }
    // 先生 2026-10-19：视频页绝不能没有入口——结构识别失败（如长视频页
    // 无 feed-active-video 容器）时退到页面级浮动按钮，而不是把按钮移除。
    // 先生 2026-11-19：兜底扩大到信息流——只要已识别到目标视频（含滑动的
    // 个别结构异常卡片或可见播放中的 <video>），一律给页面级入口，绝不让按钮凭空消失。
    if (active.videoId || Boolean(video) || location.pathname.match(/\/(?:video|share\/video)\/\d{10,24}/)
        || (location.search || "").includes("modal_id=")) {
      return { container: document.body, anchor: null, floating: true, player: null };
    }
    return null;
  }

  function showOfflineLaunchCard(videoId, queued = true, trigger = null) {
    // 离线点击后立即展示「打开 FoilPage」入口，避免 3.5 秒空等或滑走错过唤起。
    offerDesktopLaunch(videoId, Boolean(queued), trigger);
  }

  function offerDesktopLaunch(videoId, queued, trigger) {
    feedbackVideoId = videoId;
    feedbackRevision++;
    showConfirmWindow(
      "FoilPage 桌面端未连接",
      queued ? "任务已保留。打开应用后，连接恢复时会继续处理。"
        : "请打开 FoilPage，在「浏览器」页允许连接，配对后重试。",
      "打开 FoilPage",
      () => {
        try {
          const launcher = document.createElement("a");
          launcher.href = "foilpage://launch";
          launcher.style.display = "none";
          document.body.appendChild(launcher);
          launcher.click();
          setTimeout(() => launcher.remove(), 1000);
          showToast("正在打开 FoilPage…若浏览器询问，请选择「打开」。", false, "launch");
          sendRuntimeMessage({ type: "shengjian-launch-attempt", videoId }, () => {});
        } catch {
          showToast("无法自动启动，请从开始菜单打开 FoilPage。", true);
        }
      },
      trigger,
      0,
    );
    if (queued) reportCaptureDiagnostic(captureDiagnostic("desktop_offline_queued", "", 0, activeVideo(), "offline_queue"));
  }

  /* 按钮被隐藏/移除时留痕（先生 2026-10-19 实例：个别视频页无按钮）——
   * 每页每原因只报一次，进 desktop.log 的诊断金矿，下次报告可直接定位。 */
  const controlsHiddenReported = new Map();
  function reportControlsHiddenOnce(reason) {
    const key = `${location.pathname}:${location.search}:${reason}`;
    if (controlsHiddenReported.has(key)) return;
    controlsHiddenReported.set(key, 1);
    reportCaptureDiagnostic(captureDiagnostic("controls_hidden", reason, 0, activeVideo(), "controls_sync"));
  }

  // 直播与广告形态没有可下载的常规视频，注入的按钮还会顶开直播间的
  // 原生功能位（点赞/礼物/连麦）。检测到即整组隐藏；轮询同步会在回到
  // 普通视频时自动恢复按钮。
  const BLOCK_BADGE_TEXTS = new Set(["广告", "直播中", "进入直播间", "点击进入直播间", "直播回放"]);
  const BLOCK_LINK_SELECTORS = [
    'a[href*="live.douyin.com"]',
    'a[href^="/live"]',
    'a[href*="ec.douyin.com"]',
    'a[href*="ecom.douyin.com"]',
  ];

  function isLiveRoomLocation() {
    return location.hostname === "live.douyin.com" || /^\/live(?:\/|$)/.test(location.pathname);
  }

  function rootSignalsLiveOrAd(root) {
    if (!root?.querySelector) return false;
    for (const selector of BLOCK_LINK_SELECTORS) {
      if (root.querySelector(selector)) return true;
    }
    for (const element of root.querySelectorAll("span, div, i, p")) {
      if (!element.childElementCount && BLOCK_BADGE_TEXTS.has((element.textContent || "").trim())) return true;
    }
    return false;
  }

  function hasExplicitAdBadge(root) {
    if (!root?.querySelectorAll) return false;
    for (const element of root.querySelectorAll("span, div, i, p")) {
      if (!element.childElementCount && (element.textContent || "").trim() === "广告") return true;
    }
    return false;
  }

  function isFiniteVodVideo(active) {
    if (!active?.videoId) return false;
    const video = active.root?.querySelector?.("video");
    return Boolean(video && Number.isFinite(video.duration) && video.duration > 0);
  }

  function shouldHideControls(active = activeVideo()) {
    if (isLiveRoomLocation()) return true;
    // 常规视频详情页（/video/ 或 /share/video/）永远是点播视频，不因作者
    // 头像带「直播中」角标或商品橱窗链接而误藏按钮。
    if (/^\/(?:video|share\/video)\/\d{10,24}/.test(String(location.pathname || ""))) return false;
    // 信息流中有明确视频 ID 且播放器时长为有限值的常规点播视频（除非带
    // 明确「广告」角标），不因作者开播头像或带货链接误判为直播间。
    if (isFiniteVodVideo(active) && !hasExplicitAdBadge(active.root)) return false;
    if (rootSignalsLiveOrAd(active.root)) return true;
    // 只在明确的直播/广告信号上隐藏。曾试过「识别不出视频 id 也隐藏」，
    // 实机上抖音改版会让 feed 容器检测短暂失效，把普通视频的按钮一起
    // 藏掉——点击时的「未识别当前视频」引导比整组消失安全得多。
    return false;
  }

  let feedbackVideoId = "";
  let feedbackRevision = 0;
  const taskFeedbackStages = new Map();
  function showTaskFeedbackOnce(taskId, stage, message, error = false, videoId = activeVideo().videoId) {
    const key = String(taskId || "");
    // A recovered download supersedes its old failure; a late failure cannot replace success.
    const rank = { submitted: 1, fallback: 2, failure: 3, download: 4 }[stage];
    if (key && (taskFeedbackStages.get(key) || 0) >= rank) return false;
    if (key) {
      taskFeedbackStages.delete(key);
      taskFeedbackStages.set(key, rank);
      while (taskFeedbackStages.size > 64) taskFeedbackStages.delete(taskFeedbackStages.keys().next().value);
    }
    feedbackVideoId = videoId;
    feedbackRevision++;
    showToast(decorateCaptureRetryNotice(message, videoId, stage), error, stage);
    return true;
  }
  function restoreTaskFeedback(videoId) {
    if (!videoId || videoId === feedbackVideoId) return;
    pendingConfirmResolver?.cancel();
    if (pendingClick && pendingClick.videoId !== videoId) pendingClick.restore();
    resetButtonFeedback();
    feedbackAction = "download";
    feedbackVideoId = videoId;
    const revision = ++feedbackRevision;
    document.querySelector('.shengjian-feedback-host')?.remove();
    for (const button of document.querySelectorAll('.shengjian-player-button')) {
      button.title = button.getAttribute('aria-label');
    }
    sendRuntimeMessage({type:"shengjian-task-state",url:`https://www.douyin.com/video/${videoId}`}, response => {
      if (activeVideo().videoId !== videoId || revision !== feedbackRevision || !response?.job) return;
      const job=response.job;
      // 切回历史视频时不重放旧任务的成功弹窗。
      if (!job.download_complete && !["done", "failed", "cancelled"].includes(job.status)) {
        if (job.queued || job.waiting_connection) showToast("任务已暂存，正在重新连接 FoilPage", false, "waiting");
        else showTaskFeedbackOnce(job.id, "submitted", "已提交下载", false, videoId);
      }
    });
  }
  function syncFeedbackCardPosition() {
    try {
      const root = document.querySelector?.(".shengjian-feedback-host")?.shadowRoot;
      if (root?.querySelector?.(".card.show")) positionFeedbackCard(root);
    } catch { /* ignore */ }
  }

  let activeGrid = null;
  function releaseGrid() {
    if (!activeGrid) return;
    delete activeGrid.dataset.shengjianGrid;
    delete activeGrid.dataset.shengjianCompact;
    activeGrid = null;
  }

  function syncControls() {
    syncQueued = false;
    // Release previous fallback positioning before selecting the current player.
    // A native absolute video container can collapse when forced to relative.
    document.querySelectorAll(".shengjian-player-host").forEach((node) => {
      node.classList.remove("shengjian-player-host");
    });
    restoreTaskFeedback(activeVideo().videoId);
    scanCapturedSources();
    syncFeedbackCardPosition();
    if (shouldHideControls()) {
      releaseGrid();
      restoreCompactedDanmaku();
      globalThis.FoilPageActions?.clearLibrary?.();
      document.querySelectorAll(`.${CONTROL_CLASS}`).forEach((node) => node.remove());
      reportControlsHiddenOnce("live_or_ad");
      return;
    }
    const target = playerControlTarget();
    if (activeGrid !== target?.container || target?.floating) releaseGrid();
    if (!target) {
      restoreCompactedDanmaku();
      document.querySelectorAll(`.${CONTROL_CLASS}`).forEach((node) => node.remove());
      globalThis.FoilPageActions?.clearLibrary?.();
      reportControlsHiddenOnce("no_player_target");
      return;
    }
    const { container, anchor, floating, player } = target;
    const currentBar = container.closest?.("xg-controls, .xgplayer-controls")
      || container.closest?.(".xg-inner-controls")
      || container.parentElement;
    restoreCompactedDanmaku(floating ? null : currentBar);
    let download = container.querySelector(`.${CONTROL_CLASS}.shengjian-download`);
    let transcribe = container.querySelector(`.${CONTROL_CLASS}.shengjian-transcribe`);
    // Redocking a floating action keeps its in-flight request and receipt.
    document.querySelectorAll(`.${CONTROL_CLASS}`).forEach((node) => {
      if (node.parentElement === container) return;
      node.remove();
      if (node.dataset.shengjianAction === "download") download ||= node;
      if (node.dataset.shengjianAction === "transcribe") transcribe ||= node;
    });
    if (!download) download = createControl("download", "下载");
    if (!transcribe) transcribe = createControl("transcribe", "转写");
    const id = activeVideo().videoId;
    globalThis.FoilPageActions?.watchLibrary?.(transcribe, id ? `https://www.douyin.com/video/${id}` : "",
      () => activeVideo().videoId === id);
    const placeControls = (targetContainer, pageLevel) => {
      download.classList.toggle("shengjian-page-floating", pageLevel);
      transcribe.classList.toggle("shengjian-page-floating", pageLevel);
      download.classList.toggle("shengjian-floating-control", floating && !pageLevel);
      transcribe.classList.toggle("shengjian-floating-control", floating && !pageLevel);
      if (floating && !pageLevel
          && getComputedStyle(targetContainer).position === "static") {
        targetContainer.classList.add("shengjian-player-host");
      }
      if (!download.parentElement) targetContainer.append(download);
      if (!transcribe.parentElement) targetContainer.append(transcribe);
    };
    if (floating) {
      placeControls(container, container === document.body);
      renderButtonReceipt();
      applyFloatingPosition(container, download, transcribe, resolveDouyinStageRect(player, activeVideo().root));
      verifyControlsVisible(container, download, transcribe, player);
      return;
    }
    activeGrid = container;
    container.dataset.shengjianGrid = "true";
    clearFloatingInlineOffsets(download, transcribe);
    download.classList.remove("shengjian-page-floating", "shengjian-floating-control");
    transcribe.classList.remove("shengjian-page-floating", "shengjian-floating-control");
    if (anchor) {
      if (transcribe.previousElementSibling !== anchor) anchor.insertAdjacentElement("afterend", transcribe);
      if (download.previousElementSibling !== transcribe) transcribe.insertAdjacentElement("afterend", download);
    } else {
      let isRowReverse = false;
      try {
        isRowReverse = typeof getComputedStyle === "function"
          && getComputedStyle(container).flexDirection === "row-reverse";
      } catch { /* ignore */ }
      if (isRowReverse) {
        // row-reverse 栏末尾即视觉最左端（面向空白区，不挤占右侧全屏/音量图标）。
        if (container.lastElementChild !== download || download.previousElementSibling !== transcribe) {
          container.append(transcribe, download);
        }
      } else {
        if (container.firstElementChild !== download || download.nextElementSibling !== transcribe) {
          container.prepend?.(download);
          container.insertBefore?.(transcribe, download.nextSibling);
        }
      }
    }
    verifyControlsVisible(container, download, transcribe, player);
  }

  // 滑切新视频时容器在过渡动画期间可能短暂位于视口之外（~250ms）；
  // 仅纵向越界且尺寸正常时宽容一次短复检，避免把可用播放器误踢到 body。
  const offscreenGrace = new WeakMap();

  function fitNativeControls(grid, download, transcribe, player) {
    if (!controlBarHasCollision(grid, download, transcribe, player)) return true;
    // Shrink our own controls before touching the site's input field.
    if (grid.dataset && !grid.dataset.shengjianCompact) {
      grid.dataset.shengjianCompact = "true";
      renderButtonReceipt();
      if (!controlBarHasCollision(grid, download, transcribe, player)) return true;
    }
    return tryCompactDouyinDanmakuInput(grid, download, transcribe, player);
  }

  // 先生 2026-11-19「信息流部分视频无按钮」：容器存在但被折叠/遮挡时按
  // 钮既看不见也点不到，此前无任何诊断。放置后校验可见性与防遮挡，失败即
  // 把该容器记入短冷却并迁到播放器内非遮挡浮动位；非可视环境跳过校验。
  function verifyControlsVisible(container, download, transcribe, player = null) {
    if (container === document.body) return;
    let measurable = false;
    try {
      measurable = Boolean(document.body) && document.body.getBoundingClientRect().width > 0;
    } catch { /* noop */ }
    if (!measurable) return;
    // 原生底栏 .xg-right-grid 在播放器自动隐藏控件或暂停时可能瞬时滚出/收起；
    // 只要容器本身仍参与布局（非 display:none 且宽度 > 0）且未与原生控件发生重叠，
    // 保留原位随底栏自然显隐；一旦发生真实遮挡/溢出则自动迁至播放器内底栏上方安全位。
    if (container.matches?.(".xg-right-grid")) {
      try {
        const style = typeof getComputedStyle === "function" ? getComputedStyle(container) : null;
        const cRect = container.getBoundingClientRect();
        if ((!style || style.display !== "none") && cRect.width > 0) {
          if (fitNativeControls(container, download, transcribe, player)) {
            offscreenGrace.delete(container);
            return;
          }
          restoreCompactedDanmaku();
          delete container.dataset?.shengjianGrid;
          delete container.dataset?.shengjianCompact;
          renderButtonReceipt();
          const active = activeVideo();
          const stageRect = resolveDouyinStageRect(player, active.root);
          rejectContainer(container, active.videoId);
          reportControlsHiddenOnce("controls_overlap");
          const safeHost = player && player !== container && !isContainerRejected(player, active.videoId)
            && isUsableFloatingHost(player)
            ? player
            : document.body;
          download.remove();
          transcribe.remove();
          const pageLevel = safeHost === document.body;
          download.classList.toggle("shengjian-floating-control", !pageLevel);
          transcribe.classList.toggle("shengjian-floating-control", !pageLevel);
          download.classList.toggle("shengjian-page-floating", pageLevel);
          transcribe.classList.toggle("shengjian-page-floating", pageLevel);
          if (!pageLevel && typeof getComputedStyle === "function"
              && getComputedStyle(safeHost).position === "static") {
            safeHost.classList.add("shengjian-player-host");
          }
          safeHost.append(download, transcribe);
          applyFloatingPosition(safeHost, download, transcribe, stageRect);
          return;
        }
      } catch { /* 继续走常规 rect 校验 */ }
    }
    try {
      const rect = download.getBoundingClientRect();
      const vw = window.innerWidth || 9999;
      if (rect.width >= 8 && rect.height >= 8) {
        if (rect.bottom > 0 && rect.top < window.innerHeight && rect.right > 0 && rect.left < vw) {
          offscreenGrace.delete(container);
          return;
        }
        // 尺寸正常但正在上下滑入/滑出视口：宽容过渡窗口，复检仍离屏才降级。
        const now = Date.now();
        const firstSeen = offscreenGrace.get(container);
        if (!firstSeen) {
          offscreenGrace.set(container, now);
          setTimeout(queueSync, 280);
          return;
        }
        if (now - firstSeen < 450) return;
      }
    } catch { /* 校验失败按不可见处理 */ }
    offscreenGrace.delete(container);
    const active = activeVideo();
    const stageRect = resolveDouyinStageRect(player, active.root);
    rejectContainer(container, active.videoId);
    reportControlsHiddenOnce("invisible_container");
    download.remove();
    transcribe.remove();
    download.classList.remove("shengjian-floating-control");
    transcribe.classList.remove("shengjian-floating-control");
    download.classList.add("shengjian-page-floating");
    transcribe.classList.add("shengjian-page-floating");
    document.body.append(download, transcribe);
    applyFloatingPosition(document.body, download, transcribe, stageRect);
  }

  let syncTimer = null;
  let domObserver = null;
  const teardown = () => {
    if (disposed) return;
    barObserver?.disconnect();
    releaseGrid();
    restoreCompactedDanmaku();
    globalThis.FoilPageActions?.clearLibrary?.();
    disposed = true;
    resetButtonFeedback();
    if (syncTimer != null) clearInterval(syncTimer);
    domObserver?.disconnect?.();
    window.removeEventListener?.("resize", onResize);
    window.removeEventListener?.("popstate", queueSync);
    window.removeEventListener?.("hashchange", queueSync);
    window.removeEventListener?.("message", acceptMainWorldCapture);
    document.removeEventListener?.("visibilitychange", onVisibilityChange);
    document.removeEventListener?.("transitionend", onTransitionEnd, true);
    document.removeEventListener?.("loadedmetadata", queueSync, true);
    document.removeEventListener?.("playing", queueSync, true);
    chrome.runtime?.onMessage?.removeListener?.(onRuntimeMessage);
    if (activeTeardowns[PLATFORM] === teardown) delete activeTeardowns[PLATFORM];
    if (globalThis.__shengjianDouyinCleanup === teardown) delete globalThis.__shengjianDouyinCleanup;
  };
  const LAYOUT_TRANSITION_PROPS = new Set([
    "width", "max-width", "min-width", "flex-basis", "transform", "right", "left", "margin-right", "padding-right",
  ]);
  const onTransitionEnd = (event) => {
    if (LAYOUT_TRANSITION_PROPS.has(String(event?.propertyName || ""))) {
      queueSync();
      syncFeedbackCardPosition();
    }
  };
  const onResize = () => {
    restoreCompactedDanmaku();
    try {
      for (const el of Array.from(document.querySelectorAll?.(".xg-right-grid, .xgplayer") || [])) {
        rejectedContainers.delete(el);
        delete el.dataset?.shengjianCompact;
      }
      renderButtonReceipt();
    } catch { /* ignore */ }
    queueSync();
    syncFeedbackCardPosition();
  };
  const onVisibilityChange = () => {
    if (!document.hidden) queueSync();
  };

  function queueSync() {
    if (disposed || isContextInvalidated()) { teardown(); return; }
    if (syncQueued) return;
    syncQueued = true;
    requestAnimationFrame(() => {
      if (disposed || isContextInvalidated()) { teardown(); return; }
      syncControls();
    });
  }

  queueSync();
  domObserver = new MutationObserver(queueSync);
  domObserver.observe(document.documentElement, {
    childList: true,
    subtree: true,
  });
  window.addEventListener("resize", onResize, { passive: true });
  window.addEventListener?.("popstate", queueSync, { passive: true });
  window.addEventListener?.("hashchange", queueSync, { passive: true });
  document.addEventListener?.("visibilitychange", onVisibilityChange, { passive: true });
  document.addEventListener?.("transitionend", onTransitionEnd, true);
  document.addEventListener?.("loadedmetadata", queueSync, true);
  document.addEventListener?.("playing", queueSync, true);
  window.addEventListener("message", acceptMainWorldCapture);
  syncTimer = setInterval(queueSync, 1200);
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
    if (message?.type === "shengjian-current-douyin-video") {
      const video = activeVideo();
      sendResponse?.({videoId: shouldHideControls(video) ? "" : video.videoId || ""});
      return undefined;
    }
    if (message?.type === "shengjian-toast") {
      if (message.taskUrl && message.taskUrl !== `https://www.douyin.com/video/${activeVideo().videoId}`) return undefined;
      if (["submitted", "download", "failure"].includes(message.stage)) globalThis.FoilPageActions?.refreshLibrary?.(message.taskUrl);
      const submissionRejected = message.stage === "failure" && !/^[a-f0-9]{12}$/.test(String(message.taskId || ""));
      const terminalTaskFailure = message.stage === "failure" && /^[a-f0-9]{12}$/.test(String(message.taskId || ""));
      const legacyReceipt = !message.stage && ["已提交下载", "下载成功"].includes(String(message.message || ""));
      if (!["submitted", "fallback", "download"].includes(message.stage) && !submissionRejected && !legacyReceipt && !terminalTaskFailure) return undefined;
      const stage = message.stage || (String(message.message || "") === "已提交下载" ? "submitted" : "download");
      const videoId = activeVideo().videoId;
      if (stage === "submitted" || stage === "download" || stage === "fallback") {
        // Direct response and background broadcast can race. The task-stage
        // guard keeps one receipt while allowing download success to replace
        // an earlier submission notice.
        showTaskFeedbackOnce(message.taskId, stage, message?.message || "", Boolean(message?.error), videoId);
      } else if (terminalTaskFailure) {
        showTaskFeedbackOnce(message.taskId, "failure", message?.message || "", Boolean(message?.error), videoId);
      } else {
        feedbackVideoId = videoId;
        feedbackRevision++;
        showToast(decorateCaptureRetryNotice(message?.message || "", videoId, stage), Boolean(message?.error));
      }
      sendResponse?.({ ok: true });
      return undefined;
    }
    if (message?.type === "shengjian-fresh-media") {
      // Requests for an original video may use only its captured cache. A
      // different current video must never lend it the current player URL.
      // 先生 2026-11-18：档案里有新鲜签名（或播放器正用在播地址）时保持
      // 原同步应答契约；候选过龄才先请求 MAIN 刷新再应答——重放档案里的
      // 旧签名在风控波期间几乎必死，回退通道要的是「未参与过被拒请求的
      // 新签名」。刷新失败（无近期 detail 请求/被平台拒）静默降级读档案。
      scanCapturedSources();
      const current = activeVideo();
      const expected = String(message.videoId || "");
      const active = expected && expected !== current.videoId
        ? {videoId:expected, title:"", root:null, playerMatchesTarget:false} : current;
      const respond = () => {
        // The user may have swiped to another video during the asynchronous refresh.
        const visible = activeVideo();
        const activeTarget = active.videoId === visible.videoId;
        const playerUrl = activeTarget ? activeMediaUrl(visible) : "";
        const mediaUrl = playerUrl || capturedMediaUrl(active.videoId, !expected);
        const mediaCandidates = mediaCandidatesFor(active.videoId, playerUrl, mediaUrl);
        const playUrl = playEndpointFor(active.videoId, playerUrl, mediaUrl);
        const gallery = (galleryFor(active.videoId) || []).map(image => image.urls.slice(0, 8));
        sendResponse?.({
          ok: Boolean(mediaUrl || playUrl || mediaCandidates.length || gallery.length),
          activeTarget,
          videoId: active.videoId,
          title: active.title,
          mediaUrl,
          mediaCandidates,
          candidateAgesMs: capturedCandidateAgesMs(active.videoId),
          playUrl,
          // TASK-8.17：离线重放/服务唤醒后按 aweme_id 重建提示时封面也要跟上。
          coverUrl: coverUrlFor(active.videoId),
          // TASK-8.18：图集重建同样带上（service worker 重启后队列提示丢失时）。
          gallery,
        });
      };
      const refreshTarget = String(active.videoId || expected || "");
      const archiveAges = refreshTarget ? capturedCandidateAgesMs(refreshTarget) : [];
      // 只有「确有过龄候选」才走异步刷新；从未捕获过的目标保持同步契约
      // （空档案交给 resolver 兜底，重捕获重试链路另有专门刷新）。
      const staleArchive = archiveAges.length > 0
        && !activeMediaUrl(active)
        && archiveAges[0] > FRESH_HINT_MS;
      if (message.passive && (expected !== current.videoId || staleArchive)) {
        sendResponse?.({ok: false});
        return undefined;
      }
      if (!staleArchive) {
        respond();
        return undefined;
      }
      void (async () => {
        try { await requestCaptureRefresh(refreshTarget); } catch { /* 降级读档案 */ }
        respond();
      })();
      return true;
    }
    return undefined;
  };
  chrome.runtime.onMessage.addListener(onRuntimeMessage);
  activeTeardowns[PLATFORM] = teardown;
  globalThis.__shengjianDouyinCleanup = teardown;

  // Test/diagnostics hook. MV3 content scripts run in an isolated world, so page
  // scripts cannot reach these internals; only the extension and Node harness can.
  globalThis.__shengjianContentInternals = {
    isDouyinMediaHint,
    rankMediaHint,
    activeVideo,
    activeMediaUrl,
    waitForMediaUrl,
    rememberCapture,
    scanCapturedSources,
    scanPerformanceSources,
    scanEmbeddedStates,
    collectPlayAddrs,
    capturedMediaUrl,
    capturedMediaCandidates,
    mediaCandidatesFor,
    playEndpointFor,
    resolveMediaUrl,
    capturedByTarget,
    acceptMainWorldCapture,
    requestCaptureReplay,
    requestCaptureRefresh,
    maybeRefreshCapture,
    capturedMediaEntries,
    capturedCandidateAgesMs,
    newestCandidateAgeMs,
    mainWorldStatus,
    gateMessage,
    rememberCaptureRetryGuide,
    decorateCaptureRetryNotice,
    captureRetryGuides,
    submit,
    showConfirmWindow,
    pendingConfirm,
    positionFeedbackCard,
    isLiveRoomLocation,
    rootSignalsLiveOrAd,
    shouldHideControls,
    playerControlTarget,
    resolveDouyinGridAnchor,
    resolveDouyinStageRect,
    applyFloatingPosition,
    clearRejectedOnLayoutChange,
    tryCompactDouyinDanmakuInput,
    restoreCompactedDanmaku,
    controlBarHasCollision,
    isContainerRejected,
    rejectContainer,
    verifyControlsVisible,
  };
})();

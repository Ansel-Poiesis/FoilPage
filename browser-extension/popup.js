// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
import { getToken, health, pair, request, setup } from "./api.js";
import { progressFor, progressLabelFor } from "./popup-model.js";

if (location.protocol === "http:" || location.protocol === "https:") {
  document.documentElement.classList.add("is-embedded-viewport");
}

const {TERMINAL, needsDesktopConnection} = globalThis.FoilPageContract;
const $ = (selector) => document.querySelector(selector);
const MAX_VISIBLE_JOBS = 3;
let connectionMode = "checking";
let connectionEpoch = 0;
let checking = false;

function showConnection(state, message) {
  $("#connection").className = `connection ${state}`;
  $("#connectionText").textContent = message;
}

function pairingAction(configured) {
  return configured ? "重新配对" : "允许连接";
}

function pairingHint(configured) {
  return `在桌面端「浏览器」页点击「${pairingAction(configured)}」，再回来点「连接 FoilPage」即可完成配对。`;
}

function showOpenAction(desktopRunning) {
  $("#openApp").hidden = !desktopRunning;
  $("#launchApp").hidden = desktopRunning;
}

function showConnectionRecovery(message, desktopRunning, needsPairing = false) {
  connectionMode = needsPairing ? "pairing" : "offline";
  showConnection("error", "未连接");
  $("#openDesktopQuick").hidden = true;
  $("#connectionPanel").hidden = false;
  $("#connectionHeading").textContent = needsPairing ? "在桌面端确认连接" : "恢复桌面连接";
  $("#message").textContent = message;
  const connectBtn = $("#connect");
  connectBtn.textContent = needsPairing ? "连接 FoilPage" : "检查连接";
  connectBtn.classList.toggle("action-primary", needsPairing);
  $("#openApp").classList.toggle("action-primary", !needsPairing);
  showOpenAction(desktopRunning);
}

async function showDisconnected(message, allowPageActions, desktopRunning, needsPairing) {
  showConnectionRecovery(message, desktopRunning, needsPairing);
  if (allowPageActions) await detectCurrentPage();
  else $("#pagePanel").hidden = true;
  await loadJobs();
}

async function checkConnection() {
  if (checking) return false;
  checking = true;
  let desktop;
  try {
    desktop = await health();
    await noteVersion(desktop);
    if (desktop.configured === false || !await getToken()) {
      await showDisconnected(pairingHint(desktop.configured), false, true, true);
      return false;
    }
    // Chromium extension GETs can omit Origin. Verify the extension ID with
    // OPTIONS and the stored token with the authenticated list request.
    const statusPath = "/v1/downloads?limit=1";
    await request(statusPath, { method: "OPTIONS" });
    await request(statusPath);
    connectionMode = "online";
    connectionEpoch += 1;
    stopLaunchReconnect();
    showConnection("online", "已连接");
    $("#openDesktopQuick").hidden = false;
    $("#connectionPanel").hidden = true;
    $("#openApp").hidden = true;
    $("#launchApp").hidden = true;
    chrome.runtime.sendMessage({ type: "shengjian-desktop-online" })?.catch?.(() => {});
    await Promise.all([loadJobs({ fresh: true }), detectCurrentPage()]);
    return true;
  } catch (error) {
    const pairingRequired = needsDesktopConnection(error.code);
    await showDisconnected(
      pairingRequired ? pairingHint(desktop?.configured) : error.message,
      !pairingRequired && Boolean(await getToken().catch(() => "")),
      Boolean(desktop),
      pairingRequired,
    );
    return false;
  } finally {
    checking = false;
  }
}

/* Installed files and the running manifest are different evidence. Reload can
   only activate the registered directory; a stale copy still needs that fixed path. */
const version = String(chrome.runtime.getManifest?.().version || "");
if (/^\d+(?:\.\d+){0,3}$/.test(version)) {
  $("#extensionVersion").textContent = `v${version}`;
  $("#extensionVersion").hidden = false;
}

let pendingReloadMeta = null;

async function noteVersion(health) {
  const el = $("#versionNote");
  const textEl = $("#versionNoteText");
  const reloadBtn = $("#reloadExtension");
  unlockPopupBtnWidth(reloadBtn);
  el.hidden = true;
  reloadBtn.hidden = true;
  pendingReloadMeta = null;
  try {
    const mine = version;
    const latest = String(health?.extension_latest || "");
    const contentRevision = String(health?.extension_revision || "");
    if (!/^\d+(?:\.\d+){0,3}$/.test(mine) || !/^\d+(?:\.\d+){0,3}$/.test(latest)) {
      return;
    }
    const next = latest.split(".").map(Number), current = mine.split(".").map(Number);
    let order = 0;
    for (let i = 0; i < 4; i++) {
      if ((next[i] || 0) === (current[i] || 0)) continue;
      order = (next[i] || 0) > (current[i] || 0) ? 1 : -1; break;
    }
    if (!order) {
      if (!contentRevision) return;
      let storedRevision = "";
      try {
        const saved = await chrome.storage.local.get("shengjianExtensionRevision");
        storedRevision = String(saved.shengjianExtensionRevision || "");
      } catch { return; }
      if (!storedRevision || storedRevision === contentRevision) return;
      textEl.textContent = `扩展 ${mine} 有新修订。关闭弹窗后，空闲时尝试重载，或点右侧按钮立即应用。`;
      pendingReloadMeta = { latest, revision: contentRevision };
      reloadBtn.textContent = "立即重载";
      reloadBtn.removeAttribute("aria-disabled");
      reloadBtn.hidden = false;
      el.hidden = false;
      return;
    }
    if (order < 0) {
      textEl.textContent = `扩展 ${mine}，桌面 ${latest}。版本不一致，请加载随当前 FoilPage 安装的扩展目录。`;
    } else {
      let attempted = false;
      try {
        const saved = await chrome.storage.local.get("shengjianSelfReloadTarget");
        const target = saved.shengjianSelfReloadTarget;
        attempted = target?.from === mine && target?.to === latest;
      } catch { /* Version guidance remains available when local storage is busy. */ }
      textEl.textContent = attempted
        ? `扩展 ${mine}，桌面 ${latest}。尚未切换到新版，请从 FoilPage 重新加载固定扩展目录。`
        : `扩展 ${mine}，桌面 ${latest}。关闭弹窗后，空闲时尝试重载；随后刷新视频页。`;
      if (!attempted) {
        pendingReloadMeta = { latest, revision: contentRevision };
        reloadBtn.textContent = "立即重载";
        reloadBtn.removeAttribute("aria-disabled");
        reloadBtn.hidden = false;
      }
    }
    el.hidden = false;
  } catch { el.hidden = true; }
}

// 兜底入口：即使页面内按钮未注入，也可从弹窗对当前标签页发起下载。
// activeTab 权限在用户点击扩展图标时授予，弹窗打开即可读取当前页 URL。
let currentPageKey;
let pageReceiptTimer;
async function detectCurrentPage() {
  const panel = $("#pagePanel");
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    const url = tab?.url || "";
    const pageKey = `${tab?.id ?? ""}:${url}`;
    if (pageKey === currentPageKey) {
      panel.hidden = false;
      globalThis.FoilPageActions?.refreshLibrary?.(panel.dataset.currentVideo);
      return;
    }
    currentPageKey = pageKey;
    globalThis.FoilPageActions?.clearLibrary?.();
    const isBili = /^https:\/\/(www\.)?bilibili\.com\/(video|bangumi\/play|list|medialist\/play)\//i.test(url);
    const douyinPage = /^https:\/\/(www\.)?douyin\.com\//i.test(url);
    const currentDouyin = async () => {
      const result = await chrome.tabs.sendMessage?.(tab.id, { type: "shengjian-current-douyin-video" })?.catch?.(() => null);
      return result?.videoId ?? new URL(url).searchParams.get("modal_id") ?? url.match(/\/video\/(\d{10,24})/)?.[1] ?? "";
    };
    const douyinId = douyinPage ? await currentDouyin() : "";
    const isDouyin = /^\d{10,24}$/.test(douyinId);
    // YouTube 与 content-youtube.js 的 videoIdFromLocation 保持同一页面集合。
    const youtubeUrl = /^https:\/\/(?:(?:www|m)\.)?(?:youtube\.com|youtu\.be)\//i.test(url) ? new URL(url) : null;
    const youtubeId = youtubeUrl?.hostname === "youtu.be" ? youtubeUrl.pathname.split("/")[1]
      : youtubeUrl?.pathname === "/watch" ? youtubeUrl.searchParams.get("v")
      : youtubeUrl?.pathname.match(/^\/(?:shorts|live|embed)\/([A-Za-z0-9_-]+)/)?.[1];
    const isYoutube = /^[A-Za-z0-9_-]{6,}$/.test(youtubeId || "");
    // X (Twitter) 与 content-x.js 的 statusInfoFromLocation 保持同一页面集合。
    const xMatch = url.match(/^https:\/\/(?:(?:www|mobile)\.)?(?:x|twitter)\.com\/(i\/web|i|[A-Za-z0-9_]{1,32})\/status(?:es)?\/(\d{5,24})(?:\/video\/(\d{1,2}))?(?:\/?(?:[?#].*)?)?$/i);
    let isX = Boolean(xMatch);
    if (isX && !xMatch[3]) {
      // A status URL alone cannot distinguish the original video from video replies.
      const info = await chrome.tabs.sendMessage(tab.id, { type: "shengjian-current-x-video" }).catch(() => null);
      isX = info?.url === `https://x.com/${xMatch[1]}/status/${xMatch[2]}`;
      // Do not lock the negative probe in cache when the page may still be hydrating.
      if (!isX) currentPageKey = "";
    }
    const platform = isBili ? "B 站" : isDouyin ? "抖音" : isYoutube ? "YouTube" : isX ? "X" : "";
    let submitUrl = url;
    let part = "";
    if (isBili) {
      try {
        const parsed = new URL(url);
        if (/^\/(?:list|medialist\/play)\//i.test(parsed.pathname)) {
          const bvid = String(parsed.searchParams.get("bvid") || "").match(/^BV[0-9A-Za-z]{10}$/)?.[0] || "";
          const aid = String(parsed.searchParams.get("aid") || parsed.searchParams.get("oid") || "").trim();
          if (bvid) submitUrl = `https://www.bilibili.com/video/${bvid}`;
          else if (/^\d{4,}$/.test(aid)) submitUrl = `https://www.bilibili.com/video/av${aid}`;
        } else if (parsed.pathname.startsWith("/video/")) {
          submitUrl = `https://www.bilibili.com${parsed.pathname.replace(/\/$/, "")}`;
        }
        if (/^https:\/\/www\.bilibili\.com\/video\//.test(submitUrl)) {
          part = globalThis.FoilPageContract.biliPartQuery(parsed.search);
          submitUrl += part;
        }
      } catch { /* keep original url */ }
    } else if (isDouyin) {
      submitUrl = `https://www.douyin.com/video/${douyinId}`;
    } else if (isYoutube) {
      submitUrl = `https://www.youtube.com/watch?v=${youtubeId}`;
    } else if (isX && xMatch) {
      submitUrl = `https://x.com/${xMatch[1]}/status/${xMatch[2]}${xMatch[3] ? `/video/${xMatch[3]}` : ""}`;
    }
    $("#pagePart").hidden = !part;
    $("#pagePart").textContent = part ? `第 ${part.slice(3)} P` : "";
    $("#pagePlatform").textContent = platform;
    $("#pagePlatform").hidden = !platform;
    $("#pageActions").hidden = !platform;
    $("#pageHint").hidden = Boolean(platform);
    clearTimeout(pageReceiptTimer);
    $("#pageState").hidden = true;
    panel.append($("#pageState"));
    panel.classList.toggle("is-idle", !platform);
    const title = tab?.title
      ?.replace(/\s*[-_]\s*(YouTube|哔哩哔哩|抖音).*$/u, "")
      ?.replace(/\s*(?:\/|\bon)\s*(?:X|Twitter)\s*$/iu, "")
      .trim() || "当前视频";
    $("#pageDesc").textContent = platform ? title : "当前标签页没有可提交的视频";
    $("#pageDesc").title = platform ? title : "";
    panel.hidden = false;
    if (!platform) return;
    panel.dataset.currentVideo = submitUrl;
    const stillCurrent = async () => {
      const [active] = await chrome.tabs.query({ active: true, currentWindow: true });
      const same = active?.id === tab.id && active.url === url && (!isDouyin || await currentDouyin() === douyinId);
      if (!same) {
        currentPageKey = "";
        await detectCurrentPage();
        onPageState("当前页面已切换，请核对视频后再提交。", true);
      }
      return same;
    };
    globalThis.FoilPageActions?.watchLibrary?.(panel, submitUrl, () => currentPageKey === pageKey, $("#pageLibrary"), stillCurrent);
    const controls = [$("#pageDownload"), $("#pageTranscribe")];
    let target;
    const onPageState = (message, error = false) => {
      const state = $("#pageState");
      clearTimeout(pageReceiptTimer);
      // Leave the action name and icon intact for keyboard focus and for
      // promotion to the reader by a concurrent library lookup.
      if (target && !error && message.length <= 6 && !target.dataset.reader) target.prepend(state);
      else panel.append(state);
      state.textContent = message;
      state.hidden = false;
      state.classList.toggle("err", error);
      if (!error && !submitting) {
        pageReceiptTimer = setTimeout(() => { state.hidden = true; }, 3200);
      }
    };
    let submitting = false;
    const setSubmitting = (active) => {
      submitting = Boolean(active);
      for (const button of controls) {
        button.setAttribute("aria-disabled", String(submitting));
        button.setAttribute("aria-busy", String(button === active));
      }
    };
    setSubmitting();
    const submitPage = (transcribe, trusted) => {
      if (submitting) return;
      target = controls[transcribe ? 1 : 0];
      if (transcribe && globalThis.FoilPageActions.readDocument(controls[1], trusted, onPageState)) return;
      setSubmitting(target);
      onPageState("正在提交…");
      const restore = () => { if (currentPageKey === pageKey) setSubmitting(); };
      // 抖音必须带页面捕获的直链：无直链的提交会撞平台签名墙必败。
      // B 站走本地 yt-dlp 轨，不需要这一步。
      const begin = (mediaUrl, playUrl = "", mediaCandidates = [], fresh = {}) => chrome.runtime.sendMessage({
        type: "shengjian-page-submit",
        url: submitUrl,
        mediaUrl,
        playUrl, mediaCandidates, title,
        candidateAgesMs: fresh.candidateAgesMs, coverUrl: fresh.coverUrl,
        transcribe,
      }, (response) => {
        if (currentPageKey !== pageKey) return;
        restore();
        if (chrome.runtime.lastError || !response?.ok) {
          onPageState((response?.message) || (chrome.runtime.lastError?.message) || "提交失败", true);
          if (response?.needs_connection) void checkConnection();
          return;
        }
        if (response.job?.queued || response.job?.waiting_connection) {
          showConnectionRecovery("打开 FoilPage，连接恢复后继续处理任务。", false);
          onPageState(response.job.queued ? "任务已暂存" : "任务已保留");
        } else if (response.job?.status === "failed") {
          onPageState("任务失败，请在 FoilPage 查看原因。", true);
        } else if (response.job?.status === "done") {
          onPageState(response.job.transcription_label || (response.job.job_id ? "转写成功" : "下载成功"),
            Boolean(response.job.transcription_error));
        } else onPageState(transcribe ? "已提交转写" : "已提交下载");
        globalThis.FoilPageActions?.refreshLibrary?.(submitUrl);
        void loadJobs();
      });
      const startBegin = () => {
        if (!isDouyin) { begin(""); return; }
        const videoId = douyinId;
        chrome.tabs.sendMessage(tab.id, { type: "shengjian-fresh-media", videoId }, (fresh) => {
          if (chrome.runtime.lastError || !fresh?.ok || String(fresh.videoId || "") !== videoId) { begin(""); return; }
          begin(fresh.mediaUrl || "", fresh.playUrl || "", fresh.mediaCandidates || [], fresh);
        });
      };
      // 已下载的文件需要确认重下，进行中的下载仍可追加转写。
      chrome.runtime.sendMessage({
        type: "shengjian-check-existing",
        url: submitUrl,
        action: transcribe ? "transcribe" : "download",
      }, async (check) => {
        const unavailable = chrome.runtime.lastError || !check?.ok;
        if (!await stillCurrent()) { restore(); return; }
        if (unavailable) { startBegin(); return; }
        if (transcribe && check.document) {
          restore();
          globalThis.FoilPageActions.readDocument(controls[1], trusted, onPageState, submitUrl);
          return;
        }
        if (check.active && (!transcribe || check.activeTranscribing)) {
          restore();
          onPageState("已在处理中");
          return;
        }
        if (check.done && !transcribe) {
          if (!await globalThis.FoilPageActions.confirmDownload(controls[0])) {
            restore();
            onPageState("已取消提交");
            return;
          }
          if (!await stillCurrent()) { restore(); return; }
        }
        startBegin();
      });
    };
    $("#pageDownload").onclick = () => submitPage(false);
    $("#pageTranscribe").onclick = event => submitPage(true, event.isTrusted);
  } catch {
    panel.hidden = true;
  }
}

const terminal = new Set(TERMINAL);
const measurable = new Set(["downloading", "awaiting_browser", "transcribing", "running"]);
const cancelling = new Set();
const cancelErrors = new Map();
let lastJobs = null;
let jobLoad = null;

function setText(element, copy) {
  if (element.textContent !== copy) element.textContent = copy;
}

function createJobRow(id) {
  const row = document.createElement("article");
  row.className = "job-row";
  row.dataset.jobId = id;
  row.tabIndex = -1;

  const info = document.createElement("div");
  info.className = "job-info";

  const title = document.createElement("h3");
  title.className = "job-title";

  const status = document.createElement("p");
  status.className = "job-status";

  const track = document.createElement("div");
  track.className = "job-track";
  track.setAttribute("aria-hidden", "true");
  track.hidden = true;

  const fill = document.createElement("div");
  fill.className = "job-fill";
  track.append(fill);

  info.append(title, status, track);

  const cancel = document.createElement("button");
  cancel.className = "job-cancel";
  cancel.type = "button";
  cancel.textContent = "取消";
  cancel.onclick = () => cancelJob(id);

  const error = document.createElement("p");
  error.className = "job-error";
  error.setAttribute("role", "status");

  row.append(info, cancel, error);
  return row;
}

function lockPopupBtnWidth(btn) {
  if (!btn || !btn.getBoundingClientRect) return;
  const w = Math.ceil(btn.getBoundingClientRect().width);
  if (w > 0) {
    const prev = parseFloat(btn.style.minWidth) || 0;
    btn.style.minWidth = Math.max(prev, w) + "px";
  }
}
function unlockPopupBtnWidth(btn) {
  if (btn && btn.style) btn.style.minWidth = "";
}

function paintJob(row, job) {
  const title = row.querySelector(".job-title");
  const name = job.title || job.url || "未命名视频";
  const waiting = job.waiting_connection || job.cancel_requested || job.status === "handoff_pending";
  row.dataset.tone = job.status === "failed" || job.transcription_error ? "error"
    : job.status === "done" ? "success" : waiting ? "waiting" : terminal.has(job.status) ? "neutral" : "active";
  setText(title, name);
  title.title = name;
  const recovery = job.status === "awaiting_browser" && job.error?.diagnostic?.recovery_stage;
  const label = recovery === "verify" ? "等待原视频播放后自动续下" : "正在获取视频地址";
  const status = recovery && !waiting ? label : progressLabelFor(job);
  setText(row.querySelector(".job-status"), status);
  row.classList.toggle("is-detailed", status.length > 9);
  row.querySelector(".job-track").hidden = Boolean(recovery) || !measurable.has(job.status) || job.progress == null;
  row.querySelector(".job-fill").style.width = `${Math.round(progressFor(job) * 100)}%`;
  const cancel = row.querySelector(".job-cancel");
  const isCancelling = cancelling.has(job.id);
  cancel.hidden = terminal.has(job.status);
  cancel.setAttribute("aria-disabled", String(isCancelling || Boolean(job.cancel_requested)));
  cancel.setAttribute("aria-label", `取消任务：${name}`);
  if (isCancelling) lockPopupBtnWidth(cancel);
  else unlockPopupBtnWidth(cancel);
  setText(cancel, isCancelling ? "取消中" : "取消");
  const issue = job.status === "failed" && job.error?.code !== "douyin_verification_required"
    ? "在 FoilPage 查看原因，回到视频页后可重试。" : "";
  setText(row.querySelector(".job-error"), cancelErrors.get(job.id) || issue);
}

function renderJobs(jobs) {
  const root = $("#jobs");
  const focused = root.contains(document.activeElement) ? document.activeElement : null;
  const rows = new Map([...root.children].map(row => [row.dataset.jobId, row]));
  const active = jobs.filter(job => !terminal.has(job.status));
  const pendingDownloads = new Set(active.filter(job => !job.download_complete && job.url).map(job => job.url));
  const history = jobs.filter(job => terminal.has(job.status)
    && !(job.status === "failed" && !job.download_complete && pendingDownloads.has(job.url)));
  const visible = [...active, ...history].slice(0, MAX_VISIBLE_JOBS);
  const count = $("#jobsCount");
  const total = active.length + history.length;
  count.hidden = !total || total > visible.length;
  count.textContent = total > visible.length ? `${visible.length} / ${total} 项` : `${visible.length} 项`;
  const overflow = $("#jobsOverflow");
  const hiddenCount = Math.max(0, total - visible.length);
  if (hiddenCount > 0) {
    const canOpen = connectionMode === "online";
    overflow.dataset.clickable = String(canOpen);
    overflow.disabled = !canOpen;
    overflow.textContent = canOpen
      ? `还有 ${hiddenCount} 项，在 FoilPage 查看全部 ↗`
      : `仅显示最近 ${MAX_VISIBLE_JOBS} 条（另有 ${hiddenCount} 项）`;
    overflow.hidden = false;
  } else {
    overflow.hidden = true;
  }
  for (const [index, job] of visible.entries()) {
    const row = rows.get(job.id) || createJobRow(job.id);
    rows.delete(job.id);
    paintJob(row, job);
    if (row !== root.children[index]) root.insertBefore(row, root.children[index] || null);
  }
  for (const row of rows.values()) row.remove();
  if (focused && (document.activeElement !== focused || focused.hidden)) {
    const row = focused.closest(".job-row");
    const target = !focused.isConnected ? $("#refreshJobs") : focused.hidden ? row : focused;
    target.focus({ preventScroll: true });
  }
}

function showJobsStatus(message, error = false, notice = false) {
  const status = $("#jobsStatus");
  status.classList.toggle("is-error", error);
  status.classList.toggle("is-notice", notice && !error);
  setText(status, message);
}

async function cancelJob(id) {
  const job = lastJobs?.find(item => item.id === id);
  if (!job || terminal.has(job.status) || job.cancel_requested || cancelling.has(id)) return;
  cancelling.add(id);
  cancelErrors.delete(id);
  renderJobs(lastJobs);
  try {
    const result = await chrome.runtime.sendMessage({ type: "shengjian-cancel-task", id });
    if (!result?.ok) throw new Error(result?.message || "暂时无法取消此任务");
    if (jobLoad) await jobLoad;
    if (result.job?.id === id) {
      lastJobs = lastJobs.map(item => item.id === id ? { ...item, ...result.job } : item);
      renderJobs(lastJobs);
    }
    await loadJobs();
  } catch (error) {
    cancelErrors.set(id, `取消未完成：${error.message || "请重试"}`);
  } finally {
    cancelling.delete(id);
    renderJobs(lastJobs);
  }
}

function loadJobs({ fresh = false } = {}) {
  if (jobLoad) {
    if (!fresh) return jobLoad;
    return jobLoad.then(() => loadJobs());
  }
  $("#jobsPanel").hidden = false;
  if (!lastJobs && !$("#jobsStatus").textContent) showJobsStatus("正在读取任务…");
  const epochAtStart = connectionEpoch;
  jobLoad = (async () => {
    try {
      const data = await chrome.runtime.sendMessage({ type: "shengjian-authorized-status" });
      if (data?.ok === false || !Array.isArray(data?.tasks)) throw new Error("Task list unavailable");
      lastJobs = data.tasks.filter(job => typeof job?.id === "string" && job.id);
      const ids = new Set(lastJobs.map(job => job.id));
      for (const id of cancelErrors.keys()) {
        if (!ids.has(id)) cancelErrors.delete(id);
      }
      renderJobs(lastJobs);
      if (data.connection === "offline") {
        // 如果本次状态读取发起于刚连通之前，绝不能用过期的 offline 回执把刚连通的界面打回未连接。
        if (epochAtStart !== connectionEpoch) return;
        if (connectionMode === "online") showConnectionRecovery("打开 FoilPage，连接恢复后可查看桌面任务。", false);
        showJobsStatus("仅显示本浏览器保存的任务", false, true);
      } else {
        showJobsStatus(lastJobs.length ? "" : "还没有任务");
        if (data.connection === "online" && connectionMode === "offline" && !checking) void checkConnection();
      }
    } catch {
      showJobsStatus(lastJobs ? "刷新任务失败，仍显示上次结果。" : "无法读取任务，请重试。", true);
    }
  })().finally(() => { jobLoad = null; });
  return jobLoad;
}

$("#connect").addEventListener("click", async () => {
  const button = $("#connect");
  if (button.getAttribute("aria-disabled") === "true") return;
  button.setAttribute("aria-disabled", "true");
  let desktop;
  try {
    if (connectionMode === "offline") {
      await checkConnection();
      return;
    }
    desktop = await health();
    if (desktop.configured) await pair();
    else await setup();
    await checkConnection();
  } catch (error) {
    const pairingRequired = needsDesktopConnection(error.code);
    $("#message").textContent = pairingRequired ? pairingHint(desktop?.configured) : error.message;
    if (!desktop) showConnectionRecovery(error.message, false);
  } finally {
    button.removeAttribute("aria-disabled");
    if ($("#connectionPanel").hidden && document.activeElement === document.body) {
      ($("#pageActions").hidden ? $("#refreshJobs") : $("#pageTranscribe")).focus({ preventScroll: true });
    }
  }
});

function triggerProtocolLaunch() {
  try {
    const launcher = document.createElement("a");
    launcher.href = "foilpage://launch";
    launcher.style.display = "none";
    document.body.appendChild(launcher);
    launcher.click();
    setTimeout(() => launcher.remove(), 1000);
  } catch { /* ignore */ }
  try {
    const sent = chrome.runtime.sendMessage({ type: "shengjian-launch-attempt", source: "popup" });
    if (sent && typeof sent.catch === "function") sent.catch(() => {});
  } catch { /* ignore */ }
  startLaunchReconnect();
}

$("#openApp").addEventListener("click", async () => {
  const button = $("#openApp");
  if (button.getAttribute("aria-disabled") === "true") return;
  button.setAttribute("aria-disabled", "true");
  try {
    const res = await fetch("http://127.0.0.1:18765/v1/show", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ page: "browser" }),
    });
    if (!res.ok || !(await res.json()).shown) throw new Error("连接页未打开");
    const desktop = await health();
    $("#message").textContent = `已在 FoilPage 中打开连接页。点击「${pairingAction(desktop.configured)}」后回到这里。`;
  } catch {
    triggerProtocolLaunch();
    $("#message").textContent = "正在打开 FoilPage…若浏览器询问，请选择「打开」。";
    const restoreFocus = document.activeElement === button;
    showOpenAction(false);
    if (restoreFocus) $("#launchApp").focus({ preventScroll: true });
  } finally {
    button.removeAttribute("aria-disabled");
  }
});

async function openDesktopWorkbench(button) {
  if (button.getAttribute("aria-disabled") === "true") return;
  button.setAttribute("aria-disabled", "true");
  try {
    const res = await fetch("http://127.0.0.1:18765/v1/show", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ page: "workbench" }),
    });
    if (!res.ok || !(await res.json()).shown) throw new Error("未能打开桌面端");
  } catch {
    triggerProtocolLaunch();
    void checkConnection();
  } finally {
    button.removeAttribute("aria-disabled");
  }
}

$("#openDesktopQuick").addEventListener("click", ({ currentTarget }) => {
  void openDesktopWorkbench(currentTarget);
});

$("#jobsOverflow").addEventListener("click", ({ currentTarget }) => {
  if (currentTarget.dataset.clickable !== "true") return;
  void openDesktopWorkbench(currentTarget);
});

function resetReloadButton(message) {
  const btn = $("#reloadExtension");
  $("#versionNoteText").textContent = message;
  btn.textContent = "立即重载";
  unlockPopupBtnWidth(btn);
  btn.removeAttribute("aria-disabled");
}

chrome.runtime.onMessage?.addListener(message => {
  if (message?.type === "shengjian-reload-deferred" && pendingReloadMeta
      && $("#reloadExtension").getAttribute("aria-disabled") === "true") {
    resetReloadButton("重载已暂缓。关闭弹窗后，扩展会在空闲时重试。");
  }
});

$("#reloadExtension").addEventListener("click", async () => {
  const button = $("#reloadExtension");
  const textEl = $("#versionNoteText");
  if (button.getAttribute("aria-disabled") === "true" || !pendingReloadMeta) return;
  lockPopupBtnWidth(button);
  button.setAttribute("aria-disabled", "true");
  button.textContent = "重载中…";
  try {
    const response = await chrome.runtime.sendMessage({
      type: "shengjian-reload-extension",
      latest: pendingReloadMeta.latest,
      revision: pendingReloadMeta.revision,
    });
    if (!response?.ok) {
      resetReloadButton(response?.message || "当前有进行中的任务，完成后将自动重载。");
      return;
    }
    if (button.getAttribute("aria-disabled") === "true") textEl.textContent = "正在重载扩展…";
  } catch {
    resetReloadButton("未能触发重载，请关闭弹窗等待空闲重载，或从 FoilPage 重新加载固定扩展目录。");
  }
});

let launchReconnectTimer = null;
let launchReconnectAttempts = 0;

function stopLaunchReconnect() {
  if (launchReconnectTimer != null) {
    clearTimeout(launchReconnectTimer);
    launchReconnectTimer = null;
  }
  launchReconnectAttempts = 0;
}

function startLaunchReconnect() {
  stopLaunchReconnect();
  const schedule = () => {
    if (connectionMode !== "offline" || launchReconnectAttempts >= 20) {
      stopLaunchReconnect();
      return;
    }
    launchReconnectAttempts += 1;
    launchReconnectTimer = setTimeout(async () => {
      launchReconnectTimer = null;
      if (connectionMode !== "offline") {
        stopLaunchReconnect();
        return;
      }
      const ok = await checkConnection();
      if (!ok && connectionMode === "offline") schedule();
      else stopLaunchReconnect();
    }, 1000);
  };
  schedule();
}

$("#launchApp").addEventListener("click", () => {
  if (connectionMode === "offline") {
    $("#message").textContent = "正在唤醒 FoilPage，服务就绪后将自动连通…";
  }
  try {
    const sent = chrome.runtime.sendMessage({ type: "shengjian-launch-attempt", source: "popup" });
    sent?.catch?.(() => {});
  } catch { /* ignore */ }
  startLaunchReconnect();
});

$("#refreshJobs").addEventListener("click", async ({ currentTarget }) => {
  if (currentTarget.getAttribute("aria-disabled") === "true") return;
  currentTarget.setAttribute("aria-disabled", "true");
  await loadJobs();
  currentTarget.removeAttribute("aria-disabled");
});
checkConnection().finally(() => { $("#connect").disabled = false; });
setInterval(() => {
  if (connectionMode === "offline" && !checking) {
    void checkConnection();
    return;
  }
  void loadJobs();
}, 2500);

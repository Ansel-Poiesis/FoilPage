// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
// Shared by isolated page scripts and the extension popup. Never runs in MAIN.
(function (global) {
  "use strict";

  function drawIcon(container, action) {
    const ns = "http://www.w3.org/2000/svg";
    const icon = document.createElementNS(ns, "svg");
    icon.setAttribute("viewBox", "0 0 20 20");
    icon.setAttribute("width", "16");
    icon.setAttribute("height", "16");
    icon.setAttribute("aria-hidden", "true");
    const path = document.createElementNS(ns, "path");
    path.setAttribute("d", action === "download"
      ? "M10 2.5v10m-4-4 4 4 4-4M3 13v3a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-3"
      : "M3 8v4m3-7v10m3-12v14m3-11v8m3-6h2m-2 4h2m-5 5h5");
    path.setAttribute("stroke", "currentColor");
    path.setAttribute("stroke-width", "1.6");
    path.setAttribute("stroke-linecap", "round");
    path.setAttribute("stroke-linejoin", "round");
    path.setAttribute("fill", "none");
    icon.append(path);
    container.append(icon);
  }

  function setProgress(pill, value, message) {
    const stage = /转写/.test(message) ? "转写" : "下载";
    const number = pill?.querySelector?.(".sj-num");
    if (number) {
      number.setAttribute("aria-label", stage + "进度");
      number.setAttribute("aria-valuemin", "0");
      number.setAttribute("aria-valuemax", "100");
      number.setAttribute("aria-valuenow", String(value));
      number.dataset.stage = stage;
    }
    pill?.style?.setProperty("--fp-progress", value + "%");
    if (pill) pill.title = "正在" + stage + " " + value + "%";
  }

  function closeConfirmDialogs() {
    for (const dialog of Array.from(document.querySelectorAll?.("dialog.foilpage-reload-dialog") || [])) {
      try {
        if (dialog.open) dialog.close();
        else dialog.remove();
      } catch {
        dialog.remove?.();
      }
    }
  }

  // A native dialog supplies focus containment and Escape. Cancel is the default.
  // The caller checks the original video identity again after asynchronous consent.
  function confirmDownload(trigger) {
    const dialog = document.createElement("dialog");
    dialog.className = "foilpage-reload-dialog";
    const heading = document.createElement("strong");
    heading.textContent = "要重新下载吗？";
    dialog.setAttribute("aria-label", heading.textContent);
    const note = document.createElement("p");
    note.textContent = "这个视频已经下载过了。重新下载会多保存一份文件。";
    note.id = "foilpage-reload-hint";
    dialog.setAttribute("aria-describedby", note.id);
    const cancel = document.createElement("button");
    cancel.type = "button";
    cancel.textContent = "取消";
    cancel.autofocus = true;
    const accept = document.createElement("button");
    accept.type = "button";
    accept.textContent = "重新下载";
    dialog.append(heading, note, cancel, accept);
    document.body.append(dialog);
    return new Promise(resolve => {
      let accepted = false;
      dialog.addEventListener("close", () => {
        dialog.remove();
        if (trigger?.isConnected) trigger.focus({ preventScroll: true });
        resolve(accepted);
      }, { once: true });
      dialog.addEventListener("click", event => {
        event.stopPropagation();
        if (event.target === accept) {
          accepted = true;
          dialog.close();
        } else if (event.target === cancel) dialog.close();
      });
      try { dialog.showModal(); }
      catch { dialog.remove(); resolve(false); }
    });
  }

  // Shorts and X lightboxes may leave a wide empty gutter on just one side.
  // Prefer the unoccupied side without changing normal inline player layout.
  function dockInGutter(host) {
    const width = window.innerWidth;
    if (!width || !host?.getBoundingClientRect) return;
    const anchor = host.getBoundingClientRect();
    // Use a stable control-cluster width so showing a feedback pill never flips dock side.
    const clusterWidth = Math.max(148, Math.min(anchor.width || 148, 220));
    const videos = Array.from(document.querySelectorAll("video"), video => video.getBoundingClientRect());
    const picture = videos.find(rect => rect.width > 160 && rect.height > 120 &&
      rect.top < anchor.bottom && rect.bottom > anchor.top && rect.right > 0 && rect.left < width);
    host.classList.toggle("fp-dock-left", Boolean(picture && width - picture.right < clusterWidth + 28
      && picture.left >= clusterWidth + 28));
  }

  // One indicator per document. A new route tears down the previous result
  // immediately, including delayed replies from a rapidly swiped feed.
  let library = null;
  function clearLibrary() {
    if (!library) return;
    clearTimeout(library.timer);
    clearTaskReceipt();
    setReader(library, false);
    library.node?.remove();
    window.removeEventListener("scroll", positionLibrary, true);
    window.removeEventListener("resize", positionLibrary);
    document.removeEventListener("visibilitychange", visibilityChanged);
    library = null;
  }

  // One transient receipt per video. Leave actionable errors and recovery links
  // in the existing dismissible notice, never in a clipped button.
  function clearTaskReceipt() {
    const receipt = library?.receipt;
    if (!receipt) return;
    const {button, title, label, timer} = receipt;
    clearTimeout(timer);
    delete library.receipt;
    delete button.dataset.receipt;
    button.style.removeProperty("--fp-progress");
    button.lastElementChild.textContent = label;
    button.removeAttribute("aria-description");
    button.title = title;
  }

  function showTaskReceipt(message, status) {
    const state = library;
    if (!state || !state.current()) return false;
    clearTaskReceipt();
    if (status.mode === "error") return false;
    let label;
    if (status.mode === "percent") label = status.percent + "%";
    else if (/^(下载成功|正在转写|正在下载|正在解析|等待下载|已导入)$/.test(message)) label = message;
    else if (status.mode === "done" && /转写成功$/.test(message)) label = "转写成功";
    else if (/已复用.*转写/.test(message)) label = "复用下载";
    else if (message === "转写排队中") label = "已排队";
    else if (/已提交|已接收/.test(message)) label = "已提交";
    else if (/已在处理中|本次点击已合并/.test(message)) label = "处理中";
    else return false;
    const submitting = label === "已提交" && state.anchor.querySelector('button[data-foilpage][aria-busy="true"]:not([data-reader])');
    const action = /转写/.test(message) ? "transcribe" : "download";
    const button = submitting || state.anchor.querySelector('button[data-foilpage="' + action + '"]');
    if (!button || !button.isConnected) return false;
    // A verified document always wins over a transient transcript receipt.
    if (button.dataset.reader) return true;
    const timed = status.mode === "percent" || /^正在|^等待|排队中$/.test(message);
    state.receipt = {button, title:button.title, label:button.lastElementChild.textContent,
      timer:setTimeout(clearTaskReceipt, timed ? 60000 : 2400)};
    button.title = message;
    button.setAttribute("aria-description", message);
    button.dataset.receipt = status.mode;
    if (status.mode === "percent") button.style.setProperty("--fp-progress", status.percent + "%");
    button.lastElementChild.textContent = label;
    return true;
  }

  function positionLibrary() {
    if (!library?.node || library.inline || library.positionPending) return;
    library.positionPending = true;
    requestAnimationFrame(() => {
      if (!library) return;
      library.positionPending = false;
      const {node, anchor} = library;
      if (!node || !anchor?.isConnected) { if (node) node.hidden = true; return; }
      // Keep shortcuts in the toolbar flow, even while the progress indicator
      // is changing width. Only native player controls need an independent dock.
      if (anchor.matches(".shengjian-bili-host.above-player, .shengjian-x-host:not(.fallback-floating), .shengjian-yt-host:not(.fallback-floating)")) {
        const row = anchor.matches(".shengjian-yt-host.in-controls")
          ? document.querySelector(".shengjian-yt-feedback") : anchor;
        if (row && node.parentElement !== row) row.prepend(node);
        node.hidden = false;
        return;
      }
      if (node.parentElement !== document.body) document.body.append(node);
      const rect = anchor.getBoundingClientRect();
      node.hidden = !rect.width || !rect.height || rect.bottom < 0 || rect.top > innerHeight
        || rect.right < 0 || rect.left > innerWidth || anchor.checkVisibility?.({checkOpacity:true, checkVisibilityCSS:true}) === false;
      if (node.hidden) return;
      node.style.left = Math.max(6, Math.min(rect.right - node.offsetWidth, innerWidth - node.offsetWidth - 6)) + "px";
      node.style.top = (rect.top >= 40 ? rect.top - node.offsetHeight - 6 : rect.bottom + 6) + "px";
    });
  }

  function visibilityChanged() {
    if (!document.hidden && library) refreshLibrary(library.url, false);
  }

  // The original button owns focus and geometry throughout. Only promote it
  // after the desktop confirms a document for this exact video.
  function setReader(state, available) {
    const old = state.reader;
    const button = available && state.anchor.querySelector('button[data-foilpage="transcribe"], #pageTranscribe');
    if (old && old.button === button) return;
    if (old) {
      const {button, label, icon, title, aria} = old;
      if (old.opening) button.removeAttribute("aria-busy");
      delete button.dataset.reader;
      button.lastElementChild.textContent = label;
      button.querySelector("svg path").setAttribute("d", icon);
      button.title = title;
      if (aria) button.setAttribute("aria-label", aria);
      else button.removeAttribute("aria-label");
      state.reader = null;
    }
    if (!button) return;
    if (state.receipt?.button === button) clearTaskReceipt();
    const path = button.querySelector("svg path");
    const aria = button.getAttribute("aria-label");
    state.reader = {button, aria, title: aria || button.title, icon: path.getAttribute("d"),
      label: button.dataset.feedback ? "转写" : button.lastElementChild.textContent};
    delete button.dataset.feedback;
    button.dataset.reader = "true";
    button.lastElementChild.textContent = state.inline ? "打开文稿" : "阅读";
    button.title = "在 FoilPage 打开文稿";
    button.setAttribute("aria-label", state.inline ? button.title : "阅读，" + button.title);
    path.setAttribute("d", state.inline
      ? "M12 6Q7 2 2 5v14q5-2 10 1 5-3 10-1V5q-5-3-10 1v14"
      : "M10 5Q6 2 2 4v12q4-2 8 1 4-3 8-1V4q-4-2-8 1v12");
  }

  // A click on the reader must never fall through to a fresh submission,
  // even if a swipe or deletion has just invalidated the displayed record.
  function readDocument(button, trusted, report, confirmedUrl) {
    const state = library;
    if (confirmedUrl) {
      if (state?.url !== confirmedUrl || !state.current()) return true;
      setReader(state, true);
      refreshLibrary(confirmedUrl); // Invalidate any older, still-pending lookup.
    }
    const reader = state?.reader;
    if (reader?.button !== button) return false;
    if (trusted && !reader.opening && button.isConnected && state.current()) {
      void openDocument(state, reader, report);
    }
    return true;
  }

  async function openExisting(state, destination) {
    if (state.verify && !await state.verify()) return;
    if (library !== state || !state.current()) return;
    return chrome.runtime.sendMessage({type:"shengjian-open-existing", url:state.url, destination});
  }

  async function openDocument(state, reader, report) {
    const current = () => library === state && state.reader === reader && state.current() && reader.button.isConnected;
    reader.opening = true;
    reader.button.setAttribute("aria-busy", "true");
    try {
      const reply = await openExisting(state, "document");
      if (!current()) return;
      if (reply?.missing) {
        setReader(state, false);
        refreshLibrary(state.url);
        report("文稿已移除，可重新转写", true);
      } else if (!reply?.ok) report("未能打开文稿，请检查 FoilPage 连接", true);
      else report("已打开文稿", false);
    } catch {
      if (current()) report("未能打开文稿，请重新连接 FoilPage", true);
    } finally {
      if (state.reader === reader) {
        reader.opening = false;
        reader.button.removeAttribute("aria-busy");
      }
    }
  }

  function renderLibrary(state, result) {
    if (library !== state || !state.current()) return;
    if (result?.ok && !state.reader?.opening) setReader(state, result.document);
    const label = result?.saved ? "已保存" : result?.audio ? "已有音频" : result?.active ? "处理中" : "";
    if (state.key === label && state.node?.isConnected) return;
    state.key = label;
    state.node?.remove();
    state.node = null;
    if (!label) return;
    const group = document.createElement("div");
    group.className = "foilpage-library" + (state.inline ? " is-inline" : "");
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label + " ↗";
    button.title = "在 FoilPage 查看任务";
    button.setAttribute("aria-label", label + "，" + button.title);
    button.addEventListener("click", async event => {
      event.stopPropagation();
      event.preventDefault();
      if (!event.isTrusted || button.disabled || state !== library || !state.current()) return;
      button.disabled = true;
      try {
        const reply = await openExisting(state, "download");
        if (reply?.ok || state !== library || !state.current()) return;
        if (reply?.missing) { refreshLibrary(state.url); button.textContent = "记录已变更"; return; }
        state.key = "";
        button.textContent = "请打开 FoilPage";
      } catch { state.key = ""; button.textContent = "请重新连接"; }
      finally { button.disabled = false; }
    });
    group.append(button);
    state.node = group;
    group.hidden = !state.inline;
    (state.inline || document.body).append(group);
    positionLibrary();
  }

  function refreshLibrary(url, refresh = true) {
    const state = library;
    if (!state || state.url !== url) return;
    clearTimeout(state.timer);
    const generation = ++state.generation;
    state.timer = setTimeout(async () => {
      if (document.hidden || state !== library || !state.current()) return;
      let result;
      try {
        result = await chrome.runtime.sendMessage({type:"shengjian-library-status", url, refresh});
      } catch { /* An unavailable desktop cannot confirm local assets. */ }
      if (state !== library || state.generation !== generation || !state.current()) return;
      renderLibrary(state, result);
      // Transcription completion may be silent. Only follow an active task.
      if (result?.active) state.timer = setTimeout(() => refreshLibrary(url), 15000);
    }, state.inline ? 0 : (refresh ? 300 : 800));
  }

  function watchLibrary(anchor, url, current, inline = null, verify = null) {
    if (!anchor || !url) { clearLibrary(); return; }
    if (library?.url === url && library.anchor === anchor) { positionLibrary(); return; }
    clearLibrary();
    library = {url, anchor, current, inline, verify, generation: 0};
    document.addEventListener("visibilitychange", visibilityChanged);
    if (!inline) {
      window.addEventListener("scroll", positionLibrary, {passive:true, capture:true});
      window.addEventListener("resize", positionLibrary, {passive:true});
    }
    refreshLibrary(url, false);
  }

  global.FoilPageActions?.clearLibrary?.();
  global.FoilPageActions = Object.freeze({ drawIcon, setProgress, showTaskReceipt, clearTaskReceipt, confirmDownload, closeConfirmDialogs, dockInGutter,
    watchLibrary, clearLibrary, refreshLibrary, readDocument });
})(globalThis);

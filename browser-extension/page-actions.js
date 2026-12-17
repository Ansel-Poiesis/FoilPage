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
    library.node?.remove();
    window.removeEventListener("scroll", positionLibrary, true);
    window.removeEventListener("resize", positionLibrary);
    document.removeEventListener("visibilitychange", visibilityChanged);
    library = null;
  }

  function positionLibrary() {
    if (!library?.node || library.inline || library.positionPending) return;
    library.positionPending = true;
    requestAnimationFrame(() => {
      if (!library) return;
      library.positionPending = false;
      const {node, anchor} = library;
      if (!node || !anchor?.isConnected) { if (node) node.hidden = true; return; }
      const first = anchor.querySelector("[data-foilpage='download']");
      const last = anchor.querySelector("[data-foilpage='transcribe']");
      const rect = anchor.getBoundingClientRect();
      node.hidden = !rect.width || !rect.height || rect.bottom < 0 || rect.top > innerHeight
        || rect.right < 0 || rect.left > innerWidth || anchor.checkVisibility?.({checkOpacity:true, checkVisibilityCSS:true}) === false;
      if (node.hidden) return;
      // In a regular toolbar the free space to the left is preferable to
      // covering the picture or its subtitles. Leave player controls alone.
      if (first && last && !anchor.matches(".in-controls, .fallback-floating")) {
        const start = first.getBoundingClientRect();
        const end = last.getBoundingClientRect();
        const left = Math.min(start.left, end.left) - node.offsetWidth - 8;
        if (left >= 6 && !anchor.querySelector(":scope > [class*='-pill']:not(.is-hidden):not([hidden])")) {
          node.style.left = left + "px";
          node.style.top = Math.max(4, start.top + (start.height - node.offsetHeight) / 2) + "px";
          return;
        }
      }
      node.style.left = Math.max(6, Math.min(rect.right - node.offsetWidth, innerWidth - node.offsetWidth - 6)) + "px";
      node.style.top = (rect.top >= 40 ? rect.top - node.offsetHeight - 6 : rect.bottom + 6) + "px";
    });
  }

  function visibilityChanged() {
    if (!document.hidden && library) refreshLibrary(library.url, false);
  }

  function renderLibrary(state, result) {
    if (library !== state || !state.current()) return;
    const actions = [];
    if (result?.saved || result?.audio || result?.active) {
      actions.push(["download", result.saved ? "已保存" : result.audio ? "已有音频" : "处理中", "查看任务"]);
    }
    if (result?.document) actions.push(["document", "打开文稿", "打开文稿"]);
    const key = JSON.stringify(actions);
    if (state.key === key && state.node?.isConnected) return;
    state.key = key;
    state.node?.remove();
    state.node = null;
    if (!actions.length) return;
    const group = document.createElement("div");
    group.className = "foilpage-library" + (state.inline ? " is-inline" : "");
    for (const [destination, label, hint] of actions) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = label + " ↗";
      button.title = "在 FoilPage " + hint;
      button.setAttribute("aria-label", destination === "document" ? button.title : label + "，" + button.title);
      button.addEventListener("click", async event => {
        event.stopPropagation();
        event.preventDefault();
        if (!event.isTrusted || button.disabled || state !== library || !state.current()) return;
        button.disabled = true;
        try {
          if (state.verify && !await state.verify()) {
            if (state === library) clearLibrary();
            return;
          }
          if (library !== state || !state.current()) return;
          const reply = await chrome.runtime.sendMessage({type:"shengjian-open-existing", url:state.url, destination});
          if (reply?.ok) return;
          if (reply?.missing) { refreshLibrary(state.url); button.textContent = "记录已变更"; return; }
          state.key = "";
          button.textContent = "请打开 FoilPage";
        } catch { state.key = ""; button.textContent = "请重新连接"; }
        finally { button.disabled = false; }
      });
      group.append(button);
    }
    state.node = group;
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
  global.FoilPageActions = Object.freeze({ drawIcon, setProgress, confirmDownload, closeConfirmDialogs, dockInGutter,
    watchLibrary, clearLibrary, refreshLibrary });
})(globalThis);

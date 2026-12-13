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

  global.FoilPageActions = Object.freeze({ drawIcon, setProgress, confirmDownload, closeConfirmDialogs, dockInGutter });
})(globalThis);

// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
/* FoilPage 应用壳：导航、路由、状态流、Toast、Modal、删除确认、顶栏操作 */
'use strict';

window.APP_VERSION = "0.4.1";
window.BASE_FONT_SIZE = 15;
window.isImeEnter = (e) => Boolean(e && (e.isComposing || e.keyCode === 229));
window.safeHttpsUrl = (value) => {
  if (typeof value !== "string") return "";
  const trimmed = value.trim();
  if (!trimmed || /[\u0000-\u001f\u007f]/.test(trimmed)) return "";
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === "https:" ? parsed.href : "";
  } catch (_) {
    return "";
  }
};
window.safeImageDataUrl = (value, maxLen = 131072) => {
  if (typeof value !== "string" || value.length > maxLen) return "";
  return /^data:image\/(?:png|jpeg|webp);base64,[A-Za-z0-9+/]+={0,2}$/.test(value) ? value : "";
};
window.bindRovingKeys = (container, selector, onSelect, { wrap = true, vertical = false } = {}) => {
  if (!container) return;
  const itemsOf = () => [...container.querySelectorAll(selector)].filter(
    (el) => !el.hidden && !el.disabled && el.getClientRects().length,
  );
  const syncTabIndex = (activeEl = null) => {
    const items = [...container.querySelectorAll(selector)];
    if (!items.length) return;
    const current = activeEl || items.find(
      (el) => el.getAttribute("aria-selected") === "true"
        || el.getAttribute("aria-checked") === "true"
        || el.classList.contains("is-active")
        || el.classList.contains("active"),
    ) || items[0];
    items.forEach((el) => { el.tabIndex = el === current ? 0 : -1; });
  };
  syncTabIndex();
  container.addEventListener("keydown", (event) => {
    const prevKey = vertical ? "ArrowUp" : "ArrowLeft";
    const nextKey = vertical ? "ArrowDown" : "ArrowRight";
    const altPrev = vertical ? "ArrowLeft" : "ArrowUp";
    const altNext = vertical ? "ArrowRight" : "ArrowDown";
    if (![prevKey, nextKey, altPrev, altNext, "Home", "End"].includes(event.key)) return;
    const current = event.target?.closest?.(selector);
    if (!current || !container.contains(current)) return;
    const items = itemsOf();
    if (items.length < 2) return;
    const index = items.indexOf(current);
    if (index < 0) return;
    let nextIdx = index;
    if (event.key === "Home") nextIdx = 0;
    else if (event.key === "End") nextIdx = items.length - 1;
    else if (event.key === nextKey || event.key === altNext) nextIdx = wrap ? (index + 1) % items.length : Math.min(items.length - 1, index + 1);
    else if (event.key === prevKey || event.key === altPrev) nextIdx = wrap ? (index - 1 + items.length) % items.length : Math.max(0, index - 1);
    if (nextIdx === index) return;
    event.preventDefault();
    const target = items[nextIdx];
    syncTabIndex(target);
    target.focus({ preventScroll: true });
    if (typeof onSelect === "function") onSelect(target);
  });
  return syncTabIndex;
};
window.lockButtonWidth = (btn) => {
  if (!btn || !btn.getBoundingClientRect) return;
  const w = Math.ceil(btn.getBoundingClientRect().width);
  if (w > 0) {
    const prev = parseFloat(btn.style.minWidth) || 0;
    btn.style.minWidth = Math.max(prev, w) + "px";
  }
};
window.unlockButtonWidth = (btn) => {
  if (btn && btn.style) btn.style.minWidth = "";
};

window.AppState = {
  settings: null,
  tasks: [],
  summary: { total: 0, active: 0, terminal: 0, completed: 0, progress: 0, text: "转写进度：空闲" },
  worker: { running: false, label: "Worker 已停止", meta: "" },
  resources: null,
  currentView: "workbench",
  releaseChannel: 'formal',
  launchContext: {mode:"manual", sequence:0},
  selected: new Set(),
  anchorId: null,
  filter: "全部",
};

/* 精致器物打勾微音效：Web Audio 即时合成陶瓷轻叩/勾笔确认音，零延迟、遵循无声设置。 */
window.AppSound = (() => {
  let ctx = null;
  let lastAt = 0;
  function getContext() {
    if (ctx) return ctx;
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return null;
    ctx = new AudioCtx();
    return ctx;
  }
  function isMuted() {
    return AppState.settings?.notification_sound_pack === "silent";
  }
  function playCheck(checked = true) {
    if (isMuted()) return false;
    const nowMs = performance.now();
    if (nowMs - lastAt < 35) return false;
    lastAt = nowMs;
    try {
      const audio = getContext();
      if (!audio) return false;
      if (audio.state === "suspended") audio.resume().catch(() => {});
      const t0 = audio.currentTime;
      const master = audio.createGain();
      master.gain.setValueAtTime(1, t0);
      master.connect(audio.destination);

      if (checked) {
        // 第一声：极短的纸笔/陶瓷触底轻叩（28ms）
        const clickOsc = audio.createOscillator();
        const clickGain = audio.createGain();
        clickOsc.type = "triangle";
        clickOsc.frequency.setValueAtTime(580, t0);
        clickOsc.frequency.exponentialRampToValueAtTime(860, t0 + 0.026);
        clickGain.gain.setValueAtTime(0.001, t0);
        clickGain.gain.linearRampToValueAtTime(0.10, t0 + 0.004);
        clickGain.gain.exponentialRampToValueAtTime(0.0008, t0 + 0.032);
        clickOsc.connect(clickGain).connect(master);
        clickOsc.start(t0);
        clickOsc.stop(t0 + 0.035);

        // 第二声：清亮上扬的玉石确认泛音（D6 → G6 轻提，约 75ms）
        const chimeOsc = audio.createOscillator();
        const chimeGain = audio.createGain();
        chimeOsc.type = "sine";
        chimeOsc.frequency.setValueAtTime(1174.66, t0 + 0.024);
        chimeOsc.frequency.exponentialRampToValueAtTime(1567.98, t0 + 0.064);
        chimeGain.gain.setValueAtTime(0.0008, t0 + 0.024);
        chimeGain.gain.linearRampToValueAtTime(0.085, t0 + 0.032);
        chimeGain.gain.exponentialRampToValueAtTime(0.0006, t0 + 0.105);
        chimeOsc.connect(chimeGain).connect(master);
        chimeOsc.start(t0 + 0.024);
        chimeOsc.stop(t0 + 0.11);
      } else {
        // 取消勾选：轻柔低落的一声回弹轻嗒（45ms）
        const offOsc = audio.createOscillator();
        const offGain = audio.createGain();
        offOsc.type = "sine";
        offOsc.frequency.setValueAtTime(520, t0);
        offOsc.frequency.exponentialRampToValueAtTime(340, t0 + 0.044);
        offGain.gain.setValueAtTime(0.001, t0);
        offGain.gain.linearRampToValueAtTime(0.06, t0 + 0.005);
        offGain.gain.exponentialRampToValueAtTime(0.0006, t0 + 0.05);
        offOsc.connect(offGain).connect(master);
        offOsc.start(t0);
        offOsc.stop(t0 + 0.055);
      }
      return true;
    } catch (_) {
      return false;
    }
  }
  return { playCheck, isMuted };
})();

document.addEventListener("change", (event) => {
  const target = event.target;
  if (!event.isTrusted || !target?.matches?.('input[type="checkbox"]:not(.job-check-input)')) return;
  window.AppSound?.playCheck(Boolean(target.checked));
});

const PAGES = [
  {key:'clips', label:'摘录', title:'摘录', icon:'<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v17l-6-4-6 4z"/><path d="M10 8h4"/></svg>'},
  {key:'explore', label:'探索', title:'探索', icon:'<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m16 8-2.5 5.5L8 16l2.5-5.5z"/></svg>'},
  { key: 'setup', label: '准备', title: '准备', icon: `<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m8.5 12.2 2.4 2.4 4.6-5"/></svg>` },
  { key: "workbench", label: "任务", title: "任务", icon: AppIcons('tasks') },
  { key: "videos", label: "视频", title: "视频", icon: `<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="3"/><path d="m10 8 6 4-6 4Z"/></svg>` },
  { key: "library", label: "文本库", title: "文本库", icon: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 5a2 2 0 0 1 2-2h11a3 3 0 0 1 3 3v15H6a2 2 0 0 0-2 2Z"/><path d="M4 5v16a2 2 0 0 1 2-2h14M8 7h8M8 11h8"/></svg>` },
];

/* 使用与订阅、设置固定在侧边栏底部。 */
/* 底部固定组（先生 2026-10-19）：常见问题置于订阅上方，与设置一起固定在侧边栏底部。 */
const FAQ_PAGE = { key: "faq", label: "常见问题", title: "常见问题", icon: `<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 17v.01"/><path d="M12 13.5c0-2 2.2-2.2 2.2-4.2a2.2 2.2 0 1 0-4.4 0"/><path d="M9.5 9a2.5 2.5 0 0 1 5 0c0 2-2.5 2.4-2.5 4.5v.5"/></svg>` };
const SUBSCRIPTION_PAGE = { key: "subscription", label: "订阅", title: "使用与订阅", icon: `<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 10h18M7 15h3"/></svg>` };
const SETTINGS_PAGE = { key: "settings", label: "设置", title: "设置", icon: `<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .34 1.88l.06.06-2.1 2.1-.06-.06a1.7 1.7 0 0 0-1.88-.34 1.7 1.7 0 0 0-1.04 1.56v.1h-3v-.1A1.7 1.7 0 0 0 10.68 18.6a1.7 1.7 0 0 0-1.88.34l-.06.06-2.1-2.1.06-.06A1.7 1.7 0 0 0 7.04 15 1.7 1.7 0 0 0 5.48 14H5.4v-3h.08A1.7 1.7 0 0 0 7.04 9.96 1.7 1.7 0 0 0 6.7 8.08l-.06-.06 2.1-2.1.06.06a1.7 1.7 0 0 0 1.88.34A1.7 1.7 0 0 0 11.72 4.8v-.1h3v.1a1.7 1.7 0 0 0 1.04 1.52 1.7 1.7 0 0 0 1.88-.34l.06-.06 2.1 2.1-.06.06a1.7 1.7 0 0 0-.34 1.88A1.7 1.7 0 0 0 20.96 11h.08v3h-.08A1.7 1.7 0 0 0 19.4 15Z"/></svg>` };
const BOTTOM_PAGES = [FAQ_PAGE, SUBSCRIPTION_PAGE, SETTINGS_PAGE];

// Acquisition tools have their own stable place in the sidebar.
PAGES.push(
  { key: 'browser', label: '浏览器', title: '浏览器', icon: AppIcons('browser') },
  { key: 'links', label: '链接下载', title: '链接下载', icon: AppIcons('link') },
  { key: 'import', label: '导入媒体', title: '导入媒体', icon: AppIcons('import') },
);
// 先生 2026-10-19：新手引导不再常驻左侧导航（再入口：设置 → 关于 →
// 「重新阅读新手引导」；首用引导流程不受影响）。

const TOAST_ICONS = {
  success: '<svg class="toast-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m8.8 12.2 2.2 2.2 4.2-4.6"/></svg>',
  error: '<svg class="toast-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 8v5M12 16.5v.01"/></svg>',
  info: '<svg class="toast-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 7.5v.01"/></svg>',
  close: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m18 6-12 12M6 6l12 12"/></svg>',
};

const toastManager = (() => {
  const clocks = new WeakMap();
  const batches = new WeakMap();

  function ensureStack() {
    let stack = document.getElementById("toastStack");
    if (!stack) {
      stack = document.createElement("div");
      stack.id = "toastStack";
      stack.className = "toast-stack";
      stack.setAttribute("aria-label", "应用内通知");
      document.body.appendChild(stack);
    }
    return stack;
  }

  function syncPrimaryId(stack) {
    const active = [...stack.querySelectorAll(".toast-item:not([hidden])")];
    const placeholder = stack.querySelector(".toast-placeholder");
    stack.querySelectorAll("#toast, .toast").forEach((node) => {
      if (node !== active[active.length - 1]) {
        if (node.id === "toast") node.removeAttribute("id");
        node.classList.remove("toast");
      }
    });
    if (active.length) {
      if (placeholder) placeholder.remove();
      const latest = active[active.length - 1];
      latest.id = "toast";
      latest.classList.add("toast");
    } else if (!document.getElementById("toast")) {
      const idle = placeholder || document.createElement("div");
      idle.id = "toast";
      idle.className = "toast toast-placeholder";
      idle.setAttribute("role", "status");
      idle.setAttribute("aria-live", "polite");
      idle.hidden = true;
      idle.textContent = "";
      if (!idle.isConnected) stack.appendChild(idle);
    }
  }

  function schedule(item, reset = false) {
    const clock = clocks.get(item);
    if (!clock) return;
    const now = performance.now();
    if (clock.timer) {
      clearTimeout(clock.timer);
      item.classList.remove('is-fading');
      clock.remaining -= now - clock.started;
      clock.timer = null;
    }
    if (reset) clock.remaining = clock.duration;
    if (item.hidden || document.hidden || item.matches(':hover, :focus-within')) return;
    clock.started = now;
    const fade = Math.min(150, Math.max(0, clock.remaining));
    clock.timer = setTimeout(() => {
      item.classList.add('is-fading');
      clock.timer = setTimeout(() => dismiss(item), fade);
    }, Math.max(0, clock.remaining - fade));
  }

  function isDialogOpen() {
    if (document.querySelector('#modalRoot .modal')) return true;
    for (const el of document.querySelectorAll('[aria-modal="true"]')) {
      if (!el.hidden && !el.closest('[aria-hidden="true"], [hidden]')) return true;
    }
    return false;
  }

  function layout() {
    const stack = document.getElementById("toastStack");
    if (!stack) return;
    const modal = isDialogOpen();
    const items = [...stack.querySelectorAll('.toast-item')];
    // Keep an action reachable while a person is using it. Background results
    // wait for the current dialog to close and do not use up their timeout.
    const held = items.filter(node => node.matches(':focus-within, :hover'));
    const results = items.filter(node => node.classList.contains('is-rich'));
    const feedback = items.findLast(node => !node.classList.contains('is-rich'));
    const visible = new Set(modal ? [] : held);
    if (feedback) visible.add(feedback);
    // An error should not spend its entire lifetime behind successful jobs.
    results.sort((a, b) => Number(b.matches('.err')) - Number(a.matches('.err')));
    if (!modal) for (const result of results) {
      if (visible.size >= 2) break;
      visible.add(result);
    }
    for (const item of items) {
      item.hidden = !visible.has(item);
      schedule(item);
    }
    syncPrimaryId(stack);
  }
  document.addEventListener('visibilitychange', layout);

  function dismiss(item, restoreFocus = false) {
    if (!item?.isConnected) return;
    const clock = clocks.get(item);
    clearTimeout(clock?.timer);
    clocks.delete(item);
    item.remove();
    layout();
    if (restoreFocus && clock?.origin?.isConnected) clock.origin.focus({preventScroll:true});
  }

  // The desktop already batches concurrent jobs. Consecutive single-job
  // pushes share a receipt, but each keeps its own destination.
  function renderBatch(item) {
    const entries = [...batches.get(item).values()];
    const first = entries[0];
    const many = entries.length > 1;
    const label = item.dataset.group === 'download' ? '下载' : '转写';
    const title = item.querySelector('.toast-title');
    title.title = title.textContent = I18n.t(many ? `已完成 ${entries.length} 项${label}任务` : first.title);
    const msg = item.querySelector('.toast-msg');
    msg.title = msg.textContent = entries.slice(-2).map(entry => entry.text).join('、');
    const action = item.querySelector('.toast-action');
    action.textContent = I18n.t(many ? '查看全部' : first.actionLabel);
    if (many) action.setAttribute('aria-haspopup', 'dialog');
    else action.removeAttribute('aria-haspopup');
  }

  function chooseResult(item, batch) {
    const mask = openModal(item.querySelector('.toast-title').textContent, '');
    const body = mask.querySelector('.modal-body');
    body.classList.add('toast-results');
    item.dataset.choosing = '';
    mask._onClose = () => { delete item.dataset.choosing; };
    for (const [key, entry] of batch) {
      const button = document.createElement('button');
      button.type = 'button';
      button.dataset.i18nSkip = '';
      const name = document.createElement('span');
      name.textContent = entry.text || entry.title;
      button.appendChild(name);
      button.onclick = () => {
        closeModal();
        if (entry.onAction() === false) return;
        batch.delete(key);
        renderBatch(item);
        schedule(item, true);
      };
      body.appendChild(button);
    }
    body.firstElementChild.focus({preventScroll:true});
  }

  function show(message, kind, options = null) {
    const stack = ensureStack();
    const opts = options && typeof options === "object" ? options : {};
    const tone = kind === "error" ? "error" : kind === "success" ? "success" : "info";
    const text = String(message ?? "");
    const titleText = opts.title ? String(opts.title) : "";
    const dedupeKey = JSON.stringify([opts.targetKey, tone, titleText, text]);
    const items = [...stack.querySelectorAll('.toast-item')];
    const existing = items.find(n => batches.get(n)?.has(dedupeKey) ?? n.dataset.dedupe === dedupeKey);
    if (existing && (opts.targetKey || !opts.onAction)) {
      schedule(existing, true);
      return existing;
    }
    const entry = {title:titleText, text, actionLabel:opts.actionLabel, onAction:opts.onAction};
    if (opts.group) {
      const group = items.find(n => n.dataset.group === opts.group && !n.matches(':focus-within, :hover, [data-choosing]'));
      if (group) {
        batches.get(group).set(dedupeKey, entry);
        renderBatch(group);
        schedule(group, true);
        return group;
      }
    }
    if (!opts.onAction && !titleText) dismissTransient();

    // Remove the idle placeholder if present
    stack.querySelector(".toast-placeholder")?.remove();

    const item = document.createElement("div");
    item.className = "toast-item" + (tone === "error" ? " err" : tone === "success" ? " ok" : "");
    item.dataset.dedupe = dedupeKey;
    item.setAttribute("role", kind === "error" ? "alert" : "status");
    item.setAttribute("aria-live", kind === "error" ? "assertive" : "polite");

    const hasRich = Boolean(titleText || typeof opts.onAction === "function");
    if (hasRich) item.classList.add("is-rich");

    const iconHost = document.createElement("span");
    iconHost.className = "toast-icon-wrap";
    iconHost.setAttribute("aria-hidden", "true");
    iconHost.innerHTML = opts.symbol && tone !== 'error' ? AppIcons(opts.symbol) : TOAST_ICONS[tone];

    const body = document.createElement("div");
    body.className = "toast-body";
    if (titleText) {
      const head = document.createElement("div");
      head.className = "toast-title";
      head.title = head.textContent = titleText;
      body.appendChild(head);
    }
    const msgNode = document.createElement("div");
    msgNode.className = "toast-msg";
    if (hasRich) msgNode.dataset.i18nSkip = '';
    msgNode.textContent = text;
    msgNode.title = text;
    body.appendChild(msgNode);

    item.append(iconHost, body);

    if (typeof opts.onAction === "function") {
      item.classList.add("is-actionable");
      if (opts.group) {
        item.dataset.group = opts.group;
        batches.set(item, new Map([[dedupeKey, entry]]));
      }
      const invokeAction = () => {
        const batch = batches.get(item);
        if (batch?.size > 1) return chooseResult(item, batch);
        const result = (batch ? batch.values().next().value : entry).onAction();
        if (result !== false) dismiss(item);
      };
      if (opts.actionLabel) {
        const actionBtn = document.createElement("button");
        actionBtn.type = "button";
        actionBtn.className = "toast-action";
        actionBtn.textContent = I18n.t(opts.actionLabel);
        actionBtn.onclick = (event) => {
          event.stopPropagation();
          invokeAction();
        };
        item.appendChild(actionBtn);
      }
      item.onclick = () => {
        invokeAction();
      };
    }

    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "toast-close";
    closeBtn.setAttribute("aria-label", I18n.t("关闭通知"));
    closeBtn.innerHTML = TOAST_ICONS.close;
    closeBtn.onclick = (event) => {
      event.stopPropagation();
      dismiss(item, true);
    };
    item.appendChild(closeBtn);

    const duration = Number(opts.duration) || (tone === "error" ? 11000 : hasRich ? 7600 : 2800);
    clocks.set(item, {duration, remaining:duration});
    item.addEventListener("pointerenter", () => schedule(item));
    item.addEventListener("pointerleave", layout);
    item.addEventListener("focusin", event => {
      if (event.relatedTarget && !stack.contains(event.relatedTarget)) clocks.get(item).origin = event.relatedTarget;
      schedule(item);
    });
    item.addEventListener("focusout", () => queueMicrotask(layout));
    item.addEventListener("keydown", event => {
      if (event.key === "Escape") { event.stopPropagation(); dismiss(item, true); }
    });

    item.hidden = true;
    stack.appendChild(item);
    layout();
    return item;
  }

  function dismissTransient() {
    const stack = document.getElementById("toastStack");
    if (!stack) return;
    const items = [...stack.querySelectorAll(".toast-item:not(.is-rich)")];
    items.forEach((item) => dismiss(item));
  }

  return { show, dismiss, dismissTransient, layout };
})();
window.toastManager = toastManager;

function toast(message, kind, options = null) {
  return toastManager.show(message, kind, options);
}

let modalReturnFocus = null;
// WebView can focus the first link at startup and report :focus-visible.
// Show this navigation shortcut only after an actual Tab key, not autofocus.
document.addEventListener('keydown', event => {
  if (!event.isTrusted || event.key !== 'Tab' || event.altKey || event.ctrlKey || event.metaKey) return;
  const firstTab = document.body.dataset.keyboardNavigation !== 'true';
  document.body.dataset.keyboardNavigation = 'true';
  if (firstTab && document.activeElement?.classList.contains('skip-link')) event.preventDefault();
}, true);
window.addEventListener('blur', () => { document.body.dataset.keyboardNavigation = 'false'; });
document.addEventListener('pointerdown', (event) => {
  document.body.dataset.keyboardNavigation = 'false';
  const stack = document.getElementById('toastStack');
  if (stack && !stack.contains(event.target)) {
    toastManager.dismissTransient();
  }
});
function openModal(title, bodyHtml, footHtml) {
  if (document.getElementById("modalRoot").firstElementChild) closeModal({ skipLayout: true });
  const root = document.getElementById("modalRoot");
  modalReturnFocus = document.activeElement;
  root.innerHTML = `<div class="modal-mask"><div class="modal" role="dialog" aria-modal="true" aria-labelledby="modalTitle" tabindex="-1">
    <div class="modal-head"><span class="t" id="modalTitle"></span><button class="modal-x" type="button" aria-label="关闭对话框">×</button></div>
    <div class="modal-body"></div><div class="modal-foot"></div></div></div>`;
  const mask = root.firstElementChild;
  const dialog = mask.querySelector(".modal");
  mask.querySelector(".t").textContent = title;
  mask.querySelector(".modal-body").innerHTML = bodyHtml;
  if (footHtml) mask.querySelector(".modal-foot").innerHTML = footHtml;
  mask.querySelector(".modal-x").onclick = () => closeModal();
  mask.addEventListener("mousedown", (e) => { if (e.target === mask) closeModal(); });
  const app = document.querySelector(".app");
  if (app) app.inert = true;
  const trapKeydown = (e) => {
    if (e.key === "Escape") { e.preventDefault(); closeModal(); return; }
    if (e.key !== "Tab") return;
    const focusable = [...mask.querySelectorAll('button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), a[href], summary, [tabindex]:not([tabindex="-1"])')]
      .filter(el => !el.hidden && !el.closest("[hidden]") && el.getClientRects().length);
    const first = focusable[0], last = focusable[focusable.length - 1];
    if (!first) { e.preventDefault(); dialog.focus(); }
    else if (document.activeElement === dialog || !mask.contains(document.activeElement)) { e.preventDefault(); (e.shiftKey ? last : first).focus(); }
    else if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  };
  mask.addEventListener("keydown", trapKeydown);
  const initial = dialog.querySelector("#dlgCancel, [autofocus], .modal-foot button:not(:disabled)") || dialog;
  initial.focus({ preventScroll:true });
  toastManager.layout();
  return mask;
}
function closeModal(options = null) {
  const skipLayout = Boolean(options && typeof options === "object" && options.skipLayout);
  const root = document.getElementById("modalRoot");
  const onClose = root.firstElementChild?._onClose;
  const savedReturnFocus = modalReturnFocus;
  root.querySelectorAll("video").forEach(video => {
    video.pause(); video.removeAttribute("src"); video.load();
  });
  root.innerHTML = "";
  if (typeof onClose === "function") {
    try { onClose(); } catch (_) {}
  }
  // Only restore inert/focus/toasts if onClose() did not immediately open a replacement modal.
  if (!root.firstElementChild) {
    const app = document.querySelector(".app");
    if (app) app.inert = false;
    if (!skipLayout) toastManager.layout();
    if (savedReturnFocus && savedReturnFocus.isConnected && modalReturnFocus === savedReturnFocus) {
      savedReturnFocus.focus({ preventScroll:true });
    }
    if (modalReturnFocus === savedReturnFocus) modalReturnFocus = null;
  }
}

async function copyText(text, tip, {silent = false} = {}) {
  let copied = false;
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      copied = true;
    } catch (_) { /* WebView2 may deny the async API. Use the same fallback as older hosts. */ }
  }
  if (!copied) fallbackCopy(text, () => { copied = true; });
  if (copied && !silent) toast(tip || "已复制", "success");
  return copied;
}
function fallbackCopy(text, done) {
  const returnFocus = document.activeElement;
  let ta;
  try {
    ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    if (document.execCommand("copy") !== true) throw new Error("copy denied");
    done();
  } catch (e) { toast("复制失败", "error"); }
  finally {
    ta?.remove();
    if (returnFocus?.isConnected) returnFocus.focus({ preventScroll:true });
  }
}

window.ConfirmDiscard = {
  run({ onDiscard, message }) {
    const mask = openModal(
      "放弃未保存的修改？",
      '<p id="discardMessage"></p>',
      '<button class="btn ghost" id="dlgCancel">继续编辑</button><button class="btn danger" id="discardChanges">放弃修改</button>'
    );
    mask.querySelector('#discardMessage').textContent = message || '离开后，这次未保存的修改将丢失。';
    mask.querySelector('#dlgCancel').onclick = closeModal;
    mask.querySelector('#discardChanges').onclick = () => { closeModal(); onDiscard(); };
  },
};

/* 删除确认：受“设置-删除前确认”开关控制；弹窗内可勾选“不再提醒” */
window.ConfirmDelete = {
  run(opts) {
    const s = AppState.settings || {};
    if (s[opts.settingKey || "confirm_delete"] === false) {
      opts.onConfirm();
      return;
    }
    const optOut = opts.settingKey ? "" :
      '<label class="dlg-check"><input type="checkbox" id="dlgNoAsk"><span>不再提醒，下次直接删除</span></label>';
    const mask = openModal(
      "确认删除",
      `<div class="dlg-delete">
         <div class="dlg-text" id="dlgText"></div>
         ${optOut}
       </div>`,
      `<button class="btn ghost" id="dlgCancel">取消</button>
       <button class="btn danger" id="dlgOk">删除</button>`
    );
    mask.querySelector("#dlgText").textContent =
      opts.message || "确定要删除选中的内容吗？相关文件将一并移除，删除后不可恢复。";
    mask.querySelector("#dlgCancel").onclick = closeModal;
    mask.querySelector("#dlgOk").onclick = () => {
      const noAsk = mask.querySelector("#dlgNoAsk")?.checked;
      if (noAsk) {
        AppApi.saveSettings({ confirm_delete: false }).then((settings) => {
          if (!settings || settings.ok === false || typeof settings.confirm_delete !== 'boolean') throw new Error('settings not saved');
          AppState.settings = { ...AppState.settings, confirm_delete:settings.confirm_delete };
        }).catch(() => toast('未能保存删除确认设置', 'error'));
      }
      closeModal();
      opts.onConfirm();
    };
  },
};

/* 浅色主题集合：原生标题栏随之下发 light，其余为 dark */
const LIGHT_THEMES = new Set(["paper", "latte", "nord-light"]);
const KNOWN_THEMES = new Set([
  "dark", "paper", "dracula", "tokyo-night", "nord", "mocha",
  "gruvbox", "rose-pine", "latte", "nord-light",
]);

let themeSwitchSeq = 0;

function applyTheme() {
  window.I18n?.setLanguage(AppState.settings?.ui_language || "zh-CN");
  const s = AppState.settings || {};
  let theme = s.theme || "dark";
  // Old installs can briefly expose a legacy value before settings migration.
  // Keep that transition deterministic and never render the retired light UI.
  if (theme === "light") theme = "paper";
  if (theme === "system") theme = "dark";
  if (!KNOWN_THEMES.has(theme)) theme = "dark";
  const accent = s.accent || "green";
  const prevTheme = document.body.dataset.theme;
  const prevAccent = document.body.dataset.accent;
  const visualChanged = Boolean(prevTheme && (prevTheme !== theme || prevAccent !== accent));
  const root = document.documentElement;
  const scheme = LIGHT_THEMES.has(theme) ? "light" : "dark";
  if (visualChanged) root.classList.add("theme-switching");
  root.style.colorScheme = scheme;
  document.body.dataset.theme = theme;
  document.body.dataset.accent = accent;
  document.body.dataset.backgroundStyle = ['plain','glow','texture'].includes(s.background_style) ? s.background_style : 'glow';
  if (visualChanged) {
    const seq = ++themeSwitchSeq;
    void root.offsetWidth;
    requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        if (seq === themeSwitchSeq) root.classList.remove("theme-switching");
      });
    });
  }
  /* 通知原生标题栏随主题变色（浏览器 mock 下静默忽略） */
  try {
    if (window.AppApi && window.AppApi.inWebview) {
      AppApi.setNativeTheme(scheme).catch(() => {});
    }
  } catch (e) { /* ignore */ }
}

function applyFontScale() {
  const s = AppState.settings || {};
  const scale = parseFloat(s.font_scale) || 1.15;
  document.body.style.fontSize = (window.BASE_FONT_SIZE * scale).toFixed(2) + "px";
}

function applyMotion() {
  const s = AppState.settings || {};
  document.body.dataset.animations = s.animations === false ? "off" : "on";
}

function buildNav() {
  const nav = document.getElementById("nav");
  nav.innerHTML = "";
  const all = [PAGES.find(p => p.key === 'library'), ...PAGES.filter(p => !['library','setup'].includes(p.key)),
    PAGES.find(p => p.key === 'setup'), ...BOTTOM_PAGES];
  all.forEach((p) => {
    if (p.key === 'workbench') {
      const label = document.createElement('div'); label.className = 'nav-section'; label.textContent = '工具'; nav.append(label);
    }
    const row = document.createElement("button");
    row.type = 'button';
    row.className = "nav-row" + (p.key === 'faq' ? ' pinned' : '');
    row.dataset.page = p.key;
    row.title = p.label;
    row.setAttribute('aria-label', p.label);
    row.innerHTML = `<span class="ind"></span><span class="nav-icon">${p.icon}</span><span class="nav-label"></span>`;
    row.querySelector(".nav-label").textContent = p.label;
    row.onclick = () => switchView(p.key);
    nav.appendChild(row);
    if (p.key === 'clips' || p.key === 'explore') row.dataset.libraryAction = p.key;
  });
}

function switchView(key, navigation = null) {
  ++nativeRequest;
  document.body.dataset.keyboardNavigation = 'false';
  if (key === 'guide') { if (window.Onboarding) window.Onboarding.show(); return; }
  const page = key === 'start'
    ? {title:I18n.language === 'en' ? 'Start' : '开始'}
    : PAGES.concat(BOTTOM_PAGES).find((p) => p.key === key);
  if (!page) return;
  if (AppState.currentView === 'start') FirstRead.leave();
  if (AppState.currentView === 'library' && key === 'library' && !navigation) { window.Library.refreshLight(); return; }
  if (AppState.currentView === 'library' && window.Library?.canLeave
      && !window.Library.canLeave(() => switchView(key, navigation))) return false;
  if (AppState.currentView === "subscription" && key !== "subscription") window.Subscription.leave();
  if (AppState.currentView === "setup" && key !== "setup") window.Setup.leave();
  if (AppState.currentView === "workbench" && key !== "workbench") window.Workbench?.leave?.();
  if (AppState.currentView === "settings" && key !== "settings") window.Settings?.leave?.();
  if (AppState.currentView === "videos" && key !== "videos") window.Videos?.leave?.();
  if (["browser", "import", "links"].includes(AppState.currentView) && AppState.currentView !== key) {
    window.Tools?.leave?.();
  }
  if (['clips','explore'].includes(AppState.currentView)) Library.leaveCollection(AppState.currentView);
  window.MaterialNavigation.entered(key, navigation);
  AppState.currentView = key;
  document.querySelectorAll(".page").forEach((el) => el.classList.remove("active"));
  const target = document.getElementById("page-" + key);
  target.classList.add("active");
  document.getElementById("pageTitle").textContent = page.title;
  document.querySelectorAll(".nav-row").forEach((el) => {
    el.classList.toggle("active", el.dataset.page === key);
    if (el.dataset.page === key) el.setAttribute('aria-current', 'page'); else el.removeAttribute('aria-current');
  });
  renderTopActions(key);
  if (key === 'start') FirstRead.show(navigation?.sample);
  else if (key === "workbench") window.Workbench.enter(navigation?.target);
  else if (key === "videos") window.Videos.render(navigation?.target);
  else if (key === "library") {
    const ready = window.Library.render(navigation?.target);
    const ticket = nativeRequest;
    if (navigation?.afterRead) ready.then(() => {
      if (ticket === nativeRequest && AppState.currentView === 'library') navigation.afterRead();
    });
  }
  else if (key === 'clips' || key === 'explore') window.Library.collection(key,navigation);
  else if (key === "settings") window.Settings.render();
  else if (key === "subscription") window.Subscription.render();
  else if (key === "faq") window.FaqPage.render();
  else if (key === "setup") {
    window.Setup.render();
    if (navigation?.target?.step) window.Setup.showStep(navigation.target.step);
  }
  else window.Tools.render(key);
  window.AccountAccess.sync();
}

let nativeRequest = 0;
window.openNativeTarget = async function({view, taskIds} = {}) {
  if (!['library', 'workbench'].includes(view) || !Array.isArray(taskIds) || !taskIds.length ||
      !taskIds.every(id => typeof id === 'string' && /^(?:job|dl):[0-9a-f]{12}$/.test(id))) return;
  // A browser click may beat the desktop's next task push. Never redirect
  // after a subsequent navigation while the list was being refreshed.
  const request = ++nativeRequest;
  if (view === 'workbench' && !AppState.tasks.some(task => taskIds.includes(task.task_id))) {
    await window.Workbench.refreshAll();
    if (request !== nativeRequest) return;
  }
  window.MaterialNavigation.go(view, {taskIds});
};

function renderTopActions(viewKey) {
  const host = document.getElementById("viewActions");
  if (!host) return;
  if (viewKey === "workbench" && window.Workbench?.openQuickAdd) {
    if (!host.querySelector("#quickAddBtn")) {
      const pair = document.createElement('div');
      pair.className = 'quick-add-pair';
      pair.setAttribute('role', 'group');
      pair.setAttribute('aria-label', I18n.t('添加内容'));
      for (const [id, icon, label, tab] of [
        ['quickAddBtn', 'link', '粘贴链接', 'links'],
        ['quickFilesBtn', 'import', '选择文件', 'files'],
        ['quickFolderBtn', 'folder', '选择文件夹', 'folder'],
      ]) {
        const btn = document.createElement('button');
        btn.id = id;
        btn.type = 'button';
        btn.className = 'btn primary small top-quick-add';
        btn.title = I18n.t(label);
        btn.setAttribute('aria-label', btn.title);
        btn.innerHTML = AppIcons(icon) + '<span class="quick-add-label"></span>';
        btn.querySelector('span').textContent = btn.title;
        btn.onclick = () => window.Workbench.openQuickAdd(tab);
        pair.append(btn);
      }
      host.replaceChildren(pair);
      syncWindowDragRegion();
    }
  } else if (host.childElementCount) {
    host.replaceChildren();
  }
}

function renderWorkerCard() {
  /* 侧边栏 worker 卡已按先生要求移除；Worker 状态仍在设置-模型页展示 */
}

/* Desktop delivers notifications independently of WebView visibility. */
const NOTIFY_ACTIVE = ["queued", "running", "retryable", "received", "resolving", "awaiting_browser", "downloading", "imported", "transcribing"];
function renderWindowChrome(state) {
  const enabled = state?.enabled === true;
  AppState.windowChrome = enabled ? {...AppState.windowChrome, ...state} : {enabled:false};
  document.body.dataset.windowChrome = String(enabled);
  document.getElementById("windowChrome").hidden = !enabled;
  const max = document.getElementById("windowMaximize");
  const maximized = enabled && AppState.windowChrome.maximized === true;
  document.body.dataset.windowMaximized = String(maximized);
  max.setAttribute("aria-label", maximized ? "还原窗口" : "最大化");
  max.title = maximized ? "还原窗口" : "最大化";
  max.setAttribute("aria-pressed", String(maximized));
  max.innerHTML = maximized
    ? '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 6V4h11v11h-2"/><rect x="4" y="9" width="11" height="11" rx="1"/></svg>'
    : '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="1"/></svg>';
  syncWindowChromeGeometry();
  syncWindowDragRegion();
}
function syncWindowDragRegion() {
  const regions = document.querySelectorAll('.window-drag-region');
  const active = AppState.windowChrome?.enabled === true && !document.querySelector(".app")?.inert;
  const native = active && AppState.windowChrome.native_drag === true;
  // WebView2 handles caption movement directly. The fallback class enables
  // pywebview's mousemove bridge only on runtimes without native support.
  regions.forEach(region => {
    region.classList.toggle('window-drag-fallback', active && !native);
    for (const property of ['app-region', '-webkit-app-region']) {
      region.style.setProperty(property, native ? 'drag' : 'no-drag');
      region.querySelectorAll('button,a,input,select,textarea,[role=button],[contenteditable],.window-chrome')
        .forEach(node => node.style.setProperty(property, 'no-drag'));
    }
  });
}
function syncWindowChromeGeometry() {
  const chrome = document.getElementById("windowChrome");
  if (chrome && !chrome.hidden) document.body.style.setProperty("--window-controls-bottom", chrome.getBoundingClientRect().bottom + "px");
  else document.body.style.removeProperty("--window-controls-bottom");
}
function bindTopbar() {
  const run = async (button, action) => {
    if (!AppState.windowChrome?.enabled || button.disabled) return;
    button.disabled = true;
    try {
      const result = await action();
      if (result?.ok === false) toast(result.error || "窗口操作未完成", "error");
      else if (typeof result?.maximized === "boolean") renderWindowChrome({...AppState.windowChrome, maximized:result.maximized});
    } catch (_) { toast("窗口操作未完成", "error"); }
    finally { button.disabled = false; }
  };
  const minimize = document.getElementById("windowMinimize");
  const maximize = document.getElementById("windowMaximize");
  const hide = document.getElementById("windowHide");
  minimize.onclick = () => run(minimize, AppApi.windowMinimize);
  maximize.onclick = () => run(maximize, AppApi.windowToggleMaximize);
  hide.onclick = () => run(hide, AppApi.windowHide);
  document.querySelectorAll('.window-drag-region').forEach(dragRegion => {
    dragRegion.ondblclick = event => {
      if (!event.target.closest('button,a,input,select,textarea,[role=button],[contenteditable]')
          && AppState.windowChrome?.native_drag !== true && !document.querySelector('.app').inert) {
        event.stopPropagation(); run(maximize, AppApi.windowToggleMaximize);
      }
    };
  });
  document.querySelectorAll('.window-resize-handle').forEach(handle => {
    handle.addEventListener('pointerdown', event => {
      if (event.button !== 0 || !AppState.windowChrome?.enabled || AppState.windowChrome?.maximized === true) return;
      if (document.querySelector('.app')?.inert) return;
      const edge = handle.dataset.resizeEdge;
      if (!edge) return;
      event.preventDefault();
      event.stopPropagation();
      AppApi.windowStartResize(edge).catch(() => {});
    });
  });
  let chromeSyncTimer = null;
  window.addEventListener('resize', () => {
    if (!AppState.windowChrome?.enabled) return;
    clearTimeout(chromeSyncTimer);
    chromeSyncTimer = setTimeout(() => {
      AppApi.windowChrome().then(state => { if (state) renderWindowChrome(state); }).catch(() => {});
    }, 180);
  });
  new MutationObserver(syncWindowDragRegion).observe(document.querySelector(".app"), {attributes:true, attributeFilter:["inert"]});
  syncWindowDragRegion();
  new ResizeObserver(syncWindowChromeGeometry).observe(document.querySelector(".topbar"));
}

window.__onState = (payload) => {
  if (!payload) return;
  if (payload.account_access) AccountAccess.apply(payload.account_access);
  if (payload.agent_settings_revision) window.Settings?.observeRevision?.(payload.agent_settings_revision);
  if (payload.product_notifications) window.dispatchEvent(new CustomEvent('shengjian:product-notifications', {detail:payload.product_notifications}));
  for (const event of payload.notifications || []) {
    const isFail = event.failed === true || Boolean(event.title && String(event.title).includes("失败"));
    const targetView = event.target_view || "";
    const targetIds = Array.isArray(event.task_ids) && event.task_ids.length
      ? event.task_ids
      : event.task_id ? [event.task_id] : null;
    const targetTab = (event.kind === 'verify' && !isFail) ? 'verify' : event.target_tab || "";
    const symbol = ({distill:'tidy', verify:'verify', translation:'translate', deinterlace:'video'})[event.kind]
      || (event.task_kind === 'download' ? 'download' : 'document');
    const actionLabel = targetView === "library"
      ? ({distill:"查看精简稿", translation:"查看译文", verify:"查看核验"}[targetTab] || "查看文稿")
      : targetView === "workbench" ? "查看任务"
      : targetView === "videos" ? "查看视频" : "";
    const onAction = targetView ? () => {
      const target = {};
      if (targetView === 'videos' && targetIds) target.videoId = targetIds[0];
      else if (targetIds) target.taskIds = targetIds;
      if (targetTab) target.tab = targetTab;
      const opened = window.MaterialNavigation && typeof MaterialNavigation.go === "function"
        ? MaterialNavigation.go(targetView, target)
        : switchView(targetView, { target });
      if (opened !== false && document.activeElement?.closest('#toastStack')) {
        document.getElementById('content').focus({preventScroll:true});
      }
      return opened;
    } : null;
    const message = String(event.message || "");
    toast(targetView === "workbench" && isFail ? message.replace(/，请在任务页查看详情$/, "") : message, isFail ? "error" : "success", {
      title: event.title || "",
      symbol,
      targetKey: [targetView, targetTab, targetIds, event.kind],
      group: !isFail && event.kind === 'terminal' && targetIds?.length === 1 && !event.count
        && onAction && actionLabel && event.title && ['transcription','download'].includes(event.task_kind)
        ? event.task_kind : '',
      actionLabel,
      onAction,
    });
  }
  if (payload.launch_context) AppState.launchContext = payload.launch_context;
  if (payload.tasks) AppState.tasks = payload.tasks;
  if (typeof payload.video_revision === "number") AppState.videoRevision = payload.video_revision;
  if (payload.window_chrome) renderWindowChrome(payload.window_chrome);
  if (payload.summary) AppState.summary = payload.summary;
  if (payload.worker) AppState.worker = payload.worker;
  if (payload.resources) AppState.resources = payload.resources;
  if (AppState.currentView === "workbench") window.Workbench.render();
  else if (AppState.currentView === "videos") window.Videos.refreshLight();
  else if (AppState.currentView === "library") window.Library.refreshLight();
  else if (AppState.currentView === "setup") window.Setup?.syncState?.();
  else if (AppState.currentView === "subscription") window.Subscription?.syncState?.();
  else if (AppState.currentView === "settings") window.Settings?.syncRuntimeState?.();
};

/* pywebview 注入 api 可能在 DOMContentLoaded 之后才完成：先轮询等待，
   避免 init 在桥接未就绪时调用 undefined 方法导致 bootstrap 失败。 */
function waitForBridge(timeout) {
  return new Promise((resolve) => {
    if (window.__MOCK__) { resolve(false); return; }  // 浏览器 mock 调试不等待
    const limit = timeout || 8000;
    const t0 = Date.now();
    (function poll() {
      if (window.pywebview && window.pywebview.api && typeof window.pywebview.api.get_bootstrap === "function") {
        resolve(true);
        return;
      }
      if (Date.now() - t0 > limit) { resolve(false); return; }
      setTimeout(poll, 40);
    })();
  });
}

async function init() {
  buildNav();
  await waitForBridge();
  document.getElementById('authorCredit').onclick = async (event) => {
    if (!AppApi.inWebview) return;
    event.preventDefault();
    try {
      const result = await AppApi.openAuthorWebsite();
      if (!result?.ok) toast('暂时无法打开网站', 'error');
    } catch (_) { toast('暂时无法打开网站', 'error'); }
  };
  try {
    const boot = await AppApi.bootstrap();
    if (boot) {
      AppState.launchContext = boot.launch_context || {mode:"manual", sequence:0};
      AppState.releaseChannel = boot.release_channel === 'test' ? 'test' : 'formal';
      AppState.settings = boot.settings || {};
      AppState.tasks = boot.tasks || [];
      AppState.summary = boot.summary || AppState.summary;
      AppState.worker = boot.worker || AppState.worker;
      AppState.resources = boot.resources || AppState.resources;
      renderWindowChrome(boot.window_chrome);
    }
  } catch (e) {
    console.warn("bootstrap failed", e);
  }
  applyTheme();
  applyFontScale();
  applyMotion();
  document.getElementById("brandVer").textContent = "v" + window.APP_VERSION;
  document.querySelector('.brand').title = 'FoilPage ' + window.APP_VERSION;
  bindTopbar();
  let restoring = false;
  if (!AccountAccess.allowed() && AppState.settings?.account_login_token) {
    restoring = true;
    AppState.accountRestorePending = true; AppState.accountRestoreError = '';
    window.__appReady = true;
    switchView('setup');
    await AccountAccess.restore();
  }
  AccountAccess.sync();
  if (!AppState.windowChrome?.enabled) AppApi.windowChrome().then(renderWindowChrome).catch(() => {});
  // Authentication is separate from the setup milestone. A returning configured
  // user opens the task list; switching accounts never resets local content.
  if(!restoring || AppState.currentView === 'setup') switchView(initialView());
  window.__appReady = true;
  const pendingView = window.__pendingNativeView;
  delete window.__pendingNativeView;
  if (pendingView && typeof pendingView === 'object') window.openNativeTarget(pendingView);
  else if (pendingView !== 'guide' && PAGES.concat(BOTTOM_PAGES).some(page => page.key === pendingView)) switchView(pendingView);
}

function initialView() {
  if (AppState.launchContext.mode === 'background') return 'workbench';
  if (AppState.settings?.setup_completed !== true) {
    if (!AppState.tasks?.length && !AppState.settings?.account_login_token) return 'start';
    return 'setup';
  }
  return window.Library?.canResume?.() ? 'library' : 'workbench';
}

function openCommandSearch() {
  if (document.querySelector('.modal')) return;
  const actions = AppState.currentView === 'library' ? Library.commands() : [];
  const seen = new Set(actions.map(([name]) => name));
  const addAction = (name, run) => {
    if (seen.has(name)) return;
    seen.add(name);
    actions.push([name, run]);
  };
  const isLightTheme = () => ['paper', 'latte', 'nord-light'].includes(AppState.settings?.theme || document.body.dataset.theme);
  addAction('切换深色或白岩主题', () => {
    const next = isLightTheme() ? 'dark' : 'paper';
    if (window.Settings?.save) Settings.save({ theme: next }, false);
    else {
      if (AppState.settings) AppState.settings.theme = next;
      applyTheme();
      AppApi.saveSettings?.({ theme: next }).catch(() => {});
    }
  });
  addAction('前往链接下载', () => {
    switchView('links');
    requestAnimationFrame(() => document.getElementById('linkUrl')?.focus());
  });
  addAction('导入本地媒体', () => switchView('import'));
  addAction('打开设置', () => switchView('settings'));
  for (const page of [...PAGES, ...BOTTOM_PAGES]) {
    if (page.key !== AppState.currentView) addAction(page.label, () => switchView(page.key));
  }
  addAction('键盘快捷键', window.showShortcutsModal);
  const mask = openModal(I18n.t('查找操作'),
    '<input id="commandQuery" type="search" class="ctrl" role="combobox" aria-autocomplete="list" aria-controls="commandResults" aria-expanded="true" autocomplete="off" autofocus>' +
    '<div id="commandResults" role="listbox"></div><div id="commandEmpty" hidden></div>');
  const input = mask.querySelector('#commandQuery');
  const list = mask.querySelector('#commandResults');
  input.placeholder = I18n.t('搜索操作或跳转页面');
  input.setAttribute('aria-label', input.placeholder);
  const empty = mask.querySelector('#commandEmpty');
  empty.textContent = I18n.t('没有匹配的操作');
  let index = 0;
  const highlight = i => {
    const count = list.children.length;
    if (!count) { input.removeAttribute('aria-activedescendant'); return; }
    list.children[index]?.setAttribute('aria-selected', 'false');
    index = (i + count) % count;
    const item = list.children[index];
    item.setAttribute('aria-selected','true');
    input.setAttribute('aria-activedescendant',item.id);
    item.scrollIntoView({block:'nearest'});
  };
  input.oninput = () => {
    list.replaceChildren();
    const query = input.value.trim().toLowerCase();
    for (const [name, run] of actions) {
      const label = I18n.t(name);
      if (!(label + ' ' + name).toLowerCase().includes(query)) continue;
      const button = document.createElement('button');
      button.type = 'button'; button.tabIndex = -1;
      button.id = 'command-' + list.children.length;
      button.setAttribute('role','option');
      button.textContent = label;
      button.onclick = () => { closeModal(); run(); };
      list.append(button);
    }
    empty.hidden = !!list.children.length;
    highlight(0);
  };
  input.onkeydown = event => {
    if (event.isComposing || window.isImeEnter?.(event)) return;
    if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
      event.preventDefault();
      highlight(index + (event.key === 'ArrowDown' ? 1 : -1));
    } else if (event.key === 'Enter') {
      event.preventDefault();
      list.children[index]?.click();
    }
  };
  input.oninput();
}

window.showShortcutsModal = function showShortcutsModal() {
  if (document.getElementById('modalRoot')?.firstElementChild) return;
  const rows = [
    ['Ctrl + K', '跳转到文本库并聚焦筛选'],
    ['Ctrl + P', '查找操作'],
    ['双击正文留白', '专注阅读'],
    ['Ctrl + F', '在任务页搜索任务'],
    ['Alt + 1 / 2 / 3', '快速切换 任务 / 视频 / 文本库'],
    ['Alt + 4 / 5', '快速切换 浏览器连接 / 链接下载'],
    ['Shift + F10', '打开当前卡片或文稿的右键菜单'],
    ['Esc', '关闭弹窗、播放器或右键菜单'],
    ['?', '打开或查看快捷键速查表'],
  ];
  const body = '<div class="shortcut-list">' + rows.map(([k, d]) =>
    `<div class="shortcut-row"><kbd>${k}</kbd><span>${d}</span></div>`
  ).join('') + '</div>';
  const mask = openModal('键盘快捷键', body, '<button class="btn primary" id="shortcutsCloseBtn" type="button">知道了</button>');
  mask.querySelector('#shortcutsCloseBtn').onclick = closeModal;
};

document.addEventListener('keydown', (event) => {
  if (event.defaultPrevented || !window.__appReady) return;
  const target = event.target;
  const inEditable = target && (
    ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName)
    || target.isContentEditable
  );
  const modalOpen = Boolean(document.getElementById('modalRoot')?.firstElementChild || document.querySelector('[aria-modal="true"]'));
  if (!modalOpen && !event.isComposing && (event.ctrlKey || event.metaKey) && !event.altKey &&
      !event.shiftKey && event.key.toLowerCase() === 'p') {
    event.preventDefault();
    if (!event.repeat) openCommandSearch();
    return;
  }
  if (AppState.currentView === 'workbench' && !modalOpen && (event.ctrlKey || event.metaKey) &&
      !event.altKey && !event.shiftKey && event.key.toLowerCase() === 'f') {
    event.preventDefault();
    const field = document.getElementById('taskQuery');
    field?.focus(); field?.select();
    return;
  }
  if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === 'k') {
    if (modalOpen) return;
    event.preventDefault();
    switchView('library');
    requestAnimationFrame(() => {
      if (AppState.currentView === 'library' && document.getElementById('libSearch')) Library.revealSearch();
    });
    return;
  }
  if (event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey && !modalOpen && !inEditable) {
    const map = { '1': 'workbench', '2': 'videos', '3': 'library', '4': 'browser', '5': 'links' };
    if (map[event.key]) {
      event.preventDefault();
      switchView(map[event.key]);
      return;
    }
  }
  if (event.key === '?' && !event.ctrlKey && !event.metaKey && !event.altKey && !inEditable && !modalOpen) {
    event.preventDefault();
    window.showShortcutsModal();
  }
});

document.addEventListener("DOMContentLoaded", init);

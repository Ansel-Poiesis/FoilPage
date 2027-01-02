// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
/* FoilPage 设置页：界面 / 识别 / 整理与转译 / 模型 / 数据 / 启动 / 关于 */
'use strict';

window.Settings = (() => {
  const SettingsModel = window.SettingsModel;
  const {PROVIDER_PRESETS, CUSTOM_PROFILE_TEMPLATE, ACCENTS} = SettingsModel;
  const SECTIONS = [
    { key: "ui", label: "界面", icon: "monitor" },
    { key: "recognition", label: "识别", icon: "wave" },
    { key: "agent", label: "文本整理", icon: "spark" },
    { key: "control", label: "Agent 控制", icon: "sliders" },
    { key: "model", label: "模型", icon: "box" },
    { key: "data", label: "数据", icon: "database" },
    { key: "startup", label: "启动", icon: "power" },
    { key: "about", label: "关于", icon: "info" },
  ];
  const SECTION_ICONS = {
    sliders: `<svg viewBox="0 0 24 24"><path d="M4 7h6m4 0h6M4 17h10m4 0h2"/><circle cx="12" cy="7" r="2"/><circle cx="16" cy="17" r="2"/></svg>`,
    monitor: `<svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8m-4-4v4"/></svg>`,
    wave: `<svg viewBox="0 0 24 24"><path d="M4 12h2l2-6 4 12 3-8 2 4h3"/></svg>`,
    spark: `<svg viewBox="0 0 24 24"><path d="m12 3 1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8Z"/><path d="m19 16 .7 2.3L22 19l-2.3.7L19 22l-.7-2.3L16 19l2.3-.7Z"/></svg>`,
    box: `<svg viewBox="0 0 24 24"><path d="m12 3 8 4.5v9L12 21l-8-4.5v-9Z"/><path d="m4 7.5 8 4.5 8-4.5M12 12v9"/></svg>`,
    database: `<svg viewBox="0 0 24 24"><ellipse cx="12" cy="5" rx="7" ry="3"/><path d="M5 5v7c0 1.7 3.1 3 7 3s7-1.3 7-3V5M5 12v7c0 1.7 3.1 3 7 3s7-1.3 7-3v-7"/></svg>`,
    power: `<svg viewBox="0 0 24 24"><path d="M12 2v10M6.3 5.3a8 8 0 1 0 11.4 0"/></svg>`,
    credit: `<svg viewBox="0 0 24 24"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 10h18M7 15h3"/></svg>`,
    info: `<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-8h.01"/></svg>`,
  };
  let section = "ui";
  const modelBusy = new Set();
  let modelTimer = null;
  let modelVisibilityHandler = null;
  let startupPollCleanup = null;
  let saveQueue = Promise.resolve(), saveRevision = 0, rebuilding = false;
  const fieldRevisions = new Map(), pendingControls = new Set(), editingDrafts = new Map();
  const sectionLayout = new Map();
  const customProfileEdits = new Map();
  const customProfileEnabledRevisions = new Map();
  let externalSettingsTicket = null, externalSettingsSequence = 0;
  let productNotificationSnapshot = null, productNotificationRevision = 0;
  let refreshNotificationInbox = null;
  const notificationContext=()=>JSON.stringify([s().account_login_token||'',s().subscription_server_url||'',s().subscription_license_public_key||'',AppState.releaseChannel||'formal']);
  window.addEventListener('shengjian:product-notifications',event=>{
    productNotificationRevision++;
    productNotificationSnapshot={context:notificationContext(),value:event.detail};
    refreshNotificationInbox?.();
  });
  const inSection = key => AppState.currentView === "settings" && section === key;
  const controlKeys = new WeakMap();
  function controlKey(node) {
    // The render pass indexes each control before its accessible name is translated.
    if (!controlKeys.has(node)) {
      const name = node.id || node.getAttribute("aria-label") || node.closest(".set-row")?.querySelector(".set-label")?.textContent || node.type || "control";
      controlKeys.set(node, `${node.tagName}:${node.type || ""}:${name}:${node.closest("[data-profile-id]")?.dataset.profileId || ""}`);
    }
    return controlKeys.get(node);
  }
  function runControl(node, action, redraw = false) {
    if (rebuilding || !node.isConnected || node.disabled) return;
    const owner = section, key = controlKey(node), pendingKey = owner + ":" + key, value = node.value;
    if (pendingControls.has(pendingKey)) return;
    let result;
    try { result = action(); } catch (_) { result = undefined; }
    if (!result?.then) { if (result === false) node.setAttribute("aria-invalid", "true"); return result; }
    pendingControls.add(pendingKey); node.setAttribute("aria-busy", "true");
    const editable = node.matches('input:not([type="range"]),textarea');
    const restoreFocus = !editable && !redraw && document.activeElement === node;
    if (!editable) node.disabled = true;
    return result.then(saved => {
      if (!saved) { node.setAttribute("aria-invalid", "true"); if (node.tagName === "SELECT") {node.value = node.dataset.initialValue; editingDrafts.get(owner)?.delete(key);} return; }
      node.removeAttribute("aria-invalid");
      if (node.value === value) node.dataset.initialValue = value;
      const draft = editingDrafts.get(owner)?.get(key);
      if (draft?.value === value) editingDrafts.get(owner).delete(key);
      return saved;
    }).catch(() => { node.setAttribute("aria-invalid", "true"); })
      .then(saved => {
        pendingControls.delete(pendingKey); node.removeAttribute("aria-busy"); if (!editable) node.disabled = false;
        if (node.isConnected) node.syncConfirmedDisplay?.();
        if (restoreFocus && inSection(owner) && node.isConnected && document.activeElement === document.body) node.focus({preventScroll:true});
        if (inSection(owner)) document.getElementById("settingsPane")?.querySelectorAll('[aria-busy="true"],[data-pending-control],[data-model-select]').forEach(control => {
          if (controlKey(control) === key) {
            if (control.hasAttribute("data-pending-control")) {control.disabled = control.dataset.pendingControl === "true"; delete control.dataset.pendingControl;}
            control.removeAttribute("aria-busy");
            if (control.hasAttribute("data-model-select")) control.disabled = control.dataset.modelAvailable !== "true";
            if (control.readPersistedValue) {
              const confirmed = control.readPersistedValue();
              if (control.getAttribute("role") === "switch" && typeof confirmed === "boolean") {
                control.setAttribute("aria-checked", String(confirmed)); control.classList.toggle("on", confirmed);
              } else if (control.tagName === "SELECT" && confirmed != null) {
                control.value = String(confirmed); control.dataset.initialValue = control.value;
              }
            }
            control.syncConfirmedDisplay?.();
          }
        });
        if (!saved && inSection(owner)) document.getElementById("settingsPane")?.querySelectorAll('select').forEach(control => {if (controlKey(control) === key) {control.value = control.dataset.initialValue; control.setAttribute("aria-invalid", "true");}});
        if (saved && redraw && inSection(owner) && node.isConnected) {
          const previousSwitch = node.matches('[role="switch"]') ? {
            checked: node.getAttribute("aria-checked"),
            thumb: getComputedStyle(node, "::after").transform,
          } : null;
          render({key, section:owner, previousSwitch});
        }
        return saved;
      });
  }

  /* 字号：滑动调整（0.9-1.3 连续档），原字档按钮已退役 */
  const MODELS = [
    { value: "tiny", label: "tiny（约 75 MB，快速验证）" },
    { value: "base", label: "base（约 145 MB，日常轻量）" },
    { value: "small", label: "small（约 488 MB，质量速度平衡）" },
    { value: "medium", label: "medium（约 1.5 GB，更高中文质量）" },
    { value: "large-v3-turbo", label: "large-v3-turbo（约 1.6 GB，高速高准确）" },
    { value: "large-v3", label: "large-v3（约 3 GB，最高质量）" },
  ];

  function s() { return AppState.settings || {}; }

  function save(changes, feedback) {
    const revision = ++saveRevision, patch = {...changes}, origin = AppState.currentView, owner = section;
    SettingsModel.revisionKeys(patch).forEach(key => fieldRevisions.set(key, revision));
    const visible = () => AppState.currentView === origin && (origin !== "settings" || section === owner);
    const request = saveQueue.then(async () => {
      try {
        const context = () => JSON.stringify([s().account_login_token || "", String(s().subscription_server_url || "").trim().replace(/\/+$/, ""), String(s().subscription_license_public_key || "").trim()]);
        const accountContext = context(), access = s().account_access;
        const previousServer = s().subscription_server_url, previousKey = s().subscription_license_public_key;
        const settings = await AppApi.saveSettings(patch);
        if (!settings || settings.ok === false || Object.keys(patch).some(key => !Object.hasOwn(settings, key))) throw new Error(settings?.error || "未收到保存确认，请重试");
        const keyCleared = settings.agent_key_cleared === true;
        if (keyCleared && settings.agent_api_key !== "") throw new Error("未收到密钥清空确认，请重试");
        const confirmed = SettingsModel.confirmedSettings(patch, settings, fieldRevisions, revision, keyCleared);
        const sameAccount = context() === accountContext && s().account_access === access;
        AppState.settings = {...AppState.settings, ...confirmed};
        if(typeof settings.agent_settings_revision==='string' && /^[a-f0-9]{64}$/.test(settings.agent_settings_revision))AppState.settings.agent_settings_revision=settings.agent_settings_revision;
        const changedServer = Object.hasOwn(confirmed, "subscription_server_url") && String(previousServer || "").trim().replace(/\/+$/, "") !== String(confirmed.subscription_server_url || "").trim().replace(/\/+$/, "");
        const changedKey = Object.hasOwn(confirmed, "subscription_license_public_key") && String(previousKey || "").trim() !== String(confirmed.subscription_license_public_key || "").trim();
        if (changedServer || changedKey) window.AccountAccess?.lock();
        else if (sameAccount && settings.account_access && typeof settings.account_access === "object") window.AccountAccess?.apply(settings.account_access);
        window.AccountAccess?.sync();
        if (confirmed.agent_custom_profiles) customProfileEdits.clear();
        if (["theme", "accent", "background_style", "ui_language"].some(key => Object.hasOwn(confirmed, key))) applyTheme();
        if (Object.hasOwn(confirmed, "font_scale")) applyFontScale();
        if (Object.hasOwn(confirmed, "animations")) applyMotion();
        if (feedback !== false && visible()) {
          if (keyCleared) toast("旧 API Key 已清空，请重新填写", "error");
          else toast("设置已保存");
        }
        return keyCleared ? {...AppState.settings, agent_key_cleared: true} : AppState.settings;
      } catch (e) {
        if (visible()) toast("保存失败：" + (e?.message || "请重试"), "error");
        applyTheme(); if (typeof applyFontScale === "function") applyFontScale();
        return undefined;
      }
    });
    saveQueue = request.then(() => {});
    return request;
  }

  function toggleEl(on, onClick, persistedValue, redraw = true) {
    const el = document.createElement("button");
    el.type = "button";
    el.className = "toggle" + (on ? " on" : "");
    el.setAttribute("role", "switch");
    el.setAttribute("aria-checked", on ? "true" : "false");
    if (persistedValue) el.readPersistedValue = typeof persistedValue === "function" ? persistedValue : () => s()[persistedValue];
    el.tabIndex = 0;
    if (!redraw) {
      el.syncConfirmedDisplay = () => {
        const confirmed = el.readPersistedValue?.();
        if (typeof confirmed !== "boolean") return;
        el.setAttribute("aria-checked", String(confirmed));
        el.classList.toggle("on", confirmed);
      };
    }
    el.onclick = () => runControl(el, onClick, redraw);
    return el;
  }

  function keepCurrent(node) {
    // 用户在确认弹窗里点了取消：把控件显示恢复成已保存的值，并如实返回"未修改"，
    // 不能被 runControl 当成保存失败而标红。
    const confirmed = node.readPersistedValue?.();
    if (node.getAttribute("role") === "switch" && typeof confirmed === "boolean") {
      node.setAttribute("aria-checked", String(confirmed)); node.classList.toggle("on", confirmed);
    } else if (node.tagName === "SELECT") {
      node.value = String(confirmed ?? node.dataset.initialValue ?? ""); node.dataset.initialValue = node.value;
    }
    return s();
  }

  /* 标题优化的计费规则确认（2026-11-25 先生）：必须勾选"我已知晓"才能继续。 */
  const billingText = (zh,en) => window.I18n?.language==='en' ? en : zh;
  const packTitleHint = () => billingText('积分包已含随稿首次拟题，单独拟题最多扣 1 分。','Your pack includes the first title with each draft. Standalone titles cost up to 1 credit.');
  async function confirmTitleBilling(switching) {
    const capability=await AppApi.subscriptionStatus();
    if(AppState.currentView!=='settings' || section!=='agent')return false;
    const mask = openModal(
      "标题优化的计费规则",
      capability?.billing_version===2 ?
      '<div class="dlg-text dlg-billing"><p>'+packTitleHint()+'</p>'
        + '<p>'+billingText('旧套餐余额足够时按原规则优先扣费，内测免扣期间保留积分。','Eligible legacy credits are used first at their original rates. During the beta waiver, your balance is preserved.')+'</p></div>'
        + '<label class="dlg-check"><input type="checkbox" id="titleBillingAck"><span>'+billingText('我已了解拟题的计费规则','I understand title charges')+'</span></label>' :
      '<div class="dlg-text dlg-billing">'
        + (switching ? '<p>切换到 FoilPage 托管后，已开启的标题优化会按积分计费。</p>' : '')
        + '<p>标题优化会为每条转写额外发起一次独立请求，并另计积分：每条固定 <strong>1 次基数</strong>，不随转写字数增加；选择了倍率档位的托管模型时按倍率计算。</p>'
        + '<p>例：默认档下一条 6000 字的转写，正文 3 积分，标题优化另加 1 积分。</p>'
        + '</div>'
        + '<label class="dlg-check"><input type="checkbox" id="titleBillingAck"><span>我已知晓：标题优化每条转写另计 1 次基数积分</span></label>',
      '<button class="btn ghost" id="dlgCancel">取消</button><button class="btn" id="titleBillingOk" disabled>确认并开启</button>'
    );
    const ack = mask.querySelector("#titleBillingAck"), ok = mask.querySelector("#titleBillingOk");
    ok.textContent = switching ? "确认并切换" : "确认并开启";
    ack.onchange = () => { ok.disabled = !ack.checked; };
    return new Promise(resolve => {
      let settled = false;
      const finish = accepted => { if (settled) return; settled = true; resolve(accepted); };
      mask._onClose = () => finish(false);
      const cancel = () => { mask._onClose = null; finish(false); closeModal(); };
      mask.querySelector("#dlgCancel").onclick = cancel;
      mask.querySelector(".modal-x").onclick = cancel;
      ok.onclick = () => { if (!ack.checked) return; mask._onClose = null; finish(true); closeModal(); };
    });
  }

  function externalSettingsNotice() {
    const pane=document.getElementById('settingsPane');if(!pane || AppState.currentView!=='settings' || pane.querySelector('#externalSettingsNotice'))return;
    const notice=document.createElement('div');notice.className='settings-external-notice';notice.id='externalSettingsNotice';notice.setAttribute('role','status');
    const text=document.createElement('span');text.textContent='设置已更新，当前输入已保留。';
    const refresh=document.createElement('button');refresh.type='button';refresh.className='btn ghost small';refresh.textContent='更新显示';
    refresh.onclick=()=>render();notice.append(text,refresh);pane.prepend(notice);
  }
  async function observeRevision(revision) {
    if(typeof revision!=='string' || !/^[a-f0-9]{64}$/.test(revision) || revision===s().agent_settings_revision || externalSettingsTicket?.revision===revision)return;
    const context=()=>JSON.stringify([s().account_login_token||'',s().account_user_id||'',s().subscription_server_url||'',s().subscription_license_public_key||'']);
    const account=context(),fields=new Map(fieldRevisions),ticket={revision,sequence:++externalSettingsSequence};externalSettingsTicket=ticket;
    try{
      const incoming=await AppApi.settings();
      if(externalSettingsTicket!==ticket || context()!==account || !incoming || incoming.ok===false || incoming.agent_settings_revision!==revision)return;
      const confirmed=SettingsModel.externalSettingsPatch(incoming,fieldRevisions,fields);
      const changedServer=Object.hasOwn(confirmed,'subscription_server_url') && confirmed.subscription_server_url!==s().subscription_server_url;
      const changedKey=Object.hasOwn(confirmed,'subscription_license_public_key') && confirmed.subscription_license_public_key!==s().subscription_license_public_key;
      AppState.settings={...s(),...confirmed,agent_settings_revision:revision};
      if(changedServer || changedKey){for(const key of ['account_login_token','account_user_id','account_display_name','account_avatar','license_token','license_expires_at'])if(Object.hasOwn(incoming,key))AppState.settings[key]=incoming[key];window.AccountAccess?.lock();}
      applyTheme();if(typeof applyFontScale==='function')applyFontScale();if(typeof applyMotion==='function')applyMotion();
      if(AppState.currentView==='settings'){
        const pane=document.getElementById('settingsPane'),focused=document.activeElement;
        const editing=focused?.closest?.('#settingsPane') && focused.matches('input,textarea,select');
        const drafts=pane && [...pane.querySelectorAll('input,textarea,select')].some(control=>control.dataset.initialValue!==undefined && control.value!==control.dataset.initialValue);
        if(editing || drafts || pendingControls.size || customProfileEdits.size || document.querySelector('.modal,[aria-modal="true"]'))externalSettingsNotice();
        else render();
      }else if(AppState.currentView==='setup'){window.Setup?.refreshAccount?.();window.Setup?.syncState?.();}
    }catch(_){ /* The next changed-revision push can retry without touching drafts. */ }
    finally{if(externalSettingsTicket===ticket)externalSettingsTicket=null;}
  }

  function selectEl(value, options, onChange, persistedValue) {
    const el = document.createElement("select");
    el.className = "ctrl";
    options.forEach((opt) => {
      const op = document.createElement("option");
      op.value = opt.value;
      op.textContent = opt.label;
      el.appendChild(op);
    });
    el.value = value;
    el.dataset.initialValue = value;
    if (persistedValue) el.readPersistedValue = typeof persistedValue === "function" ? persistedValue : () => s()[persistedValue];
    el.onchange = () => runControl(el, () => onChange(el.value));
    return el;
  }

  function inputEl(value, onChange, opts) {
    const el = document.createElement("input");
    el.className = "ctrl";
    el.type = (opts && opts.password) ? "password" : (opts && opts.number ? "number" : "text");
    el.value = value;
    el.dataset.initialValue = value;
    if (opts && opts.placeholder) el.placeholder = opts.placeholder;
    el.spellcheck = false;
    el.onchange = () => {
      if (rebuilding || !el.isConnected) return;
      if (!el.closest("#settingsPane")) return onChange(el.value);
      if (el.value === el.dataset.initialValue && !el.hasAttribute("aria-invalid")) return;
      return runControl(el, () => onChange(el.value));
    };
    el.onkeydown = event => { if (window.isImeEnter?.(event)) return; if (event.key === "Enter" && el.closest("#settingsPane")) {event.preventDefault(); el.onchange();} };
    return el;
  }

  function row(label, hint, ctrl) {
    const r = document.createElement("div");
    r.className = "set-row";
    const left = document.createElement("div");
    left.className = "set-left";
    const lab = document.createElement("div");
    lab.className = "set-label";
    lab.textContent = label;
    left.appendChild(lab);
    if (hint) {
      const h = document.createElement("div");
      h.className = "set-hint";
      h.textContent = hint;
      left.appendChild(h);
    }
    const c = document.createElement("div");
    c.className = "set-ctrl";
    if (ctrl.matches('input, select, textarea, [role="switch"]') && !ctrl.hasAttribute('aria-label')) ctrl.setAttribute('aria-label', label);
    c.appendChild(ctrl);
    r.appendChild(left);
    r.appendChild(c);
    return r;
  }

  function valueEl(text) {
    const el = document.createElement("span");
    el.className = "set-value";
    el.textContent = text;
    return el;
  }

  function group(title) {
    const g = document.createElement("div");
    g.className = "set-group";
    const h = document.createElement("h3");
    h.textContent = title;
    g.appendChild(h);
    return g;
  }

  function dirCtrl(pathValue, pickKey, openValue) {
    const wrap = document.createElement("div");
    wrap.style.cssText = "display:flex;align-items:center;gap:10px;flex:1;min-width:0;justify-content:flex-end;";
    const box = document.createElement("div");
    box.className = "path-box";
    const txt = document.createElement("span");
    txt.className = "path-text" + (pathValue ? "" : " is-empty");
    txt.textContent = pathValue || "未设置";
    txt.title = pathValue || "";
    box.appendChild(txt);
    wrap.appendChild(box);
    if (pickKey) {
      const b = document.createElement("button");
      b.className = "btn ghost small";
      b.textContent = "选择";
      b.onclick = () => runControl(b, async () => {
        const owner = section;
        try {
          const res = await AppApi.pickSettingDir(pickKey);
          if (res?.cancelled) return;
          if (!res?.ok || typeof res.settings?.[pickKey] !== "string" || !res.settings[pickKey]) throw new Error(res?.error || "目录保存失败");
          AppState.settings = {...AppState.settings, [pickKey]:res.settings[pickKey]};
          window.AccountAccess?.sync();
          if (inSection(owner) && wrap.isConnected) toast("目录已更新");
          return AppState.settings;
        } catch (error) {if (inSection(owner) && wrap.isConnected) toast(error.message || "目录保存失败", "error");}
      }, true);
      wrap.appendChild(b);
    }
    if (openValue) {
      const b = document.createElement("button");
      b.className = "btn ghost small";
      b.textContent = "打开";
      b.onclick = () => runControl(b, async () => {
        const owner = section;
        try {const res = await AppApi.openDir(openValue); if (!res?.ok) throw new Error(res?.error || "无法打开"); return res;}
        catch (error) {if (inSection(owner) && wrap.isConnected) toast(error.message || "无法打开", "error");}
      });
      wrap.appendChild(b);
    }
    return wrap;
  }

  /* 当前主题值：未知/遗留值收束到深色 */
  function themeValue() {
    const known = new Set([
      "dark", "paper", "dracula", "tokyo-night", "nord", "mocha",
      "gruvbox", "rose-pine", "latte", "nord-light",
    ]);
    const t = s().theme || "dark";
    return known.has(t) ? t : "dark";
  }

  /* 字号滑动调整：0.9-1.3 连续档，实时显示像素值 */
  function fontScaleCtrl() {
    const wrap = document.createElement("div");
    wrap.className = "fs-slider-row";
    const slider = document.createElement("input");
    slider.type = "range";
    slider.className = "fs-slider";
    slider.setAttribute("aria-label", "界面字号");
    slider.min = "0.9";
    slider.max = "1.3";
    slider.step = "0.05";
    slider.value = String(parseFloat(s().font_scale) || 1.15);
    const value = document.createElement("span");
    value.className = "fs-value";
    const showValue = () => {
      value.textContent = Math.round(window.BASE_FONT_SIZE * parseFloat(slider.value)) + "px";
      slider.setAttribute("aria-valuetext", value.textContent);
    };
    showValue();
    slider.oninput = () => {
      showValue();
      const scale = parseFloat(slider.value);
      document.body.style.fontSize = (window.BASE_FONT_SIZE * scale).toFixed(2) + "px";
    };
    slider.syncConfirmedDisplay = () => {
      slider.value = String(parseFloat(s().font_scale) || 1.15);
      slider.dataset.initialValue = slider.value;
      showValue();
    };
    slider.onchange = async () => {
      const focused = document.activeElement === slider;
      await runControl(slider, () => save({font_scale: Number(slider.value)}));
      if (focused && inSection("ui") && slider.isConnected && document.activeElement === document.body) {
        slider.focus({preventScroll: true});
      }
    };
    wrap.append(slider, value);
    return wrap;
  }

  /* ---------------- 界面 ---------------- */
  function buildUi() {
    const pane = document.createElement("div");
    const g = group("外观");
    g.appendChild(row("界面语言", "与转写识别语言独立", selectEl(s().ui_language || "zh-CN", [
      {value:"zh-CN",label:"简体中文"}, {value:"en",label:"English"},
    ], value => save({ui_language:value}), "ui_language")));
    const savedTheme = themeValue();
    const theme = selectEl(
      savedTheme,
      [
        { value: "dark", label: "深色" },
        { value: "paper", label: "白岩" },
        { value: "dracula", label: "暗夜德古拉 Dracula" },
        { value: "tokyo-night", label: "东京夜 Tokyo Night" },
        { value: "nord", label: "诺德极夜 Nord" },
        { value: "mocha", label: "奶咖摩卡 Catppuccin Mocha" },
        { value: "gruvbox", label: "黄土复古 Gruvbox" },
        { value: "rose-pine", label: "玫瑰松林 Rosé Pine" },
        { value: "latte", label: "拿铁 Catppuccin Latte" },
        { value: "nord-light", label: "诺德雪 Nord Light" },
      ],
      (v) => save({ theme: v }), "theme"
    );
    g.appendChild(row("主题", "", theme));
    g.appendChild(row("背景", "", selectEl(s().background_style || "glow", [
      {value:"plain",label:"素面"},{value:"glow",label:"柔光"},{value:"texture",label:"细纹"},
    ], value=>save({background_style:value}), "background_style")));

    const accentWrap = document.createElement("div");
    accentWrap.className = "accent-row";
    ACCENTS.forEach((a) => {
      const sw = document.createElement("button");
      sw.type = "button";
      sw.setAttribute("aria-label", a.label);
      sw.setAttribute("aria-pressed", s().accent === a.key ? "true" : "false");
      sw.className = "accent-swatch" + (s().accent === a.key ? " active" : "");
      sw.style.background = a.color;
      sw.title = a.label;
      sw.onclick = () => runControl(sw, () => save({ accent: a.key }), true);
      accentWrap.appendChild(sw);
    });
    g.appendChild(row("界面强调色", "", accentWrap));

    const typeRow = row("界面字号", "", fontScaleCtrl());
    const specimen = document.createElement("figure");
    specimen.className = "settings-type-specimen";
    specimen.setAttribute("aria-label", "字号预览");
    specimen.innerHTML = `<figcaption><span>声音笔记</span><span class="sample-time">00:18</span></figcaption><p>雨停了，檐下还有水声。</p>`;
    typeRow.classList.add("settings-type-row");
    typeRow.appendChild(specimen);
    g.appendChild(typeRow);

    const animToggle = toggleEl(!!s().animations, () => save({ animations: !s().animations }), "animations");
    g.appendChild(row("界面动效", "", animToggle));

    pane.appendChild(g);
    const tasks = group("任务");
    const confirmToggle = toggleEl(!!s().confirm_delete, () => save({ confirm_delete: !s().confirm_delete }), "confirm_delete");
    tasks.appendChild(row("删除前确认", "", confirmToggle));

    const sortOrder = selectEl(
      s().task_sort_order || "newest",
      [
        { value: "newest", label: "最新在前" },
        { value: "oldest", label: "最早在前" },
      ],
      (v) => save({ task_sort_order: v }), "task_sort_order"
    );
    tasks.appendChild(row("任务排序", "", sortOrder));
    pane.appendChild(tasks);
    return pane;
  }

  /* ---------------- 识别 ---------------- */
  function buildRecognition() {
    const pane = document.createElement("div");
    const g = group("识别");
    const device = selectEl(
      s().device || "cuda",
      [{ value: "cuda", label: "GPU（CUDA）" }, { value: "cpu", label: "CPU" }],
      (v) => save({ device: v }), "device"
    );
    g.appendChild(row("运行设备",
      "建议：NVIDIA 独显且显存充足（≥ 4 GB）选 GPU；无独显或显存不足时选 CPU。",
      device));
    const language = selectEl(
      s().language || "zh",
      [{ value: "zh", label: "中文" }, { value: "en", label: "英文" }, { value: "auto", label: "自动检测" }],
      (v) => save({ language: v }), "language"
    );
    g.appendChild(row("识别语言", "", language));
    const english = I18n.language === "en";
    // Keep the full saved list. The recognizer applies its own term and character limits.
    const terms = inputEl((s().asr_hotwords || "").replace(/[\r\n]+/g, " "),
      value => save({ asr_hotwords: value.trim() ? value : "" }),
      { placeholder: english ? "e.g. FoilPage, Whisper" : "例如 FoilPage，智谱清言" });
    terms.id = "asrHotwords";
    const termsRow = row(english ? "Priority terms" : "优先识别词",
      english
        ? "Add names or terms you expect to hear. Hints for future transcriptions only. No automatic replacements. Use spaces or commas. The first 12 terms take priority, up to 160 characters in total."
        : "填入录音里会出现的人名或术语。仅提示今后的转写，不强制纠错。用空格或逗号分隔，优先取前 12 项，共不超过 160 个字符。",
      terms);
    termsRow.querySelector(".set-hint").id = "asrHotwordsHint";
    terms.setAttribute("aria-describedby", "asrHotwordsHint");
    g.appendChild(termsRow);
    const attempts = inputEl(String(s().max_attempts || 3), (v) => {
      const n = Number(v);
      if (!Number.isInteger(n) || n < 1 || n > 20) { toast("尝试次数需为 1-20", "error"); return false; }
      return save({ max_attempts: n });
    }, { number: true });
    attempts.min = 1; attempts.max = 20;
    g.appendChild(row("最大尝试次数", "", attempts));
    const autoTranscribe = toggleEl(!!s().transcribe_after_download, () => save({ transcribe_after_download: !s().transcribe_after_download }), "transcribe_after_download", false);
    g.appendChild(row("下载后自动转写", "默认只下载不转写；纯视觉无文本的视频建议保持关闭，需要时可对单个任务手动转写", autoTranscribe));
    const delVideo = toggleEl(!!s().delete_video_after_transcribe, () => save({ delete_video_after_transcribe: !s().delete_video_after_transcribe }), "delete_video_after_transcribe", false);
    g.appendChild(row("转写完成后删除视频", "转写成功后自动删除 FoilPage 下载的视频文件；手动导入的本地媒体不受影响。删除后无法再对原视频重新转写", delVideo));
    const delProc = toggleEl(!!s().delete_process_files_after_transcribe, () => save({ delete_process_files_after_transcribe: !s().delete_process_files_after_transcribe }), "delete_process_files_after_transcribe", false);
    g.appendChild(row("转写完成后清理中间音频", "保留原始转写、整理稿和时间轴，只移除处理过程中提取的临时音频", delProc));
    const wordTs = toggleEl(s().asr_word_timestamps_enabled !== false, () => save({ asr_word_timestamps_enabled: s().asr_word_timestamps_enabled === false }), "asr_word_timestamps_enabled", false);
    g.appendChild(row("词级时间戳精细切分", "按词级停顿把长字幕段拆成 2–6 秒短句，提升视觉抽帧、SRT 字幕与说话人切分精度", wordTs));
    const subAnchor = toggleEl(s().subtitle_anchor_enabled !== false, () => save({ subtitle_anchor_enabled: s().subtitle_anchor_enabled === false }), "subtitle_anchor_enabled", false);
    g.appendChild(row("启用软字幕锚点", "自动提取同目录或视频内嵌软字幕作为专有名词拼写锚点，无字幕时自动跳过", subAnchor));
    const diarization = toggleEl(s().speaker_diarization_enabled !== false, () => save({ speaker_diarization_enabled: s().speaker_diarization_enabled === false }), "speaker_diarization_enabled", false);
    g.appendChild(row("启用离线说话人区分", "纯本地声学聚类标注多人对话轮次（说话人 A/B），单人口播自动跳过", diarization));
    const glossaryToggle = toggleEl(s().asr_glossary_enabled !== false, () => save({ asr_glossary_enabled: s().asr_glossary_enabled === false }), "asr_glossary_enabled", false);
    g.appendChild(row("启用个人词库自学习", "从视觉校准、自动复核与手动采纳中沉淀易错词，自动注入转写热词与整理提示", glossaryToggle));

    const glossaryDetails = document.createElement("details");
    glossaryDetails.className = "set-advanced";
    glossaryDetails.id = "glossaryDetails";
    const glossarySummary = document.createElement("summary");
    glossaryDetails.appendChild(glossarySummary);
    const glossaryWrap = document.createElement("div");
    glossaryWrap.className = "glossary-editor";
    glossaryDetails.appendChild(glossaryWrap);

    const wrongIn = document.createElement("input");
    const rightIn = document.createElement("input");
    for (const [field, label] of [[wrongIn, "误听原词"], [rightIn, "正确写法"]]) {
      field.type = "text";
      field.className = "ctrl";
      field.maxLength = 24;
      field.dataset.initialValue = "";
      field.placeholder = label;
      field.setAttribute("aria-label", label);
    }
    const addBtn = document.createElement("button");
    addBtn.type = "button"; addBtn.className = "btn ghost small";
    addBtn.textContent = "添加词条";
    const submitPair = () => runControl(addBtn, async () => {
      const w = wrongIn.value.trim(), r = rightIn.value.trim();
      if (w.length < 2 || r.length < 2) {
        toast("原词与正确词须为 2–24 个字符", "error");
        (w.length < 2 ? wrongIn : rightIn).focus();
        return false;
      }
      const res = await AppApi.saveGlossaryEntry(w, r);
      if (!res?.ok) { toast(res?.error || "保存词条失败", "error"); return false; }
      AppState.settings = { ...AppState.settings, asr_glossary: res.entries || [] };
      const editor = inSection("recognition") && document.getElementById("glossaryDetails");
      if (editor) editor.refreshEntries({w, r});
      else {
        const drafts = editingDrafts.get("recognition");
        for (const [field, sent] of [[wrongIn, w], [rightIn, r]]) {
          if (drafts?.get(controlKey(field))?.value.trim() === sent) drafts.delete(controlKey(field));
        }
      }
      toast("已加入个人词库");
      return AppState.settings;
    });
    addBtn.onclick = submitPair;
    const onKey = (e) => {
      if (window.isImeEnter?.(e) || e.key !== "Enter") return;
      e.preventDefault();
      if (e.target === wrongIn && !rightIn.value.trim()) rightIn.focus();
      else submitPair();
    };
    wrongIn.onkeydown = onKey;
    rightIn.onkeydown = onKey;
    const addRow = document.createElement("div");
    addRow.className = "glossary-add-row";
    addRow.append(wrongIn, rightIn, addBtn);
    const entriesBox = document.createElement("div");
    glossaryWrap.append(addRow, entriesBox);

    function renderGlossaryEditor(submitted) {
      if (submitted && wrongIn.value.trim() === submitted.w && rightIn.value.trim() === submitted.r) {
        wrongIn.value = rightIn.value = "";
        const drafts = editingDrafts.get("recognition");
        drafts?.delete(controlKey(wrongIn));
        drafts?.delete(controlKey(rightIn));
        if (addRow.contains(document.activeElement) || document.activeElement === document.body) wrongIn.focus({preventScroll:true});
      }
      const entries = Array.isArray(s().asr_glossary) ? s().asr_glossary : [];
      glossarySummary.textContent = entries.length ? `个人易错词库（${entries.length} 条）` : "个人易错词库";
      entriesBox.replaceChildren();
      if (!entries.length) {
        const empty = document.createElement("p");
        empty.className = "glossary-empty";
        empty.textContent = "尚无词条；手动添加或在阅读器采纳/自动复核修正后会自动沉淀";
        entriesBox.appendChild(empty);
        return;
      }
      const list = document.createElement("div");
      list.className = "glossary-list";
      for (const entry of entries) {
        const item = document.createElement("div");
        item.className = "glossary-row";
        const pair = document.createElement("span");
        pair.className = "glossary-pair";
        pair.textContent = `${entry.wrong} → ${entry.right}`;
        const meta = document.createElement("span");
        meta.className = "glossary-meta";
        meta.textContent = `${entry.source === "manual" ? "手动" : "自动"}　${entry.count || 1} 次`;
        const del = document.createElement("button");
        del.type = "button"; del.className = "btn ghost tiny";
        del.textContent = "删除";
        del.setAttribute("aria-label", I18n.t("删除") + " " + entry.wrong);
        del.onclick = () => runControl(del, async () => {
          const res = await AppApi.deleteGlossaryEntry(entry.wrong);
          if (!res?.ok) { toast(res?.error || "删除词条失败", "error"); return false; }
          AppState.settings = { ...AppState.settings, asr_glossary: res.entries || [] };
          if (inSection("recognition")) {
            const active = document.getElementById("glossaryDetails");
            active?.refreshEntries();
            if (active === glossaryDetails && document.activeElement === document.body) wrongIn.focus({preventScroll:true});
          }
          toast("已删除词条");
          return AppState.settings;
        });
        item.append(pair, meta, del);
        list.appendChild(item);
      }
      entriesBox.appendChild(list);
    }
    glossaryDetails.refreshEntries = renderGlossaryEditor;
    renderGlossaryEditor();
    g.appendChild(glossaryDetails);
    pane.appendChild(g);

    const perf = group("并发与吞吐");
    if (s().agent_billing_mode === "hosted" && (s().agent_enabled || s().title_optimization_enabled)) {
      const managed = document.createElement("span");
      managed.className = "set-value";
      managed.textContent = "FoilPage 托管（积分）";
      perf.appendChild(row("转写总并发槽位", english
        ? "Your plan sets the limit when hosted editing or title optimization is on. Turn both off to set a local limit."
        : "启用托管整理或标题优化时按权益分配。关闭两项后使用本机并发设置。", managed));
    } else {
      const workerConc = inputEl(String(s().worker_concurrency ?? 0), (v) => {
        const n = Number(v);
        if (!v || !Number.isInteger(n) || n < 0 || n > 16) { toast("转写总并发需为 0–16", "error"); return false; }
        return save({ worker_concurrency: n });
      }, { number: true });
      workerConc.min = 0; workerConc.max = 16;
      perf.appendChild(row("转写总并发槽位", "0 为自动（默认 8 路），修改后重启转写服务生效。", workerConc));
    }
    const asrConc = inputEl(String(s().asr_concurrency ?? 0), (v) => {
      const n = Number(v);
      if (!v || !Number.isInteger(n) || n < 0 || n > 4) { toast("ASR 并发上限需为 0–4", "error"); return false; }
      return save({ asr_concurrency: n });
    }, { number: true });
    asrConc.min = 0; asrConc.max = 4;
    perf.appendChild(row("ASR 并发上限", "0 为自动（最多 2 路），实际不超过转写总并发。修改后重启转写服务生效。", asrConc));
    const dlConc = inputEl(String(s().download_concurrency ?? 3), (v) => {
      const n = Number(v);
      if (!Number.isInteger(n) || n < 1 || n > 8) { toast("并行下载路数需为 1–8", "error"); return false; }
      return save({ download_concurrency: n });
    }, { number: true });
    dlConc.min = 1; dlConc.max = 8;
    perf.appendChild(row("并行下载路数", "同时执行的视频下载任务数（默认 3）", dlConc));
    pane.appendChild(perf);
    return pane;
  }

  /* ---------------- 整理与转译（Agent） ---------------- */
  async function copyAgentGuide(markdown) {
    let copied = false;
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(markdown);
        copied = true;
      }
    } catch (_) { /* WebView may deny clipboard access; try local selection. */ }
    if (!copied) {
      const previous = document.activeElement;
      const text = document.createElement("textarea");
      text.value = markdown; text.setAttribute("aria-label", "待复制的配置指南");
      text.style.cssText = "position:fixed;left:-10000px;top:0;";
      document.body.appendChild(text);
      try { text.select(); copied = document.execCommand("copy") === true; }
      catch (_) { copied = false; }
      finally { text.remove(); if (previous?.isConnected) previous.focus({preventScroll:true}); }
    }
    toast(copied ? "配置指南已复制" : "复制未完成，请在指南中选择复制", copied ? "" : "error");
    return copied;
  }

  function agentGuideControls() {
    const controls = document.createElement("div");
    controls.className = "row-controls";
    const read = document.createElement("button"), copy = document.createElement("button");
    for (const button of [read,copy]) { button.type = "button"; button.className = "btn ghost small"; }
    read.textContent = "阅读指南"; read.setAttribute("aria-label", "阅读配置指南");
    copy.textContent = "复制给 Agent"; copy.setAttribute("aria-label", "复制配置指南给 Agent");
    let busy = false;
    const load = async (show) => {
      if (busy) return;
      busy = true; read.disabled = true; copy.disabled = true;
      try {
        const result = await AppApi.agentSetupGuide();
        if (!controls.isConnected || AppState.currentView !== "settings" || section !== "agent") return;
        if (result?.ok !== true || typeof result.markdown !== "string" || !result.markdown.trim()) {
          toast("配置指南暂时无法读取，请重试", "error"); return;
        }
        if (!show) { await copyAgentGuide(result.markdown); return; }
        // Disabling the invoking button during the read releases focus in Chromium.
        // Restore it before the dialog captures its return-focus target.
        read.disabled = false; read.focus({preventScroll:true});
        const modal = openModal("Agent 配置与修复指南", "", '<button id="agentGuideCopy" class="btn primary" type="button" aria-label="复制这份指南给 Agent">复制给 Agent</button><button id="agentGuideClose" class="btn ghost" type="button">关闭</button>');
        const article = document.createElement("article");
        article.className = "reader-body guide-markdown-view";
        article.innerHTML = Markdown.render(result.markdown);
        modal.querySelector(".modal-body").appendChild(article);
        modal.querySelector("#agentGuideClose").onclick = closeModal;
        const modalCopy = modal.querySelector("#agentGuideCopy");
        modalCopy.onclick = async () => {
          if (modalCopy.disabled) return;
          modalCopy.disabled = true;
          try { await copyAgentGuide(result.markdown); }
          finally { modalCopy.disabled = false; }
        };
      } catch (_) {
        if (controls.isConnected && AppState.currentView === "settings" && section === "agent") toast("配置指南暂时无法读取，请重试", "error");
      } finally {
        busy = false; read.disabled = false; copy.disabled = false;
        if (controls.isConnected && AppState.currentView === "settings" && section === "agent" && document.activeElement === document.body) (show ? read : copy).focus({preventScroll:true});
      }
    };
    read.onclick = () => load(true); copy.onclick = () => load(false);
    controls.append(read,copy);
    return controls;
  }

  function buildAgent() {
    const pane = document.createElement("div");
    const g = group("文本整理");
    let relayReady = false;
    const hostedMode = s().agent_billing_mode === "hosted";
    let packBilling = AppState.subscription?.billing_version === 2;
    const agentToggle = toggleEl(!!s().agent_enabled, () => {
      if (hostedMode && !relayReady && !s().agent_enabled) return;
      return save({ agent_enabled: !s().agent_enabled });
    }, "agent_enabled");
    g.appendChild(row("AI 整理正文", "", agentToggle));
    const titleToggle = toggleEl(!!s().title_optimization_enabled, () => {
      if (!s().title_optimization_enabled) {
        if (hostedMode && !relayReady) return;
        // 2026-11-25 先生：标题阶段与正文同费率、各自独立计量。托管下打开前必须讲清
        // 计费规则，勾选"我已知晓"后才生效；关闭不需要确认。
        if (!hostedMode) return save({ title_optimization_enabled: true });
        return confirmTitleBilling(false).then(accepted => accepted ? save({ title_optimization_enabled: true }) : keepCurrent(titleToggle));
      }
      return save({ title_optimization_enabled: false });
    }, "title_optimization_enabled");
    const titleHint=()=>packBilling ? packTitleHint() : "标题优化每条转写另计 1 次基数积分，随所选托管模型的倍率";
    const titleRow=row("AI 优化标题", hostedMode ? titleHint() : "每条转写额外请求一次，由你的模型服务商计费", titleToggle);
    g.appendChild(titleRow);
    const billingMode = selectEl(s().agent_billing_mode || "byok", [
      {value:"byok",label:"自带密钥（BYOK）"}, {value:"hosted",label:"FoilPage 托管（积分）"},
    ], value => {
      const apply = () => save({agent_billing_mode:value}).then(settings => {if (settings && AppState.currentView === "settings" && section === "agent") render(); return settings;});
      // 标题优化已开着时切到托管：计费规则从这一刻起适用，同样先确认。
      if (value !== "hosted" || !s().title_optimization_enabled) return apply();
      return confirmTitleBilling(true).then(accepted => accepted ? apply() : keepCurrent(billingMode));
    }, "agent_billing_mode");
    g.appendChild(row("AI 调用方式", "", billingMode));
    g.appendChild(row("配置与修复指南", "", agentGuideControls()));
    if (hostedMode) {
      const controls = document.createElement("div"); controls.className = "hosted-capability";
      const state = valueEl("正在检查托管服务…"); state.id = "hostedAgentState"; state.setAttribute("role","status");
      const check = document.createElement("button"); check.type = "button"; check.className = "btn ghost small"; check.textContent = "检查服务"; check.setAttribute("aria-label","检查托管服务");
      // 托管模型选择（1.3.12；2026-11-16 目录驱动）：选项、标签与积分倍率
      // 全部来自服务端 /v1/health 的已复核目录——服务端加档客户端零改动。
      // A missing tier must remain visible until the user chooses another rate.
      let hostedCatalog = [];
      const hostedModelSelect = selectEl(String(s().agent_hosted_model || ""), [
        { value: "", label: "默认（服务端推荐）" },
      ], (v) => save({ agent_hosted_model: v }).then(settings => {
        if (settings) refresh(false);
        return settings;
      }), "agent_hosted_model");
      hostedModelSelect.disabled = true;
      const hostedModelRow = row("托管模型", "按积分计费的托管整理模型", hostedModelSelect);
      const hostedModelDesc = hostedModelRow.querySelector(".set-hint");
      // 2026-11-25 模型推荐：只讲有依据的差别（积分、速度、适用长度），不评价成稿质量高低。
      // 档位以服务端目录为准——未在架的模型不出现在推荐里。
      const HOSTED_MODEL_ADVICE = {
        "qwen-turbo": "推荐场景：转写超过 2000 字（约 6 分钟）时才比默认档省积分，约为其一半；更短的两者同价，都是 1 积分。",
        "qwen-plus": "推荐场景：日常整理的默认选择，适合大多数视频；超长转写会自动分段整理。",
        "deepseek-flash": "推荐场景：长视频，实测 4235 字约 19 秒；消耗 3 倍积分。",
        "qwen-max": "推荐场景：对成稿要求最高的稿件；消耗 5 倍积分。",
      };
      const hostedAdvice = (model) => {
        if (HOSTED_MODEL_ADVICE[model]) return HOSTED_MODEL_ADVICE[model];
        const listed = name => hostedCatalog.some(item => item.model === name);
        const parts = ["推荐：日常整理用默认档。"];
        if (listed("qwen-turbo")) parts.push("turbo 只在转写超过 2000 字（约 6 分钟）时更省积分；");
        if (listed("deepseek-flash")) parts.push("长视频可以选 deepseek-flash（3 倍积分，实测 4235 字约 19 秒）。");
        return parts.join("");
      };
      const hostedModelAdvice = document.createElement("div");
      hostedModelAdvice.className = "set-hint";
      hostedModelAdvice.id = "hostedModelAdvice";
      hostedModelRow.querySelector(".set-left")?.appendChild(hostedModelAdvice);
      const multiplierText = (item) => {
        const n = Number(item?.cost_multiplier || 1);
        return n === 1 ? "基础积分" : `${n} 倍积分`;
      };
      const updateHostedModelDescription = () => {
        if(packBilling) {
          hostedModelDesc.textContent=billingText('积分包按原稿每 200 字符扣 0.1 分，向上取整，每篇最低 0.5 分。','Packs charge 0.1 credit per 200 input characters, rounded up, with a 0.5-credit minimum per draft.');
          hostedModelAdvice.textContent=billingText('核验另计，双稿最多按 7,500 字符，单稿最多按 9,000 字符。','Checks are billed separately, capped at 7,500 characters for two drafts or 9,000 for one.');
          return;
        }
        const selected = hostedCatalog.find(item => item.model === hostedModelSelect.value);
        if (hostedModelDesc) hostedModelDesc.textContent = selected
          ? `每次整理消耗 ${multiplierText(selected)}（每 2000 字符计 1 次基数）`
          : "按积分计费的托管整理模型";
        hostedModelAdvice.textContent = hostedAdvice(selected?.model);
      };
      const applyHostedModels = (models, canChoose = false) => {
        hostedCatalog = Array.isArray(models)
          ? models.filter(item => item && item.model).map(item => ({ model: String(item.model), label: String(item.label || ""), cost_multiplier: item.cost_multiplier }))
          : [];
        const options = [{ value: "", label: hostedCatalog.length ? "默认（服务端推荐）" : "默认（服务端仅此模型）" }];
        hostedCatalog.forEach(item => options.push({
          value: item.model,
          label: packBilling ? item.label || item.model : item.label ? `${item.label}（${multiplierText(item)}）` : `${item.model}（${multiplierText(item)}）`,
        }));
        hostedModelSelect.replaceChildren(...options.map(opt => {
          const op = document.createElement("option"); op.value = opt.value; op.textContent = opt.label; return op;
        }));
        const current = String(s().agent_hosted_model || "");
        const listed = hostedCatalog.some(item => item.model === current);
        if (current && !listed) {
          const saved = new Option(current + (canChoose ? "（不可用，请重新选择）" : "（待检查）"), current);
          saved.disabled = true;
          hostedModelSelect.append(saved);
        }
        hostedModelSelect.value = current;
        hostedModelSelect.dataset.initialValue = hostedModelSelect.value;
        hostedModelSelect.disabled = !canChoose || (!current && hostedCatalog.length < 2);
        updateHostedModelDescription();
      };
      applyHostedModels([]);
      const refresh = async (probe) => {
        check.disabled = true;
        try {
          if (probe) await AppApi.checkSubscriptionService();
          let capability = await AppApi.subscriptionStatus();
          if (!probe && capability?.hosted_agent_state === 'service_unchecked' && controls.isConnected && inSection("agent")) {
            await AppApi.checkSubscriptionService();
            capability = await AppApi.subscriptionStatus();
          }
          if (!controls.isConnected || !inSection("agent")) return;
          packBilling=capability?.billing_version===2;
          titleRow.querySelector('.set-hint').textContent=titleHint();
          relayReady = capability?.hosted_agent_ready === true;
          state.textContent = relayReady ? "托管已就绪" : capability?.hosted_agent_reason || "托管暂未开放，请检查服务配置";
          applyHostedModels(capability?.hosted_agent_models, relayReady || capability?.hosted_agent_state === 'model_unavailable');
        } catch (_) { if (!controls.isConnected || !inSection("agent")) return; relayReady = false; state.textContent = "暂时无法连接托管服务"; applyHostedModels([]); }
        finally {
          agentToggle.disabled = !relayReady && !s().agent_enabled;
          titleToggle.disabled = !relayReady && !s().title_optimization_enabled;
          check.disabled = false;
        }
      };
      agentToggle.disabled = !s().agent_enabled; titleToggle.disabled = !s().title_optimization_enabled;
      check.onclick = () => refresh(true); controls.append(state,check);
      g.appendChild(row("托管服务", "",controls));
      g.appendChild(hostedModelRow);
      refresh(false);
    }
    const level = selectEl(s().agent_editing_level || "auto", [
      { value: "auto", label: "智能（按内容自选）" },
      { value: "light", label: "轻整理（原话排版）" },
      { value: "balanced", label: "适度整理（通顺易读）" },
      { value: "structured", label: "结构整理（清晰成篇）" },
      { value: "rewrite", label: "精炼改写（自由发挥）" },
    ], (v) => save({ agent_editing_level: v }), "agent_editing_level");
    level.dataset.tour = "editing-level";
    g.appendChild(row("整理力度", "", level));
    g.appendChild(row("记住重新转写选项", "开启后按上次选择执行，关闭后每次确认", toggleEl(
      !!s().reorganize_no_remind, () => save({ reorganize_no_remind: !s().reorganize_no_remind }), "reorganize_no_remind")));
    // 先生 2026-11-16：预设联动——切换服务商自动带出接口地址与默认模型
    // （仍可手改）；服务商变化会按服务端安全规则清空旧 Key，需重新填写。
    const provider = selectEl(
      s().agent_provider || "mimo",
      Object.entries(PROVIDER_PRESETS).map(([value, preset]) => ({ value, label: preset.label })),
      (v) => {
        const preset = PROVIDER_PRESETS[v];
        const patch = { agent_provider: v };
        if (preset && v !== "custom") {
          if (preset.base) patch.agent_base_url = preset.base;
          if (preset.model) patch.agent_model = preset.model;
        }
        return save(patch, false).then(settings => {
          if (settings && AppState.currentView === "settings" && section === "agent") render();
          if (settings?.agent_key_cleared) {
            toast("已切换服务商，旧 API Key 已清空，请重新填写", "error");
          } else if (settings) {
            toast(v === "custom" ? "已切换为自定义服务商" : `已应用${preset ? preset.label : ""}预设，接口与默认模型已带出`);
          }
          return settings;
        });
      },
      "agent_provider"
    );
    g.appendChild(row("服务商", "切换预设自动填入接口与模型；MiMo/OpenAI 可读取视频帧字幕辅助纠错", provider));
    const baseUrl = inputEl(s().agent_base_url || PROVIDER_PRESETS.mimo.base, (v) => save({ agent_base_url: v }).then(settings => {
      if (settings?.agent_key_cleared && inSection("agent")) render();
      return settings;
    }));
    g.appendChild(row("接口地址", "", baseUrl));
    const agentModel = inputEl(s().agent_model || PROVIDER_PRESETS.mimo.model, (v) => save({ agent_model: v }));
    g.appendChild(row("模型", "", agentModel));
    const apiKey = inputEl(s().agent_api_key || "", (v) => save({ agent_api_key: v }), { password: true });
    apiKey.dataset.tour = "agent-key";
    g.appendChild(row("API Key", "", apiKey));
    const profile = selectEl(s().agent_profile || "auto", SettingsModel.profileOptions(s()), (v) => save({ agent_profile: v }), "agent_profile");
    g.appendChild(row("默认策略", "", profile));
    const temp = inputEl(String(s().agent_temperature ?? 0.6), (v) => {
      const n = parseFloat(v);
      if (isNaN(n) || n < 0 || n > 2) { toast("创造性需在 0-2 之间", "error"); return false; }
      return save({ agent_temperature: n });
    }, { number: true });
    g.appendChild(row("模型温度", "高级参数，与整理力度无关", temp));
    const timeout = inputEl(String(s().agent_timeout_seconds ?? 90), (v) => {
      const n = parseFloat(v);
      if (isNaN(n) || n < 5) { toast("超时需至少 5 秒", "error"); return false; }
      return save({ agent_timeout_seconds: n });
    }, { number: true });
    g.appendChild(row("超时（秒）", "", timeout));
    const chunkChars = inputEl(String(s().agent_byok_chunk_chars ?? 5500), (v) => {
      const n = Number(v);
      if (!Number.isInteger(n) || (n !== 0 && (n < 2000 || n > 30000))) {
        toast("长文分段字数需为 0 或 2000–30000", "error"); return false;
      }
      return save({ agent_byok_chunk_chars: n });
    }, { number: true });
    g.appendChild(row("长文分段字数", "自带密钥长文并行分段的单段阈值（默认 5500；填 0 关闭分段）", chunkChars));
    const visionToggle = toggleEl(!!s().agent_vision_enabled, () => save({ agent_vision_enabled: !s().agent_vision_enabled }), "agent_vision_enabled");
    // 2026-11-19 托管视觉：deepseek-flash 原生多模态可开；默认档（qwen-plus）
    // 仍为纯文本，开关保持可切但运行时不生效（engine 侧按生效模型门控）。
    g.appendChild(row("启用字幕视觉校对", hostedMode ? "deepseek-flash 托管档支持画面核对；默认档为纯文本，此开关不生效" : "发现视频帧字幕时，优先用画面核对含糊词；无法确认时保留原词并记入文末存疑清单", visionToggle));
    const visionModel = inputEl(s().agent_vision_model || "", (v) => save({ agent_vision_model: v }), { placeholder: "留空跟随主模型" });
    g.appendChild(row("视觉模型", "留空跟随主模型；多模态主模型（如 deepseek-flash、mimo-v2.6-flash）自动启用，纯文本模型可另填同厂商视觉模型", visionModel));
    const visionFrames = inputEl(String(s().agent_vision_frame_count || 6), (v) => {
      const n = Number(v);
      if (!Number.isInteger(n) || n < 1 || n > 12) { toast("视觉帧数需为 1-12", "error"); return false; }
      return save({ agent_vision_frame_count: n });
    }, { number: true });
    g.appendChild(row("视觉帧数", "每条任务最多发送的字幕候选帧，越高越容易覆盖字幕变化", visionFrames));
    const verifyToggle = toggleEl(s().agent_verify_enabled === true, () => save({ agent_verify_enabled: s().agent_verify_enabled !== true }), "agent_verify_enabled");
    g.appendChild(row("启用转写二次核验", "转写与整理完成后自动核查疑似幻听、错词、漏段与编造（额外发起一次模型请求，托管模式计正文积分；超长文稿按头中尾抽样核验），结果标注在文本库，不覆盖原稿", verifyToggle));
    const delSrc = toggleEl(!!s().delete_source_after_translation, () => save({ delete_source_after_translation: !s().delete_source_after_translation }), "delete_source_after_translation");
    g.appendChild(row("整理完成后删除视频", "", delSrc));
    const titleRules = document.createElement('details');
    titleRules.className = 'set-advanced';
    titleRules.innerHTML = '<summary>标题模型与规则</summary>';
    const titleModel = inputEl(s().title_model || "", v => save({ title_model: v }));
    titleModel.disabled = hostedMode;
    titleRules.appendChild(row("标题模型", hostedMode ? "托管使用服务端模型；此项仅对自带密钥生效" : "留空使用整理模型；每条转写额外请求一次", titleModel));
    const titlePrompt = document.createElement('textarea');
    titlePrompt.className = 'set-input';
    titlePrompt.rows = 4;
    titlePrompt.maxLength = 4000;
    titlePrompt.value = s().title_skill_prompt || '';
    titlePrompt.dataset.initialValue = titlePrompt.value;
    titlePrompt.placeholder = '可追加命名要求，如保留关键专名、优先使用对象与核心问题';
    titlePrompt.setAttribute('aria-label', '标题附加规则');
    titlePrompt.onchange = () => runControl(titlePrompt, () => save({ title_skill_prompt: titlePrompt.value }));
    titleRules.appendChild(row("标题 skill", "内置 concise-accurate-title：准确、简洁、无引流措辞，可追加要求", titlePrompt));
    g.appendChild(titleRules);
    const updTitle = toggleEl(!!s().update_title_after_transcribe, () => save({ update_title_after_transcribe: !s().update_title_after_transcribe }), "update_title_after_transcribe");
    titleRules.appendChild(row("同步到任务标题", "将优化后的标题同步到任务列表；关闭标题生成时保留原标题", updTitle));
    const advanced = document.createElement('details');
    advanced.className = 'set-advanced';
    advanced.innerHTML = '<summary>模型与连接设置</summary>';
    const advancedLabels = new Set(['服务商', '接口地址', '模型', 'API Key', '模型温度', '超时（秒）', '长文分段字数', '视觉模型', '视觉帧数']);
    Array.from(g.querySelectorAll('.set-row')).forEach(r => {
      if (advancedLabels.has(r.querySelector('.set-label')?.textContent)) advanced.appendChild(r);
    });
    // Configuration must be immediately discoverable on a fresh installation.
    advanced.open = !hostedMode && !s().agent_api_key;
    if (hostedMode) {
      [provider, baseUrl, agentModel, apiKey, temp, chunkChars, visionModel, visionFrames].forEach(control => { control.disabled = true; });
      advanced.querySelector("summary").textContent = "自带密钥模型与连接设置";
    }
    g.appendChild(advanced);
    pane.appendChild(g);
    const customGroup = group("自定义 Agent");
    const customList = document.createElement("div");
    customGroup.appendChild(customList);
    const addBtn = document.createElement("button");
    addBtn.className = "btn small";
    addBtn.type = "button";addBtn.classList.add("custom-agent-add");
    addBtn.textContent = "＋ 添加自定义 Agent";
    addBtn.onclick = () => {
      const profiles = (s().agent_custom_profiles || []).slice();
      const id = "custom-" + Date.now().toString(36);
      profiles.push(Object.assign({}, CUSTOM_PROFILE_TEMPLATE, { id, name: "新的整理策略" }));
      runControl(addBtn, () => save({ agent_custom_profiles: profiles }), true);
    };
    customGroup.appendChild(addBtn);
    renderCustomAgents(customList);
    pane.appendChild(customGroup);
    return pane;
  }

  function renderCustomAgents(container) {
    container.innerHTML = "";
    const profiles = (s().agent_custom_profiles || []).slice();
    profiles.forEach((p, index) => {
      const card = document.createElement("div");
      card.className = "set-group";
      card.classList.add("custom-agent-card");
      card.dataset.profileId = p.id || "";

      const head = document.createElement("div");
      head.className = "custom-agent-head";
      const name = inputEl(p.name || "", (v) => updateCustomProfile(container, index, { name: v }));
      name.setAttribute("aria-label", "自定义 Agent 名称");
      name.style.flex = "1";
      head.appendChild(name);
      const enableToggle = toggleEl(p.enabled !== false, () => {
        const enabled = !card.querySelector(".toggle").classList.contains("on");
        return updateCustomProfile(container, index, { enabled });
      }, () => {const profile = s().agent_custom_profiles?.find(item => item.id === p.id); return profile ? profile.enabled !== false : undefined;});
      head.appendChild(enableToggle);
      enableToggle.setAttribute("aria-label", "启用自定义 Agent");
      const del = document.createElement("button");
      del.className = "btn danger small";
      del.textContent = "删除";
      del.onclick = () => {
        const list = collectCustomProfiles(container);
        list.splice(index, 1);
        runControl(del, () => save({ agent_custom_profiles: list }), true);
      };
      head.appendChild(del);
      card.appendChild(head);

      const promptLabel = document.createElement("div");
      promptLabel.className = "set-label";
      promptLabel.style.cssText = "margin:10px 0 4px;";
      promptLabel.textContent = "系统提示词";
      card.appendChild(promptLabel);
      const prompt = document.createElement("textarea");
      prompt.className = "ctrl";
      prompt.classList.add("set-input");
      prompt.value = p.system_prompt || "";
      prompt.dataset.initialValue = prompt.value;
      prompt.setAttribute("aria-label", "自定义 Agent 系统提示词");
      prompt.placeholder = "定义这个 Agent 的行为与输出要求";
      prompt.onchange = () => runControl(prompt, () => updateCustomProfile(container, index, { system_prompt: prompt.value }));
      card.appendChild(prompt);

      const meta = document.createElement("div");
      meta.className = "custom-agent-meta";
      const model = inputEl(p.model || "", (v) => updateCustomProfile(container, index, { model: v }));
      model.setAttribute("aria-label", "自定义 Agent 模型");
      model.disabled = s().agent_billing_mode === "hosted";
      model.placeholder = "模型（留空跟随默认）";
      model.style.flex = "1";
      meta.appendChild(model);
      const temperature = inputEl(p.temperature == null ? "" : String(p.temperature), (v) => {
        const n = v.trim() === "" ? null : parseFloat(v);
        if (n != null && (isNaN(n) || n < 0 || n > 2)) { toast("创造性需在 0-2 之间", "error"); return false; }
        return updateCustomProfile(container, index, { temperature: n });
      }, { number: true });
      temperature.placeholder = "创造性（留空跟随默认）";
      temperature.setAttribute("aria-label", "自定义 Agent 创造性");
      temperature.classList.add("custom-agent-temperature");
      meta.appendChild(temperature);
      card.appendChild(meta);
      container.appendChild(card);
    });
  }

  function updateCustomProfile(container, index, changes) {
    const list = collectCustomProfiles(container);
    if (!list[index]) return;
    const id = list[index].id;
    const enabledRevision = Object.hasOwn(changes, "enabled") ? (customProfileEnabledRevisions.get(id) || 0) + 1 : null;
    if (enabledRevision != null) customProfileEnabledRevisions.set(id, enabledRevision);
    customProfileEdits.set(id, {...customProfileEdits.get(id), ...changes});
    list[index] = Object.assign({}, list[index], changes);
    return save({ agent_custom_profiles: list }, false).then(settings => {
      if (!settings && enabledRevision != null && customProfileEnabledRevisions.get(id) === enabledRevision) {
        const draft = customProfileEdits.get(id);
        if (draft) {
          const {enabled, ...remaining} = draft;
          if (Object.keys(remaining).length) customProfileEdits.set(id, remaining); else customProfileEdits.delete(id);
        }
      }
      return settings;
    });
  }

  function collectCustomProfiles(container) {
    const cards = Array.from(container.querySelectorAll(":scope > .set-group"));
    return cards.map((card) => {
      const inputs = card.querySelectorAll("input");
      const prompt = card.querySelector("textarea");
      return {...{
        id: card.dataset.profileId || "",
        name: inputs[0] ? inputs[0].value : "",
        system_prompt: prompt ? prompt.value : "",
        enabled: card.querySelector(".toggle") ? card.querySelector(".toggle").classList.contains("on") : true,
        model: inputs[1] ? inputs[1].value : "",
        temperature: inputs[2] && inputs[2].value.trim() !== "" ? parseFloat(inputs[2].value) : null,
      }, ...customProfileEdits.get(card.dataset.profileId)};
    });
  }

  /* ---------------- 模型 ---------------- */
  function modelAvailability(item, data) {
    const busy = !!item && (modelBusy.has(item.name) || data?.download?.name === item.name);
    const confirmed = !!item && (Object.hasOwn(item, "ready") ? item.ready === true : item.verified === true);
    const ready = confirmed && !busy;
    const reason = ready ? "" : busy ? "下载中" : item?.reason || (item?.installed === true ? "缓存不完整，请重新下载" : "未下载");
    return {ready, reason};
  }

  function syncDefaultModel(box, data, message) {
    const select = box.defaultModelSelect;
    if (!select || !select.isConnected) return;
    const readable = data?.ok === true && Array.isArray(data.models), selected = select.value;
    let available = false;
    MODELS.forEach(model => {
      const option = [...select.options].find(item => item.value === model.value);
      if (!option) return;
      const item = readable ? data.models.find(item => item.name === model.value) : null;
      const state = readable ? modelAvailability(item, data) : {ready:false, reason:message || "正在检查"};
      const stateText = state.ready ? "已就绪" : state.reason;
      option.disabled = !state.ready;
      const caption = `${model.value}（${(model.label.split("（")[1] || "").split("，")[0]}，${stateText}）`;
      if (option.textContent !== caption) option.textContent = caption;
      option.title = model.label.endsWith("）")
        ? `${model.label.slice(0, -1)}，${stateText}）`
        : `${model.label}（${stateText}）`;
      available ||= state.ready;
    });
    select.value = selected;
    select.syncConfirmedDisplay();
    select.dataset.modelAvailable = String(available);
    select.disabled = !available || pendingControls.has("model:" + controlKey(select));
  }

  function buildModel() {
    const pane = document.createElement("div");
    const w = AppState.worker || {};
    let g = group("推理引擎");
    const wc = document.createElement("div");
    wc.className = "row-controls";
    const dot = document.createElement("span");
    dot.className = "worker-dot" + (w.running ? " on" : "");
    dot.style.cssText = "width:11px;height:11px;border-radius:50%;background:" + (w.running ? "var(--primary)" : "var(--faint)");
    const label = document.createElement("span");
    label.className = "set-value";
    label.style.fontWeight = "600";
    label.textContent = w.label || "Worker 已停止";
    const meta = document.createElement("span");
    meta.className = "settings-worker-meta";
    meta.textContent = w.meta || "";
    const btn = document.createElement("button");
    btn.className = "btn " + (w.running ? "danger small" : "primary small");
    btn.textContent = w.running ? "停止 Worker" : "启动 Worker";
    btn.onclick = () => runControl(btn, async () => {
      try {
        const state = await AppApi.workerToggle();
        if (!state || state.ok === false || typeof state.running !== "boolean") throw new Error(state?.error || "未收到操作确认");
        AppState.worker = state; renderWorkerCard();
        if (inSection("model") && wc.isConnected) toast(state.running ? "Worker 已启动" : "Worker 已停止");
        return state;
      } catch (error) {if (inSection("model") && wc.isConnected) toast("操作失败：" + error.message, "error");}
    }, true);
    wc.appendChild(dot);
    wc.appendChild(label);
    wc.appendChild(meta);
    wc.appendChild(btn);
    g.appendChild(row("运行状态", "", wc));
    pane.appendChild(g);

    g = group("转写模型");
    const model = selectEl(s().whisper_model || "tiny", MODELS, (v) => {
      if (model.disabled || !model.selectedOptions[0] || model.selectedOptions[0].disabled) {model.value = s().whisper_model || "tiny"; return false;}
      return save({ whisper_model: v });
    }, "whisper_model");
    model.syncConfirmedDisplay = () => {
      model.title = model.selectedOptions[0]?.title || model.selectedOptions[0]?.textContent || "";
    };
    model.dataset.tour = "default-model";
    model.dataset.modelSelect = "true"; model.dataset.modelAvailable = "false"; model.disabled = true;
    [...model.options].forEach(option => {option.disabled = true; option.textContent = option.value + "（正在检查）";});
    if (![...model.options].some(option => option.value === s().whisper_model) && s().whisper_model) {
      const missing = document.createElement("option"); missing.value = s().whisper_model; missing.textContent = s().whisper_model + "（不可用）"; missing.disabled = true; model.appendChild(missing); model.value = missing.value;
    }
    g.appendChild(row("默认模型", "", model));
    const modelDir = s().model_dir || "";
    g.appendChild(row("模型缓存", "", dirCtrl(modelDir, "model_dir", modelDir)));
    const endpoint = inputEl(s().hf_endpoint || "", (v) => save({ hf_endpoint: v }));
    endpoint.dataset.tour = "model-mirror";
    g.appendChild(row("Hugging Face 镜像", "", endpoint));
    pane.appendChild(g);

    const lib = group("模型库");
    lib.dataset.tour = "model-library";
    const libHint = document.createElement("div");
    libHint.className = "set-hint";
    libHint.textContent = "下载完成后即可选择模型。";
    lib.appendChild(libHint);
    const guide = document.createElement("div");
    guide.className = "model-guide";
    guide.textContent = "下载建议：small（488 MB）日常够用；medium/large-v3 体积大、耗时久，建议网络稳定时下载，并优先在「Hugging Face 镜像」填入 hf-mirror.com 加速。下载中断后重试会从断点继续。";
    const guideDetails=document.createElement("details");guideDetails.className="set-advanced";
    const guideSummary=document.createElement("summary");guideSummary.textContent="下载建议";guideDetails.append(guideSummary,guide);lib.appendChild(guideDetails);
    const libBox = document.createElement("div");
    libBox.className = "model-lib";
    libBox.defaultModelSelect = model;
    lib.appendChild(libBox);
    renderModelLibrary(libBox);
    pane.appendChild(lib);
    return pane;
  }

  const modelReadTickets = new WeakMap();
  function modelReadError(box, message) {
    box.dataset.loading = "false"; box.setAttribute("aria-busy", "false");
    syncDefaultModel(box, null, "检查失败");
    box.textContent = message;
    const retry = document.createElement("button"); retry.type = "button"; retry.className = "btn ghost small"; retry.textContent = "重试读取模型";
    retry.onclick = () => renderModelLibrary(box); box.appendChild(retry);
  }
  async function renderModelLibrary(box) {
    if (!inSection("model")) return;
    const ticket = (modelReadTickets.get(box) || 0) + 1; modelReadTickets.set(box, ticket);
    const valid = () => box.isConnected && inSection("model") && modelReadTickets.get(box) === ticket;
    box.textContent = "正在读取模型状态…"; box.dataset.loading = "true"; box.setAttribute("aria-busy", "true");
    syncDefaultModel(box, null);
    let data;
    try {
      data = await AppApi.models();
    } catch (e) {
      if (valid()) modelReadError(box, "无法读取模型状态，请重试");
      return;
    }
    if (!valid()) return;
    if (data?.ok !== true || !Array.isArray(data.models)) {
      modelReadError(box, (data && data.error) || "无法读取模型状态");
      return;
    }
    box.dataset.loading = "false"; box.setAttribute("aria-busy", "false");
    syncDefaultModel(box, data);
    box.textContent = "";
    if (!data.models || !data.models.length) {
      const empty=document.createElement("div");empty.className="model-empty";
      empty.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><path d="m12 3 8 4.5v9L12 21l-8-4.5v-9Z"/><path d="m4 7.5 8 4.5 8-4.5M12 12v9"/></svg><strong>尚无可用模型</strong><span>检查缓存目录，或在准备页下载模型</span>';
      box.appendChild(empty);
      return;
    }
    /* 缓存空间与模型条目都统一为 set-row 形态，与其他设置行一致 */
    const freeRow = document.createElement("div");
    freeRow.className = "set-row";
    const fl = document.createElement("div");
    fl.className = "set-left";
    const flab = document.createElement("div");
    flab.className = "set-label";
    flab.textContent = "缓存盘剩余空间";
    fl.appendChild(flab);
    const fctrl = document.createElement("div");
    fctrl.className = "set-ctrl";
    const fval = document.createElement("span");
    fval.className = "set-value";
    fval.textContent = fmtBytes(data.free_bytes || 0);
    fctrl.appendChild(fval);
    freeRow.append(fl, fctrl);
    box.appendChild(freeRow);
    const dl = data.download || {};
    data.models.forEach((m) => {
      const availability = modelAvailability(m, data);
      const item = document.createElement("div");
      item.className = "model-item";
      item.dataset.model = m.name;
      const rowEl = document.createElement("div");
      rowEl.className = "set-row";
      const left = document.createElement("div");
      left.className = "set-left";
      const name = document.createElement("div");
      name.className = "set-label";
      name.textContent = m.name + (availability.ready ? "（已就绪）" : "");
      const desc = document.createElement("div");
      desc.className = "set-hint model-desc";
      desc.textContent = m.size_label + "，" + m.description
        + (!availability.ready && !modelBusy.has(m.name) && dl.name !== m.name ? "（" + availability.reason + "）" : "");
      left.appendChild(name);
      left.appendChild(desc);
      const act = document.createElement("div");
      act.className = "set-ctrl model-act";
      act.dataset.tour = "model-" + m.name;
      const busy = modelBusy.has(m.name) || dl.name === m.name;
      if (busy) {
        const pill = document.createElement("button");
        pill.className = "state-pill state-pill--labeled";
        pill.dataset.state = "active";
        pill.disabled = true;
        pill.innerHTML = `<span class="thumb"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3a9 9 0 1 0 9 9"/></svg></span><span class="label">下载中…</span>`;
        act.appendChild(pill);
      } else if (availability.ready) {
        const btn = document.createElement("button");
        btn.className = "btn danger small";
        btn.textContent = "删除";
        btn.onclick = () => {
          ConfirmDelete.run({
            message: "确定删除 " + m.name + " 模型缓存？删除后可随时重新下载。",
            onConfirm: () => AppApi.deleteModel(m.name).then((res) => {
              if (res && res.ok) {
                toast("已删除 " + m.name);
                renderModelLibrary(box);
              } else {
                toast((res && res.error) || "删除失败", "error");
              }
            }),
          });
        };
        act.appendChild(btn);
      } else {
        const pill = document.createElement("button");
        pill.className = "state-pill state-pill--labeled";
        pill.dataset.state = "idle";
        pill.innerHTML = `<span class="thumb"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v12"/><path d="m6 12 6 6 6-6"/><path d="M5 20h14"/></svg></span><span class="label">${m.installed === true ? "重新下载" : "下载"}</span>`;
        const isBig = m.name === "medium" || m.name === "large-v3-turbo" || m.name === "large-v3";
        pill.onclick = isBig
          ? () => confirmBigDownload(m, box)
          : () => downloadModelByName(m.name, box);
        act.appendChild(pill);
      }
      rowEl.appendChild(left);
      rowEl.appendChild(act);
      item.appendChild(rowEl);
      if (busy) {
        const pct = (dl.name === m.name && dl.progress !== null && dl.progress !== undefined)
          ? Math.round(dl.progress * 100) : 0;
        const bar = document.createElement("div");
        bar.className = "model-bar";
        const fill = document.createElement("div");
        fill.className = "model-bar-fill";
        fill.style.width = pct + "%";
        bar.appendChild(fill);
        item.appendChild(bar);
        const msg = document.createElement("div");
        msg.className = "model-msg";
        msg.textContent = (dl.name === m.name && dl.message) || "准备中…";
        item.appendChild(msg);
      }
      box.appendChild(item);
    });
    if (modelBusy.size || dl.name) startModelProgress(box);
  }

  function confirmTransfer(title, detail, message, action, replacesData = false) {
    const mask = openModal(title, '<p class="dlg-text" data-subject data-i18n-skip></p><p class="dlg-text" data-note></p>',
      '<button class="btn ghost" id="dlgCancel">取消</button><button class="btn" id="dlgTransfer"></button>');
    mask.querySelector('[data-subject]').textContent = detail;
    mask.querySelector('[data-note]').textContent = message;
    const confirm = mask.querySelector('#dlgTransfer');
    confirm.classList.add(replacesData ? 'danger' : 'primary');
    confirm.textContent = action;
    mask.querySelector('#dlgCancel').onclick = closeModal;
    return new Promise(resolve => {
      mask._onClose = () => resolve(false);
      confirm.onclick = () => {
        mask._onClose = null;
        closeModal();
        resolve(true);
      };
    });
  }

  async function confirmBigDownload(m, box) {
    const accepted = await confirmTransfer("下载模型", m.name + "（" + m.size_label + "）", "下载中断后可重试续传。", "开始下载");
    if (accepted && box.isConnected && inSection("model")) return downloadModelByName(m.name, box);
  }

  async function downloadModelByName(name, box) {
    if (modelBusy.has(name)) return;
    modelBusy.add(name);
    renderModelLibrary(box);
    try {
      const res = await AppApi.downloadModel(name);
      if (res && res.ok) {
        if (box.isConnected && inSection("model")) toast("开始下载模型 " + name + "，可在下方查看进度");
      } else {
        modelBusy.delete(name);
        if (box.isConnected && inSection("model")) toast((res && res.error) || "模型下载失败", "error");
      }
    } catch (e) {
      modelBusy.delete(name);
      if (box.isConnected && inSection("model")) toast("模型下载失败：" + (e && e.message || e), "error");
    } finally {
      modelBusy.delete(name); if (box.isConnected && inSection("model")) renderModelLibrary(box);
    }
  }

  function startModelProgress(box) {
    if (modelTimer || modelVisibilityHandler) return;
    let reading = false;
    const poll = async () => {
      modelTimer = null;
      if (!box.isConnected || !inSection("model")) { stopModelProgress(); return; }
      if (document.hidden || reading) return;
      reading = true;
      const ticket = modelReadTickets.get(box);
      const valid = () => box.isConnected && inSection("model") && modelReadTickets.get(box) === ticket;
      let data;
      try {
        data = await AppApi.models();
      } catch (e) {
        if (valid()) syncDefaultModel(box, null, "检查失败");
        if (valid() && !document.hidden) modelTimer = setTimeout(poll, 1200);
        return;
      } finally {
        reading = false;
      }
      if (!valid()) return;
      if (data?.ok !== true || !Array.isArray(data.models)) {
        syncDefaultModel(box, null, "检查失败");
        if (!document.hidden) modelTimer = setTimeout(poll, 1200);
        return;
      }
      syncDefaultModel(box, data);
      if (!data.download?.name && !modelBusy.size) {
        const failure = data && data.download && data.download.error;
        stopModelProgress();
        if (failure) toast("模型下载失败：" + failure, "error");
        renderModelLibrary(box);
        return;
      }
      if (data.download?.name) {
        const dl = data.download;
        const item = box.querySelector('.model-item[data-model="' + dl.name + '"]');
        if (item) {
          const pct = (dl.progress === null || dl.progress === undefined)
            ? null : Math.round(dl.progress * 100);
          const label = item.querySelector(".model-act .state-pill .label");
          if (label) label.textContent = pct === null ? "下载中…" : "下载中 " + pct + "%";
          const fill = item.querySelector(".model-bar-fill");
          if (fill) fill.style.width = (pct || 0) + "%";
          const msg = item.querySelector(".model-msg");
          if (msg) msg.textContent = dl.message || "";
        }
      }
      if (valid() && !document.hidden) {
        modelTimer = setTimeout(poll, 1200);
      }
    };
    modelVisibilityHandler = () => {
      if (!box.isConnected || !inSection("model")) { stopModelProgress(); return; }
      if (document.hidden) {
        if (modelTimer) { clearTimeout(modelTimer); modelTimer = null; }
      } else {
        if (modelTimer) { clearTimeout(modelTimer); modelTimer = null; }
        poll();
      }
    };
    document.addEventListener("visibilitychange", modelVisibilityHandler);
    if (!document.hidden) modelTimer = setTimeout(poll, 1200);
  }

  function stopModelProgress() {
    if (modelTimer) {
      clearTimeout(modelTimer);
      modelTimer = null;
    }
    if (modelVisibilityHandler) {
      document.removeEventListener("visibilitychange", modelVisibilityHandler);
      modelVisibilityHandler = null;
    }
  }

  function fmtBytes(bytes) {
    if (!bytes || bytes < 0) return "未知";
    const gib = bytes / (1024 * 1024 * 1024);
    if (gib >= 1) return gib.toFixed(1) + " GB";
    const mib = bytes / (1024 * 1024);
    return mib.toFixed(0) + " MB";
  }

  function fmtSize(bytes) {
    const value = Number(bytes) || 0;
    if (value <= 0) return "0 B";
    const gib = value / (1024 * 1024 * 1024);
    if (gib >= 1) return gib.toFixed(2) + " GB";
    const mib = value / (1024 * 1024);
    if (mib >= 1) return mib.toFixed(1) + " MB";
    const kib = value / 1024;
    if (kib >= 1) return Math.round(kib) + " KB";
    return value + " B";
  }

  function fmtCleanupStamp(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (!Number.isFinite(d.getTime())) return "";
    return d.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
  }

  let storageSlimSeq = 0;
  /* ---------------- 存储与软件瘦身 ---------------- */
  async function renderStorageSlimBox(box) {
    const seq = ++storageSlimSeq;
    box.replaceChildren();
    const loading = document.createElement("div");
    loading.className = "set-hint";
    loading.textContent = "正在盘点本地存储占用…";
    box.appendChild(loading);
    let data;
    try {
      data = await AppApi.storageOverview();
    } catch (e) {
      if (seq !== storageSlimSeq || !box.isConnected || !inSection("data")) return;
      loading.textContent = "无法读取存储占用：" + ((e && e.message) || e);
      return;
    }
    if (seq !== storageSlimSeq || !box.isConnected || !inSection("data")) return;
    if (!data || !data.ok) {
      loading.textContent = (data && data.error) || "无法读取存储占用";
      return;
    }
    box.replaceChildren();

    const dl = data.downloads || {};
    const compat = data.video_compat || {};
    const covers = data.video_covers || {};
    const wv = data.webview_cache || {};
    const db = data.database || {};
    const models = data.models || {};
    const missingCount = Number(data.missing_videos_count) || 0;
    const failedCount = Number(data.failed_tasks_count) || 0;
    const emptyShellCount = Number(data.empty_shell_jobs_count) || 0;
    const reclaimable = Number(data.reclaimable_now_bytes) || 0;
    const totalAppData = Number(data.total_app_data_bytes) || 0;
    const diskFree = Number(data.disk_free_bytes) || 0;

    const hero = document.createElement("div");
    hero.className = "storage-hero";
    const stats = document.createElement("div");
    stats.className = "storage-hero-stats";
    const main = document.createElement("div");
    main.className = "storage-hero-main";
    main.textContent = `数据总占用 ${fmtSize(totalAppData)}，可安全瘦身 ${fmtSize(reclaimable)}`;
    const sub = document.createElement("div");
    sub.className = "storage-hero-sub";
    const subParts = [
      `磁盘剩余 ${fmtSize(diskFree)}`,
      `已安装模型 ${fmtSize(models.bytes || 0)}`,
    ];
    const lastRan = fmtCleanupStamp(data.last_auto_cleanup?.ran_at);
    if (lastRan) subParts.push(`上次定时清理 ${lastRan}`);
    sub.textContent = subParts.join("，");
    stats.append(main, sub);

    const actions = document.createElement("div");
    actions.className = "storage-hero-actions";

    const slimButtons = [];
    let slimInFlight = false;
    const lockSlimButtons = (activeBtn) => {
      const prevDisabled = slimButtons.map((b) => [b, b.disabled]);
      slimButtons.forEach((b) => { b.disabled = true; });
      if (activeBtn) activeBtn.disabled = true;
      return () => {
        for (const [b, wasDisabled] of prevDisabled) {
          if (b.isConnected) b.disabled = wasDisabled;
        }
      };
    };

    const slimAllBtn = document.createElement("button");
    slimAllBtn.type = "button";
    slimAllBtn.id = "slimStorageAllBtn";
    slimAllBtn.className = "btn primary small";
    slimAllBtn.textContent = "一键瘦身";
    slimButtons.push(slimAllBtn);
    slimAllBtn.onclick = async () => {
      if (slimAllBtn.disabled || slimInFlight) return;
      slimInFlight = true;
      window.lockButtonWidth?.(slimAllBtn);
      const unlock = lockSlimButtons(slimAllBtn);
      slimAllBtn.textContent = "正在瘦身…";
      try {
        const res = await AppApi.slimStorage({
          clean_temp_and_logs: true,
          clean_video_compat: true,
          clean_video_covers: true,
          clean_webview_cache: true,
          vacuum_database: true,
          clean_missing_videos: true,
        });
        if (!box.isConnected || !inSection("data")) return;
        if (!res || !res.ok) {
          toast((res && res.error) || "瘦身失败", "error");
        } else {
          const parts = [];
          if ((res.freed_bytes || 0) > 0) parts.push(`释放 ${fmtSize(res.freed_bytes)}`);
          if ((res.removed_missing_videos || 0) > 0) parts.push(`移除 ${res.removed_missing_videos} 条失效索引`);
          const warn = Array.isArray(res.warnings) && res.warnings.length ? `（${res.warnings[0]}）` : "";
          toast(parts.length ? `瘦身完成：${parts.join("，")}${warn}` : `当前空间已很干净${warn}`, "success");
          renderStorageSlimBox(box);
          return;
        }
      } catch (e) {
        if (box.isConnected && inSection("data")) toast("瘦身失败：" + ((e && e.message) || e), "error");
      } finally {
        slimInFlight = false;
        unlock();
        if (slimAllBtn.isConnected) {
          slimAllBtn.textContent = "一键瘦身";
          window.unlockButtonWidth?.(slimAllBtn);
        }
      }
    };

    const cleanerBtn = document.createElement("button");
    cleanerBtn.type = "button";
    cleanerBtn.id = "openSpaceCleanerFromSettings";
    cleanerBtn.className = "btn small";
    cleanerBtn.textContent = "清理大视频…";
    cleanerBtn.onclick = () => {
      if (window.Videos && typeof window.Videos.openSpaceCleaner === "function") {
        window.Videos.openSpaceCleaner(() => {
          if (box.isConnected && inSection("data")) renderStorageSlimBox(box);
        });
      }
    };

    const refreshBtn = document.createElement("button");
    refreshBtn.type = "button";
    refreshBtn.id = "refreshStorageOverviewBtn";
    refreshBtn.className = "btn ghost small";
    refreshBtn.textContent = "刷新";
    refreshBtn.onclick = () => renderStorageSlimBox(box);

    actions.append(slimAllBtn, cleanerBtn, refreshBtn);
    hero.append(stats, actions);
    box.appendChild(hero);

    const list = document.createElement("div");
    list.className = "storage-breakdown";
    const addItemRow = (label, hint, btnText, enabled, onClick, btnId) => {
      const r = document.createElement("div");
      r.className = "set-row";
      const left = document.createElement("div");
      left.className = "set-left";
      const lab = document.createElement("div");
      lab.className = "set-label";
      lab.textContent = label;
      const h = document.createElement("div");
      h.className = "set-hint";
      h.textContent = hint;
      left.append(lab, h);
      const c = document.createElement("div");
      c.className = "set-ctrl";
      const b = document.createElement("button");
      b.type = "button";
      if (btnId) b.id = btnId;
      b.className = "btn small" + (enabled ? "" : " ghost");
      b.textContent = btnText;
      b.disabled = !enabled;
      b.onclick = onClick;
      slimButtons.push(b);
      c.appendChild(b);
      r.append(left, c);
      list.appendChild(r);
    };

    const runPartialSlim = async (btn, payload, successLabel) => {
      if (btn.disabled || slimInFlight) return;
      slimInFlight = true;
      const prev = btn.textContent;
      window.lockButtonWidth?.(btn);
      const unlock = lockSlimButtons(btn);
      btn.textContent = "处理中…";
      try {
        const res = await AppApi.slimStorage(payload);
        if (!box.isConnected || !inSection("data")) return;
        if (!res || !res.ok) {
          toast((res && res.error) || "清理失败", "error");
        } else {
          const warn = Array.isArray(res.warnings) && res.warnings.length ? `（${res.warnings[0]}）` : "";
          const detail = (res.freed_bytes || 0) > 0 ? `，释放 ${fmtSize(res.freed_bytes)}` : "";
          toast(`${successLabel}${detail}${warn}`, "success");
          renderStorageSlimBox(box);
          return;
        }
      } catch (e) {
        if (box.isConnected && inSection("data")) toast("操作失败：" + ((e && e.message) || e), "error");
      } finally {
        slimInFlight = false;
        unlock();
        if (btn.isConnected) {
          btn.textContent = prev;
          window.unlockButtonWidth?.(btn);
        }
      }
    };

    addItemRow(
      "托管下载视频与音频",
      `${dl.managed_count || 0} 个文件，${fmtSize(dl.managed_bytes || 0)}（已转写 ${dl.transcribed_count || 0} 个 / ${fmtSize(dl.transcribed_bytes || 0)}）`,
      "空间清理…",
      true,
      () => {
        if (window.Videos && typeof window.Videos.openSpaceCleaner === "function") {
          window.Videos.openSpaceCleaner(() => {
            if (box.isConnected && inSection("data")) renderStorageSlimBox(box);
          });
        }
      },
      "slimOpenVideosBtn",
    );

    const mediaCacheBytes = (compat.bytes || 0) + (covers.bytes || 0);
    addItemRow(
      "预览转码与封面缓存",
      `可随时再生，转码 ${fmtSize(compat.bytes || 0)} / 封面 ${fmtSize(covers.bytes || 0)}`,
      "清理",
      mediaCacheBytes > 0,
      (ev) => runPartialSlim(ev.currentTarget, { clean_video_compat: true, clean_video_covers: true }, "预览与封面缓存已清理"),
      "slimMediaCacheBtn",
    );

    addItemRow(
      "内置浏览器缓存",
      `WebView2 网页与渲染缓存（保留登录态与设置）：${fmtSize(wv.bytes || 0)}`,
      "清理",
      (wv.bytes || 0) > 0,
      (ev) => runPartialSlim(ev.currentTarget, { clean_webview_cache: true }, "内置浏览器缓存已清理"),
      "slimWebviewCacheBtn",
    );

    addItemRow(
      "数据库空间",
      `library.db ${fmtSize(db.bytes || 0)}（可压缩碎片 ${fmtSize(db.reclaimable_bytes || 0)}）`,
      "压缩数据库",
      (db.bytes || 0) > 0,
      (ev) => runPartialSlim(ev.currentTarget, { vacuum_database: true }, "数据库已完成压缩"),
      "slimVacuumDbBtn",
    );

    addItemRow(
      "失效视频索引",
      `源文件已不存在的记录：${missingCount} 条`,
      "清理索引",
      missingCount > 0,
      (ev) => runPartialSlim(ev.currentTarget, { clean_missing_videos: true }, "失效视频索引已清理"),
      "slimMissingVideosBtn",
    );

    const recordsTotal = failedCount + emptyShellCount;
    addItemRow(
      "失败任务与空壳记录",
      `失败/取消 ${failedCount} 条，无正文空壳 ${emptyShellCount} 条`,
      "清理记录",
      recordsTotal > 0,
      (ev) => {
        const targetBtn = ev.currentTarget;
        ConfirmDelete.run({
          message: `确定清理 ${failedCount} 条失败/取消任务与 ${emptyShellCount} 条无正文空壳记录？仅移除记录，不删除有效文稿。`,
          onConfirm: () => runPartialSlim(
            targetBtn,
            { clean_failed_tasks: failedCount > 0, clean_empty_shells: emptyShellCount > 0 },
            "任务与空壳记录已清理",
          ),
        });
      },
      "slimStaleRecordsBtn",
    );

    box.appendChild(list);
  }

  function renderAutoCleanupPreview(box, res) {
    box.hidden = false;
    box.replaceChildren();
    if (!res || !res.ok) {
      box.textContent = (res && res.error) || "无法预览定时清理结果";
      return;
    }
    if (!res.enabled) {
      box.textContent = "定时清理当前尚未开启（所有天数与上限均为 0 且孤儿清理关闭）。填写任意规则后再预览。";
      return;
    }
    const modeNote = res.delete_to_recycle_bin ? "移入系统回收站" : "永久删除";
    const head = document.createElement("div");
    head.textContent = `按当前规则预计清理 ${res.total_items || 0} 项，释放 ${fmtSize(res.total_bytes || 0)}（视频与文稿将${modeNote}）：`;
    box.appendChild(head);
    const items = [
      `托管视频与音频：${res.videos?.count || 0} 个（${fmtSize(res.videos?.bytes || 0)}）`,
      `可再生缓存与日志：${res.cache?.count || 0} 个（${fmtSize(res.cache?.bytes || 0)}）`,
      `孤儿残留与过程文件：${res.orphans?.count || 0} 项（${fmtSize(res.orphans?.bytes || 0)}）`,
      `旧文稿正文：${res.documents?.count || 0} 篇（${fmtSize(res.documents?.bytes || 0)}）`,
    ];
    for (const line of items) {
      const p = document.createElement("div");
      p.textContent = "• " + line;
      box.appendChild(p);
    }
    if (res.last_run?.ran_at) {
      const foot = document.createElement("div");
      foot.className = "set-hint";
      foot.textContent = `上次执行：${fmtCleanupStamp(res.last_run.ran_at)}，释放 ${fmtSize(res.last_run.freed_bytes || 0)}`;
      box.appendChild(foot);
    }
  }

  /* ---------------- 数据 ---------------- */
  function renderReconcile(box, res, checkBtn, selection) {
    if (!box.isConnected || !inSection("data")) return;
    box.hidden = false;
    box.replaceChildren();
    if (!res?.ok) {box.textContent = res?.error || "数据自检失败，请重试"; return;}
    const fixed = (res.stale_fixed || []).length;
    const orphansOut = res.orphan_outputs || [];
    const outputPaths = new Set(orphansOut.map(item => item.path));
    const orphansDl = (res.orphan_downloads || []).filter(item => !outputPaths.has(item.path));
    if (fixed) {
      const status = document.createElement("div");
      status.className = "reconcile-ok";
      status.textContent = I18n.t("已将 {count} 条超时任务标记为可重试").replace("{count}", fixed);
      box.appendChild(status);
    }
    if (!orphansOut.length && !orphansDl.length) {
      const empty = document.createElement("div");
      empty.className = "reconcile-muted";
      empty.textContent = "未发现可清理的残留文件。";
      box.appendChild(empty);
      return;
    }
    const preset = s().residue_cleanup_default ?? "outputs";
    const list = document.createElement("div");
    list.className = "reconcile-list";
    const checks = [];
    for (const [kind, label, items] of [
      ["outputs", "转写残留", orphansOut],
      ["downloads", "下载残留", orphansDl],
    ]) {
      if (!items.length) continue;
      const group = document.createElement("fieldset");
      group.className = "reconcile-group";
      const legend = document.createElement("legend");
      legend.textContent = label;
      group.appendChild(legend);
      for (const item of items) {
        const wrap = document.createElement("label");
        wrap.className = "reconcile-item";
        const input = document.createElement("input");
        input.type = "checkbox";
        input.checked = selection ? selection[kind].has(item.path) : preset === "all" || preset === kind;
        const text = document.createElement("span");
        const name = document.createElement("span");
        name.textContent = item.name || item.path;
        name.setAttribute("data-i18n-skip", "");
        input.setAttribute("aria-label", name.textContent);
        text.appendChild(name);
        if (item.path && item.path !== name.textContent) {
          const path = document.createElement("span");
          path.className = "reconcile-path";
          path.id = "residue-path-" + checks.length;
          path.textContent = item.path;
          path.setAttribute("data-i18n-skip", "");
          input.setAttribute("aria-describedby", path.id);
          text.appendChild(path);
        }
        wrap.append(input, text);
        group.appendChild(wrap);
        checks.push({input, kind, path: item.path});
      }
      list.appendChild(group);
    }
    const toolbar = document.createElement("div");
    toolbar.className = "reconcile-toolbar";
    const all = document.createElement("button");
    all.type = "button";
    all.className = "btn ghost small";
    all.textContent = "全选";
    const none = document.createElement("button");
    none.type = "button";
    none.className = "btn ghost small";
    none.textContent = "取消全选";
    const count = document.createElement("span");
    count.className = "reconcile-muted";
    count.setAttribute("role", "status");
    if (checks.length > 1) toolbar.append(all, none);
    toolbar.appendChild(count);
    const clean = document.createElement("button");
    clean.type = "button";
    clean.className = "btn danger small reconcile-cleanup";
    clean.textContent = "清理所选";
    function updateSelection() {
      const total = checks.filter(({input}) => input.checked).length;
      all.disabled = total === checks.length;
      none.disabled = clean.disabled = total === 0;
      count.textContent = I18n.t("已选 {count} 项").replace("{count}", total);
    }
    function setChecks(checked) {
      checks.forEach(({input}) => { input.checked = checked; });
      updateSelection();
      (checked ? none : all).focus();
    }
    all.onclick = () => setChecks(true);
    none.onclick = () => setChecks(false);
    list.onchange = updateSelection;
    clean.onclick = () => {
      if (checkBtn.disabled || clean.disabled) return;
      const picked = {outputs: new Set(), downloads: new Set()};
      for (const {input, kind, path} of checks) {
        if (input.checked) picked[kind].add(path);
      }
      const outputs = [...picked.outputs], downloads = [...picked.downloads];
      ConfirmDelete.run({
        settingKey: "confirm_residue_cleanup",
        message: I18n.t("永久删除选中的 {count} 项残留？FoilPage 会在删除前重新核对文件。")
          .replace("{count}", outputs.length + downloads.length),
        onConfirm: async () => {
          if (checkBtn.disabled || !box.isConnected || !inSection("data")) return;
          checkBtn.disabled = true;
          window.lockButtonWidth?.(clean);
          all.disabled = none.disabled = clean.disabled = true;
          clean.textContent = "正在清理…";
          checks.forEach(({input}) => { input.disabled = true; });
          try {
            const result = await AppApi.cleanupOrphans(outputs, downloads);
            if (!result?.ok) throw new Error(result?.error || "清理失败，请重试");
            const removedOut = new Set(result.removed_outputs || []);
            const removedDl = new Set(result.removed_downloads || []);
            const removed = removedOut.size + removedDl.size;
            if (!removed) throw new Error("文件未被清理，请重新自检后重试");
            if (!box.isConnected || !inSection("data")) return;
            const partial = removed < outputs.length + downloads.length;
            toast(partial ? "部分文件未被清理，请重新自检后重试" : "已清理", partial ? "error" : "success");
            renderReconcile(box, {
              ...res,
              orphan_outputs: orphansOut.filter(item => !removedOut.has(item.path)),
              orphan_downloads: orphansDl.filter(item => !removedDl.has(item.path)),
            }, checkBtn, picked);
          } catch (e) {
            if (box.isConnected && inSection("data")) toast(e?.message || "清理失败，请重试", "error");
          } finally {
            checkBtn.disabled = false;
            if (clean.isConnected) {
              clean.textContent = "清理所选";
              window.unlockButtonWidth?.(clean);
              checks.forEach(({input}) => { input.disabled = false; });
              updateSelection();
            }
            if (box.isConnected && inSection("data") && document.activeElement === document.body) {
              (box.querySelector(".reconcile-cleanup:not(:disabled)") || checkBtn).focus({preventScroll: true});
            }
          }
        },
      });
    };
    box.append(toolbar, list, clean);
    updateSelection();
  }

  /* ---------------- 缓存清理 ---------------- */
  async function renderCacheBox(box) {
    box.textContent = "正在读取缓存状态…";
    let data;
    try {
      data = await AppApi.cacheStatus();
    } catch (e) {
      if (!box.isConnected || !inSection("data")) return;
      box.textContent = "无法读取缓存状态：" + (e && e.message || e);
      return;
    }
    if (!box.isConnected || !inSection("data")) return;
    if (!data || !data.ok) {
      box.textContent = (data && data.error) || "无法读取缓存状态";
      return;
    }
    box.textContent = "";
    const row = (label, bytes, hint, btnText, onClick) => {
      const r = document.createElement("div");
      r.className = "set-row";
      const left = document.createElement("div");
      left.className = "set-left";
      const lab = document.createElement("div");
      lab.className = "set-label";
      lab.textContent = label;
      const h = document.createElement("div");
      h.className = "set-hint";
      h.textContent = hint + "：" + (bytes > 0 ? fmtBytes(bytes) : "无");
      left.appendChild(lab);
      left.appendChild(h);
      const c = document.createElement("div");
      c.className = "set-ctrl";
      const b = document.createElement("button");
      b.className = "btn small" + (bytes > 0 ? "" : " ghost");
      b.textContent = btnText;
      b.disabled = bytes <= 0;
      b.onclick = onClick;
      c.appendChild(b);
      r.appendChild(left);
      r.appendChild(c);
      box.appendChild(r);
    };
    row("临时文件与日志", data.cleanable_bytes || 0,
      "转写/下载中断遗留与日志轮转备份",
      "清理", () => {
        ConfirmDelete.run({
          message: "确定清理临时缓存与轮转日志？不影响任何任务记录与文本产物。",
          onConfirm: () => AppApi.cleanupCache().then((res) => {
            if (res && res.ok) {
              toast(res.freed_bytes > 0 ? "已释放 " + fmtBytes(res.freed_bytes) : "没有可清理的缓存", "success");
              renderCacheBox(box);
            } else {
              toast((res && res.error) || "清理失败", "error");
            }
          }).catch((e) => toast("清理失败：" + (e && e.message || e), "error")),
        });
      });
    row("模型缓存", data.model_bytes || 0,
      "已下载的转写模型，删除后需重新下载",
      "全部删除", () => {
        ConfirmDelete.run({
          message: "确定删除全部模型缓存？将释放 " + fmtBytes(data.model_bytes || 0) + "，删除后需重新下载才能转写。",
          onConfirm: () => AppApi.deleteAllModels().then((res) => {
            if (res && res.ok) {
              toast("已删除 " + (res.removed || 0) + " 个模型缓存", "success");
              renderCacheBox(box);
            } else {
              toast((res && res.error) || "删除失败", "error");
            }
          }).catch((e) => toast("删除失败：" + (e && e.message || e), "error")),
        });
      });
  }

  function buildAgentControl() {
    const pane=document.createElement("div");
    const g = group("连接 Agent");
    const apiToggle = toggleEl(!!s().local_api_enabled, () => {
      return save({ local_api_enabled: !s().local_api_enabled }, false).then(async settings => {
        if (settings && inSection("control")) {
          let status;
          try { status = (await AppApi.resourceStatus(false))?.local_api_status; } catch {}
          if (inSection("control")) toast(localApiHints[status] || "本地 API 设置已保存");
        }
        return settings;
      });
    }, "local_api_enabled");
    g.appendChild(row("启用本地 API", "", apiToggle));
    const port = valueEl(String(s().local_api_port || 18765));
      g.appendChild(row("监听端口", "", port));
      const agentControls = document.createElement("div");
      agentControls.className = "row-controls";
      for (const [label, allowWrite] of [["完整 MCP", true], ["只读 MCP", false]]) {
        const button = document.createElement("button");
        button.className = "btn small"; button.textContent = label;
        button.onclick = async () => {
          button.disabled = true;
          try {
            const result = await AppApi.agentControlConfig(allowWrite);
            if (!button.isConnected || !inSection("control")) return;
            if (!result?.ok) { toast("配置读取失败", "error"); return; }
            button.disabled = false; button.focus({preventScroll:true});
            const modal = openModal("连接您的 Agent", "", '<button id="copyAgentMcp" class="btn primary" type="button">复制 MCP 配置</button><button id="closeAgentMcp" class="btn ghost" type="button">关闭</button>');
            const note = document.createElement("p");
            note.textContent = result.available ? (allowWrite ? "可管理内容、模型与转写提示词，并控制任务" : "仅查询任务、文稿与配置") : "请先安装包含 Agent 控制程序的新版 FoilPage";
            modal.querySelector(".modal-body").appendChild(note);
            const code = document.createElement("pre");
            code.style.cssText = "white-space:pre-wrap;overflow-wrap:anywhere;font-size:13px;line-height:1.6;user-select:text;";
            const json = JSON.stringify(result.configuration, null, 2);
            code.dataset.i18nSkip = "";
            code.textContent = json;
            if (result.codex_toml) {
              const format = document.createElement("select");
              format.className = "ctrl";
              format.setAttribute("aria-label", I18n.language === "en" ? "Configuration format" : "配置格式");
              format.add(new Option(I18n.language === "en" ? "General JSON" : "通用 JSON", "json"));
              format.add(new Option("Codex TOML", "toml"));
              format.onchange = () => { code.textContent = format.value === "toml" ? result.codex_toml : json; };
              modal.querySelector(".modal-body").appendChild(format);
            }
            modal.querySelector(".modal-body").appendChild(code);
            const copy = document.getElementById("copyAgentMcp"); copy.disabled = !result.available;
            copy.onclick = async () => {
              try { await navigator.clipboard.writeText(code.textContent); toast("MCP 配置已复制"); }
              catch (_) { toast("复制失败，请手动选择配置", "error"); }
            };
            document.getElementById("closeAgentMcp").onclick = closeModal;
          } catch (_) { if (button.isConnected) toast("配置读取失败", "error"); }
          finally { button.disabled = false; }
        };
        agentControls.appendChild(button);
      }
      g.appendChild(row("Agent 控制", "", agentControls));
      pane.appendChild(g);

    const activity=group("控制状态");
    activity.id="agentActivity";
    const state=valueEl("正在读取…");state.id="agentActivityState";state.setAttribute("role","status");
    activity.appendChild(row("Agent", "", state));
    const saved=valueEl("—");saved.id="agentLastSaved";activity.appendChild(row("最近保存", "", saved));
    const details=document.createElement("details");details.className="set-advanced";
    const summary=document.createElement("summary");summary.textContent="最近活动";
    const list=document.createElement("ul");list.className="agent-activity-list";list.id="agentActivityRecords";
    details.append(summary,list);activity.appendChild(details);pane.appendChild(activity);
    const stamp=value=>{const date=new Date(typeof value==="number"?value*1000:value);return Number.isFinite(date.getTime())?date.toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}):'—';};
    const refresh=async()=>{
      try{
        const result=await AppApi.agentActivity();
        if(!activity.isConnected || !inSection("control"))return;
        if(result?.ok!==true){state.textContent="暂时无法读取";return;}
        const processingEnabled=typeof result.processing_enabled==='boolean'?result.processing_enabled:result.enabled===true;
        state.textContent=processingEnabled?"Agent 模型已启用":"Agent 模型未启用";
        state.classList.toggle("is-enabled",processingEnabled);
        saved.textContent=result.last_saved_at?stamp(result.last_saved_at):"尚无保存记录";
        if(typeof result.last_revision==='string' && /^[a-f0-9]{64}$/.test(result.last_revision))saved.title="版本 "+result.last_revision.slice(0,12);
        list.replaceChildren();
        const records=Array.isArray(result.records)?result.records.slice(0,8):[];
        for(const record of records){
          if(typeof record.operation!=="string" || typeof record.ok!=="boolean")continue;
          const line=document.createElement('li'),label=document.createElement('span'),time=document.createElement('time'),resultText=document.createElement('span');
          label.textContent=record.operation.slice(0,80);time.textContent=stamp(record.at);resultText.textContent=record.ok?'完成':'未完成';resultText.className=record.ok?'':'is-error';
          line.append(label,time,resultText);list.appendChild(line);
        }
        if(!list.childElementCount){const empty=document.createElement('li');empty.className='is-empty';empty.textContent='尚无 Agent 活动';list.appendChild(empty);}
      }catch(_){if(activity.isConnected && inSection("control"))state.textContent="暂时无法读取";}
    };
    refresh();return pane;
  }

  function buildData() {
    const pane = document.createElement("div");
    let g = group("目录");
    const dataDir = s().data_dir || "";
    g.appendChild(row("数据目录", "", dirCtrl(dataDir, null, dataDir)));
    const outDir = s().output_dir || "";
    g.appendChild(row("输出目录", "", dirCtrl(outDir, "output_dir", outDir)));
    const dlDir = s().download_dir || "";
    g.appendChild(row("下载目录", "", dirCtrl(dlDir, "download_dir", dlDir)));
    const browserDl = s().browser_download_dir || "";
    g.appendChild(row("Chrome 下载目录", "", dirCtrl(browserDl, "browser_download_dir", browserDl)));
    const archiveDir = s().knowledge_archive_dir || "";
    const archiveCtrl = dirCtrl(archiveDir, "knowledge_archive_dir", archiveDir);
    if (archiveDir) {
      const clearArchive = document.createElement("button");
      clearArchive.type = "button";
      clearArchive.className = "btn ghost small";
      clearArchive.textContent = "清空";
      clearArchive.onclick = () => runControl(clearArchive, () => save({ knowledge_archive_dir: "" }), true);
      archiveCtrl.appendChild(clearArchive);
    }
    g.appendChild(row("语料归档目录", "阅读器点击「归档语料」时导出带 YAML 头信息的 Markdown 到此目录（留空则不启用）", archiveCtrl));
    const watchDir = s().auto_watch_dir || "";
    const watchCtrl = dirCtrl(watchDir, "auto_watch_dir", watchDir);
    if (watchDir) {
      const clearWatch = document.createElement("button");
      clearWatch.type = "button";
      clearWatch.className = "btn ghost small";
      clearWatch.textContent = "清空";
      clearWatch.onclick = () => runControl(clearWatch, () => save({ auto_watch_dir: "", auto_watch_enabled: false }), true);
      watchCtrl.appendChild(clearWatch);
    }
    g.appendChild(row("自动监听导入目录", "放入新音视频并写入稳定后自动导入入队（适合录屏与本地播客音频）", watchCtrl));
    const watchToggle = toggleEl(s().auto_watch_enabled === true, () => save({ auto_watch_enabled: s().auto_watch_enabled !== true }), "auto_watch_enabled");
    g.appendChild(row("启用目录自动监听转写", "每 15 秒扫描监听目录，文件大小稳定后自动加入转写队列", watchToggle));
    pane.appendChild(g);

    g = group("存储与软件瘦身");
    g.id = "storageSlimGroup";
    const useRecycle = () => s().delete_to_recycle_bin !== false;
    const invalidateAutoPreview = () => {
      const boxEl = document.getElementById("autoCleanupPreviewBox");
      if (boxEl) {
        boxEl.hidden = true;
        boxEl.replaceChildren();
      }
    };
    const recycleToggle = toggleEl(
      useRecycle(),
      async () => {
        const res = await save({ delete_to_recycle_bin: !useRecycle() });
        invalidateAutoPreview();
        return res;
      },
      useRecycle,
      false,
    );
    g.appendChild(row(
      "删除文件时优先移入回收站",
      "开启后删除托管视频与文稿会送入系统回收站便于找回；可再生缓存与临时文件始终直接清理",
      recycleToggle,
    ));
    const slimBox = document.createElement("div");
    slimBox.className = "storage-overview";
    slimBox.id = "storageSlimBox";
    g.appendChild(slimBox);
    pane.appendChild(g);
    renderStorageSlimBox(slimBox);

    const fold=(title,content)=>{
      const details=document.createElement('details');details.className='set-advanced settings-section-fold';
      const summary=document.createElement('summary');summary.textContent=title;content.querySelector('h3')?.remove();details.append(summary,content);return details;
    };
    g=group('视频读取');
    g.appendChild(row('默认目录','',dirCtrl(dlDir,null,dlDir)));
    g.appendChild(row('读取子目录','',toggleEl(s().video_scan_recursive===true,()=>save({video_scan_recursive:s().video_scan_recursive!==true}), 'video_scan_recursive')));
    const addDirectory=document.createElement('button');addDirectory.type='button';addDirectory.className='btn ghost small';addDirectory.textContent='添加目录';addDirectory.id='addVideoScanDirectory';
    const pathKey=value=>String(value).replace(/[\\/]+$/,'').replace(/\//g,'\\').toLocaleLowerCase('en-US');
    addDirectory.onclick=()=>runControl(addDirectory,async()=>{
      const accountContext=JSON.stringify([s().account_login_token,s().subscription_server_url,s().subscription_license_public_key]);
      try{
        const picked=await AppApi.pickVideoDirectory();
        if(picked?.cancelled || !inSection('data') || !addDirectory.isConnected)return;
        if(accountContext!==JSON.stringify([s().account_login_token,s().subscription_server_url,s().subscription_license_public_key]))return;
        const value=typeof picked?.path==='string'?picked.path.trim():'';
        if(picked?.ok!==true || value.length>4096 || !(/^[a-z]:[\\/]/i.test(value) || /^\/(?!\/)/.test(value)) || /^[\\/]{2}/.test(value) || value.includes('://') || /[\x00-\x1f]/.test(value))throw new Error('请选择本机绝对路径');
        const directories=Array.isArray(s().video_scan_directories)?s().video_scan_directories:[];
        if([dlDir,...directories].some(path=>path && pathKey(path)===pathKey(value))){toast('此目录已在读取范围内');return;}
        if(directories.length>=20)throw new Error('最多添加 20 个目录');
        return await save({video_scan_directories:[...directories,value]});
      }catch(error){if(addDirectory.isConnected && inSection('data'))toast(error.message||'目录添加失败','error');}
    },true);
    g.appendChild(row('额外目录','',addDirectory));
    const directoryList=document.createElement('ul');directoryList.className='scan-directory-list';directoryList.id='videoScanDirectories';
    for(const value of Array.isArray(s().video_scan_directories)?s().video_scan_directories:[]){
      const item=document.createElement('li'),path=document.createElement('span'),remove=document.createElement('button');
      path.className='path-text';path.textContent=value;path.title=value;
      remove.type='button';remove.className='btn ghost small';remove.textContent='移除';remove.setAttribute('aria-label','移除目录 '+value);
      remove.onclick=()=>runControl(remove,()=>save({video_scan_directories:(s().video_scan_directories||[]).filter(path=>path!==value)}),true);
      item.append(path,remove);directoryList.appendChild(item);
    }
    if(!directoryList.childElementCount){const empty=document.createElement('li');empty.className='scan-directory-empty';empty.textContent='仅读取默认下载目录';directoryList.appendChild(empty);}
    g.appendChild(directoryList);pane.appendChild(fold('视频读取',g));

    g=group('失败记录清理');
    const retentionDays=inputEl(String(s().failed_task_retention_days??0),value=>{
      const number=Number(value);if(!value.trim() || !Number.isSafeInteger(number) || number<0 || number>3650){toast('保留天数需为 0–3650 的整数','error');return false;}
      return save({failed_task_retention_days:number});
    },{number:true});retentionDays.min='0';retentionDays.max='3650';retentionDays.step='1';
    const cleanupHours=inputEl(String(s().failed_task_cleanup_interval_hours??24),value=>{
      const number=Number(value);if(!value.trim() || !Number.isSafeInteger(number) || number<1 || number>720){toast('检查间隔需为 1–720 的整数小时','error');return false;}
      return save({failed_task_cleanup_interval_hours:number});
    },{number:true});cleanupHours.min='1';cleanupHours.max='720';cleanupHours.step='1';
    g.appendChild(row('保留天数','0 为关闭；只清理无正文、无文件的空失败记录',retentionDays));
    g.appendChild(row('检查间隔（小时）','',cleanupHours));pane.appendChild(fold('失败记录清理',g));

    g = group("定时清理旧文件");
    const saveAutoRule = async (patch) => {
      const res = await save(patch);
      invalidateAutoPreview();
      return res;
    };
    const autoVideosDays = inputEl(String(s().auto_clean_videos_days ?? 0), (value) => {
      const n = Number(value);
      if (!value.trim() || !Number.isSafeInteger(n) || n < 0 || n > 3650) {
        toast("旧下载视频保留天数需为 0–3650 的整数", "error");
        return false;
      }
      return saveAutoRule({ auto_clean_videos_days: n });
    }, { number: true });
    autoVideosDays.min = "0"; autoVideosDays.max = "3650"; autoVideosDays.step = "1";
    g.appendChild(row(
      "旧下载视频保留天数",
      "0 为关闭；仅清理 FoilPage 下载目录中的托管视频与音频，绝不触碰手动导入的外部文件",
      autoVideosDays,
    ));

    const autoVideosScope = selectEl(s().auto_clean_videos_scope || "transcribed_only", [
      { value: "transcribed_only", label: "仅已转写完成（保留文稿，默认）" },
      { value: "all_managed", label: "全部托管下载文件" },
    ], (value) => saveAutoRule({ auto_clean_videos_scope: value }), "auto_clean_videos_scope");
    g.appendChild(row("视频自动清理范围", "推荐保持默认，仅在文稿已留存后回收原视频", autoVideosScope));

    const autoMaxGib = inputEl(String(s().auto_clean_downloads_max_gib ?? 0), (value) => {
      const n = Number(value);
      if (!value.trim() || !Number.isFinite(n) || n < 0 || n > 4096) {
        toast("下载目录容量上限需为 0–4096 的数值（GiB）", "error");
        return false;
      }
      return saveAutoRule({ auto_clean_downloads_max_gib: n });
    }, { number: true });
    autoMaxGib.min = "0"; autoMaxGib.max = "4096"; autoMaxGib.step = "1";
    g.appendChild(row(
      "下载目录容量上限（GiB）",
      "0 为不限；超出上限时按最旧优先清理符合范围的托管下载",
      autoMaxGib,
    ));

    const autoCacheDays = inputEl(String(s().auto_clean_cache_days ?? 0), (value) => {
      const n = Number(value);
      if (!value.trim() || !Number.isSafeInteger(n) || n < 0 || n > 365) {
        toast("可再生缓存保留天数需为 0–365 的整数", "error");
        return false;
      }
      return saveAutoRule({ auto_clean_cache_days: n });
    }, { number: true });
    autoCacheDays.min = "0"; autoCacheDays.max = "365"; autoCacheDays.step = "1";
    g.appendChild(row(
      "可再生缓存保留天数",
      "0 为关闭；定时清理超过天数的预览转码、封面、临时文件与轮转日志",
      autoCacheDays,
    ));

    const orphansEnabled = () => s().auto_clean_orphans_enabled === true;
    const autoOrphansToggle = toggleEl(
      orphansEnabled(),
      () => saveAutoRule({ auto_clean_orphans_enabled: !orphansEnabled() }),
      orphansEnabled,
      false,
    );
    g.appendChild(row(
      "自动清理孤儿残留与过程文件",
      "清理无对应任务的孤立输出目录与中断下载残留，保留有效文稿",
      autoOrphansToggle,
    ));

    const autoDocsDays = inputEl(String(s().auto_clean_documents_days ?? 0), (value) => {
      const n = Number(value);
      if (!value.trim() || !Number.isSafeInteger(n) || n < 0 || n > 3650) {
        toast("旧文稿保留天数需为 0–3650 的整数", "error");
        return false;
      }
      return saveAutoRule({ auto_clean_documents_days: n });
    }, { number: true });
    autoDocsDays.min = "0"; autoDocsDays.max = "3650"; autoDocsDays.step = "1";
    g.appendChild(row(
      "旧文稿正文保留天数",
      "0 为关闭（默认不自动删文稿）；开启后仅清理超过天数的旧文稿正文并遵循回收站设置",
      autoDocsDays,
    ));

    const autoInterval = inputEl(String(s().auto_cleanup_interval_hours ?? 24), (value) => {
      const n = Number(value);
      if (!value.trim() || !Number.isSafeInteger(n) || n < 1 || n > 720) {
        toast("自动清理间隔需为 1–720 的整数小时", "error");
        return false;
      }
      return saveAutoRule({ auto_cleanup_interval_hours: n });
    }, { number: true });
    autoInterval.min = "1"; autoInterval.max = "720"; autoInterval.step = "1";
    g.appendChild(row("自动清理间隔（小时）", "后台定时巡检周期，支持 1–720 小时", autoInterval));

    const previewBox = document.createElement("div");
    previewBox.className = "cleanup-preview-box";
    previewBox.id = "autoCleanupPreviewBox";
    previewBox.hidden = true;

    const previewBtn = document.createElement("button");
    previewBtn.type = "button";
    previewBtn.id = "previewAutoCleanupBtn";
    previewBtn.className = "btn small";
    previewBtn.textContent = "预览本次将清理";
    previewBtn.onclick = async () => {
      if (previewBtn.disabled) return;
      window.lockButtonWidth?.(previewBtn);
      previewBtn.disabled = true;
      previewBtn.textContent = "正在计算…";
      try {
        const res = await AppApi.autoCleanupPreview();
        if (!previewBox.isConnected || !inSection("data")) return;
        renderAutoCleanupPreview(previewBox, res);
      } catch (e) {
        if (previewBox.isConnected && inSection("data")) {
          previewBox.hidden = false;
          previewBox.textContent = "预览失败：" + ((e && e.message) || e);
        }
      } finally {
        if (previewBtn.isConnected) {
          previewBtn.disabled = false;
          previewBtn.textContent = "预览本次将清理";
          window.unlockButtonWidth?.(previewBtn);
        }
      }
    };

    const runNowBtn = document.createElement("button");
    runNowBtn.type = "button";
    runNowBtn.id = "runAutoCleanupNowBtn";
    runNowBtn.className = "btn danger small";
    runNowBtn.textContent = "立即执行一次";
    runNowBtn.onclick = () => {
      ConfirmDelete.run({
        message: "确定立即按当前规则执行一次定时清理？托管视频与文稿将遵循回收站设置，外部导入文件不会被触碰。",
        onConfirm: async () => {
          if (runNowBtn.disabled) return;
          window.lockButtonWidth?.(runNowBtn);
          runNowBtn.disabled = true;
          runNowBtn.textContent = "正在清理…";
          try {
            const res = await AppApi.runAutoCleanupNow();
            if (!previewBox.isConnected || !inSection("data")) return;
            if (!res || !res.ok) {
              toast((res && res.error) || "执行失败", "error");
            } else if (!res.enabled) {
              toast("定时清理尚未开启，请先配置至少一条清理规则", "info");
            } else {
              const parts = [];
              if (res.removed_videos) parts.push(`${res.removed_videos} 个视频`);
              if (res.removed_cache_files) parts.push(`${res.removed_cache_files} 个缓存`);
              if (res.removed_orphans) parts.push(`${res.removed_orphans} 项残留`);
              if (res.removed_documents) parts.push(`${res.removed_documents} 篇文稿`);
              const failed = Number(res.failed_count) || 0;
              const freed = Number(res.freed_bytes) || 0;
              const recycledBytes = Number(res.recycled_bytes) || 0;
              const spaceNote = freed > 0
                ? `，释放 ${fmtSize(freed)}`
                : recycledBytes > 0 ? `，约 ${fmtSize(recycledBytes)} 已移入回收站` : "";
              if (parts.length) {
                toast(
                  failed > 0
                    ? `已清理 ${parts.join("、")}${spaceNote}，另有 ${failed} 项未能移入回收站已保留`
                    : `已清理 ${parts.join("、")}${spaceNote}`,
                  failed > 0 ? "info" : "success",
                );
              } else if (failed > 0) {
                toast(`${failed} 项旧文件未能移入回收站，已保留原文件`, "error");
              } else {
                toast("当前没有符合清理条件的旧文件", "success");
              }
              renderStorageSlimBox(slimBox);
              const nextPreview = await AppApi.autoCleanupPreview().catch(() => null);
              if (nextPreview && previewBox.isConnected && inSection("data")) {
                renderAutoCleanupPreview(previewBox, nextPreview);
              }
            }
          } catch (e) {
            if (previewBox.isConnected && inSection("data")) toast("执行失败：" + ((e && e.message) || e), "error");
          } finally {
            if (runNowBtn.isConnected) {
              runNowBtn.disabled = false;
              runNowBtn.textContent = "立即执行一次";
              window.unlockButtonWidth?.(runNowBtn);
            }
          }
        },
      });
    };

    const cleanupActions = document.createElement("div");
    cleanupActions.className = "cleanup-preview-actions";
    cleanupActions.append(previewBtn, runNowBtn);
    g.append(cleanupActions, previewBox);
    const autoFold = fold("定时清理旧文件", g);
    autoFold.id = "autoCleanupFold";
    pane.appendChild(autoFold);

    g = group("下载");
    const dlQuality = selectEl(s().download_quality || "best-available", [
      { value: "best-available", label: "原画最高（YouTube 开放 2K/4K）" },
      { value: "1080p", label: "1080p 优先（MP4 兼容）" },
      { value: "720p", label: "720p 省流" },
      { value: "480p", label: "480p 轻量" },
      { value: "audio-only", label: "仅下载音频" },
    ], (value) => save({ download_quality: value }), "download_quality");
    g.appendChild(row("默认下载画质", "按平台可用档位向下就近匹配；B 站未登录上限常为 480p/720p，抖音按页面可用流保存；浏览器扩展一键下载同步遵循此项", dlQuality));
    const dlCovers = toggleEl(s().download_covers !== false, () => save({ download_covers: s().download_covers === false }), "download_covers");
    g.appendChild(row("下载封面", "下载视频时同步保存平台封面，任务列表与详情显示缩略图；封面获取失败不影响下载", dlCovers));
    const combingPolicy = selectEl(s().video_combing_policy || "auto_repair", [
      { value: "auto_repair", label: "检出硬伤时自动导出修复副本（横纹/HDR/音频）" },
      { value: "detect_only", label: "仅自动检测并提示（播放器可一键修复）" },
      { value: "manual", label: "仅手动触发（关闭自动检测）" },
    ], (value) => save({ video_combing_policy: value }), "video_combing_policy");
    g.appendChild(row("视频画质体检与修复", "下载或导入视频后自动检测横纹、HDR 泛白、黑边与单声道/音量过小；正常视频跳过无损耗，自动导出仅针对确定性硬伤并始终保留原片", combingPolicy));
    const rate = inputEl(String(s().download_rate_limit_kib ?? 0), (v) => {
      const n = Number(v);
      if (!Number.isInteger(n) || n < 0) { toast("限速需为非负整数", "error"); return false; }
      return save({ download_rate_limit_kib: n });
    }, { number: true });
    g.appendChild(row("下载限速（KiB/s）", "", rate));
    const pendingTimeout = inputEl(String(s().download_pending_timeout_minutes ?? 120), (v) => {
      const n = Number(v);
      if (!Number.isInteger(n) || n < 5 || n > 1440) { toast("悬挂时限需为 5–1440 的整数分钟", "error"); return false; }
      return save({ download_pending_timeout_minutes: n });
    }, { number: true });
    pendingTimeout.min = "5"; pendingTimeout.max = "1440"; pendingTimeout.step = "1";
    g.appendChild(row("等待浏览器超时（分钟）", "默认等待 120 分钟，超时后任务标记为失败，可重试。视频地址可能更早失效。", pendingTimeout));
    const free = inputEl(String(s().download_min_free_gib ?? 5), (v) => {
      const n = parseFloat(v);
      if (isNaN(n) || n < 0) { toast("数值无效", "error"); return false; }
      return save({ download_min_free_gib: n });
    }, { number: true });
    g.appendChild(row("最低空闲空间（GiB）", "", free));
    const proxyPolicy = selectEl(s().download_proxy_policy || "auto", [
      { value: "auto", label: "自动（国内直连，境外走系统代理）" },
      { value: "direct", label: "全部直连（忽略系统代理）" },
      { value: "system", label: "全部走系统代理" },
      { value: "custom", label: "自定义代理（全部走指定地址）" },
    ], (value) => save({ download_proxy_policy: value }).then((settings) => {
      if (settings && inSection("data")) render();
      return settings;
    }), "download_proxy_policy");
    g.appendChild(row("网络策略", "B 站/抖音直连最稳（VPN 用户常见 412/无法解析的根因）；YouTube 等境外内容需要代理时可切换", proxyPolicy));
    const proxyUrl = inputEl(String(s().download_proxy_url ?? ""), (v) => {
      const value = v.trim();
      if (!value) return save({ download_proxy_url: "" });
      if (value.length > 512 || !/^(?:http|https|socks4|socks5|socks5h):\/\/.+/i.test(value)) {
        toast("代理地址需形如 http://127.0.0.1:7890 或 socks5://host:1080", "error");
        return false;
      }
      return save({ download_proxy_url: value });
    });
    proxyUrl.placeholder = "http://127.0.0.1:7890（仅「自定义代理」模式使用）";
    g.appendChild(row("代理地址", "SOCKS 仅对 yt-dlp 通道生效；抖音 CDN 直提通道会自动直连", proxyUrl));
    pane.appendChild(g);

    g = group("队列节奏");
    const poll = inputEl(String(s().poll_seconds ?? 2), (v) => {
      const n = parseFloat(v);
      if (isNaN(n) || n < 0.5 || n > 60) { toast("轮询间隔需在 0.5-60 秒", "error"); return false; }
      return save({ poll_seconds: n });
    }, { number: true });
    g.appendChild(row("轮询间隔（秒）", "", poll));
    const heartbeat = inputEl(String(s().heartbeat_seconds ?? 5), (v) => {
      const n = parseFloat(v);
      if (isNaN(n) || n < 1) { toast("心跳间隔需至少 1 秒", "error"); return false; }
      return save({ heartbeat_seconds: n });
    }, { number: true });
    g.appendChild(row("心跳间隔（秒）", "", heartbeat));
    const lease = inputEl(String(s().lease_timeout_seconds ?? 300), (v) => {
      const n = parseFloat(v);
      if (isNaN(n) || n < 10) { toast("租约超时需至少 10 秒", "error"); return false; }
      return save({ lease_timeout_seconds: n });
    }, { number: true });
    g.appendChild(row("租约超时（秒）", "", lease));
    pane.appendChild(g);

      g = group("数据自检与备份");
      const preset = selectEl(s().residue_cleanup_default ?? "outputs", [
        {value: "outputs", label: "转写残留"},
        {value: "downloads", label: "下载残留"},
        {value: "all", label: "两类残留"},
        {value: "none", label: "不预选"},
      ], value => save({residue_cleanup_default: value}), "residue_cleanup_default");
      g.appendChild(row("默认勾选范围", "每次数据自检后预选符合范围的项目，可在清理前调整。", preset));
      const shouldConfirm = () => s().confirm_residue_cleanup !== false;
      const confirmation = toggleEl(shouldConfirm(), () => save({confirm_residue_cleanup: !shouldConfirm()}),
        shouldConfirm, false);
      g.appendChild(row("清理残留前确认", "关闭后，点击「清理所选」直接清理已勾选的项目。", confirmation));
      const resultBox = document.createElement("div");
      resultBox.className = "reconcile-box";
      resultBox.hidden = true;
      const checkBtn = document.createElement("button");
      checkBtn.type = "button";
      checkBtn.className = "btn small";
      checkBtn.textContent = "运行数据自检";
      checkBtn.onclick = () => {
        if (checkBtn.disabled) return;
        window.lockButtonWidth?.(checkBtn);
        checkBtn.disabled = true;
        resultBox.hidden = true;
        checkBtn.textContent = "自检中…";
        AppApi.dataReconcile().then((res) => {
          if (!resultBox.isConnected || !inSection("data")) return;
          renderReconcile(resultBox, res || {}, checkBtn);
          toast(res && res.ok ? "自检完成" : "自检失败", res && res.ok ? "info" : "error");
        }).catch((e) => {
          if (!resultBox.isConnected || !inSection("data")) return;
          renderReconcile(resultBox, {ok: false}, checkBtn);
          toast("自检失败：" + (e && e.message || e), "error");
        })
          .finally(() => {
            if (checkBtn.isConnected) {
              checkBtn.disabled = false;
              checkBtn.textContent = "运行数据自检";
              window.unlockButtonWidth?.(checkBtn);
            }
          });
      };
      const checkWrap = document.createElement("div");
      checkWrap.className = "settings-data-check";
      checkWrap.appendChild(checkBtn);
      g.append(checkWrap, resultBox);

      const backupBtn = document.createElement("button");
      backupBtn.type = "button";
      backupBtn.className = "btn small";
      backupBtn.textContent = "导出文稿备份";
      backupBtn.onclick = async () => {
        if (backupBtn.disabled) return;
        backupBtn.disabled = true;
        try {
          const stamp = new Date().toISOString().slice(0, 10);
          const picked = await AppApi.pickSaveFile("FoilPage-Documents-" + stamp + ".zip");
          if (!picked || !picked.ok || picked.cancelled) return;
          const r = await AppApi.exportBackup(picked.path);
          if (!r) return;
          toast(r.ok ? "文稿备份已导出：" + r.path : r.error || "导出失败", r.ok ? "success" : "error");
        } catch (e) {
          toast("导出失败：" + (e && e.message || e), "error");
        } finally {
          if (backupBtn.isConnected) backupBtn.disabled = false;
        }
      };

      const importBtn = document.createElement("button");
      importBtn.type = "button";
      importBtn.className = "btn small";
      importBtn.textContent = "导入文稿备份";
      importBtn.onclick = async () => {
        if (importBtn.disabled) return;
        importBtn.disabled = true;
        try {
          const r = await AppApi.pickOpenFile();
          if (!importBtn.isConnected || !inSection("data") || r?.cancelled) return;
          if (!r?.ok || !r.path) { toast(r?.error || "导入失败", "error"); return; }
          importBtn.disabled = false;
          importBtn.focus({preventScroll:true});
          const accepted = await confirmTransfer("导入文稿备份", r.path,
            "导入文稿备份会覆盖当前文稿、设置与任务库，导入前会自动备份现状。备份不包含视频文件。确定继续？",
            "导入备份", true);
          if (!accepted || !importBtn.isConnected || !inSection("data")) return;
          importBtn.disabled = true;
          const res = await AppApi.importBackup(r.path);
          if (res?.ok) toast(res.message || "导入完成，请重启 FoilPage", "success");
          else toast(res?.error || "导入失败", "error");
        } catch (e) {
          toast("导入失败：" + (e && e.message || e), "error");
        } finally {
          if (importBtn.isConnected) importBtn.disabled = false;
        }
      };

      const diagBtn = document.createElement("button");
      diagBtn.className = "btn small";
      diagBtn.textContent = "导出诊断包";
      diagBtn.type="button";
      diagBtn.onclick = async () => {
        if(diagBtn.disabled)return;
        window.lockButtonWidth?.(diagBtn);
        diagBtn.disabled=true;diagBtn.textContent="正在导出…";
        const owner=section;
        try {
          const stamp=new Date().toISOString().slice(0,10);
          const picked=await AppApi.pickSaveFile("FoilPage-Diagnostics-"+stamp+".zip");
          if(!picked?.ok || picked.cancelled)return;
          const result=await AppApi.exportDiagnostics(picked.path);
          if(inSection(owner) && diagBtn.isConnected)toast(result?.ok?"诊断包已导出":result?.error||"导出失败",result?.ok?"success":"error");
        }catch(_){if(inSection(owner) && diagBtn.isConnected)toast("诊断包导出失败，请重试","error");}
        finally {
          if (diagBtn.isConnected) {
            diagBtn.disabled=false;
            diagBtn.textContent="导出诊断包";
            window.unlockButtonWidth?.(diagBtn);
          }
        }
      };

      const actions = document.createElement("div");
      actions.className = "settings-data-actions";
      actions.appendChild(backupBtn);
      actions.appendChild(importBtn);
      actions.appendChild(diagBtn);
      g.appendChild(actions);
      pane.appendChild(g);

      g = group("缓存清理");
      const cacheHint = document.createElement("div");
      cacheHint.className = "set-hint";
      cacheHint.textContent = "清理转写/下载中断遗留的临时文件与轮转日志（正常使用可随时清理）；模型缓存为已下载的完整模型，删除后需重新下载。";
      g.appendChild(cacheHint);
      const cacheBox = document.createElement("div");
      cacheBox.className = "cache-box";
      g.appendChild(cacheBox);
      pane.appendChild(g);
      renderCacheBox(cacheBox);
      [...pane.querySelectorAll(':scope > .set-group')].forEach(section=>{
        const title=section.querySelector('h3');
        if(!['队列节奏','缓存清理'].includes(title?.textContent))return;
        const details=document.createElement('details');details.className='set-advanced settings-section-fold';
        const summary=document.createElement('summary');summary.textContent=title.textContent;title.remove();
        section.before(details);details.append(summary,section);
      });
      return pane;
    }

  /* ---------------- 启动 ---------------- */
  function buildStartup() {
    const pane = document.createElement("div");
    const g = group("启动与托盘");
    const launchToggle = toggleEl(!!s().launch_at_startup, () => {
      const next = !s().launch_at_startup;
      return AppApi.setLaunchAtStartup(next).then((settings) => {
        if (!settings || settings.ok === false || typeof settings.launch_at_startup !== "boolean") throw new Error(settings?.error || "未收到保存确认");
        AppState.settings = {...AppState.settings, launch_at_startup:settings.launch_at_startup};
        window.AccountAccess?.sync();
        if (inSection("startup") && pane.isConnected) toast(settings.launch_at_startup ? "已注册开机自启" : "已取消开机自启");
        return settings;
      }).catch((e) => {if (inSection("startup") && pane.isConnected) toast("操作失败：" + (e && e.message || e), "error");});
    }, "launch_at_startup");
    g.appendChild(row("开机静默启动", "", launchToggle));
    const repair = document.createElement('button');
    repair.type = 'button';
    repair.id = 'repairStartup';
    repair.className = 'btn ghost small';
    repair.textContent = '重新注册';
    const mismatch = row('开机启动项未匹配', '启动项缺失或仍指向其他路径，登录 Windows 后可能无法自动接收任务。', repair);
    mismatch.hidden = true;
    g.append(mismatch);
    repair.onclick = async () => {
      if (repair.disabled || launchToggle.disabled || !s().launch_at_startup || !active()) return;
      launchToggle.disabled = repair.disabled = true;
      try {
        const result = await AppApi.setLaunchAtStartup(true);
        if (result?.ok === false || result?.launch_at_startup !== true) throw new Error(result?.error || '未收到保存确认');
        await refreshLiveResourceStatus(false);
        if (active() && mismatch.hidden && mismatch.dataset.confirmed === 'true') toast('已注册开机自启');
      } catch (e) {
        if (active()) toast('操作失败：' + (e?.message || e), 'error');
      } finally {
        launchToggle.disabled = repair.disabled = false;
      }
    };
    const trayToggle = toggleEl(!!s().close_to_tray, () => save({ close_to_tray: !s().close_to_tray }), "close_to_tray");
    g.appendChild(row("关闭窗口后驻留托盘", "", trayToggle));
    const notifySubRows = [];
    const syncNotifySubRows = () => {
      const masterOn = s().task_notifications !== false;
      notifySubRows.forEach((r) => {
        r.style.display = masterOn ? "" : "none";
      });
    };
    const notifyToggle = toggleEl(s().task_notifications !== false, async () => {
      const saved = await save({ task_notifications: s().task_notifications === false });
      syncNotifySubRows();
      return saved;
    }, "task_notifications");
    notifyToggle.syncConfirmedDisplay = syncNotifySubRows;
    g.appendChild(row("任务完成通知", "系统桌面通知与提示音总开关，关闭后仍在应用内显示结果", notifyToggle));
    const notifyDlToggle = toggleEl(s().notify_on_download_complete !== false, () => save({ notify_on_download_complete: s().notify_on_download_complete === false }), "notify_on_download_complete");
    const notifyDlRow = row("下载完成系统提醒", "关闭后下载结束不再单独弹系统通知，适合开启下载后自动转写时减噪", notifyDlToggle);
    notifyDlRow.classList.add("set-row-sub");
    notifySubRows.push(notifyDlRow);
    g.appendChild(notifyDlRow);
    const notifyTrToggle = toggleEl(s().notify_on_transcribe_complete !== false, () => save({ notify_on_transcribe_complete: s().notify_on_transcribe_complete === false }), "notify_on_transcribe_complete");
    const notifyTrRow = row("转写完成系统提醒", "语音转写与 AI 整理完成或失败时发送系统通知", notifyTrToggle);
    notifyTrRow.classList.add("set-row-sub");
    notifySubRows.push(notifyTrRow);
    g.appendChild(notifyTrRow);
    const notifyPpToggle = toggleEl(s().notify_on_postprocess_complete !== false, () => save({ notify_on_postprocess_complete: s().notify_on_postprocess_complete === false }), "notify_on_postprocess_complete");
    const notifyPpRow = row("二次改写、翻译与核验提醒", "AI 提炼改写、翻译与转写核验完成或失败时发送系统通知", notifyPpToggle);
    notifyPpRow.classList.add("set-row-sub");
    notifySubRows.push(notifyPpRow);
    g.appendChild(notifyPpRow);
    syncNotifySubRows();
    /* 提示音（1.3.12）：预设音频组 + 自定义 WAV */
    const SOUND_PACKS = [
      { value: "system", label: "系统提示音" },
      { value: "silent", label: "无声" },
      { value: "crisp", label: "清脆（短促双音）" },
      { value: "soft", label: "柔和（慢包络）" },
      { value: "deep", label: "低沉（厚重）" },
      { value: "custom", label: "自定义音频（WAV）" },
    ];
    const knownPack = (value) => SOUND_PACKS.some((option) => option.value === value);
    const currentPack = () => (knownPack(s().notification_sound_pack) ? s().notification_sound_pack : "system");
    const customSoundRows = [];
    const refreshCustomSoundRows = () => {
      const show = currentPack() === "custom";
      customSoundRows.forEach((r) => { r.style.display = show ? "" : "none"; });
    };
    async function previewSound(kind, pack, path) {
      try {
        const result = await AppApi.previewNotificationSound(kind, pack, path);
        if (!result?.ok) throw new Error(result?.error || "试听失败");
        return result;
      } catch (error) {
        if (inSection("startup") && pane.isConnected) toast(error.message || "试听失败", "error");
        return false;
      }
    }
    const soundPathCtrl = (kind, hint) => {
      const key = "notification_sound_" + kind + "_path";
      const wrap = document.createElement("div");
      wrap.style.cssText = "display:flex;align-items:center;gap:10px;flex:1;min-width:0;justify-content:flex-end;";
      const box = document.createElement("div");
      box.className = "path-box";
      const txt = document.createElement("span");
      const playBtn = document.createElement("button");
      const showPath = () => {
        const value = String(s()[key] || "");
        txt.className = "path-text" + (value ? "" : " is-empty");
        txt.textContent = value || "未选择";
        txt.title = value;
        playBtn.disabled = !value;
      };
      showPath();
      box.appendChild(txt);
      wrap.appendChild(box);
      const pickBtn = document.createElement("button");
      pickBtn.className = "btn ghost small";
      pickBtn.textContent = "选择";
      pickBtn.setAttribute("aria-label", kind === "success" ? "选择成功提示音" : "选择失败提示音");
      pickBtn.onclick = () => runControl(pickBtn, async () => {
        const owner = section;
        try {
          const res = await AppApi.pickNotificationSound(kind);
          if (res?.cancelled) return;
          if (!res?.ok || typeof res.settings?.[key] !== "string" || !res.settings[key]) throw new Error(res?.error || "选择失败");
          AppState.settings = {...AppState.settings, [key]: res.settings[key]};
          showPath();
          if (inSection(owner) && wrap.isConnected) {
            toast("提示音已更新");
            await previewSound(kind, "custom", res.settings[key]);
          }
          return res;
        } catch (error) { if (inSection(owner) && wrap.isConnected) toast(error.message || "选择失败", "error"); }
      }, true);
      wrap.appendChild(pickBtn);
      playBtn.className = "btn ghost small";
      playBtn.textContent = "试听";
      playBtn.setAttribute("aria-label", kind === "success" ? "试听成功提示音" : "试听失败提示音");
      playBtn.onclick = () => runControl(playBtn, () => previewSound(kind, "custom", String(s()[key] || "")));
      pickBtn.syncConfirmedDisplay = showPath;
      wrap.appendChild(playBtn);
      return row(kind === "success" ? "成功提示音" : "失败提示音", hint, wrap);
    };
    customSoundRows.push(soundPathCtrl("success", "任务完成时播放的 WAV 文件"));
    customSoundRows.push(soundPathCtrl("error", "任务失败时播放的 WAV 文件"));
    const packSelect = selectEl(currentPack(), SOUND_PACKS, async (v) => {
      const saved = await save({notification_sound_pack: v});
      if (saved && inSection("startup") && pane.isConnected && v !== "custom" && v !== "silent") {
        await previewSound("success", saved.notification_sound_pack, "");
      }
      return saved;
    }, "notification_sound_pack");
    packSelect.syncConfirmedDisplay = refreshCustomSoundRows;
    g.appendChild(row("提示音", "任务终态时播放；预设组或自定义 WAV 文件", packSelect));
    customSoundRows.forEach((r) => g.appendChild(r));
    refreshCustomSoundRows();
    const notifyTest = document.createElement("button");
    notifyTest.className = "btn ghost small";
    notifyTest.textContent = "测试通知";
    notifyTest.onclick = () => runControl(notifyTest, async () => {
      try {const res = await AppApi.systemNotify("FoilPage（通知测试）", "完成下载或转写时，会在这里提醒你。");
        if (inSection("startup") && pane.isConnected) toast(res?.ok ? "已发送，若未显示请检查 Windows 通知设置" : "系统通知暂不可用", res?.ok ? "" : "error"); return res?.ok ? res : undefined;
      } catch (_) {if (inSection("startup") && pane.isConnected) toast("系统通知暂不可用", "error");}
    });
    g.appendChild(row("通知检查", "Windows 免打扰可能隐藏系统提醒", notifyTest));
    const autoStart = toggleEl(!!s().worker_auto_start, () => save({ worker_auto_start: !s().worker_auto_start }), "worker_auto_start");
    g.appendChild(row("启动应用时运行 Worker", "", autoStart));
    const autoRestart = toggleEl(!!s().worker_auto_restart, () => save({ worker_auto_restart: !s().worker_auto_restart }), "worker_auto_restart");
    g.appendChild(row("自动恢复转写服务", "", autoRestart));
    pane.appendChild(g);

    const rg = group("本地服务与资源收束");
    const statusControls = document.createElement("div");
    statusControls.className = "row-controls resource-curb-actions";
    const statusLabel = document.createElement("span");
    statusLabel.className = "set-value resource-curb-status";
    statusLabel.id = "resourceCurbLabel";
    statusLabel.setAttribute("role", "status");
    const curbNowBtn = document.createElement("button");
    curbNowBtn.type = "button";
    curbNowBtn.id = "resourceCurbNowBtn";
    curbNowBtn.className = "btn ghost small";
    curbNowBtn.textContent = "立即收束";
    const wakeBtn = document.createElement("button");
    wakeBtn.type = "button";
    wakeBtn.id = "resourceWakeBtn";
    wakeBtn.className = "btn ghost small";
    wakeBtn.textContent = "恢复服务";
    statusControls.append(statusLabel, curbNowBtn, wakeBtn);

    const statusRow = row("资源状态", "正在读取…", statusControls);
    const statusSummary = statusRow.querySelector(".set-hint");
    statusSummary.id = "resourceCurbSummary";
    rg.appendChild(statusRow);

    const apiStatus = valueEl("正在检测");
    apiStatus.id = "localApiStatus";
    apiStatus.classList.add("resource-curb-status");
    apiStatus.setAttribute("role", "status");
    rg.appendChild(row("本地连接服务", "接收浏览器扩展提交的任务", apiStatus));

    const IDLE_OPTIONS = [
      { value: "0", label: "不自动收束" },
      { value: "5", label: "5 分钟" },
      { value: "10", label: "10 分钟" },
      { value: "15", label: "15 分钟（推荐）" },
      { value: "30", label: "30 分钟" },
      { value: "60", label: "60 分钟" },
      { value: "120", label: "2 小时" },
    ];
    const currentIdleMinutes = Number.isInteger(s().idle_curb_minutes) ? s().idle_curb_minutes : 15;
    const idleOptions = IDLE_OPTIONS.some(opt => opt.value === String(currentIdleMinutes))
      ? IDLE_OPTIONS
      : [...IDLE_OPTIONS, { value: String(currentIdleMinutes), label: `${currentIdleMinutes} 分钟` }];
    const history = group("休眠与下载设置记录");
    history.id = "resourceSettingsHistory";
    history.hidden = true;
    const recent = document.createElement("ol");
    const earlier = document.createElement("details");
    earlier.className = "set-advanced";
    const earlierTitle = document.createElement("summary");
    earlierTitle.textContent = "更早记录";
    const older = document.createElement("ol");
    earlier.append(earlierTitle, older);
    history.append(recent, earlier);
    startupPollCleanup?.();
    startupPollCleanup = null;
    let requestId = 0, pollTimer = null, historyPending = false;
    const active = () => inSection("startup") && pane.isConnected;
    const refreshLiveResourceStatus = async (includeHistory = true) => {
      if (typeof AppApi.resourceStatus !== "function" || !active()) return;
      clearTimeout(pollTimer); pollTimer = null;
      const ticket = ++requestId, previous = AppState.resources;
      try {
        if (!includeHistory && document.hidden) return;
        historyPending ||= includeHistory;
        const res = await AppApi.resourceStatus(historyPending);
        if (ticket !== requestId || !active()) return;
        if (!res || res.ok === false) throw new Error("暂时无法读取");
        historyPending = false;
        const {settings_history: records, ...snapshot} = res;
        mismatch.dataset.confirmed = String(snapshot.startup_registered === true);
        mismatch.hidden = !(s().launch_at_startup === true && snapshot.startup_registered === false);
        // Runtime pushes and manual actions do not carry preference history.
        // A slow query must never undo a newer wake/curb notification.
        if (Array.isArray(records)) {
          const rows = records.map(resourceHistoryRow).filter(Boolean);
          recent.replaceChildren(...rows.slice(0, 5));
          older.replaceChildren(...rows.slice(5));
          older.start = 6;
          earlier.hidden = rows.length <= 5;
          history.hidden = !rows.length;
        }
        if (AppState.resources === previous) {
          AppState.resources = snapshot;
          syncRuntimeState();
        }
      } catch {
        if (ticket === requestId && active()) {
          apiStatus.dataset.checked = "unavailable";
          showLocalApiStatus(apiStatus, "unavailable");
        }
      } finally {
        if (ticket === requestId && active() && !document.hidden) {
          pollTimer = setTimeout(() => refreshLiveResourceStatus(false), 5000);
        }
      }
    };
    const onStartupVisibility = () => {
      if (!active()) {
        startupPollCleanup?.();
        return;
      }
      if (document.hidden) {
        clearTimeout(pollTimer); pollTimer = null;
      } else {
        refreshLiveResourceStatus(false);
      }
    };
    document.addEventListener("visibilitychange", onStartupVisibility);
    startupPollCleanup = () => {
      ++requestId;
      clearTimeout(pollTimer); pollTimer = null;
      document.removeEventListener("visibilitychange", onStartupVisibility);
      startupPollCleanup = null;
    };
    const idleMinutesSelect = selectEl(String(currentIdleMinutes), idleOptions, async (v) => {
      const saved = await save({ idle_curb_minutes: Number(v) });
      if (saved) refreshLiveResourceStatus();
      return saved;
    }, () => String(Number.isInteger(s().idle_curb_minutes) ? s().idle_curb_minutes : 15));
    idleMinutesSelect.id = "idleCurbMinutesSelect";
    rg.appendChild(row("闲置自动收束", "标准模式按转写空闲时间释放内存和显存，下载或等待浏览器不会延长计时。", idleMinutesSelect));

    const currentCurbMode = s().idle_curb_mode === "deep" ? "deep" : "standard";
    const curbModeSelect = selectEl(currentCurbMode, [
      { value: "standard", label: "标准（保留扩展 API）" },
      { value: "deep", label: "深度（暂停本地 API）" },
    ], async (v) => {
      const saved = await save({ idle_curb_mode: v });
      if (saved) refreshLiveResourceStatus();
      return saved;
    }, () => (s().idle_curb_mode === "deep" ? "deep" : "standard"));
    curbModeSelect.id = "idleCurbModeSelect";
    rg.appendChild(row("收束范围", "标准模式保留扩展连接。深度模式等任务结束并空闲后，也会暂停本地连接服务。", curbModeSelect));

    const windowControls = document.createElement("div");
    windowControls.className = "row-controls resource-window-actions";
    const WINDOW_PRESETS = [
      { minutes: 15, label: "15 分钟", id: "resourceWindow15Btn" },
      { minutes: 30, label: "30 分钟", id: "resourceWindow30Btn" },
      { minutes: 60, label: "60 分钟", id: "resourceWindow60Btn" },
    ];
    for (const preset of WINDOW_PRESETS) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.id = preset.id;
      btn.className = "btn ghost small";
      btn.dataset.windowMinutes = String(preset.minutes);
      btn.setAttribute("aria-pressed", "false");
      btn.textContent = preset.label;
      btn.onclick = () => runControl(btn, async () => {
        try {
          const res = await AppApi.armServiceWindow(preset.minutes, s().idle_curb_mode || "standard");
          if (!res || res.ok === false) throw new Error(res?.error || "限时设置失败");
          AppState.resources = res;
          if (inSection("startup") && pane.isConnected) syncRuntimeState();
          return res;
        } catch (error) {
          if (inSection("startup") && pane.isConnected) toast(error?.message || "限时设置失败", "error");
        }
      });
      btn.syncConfirmedDisplay = () => syncRuntimeState();
      windowControls.appendChild(btn);
    }
    const cancelWindowBtn = document.createElement("button");
    cancelWindowBtn.type = "button";
    cancelWindowBtn.id = "resourceWindowCancelBtn";
    cancelWindowBtn.className = "btn ghost small";
    cancelWindowBtn.textContent = "取消限时";
    cancelWindowBtn.hidden = true;
    cancelWindowBtn.onclick = () => runControl(cancelWindowBtn, async () => {
      try {
        const res = await AppApi.armServiceWindow(0, "");
        if (!res || res.ok === false) throw new Error(res?.error || "取消限时失败");
        AppState.resources = res;
        if (inSection("startup") && pane.isConnected) syncRuntimeState();
        return res;
      } catch (error) {
        if (inSection("startup") && pane.isConnected) toast(error?.message || "取消限时失败", "error");
      }
    });
    cancelWindowBtn.syncConfirmedDisplay = () => syncRuntimeState();
    windowControls.appendChild(cancelWindowBtn);
    rg.appendChild(row("限时保持活跃", "仅本次生效，到时等任务结束再收束。", windowControls));

    curbNowBtn.onclick = () => runControl(curbNowBtn, async () => {
      try {
        const res = await AppApi.curbResources(s().idle_curb_mode || "standard");
        if (!res || res.ok === false) throw new Error(res?.error || "收束操作失败");
        AppState.resources = res;
        if (inSection("startup") && pane.isConnected) syncRuntimeState();
        return res;
      } catch (error) {
        if (inSection("startup") && pane.isConnected) toast(error?.message || "收束操作失败", "error");
      }
    });
    curbNowBtn.syncConfirmedDisplay = () => syncRuntimeState();
    wakeBtn.onclick = () => runControl(wakeBtn, async () => {
      try {
        const res = await AppApi.wakeServices();
        if (!res || res.ok === false) throw new Error(res?.error || "恢复服务失败");
        AppState.resources = res;
        if (inSection("startup") && pane.isConnected) syncRuntimeState();
        return res;
      } catch (error) {
        if (inSection("startup") && pane.isConnected) toast(error?.message || "恢复服务失败", "error");
      }
    });
    wakeBtn.syncConfirmedDisplay = () => syncRuntimeState();

    pane.append(rg, history);
    syncRuntimeState(pane);
    queueMicrotask(refreshLiveResourceStatus);
    return pane;
  }

  const resourceFields = {
    idle_curb_minutes: "闲置自动收束", idle_curb_mode: "收束范围", download_pending_timeout_minutes: "等待浏览器超时",
  };
  const resourceSources = {
    ui: "设置页", agent: "Agent", restore: "恢复备份", migration: "版本迁移",
    external: "核对时发现", baseline: "首次记录", local: "程序保存",
  };

  function resourceHistoryRow(entry) {
    if (typeof entry?.at !== "string" || !Object.hasOwn(resourceFields, entry.field) || !Object.hasOwn(resourceSources, entry.source)) return null;
    const when = new Date(entry.at);
    if (!Number.isFinite(when.getTime())) return null;
    const display = value => {
      if (entry.field === "idle_curb_mode") return value === "deep" ? "深度" : value === "standard" ? "标准" : "";
      if (value === 0 && entry.field === "idle_curb_minutes") return "不自动收束";
      return Number.isInteger(value) && value > 0 && value <= 1440 ? `${value} 分钟` : "";
    };
    const before = display(entry.before), after = display(entry.after);
    if (!after || (entry.before != null && !before)) return null;
    const line = document.createElement("li");
    const field = document.createElement("span");
    field.textContent = resourceFields[entry.field];
    const value = document.createElement("span");
    if (before) value.append(valueEl(before), " → ");
    value.append(valueEl(after));
    const source = document.createElement("span");
    source.textContent = resourceSources[entry.source];
    const time = document.createElement("time");
    time.dateTime = when.toISOString();
    time.textContent = when.toLocaleString("zh-CN", {
      year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit",
    });
    line.append(field, value, source, time);
    return line;
  }

  const localApiLabels = {
    online: "在线", unresponsive: "无响应", recovering: "正在恢复", stopped: "已停止",
    suspended: "已暂停", disabled: "未启用", checking: "正在检测", unavailable: "暂时无法读取",
    pending_disable: "重启后停用", pending_enable: "重启后启用", starting: "等待启动",
  };
  const localApiHints = {
    pending_disable: "本地连接服务仍在运行，重启 FoilPage 后停用。",
    pending_enable: "重启 FoilPage 后启用本地连接服务。",
    starting: "本地连接服务即将自动启动。",
  };

  function showLocalApiStatus(el, status) {
    if (el.dataset.state === status) return;
    el.dataset.state = status;
    el.textContent = localApiLabels[status];
    el.closest(".set-row").querySelector(".set-hint").textContent =
      localApiHints[status] || (["unresponsive", "recovering"].includes(status)
        ? "正在尝试恢复连接，无需重复提交任务。" : "接收浏览器扩展提交的任务");
  }

  function syncRuntimeState(root) {
    const pane = root || document.getElementById("settingsPane");
    if (!pane || (!root && !inSection("startup"))) return;
    const labelEl = pane.querySelector("#resourceCurbLabel");
    const summaryEl = pane.querySelector("#resourceCurbSummary");
    const curbBtn = pane.querySelector("#resourceCurbNowBtn");
    const wakeBtn = pane.querySelector("#resourceWakeBtn");
    const cancelBtn = pane.querySelector("#resourceWindowCancelBtn");
    if (!labelEl || !summaryEl) return;
    const idleMinutes = Number.isInteger(s().idle_curb_minutes) ? s().idle_curb_minutes : 15;
    const selectedMode = s().idle_curb_mode === "deep" ? "deep" : "standard";
    const info = AppState.resources || {
      state: "active",
      curbed: false,
      curb_level: "",
      pending_curb: false,
      window_minutes: 0,
      worker_idle_suspended: false,
      local_api_idle_suspended: false,
      label: "正常待命",
      summary: idleMinutes > 0
        ? `空闲 ${idleMinutes} 分钟后自动收束`
        : "自动收束已关闭（可在下方开启闲置收束或临时限时）",
    };
    const state = info.state || (info.curbed ? "curbed" : "active");
    labelEl.dataset.state = info.worker_idle_suspended && state === "active" ? "curbed" : state;
    labelEl.textContent = info.label || "正常待命";
    summaryEl.textContent = info.summary || "";
    const api = pane.querySelector("#localApiStatus");
    if (api) {
      // Unsolicited resource snapshots omit the dedicated API health check.
      if (Object.hasOwn(localApiLabels, info.local_api_status)) api.dataset.checked = info.local_api_status;
      else if (info.local_api_idle_suspended || api.dataset.checked === "suspended") delete api.dataset.checked;
      const status = api.dataset.checked || (s().local_api_enabled === false
        ? info.local_api_running && !info.local_api_idle_suspended ? "pending_disable" : "disabled" : info.local_api_idle_suspended
        ? "suspended" : info.local_api_running ? "online" : info.local_api_running === false ? "stopped" : "checking");
      showLocalApiStatus(api, status);
    }
    const alreadyCurbedAtMode = Boolean(info.curbed && info.curb_level === selectedMode);
    if (curbBtn && !curbBtn.hasAttribute("aria-busy")) {
      curbBtn.disabled = Boolean(info.pending_curb || alreadyCurbedAtMode);
    }
    const needsWake = Boolean(
      info.curbed
      || info.pending_curb
      || info.worker_idle_suspended
      || info.local_api_idle_suspended
    );
    if (wakeBtn) {
      wakeBtn.hidden = !needsWake;
    }
    if (cancelBtn) {
      cancelBtn.hidden = !(state === "window_active" || state === "pending_curb");
    }
    pane.querySelectorAll("[data-window-minutes]").forEach((btn) => {
      const active = state === "window_active" && Number(btn.dataset.windowMinutes) === Number(info.window_minutes);
      btn.setAttribute("aria-pressed", active ? "true" : "false");
    });
  }

  /* ---------------- 关于 ---------------- */
  function buildNotificationInbox() {
    const details=document.createElement('details');details.className='set-advanced settings-section-fold product-inbox';details.id='productNotificationInbox';
    const summary=document.createElement('summary');summary.textContent='通知与更新';
    const count=document.createElement('span');count.className='product-inbox-count';summary.appendChild(count);
    const body=document.createElement('div');body.className='set-group product-inbox-body';
    const tools=document.createElement('div');tools.className='product-inbox-tools';
    const status=document.createElement('span');status.className='hint';status.setAttribute('role','status');
    const refresh=document.createElement('button');refresh.type='button';refresh.className='btn ghost small';refresh.textContent='刷新';refresh.setAttribute('aria-label','刷新通知');
    const list=document.createElement('ul');list.className='product-inbox-list';list.id='productNotificationsList';tools.append(status,refresh);body.append(tools,list);details.append(summary,body);
    const stamp=value=>typeof value==='number' ? value<1e12?value*1000:value : Date.parse(value);
    const context=notificationContext();let pending=false,renderedSignature=null;
    const visible=()=>details.isConnected && inSection('about') && notificationContext()===context;
    const safeUrl=value=>{try{const url=new URL(value);return typeof value==='string' && value.length<=2048 && url.protocol==='https:' && url.host==='github.com' && (url.pathname.startsWith('/Ansel-Poiesis/FoilPage/releases/') || url.pathname.startsWith('/Ansel-Poiesis/FoilPage-source/releases/')) && !url.search && !url.hash && !url.username && !url.password && !/[\x00-\x1f]/.test(value)?url.href:null;}catch(_){return null;}};
    const render=()=>{
      if(!visible())return;
      const snapshot=productNotificationSnapshot?.context===context?productNotificationSnapshot.value:null;
      if(snapshot?.ok!==true){renderedSignature=null;count.textContent='';status.textContent=snapshot?'暂时无法读取':'正在读取…';list.replaceChildren();return;}
      const seen=new Set(),now=Date.now(),items=[];
      for(const item of [...(Array.isArray(snapshot.updates)?snapshot.updates:[]),...(Array.isArray(snapshot.events)?snapshot.events:[])]){
        if(!item || typeof item.event_id!=='string' || !item.event_id || item.event_id.length>200 || seen.has(item.event_id) || typeof item.title!=='string' || !item.title.trim())continue;
        const expires=item.expires_at==null?null:stamp(item.expires_at);
        if(expires!==null && (!Number.isFinite(expires) || expires<=now))continue;
        if(item.kind==='software_update' && item.channel!==(AppState.releaseChannel==='test'?'test':'stable'))continue;
        seen.add(item.event_id);items.push(item);
      }
      items.sort((a,b)=>(stamp(b.created_at)||0)-(stamp(a.created_at)||0));
      const signature=JSON.stringify(items.slice(0,30).map(item=>[item.event_id,item.kind,item.title,item.message,item.created_at,item.url]));
      if(signature===renderedSignature){status.textContent='';return;}
      renderedSignature=signature;
      count.textContent=items.length?String(items.length):'';status.textContent='';list.replaceChildren();
      for(const item of items.slice(0,30)){
        const li=document.createElement('li'),head=document.createElement('div'),title=document.createElement('strong'),time=document.createElement('time');head.className='product-inbox-head';
        title.textContent=item.title.trim().slice(0,140);const created=stamp(item.created_at);time.textContent=Number.isFinite(created)?new Date(created).toLocaleDateString('zh-CN',{month:'2-digit',day:'2-digit'}):'';
        head.append(title,time);li.appendChild(head);
        if(typeof item.message==='string' && item.message.trim()){const message=document.createElement('p');message.textContent=item.message.slice(0,1600);li.appendChild(message);}
        const url=item.kind==='software_update'?safeUrl(item.url):null;
        if(url){const open=document.createElement('button');open.type='button';open.className='btn ghost small';open.textContent='查看更新';open.onclick=async()=>{
          if(open.disabled || !visible())return;open.disabled=true;
          try{const result=await AppApi.openUrl(url);if(result?.ok!==true && visible())toast('暂时无法打开更新页面','error');}
          catch(_){if(visible())toast('暂时无法打开更新页面','error');}finally{open.disabled=false;}
        };li.appendChild(open);}
        list.appendChild(li);
      }
      if(!list.childElementCount){const empty=document.createElement('li');empty.className='product-inbox-empty';empty.textContent='暂无新通知';list.appendChild(empty);}
    };
    const load=async()=>{
      if(pending)return;pending=true;refresh.disabled=true;const revision=productNotificationRevision;
      try{const value=await AppApi.productNotifications();if(!visible() || revision!==productNotificationRevision)return;
        productNotificationSnapshot={context,value};render();
      }catch(_){if(visible() && revision===productNotificationRevision)status.textContent='暂时无法读取';}
      finally{pending=false;refresh.disabled=false;}
    };
    refresh.onclick=load;refreshNotificationInbox=render;
    queueMicrotask(()=>{if(productNotificationSnapshot?.context===context)render();else load();});return details;
  }

  function buildAbout() {
    const pane = document.createElement("div");
      let g = group("FoilPage");
      const version = valueEl("v" + (window.APP_VERSION || "0.4.2"));
      g.appendChild(row("版本", "", version));
      g.appendChild(row("产品", "", valueEl("FoilPage")));
      const updateBtn = document.createElement("button");
      updateBtn.className = "btn small";
      updateBtn.textContent = "检查更新";
      const updateStatus = document.createElement("span");
      updateStatus.className = "hint";
      const updateWrap = document.createElement("div");
      updateWrap.className = "settings-update-actions";
      updateBtn.onclick = () => {
        if (updateBtn.disabled) return;
        window.lockButtonWidth?.(updateBtn);
        updateBtn.disabled = true;
        updateBtn.textContent = "检查中…";
        AppApi.checkUpdate().then((r) => {
          updateStatus.replaceChildren();
          if (!r || !r.ok) {
            updateStatus.textContent = (r && r.error) || "暂时连不上更新服务器，请检查网络或稍后再试";
            return;
          }
          if (r.is_latest) {
            updateStatus.textContent = "已是最新版本（" + r.latest + "）";
          } else {
            const safeHttps = (u) => {
              if (typeof window.safeHttpsUrl === "function") return window.safeHttpsUrl(u);
              if (typeof u !== "string") return "";
              try { const p = new URL(u.trim()); return p.protocol === "https:" ? p.href : ""; } catch (_) { return ""; }
            };
            const safeInstallerUrl = safeHttps(r.installer_url);
            const safeReleaseUrl = safeHttps(r.url);
            updateStatus.appendChild(document.createTextNode("发现新版本 " + r.latest + " "));
            if (safeInstallerUrl && typeof AppApi.downloadAndLaunchUpdate === "function") {
              const dlBtn = document.createElement("button");
              dlBtn.type = "button";
              dlBtn.className = "btn primary small";
              dlBtn.textContent = "下载并安装";
              dlBtn.onclick = async () => {
                if (dlBtn.disabled) return;
                window.lockButtonWidth?.(dlBtn);
                dlBtn.disabled = true;
                dlBtn.textContent = "正在下载安装包…";
                try {
                  const res = await AppApi.downloadAndLaunchUpdate(safeInstallerUrl, r.installer_sha256 || "");
                  if (!res?.ok) throw new Error(res?.error || "下载失败，请前往发行页手动下载");
                  toast(res.verified ? "校验通过，正在启动新版本安装程序" : "下载完成，正在启动新版本安装程序");
                  dlBtn.textContent = "已启动安装程序";
                } catch (err) {
                  dlBtn.disabled = false;
                  dlBtn.textContent = "下载并安装";
                  window.unlockButtonWidth?.(dlBtn);
                  toast(err.message || "下载失败，请前往发行页手动下载", "error");
                }
              };
              updateStatus.appendChild(dlBtn);
              updateStatus.appendChild(document.createTextNode(" "));
            }
            if (safeReleaseUrl) {
              const go = document.createElement("a");
              go.href = safeReleaseUrl;
              go.target = "_blank";
              go.rel = "noopener noreferrer";
              go.textContent = "前往发行页";
              updateStatus.appendChild(go);
            }
          }
        }).catch((e) => { updateStatus.textContent = "检查失败：" + (e && e.message || e); })
          .finally(() => {
            if (updateBtn.isConnected) {
              updateBtn.disabled = false;
              updateBtn.textContent = "检查更新";
              window.unlockButtonWidth?.(updateBtn);
            }
          });
      };
      updateWrap.appendChild(updateBtn);
      updateWrap.appendChild(updateStatus);
      g.appendChild(row("更新", "", updateWrap));
      pane.appendChild(g);
      pane.appendChild(buildNotificationInbox());

    g = group("帮助");
    const guideBtn = document.createElement("button");
    guideBtn.className = "btn small";
    guideBtn.textContent = "重新阅读新手引导";
    guideBtn.onclick = () => { if (window.Onboarding) window.Onboarding.show(); };
    g.appendChild(row("新手引导", "", guideBtn));
    const shortcutsBtn = document.createElement("button");
    shortcutsBtn.type = "button";
    shortcutsBtn.className = "btn ghost small";
    shortcutsBtn.textContent = "查看快捷键";
    shortcutsBtn.onclick = () => window.showShortcutsModal?.();
    g.appendChild(row("键盘快捷键", "随时按 ? 键也可唤起速查表", shortcutsBtn));
    pane.appendChild(g);

    g = group("反馈与诊断");
    const feedbackChannel = document.createElement("div");
    feedbackChannel.className = "row-controls";
    const mailCopy = document.createElement("button");
    mailCopy.className = "btn ghost small";
    mailCopy.textContent = "复制邮箱";
    mailCopy.onclick = () => copyText("aachuan@foxmail.com", "已复制邮箱 aachuan@foxmail.com");
    const qqCopy = document.createElement("button");
    qqCopy.className = "btn ghost small";
    qqCopy.textContent = "复制 QQ";
    qqCopy.onclick = () => copyText("2029774968", "已复制 QQ 2029774968");
    feedbackChannel.append(mailCopy, qqCopy);
    g.appendChild(row("反馈渠道", "邮箱 aachuan@foxmail.com，QQ 2029774968；遇到问题或建议都欢迎", feedbackChannel));
    const mailBtn = document.createElement("a");
    mailBtn.className = "btn primary small";
    mailBtn.style.textDecoration = "none";
    mailBtn.textContent = "邮件反馈";
    mailBtn.href = "mailto:aachuan@foxmail.com?subject="
      + encodeURIComponent("FoilPage 反馈 v" + (window.APP_VERSION || ""))
      + "&body=" + encodeURIComponent("描述遇到的问题（做了什么、预期什么、实际发生什么）：\n\n（可选）在 设置 → 数据 导出诊断包，作为附件一起发送。");
    g.appendChild(row("邮件反馈", "", mailBtn));
    const diagnostics=document.createElement("button");diagnostics.type="button";diagnostics.className="btn ghost small";diagnostics.textContent="前往导出";diagnostics.onclick=()=>show("data");
    g.appendChild(row("诊断包", "", diagnostics));
    pane.appendChild(g);

    g = group("运行时摘要");
    const sum = AppState.summary || {};
    const rows = [
      ["任务总数", String(sum.total || 0)],
      ["进行中", String(sum.active || 0)],
      ["已完成", String(sum.completed ?? sum.terminal ?? 0)],
      ["完成度", Math.round((sum.progress || 0) * 100) + "%"],
    ];
    rows.forEach(([k, v]) => {
      g.appendChild(row(k, "", valueEl(v)));
    });
    const runtimeDetails=document.createElement("details");runtimeDetails.className="set-advanced settings-section-fold";
    const runtimeSummary=document.createElement("summary");runtimeSummary.textContent="运行时摘要";g.querySelector("h3").remove();runtimeDetails.append(runtimeSummary,g);pane.appendChild(runtimeDetails);

    g = group("应用");
    const quitBtn = document.createElement("button");
    quitBtn.className = "btn danger small";
    quitBtn.textContent = "退出 FoilPage";
    quitBtn.onclick = () => AppApi.quit();
    g.appendChild(row("退出", "", quitBtn));
    pane.appendChild(g);
    const credit=document.createElement("p");credit.className="about-credit";credit.textContent="@玩家川行出品";pane.appendChild(credit);
    return pane;
  }

  const BUILDERS = {
    ui: buildUi,
    recognition: buildRecognition,
    agent: buildAgent,
    control: buildAgentControl,
    model: buildModel,
    data: buildData,
    startup: buildStartup,
    about: buildAbout,
  };

  function buildLayout() {
    const host = document.getElementById("page-settings");
    host.innerHTML = `
      <div class="settings-layout">
        <nav class="settings-nav" id="settingsNav" aria-label="设置"></nav>
        <div class="settings-pane" id="settingsPane"></div>
      </div>`;
    const nav = document.getElementById("settingsNav");
    SECTIONS.forEach((sec) => {
      const item = document.createElement("button");
      item.type = "button";
      item.setAttribute("aria-pressed", sec.key === section ? "true" : "false");
      item.className = "sitem" + (sec.key === section ? " active" : "");
      item.dataset.section = sec.key;
      item.innerHTML = `<span class="setting-icon" aria-hidden="true">${SECTION_ICONS[sec.icon]}</span><span></span>`;
      item.querySelector("span:last-child").textContent = sec.label;
      item.onclick = () => { section = sec.key; render(); document.querySelector(`.sitem[data-section="${sec.key}"]`)?.focus({preventScroll:true}); };
      nav.appendChild(item);
    });
  }

  function render(returnFocus) {
    stopModelProgress();
    startupPollCleanup?.();
    const previousPane = document.getElementById("settingsPane"), previousSection = previousPane?.dataset.section;
    const focused = document.activeElement;
    const focusKey = returnFocus?.section === section ? returnFocus.key : previousSection === section && focused?.closest?.("#settingsPane") ? controlKey(focused) : null;
    const selection = focused?.matches?.('input[type="text"],input[type="password"],textarea') ? [focused.selectionStart,focused.selectionEnd] : null;
    if (previousPane && previousSection) {
      const drafts = editingDrafts.get(previousSection) || new Map();
      previousPane.querySelectorAll('input,textarea,select').forEach(control => {
        if (control.dataset.initialValue === undefined) return;
        if (control.value !== control.dataset.initialValue) drafts.set(controlKey(control), {value:control.value,invalid:control.getAttribute("aria-invalid")});
        else drafts.delete(controlKey(control));
      });
      editingDrafts.set(previousSection, drafts);
      sectionLayout.set(previousSection, {scroll:previousPane.scrollTop, details:[...previousPane.querySelectorAll("details")].map(node => node.open)});
    }
    rebuilding = true;
    buildLayout();
    const pane = document.getElementById("settingsPane");
    pane.dataset.section = section;
    pane.innerHTML = "";
    const content = BUILDERS[section]();
    if (returnFocus?.previousSwitch) {
      const changed = [...content.querySelectorAll('[role="switch"]')].find(node => controlKey(node) === returnFocus.key);
      if (changed && changed.getAttribute("aria-checked") !== returnFocus.previousSwitch.checked) {
        changed.style.setProperty("--thumb-from", returnFocus.previousSwitch.thumb);
        changed.dataset.switchChanged = "";
      }
    }
    pane.appendChild(content);
    pane.querySelectorAll('input,textarea,select,button').forEach(control => {
      const key = controlKey(control), draft = editingDrafts.get(section)?.get(key);
      if (draft && 'value' in control) {control.value = draft.value; if (draft.invalid) control.setAttribute("aria-invalid", draft.invalid);}
      if (pendingControls.has(section + ":" + key)) {
        control.setAttribute("aria-busy", "true");
        if (!control.matches('input:not([type="range"]),textarea')) {control.dataset.pendingControl = String(control.disabled); control.disabled = true;}
      }
    });
    const layout = sectionLayout.get(section);
    if (layout) {pane.querySelectorAll("details").forEach((node,index) => {node.open = layout.details[index] === true;}); pane.scrollTop = layout.scroll;}
    if (focusKey) {
      const control = [...pane.querySelectorAll("[aria-label],input,textarea,select,button")].find(node => controlKey(node) === focusKey);
      (control && !control.disabled ? control : document.querySelector(".sitem.active"))?.focus({preventScroll:true});
      if (control && selection && control.matches('input[type="text"],input[type="password"],textarea')) control.setSelectionRange(...selection);
    }
    rebuilding = false;
  }

  function leave() {
    stopModelProgress();
    startupPollCleanup?.();
  }

  /* 供新手引导等外部入口直达指定分区（无效分区保持当前选择） */
  function show(sectionKey) {
    if (sectionKey === "subscription") { switchView("subscription"); return; }
    if (BUILDERS[sectionKey]) section = sectionKey;
    render();
  }

  return { render, leave, show, save, observeRevision, syncRuntimeState, controls: { inputEl, row, valueEl, group } };
})();

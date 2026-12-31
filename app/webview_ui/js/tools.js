// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
'use strict';
window.Tools = (() => {
  const drafts = { url: '', title: '', transcribe: true, quality: '' };
  const QUALITY_LABELS = {
    'best-available': '原画最高',
    '1080p': '1080p 优先',
    '720p': '720p 省流',
    '480p': '480p 轻量',
    'audio-only': '仅下载音频',
  };
  let linkBusy = false, linkMessage = '', linkError = false, pairingBusy = false;
  const tr = (zh, en) => I18n.language === 'en' ? en : zh;
  let queuedLinkIds = [], linkItems = [], importItems = [];
  function linkReceipt(result, fallback) {
    if (result?.queued_for === 'extension') return '已保存链接，配对浏览器连接后自动继续。';
    if (result?.queued_for === 'service') return '已保存链接，本地服务恢复后自动继续。';
    return fallback;
  }
  async function submitLinks({url, title = '', transcribe, quality = ''}, fallback) {
    const batch = (url.match(/https?:\/\//gi) || []).length > 1;
    const lines = batch ? url.split(/\r?\n/).map(line => line.trim()) : [url.trim()];
    if (batch && (title.trim() || lines.some(line => (line.match(/https?:\/\//gi) || []).length > 1))) {
      const message = title.trim()
        ? tr('批量提交请留空自定义标题，或逐条提交。', 'Leave the custom title blank or submit one link at a time.')
        : tr('每行只放一个链接，原内容已保留。', 'Use one link per line. Your input is unchanged.');
      return {ok: false, message, remaining: url, ids: [], items: []};
    }
    const seen = new Set(), items = [], ids = [], failed = [];
    for (const [index, line] of lines.entries()) {
      if (batch && !line) continue;
      const name = tr(`第 ${index + 1} 行`, `Line ${index + 1}`);
      if (seen.has(line)) { items.push({name, status: 'duplicate'}); continue; }
      seen.add(line);
      let result;
      try { result = await AppApi.downloadFromUrl(line, title.trim(), transcribe, quality); }
      catch (error) { result = {ok:false, error:error?.message}; }
      if (result?.ok) {
        const id = result.task_id || (result.job?.job_id ? 'job:' + result.job.job_id : result.job?.id && 'dl:' + result.job.id);
        if (id) ids.push(id);
        items.push({name, status: 'queued', message: I18n.t(linkReceipt(result, tr(fallback, 'Added to tasks')))});
      } else {
        const diagnostic = result?.task_id ? tr(`；失败诊断已写入任务列表（${result.task_id}）`, ` See task ${result.task_id}.`) : '';
        items.push({name, status: 'failed', message: (result?.error || tr('提交失败，请重试', 'Could not submit. Try again.')) + diagnostic});
        failed.push(line);
      }
    }
    const count = seen.size - failed.length;
    const message = !batch ? items[0].message : failed.length
      ? tr(`已提交 ${count} 项，保留 ${failed.length} 项未提交的内容。`, `Submitted ${count}. Kept ${failed.length} unsuccessful entries for retry.`)
      : tr(`已提交 ${count} 项`, `Submitted ${count}.`);
    return {ok: !failed.length, message, remaining: batch ? failed.join('\n') : failed.length ? url : '',
      ids: [...new Set(ids)], items: batch ? items : []};
  }

  function showItems(host, items) {
    host.replaceChildren();
    if (!items?.length || (items.length === 1 && items[0].status === 'queued')) return;
    const details = document.createElement('details'), summary = document.createElement('summary');
    details.className = 'acquisition-details';
    details.open = items.some(item => item.status === 'failed');
    summary.textContent = tr(`查看明细（${items.length}）`, `Details (${items.length})`);
    const list = document.createElement('ul');
    list.tabIndex = 0;
    list.dataset.i18nSkip = '';
    const statuses = {
      queued: tr('已加入任务', 'Queued'), skipped: tr('已存在或源文件缺失', 'Already queued or source missing'),
      duplicate: tr('本次重复', 'Duplicate'), missing: tr('文件不存在', 'File missing'),
      failed: tr('文件不可用或格式不支持', 'File unavailable or unsupported'),
    };
    for (const item of items) {
      const row = document.createElement('li');
      const name = document.createElement('bdi'), status = document.createElement('span');
      name.textContent = item.name || tr('无效文件', 'Invalid file');
      status.textContent = item.message ? I18n.t(item.message) : statuses[item.reason] || statuses[item.status];
      if (item.status === 'failed') status.className = 'acquisition-error';
      row.append(name, status);
      list.append(row);
    }
    details.append(summary, list);
    host.append(details);
  }
  let browserPollTimer = null, browserCountdownTimer = null, browserPairingDeadline = 0;
  let browserVisibilityHandler = null, browserPollGeneration = 0;
  let browserPairingBaselineVersion = null, browserPairingHadConfigured = false;
  function stopBrowserTimers() {
    ++browserPollGeneration;
    clearTimeout(browserPollTimer); browserPollTimer = null;
    clearInterval(browserCountdownTimer); browserCountdownTimer = null;
    browserPairingDeadline = 0;
    browserPairingBaselineVersion = null;
    browserPairingHadConfigured = false;
    if (browserVisibilityHandler) {
      document.removeEventListener('visibilitychange', browserVisibilityHandler);
      browserVisibilityHandler = null;
    }
  }
  function leave() {
    dropEvents?.abort(); dropEvents = null;
    stopBrowserTimers();
  }
  function paintLinks() {
    const form = document.getElementById('linkForm'); if (!form) return;
    form.setAttribute('aria-busy', String(linkBusy));
    form.querySelectorAll('button,input,textarea,select').forEach(control => control.disabled = linkBusy);
    const state = form.querySelector('#linkState'); state.textContent = linkMessage;
    state.setAttribute('role', linkError ? 'alert' : 'status');
    const receipt = form.querySelector('#viewQueuedLink');
    receipt.hidden = !queuedLinkIds.length;
    showItems(form.querySelector('#linkResults'), linkItems);
    form.querySelector('#linkTitlePreview').textContent = drafts.title.trim();
    form.querySelector('#douyinHint').hidden = linkBusy || linkError || !needsDouyinBrowserAuth(drafts.url);
  }
  let importBusy = false, importMessage = '', importError = false, dropEvents = null;
  let importedTaskIds = [];
  function paintImport() {
    const zone = document.getElementById('mediaDropZone');
    if (!zone) return;
    zone.setAttribute('aria-busy', String(importBusy));
    zone.classList.toggle('is-reading', importBusy);
    zone.querySelectorAll('.tool-buttons button').forEach(button => button.disabled = importBusy);
    const state = zone.querySelector('#importState');
    state.textContent = importBusy ? '正在读取媒体，加入转写队列…' : importMessage;
    state.setAttribute('role', importError ? 'alert' : 'status');
    zone.querySelector('#viewImportedTasks').hidden = importBusy || !importedTaskIds.length;
    zone.querySelector('.import-queue-note').hidden = importBusy || !!importMessage;
    showItems(zone.querySelector('#importResults'), importBusy ? [] : importItems);
  }
  function beginImport() {
    if (importBusy) return false;
    importBusy = true; importError = false; paintImport(); return true;
  }
  function importReceipt(result, queued) {
    let message = queued ? `已加入 ${queued} 项转写任务` : '本次未新增任务';
    if (result.skipped) message += `，${result.skipped} 项已存在`;
    if (result.failed) message += `，${result.failed} 项未导入`;
    return message;
  }
  function finishImport(result) {
    if (!importBusy) return;
    importBusy = false;
    if (result?.cancelled) { paintImport(); return; }
    importError = !result?.ok;
    importItems = result?.items || [];
    importedTaskIds = !importError && Array.isArray(result.enqueued)
      ? result.enqueued.map(id => 'job:' + id)
      : [];
    if (importError) importMessage = result?.error || '导入未完成，请重试';
    else importMessage = importReceipt(result, importedTaskIds.length);
    if (AppState.currentView === 'import') {
      paintImport();
      if (importError) toast(importMessage, 'error');
    }
  }
  function beginNativeDrop() {
    return AppState.currentView === 'import' && beginImport();
  }
  function finishNativeDrop(result) { finishImport(result); }
  async function viewImportedTasks(button) {
    const ids = importedTaskIds;
    if (!ids.length || importBusy || button.disabled) return;
    const previousTasks = AppState.tasks;
    const isCurrent = () => AppState.currentView === 'import' && button.isConnected && !importBusy && importedTaskIds === ids;
    button.disabled = true;
    try {
      const tasks = await AppApi.tasks();
      if (!isCurrent()) return;
      if (!Array.isArray(tasks)) throw new Error('Invalid task list');
      if (AppState.tasks === previousTasks) AppState.tasks = tasks;
      const visible = new Set(AppState.tasks.map(task => task.task_id));
      const count = ids.filter(id => visible.has(id)).length;
      if (!count) { toast('任务列表中找不到本次导入的任务', 'error'); return; }
      MaterialNavigation.go('workbench', {importTaskIds: ids});
      if (count < ids.length) toast('部分导入任务当前不在任务列表', 'error');
    } catch (_) {
      if (isCurrent()) toast('无法查看本次任务，请重试', 'error');
    } finally {
      button.disabled = false;
    }
  }
  function esc(value) { return String(value || '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
  function needsDouyinBrowserAuth(value) {
    try {
      const text = String(value || '').trim();
      const pastedUrl = text.match(/https?:\/\/[^\s<>"'\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]+/i)?.[0] || text;
      const host = new URL(pastedUrl).hostname.toLowerCase();
      return host === 'douyin.com' || host.endsWith('.douyin.com');
    } catch { return false; }
  }
  async function render(key) {
    dropEvents?.abort(); dropEvents = null;
    stopBrowserTimers();
    const host = document.getElementById('page-' + key);
    if (key === 'links') {
      const globalQuality = QUALITY_LABELS[AppState.settings?.download_quality || 'best-available'] || '原画最高';
      const qualityOptions = [
        ['', `跟随默认（当前：${globalQuality}）`],
        ['best-available', '原画最高（YouTube 开放 2K/4K）'],
        ['1080p', '1080p 优先（MP4 兼容）'],
        ['720p', '720p 省流'],
        ['480p', '480p 轻量'],
        ['audio-only', '仅下载音频'],
      ].map(([val, lbl]) => `<option value="${val}"${drafts.quality === val ? ' selected' : ''}>${esc(lbl)}</option>`).join('');
      host.innerHTML = `<div class="tool-page">
        <form id="linkForm" class="tool-card">
          <div class="link-label"><label for="linkUrl">视频链接</label><kbd>Ctrl + Enter</kbd></div>
          <textarea id="linkUrl" rows="3" placeholder="粘贴 B 站、YouTube、X 或抖音链接" aria-keyshortcuts="Control+Enter" required>${esc(drafts.url)}</textarea>
          <p id="douyinHint" hidden>抖音链接识别失败时，可从浏览器视频页直接添加。</p>
          <details class="tool-details"${drafts.title ? ' open' : ''}>
            <summary>自定义标题<span id="linkTitlePreview" data-i18n-skip></span></summary>
            <input id="linkTitle" aria-label="自定义标题" value="${esc(drafts.title)}" placeholder="留空自动获取标题" maxlength="240">
          </details>
          <div class="tool-options-bar">
            <div class="tool-quality-field"><label for="linkQuality" title="默认画质可在设置的数据页调整">下载画质</label><select id="linkQuality" class="ctrl" aria-label="下载画质">${qualityOptions}</select></div>
            <div class="link-actions">
              <label class="check-row"><input id="linkTranscribe" type="checkbox" ${drafts.transcribe ? 'checked' : ''}>下载后转写</label>
              <button class="btn primary" type="submit">开始下载</button>
            </div>
          </div>
          <div class="tool-footer"><p id="linkState" role="status" aria-live="polite"></p><button id="viewQueuedLink" class="btn ghost small" type="button" hidden>查看或取消任务</button></div>
          <div id="linkResults"></div>
        </form></div>`;
      const form = host.querySelector('form');
      form.querySelector('#linkUrl').placeholder = tr('粘贴视频链接，每行一个', 'Paste video links, one per line');
      const viewQueuedBtn = form.querySelector('#viewQueuedLink');
      viewQueuedBtn.onclick = async () => {
        if (viewQueuedBtn.disabled) return;
        const ids = queuedLinkIds, before = AppState.tasks;
        viewQueuedBtn.disabled = true;
        try {
          const tasks = await AppApi.tasks();
          if (ids !== queuedLinkIds || !ids.length || !form.isConnected) return;
          if (Array.isArray(tasks) && before === AppState.tasks) AppState.tasks = tasks;
          MaterialNavigation.go('workbench', {taskIds: ids});
        } catch {
          if (ids === queuedLinkIds) { linkError = true; linkMessage = '无法查看本次任务，请重试'; paintLinks(); }
        } finally {
          if (form.isConnected) viewQueuedBtn.disabled = linkBusy;
        }
      };
      const syncDrafts = () => {
        drafts.url = form.querySelector('#linkUrl').value;
        drafts.title = form.querySelector('#linkTitle').value;
        drafts.quality = form.querySelector('#linkQuality').value;
        drafts.transcribe = form.querySelector('#linkTranscribe').checked;
        queuedLinkIds = []; linkItems = [];
        linkMessage = '';
        linkError = false;
        paintLinks();
      };
      form.oninput = syncDrafts;
      form.onchange = syncDrafts;
      host.querySelector('#linkUrl').addEventListener('keydown', e => {
        if (window.isImeEnter?.(e)) return;
        if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); form.requestSubmit(); }
      });
      paintLinks();
      form.onsubmit = async e => {
        e.preventDefault(); if (linkBusy) return;
        if (!drafts.url.trim()) {
          linkError = true;
          linkMessage = '请粘贴视频链接';
          paintLinks();
          form.querySelector('#linkUrl').focus();
          return;
        }
        linkBusy = true; linkError = false; queuedLinkIds = []; linkItems = [];
        const request = {...drafts};
        linkMessage = needsDouyinBrowserAuth(request.url)
          ? '正在请求已配对浏览器提供一次性抖音授权…'
          : '正在提交…';
        paintLinks();
        try {
          const res = await submitLinks(request, '已加入任务');
          queuedLinkIds = res.ids; linkItems = res.items;
          linkMessage = res.message; linkError = !res.ok;
          drafts.url = res.remaining;
          if (res.ok) drafts.title = '';
          if (AppState.currentView === 'links') {
            const urlField = host.querySelector('#linkUrl');
            const titleField = host.querySelector('#linkTitle');
            if (urlField) urlField.value = drafts.url;
            if (titleField) titleField.value = drafts.title;
            if (res.ok) host.querySelector('.tool-details').open = false;
          }
        } catch (error) { linkError = true; linkMessage = error?.message || '提交失败，请重试'; }
        finally { linkBusy = false; if (AppState.currentView === 'links') paintLinks(); }
      };
    } else if (key === 'import') {
      host.innerHTML = `<div class="tool-page">
        <div id="mediaDropZone" class="tool-card import-card media-drop-zone" aria-label="媒体导入区域" aria-busy="false">
          <span class="import-art" aria-hidden="true">${AppIcons('import')}</span>
          <h3 class="import-drop-title">把视频或录音拖到这里</h3>
          <p>可选多个文件，自动去重，原文件保留在原位置。</p>
          <div class="tool-buttons">
            <button id="pickFiles" class="btn primary" type="button">选择文件</button>
            <button id="pickFolder" class="btn ghost" type="button">选择文件夹</button>
          </div>
          <div class="import-receipt">
            <p class="import-state" id="importState" role="status" aria-live="polite"></p>
            <button id="viewImportedTasks" class="btn ghost small" type="button" hidden>查看本次任务</button>
          </div>
          <span class="import-queue-note">加入队列后，可在任务页查看转写进度。</span>
          <div id="importResults"></div>
        </div>
      </div>`;
      host.querySelector('#viewImportedTasks').onclick = event => viewImportedTasks(event.currentTarget);
      paintImport();
      for (const [id, fn] of [['pickFiles', AppApi.pickImport], ['pickFolder', AppApi.pickFolderImport]]) {
        host.querySelector('#' + id).onclick = async () => {
          if (!beginImport()) return;
          try { finishImport(await fn()); }
          catch (_) { finishImport({ok:false,error:'导入未完成，请检查文件后重试'}); }
        };
      }
      const zone = host.querySelector('#mediaDropZone');
      dropEvents = new AbortController(); const signal = dropEvents.signal;
      let depth = 0;
      zone.addEventListener('dragenter', event => {
        if (!event.dataTransfer?.types.includes('Files')) return;
        event.preventDefault(); ++depth; if (!importBusy) zone.classList.add('is-dragging');
      }, {signal});
      zone.addEventListener('dragleave', event => {
        event.preventDefault(); if (--depth <= 0) { depth = 0; zone.classList.remove('is-dragging'); }
      }, {signal});
      // Prevent navigation anywhere on this page; the persistent native DOM handler imports paths.
      document.addEventListener('dragover', event => {
        if (AppState.currentView !== 'import' || !event.dataTransfer?.types.includes('Files')) return;
        event.preventDefault(); event.dataTransfer.dropEffect = importBusy ? 'none' : 'copy';
      }, {signal});
      document.addEventListener('drop', event => {
        if (AppState.currentView !== 'import' || !event.dataTransfer?.types.includes('Files')) return;
        event.preventDefault(); depth = 0; zone.classList.remove('is-dragging');
        if (!window.pywebview?.api) {
          importMessage = '请在 FoilPage 桌面应用中拖入文件，或点击「选择文件」'; paintImport();
        }
      }, {signal});
    } else if (key === 'browser') {
      host.innerHTML = `<div class="tool-page browser-install-page">
        <div class="tool-card browser-install-card" aria-busy="true">
          <div class="browser-install-head">
            <div class="browser-head-copy">
              <h2>FoilPage 扩展</h2>
              <p class="browser-head-sub">配对后可在 B 站、抖音、YouTube 和 X 视频页下载或转写。</p>
            </div>
            <div class="connection-line">
              <span class="worker-dot" id="browserDot"></span>
              <span id="browserStatus" role="status">正在检查配对…</span>
              <button class="icon-btn" id="checkBrowser" type="button" title="检查配对" aria-label="检查配对">${AppIcons('retry')}</button>
            </div>
          </div>

          <div class="browser-checklist" id="browserChecklist">
            <section class="browser-step-card" data-browser-step="0" aria-labelledby="browserStep1Title">
              <div class="browser-step-head">
                <span class="browser-step-badge" aria-hidden="true">1</span>
                <div class="browser-step-meta">
                  <h3 id="browserStep1Title">加载本地扩展（只需一次）</h3>
                  <p>在扩展页开启右上角「开发者模式」，将打开的 <code>browser-extension</code> 文件夹直接拖进扩展页（或点「加载已解压的扩展」并 <code>Ctrl+V</code> 粘贴路径）。</p>
                </div>
              </div>
              <div class="browser-step-body">
                <div class="tool-buttons">
                  <button class="btn primary" id="openExtPage" type="button">打开扩展页并复制路径</button>
                  <button class="btn ghost" id="extensionDir" type="button">打开扩展目录</button>
                </div>
                <div class="extension-path-row">
                  <p class="path-text" id="extensionPath" aria-label="固定扩展目录"></p>
                  <button class="icon-btn" id="copyExtensionPath" type="button" aria-label="复制路径" title="复制路径">${AppIcons('copy')}</button>
                </div>
              </div>
            </section>

            <section class="browser-step-card" data-browser-step="1" aria-labelledby="browserStep2Title">
              <div class="browser-step-head">
                <span class="browser-step-badge" aria-hidden="true">2</span>
                <div class="browser-step-meta">
                  <h3 id="browserStep2Title">点击扩展完成配对</h3>
                  <p id="browserHint" role="status">点击下方「允许连接」，再点击浏览器右上角 FoilPage 图标 → 点击「连接 FoilPage」。</p>
                </div>
              </div>
              <div class="browser-step-body">
                <div class="tool-buttons">
                  <button class="btn primary" id="pairBrowser" type="button">允许连接</button>
                  <button class="btn ghost" id="browserSettings" type="button" hidden></button>
                </div>
              </div>
            </section>
          </div>

          <details class="tool-details" id="extensionGuide">
            <summary>首次安装与后续更新</summary>
            <p>首次选择「加载已解压的扩展」（或拖入文件夹）加载上方固定目录；以后保留此路径，无需重复安装。</p>
            <p>桌面升级会自动更新目录内的扩展文件；任务完成、弹窗关闭后，插件空闲重载。已打开的视频页请按 F5 刷新。</p>
            <p>如需在多个浏览器或隔离窗口同时使用，在各窗口加载同一扩展目录并依次点「重新配对」即可共存。</p>
            <p>若版本仍不一致，请重新加载本页目录并配对。</p>
          </details>
        </div>
      </div>`;

      let status, checkRevision = 0;
      const panel = host.querySelector('.browser-install-card');
      const pairBtn = host.querySelector('#pairBrowser');
      const settingsBtn = host.querySelector('#browserSettings');
      settingsBtn.textContent = tr('前往本地 API 设置', 'Open local API settings');
      settingsBtn.onclick = () => { switchView('settings'); Settings.show('control'); };
      const extDirBtn = host.querySelector('#extensionDir');
      const copyPathBtn = host.querySelector('#copyExtensionPath');
      const step2Card = host.querySelector('[data-browser-step="1"]');
      const install = host.querySelector('[data-browser-step="0"]');
      const guide = host.querySelector('#extensionGuide');
      const showInstallation = paired => {
        panel.setAttribute('aria-busy', 'false');
        panel.classList.toggle('is-paired', paired);
        if (paired && !guide.contains(install)) {
          if (install.contains(document.activeElement)) guide.open = true;
          guide.querySelector('summary').after(install);
        } else if (!paired && guide.contains(install)) {
          step2Card.before(install);
        }
      };
      extDirBtn.disabled = true;
      copyPathBtn.disabled = true;
      pairBtn.disabled = true;

      const isCurrent = revision => AppState.currentView === 'browser' && panel.isConnected && revision === checkRevision;
      const formatCountdown = ms => {
        const total = Math.max(0, Math.ceil(ms / 1000));
        const min = Math.floor(total / 60), sec = total % 60;
        return `${min}:${String(sec).padStart(2, '0')}`;
      };
      const pairingExpiredHint = configured => configured
        ? '配对窗口已结束，原有配对仍有效；如需继续配对，请再点击「重新配对」。'
        : '配对窗口已结束，请重新点击「允许连接」，再到扩展弹窗点击「连接 FoilPage」。';
      const idleBrowserHint = current => {
        if (!current?.running) return '开启本地服务后，再打开浏览器中的 FoilPage 扩展。';
        if (!current.configured) return '点击下方「允许连接」，再点击浏览器右上角 FoilPage 图标 → 点击「连接 FoilPage」。';
        if (current.connected_clients === 0) return tr('已配对，暂未连接。请打开装有 FoilPage 扩展的浏览器。', 'Paired but offline. Open the browser with the FoilPage extension.');
        const clients = Number(current.connected_clients || 0);
        if (clients >= 2) return `当前已同时连接 ${clients} 个浏览器窗口；在视频页提交下载与转写，升级后刷新已打开的视频页。`;
        return '在视频页提交下载与转写；升级后刷新已打开的视频页。';
      };
      const updatePairingHint = () => {
        if (AppState.currentView !== 'browser' || !panel.isConnected) { stopBrowserTimers(); return; }
        const left = browserPairingDeadline - Date.now();
        if (left <= 0) {
          const hadConfigured = !!status?.configured;
          stopBrowserTimers();
          host.querySelector('#browserHint').textContent = pairingExpiredHint(hadConfigured);
          return;
        }
        host.querySelector('#browserHint').textContent =
          `配对窗口已开启（剩余 ${formatCountdown(left)}）：点击浏览器右上角 FoilPage 图标 → 点击「连接 FoilPage」，完成后此处自动刷新。`;
      };
      const startPairingWatch = (seconds = 300, baselineVersion = null, hadConfigured = false) => {
        stopBrowserTimers();
        const generation = browserPollGeneration;
        let pollInFlight = false;
        browserPairingBaselineVersion = typeof baselineVersion === 'number' ? baselineVersion : null;
        browserPairingHadConfigured = !!hadConfigured;
        browserPairingDeadline = Date.now() + Math.max(1, Number(seconds) || 300) * 1000;
        const poll = async () => {
          clearTimeout(browserPollTimer); browserPollTimer = null;
          if (pollInFlight || generation !== browserPollGeneration) return;
          if (AppState.currentView !== 'browser' || !panel.isConnected || Date.now() >= browserPairingDeadline) {
            const hadCfg = !!status?.configured;
            stopBrowserTimers();
            if (AppState.currentView === 'browser' && panel.isConnected) {
              host.querySelector('#browserHint').textContent = pairingExpiredHint(hadCfg);
            }
            return;
          }
          if (document.hidden) return;
          pollInFlight = true;
          try {
            try {
              const res = await AppApi.browserStatus();
              if (generation !== browserPollGeneration || AppState.currentView !== 'browser' || !panel.isConnected) {
                if (generation === browserPollGeneration) stopBrowserTimers();
                return;
              }
              if (res?.ok && res.running) {
                const hasVersion = typeof res.pairing_version === 'number' && typeof browserPairingBaselineVersion === 'number';
                const completed = hasVersion
                  ? res.pairing_version > browserPairingBaselineVersion
                  : ((!browserPairingHadConfigured && !!res.configured) || (res.pairing_active === false && !!res.configured));
                if (completed) {
                  stopBrowserTimers();
                  await check();
                  toast('浏览器已配对完成');
                  return;
                }
                if (res.pairing_active === false) {
                  const hadCfg = !!res.configured;
                  stopBrowserTimers();
                  await check();
                  if (AppState.currentView === 'browser' && panel.isConnected) {
                    host.querySelector('#browserHint').textContent = pairingExpiredHint(hadCfg);
                  }
                  return;
                }
                if (res.pairing_active === true && typeof res.pairing_remaining_seconds === 'number' && res.pairing_remaining_seconds > 0) {
                  browserPairingDeadline = Date.now() + res.pairing_remaining_seconds * 1000;
                  updatePairingHint();
                }
              } else if (res?.ok && !res.running) {
                stopBrowserTimers();
                await check();
                return;
              }
            } catch (_) { /* Keep polling while window is open. */ }
            if (generation === browserPollGeneration && !document.hidden && browserPairingDeadline && Date.now() < browserPairingDeadline) {
              clearTimeout(browserPollTimer);
              browserPollTimer = setTimeout(poll, 2500);
            }
          } finally {
            pollInFlight = false;
          }
        };
        const scheduleActiveTimers = () => {
          clearInterval(browserCountdownTimer); browserCountdownTimer = null;
          clearTimeout(browserPollTimer); browserPollTimer = null;
          if (document.hidden || AppState.currentView !== 'browser' || !panel.isConnected || !browserPairingDeadline) return;
          updatePairingHint();
          if (!browserPairingDeadline) return;
          browserCountdownTimer = setInterval(updatePairingHint, 1000);
          browserPollTimer = setTimeout(poll, 2500);
        };
        browserVisibilityHandler = () => {
          if (generation !== browserPollGeneration) return;
          if (document.hidden) {
            clearInterval(browserCountdownTimer); browserCountdownTimer = null;
            clearTimeout(browserPollTimer); browserPollTimer = null;
          } else if (AppState.currentView === 'browser' && panel.isConnected && browserPairingDeadline) {
            updatePairingHint();
            if (browserPairingDeadline) {
              clearInterval(browserCountdownTimer);
              browserCountdownTimer = setInterval(updatePairingHint, 1000);
              if (!pollInFlight) poll();
            }
          }
        };
        document.addEventListener('visibilitychange', browserVisibilityHandler);
        scheduleActiveTimers();
      };

      const check = async () => {
        const revision = ++checkRevision;
        try {
          const result = await AppApi.browserStatus();
          if (!isCurrent(revision)) return;
          if (!result?.ok) throw new Error('browser status unavailable');
          status = result;
          const paired = !!status.running && !!status.configured;
          const pairingActive = !!status.running && status.pairing_active === true;
          host.querySelector('#browserStatus').textContent = !status.running ? '本地服务未运行' : status.configured ? '浏览器已配对' : '等待浏览器配对';
          if (pairingActive) {
            const remaining = Math.max(1, Number(status.pairing_remaining_seconds || 300));
            if (browserPairingDeadline) {
              browserPairingDeadline = Date.now() + remaining * 1000;
              updatePairingHint();
            } else {
              const baseline = typeof status.pairing_version === 'number' ? status.pairing_version : null;
              startPairingWatch(remaining, baseline, !!status.configured);
            }
          } else {
            if (paired) {
              stopBrowserTimers();
            }
            if (!browserPairingDeadline) {
              host.querySelector('#browserHint').textContent = idleBrowserHint(status);
            }
          }
          host.querySelector('#browserDot').classList.toggle('on', paired);
          showInstallation(paired);
          pairBtn.textContent = status.configured ? '重新配对' : '允许连接';
          pairBtn.className = status.configured ? 'btn ghost' : 'btn primary';
          pairBtn.dataset.serviceReady = String(!!status.running);
          pairBtn.disabled = pairingBusy || !status.running;
          settingsBtn.hidden = !!status.running;
          const dir = status.extension_dir || '';
          host.querySelector('#extensionPath').textContent = dir;
          extDirBtn.disabled = !dir;
          copyPathBtn.disabled = !dir;
        } catch {
          if (isCurrent(revision)) {
            host.querySelector('#browserStatus').textContent = '无法读取配对状态';
            host.querySelector('#browserHint').textContent = '请确认本地服务正在运行，再检查一次。';
            host.querySelector('#browserDot').classList.remove('on');
            showInstallation(false);
            pairBtn.disabled = true;
            pairBtn.dataset.serviceReady = 'false';
          }
        }
      };

      host.querySelector('#checkBrowser').onclick = check;
      copyPathBtn.onclick = () => {
        if (status?.extension_dir) copyText(status.extension_dir, '已复制扩展目录路径');
      };
      extDirBtn.onclick = async () => {
        try {
          if (status?.extension_dir) {
            const result = await AppApi.openDir(status.extension_dir);
            if (panel.isConnected && AppState.currentView === 'browser' && !result?.ok) toast(result?.error || '扩展目录无法打开', 'error');
          }
        } catch (_) {
          if (panel.isConnected && AppState.currentView === 'browser') toast('扩展目录无法打开，请重试', 'error');
        }
      };
      const openExtBtn = host.querySelector('#openExtPage');
      openExtBtn.onclick = async () => {
        if (openExtBtn.disabled) return;
        openExtBtn.disabled = true;
        let copied = false;
        try {
          if (status?.extension_dir && navigator.clipboard?.writeText) {
            try {
              await navigator.clipboard.writeText(status.extension_dir);
              copied = true;
            } catch (_) { copied = false; }
          }
          const res = await AppApi.openChromeExtensions();
          if (!res || !res.ok) {
            toast((res && res.error) || '未能打开浏览器扩展页', 'error');
          } else if (res.browser === 'explorer') {
            toast(tr('已打开扩展文件夹。请手动打开 Chrome 或 Edge 的扩展管理页，加载此文件夹。',
              'Extension folder opened. Load it manually on the Chrome or Edge extensions page.'));
          } else if (status?.extension_dir && copied) {
            toast('已打开扩展页并复制路径（也可直接拖入扩展目录）');
          } else if (status?.extension_dir) {
            toast('已打开扩展页，但路径未能自动复制，请点击「复制路径」');
          } else {
            toast('已打开扩展页');
          }
        } catch {
          toast('未能打开浏览器扩展页', 'error');
        } finally {
          if (openExtBtn.isConnected) openExtBtn.disabled = false;
        }
      };
      pairBtn.onclick = async () => {
        if (pairingBusy) return;
        pairingBusy = true; pairBtn.disabled = true;
        try {
          const res = await AppApi.beginBrowserPairing();
          if (!res?.ok) throw new Error(res?.error || '连接失败');
          if (AppState.currentView !== 'browser' || !panel.isConnected) return;
          const baseline = typeof res.pairing_version === 'number'
            ? res.pairing_version
            : (typeof status?.pairing_version === 'number' ? status.pairing_version : null);
          startPairingWatch(res.seconds || res.expires_in || 300, baseline, !!status?.configured);
          toast('已允许浏览器连接，请到浏览器扩展点击「连接 FoilPage」');
        } catch (e) {
          if (AppState.currentView === 'browser' && panel.isConnected) toast(e.message, 'error');
        } finally {
          pairingBusy = false;
          if (AppState.currentView === 'browser') {
            const current = document.getElementById('pairBrowser');
            if (current) current.disabled = current.dataset.serviceReady !== 'true';
          }
        }
      };
      await check();
    }
  }
  function showBrowserStep(step) {
    const guide = document.getElementById('extensionGuide');
    if (guide) guide.open = step === 0;
  }
  return { render, leave, beginNativeDrop, finishNativeDrop, importReceipt, linkReceipt, submitLinks, showItems, showBrowserStep };
})();

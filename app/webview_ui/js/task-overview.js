// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
'use strict';

// Work only with the rows already pushed to this window. No additional
// database reads or network calls while users filter or review activity.
window.TaskOverview = (() => {
  const groups = {
    browser: '等待浏览器接手', verify: '需要平台验证', silence: '未检测到人声',
    noise: '音频噪声过多', download: '下载未完成', transcription: '转写未完成',
    editing: '原稿可读，整理未完成',
  };
  function reason(task) {
    const code = task.error_details?.code;
    if (task.status === 'awaiting_browser') return 'browser';
    if (task.status === 'done' && task.error_details?.diagnostic?.transcript_preserved) return 'editing';
    if (!['failed', 'retryable'].includes(task.status)) return '';
    if (code === 'verification_required') return 'verify';
    if (code === 'no_speech') return 'silence';
    if (code === 'suspected_noise') return 'noise';
    return task.kind === 'download' ? 'download' : 'transcription';
  }

  const normalize = value => String(value || '').normalize('NFKC').trim().toLowerCase();
  function matcher(query) {
    const words = normalize(query).split(/\s+/).filter(Boolean);
    const platforms = {douyin: '抖音', bilibili: 'B 站 B站', x: 'Twitter 推特'};
    return task => {
      if (!words.length) return true;
      const haystack = normalize([task.display_title, task.task_id, task.platform, platforms[task.platform],
        task.error_details?.code, groups[reason(task)]].join(' '));
      return words.every(word => haystack.includes(word));
    };
  }

  function element(tag, className, text) {
    const node = document.createElement(tag);
    node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  function action(key, label, icon, run, suffix = '') {
    const button = element('button', 'overview-action');
    button.type = 'button';
    button.dataset.overview = key;
    button.innerHTML = AppIcons(icon);
    button.append(element('span', 'overview-label', label));
    if (key.startsWith('job:') || key.startsWith('dl:')) button.querySelector('.overview-label').dataset.i18nSkip = '';
    button.title = label;
    if (suffix !== '') button.append(element('span', 'overview-value', suffix));
    button.onclick = run;
    return button;
  }

  function render(host, tasks, {narrow, activeGroup, locate, processing}) {
    const panel = element('div', 'task-overview');
    panel.append(element('h2', '', '任务概览'));
    const toggle = element('button', 'overview-toggle', '任务概览');
    toggle.type = 'button';
    toggle.dataset.overview = 'toggle';
    toggle.setAttribute('aria-expanded', String(host.dataset.expanded === 'true'));
    toggle.onclick = () => {
      host.dataset.expanded = String(host.dataset.expanded !== 'true');
      toggle.setAttribute('aria-expanded', host.dataset.expanded);
      host.scrollTop = 0;
    };
    panel.append(toggle);
    const rows = [...tasks].sort((a, b) => String(b.updated_at || '').localeCompare(a.updated_at || ''));
    const sections = new Map();
    const recent = [], running = [];
    const since = new Date();
    since.setHours(0, 0, 0, 0);
    since.setDate(since.getDate() - 6);
    const now = Date.now();
    const metrics = [0, 0, 0];
    for (const task of rows) {
      const key = reason(task);
      if (key) sections.set(key, (sections.get(key) || 0) + 1);
      if (processing.includes(task.status)) running.push(task);
      const doc = task.kind === 'transcription' && task.status === 'done' && (task.raw_path || task.final_path);
      if (doc) recent.push(task);
      const updated = Date.parse(String(task.updated_at || '').replace(' ', 'T'));
      if (updated >= since && updated <= now && !task.is_gallery) {
        if (doc) metrics[0]++;
        else if (task.kind === 'download' && task.status === 'done') metrics[1]++;
        else if (task.status === 'failed') metrics[2]++;
      }
    }
    function block(title) {
      const section = element('section', 'overview-section');
      section.append(element('h3', '', title));
      panel.append(section);
      return section;
    }
    if (tasks.length) {
      const area = block('近 7 天更新');
      area.title = '仅统计工作台未归档的音视频任务，按最后更新时间计算';
      const stats = element('div', 'overview-stats');
      ['已出文稿', '仅下载完成', '失败'].forEach((label, i) => {
        const value = element('div', '', label);
        value.prepend(element('strong', '', metrics[i]));
        stats.append(value);
      });
      area.append(stats);
    }
    if (running.length) {
      const area = block('处理中');
      for (const task of running.slice(0, 2)) {
        const progress = Math.min(100, Math.max(0, Math.round((Number(task.progress) || 0) * 100)));
        area.append(action(task.task_id, task.display_title, task.kind === 'download' ? 'download' : 'tasks',
          () => locate(task.task_id), progress + '%'));
      }
    }
    if (sections.size) {
      const area = block('按原因查看');
      for (const [key, count] of [...sections].sort((a, b) => b[1] - a[1])) {
        const button = action(key, groups[key], key === 'browser' ? 'browser' : key === 'editing' ? 'tidy' : 'tasks',
          () => narrow(activeGroup === key ? '' : key), count);
        button.setAttribute('aria-pressed', String(activeGroup === key));
        area.append(button);
      }
    }
    const last = window.Library?.currentTaskId?.();
    const resume = recent.find(task => task.task_id === last);
    if (recent.length) {
      const area = block('最近文稿');
      const selected = resume ? [resume, ...recent.filter(task => task !== resume)] : recent;
      for (const task of selected.slice(0, 3)) {
        const button = action(task.task_id, task.display_title, 'document',
          () => MaterialNavigation.go('library', {taskIds: [task.task_id]}), task === resume ? '接着读' : '');
        button.classList.add('overview-document');
        area.append(button);
      }
    }
    const bottom = element('div', 'overview-hints');
    bottom.innerHTML = '<div>勾选多项，批量处理。</div><div class="overview-hint-keys"><span><kbd>Ctrl+A</kbd> 全选当前列表</span><span><kbd>Esc</kbd> 清空</span></div>';
    panel.append(bottom);
    host.replaceChildren(panel);
  }
  return {groups, reason, matcher, render};
})();

// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
'use strict';

window.TranscriptExcerpts = (() => {
  const t = (zh, en) => I18n.language === 'en' ? en : zh;
  const available = info => info?.code === 'ready' && !!info.frame_revision && !!info.cues?.length;
  const max = 12;

  function message(code) {
    if (code === 'source_changed' || code === 'timeline_changed' || code === 'no_timeline')
      return t('视频或时间轴已改变，请重新打开文稿。', 'Reopen the document to check the updated source.');
    if (code === 'missing_source') return t('请先重新关联源视频。', 'Relink the original video first.');
    if (code === 'busy') return t('正在解码其他片段，请稍后再试。', 'Decoder busy. Try again shortly.');
    if (code === 'file_exists') return t('文件已存在，请换一个名字保存。', 'Choose a new file name to keep the existing file.');
    if (code === 'export_failed') return t('未能保存，请检查文件夹权限。', 'Could not save. Check the folder permissions.');
    return t('无法提取画面，请检查源视频。', 'Could not read the frame. Check the original video.');
  }

  function open({taskId, root, info, index}) {
    if (!available(info) || !info.cues[index] || !root.isConnected) return;
    const selected = new Set([index]);
    const dialog = document.createElement('dialog');
    dialog.className = 'transcript-excerpt';
    dialog.setAttribute('aria-label', t('图文摘录', 'Illustrated excerpt'));
    dialog.innerHTML = '<header><strong data-i18n-skip></strong><button class="icon-btn" type="button" data-close>×</button></header>' +
      '<figure><img hidden><figcaption><time></time><p data-i18n-skip></p></figcaption></figure>' +
      '<div role="status"></div><footer><button type="button" class="btn ghost" data-prev></button>' +
      '<button type="button" class="btn ghost" data-next></button><label><input type="checkbox"><span></span></label>' +
      '<button type="button" class="btn primary" data-save></button></footer>';
    const el = selector => dialog.querySelector(selector);
    const prev = el('[data-prev]'), next = el('[data-next]'), save = el('[data-save]');
    const checked = el('input'), image = el('img'), status = el('[role=status]');
    const total = info.cues.length;
    let ready = false, busy = false;
    el('[data-close]').setAttribute('aria-label', t('关闭', 'Close'));
    el('[data-close]').onclick = () => dialog.close();
    image.alt = t('原片画面', 'Frame from the original video');
    prev.textContent = t('上一句', 'Previous');
    next.textContent = t('下一句', 'Next');
    el('label span').textContent = t('收录此句', 'Include this cue');
    dialog.addEventListener('close', () => dialog.remove(), {once:true});
    document.body.append(dialog);
    dialog.showModal();

    function update() {
      checked.checked = selected.has(index);
      checked.disabled = busy || !ready || (!checked.checked && selected.size >= max);
      prev.disabled = busy || index <= 0;
      next.disabled = busy || index >= total - 1;
      save.disabled = busy || !selected.size;
      save.textContent = t('导出图文稿', 'Save HTML') + ' (' + selected.size + ')';
    }

    async function request(exporting) {
      if (busy || !dialog.open) return;
      busy = true;
      if (!exporting) {
        ready = false;
        image.hidden = true;
        image.removeAttribute('src');
        el('time').textContent = el('p').textContent = '';
        status.textContent = t('正在读取画面…', 'Reading frame…');
      } else status.textContent = t('正在准备图文稿…', 'Preparing HTML…');
      update();
      try {
        const indices = exporting ? [...selected].sort((a,b) => a-b) : [index];
        const result = await AppApi.transcriptExcerpt(taskId, info.frame_revision, indices, exporting);
        if (!dialog.open) return;
        if (!result?.ok) {
          status.textContent = result?.cancelled ? '' : message(result?.code);
          if (!exporting) selected.delete(index);
          return;
        }
        if (exporting) {
          dialog.close();
          toast(t('已保存图文稿', 'Saved illustrated excerpt'));
          return;
        }
        const cue = result.entries[0];
        image.src = cue.image;
        image.hidden = false;
        el('strong').textContent = result.title;
        el('time').textContent = cue.range;
        el('p').textContent = cue.text;
        el('figure').scrollTop = 0;
        status.textContent = selected.size >= max ? t('每次最多导出 12 句。', 'Up to 12 cues per export.') : '';
        ready = true;
      } catch {
        if (!exporting) selected.delete(index);
        status.textContent = message(exporting ? 'export_failed' : 'no_frame');
      } finally {
        busy = false;
        update();
      }
    }
    prev.onclick = () => { index--; request(false); };
    next.onclick = () => { index++; request(false); };
    checked.onchange = () => {
      if (checked.checked) selected.add(index);
      else selected.delete(index);
      status.textContent = '';
      update();
    };
    save.onclick = () => request(true);
    request(false);
  }

  function attach({taskId, root, info}) {
    if (!available(info)) return;
    const bar = root.nextElementSibling;
    const actions = bar?.querySelector('.replay-actions');
    if (!actions || !root.querySelector('[data-replay-index]')) return;
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'btn ghost small';
    button.dataset.replayAction = 'frame';
    button.textContent = t('画面与摘录', 'Frame & quote');
    button.hidden = true;
    actions.insertBefore(button, actions.querySelector('[data-replay-action=stop]'));
    // Playback clears its highlight when the short clip ends. Retain the original
    // cue index, never an expanded audio range or an unrelated verification point.
    let index;
    new MutationObserver(() => {
      if (bar.dataset.state === 'ended') return;
      const cue = root.querySelector('.is-replaying[data-replay-index]');
      index = cue ? Number(cue.dataset.replayIndex) : undefined;
      button.hidden = !info.cues[index];
    }).observe(bar, {attributes:true, attributeFilter:['data-state']});
    button.onclick = () => {
      TranscriptReplay.stop();
      open({taskId, root, info, index});
    };
  }

  return {available, attach, open};
})();

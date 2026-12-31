// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
'use strict';

// Look up actual ASR cues, not word-level timestamps inferred from a rewrite.
window.ReaderSources = (() => {
  const t = (zh, en) => I18n.language === 'en' ? en : zh;
  // A space between Latin words or numbers is significant (e.g. "12 34" vs "1234").
  const normalize = text => text.trim().replace(/\s+/gu, ' ')
    .replace(/(?<=[\p{Script=Han}，。！？、；：]) | (?=\p{Script=Han})/gu, '').toLowerCase();
  const clock = seconds => {
    const ms = Math.round(seconds * 1000);
    const pad = n => String(n).padStart(2, '0');
    return pad(Math.floor(ms / 3600000)) + ':' + pad(Math.floor(ms / 60000) % 60) + ':' +
      pad(Math.floor(ms / 1000) % 60) + (ms % 1000 ? '.' + String(ms % 1000).padStart(3,'0') : '');
  };

  function find(text, lines, cues) {
    const needle = normalize(text);
    if (needle.length < 2 || !Array.isArray(cues) || lines.length !== cues.length) return [];
    const segments = lines.map(normalize);
    for (let i = 1; i < segments.length; i++) {
      if (/[\p{Script=Latin}\d]$/u.test(segments[i-1]) && /^[\p{Script=Latin}\d]/u.test(segments[i]))
        segments[i] = ' ' + segments[i];
    }
    const joined = segments.join('');
    const hits = [];
    // A phrase can straddle more than one cue. Keep repeated appearances distinct.
    let offset = 0, index = 0;
    for (let pos = joined.indexOf(needle); pos >= 0 && hits.length < 12;) {
      while (index < segments.length && offset + segments[index].length <= pos) offset += segments[index++].length;
      let end = index, limit = offset + segments[index].length;
      while (limit < pos + needle.length && end + 1 < segments.length) limit += segments[++end].length;
      hits.push({index, end, exact:true});
      pos = joined.indexOf(needle, Math.max(pos + 1, offset + segments[index].length));
    }
    if (hits.length || needle.length < 5) return hits;

    // Shared phrases are leads only. Do not treat them as a verbatim citation.
    const words = new Set();
    const clean = s => s.replace(/[\p{P}\p{S}]/gu, '');
    const phrase = clean(needle);
    for (let i = 0; i + 3 <= phrase.length; i++) words.add(phrase.slice(i,i+3));
    for (let i = 0; i < segments.length; i++) {
      const part = clean(segments[i]);
      const shared = new Set();
      for (let j = 0; j + 3 <= part.length; j++) {
        const token = part.slice(j,j+3);
        if (words.has(token)) shared.add(token);
      }
      if (shared.size >= 2 && (shared.size >= 4 || shared.size * 2 >= Math.min(words.size, part.length - 2)))
        hits.push({index:i, end:i, exact:false, score:shared.size});
    }
    return hits.sort((a,b) => b.score - a.score || a.index - b.index).slice(0,6);
  }

  function close() {
    const panel = document.getElementById('readerSources');
    if (!panel) return;
    panel.remove();
    window.TranscriptReplay?.stop();
  }

  // Emphasize the same type of detail in the transcript without asserting
  // which amount, date or name in a rewritten sentence is the right one.
  function renderQuote(paragraph, quote, target) {
    if (!target) { paragraph.textContent = quote; return; }
    const terms = target.kind === 'name' ? [target.text.slice(target.start,target.end)] : [];
    let offset = 0;
    for (const hit of FactCandidates.find(quote,terms)) {
      if (hit.kind !== target.kind) continue;
      const mark = document.createElement('mark');
      mark.textContent = quote.slice(hit.start,hit.end);
      paragraph.append(quote.slice(offset,hit.start),mark);
      offset = hit.end;
    }
    paragraph.append(quote.slice(offset));
  }

  async function show({taskId, title, text, root, fact}) {
    close();
    window.TranscriptReplay?.stop();
    const panel = document.createElement('section');
    panel.id = 'readerSources';
    panel.setAttribute('aria-label', t('原声查证','Check source'));
    panel.innerHTML = '<div class="source-tools"><strong></strong><input type="search" maxlength="4000" autocomplete="off">' +
      '<button class="btn ghost small" type="button" data-find></button><button class="icon-btn" type="button" data-close>×</button></div>' +
      '<div class="source-cues" role="status"></div>';
    const input = panel.querySelector('input');
    const list = panel.querySelector('.source-cues');
    const closeButton = panel.querySelector('[data-close]');
    const lookup = panel.querySelector('[data-find]');
    panel.querySelector('strong').textContent = t('原声查证','Source');
    input.setAttribute('aria-label',t('在原声中查找','Search transcript'));
    input.value = text.replace(/\s+/g,' ').trim().slice(0,4000);
    input.placeholder = t('输入原话或关键词','Search a phrase');
    closeButton.setAttribute('aria-label',t('关闭原声查证','Close source lookup'));
    closeButton.onclick = () => { close(); root.focus({preventScroll:true}); };
    lookup.textContent = t('查找','Find');
    lookup.disabled = true;
    panel.onkeydown = event => {
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); closeButton.click(); }
      if (event.key === 'Enter' && event.target === input && !event.isComposing) lookup.click();
    };
    root.before(panel);
    list.textContent = t('正在读取原声时间轴…','Reading transcript…');
    let data;
    try { data = await AppApi.transcriptTimeline(taskId); }
    catch { if (panel.isConnected) list.textContent = t('原声时间轴读取失败','Could not load the transcript'); return; }
    if (!panel.isConnected) return;
    const info = data?.replay;
    if (!data?.ok || data.task_id !== taskId || info?.code !== 'ready' || !info.timeline) {
      list.textContent = info?.code === 'missing_source'
        ? t('源媒体缺失，请先重新关联文件。','Relink the missing media to listen.')
        : t('没有可核对的原声时间轴。','No source timeline available.');
      return;
    }
    const lines = data.text.split('\n');
    let originalQuery;
    function render(target, autoplay = false) {
      window.TranscriptReplay?.stop();
      list.replaceChildren();
      const result = target && FactSources.find(target, lines, info.cues);
      if (result) originalQuery = input.value = result.query;
      const matches = result ? result.matches : find(input.value, lines, info.cues);
      if (!matches.length) {
        list.textContent = t('没有可靠匹配。试试更短的原句、专名或数字。','No reliable match. Try a shorter phrase, name or number.');
        return;
      }
      const label = document.createElement('p');
      label.className = 'source-label';
      label.textContent = matches[0].exact ? t('原文匹配','Text matches') : t('相近片段，请回听核对','Possible matches · listen to verify');
      if (target && matches.length > 1 && matches[0].exact)
        label.textContent = t('原句出现多次，请选择要听的位置','Repeated sentence. Choose a passage.');
      if (target && autoplay) {
        // Keep the selected sentence visible below even with playback controls open.
        panel.querySelector('strong').hidden = input.hidden = true;
        input.before(label);
      } else list.append(label);
      for (const {index, end} of matches) {
        const block = document.createElement('div');
        block.className = 'source-cue';
        const first = info.cues[index], last = info.cues[end];
        const bounds = clock(first[0]) + '–' + clock(last[1]);
        const quote = lines.slice(index,end+1).join('\n');
        const paragraph = document.createElement('p');
        paragraph.dataset.i18nSkip = '';
        renderQuote(paragraph, quote, target);
        const buttons = document.createElement('div');
        buttons.className = 'source-tools';
        const short = last[1] - first[0] > 90;
        const play = window.TranscriptReplay.timecode(short ? clock(first[0]) + '–' + clock(first[1]) : bounds, taskId);
        if (play) {
          play.className = 'btn ghost small';
          if (short) play.textContent = t('回听首句','Play first cue') + ' ' + clock(first[0]);
          buttons.append(play);
          if (autoplay && matches.length === 1 && matches[0].exact && !short) play.click();
        }
        const action = (title, fn) => {
          const b = document.createElement('button');
          b.type = 'button'; b.className = 'btn ghost small'; b.textContent = title;
          b.onclick = fn; buttons.append(b);
        };
        if (index > 0 || end + 1 < lines.length) {
          const around = document.createElement('p');
          around.className = 'source-context'; around.hidden = true; around.dataset.i18nSkip = '';
          around.textContent = [lines[index-1], '…', lines[end+1]].filter(Boolean).join(' ');
          action(t('上下文','Context'), e => {
            around.hidden = !around.hidden;
            e.currentTarget.setAttribute('aria-expanded',String(!around.hidden));
          });
          block.append(around);
        }
        action(t('复制原话','Copy quote'), () => copyText('「' + quote + '」\n— ' + title + ' [' + bounds + ']', t('已复制原话与出处','Copied with source')));
        if (window.TranscriptExcerpts?.available(info)) {
          action(t('画面','Frame'), () => {
            window.TranscriptReplay.stop();
            TranscriptExcerpts.open({taskId,root,info,index});
          });
        }
        block.prepend(paragraph);
        block.append(buttons);
        list.append(block);
      }
      list.scrollTop = 0;
    }
    lookup.disabled = false;
    lookup.onclick = () => {
      if (input.hidden) {
        panel.querySelector('.source-label').remove();
        panel.querySelector('strong').hidden = input.hidden = false;
        input.focus({preventScroll:true});
        input.select();
      } else render(input.value === originalQuery ? fact : null);
    };
    render(fact, Boolean(fact));
    if (!fact) {
      input.focus({preventScroll:true});
      input.select();
    }
  }
  return {show,close,find};
})();

// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
'use strict';

// Only the current search choice lives between views. Re-read the selected
// version each time; never replace a missing version with a more recent draft.
window.PassageBoard = (() => {
  const t = (zh,en) => I18n.language === 'en' ? en : zh;
  function element(tag, cls, text='') {
    const el = document.createElement(tag);
    el.className = cls;
    el.textContent = text;
    return el;
  }
  function button(key, label, action) {
    const b = element('button','btn ghost',label);
    b.type = 'button';
    b.setAttribute('data-passage-'+key,'');
    b.onclick = action;
    return b;
  }

  function open(host, entries, onPassage, back, restore) {
    const mask = element('div','passage-page');
    mask.setAttribute('aria-label',t('原文对照','Compare passages'));
    mask.innerHTML = '<div class="passage-scroll" tabindex="0"><div class="passage-board"></div></div><footer></footer>';
    host.append(mask);
    mask.onkeydown = event => {
      if (event.key === 'Escape') { event.preventDefault(); change.click(); }
    };
    const board = mask.querySelector('.passage-board');
    const foot = mask.querySelector('footer');
    const rows = [];
    const copy = button('copy',t('带出处复制','Copy with sources'), () => {
      const text = rows.map(({current}) => current.plain + '\n— ' + current.source).join('\n\n');
      copyText(text,t('已复制对照片段与出处','Copied passages with sources'));
    });
    copy.disabled = true;
    copy.title = t('仅复制所示片段和出处，不含个人批注','Copies the passages and source labels, excluding notes');
    const change = button('back',t('调整选择','Change selection'), () => { mask.remove(); back(); });
    foot.append(change,copy);
    function sync() {
      copy.disabled = rows.length !== entries.length || rows.some(row => !row.current);
    }

    const initial = [];
    for (const {pick,doc,clip,label} of entries) {
      const item = element('section','passage-source');
      const row = {current:null, serial:0};
      rows.push(row);
      const title = clip?.title || doc?.title || pick.id;
      const heading = element('h3','',title);
      heading.dataset.i18nSkip = '';
      const where = element('div','passage-origin');
      where.dataset.i18nSkip = '';
      const text = element('p','passage-text');
      text.dataset.i18nSkip = '';
      const controls = element('div','passage-controls');
      function visit(listen) {
        if (!row.current) return;
        onPassage(row.current,listen);
      }
      const jump = button('open',t('回到原文','Open source'),() => visit(false));
      const listen = button('listen',t('找原声','Find audio'),() => visit(true));
      const hit = pick.hit;
      const matches = hit?.matches || [];
      const step = element('div','passage-step');
      if (matches.length > 1) {
        const prev = button('prev','‹',() => move(-1));
        const next = button('next','›',() => move(1));
        prev.setAttribute('aria-label',t('上一处命中','Previous match'));
        next.setAttribute('aria-label',t('下一处命中','Next match'));
        const pos = element('span','');
        pos.setAttribute('role','status');
        function move(delta) {
          pick.index = (pick.index+delta+matches.length) % matches.length;
          render(true);
        }
        step.append(prev,pos,next);
      }
      controls.append(jump,listen);
      const header = element('div','passage-header');
      header.append(heading,step);
      item.append(header,where,text);
      if (clip?.note) {
        const note = element('aside','passage-note');
        const body = element('span','',clip.note);
        body.dataset.i18nSkip = '';
        note.append(element('strong','',t('批注','Note')),body);
        item.append(note);
      }
      item.append(controls);
      board.append(item);

      function reveal() {
        const mark = text.querySelector('mark');
        (mark || item).scrollIntoView({block:'nearest',inline:'nearest'});
      }
      async function render(moved=false) {
        const request = ++row.serial;
        const index = pick.index;
        if (step.firstChild) step.querySelector('span').textContent = (index+1)+' / '+matches.length+(hit.has_more_matches?'+':'');
        jump.disabled = listen.disabled = true;
        row.current = null;
        sync();
        const match = matches[index] || null;
        const tab = clip?.tab || match?.tab || pick.tab;
        const versionId = clip?.versionId || match?.version_id || '';
        const version = clip ? LibraryClips.version(clip) : ({
          final:t('整理稿','Edited draft'), raw:t('原始转写','Transcript'),
          timeline:t('原声时间轴','Transcript cues'), distill:t('精简稿','Distilled draft'),
        })[tab];
        const meta = [label,clip && t('摘录','Clip'),version,match?.version_label,
          !clip && !match && (hit?.metadata_match ? t('仅标题或标签命中，显示开头','Metadata match, showing opening') : t('开头','Opening')),
          clip && !doc && pick.id !== FirstRead.id && t('原文不可用','Source unavailable')].filter(Boolean).join(' / ');
        where.textContent = [clip?.topic,meta].filter(Boolean).join(' / ');
        let quote;
        if (clip) {
          quote = clip.text;
          text.textContent = quote;
        } else {
          text.textContent = t('正在读取…','Loading…');
          const id = pick.id;
          let data;
          try {
            data = tab === 'timeline' ? await AppApi.transcriptTimeline(id)
              : await AppApi.reader(id,tab,!!match,versionId);
          } catch { data = null; }
          if (request !== row.serial || !mask.isConnected) return;
          const valid = data?.ok && data.task_id === id && data.tab === tab &&
            (!versionId || data.distill_run_id === versionId);
          const passage = valid && PassageContext.preview(data.text,match);
          if (!passage || !(passage.before+passage.focus+passage.after).trim()) {
            text.textContent = t('原文已变更或版本不可用，请重新搜索。','Source changed or version unavailable. Search again.');
            return;
          }
          quote = passage.before+passage.focus+passage.after;
          const {before,focus,after} = PassageContext.display(passage,tab);
          text.replaceChildren(before);
          if (focus) text.append(element('mark','',focus));
          text.append(after);
        }
        text.scrollTop = 0;
        const mark = text.querySelector('mark');
        if (mark && text.scrollHeight > text.clientHeight) {
          const top = mark.getBoundingClientRect().top-text.getBoundingClientRect().top;
          text.scrollTop = Math.max(0,top-text.clientHeight/2);
        }
        const source = t('《'+title+'》',title)+'  '+meta;
        row.current = {pick,id:pick.id,clip,match,index,hit,tab,versionId,quote,source,plain:text.textContent};
        jump.disabled = !doc && pick.id !== FirstRead.id;
        listen.disabled = jump.disabled || (clip && clip.translationView !== 'off');
        sync();
        if (moved) reveal();
      }
      initial.push(render());
      if (pick === restore) {
        item.tabIndex = -1;
        item.focus({preventScroll:true});
        row.reveal = reveal;
      }
    }
    const restored = rows.find(row => row.reveal);
    if (restored) Promise.all(initial).then(() => { if (mask.isConnected) restored.reveal(); });
    else change.focus({preventScroll:true});
  }
  return {open};
})();

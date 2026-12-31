// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
'use strict';

window.LibraryExplore = (() => {
  const t = (zh, en) => I18n.language === 'en' ? en : zh;
  const node = (tag, cls, text) => {
    const el = document.createElement(tag);
    el.className = cls;
    el.textContent = text;
    return el;
  };
  // Keep only the current session's choices. A later search must not change
  // the passage or the version the user picked in an earlier result set.
  const selections = new Map();
  let query = '', mode = 'docs', topic = '', lastPick;
  const key = item => item.clipId != null ? 'clip:'+item.clipId : JSON.stringify([item.id,item.term]);
  let bookmark;
  function rememberPage(host) {
    const list = host.querySelector('.research-list');
    if (list?.clientHeight) bookmark = {top:list.scrollTop,count:list.querySelectorAll('.research-item').length,query,mode,topic};
  }

  function open(context) {
    const {docs,onRead,onSynthesize,onResume,onPassage,onClip,options,host} = context;
    if (options?.clips) {
      mode = 'clips';
      query = options.clips.query;
      topic = options.clips.topic;
      bookmark = null;
    }
    const mask = node('div','explore-page','');
    host.replaceChildren(mask);
    mask.innerHTML =
      '<div class="research-panel"><div class="research-kinds"></div><div class="research-tools">' +
      '<input type="search" autocomplete="off" maxlength="1000" autofocus><select hidden></select></div>' +
      '<div class="research-stats" role="status"></div><div class="research-list" tabindex="0"></div></div><footer>' +
      '<button class="btn ghost" type="button" data-clear></button>' +
      '<button class="btn ghost" type="button" data-compare disabled></button>' +
      '<button class="btn primary" type="button" data-local-compare disabled></button></footer>';
    const panel = mask.querySelector('.research-panel');
    const input = panel.querySelector('input');
    const topics = panel.querySelector('select');
    const list = panel.querySelector('.research-list');
    const stats = panel.querySelector('.research-stats');
    const compare = mask.querySelector('[data-compare]');
    const local = mask.querySelector('[data-local-compare]');
    const clear = mask.querySelector('[data-clear]');
    const kinds = panel.querySelector('.research-kinds');
    const all = new Map(docs.map(doc => [doc.task_id,doc]));
    // Number namesakes across the library, so filtering and picking in a
    // different order cannot change the labels of their excerpts.
    const names = new Map(), labels = new Map();
    for (const doc of docs) {
      if (!doc.title) continue;
      if (!names.has(doc.title)) names.set(doc.title,[]);
      names.get(doc.title).push(doc.task_id);
    }
    for (const ids of names.values()) {
      if (ids.length < 2) continue;
      ids.sort().forEach((id,i) => {
        const stamp = (all.get(id).updated_at || '').replace('T',' ').slice(0,16);
        labels.set(id,[t('同名稿 ','Namesake ')+(i+1),stamp].filter(Boolean).join(' / '));
      });
    }
    const eligible = doc => doc?.status === 'done' && (doc.has_final || doc.has_raw);
    for (const [k,pick] of selections)
      if (pick.clipId == null && !eligible(all.get(pick.id))) selections.delete(k);
    let serial = 0, timer, chosenOnly = false, clips;
    const chosen = node('button','btn ghost small','');
    chosen.type = 'button';
    for (const [kind,label] of [['docs',t('文稿','Documents')],['clips',t('摘录','Clips')]]) {
      const tab = node('button','btn ghost',label);
      tab.type = 'button';
      tab.dataset.researchKind = kind;
      tab.onclick = () => { mode = kind; chosenOnly = false; render(); };
      kinds.append(tab);
    }
    kinds.append(chosen);
    chosen.onclick = () => { chosenOnly = !chosenOnly; render(); };
    local.textContent = t('并排对照','Compare');
    local.title = t('在本机对照所选片段，不调用 AI','Compare locally without AI');
    clear.textContent = t('清空选择','Clear selection');
    compare.textContent = t('联合提炼…','Synthesize…');
    topics.setAttribute('aria-label',t('摘录主题','Clip topic'));
    topics.onchange = () => { topic = topics.value; render(); };
    input.value = query;
    if (onResume) {
      const resume = node('button','btn ghost small',t('返回提炼结果','Last synthesis'));
      resume.type = 'button';
      resume.onclick = () => { closeModal(); onResume(); };
      chosen.before(resume);
    }

    const hasClip = () => [...selections.values()].some(p => p.clipId != null);
    function sync() {
      const n = selections.size;
      const uniqueDocs = new Set([...selections.values()].map(p => p.id));
      compare.hidden = mode === 'clips' || hasClip() || uniqueDocs.size < n;
      compare.disabled = compare.hidden || n < 2;
      local.disabled = n < 2 || (hasClip() && !clips);
      clear.disabled = !n;
      chosen.textContent = chosenOnly ? t('继续选择','Keep selecting') : t('已选 ','Selected ') + n + ' / 10';
      chosen.setAttribute('aria-pressed',String(chosenOnly));
      chosen.disabled = !n && !chosenOnly;
      for (const tab of kinds.querySelectorAll('[data-research-kind]'))
        tab.setAttribute('aria-pressed',String(!chosenOnly && mode === tab.dataset.researchKind));
      for (const box of list.querySelectorAll('input[type=checkbox]')) box.disabled = !box.checked && n >= 10;
    }

    function row(pick) {
      const doc = all.get(pick.id);
      const clip = clips?.get(pick.clipId);
      const hit = pick.hit;
      const el = node('div','research-item','');
      const title = clip?.title || doc?.title || pick.id;
      if (clip || eligible(doc)) {
        const checkbox = document.createElement('input');
        checkbox.type = 'checkbox'; checkbox.checked = selections.has(key(pick));
        checkbox.setAttribute('aria-label',[t('选择 ','Select ') + title,labels.get(pick.id)].filter(Boolean).join(' '));
        checkbox.onchange = () => {
          if (checkbox.checked) selections.set(key(pick),pick); else selections.delete(key(pick));
          if (chosenOnly) render(); else sync();
        };
        el.append(checkbox);
      }
      const link = node('button','research-link','');
      link.type = 'button';
      link.dataset.i18nSkip = '';
      link.append(node('strong','',title));
      if (labels.has(pick.id)) link.append(node('span','research-details',labels.get(pick.id)));
      if (clip) {
        link.append(node('span','research-details',[clip.topic,LibraryClips.version(clip),
          !doc && pick.id !== FirstRead.id && t('原文不可用','Source unavailable')].filter(Boolean).join(' / ')));
        const needle = query.trim().toLowerCase();
        function excerpt(value, label) {
          const start = needle ? value.toLowerCase().indexOf(needle) : -1;
          const span = node('span','research-quote',label);
          if (start < 0) span.append(value.slice(0,155)+(value.length > 155?'…':''));
          else span.append((start > 42?'…':'')+value.slice(Math.max(0,start-42),start),
            node('mark','',value.slice(start,start+needle.length)),
            value.slice(start+needle.length,start+needle.length+80)+(value.length>start+needle.length+80?'…':''));
          link.append(span);
        }
        excerpt(clip.text,'');
        if (clip.note) excerpt(clip.note,t('批注　','Note  '));
        link.disabled = !doc && pick.id !== FirstRead.id;
        link.onclick = () => onClip(clip);
      } else {
        if (hit?.matches?.length) DocumentSearch.preview(link,hit);
        else link.append(node('span','research-details',(doc.tags || []).join(' / ') || (doc.updated_at || '').slice(0,10)));
        const other = [...selections.values()].filter(s => s.clipId == null && s.id === pick.id && s.term !== pick.term);
        if (other.length && !chosenOnly) link.append(node('span','research-details',
          t('已另选 ','Also selected ') + other.map(s => s.term || t('开头','Opening')).join(' / ')));
        link.onclick = () => onRead(doc, hit?.matches?.length ? hit : null);
      }
      el.append(link);
      return el;
    }

    function showBoard(restore) {
      const entries = [...selections.values()].map(pick =>
        ({pick,doc:all.get(pick.id),clip:clips?.get(pick.clipId),label:labels.get(pick.id)}));
      if (entries.length < 2 || entries.some(e => e.pick.clipId != null && !e.clip)) return;
      // Returning from the reader creates a fresh list before the board.
      // Keep the original page position until that list has rows again.
      if (list.children.length) rememberPage(host);
      mask.hidden = true;
      PassageBoard.open(host,entries,(item,listen) => {
        lastPick = item.pick;
        onPassage(item,listen);
      },() => {
        mask.hidden = false;
        if (!list.children.length) render();
        else if (bookmark) list.scrollTop = bookmark.top;
        local.focus({preventScroll:true});
      },restore);
    }

    async function render(resume=false) {
      clearTimeout(timer);
      const ticket = ++serial;
      const current = () => mask.isConnected && serial === ticket;
      const q = query.trim();
      const inClips = mode === 'clips';
      const tools = panel.querySelector('.research-tools');
      tools.hidden = chosenOnly;
      input.placeholder = inClips ? t('搜索摘录、出处和批注','Search clips, sources and notes')
        : t('在全部文稿中找原话、标题或标签','Search phrases, titles or tags');
      input.setAttribute('aria-label',input.placeholder);
      topics.hidden = !inClips || chosenOnly || !clips;
      list.replaceChildren(); stats.textContent = t('正在查找…','Searching…');
      sync();
      let hits;
      try {
        if (!clips && (inClips || hasClip())) {
          const data = await AppApi.libraryClips();
          if (!current()) return;
          if (!data?.ok || !Array.isArray(data.clips)) throw new Error('Clips unavailable');
          clips = new Map(data.clips.map(c => [c.clipId,c]));
          for (const [k,pick] of selections)
            if (pick.clipId != null && clips.get(pick.clipId)?.id !== pick.id) selections.delete(k);
          const names = [...new Set(data.clips.map(c => c.topic).filter(Boolean))].sort((a,b)=>a.localeCompare(b));
          topics.replaceChildren(new Option(t('全部主题','All topics'),''),...names.map(n => new Option(n,n)));
          topics.value = topic = names.includes(topic) ? topic : '';
          topics.hidden = !inClips || chosenOnly;
          sync();
        }
        if (resume && selections.size >= 2) { showBoard(lastPick); return; }
        if (!chosenOnly && !inClips && q) hits = await DocumentSearch.fetchResults(q,current);
      } catch {
        if (current()) stats.textContent = t('检索失败，请稍后重试。','Search failed. Try again.');
        return;
      }
      if (!current()) return;
      let rows;
      if (chosenOnly) rows = [...selections.values()];
      else if (inClips) {
        const needle = q.toLowerCase();
        rows = [...clips.values()].filter(c => (!topic || topic === c.topic) && (!needle ||
          [c.text,c.title,c.topic,c.note,LibraryClips.version(c)].some(s => s?.toLowerCase().includes(needle))))
          .map(c => ({id:c.id,clipId:c.clipId,index:0}));
      } else rows = docs.filter(d => !hits || hits.has(d.task_id)).map(d => ({
        id:d.task_id,hit:hits?.get(d.task_id),term:q,index:0,tab:d.has_final?'final':'raw',
      }));
      const count = chosenOnly ? t(' 项已选',' selected') : inClips ? t(' 条摘录',' clips') : t(' 篇文稿',' documents');
      stats.textContent = rows.length ? rows.length + count + t('，选 2 到 10 项在本机对照','. Select 2–10 to compare locally')
        : chosenOnly ? t('尚未选择','Nothing selected')
        : inClips ? t('没有匹配的摘录','No matching clips') : t('没有匹配的文稿','No matching documents');
      let start = 0;
      function more(size = 50) {
        const end = Math.min(rows.length,start + size);
        for (;start < end;start++) list.append(row(rows[start]));
        if (end < rows.length) {
          const show = node('button','btn ghost',t('显示更多','Show more'));
          show.type = 'button';
          show.onclick = () => { show.remove(); more(); };
          list.append(show);
        }
        sync();
      }
      const restore = bookmark?.query === query && bookmark.mode === mode && bookmark.topic === topic && !chosenOnly;
      more(restore ? Math.max(50,bookmark.count) : 50);
      list.scrollTop = restore ? bookmark.top : 0;
      bookmark = null;
    }
    input.oninput = () => {
      ++serial; query = input.value;
      list.replaceChildren(); stats.textContent = t('正在查找…','Searching…');
      clearTimeout(timer); timer = setTimeout(() => { if (mask.isConnected) render(); },170);
    };
    clear.onclick = () => { selections.clear(); lastPick = null; chosenOnly = false; render(); };
    compare.onclick = () => onSynthesize([...selections.values()].map(pick => all.get(pick.id)));
    local.onclick = () => showBoard();
    render(options?.resume);
    if (mask.isConnected) { input.focus(); input.select(); }
  }

  // Link only the sources actually read by the server in this run. Generated
  // title mentions cannot choose an arbitrary document, path, or URL.
  function citations(root, refs, onRead) {
    if (!refs?.length) return;
    const byTitle = new Map();
    const links = node('div','research-refs','');
    const button = (ref,label) => {
      const b = node('button','research-ref',label); b.type = 'button';
      b.dataset.i18nSkip = '';
      b.title = t('打开来源文稿','Open source document');
      b.onclick = () => { closeModal(); onRead(ref); };
      return b;
    };
    for (const [i,ref] of refs.entries()) {
      byTitle.set(ref.title,byTitle.has(ref.title) ? null : ref);
      links.append(button(ref,(i+1) + '. ' + ref.title));
    }
    const walker = document.createTreeWalker(root,NodeFilter.SHOW_TEXT);
    const texts = [];
    while (walker.nextNode()) {
      if (!walker.currentNode.parentElement.closest('a,code,pre,button') && walker.currentNode.data.includes('《'))
        texts.push(walker.currentNode);
    }
    for (const text of texts) {
      const pieces = document.createDocumentFragment();
      let start = 0;
      for (const match of text.data.matchAll(/《([^《》\n]+)》/gu)) {
        const ref = byTitle.get(match[1]);
        if (!ref) continue;
        pieces.append(text.data.slice(start,match.index),button(ref,match[0]));
        start = match.index + match[0].length;
      }
      if (start) { pieces.append(text.data.slice(start)); text.replaceWith(pieces); }
    }
    root.append(node('strong','research-heading',t('本次使用的文稿','Source documents')),links);
  }

  return {open,rememberPage,citations};
})();

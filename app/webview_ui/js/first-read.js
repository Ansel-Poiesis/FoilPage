// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
'use strict';
window.FirstRead = (() => {
  const id = 'sample:fleurs-cmn-1869';
  const title = 'FLEURS 1869　00:01.870–00:07.050';
  const text = '它的长下颚上布满了 70 多颗剃刀般锋利的牙齿，上颚上还有一排。';
  const t = (zh,en) => I18n.language === 'en' ? en : zh;
  const host = () => document.getElementById('page-start');
  function leave() {
    host().querySelector('audio')?.pause();
    host().replaceChildren();
  }
  async function start(tab,b) {
    b.disabled = true;
    if (!AppState.settings.setup_completed) {
      const next = await AppApi.saveSettings({setup_completed:true}).catch(() => null);
      if (next?.setup_completed === true) AppState.settings.setup_completed = true;
      else toast(t('本次仍可导入，启动偏好未保存。','You can still import. Startup preference could not be saved.'));
    }
    if (!b.isConnected) return;
    switchView('workbench');
    Workbench.openQuickAdd(tab);
  }
  async function save(b) {
    b.disabled = true;
    const res = await AppApi.addLibraryClip({id,title,tab:'final',translationView:'off',versionId:'',version:0,index:0,anchor:text,text}).catch(()=>null);
    if (!b.isConnected) return;
    b.disabled = false;
    if (!res?.ok) return toast(t('保存失败，请重试','Save failed. Try again.'),'error');
    b.textContent = t('已加入摘录','Saved to clips');
    b.disabled = true;
  }
  function el(tag,content,cls='') {
    const node = document.createElement(tag);
    node.textContent = content;
    node.className = cls;
    return node;
  }
  function button(key,label,action,primary=false) {
    const b = el('button',label,primary?'btn primary':'btn ghost');
    b.type = 'button';
    b.dataset.start = key;
    b.onclick = () => action(b);
    return b;
  }
  function show(sample=false) {
    leave();
    const page = el('div','','first-read');
    page.dataset.i18nSkip = '';
    const head = el('div','','first-head');
    const h = el('h1',sample ? t('它到底有多少颗牙？','How many teeth?') : t('从一段录音开始','Start with a recording'));
    head.append(h);
    const actions = el('div','','first-actions');
    page.append(head);
    if (!sample) {
      page.append(el('p',t('在这台电脑上转写，无需登录。','Transcribe on this computer without signing in.'),'first-note'));
      const feature = el('section','','first-listen');
      const wave = el('div','','first-wave');
      wave.setAttribute('aria-hidden','true');
      const peaks=[7,8,6,6,27,51,70,56,46,48,52,25,28,58,66,54,49,49,30,26,35,16,12,9,16,51,41,41,36,24,16,28,23,23,18,20,34,31,46,38,37,31,35,31,29,32,37,32,53,54,42,38,23,15,46,44,42,46,36,24,24,47,57,41,29,20,6,7,9,9,9,9,10];
      for (const height of peaks) {
        const bar = el('i','');
        bar.style.height = height*1.3+'%';
        wave.append(bar);
      }
      feature.append(wave,el('h2',t('先听一句，再读原文','Listen and compare')),
        el('p',t('同一句话，参考稿和转写差了一个数字。','One number differs between the transcript and reference.')),
        button('sample',t('试读 5 秒原声','Try a 5-second clip'),() => show(true),true));
      for (const [key,label] of [['files',t('选择文件','Choose files')],['folder',t('选择文件夹','Choose folder')],['links',t('粘贴链接','Paste links')]]) {
        actions.append(button(key,label,b => start(key,b),key === 'files'));
      }
      page.append(feature,el('h2',t('导入自己的素材','Add your own media')),actions,
        button('prepare',t('检查环境与准备模型','Check device and models'),()=>switchView('setup',{target:{step:'environment'}})));
    } else {
      head.append(button('back',t('返回开始','Back to start'),()=>show()));
      page.append(el('p',title,'first-note'));
      const pair = el('div','','first-pair');
      for (const [label,quote,term] of [
        [t('参考稿','Reference'),text,'70 多颗'],
        [t('原始转写','Transcript'),'它的肠下额上铺满了几十多颗剃刀般锋利的牙齿,上额上还有一排,','几十多颗']
      ]) {
        const section = el('section','');
        const p = el('p','');
        const [before,after] = quote.split(term);
        p.append(before,el('mark',term),after);
        section.append(el('h2',label),p);
        pair.append(section);
      }
      const audio = document.createElement('audio');
      audio.controls = true;
      audio.preload = 'metadata';
      audio.src = 'assets/1869.wav';
      audio.setAttribute('aria-label',t('回听原声','Replay recording'));
      actions.append(button('clip',t('摘录参考句与出处','Save quote and source'),save,true),
        button('clips',t('查看摘录','View clips'),()=>switchView('clips',{reset:true})));
      page.append(pair,audio,actions,el('p',t('原声与参考文字来自 Conneau 等人的 Google FLEURS 普通话测试集，按 CC BY 4.0 截取。','Excerpt and reference from Google FLEURS by Conneau et al., CC BY 4.0.'),'first-note'));
    }
    host().replaceChildren(page);
    host().scrollTop = 0;
    h.tabIndex = -1;
    h.focus({preventScroll:true});
  }
  return {show,leave,id};
})();

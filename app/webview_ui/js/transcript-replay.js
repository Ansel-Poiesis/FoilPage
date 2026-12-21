// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
// Playback is scoped to the current reader, never to the global video player.
'use strict';
window.TranscriptReplay = (() => {
  let session = null;
  const tr = text => I18n.t(text);
  const reasons = {
    no_timeline: '缺少可用的转写时间轴，暂不能逐句回听。',
    unaligned: '正文与时间轴不一致，已关闭逐句回听。',
    missing_source: '未找到原始媒体，重新关联后可回听。',
    source_changed: '原始媒体已改变，无法确认对应片段。',
    invalid_interval: '时间码超出原始媒体范围。',
    busy: '正在处理其他片段，请稍后再听。',
    unplayable: '无法播放这段原声，请检查源文件。',
  };
  const compact = value => value.replace(/\s/g, '');
  const pad = number => String(number).padStart(2, '0');
  function clock(value) {
    const ms = Math.round(value * 1000), seconds = Math.floor(ms / 1000);
    return (seconds >= 3600 ? pad(Math.floor(seconds / 3600)) + ':' : '') +
      pad(Math.floor(seconds / 60) % 60) + ':' + pad(seconds % 60) +
      (ms % 1000 ? '.' + String(ms % 1000).padStart(3, '0').replace(/0+$/, '') : '');
  }
  const bounds = cue => clock(cue.start) + '–' + clock(cue.end);

  function parseTime(value) {
    const match = /^(?:(\d{1,3}):)?(\d{1,4}):([0-5]\d(?:[.,]\d{1,3})?)$/.exec(value);
    if (!match || (match[1] && (match[2].length !== 2 || Number(match[2]) >= 60))) return NaN;
    return Number(match[1] || 0) * 3600 + Number(match[2]) * 60 + Number(match[3].replace(',', '.'));
  }

  function timecode(value, taskId) {
    const parts = String(value).trim().replace(/^\[(.*)\]$/, '$1').split(/\s*(?:-->|[-–—~～→至])\s*/);
    const point = parseTime(parts[0]);
    if (parts.length > 2 || !Number.isFinite(point)) return null;
    const start = parts.length === 1 ? Math.max(0, point - 2) : point;
    const end = parts.length === 1 ? point + 6 : parseTime(parts[1]);
    if (!Number.isFinite(end) || end <= start || end - start > 90 || end > 604800) return null;
    const button = document.createElement('button');
    button.type = 'button';
    button.title = tr(parts.length === 1 ? '回听时间码附近的原声' : '回听标注片段');
    button.textContent = '▶ ' + value;
    button.onclick = () => {
      const s = session;
      if (!s || s.taskId !== taskId) return;
      if (s.duration && point >= s.duration) return failure(s, 'invalid_interval');
      const clip = {start, end: Math.min(end, s.duration || end), nodes:[button]};
      play(s, clip);
    };
    return button;
  }

  function controls(s) {
    if (s.bar) return;
    const bar = s.bar = document.createElement('div');
    bar.id = 'transcriptReplay';
    bar.className = 'transcript-replay';
    bar.setAttribute('role', 'group');
    bar.setAttribute('aria-label', tr('原声回听'));
    const status = s.status = document.createElement('span');
    status.setAttribute('role', 'status');
    const time = s.time = document.createElement('span');
    time.className = 'replay-range';
    const actions = s.actions = document.createElement('div');
    actions.className = 'replay-actions';
    actions.hidden = true;
    const button = (name, label, fn) => {
      const b = document.createElement('button');
      b.className = 'btn ghost small';
      b.dataset.replayAction = name;
      b.type = 'button';
      b.textContent = tr(label);
      b.onclick = fn;
      actions.append(b);
      return b;
    };
    s.replay = button('again', '重听', () => play(s, s.current));
    s.left = button('before', '前扩 3 秒', () => extend(s, true));
    s.right = button('after', '后扩 3 秒', () => extend(s, false));
    s.copy = button('copy', '复制原话', () => {
      const cue = s.current.original || s.current;
      const quote = cue.nodes.map(n => n.textContent).join('').trim();
      copyText('「' + quote + '」\n— ' + s.title + ' [' + bounds(cue) + ']', tr('已复制原话与出处'));
    });
    button('stop', '停止回听', () => stop(s));
    bar.append(status, time, actions);
    s.root.after(bar);
  }

  function release(s) {
    ++s.ticket;
    if (s.audio) {
      s.audio.onended = s.audio.onerror = null;
      s.audio.pause();
      s.audio.removeAttribute('src');
      s.audio.load();
      s.audio = null;
    }
    for (const node of s.current?.nodes || []) node.classList.remove('is-replaying');
  }

  function stop(s = session) {
    if (!s) return;
    release(s);
    s.current = null;
    if (s.bar) {
      s.time.textContent = '';
      s.status.textContent = s.hint;
      s.actions.hidden = true;
      s.bar.hidden = !s.hint;
      s.bar.dataset.state = 'idle';
    }
  }

  function failure(s, code) {
    stop(s);
    controls(s);
    s.bar.hidden = false;
    s.bar.dataset.state = 'error';
    s.status.textContent = tr(reasons[code] || reasons.unplayable);
    return false;
  }

  function extend(s, left) {
    const cue = s.current;
    const start = left ? Math.max(0, cue.start - 3, cue.end - 90) : cue.start;
    const end = left ? cue.end : Math.min(cue.end + 3, s.duration || Infinity, cue.start + 90);
    play(s, {...cue, start, end, original:cue.original || cue});
  }

  async function play(s, cue) {
    if (!cue || s !== session || !s.root.isConnected || s.root.hidden) return false;
    if (s.info?.code === 'missing_source') return failure(s, 'missing_source');
    release(s);
    controls(s);
    const ticket = s.ticket;
    const active = () => session === s && s.ticket === ticket && s.root.isConnected;
    s.current = cue;
    s.bar.hidden = s.actions.hidden = false;
    s.bar.dataset.state = 'loading';
    s.status.textContent = tr('正在读取原声…');
    s.time.textContent = bounds(cue);
    s.left.disabled = cue.start === 0 || cue.end - cue.start >= 90;
    s.right.disabled = cue.end >= (s.duration || Infinity) || cue.end - cue.start >= 90;
    s.replay.disabled = true;
    s.copy.hidden = !cue.raw;
    for (const node of cue.nodes) node.classList.add('is-replaying');
    try {
      const clip = await AppApi.transcriptClip(s.taskId, cue.start, cue.end);
      if (!active()) return false;
      if (!clip?.ok || !clip.audio) return failure(s, clip?.code);
      const audio = s.audio = new Audio();
      audio.onended = () => {
        if (!active()) return;
        release(s);
        s.bar.dataset.state = 'ended';
        s.status.textContent = tr('回听结束');
        s.replay.disabled = false;
      };
      audio.onerror = () => { if (active()) failure(s, 'unplayable'); };
      audio.src = 'data:audio/wav;base64,' + clip.audio;
      await audio.play();
      if (!active()) return false;
      s.replay.disabled = false;
      s.status.textContent = tr('正在回听');
      s.bar.dataset.state = 'playing';
      return true;
    } catch {
      if (active()) failure(s, 'unplayable');
      return false;
    }
  }

  // Match rendered text exactly. Markdown syntax, edits or partial previews
  // must never shift all subsequent sentence timings.
  function wrap(s, text) {
    const nodes = [];
    const walk = document.createTreeWalker(s.root, NodeFilter.SHOW_TEXT);
    while (walk.nextNode()) {
      if (!walk.currentNode.parentElement.closest('#readerHeading')) nodes.push(walk.currentNode);
    }
    const actual = compact(nodes.map(n => n.data).join(''));
    const cues = s.info.cues;
    if (!Array.isArray(cues) || !cues.length || actual !== compact(text) ||
        cues.some(([a,b,n]) => !Number.isFinite(a) || !Number.isFinite(b) || a < 0 ||
          b <= a || b - a > 90 || !Number.isInteger(n) || n <= 0) ||
        cues.reduce((sum, cue) => sum + cue[2], 0) !== actual.length) return false;
    s.cues = cues.map(([start,end]) => ({start, end, nodes:[], raw:true}));
    let idx = 0, used = 0, lastTime = -Infinity;
    for (const node of nodes) {
      const fragment = document.createDocumentFragment();
      let from = 0;
      const append = to => {
        const cue = s.cues[idx];
        const span = document.createElement('span');
        span.className = 'replay-cue';
        span.dataset.replayIndex = idx;
        span.textContent = node.data.slice(from, to);
        span.title = tr('回听标注片段') + '（' + bounds(cue) + '）';
        span.setAttribute('role', 'button');
        span.tabIndex = idx === 0 && !cue.nodes.length ? 0 : -1;
        if (!cue.nodes.length && (s.info.timeline || cue.start - lastTime >= 20)) {
          span.dataset.replayTime = clock(cue.start);
          lastTime = cue.start;
        }
        cue.nodes.push(span);
        fragment.append(span);
        from = to;
      };
      for (let i = 0; i < node.length; i++) {
        if (/\s/.test(node.data[i])) continue;
        if (!used && from < i) {
          fragment.append(node.data.slice(from, i));
          from = i;
        }
        if (++used === cues[idx][2]) {
          append(i + 1);
          idx++; used = 0;
        }
      }
      if (from < node.length) {
        if (used) append(node.length);
        else fragment.append(node.data.slice(from));
      }
      node.replaceWith(fragment);
    }
    return true;
  }

  function playAt(node, offset = 0) {
    const el = node?.nodeType === Node.TEXT_NODE ? node.parentElement : node;
    const hit = el?.closest?.('[data-replay-index]') || el?.childNodes[offset]?.closest?.('[data-replay-index]');
    if (!hit || !session?.root.contains(hit)) return false;
    return play(session, session.cues[Number(hit.dataset.replayIndex)]);
  }

  function detach() {
    if (!session) return;
    stop();
    session.events.abort();
    session.bar?.remove();
    session = null;
  }

  function attach({taskId, root, text, title, info, raw}) {
    detach();
    const s = session = {taskId, root, title, info, duration:info?.duration, ticket:0,
      hint:'', events:new AbortController()};
    if (!raw || !info || info.code === 'source_only') return;
    const ready = info.code === 'ready' && wrap(s, text);
    s.hint = tr(ready ? '点击原话或时间码回听' : reasons[info.code] || reasons.unaligned);
    controls(s);
    stop(s);
    if (!ready) return;
    const opts = {signal:s.events.signal};
    root.addEventListener('click', e => {
      if (e.button || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey || e.detail > 1 ||
          e.target.closest('a,button') || !window.getSelection()?.isCollapsed) return;
      if (e.target.closest('[data-replay-index]')) playAt(e.target);
    }, opts);
    root.addEventListener('keydown', e => {
      const hit = e.target.closest('[data-replay-index]');
      if (!hit) return;
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        playAt(hit);
      } else if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
        e.preventDefault();
        const next = s.cues[Number(hit.dataset.replayIndex) + (e.key === 'ArrowRight' ? 1 : -1)];
        if (next) {
          hit.tabIndex = -1;
          next.nodes[0].tabIndex = 0;
          next.nodes[0].focus();
        }
      }
    }, opts);
  }

  window.addEventListener('pagehide', detach);
  return {attach, detach, stop:() => stop(), playAt, timecode};
})();

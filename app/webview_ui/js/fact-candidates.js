// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
'use strict';

window.FactCandidates = (() => {
  // Keep the transcript untouched. RegExp indices and DOM text offsets both count UTF-16 units.
  const skip = /(?:https?:\/\/|www\.)[^\s，。！？；、（）【】「」“”<>]+|(?<![.a-z0-9_-])(?:[a-z0-9_-]{1,63}\.){1,10}(?:com|org|net|cn|io|ai|edu|gov)(?![a-z0-9_-])(?:[/?#][^\s，。！？；、（）【】「」“”<>]*)?|\d{1,3}[:：]\d{2}(?:[:：]\d{2})?(?:[.,]\d{1,3})?/gi;
  const year = /(?:[12]\d{3}|[一二][〇零一二三四五六七八九]{3})/.source;
  const month = /(?:0?[1-9]|1[0-2]|十[一二]?|[一二三四五六七八九])/.source;
  const day = /(?:0?[1-9]|[12]\d|3[01]|三十一?|[二]?十[一二三四五六七八九]?|[一二三四五六七八九])/.source;
  const gap = /[ \t]{0,4}/.source;
  const md = month + gap + '月(?:' + gap + day + gap + '[日号])?';
  const date = year + '(?:' + gap + '年(?:' + gap + md + ')?|[-./]' + month + '[-./]' + day + '(?!\\d))|' + md;

  const arabic = /[+\-−]?(?:\d{1,3}(?:[,，]\d{3})+|\d+)(?:\.\d+)?/.source;
  const chinese = /负?[零〇一二两三四五六七八九十百千万亿几]{1,18}(?:点[零一二三四五六七八九]{1,12})?/.source;
  const value = '(?:' + arabic + '|' + chinese + ')';
  const scale = /(?:[ \t]{0,4}[多余来])?(?:[ \t]{0,4}(?:千万|百万|十万|万亿|[十百千万亿])[多余]?)?/.source;
  const money = '(?:人民币|美元|[¥￥$€£])' + gap + value + scale + '(?:' + gap + '(?:元|块钱?))?|' +
    value + scale + gap + '(?:美元|美金|日元|欧元|港元|英镑|人民币|元钱?|块钱)';
  const unit = /(?:平方公里|平方米|公里|千米|厘米|毫米|千克|公斤|毫克|毫升|摄氏度|小时|分钟|秒钟|个月|周年|年|天|周|秒|米|斤|吨|克|升|度|颗|粒|枚|项|位|名|家|人|台|辆|本|件|次|倍|套|张|个|只|条|种|款|座|批|份|页|岁|层|%|％|‰|℃|(?:kg|km|cm|mm|mL|GB|MB|TB|Hz|MHz|GHz|m|g|L)(?![a-zA-Z]))/.source;
  const number = '[百千]分之' + value + '[多余]?|' + arabic + scale + '(?:' + gap + unit + ')?|' +
    chinese + scale + unit + '|' + chinese + '[多余]?(?=[，。！？、；\\s]|$)';

  // A suffix alone (e.g. 公司) is too weak to justify selecting a whole clause.
  const orgStart = /(?:中国|国家|联合国|世界|北京|上海|广州|深圳|杭州|南京|武汉|浙江|香港|清华|复旦|哈佛|牛津|斯坦福|腾讯|微软|阿里巴巴|华为|百度|字节跳动)/.source;
  const org = orgStart + /[^\P{Script=Han}的是有了在和与说到从为将这那我你他]{0,8}?(?:大学|学院|科学院|研究院|研究所|组织|委员会|基金会|(?:银行|集团)?(?:股份有限|有限责任|有限)?公司|银行|集团)/u.source;
  const syllable = '[阿埃艾奥安恩尔巴柏贝比布伯波博本班宾查丹达大迪德登蒂丁杜顿多东俄法菲芬弗福夫盖格古哈海汉赫华霍吉加杰金乔卡克凯科库肯拉莱兰朗雷里利丽林琳隆卢罗洛马玛麦梅米姆默摩娜纳尼诺欧佩皮普奇瑞萨塞森沙史斯苏索塔泰特提托图唐瓦维威文乌西希夏香辛亚耶伊易因英尤约泽兹扎爱坦]';
  const transliterated = syllable + '{1,6}(?:[·•]' + syllable + '{1,7}){1,3}';
  const english = /(?<![a-zA-Z0-9_])(?:[A-Z][A-Za-z0-9]{1,39}(?:-[A-Za-z0-9]{1,15}){0,3}|[a-z]{1,8}[A-Z][A-Za-z0-9]{1,25})(?: [A-Z][a-z]{2,15})?(?![a-zA-Z0-9_])/.source;
  const builtin = new RegExp('(?<date>' + date + ')|(?<money>' + money + ')|(?<name>' +
    [org, transliterated, english].join('|') + ')|(?<number>' + number + ')', 'gu');
  const ignore = /^(?:[零〇一二两三四五六七八九十几万亿]|一[个种只点些层]|几[个种]|万一|我们|你们|他们|这个|那个|然后|就是|因为|所以|可以|如果|The|And|But|This|That|We|You|It|Is|In|Of|To|On|For|With|As|At|An|OK)$/;

  function personalTerms(terms) {
    const words = new Set();
    for (const term of terms) {
      if (typeof term !== 'string') continue;
      const word = term.trim();
      if (word.length >= 2 && word.length <= 80 && !ignore.test(word) && !/^\d+$/.test(word))
        words.add(word);
      if (words.size === 512) break;
    }
    if (!words.size) return null;
    const literals = [...words].sort((a, b) => b.length - a.length)
      .map(word => (/^[a-zA-Z0-9]/.test(word) ? '(?<![a-zA-Z0-9_])' : '') +
        word.replace(/[.*+?^$()|[\]\\]/g, '\\$&') +
        (/[a-zA-Z0-9]$/.test(word) ? '(?![a-zA-Z0-9_])' : ''));
    return new RegExp(literals.join('|'), 'gu');
  }

  function find(text, terms = []) {
    if (typeof text !== 'string' || !text) return [];
    const hits = [];
    const personal = personalTerms(Array.isArray(terms) ? terms : []);

    function scan(start, end) {
      if (start >= end) return;
      for (const hit of text.slice(start, end).matchAll(builtin)) {
        const word = hit[0];
        if (ignore.test(word)) continue;
        const offset = start + hit.index;
        const kind = hit.groups.date ? 'date' : hit.groups.money ? 'money' :
          hit.groups.name ? 'name' : 'number';
        hits.push({ start: offset, end: offset + word.length, kind });
      }
    }

    // Reserve literal glossary matches before running heuristics, even inside a longer name.
    function unprotected(start, end) {
      if (!personal) return scan(start, end);
      let cursor = start;
      for (const hit of text.slice(start, end).matchAll(personal)) {
        const offset = start + hit.index;
        scan(cursor, offset);
        cursor = offset + hit[0].length;
        hits.push({ start: offset, end: cursor, kind: 'name' });
      }
      scan(cursor, end);
    }

    let cursor = 0;
    for (const hit of text.matchAll(skip)) {
      unprotected(cursor, hit.index);
      cursor = hit.index + hit[0].length;
    }
    unprotected(cursor, text.length);
    return hits;
  }

  return { find };
})();

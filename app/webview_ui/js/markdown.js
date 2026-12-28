// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
/* FoilPage Markdown 渲染（安全 GFM 子集：标题/粗斜体/删除线/行内代码/链接纯文本/列表/任务列表/表格/引用/分隔线/代码块） */
'use strict';

window.Markdown = (() => {
  function esc(s) {
    return String(s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function inline(text) {
    let out = "";
    const re = /(`+)(.+?)\1|(\*\*|__)(.+?)\3|(~~)(.+?)\5|(\*|_)(.+?)\7|\[([^\]]+)\]\([^)]*\)/g;
    let pos = 0, m;
    while ((m = re.exec(text)) !== null) {
      out += esc(text.slice(pos, m.index));
      if (m[2] !== undefined) out += "<code>" + esc(m[2]) + "</code>";
      else if (m[4] !== undefined) out += "<strong>" + inline(m[4]) + "</strong>";
      else if (m[6] !== undefined) out += "<del>" + inline(m[6]) + "</del>";
      else if (m[8] !== undefined) out += "<em>" + inline(m[8]) + "</em>";
      else if (m[9] !== undefined) out += esc(m[9]);
      pos = m.index + m[0].length;
    }
    out += esc(text.slice(pos));
    return out;
  }

  function splitTableRow(rawLine) {
    const trimmed = String(rawLine || "").trim();
    if (!trimmed.includes("|")) return null;
    let s = trimmed;
    if (s.startsWith("|")) s = s.slice(1);
    if (s.endsWith("|") && !s.endsWith("\\|")) s = s.slice(0, -1);
    const cells = [];
    let buf = "", inTick = false;
    for (let i = 0; i < s.length; i++) {
      const ch = s[i];
      if (ch === "\\" && i + 1 < s.length && s[i + 1] === "|") {
        buf += "|";
        i += 1;
      } else if (ch === "`") {
        inTick = !inTick;
        buf += ch;
      } else if (ch === "|" && !inTick) {
        cells.push(buf.trim());
        buf = "";
      } else {
        buf += ch;
      }
    }
    cells.push(buf.trim());
    return cells;
  }

  function parseTableAlignments(headerLine, sepLine) {
    const headerCells = splitTableRow(headerLine);
    const sepCells = splitTableRow(sepLine);
    if (!headerCells || !sepCells) return null;
    if (headerCells.length !== sepCells.length || headerCells.length < 1) return null;
    if (headerCells.length === 1) {
      const ht = headerLine.trim(), st = sepLine.trim();
      if (!(ht.startsWith("|") && ht.endsWith("|") && st.startsWith("|") && st.endsWith("|"))) return null;
    }
    const aligns = [];
    for (const cell of sepCells) {
      if (!/^:?-{1,}:?$/.test(cell)) return null;
      const left = cell.startsWith(":"), right = cell.endsWith(":");
      if (left && right) aligns.push("center");
      else if (right) aligns.push("right");
      else if (left) aligns.push("left");
      else aligns.push("");
    }
    return { headerCells, aligns };
  }

  function isTableStopLine(stripped) {
    if (!stripped) return true;
    if (stripped.startsWith("```") || /^(#{1,6})\s+/.test(stripped) || /^>\s?/.test(stripped)) return true;
    if (/^(-{3,}|\*{3,}|_{3,})$/.test(stripped)) return true;
    return !stripped.includes("|");
  }

  function render(md) {
    const lines = String(md || "").replace(/\r\n/g, "\n").split("\n");
    const html = [];
    let i = 0, listType = null, inCode = false, codeBuf = [], codeLang = "";

    function closeList() {
      if (listType) { html.push("</" + listType + ">"); listType = null; }
    }
    function flushCode() {
      if (inCode) {
        const langAttr = codeLang ? ` class="language-${codeLang}" data-lang="${codeLang}"` : "";
        html.push(`<pre><code${langAttr}>${esc(codeBuf.join("\n"))}</code></pre>`);
        codeBuf = []; inCode = false; codeLang = "";
      }
    }

    for (; i < lines.length; i++) {
      const line = lines[i];
      const stripped = line.trim();

      if (stripped.startsWith("```")) {
        if (inCode) {
          flushCode();
        } else {
          closeList();
          inCode = true;
          const rawLang = stripped.slice(3).trim().split(/\s+/)[0] || "";
          codeLang = /^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,23}$/.test(rawLang) ? rawLang.toLowerCase() : "";
        }
        continue;
      }
      if (inCode) { codeBuf.push(line); continue; }

      const h = /^(#{1,6})\s+(.*)$/.exec(stripped);
      if (h) {
        flushCode(); closeList();
        const level = h[1].length;
        html.push(`<h${level}>${inline(h[2])}</h${level}>`);
        continue;
      }
      if (/^(-{3,}|\*{3,}|_{3,})$/.test(stripped)) {
        flushCode(); closeList(); html.push("<hr>"); continue;
      }
      if (/^>\s?/.test(stripped)) {
        flushCode(); closeList();
        html.push("<blockquote>" + inline(stripped.replace(/^>\s?/, "")) + "</blockquote>");
        continue;
      }
      // GFM 表格（全单元格经 inline()/esc() 转义，零原始 HTML 透传）
      if (stripped.includes("|") && i + 1 < lines.length) {
        const tableInfo = parseTableAlignments(line, lines[i + 1]);
        if (tableInfo) {
          flushCode(); closeList();
          const { headerCells, aligns } = tableInfo;
          const alignClass = (idx) => (aligns[idx] ? ` class="md-align-${aligns[idx]}"` : "");
          const thHtml = headerCells.map((cell, idx) => `<th${alignClass(idx)}>${inline(cell)}</th>`).join("");
          const bodyRows = [];
          let j = i + 2;
          for (; j < lines.length; j++) {
            const rowStripped = lines[j].trim();
            if (isTableStopLine(rowStripped)) break;
            const cells = splitTableRow(lines[j]);
            if (!cells) break;
            const tds = [];
            for (let c = 0; c < headerCells.length; c++) {
              tds.push(`<td${alignClass(c)}>${inline(cells[c] || "")}</td>`);
            }
            bodyRows.push("<tr>" + tds.join("") + "</tr>");
          }
          html.push(
            `<div class="md-table-wrap"><table class="md-table"><thead><tr>${thHtml}</tr></thead>`
            + (bodyRows.length ? `<tbody>${bodyRows.join("")}</tbody>` : "")
            + "</table></div>",
          );
          i = j - 1;
          continue;
        }
      }
      const ul = /^[-*+]\s+(.*)$/.exec(stripped);
      if (ul) {
        flushCode();
        if (listType !== "ul") { closeList(); html.push("<ul>"); listType = "ul"; }
        const task = /^\[([ xX])\]\s+(.*)$/.exec(ul[1]);
        if (task) {
          const checked = task[1].toLowerCase() === "x";
          html.push(`<li class="md-task-item${checked ? " is-done" : ""}"><input class="md-task-check" type="checkbox" disabled${checked ? " checked" : ""} aria-hidden="true" tabindex="-1"><span>${inline(task[2])}</span></li>`);
        } else {
          html.push("<li>" + inline(ul[1]) + "</li>");
        }
        continue;
      }
      const ol = /^\d+[.)]\s+(.*)$/.exec(stripped);
      if (ol) {
        flushCode();
        if (listType !== "ol") { closeList(); html.push("<ol>"); listType = "ol"; }
        html.push("<li>" + inline(ol[1]) + "</li>");
        continue;
      }
      flushCode(); closeList();
      if (stripped === "") {
        continue;
      }
      html.push("<p>" + inline(line) + "</p>");
    }
    flushCode(); closeList();
    return html.join("\n");
  }

  return { render, esc };
})();

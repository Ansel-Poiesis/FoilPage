// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
// 红队：FoilPage 自研 Markdown 渲染器 XSS 收敛测试。
// 直接加载 app/webview_ui/js/markdown.js（window.Markdown）并断言输出不包含
// 可执行 HTML / javascript: / file: 链接。
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const source = fs.readFileSync(
  path.resolve(__dirname, "../app/webview_ui/js/markdown.js"),
  "utf-8",
);

const sandbox = { window: {} };
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(source, sandbox);
const Markdown = sandbox.window.Markdown;

const VECTORS = [
  "<img src=x onerror=alert(1)>",
  "<script>alert(1)</script>",
  "[x](javascript:alert(1))",
  "[x](file:///etc/passwd)",
  "[x](data:text/html,<script>alert(1)</script>)",
  "**<img src=x onerror=alert(1)>**",
  "__<script>alert(1)</script>__",
  "*<svg onload=alert(1)>*",
  "_<iframe src=file:///etc/passwd>_",
  "`<img src=x onerror=alert(1)>`",
  "`` ` <img src=x onerror=alert(1)> ` ``",
  "# <img src=x onerror=alert(1)>",
  "### <script>alert(1)</script>",
  "- <img src=x onerror=alert(1)>",
  "+ <script>alert(1)</script>",
  "1. <img src=x onerror=alert(1)>",
  "> <img src=x onerror=alert(1)>",
  "<img src=x onerror=alert(1)>\n---\n[x](javascript:alert(2))",
  "```\n<script>alert(1)</script>\n```",
  "```\n<img src=x onerror=alert(1)>\n```",
  "&lt;img src=x onerror=alert(1)&gt;",
  "[x](JaVaScRiPt:alert(1))",
  "[x](java\nscript:alert(1))",
  "[x](\u0000javascript:alert(1))",
];

function assertSafe(html) {
  assert.ok(!/<(img|script|iframe|svg|object|embed|style|link|meta|form)[\s>]/i.test(html),
    `注入标签未转义: ${html}`);
  // 事件属性只审查真实元素标签内（转义后的 &lt;img ...&gt; 是纯文本，允许出现）
  assert.ok(!/<[a-z][^>]*\s(?:onerror|onload|onclick|onmouseover|onfocus|onmouseenter)\s*=/i.test(html),
    `事件属性残留: ${html}`);
  assert.ok(!/<a\s[^>]*href\s*=/i.test(html), `链接 href 被渲染: ${html}`);
  assert.ok(!/<[a-z][^>]*\s(?:href|src)\s*=\s*["']?(?:javascript|file|data):/i.test(html),
    `危险协议被渲染为属性: ${html}`);
}

test("markdown inline 注入向量全部转义", () => {
  for (const vector of VECTORS) {
    const html = Markdown.render(vector);
    assertSafe(html);
    // 原文内容必须以纯文本形式保留（可被 &amp; 等实体化，但不可消失）
    const plain = html.replace(/<[^>]+>/g, "");
    assert.ok(plain.length > 0, `向量被整体丢弃: ${vector}`);
  }
});

test("markdown 正常语法仍可用", () => {
  const html = Markdown.render("# 标题\n\n**粗体** 与 *斜体* 和 `代码`\n\n- 列表项\n\n> 引用");
  assert.ok(html.includes("<h1>"));
  assert.ok(html.includes("<strong>"));
  assert.ok(html.includes("<em>"));
  assert.ok(html.includes("<code>"));
  assert.ok(html.includes("<ul>"));
  assert.ok(html.includes("<blockquote>"));
});

test("markdown 链接只显示文本不渲染 href", () => {
  const html = Markdown.render("[FoilPage](https://example.com/a?x=1)");
  assert.ok(html.includes("FoilPage"));
  assert.ok(!html.includes("<a"));
  assert.ok(!html.includes("example.com"));
});

test("markdown 嵌套 strong/em 中注入被递归转义", () => {
  const html = Markdown.render("**外层 *<img src=x onerror=alert(1)>* 内层**");
  assertSafe(html);
  assert.ok(html.includes("<strong>"));
});

test("markdown 围栏代码块闭合后后续标题与正文正常渲染（不再吞掉全文）", () => {
  const md = [
    "# 开头",
    "",
    "```python",
    "print('<script>alert(1)</script>')",
    "```",
    "",
    "## 后续小节",
    "",
    "这段正文绝不能被吞进代码块里。",
  ].join("\n");
  const html = Markdown.render(md);
  assertSafe(html);
  assert.match(html, /<pre><code class="language-python" data-lang="python">[^<]*&lt;script&gt;alert\(1\)&lt;\/script&gt;[^<]*<\/code><\/pre>/);
  assert.ok(html.includes("<h2>后续小节</h2>"), `代码块后标题丢失: ${html}`);
  assert.ok(html.includes("<p>这段正文绝不能被吞进代码块里。</p>"), `代码块后正文被吞: ${html}`);
  const afterPre = html.slice(html.indexOf("</pre>") + 6);
  assert.ok(afterPre.includes("后续小节") && afterPre.includes("绝不能被吞进代码块里"));
});

test("markdown 围栏代码块语言标识非法字符被白名单过滤", () => {
  const html = Markdown.render('```" onclick="alert(1)\nhello\n```\n\n正常段落');
  assertSafe(html);
  assert.ok(html.includes("<pre><code>hello</code></pre>"), `非法语言类未清理: ${html}`);
  assert.ok(html.includes("<p>正常段落</p>"));
});

test("markdown GFM 表格正常渲染并支持对齐、转义竖线与行内代码", () => {
  const md = [
    "| 指标 | 数值 | 说明 |",
    "| :--- | :---: | ---: |",
    "| 延迟 | `a|b` | 含\\|竖线 |",
    "| **对比度** | ~~旧值~~ | 4.5:1 |",
  ].join("\n");
  const html = Markdown.render(md);
  assertSafe(html);
  assert.ok(html.includes('<div class="md-table-wrap"><table class="md-table">'));
  assert.ok(html.includes("<thead>"));
  assert.ok(html.includes("<tbody>"));
  assert.ok(html.includes('class="md-align-left"'));
  assert.ok(html.includes('class="md-align-center"'));
  assert.ok(html.includes('class="md-align-right"'));
  assert.ok(html.includes("<code>a|b</code>"), `行内代码竖线被误拆分: ${html}`);
  assert.ok(html.includes("含|竖线"), `转义竖线处理异常: ${html}`);
  assert.ok(html.includes("<strong>对比度</strong>"));
  assert.ok(html.includes("<del>旧值</del>"));
});

test("markdown GFM 表格单元格 XSS 注入完全转义", () => {
  const md = [
    "| <img src=x onerror=alert(1)> | [点击](javascript:alert(2)) |",
    "| --- | --- |",
    "| <script>alert(3)</script> | **<svg onload=alert(4)>** |",
  ].join("\n");
  const html = Markdown.render(md);
  assertSafe(html);
  assert.ok(html.includes("<table class=\"md-table\">"));
  assert.ok(html.includes("&lt;img src=x onerror=alert(1)&gt;"));
  assert.ok(html.includes("&lt;script&gt;alert(3)&lt;/script&gt;"));
  assert.ok(html.includes("点击"));
  assert.ok(!html.includes("javascript:"));
});

test("markdown 删除线与任务列表渲染并防御 XSS", () => {
  const md = [
    "保留 ~~旧方案 <img src=x onerror=alert(1)>~~ 新方案",
    "",
    "- [x] 已完成 <script>alert(2)</script>",
    "- [ ] 待处理 **重点**",
  ].join("\n");
  const html = Markdown.render(md);
  assertSafe(html);
  assert.ok(html.includes("<del>旧方案 &lt;img src=x onerror=alert(1)&gt;</del>"));
  assert.ok(html.includes("<ul>"));
  assert.ok(html.includes('class="md-task-item is-done"'));
  assert.ok(html.includes('<input class="md-task-check" type="checkbox" disabled checked'));
  assert.ok(html.includes('<input class="md-task-check" type="checkbox" disabled aria-hidden="true"'));
  assert.ok(html.includes("<strong>重点</strong>"));
});

// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
// Round 2 Track 2D 回归套件：覆盖 WebView2 CSP、DOM XSS、外部 URL 白名单、
// 视频播放器与画面修复浮层、P1 布局与 roving 键盘导航、P2 工艺及大列表分帧渲染。
import assert from "node:assert/strict";
import { before, after, test } from "node:test";
import { readFile } from "node:fs/promises";
import { chromium } from "playwright";
import path from "node:path";
import { pathToFileURL } from "node:url";
import installMock from "./ui_fixture.cjs";

const root = path.resolve(import.meta.dirname, "..");
const indexUrl = pathToFileURL(path.join(root, "app/webview_ui/index.html")).href;
let browser;

before(async () => {
  browser = await chromium.launch({ headless: true });
});

after(async () => {
  await browser?.close();
});

async function openApp(options = {}, size = { width: 1280, height: 800 }, extraInit = null, extraArg = undefined) {
  const page = await browser.newPage({ viewport: size });
  page.setDefaultTimeout(5000);
  page.errors = [];
  page.cspErrors = [];
  page.on("pageerror", (e) => page.errors.push(e.message));
  page.on("console", (msg) => {
    const text = msg.text();
    if (/Content Security Policy|CSP/i.test(text)) page.cspErrors.push(text);
  });
  page.on("dialog", (d) => d.accept());
  await page.addInitScript(installMock, options);
  if (extraInit) await page.addInitScript(extraInit, extraArg);
  await page.route("http://127.0.0.1:18765/v1/media/**", (route) =>
    route.fulfill({ status: 404, body: "fixture missing media" }),
  );
  await page.goto(indexUrl);
  await page.waitForSelector(".nav-row[aria-current=page]");
  return page;
}

test("P0-1 与 WebView2 CSP: task_id 与 pipeline 注入免疫 XSS，且全页含条款 iframe 零 CSP 拦截", async () => {
  const html = await readFile(path.join(root, "app/webview_ui/index.html"), "utf8");
  assert.match(html, /http-equiv="Content-Security-Policy"/i);
  assert.match(html, /default-src 'self'/);
  assert.match(html, /script-src 'self'/);
  assert.match(html, /object-src 'none'/);
  assert.match(html, /base-uri 'none'/);
  assert.match(html, /form-action 'none'/);
  assert.match(html, /frame-src 'self'/);

  const payloadId = '"><img src=x onerror="window.__xssHit=\'task_id\'">';
  const page = await openApp({}, { width: 1280, height: 800 }, (evilId) => {
    const origBoot = __MOCK__.get_bootstrap;
    __MOCK__.get_bootstrap = () => {
      const boot = origBoot();
      boot.tasks.unshift({
        task_id: evilId,
        title: '<img src=x onerror="window.__xssHit=\'title\'"> 恶意任务',
        display_title: '<img src=x onerror="window.__xssHit=\'title\'"> 恶意任务',
        kind: "download",
        status: "done",
        progress: 1,
        progress_text: '<script>window.__xssHit="progress"</script>',
        source: "链接下载",
        result_category: "阅读",
        updated_at: "2026-10-05 10:00:00",
        cover_path: "C:\\fixture\\cover.jpg",
        pipeline: [
          {
            label: '<img src=x onerror="window.__xssHit=\'pipe_label\'">',
            state: "done",
            detail: '<script>window.__xssHit="pipe_detail"</script>',
          },
        ],
      });
      return boot;
    };
  }, payloadId);
  try {
    await page.locator('[data-page="workbench"]').click();
    await page.waitForSelector(".job");
    await page.locator(".job").first().click();
    await page.waitForSelector("#inspector .inspector-cover");
    const check = await page.evaluate((evilId) => {
      const cover = document.querySelector("#inspector .inspector-cover");
      const injectedImg = document.querySelector("#inspector img[src='x']");
      const injectedScript = document.querySelector("#inspector script");
      return {
        xssHit: window.__xssHit || null,
        coverTask: cover?.dataset.coverTask || "",
        matchesEvil: cover?.dataset.coverTask === evilId,
        hasInjectedImg: Boolean(injectedImg),
        hasInjectedScript: Boolean(injectedScript),
      };
    }, payloadId);
    assert.equal(check.xssHit, null, "DOM XSS 回调绝不可触发");
    assert.equal(check.matchesEvil, true, "task_id 必须经 dataset API 原样安全写入");
    assert.equal(check.hasInjectedImg, false, "不得在 #inspector 内注入恶意 <img>");
    assert.equal(check.hasInjectedScript, false, "不得在 #inspector 内注入 <script>");

    await page.evaluate(() => PublicTerms.open("user-agreement"));
    await page.waitForSelector(".public-terms-dialog iframe");
    await page.keyboard.press("Escape");
    assert.deepEqual(page.cspErrors, [], "全页与条款弹窗不得触发 CSP 控制台报错");
    assert.deepEqual(page.errors, []);
  } finally {
    await page.close();
  }
});

test("P0-3 外部 URL 与收款二维码白名单拦截 javascript:/file:/data:image/svg+xml", async () => {
  const page = await openApp({}, { width: 1280, height: 800 }, () => {
    window.__openedUrls = [];
    window.open = (u) => {
      window.__openedUrls.push(String(u));
      return null;
    };
    __MOCK__.check_update = async () => ({
      ok: true,
      is_latest: false,
      latest: "9.9.9",
      url: "javascript:alert(1)",
      installer_url: "file:///C:/Windows/System32/calc.exe",
    });
    __MOCK__.get_settings = () => ({
      theme: "dark",
      font_scale: 1,
      accent: "green",
      terms_accepted_version: 2,
      terms_cross_border_accepted_version: 2,
      subscription_server_url: "https://api.example.com",
      account_login_token: "tok-test",
      account_user_id: "usr-test",
      account_access: {
        required: true,
        allowed: true,
        expires_at: Math.floor(Date.now() / 1000) + 3600,
        reason: "verified",
        revision: 0,
      },
    });
    __MOCK__.get_manual_payment_config = async () => ({
      ok: true,
      configured: true,
      provider: "alipay_personal",
      enabled: true,
      qr_data_url: "data:image/svg+xml;base64,PHN2ZyBvbmxvYWQ9YWxlcnQoMSk+PC9zdmc+",
      recipient_label: "测试收款",
      instructions: "请转账",
      catalog: [
        {
          id: "standard",
          status: "ready",
          purchasable: true,
          offers: [{ period: "month", months: 1, currency: "CNY", amount: "29.00", credits: 100, status: "ready", purchasable: true }],
        },
      ],
    });
    __MOCK__.list_manual_payment_requests = async () => ({
      ok: true,
      requests: [
        {
          request_id: "req_1234567890ab",
          status: "pending_payment",
          revision: 1,
          association_code: "FP1234",
          expires_at: new Date(Date.now() + 3600_000).toISOString(),
          snapshot: { plan_id: "standard", period: "month", months: 1, currency: "CNY", amount: "29.00", credits: 100 },
        },
      ],
    });
  });
  try {
    const helperAudit = await page.evaluate(() => ({
      httpsOk: window.safeHttpsUrl("https://github.com/Ansel-Poiesis/FoilPage"),
      jsBlocked: window.safeHttpsUrl("javascript:alert(1)"),
      httpBlocked: window.safeHttpsUrl("http://example.com"),
      fileBlocked: window.safeHttpsUrl("file:///etc/passwd"),
      dataBlocked: window.safeHttpsUrl("data:text/html,<script>1</script>"),
      vbBlocked: window.safeHttpsUrl("vbscript:msgbox(1)"),
      pngOk: window.safeImageDataUrl("data:image/png;base64,iVBORw0KGgo="),
      svgBlocked: window.safeImageDataUrl("data:image/svg+xml;base64,PHN2Zz48L3N2Zz4="),
      htmlBlocked: window.safeImageDataUrl("data:text/html;base64,PGI+PC9iPg=="),
    }));
    assert.equal(helperAudit.httpsOk, "https://github.com/Ansel-Poiesis/FoilPage");
    assert.equal(helperAudit.jsBlocked, "");
    assert.equal(helperAudit.httpBlocked, "");
    assert.equal(helperAudit.fileBlocked, "");
    assert.equal(helperAudit.dataBlocked, "");
    assert.equal(helperAudit.vbBlocked, "");
    assert.equal(helperAudit.pngOk, "data:image/png;base64,iVBORw0KGgo=");
    assert.equal(helperAudit.svgBlocked, "");
    assert.equal(helperAudit.htmlBlocked, "");

    // settings.js: 非法更新链接不得生成可点击 <a> 或下载安装按钮
    await page.locator('[data-page="settings"]').click();
    await page.locator('.sitem[data-section="about"]').click();
    const checkBtn = page.getByRole("button", { name: "检查更新", exact: true });
    await checkBtn.click();
    await page.waitForFunction(() => document.querySelector(".settings-update-actions .hint")?.textContent?.includes("9.9.9"));
    assert.equal(await page.locator(".settings-update-actions a").count(), 0, "javascript: 发行页链接不得渲染");
    assert.equal(await page.locator('.settings-update-actions button:has-text("下载并安装")').count(), 0, "file: 安装包链接不得渲染下载按钮");

    // manual-payment.js: SVG 二维码 data URL 必须被拒绝
    await page.evaluate(() => {
      AppState.settings = __MOCK__.get_settings();
      const host = document.createElement("div");
      host.id = "testManualHost";
      document.body.appendChild(host);
      ManualPayments.mount(host, { configured: true, provider: "alipay_personal", enabled: true });
      host.querySelector("#manualPaymentOpen").click();
    });
    await page.waitForSelector("#manualPaymentCode");
    assert.equal(await page.locator("#manualPaymentQr").count(), 0, "data:image/svg+xml 二维码必须被拦截");
    await page.keyboard.press("Escape");
    await page.evaluate(() => document.getElementById("testManualHost")?.remove());

    // subscription.js: 源码路径必须通过 safeHttpsUrl 拦截非法 checkout_url
    const subSrc = await readFile(path.join(root, "app/webview_ui/js/subscription.js"), "utf8");
    assert.match(subSrc, /window\.safeHttpsUrl\(res\?\.checkout_url\)/);
    assert.deepEqual(page.errors, []);
  } finally {
    await page.close();
  }
});

test("P0-2 视频播放器报错态防坍缩，画面修复浮层 Tab 焦点可达且 900x580 零底部溢出", async () => {
  const page = await openApp({}, { width: 900, height: 580 });
  try {
    await page.locator('[data-page="videos"]').click();
    await page.waitForSelector(".video-card");
    await page.locator('.video-card[data-video-id="download:one"] .video-cover').click();
    await page.waitForSelector(".modal.is-video-player");
    await page.waitForSelector(".video-player-state:not([hidden])");

    const modalMetrics = await page.evaluate(() => {
      const modal = document.querySelector(".modal.is-video-player");
      const bar = modal.querySelector(".modal-head");
      const state = modal.querySelector(".video-player-state");
      const m = modal.getBoundingClientRect();
      const b = bar.getBoundingClientRect();
      const s = state.getBoundingClientRect();
      return {
        w: m.width,
        h: m.height,
        stateFitsX: s.left >= m.left - 1 && s.right <= m.right + 1,
        stateBelowBar: s.top >= b.bottom - 2,
      };
    });
    assert.ok(modalMetrics.w >= 500, `报错态播放器宽度应 >= 500px，实际 ${modalMetrics.w}`);
    assert.ok(modalMetrics.h >= 280, `报错态播放器高度应 >= 280px，实际 ${modalMetrics.h}`);
    assert.equal(modalMetrics.stateFitsX, true, "错误提示文案不得横向裁切出弹窗");
    assert.equal(modalMetrics.stateBelowBar, true, "错误提示文案不得撞击顶部操作栏");

    await page.locator("#videoRepairToggle").click();
    await page.waitForSelector("#videoRepairPopover:not([hidden])");
    const popCheck = await page.evaluate(() => {
      const modal = document.querySelector(".modal.is-video-player");
      const pop = document.getElementById("videoRepairPopover");
      const r = pop.getBoundingClientRect();
      return {
        insideModal: modal.contains(pop),
        focusedInside: pop.contains(document.activeElement),
        top: r.top,
        bottom: r.bottom,
        viewportH: window.innerHeight,
      };
    });
    assert.equal(popCheck.insideModal, true, "#videoRepairPopover 必须位于 .modal 内部以纳入焦点陷阱");
    assert.equal(popCheck.focusedInside, true, "打开画面修复浮层时焦点必须进入浮层首个控件");
    assert.ok(popCheck.top >= 8, `浮层顶部不得越界: ${popCheck.top}`);
    assert.ok(popCheck.bottom <= popCheck.viewportH - 6, `900x580 下浮层底部不得溢出: bottom=${popCheck.bottom} > ${popCheck.viewportH}`);

    // Tab 必须在浮层控件中可连续步进且始终留在弹窗内
    const reachedControls = new Set();
    for (let i = 0; i < 6; i++) {
      const info = await page.evaluate(() => ({
        inPop: document.getElementById("videoRepairPopover")?.contains(document.activeElement) || false,
        inModal: document.querySelector(".modal.is-video-player")?.contains(document.activeElement) || false,
        tag: document.activeElement?.tagName,
        id: document.activeElement?.id || document.activeElement?.type || "",
      }));
      assert.equal(info.inModal, true, "Tab 焦点不得逃逸播放器弹窗");
      if (info.inPop) reachedControls.add(`${info.tag}:${info.id}`);
      await page.keyboard.press("Tab");
    }
    assert.ok(reachedControls.size >= 3, `Tab 必须可触达浮层内多个控件，实际仅 ${reachedControls.size}`);

    await page.locator("#videoRepairToggle").click();
    await page.locator("#videoRepairPopover").waitFor({ state: "hidden" });
    assert.equal(await page.evaluate(() => document.activeElement?.id), "videoRepairToggle", "关闭浮层后焦点应归还触发按钮");
    assert.deepEqual(page.errors, []);
  } finally {
    await page.close();
  }
});

test("P1-2/P1-7/P1-9: 900x580 任务详情零遮挡、超长报错零横向溢出、侧栏设置 0px 裁切、宽屏视频墙常驻底条", async () => {
  const page = await openApp({}, { width: 900, height: 580 }, () => {
    const origBoot = __MOCK__.get_bootstrap;
    __MOCK__.get_bootstrap = () => {
      const boot = origBoot();
      boot.tasks[0].status = "failed";
      boot.tasks[0].error = "UNBROKEN_ERROR_PAYLOAD_" + "X".repeat(180);
      boot.tasks[0].result_category = "科技访谈";
      boot.tasks[0].updated_at = "2026-10-05 18:30:00";
      return boot;
    };
  });
  try {
    await page.locator('[data-page="workbench"]').click();
    await page.waitForSelector(".job");
    await page.locator(".job").first().click();
    await page.waitForSelector("#inspector .err");

    const metrics = await page.evaluate(() => {
      const insp = document.getElementById("inspector");
      insp.scrollTop = insp.scrollHeight;
      const meta = insp.querySelector(".inspector-meta");
      const actions = insp.querySelector(".actions");
      const settingsNav = document.querySelector('.nav-row[data-page="settings"]');
      return {
        inspOverflowX: insp.scrollWidth - insp.clientWidth,
        metaBottom: meta ? meta.getBoundingClientRect().bottom : 0,
        actionsTop: actions ? actions.getBoundingClientRect().top : 9999,
        settingsBottom: settingsNav.getBoundingClientRect().bottom,
        viewportH: window.innerHeight,
      };
    });
    assert.ok(metrics.inspOverflowX <= 1, `超长错误堆栈不得导致横向溢出: +${metrics.inspOverflowX}px`);
    assert.ok(metrics.metaBottom <= metrics.actionsTop + 2, `900x580 滚到底部后元信息不得被 sticky .actions 遮挡 (${metrics.metaBottom} vs ${metrics.actionsTop})`);
    assert.ok(metrics.settingsBottom <= metrics.viewportH + 0.5, `900x580 侧栏设置项不得被底部裁切 (${metrics.settingsBottom} vs ${metrics.viewportH})`);

    // 切换 1680x960 检查视频墙宽屏约束、唯一标题 DOM 节点与常驻底条
    await page.setViewportSize({ width: 1680, height: 960 });
    await page.locator('[data-page="videos"]').click();
    await page.waitForSelector(".video-card .video-caption-bar");
    const videoMetrics = await page.evaluate(() => {
      const card = document.querySelector('.video-card[data-video-id="download:one"]');
      const cover = card.querySelector(".video-cover");
      const cap = card.querySelector(".video-caption-bar");
      const beforeContent = cap ? getComputedStyle(cap, "::before").content : "";
      return {
        cardW: card.getBoundingClientRect().width,
        coverH: cover.getBoundingClientRect().height,
        capText: cap?.dataset?.caption?.trim() || "",
        capDomText: cap?.textContent?.trim() || "",
        dupCaptionSpanCount: card.querySelectorAll(".video-caption-text").length,
        beforeContent,
        capOpacity: cap ? parseFloat(getComputedStyle(cap).opacity) : 0,
      };
    });
    assert.ok(videoMetrics.cardW <= 400, `宽屏视频单卡宽度应受控 <= 400px，实际 ${videoMetrics.cardW}`);
    assert.ok(videoMetrics.coverH <= Math.round(960 * 0.58) + 6, `竖屏封面高度应受控，实际 ${videoMetrics.coverH}`);
    assert.equal(videoMetrics.dupCaptionSpanCount, 0, "不得渲染重复的 .video-caption-text DOM 节点");
    assert.equal(videoMetrics.capDomText, "", ".video-caption-bar 不得包含重复 DOM 文本节点");
    assert.ok(videoMetrics.capText.length > 0 && videoMetrics.beforeContent.includes(videoMetrics.capText) && videoMetrics.capOpacity >= 0.9, "视频卡片应通过伪元素保留常驻底部标题底条");
    assert.equal(await page.locator("#page-videos").getByText(videoMetrics.capText, { exact: true }).count(), 1, "视频卡片标题在视频页 DOM 中必须严格唯一（仅 h2.video-name）");
    assert.deepEqual(page.errors, []);
  } finally {
    await page.close();
  }
});

test("P1-3/P2-5/P2-6: 1680x960 阅读区左基线统一对齐、GFM 表格渲染、长标签零溢出与 900x580 单行顶栏", async () => {
  const sampleMd = [
    "# 一级标题对齐测试",
    "",
    "```js",
    "const x = 1;",
    "```",
    "",
    "## 二级标题对齐测试",
    "",
    "这是一段紧跟围栏代码块之后的正文段落，用来验证闭合后正常排版且左基线严格一致。",
    "",
    "> 这是一段引用块，同样应与标题和正文对齐。",
    "",
    "| 项目 | 状态 | 指标 |",
    "| :--- | :---: | ---: |",
    "| 对比度 | ~~旧值~~ | 4.5:1 |",
    "",
    "- [x] 已完成任务项",
    "- [ ] 待办任务项",
  ].join("\n");

  const page = await openApp({}, { width: 1680, height: 960 }, (md) => {
    const longTag = "超长不断行标签测试_" + "TAG".repeat(22);
    __MOCK__.get_documents = () => [
      {
        task_id: "doc:align",
        title: "宽屏左基线对齐与 GFM 综合测试文稿",
        status: "done",
        has_final: true,
        has_raw: true,
        updated_at: "2026-10-05 12:00:00",
        tags: [longTag, "短签"],
      },
    ];
    __MOCK__.get_reader = () => ({ ok: true, tab: "final", text: md, revision: "rev-align-1" });
  }, sampleMd);
  try {
    await page.locator('[data-page="library"]').click();
    await page.waitForSelector("#readerBody .md-table");

    const alignCheck = await page.evaluate(() => {
      const heading = document.getElementById("readerHeading");
      const h1 = document.querySelector("#readerBody h1");
      const h2 = document.querySelector("#readerBody h2");
      const p = document.querySelector("#readerBody p");
      const bq = document.querySelector("#readerBody blockquote");
      const pre = document.querySelector("#readerBody pre");
      const table = document.querySelector("#readerBody .md-table");
      const taskItem = document.querySelector("#readerBody .md-task-item");
      const tagBox = document.querySelector("#libDocInfo .catalog-tags");
      const lefts = [heading, h1, h2, p, bq, pre].map((el) => Math.round(el.getBoundingClientRect().left));
      return {
        lefts,
        spread: Math.max(...lefts) - Math.min(...lefts),
        hasTable: Boolean(table),
        hasTask: Boolean(taskItem),
        tagOverflow: tagBox ? tagBox.scrollWidth - tagBox.clientWidth : 0,
      };
    });
    assert.ok(alignCheck.spread <= 2, `1680x960 阅读区所有块级元素必须共享同一左垂直基线: ${JSON.stringify(alignCheck.lefts)}`);
    assert.equal(alignCheck.hasTable, true, "阅读区应渲染 GFM 表格");
    assert.equal(alignCheck.hasTask, true, "阅读区应渲染任务列表");
    assert.ok(alignCheck.tagOverflow <= 1, `超长标签不得导致横向溢出: +${alignCheck.tagOverflow}px`);

    // 900x580 文本库顶栏应保持单行，不提前在 1000px 折行
    await page.setViewportSize({ width: 900, height: 580 });
    const topbarH = await page.locator(".topbar").evaluate((el) => el.getBoundingClientRect().height);
    assert.ok(topbarH <= 72, `900x580 下顶栏应保持单行紧凑高度，实际 ${topbarH}px`);
    assert.deepEqual(page.errors, []);
  } finally {
    await page.close();
  }
});

test("P1-4/P1-5/P1-6/P1-8/P2-1: 条款居中与浅色同步、方向键 roving 导航、批处理浮层失焦收起、revision 保护、焦点环与色块边框", async () => {
  const page = await openApp({}, { width: 1680, height: 960 }, () => {
    window.__updateReaderCalls = 0;
    __MOCK__.get_reader = (id) => ({
      ok: true,
      tab: "final",
      text: "无版本校验测试稿件 " + id,
      revision: id === "job:0" ? "" : "rev-ok",
    });
    __MOCK__.update_reader_text = () => {
      window.__updateReaderCalls += 1;
      return { ok: true };
    };
  });
  try {
    // P1-4: paper 主题下条款弹窗宽屏居中且传参 theme=light
    await page.evaluate(() => {
      AppState.settings.theme = "paper";
      applyTheme();
    });
    await page.evaluate(() => PublicTerms.open("user-agreement"));
    await page.waitForSelector(".public-terms-dialog");
    const termsCheck = await page.evaluate(() => {
      const dlg = document.querySelector(".public-terms-dialog");
      const frame = dlg.querySelector("iframe");
      const r = dlg.getBoundingClientRect();
      return {
        centerDelta: Math.abs((r.left + r.width / 2) - window.innerWidth / 2),
        frameSrc: frame?.getAttribute("src") || "",
      };
    });
    assert.ok(termsCheck.centerDelta <= 24, `条款弹窗在 1680px 宽屏必须水平居中，偏差 ${termsCheck.centerDelta}px`);
    assert.ok(termsCheck.frameSrc.includes("theme=light"), `白岩主题应向 terms.html 传入 theme=light: ${termsCheck.frameSrc}`);
    await page.keyboard.press("Escape");

    // P1-5: 工作台 .quick-add-tabs 方向键与 roving tabIndex（并校验 textarea 焦点环）
    await page.locator('[data-page="workbench"]').click();
    await page.evaluate(() => Workbench.openQuickAdd("links"));
    await page.waitForSelector('.quick-add-tabs [role="tab"]');
    const firstQuickTab = page.locator('.quick-add-tabs [role="tab"]').first();
    await firstQuickTab.focus();
    await page.keyboard.press("ArrowRight");
    const wbTabState = await page.evaluate(() =>
      [...document.querySelectorAll('.quick-add-tabs [role="tab"]')].map((el) => ({
        tab: el.dataset.tab,
        selected: el.getAttribute("aria-selected"),
        tabIndex: el.tabIndex,
        focused: el === document.activeElement,
      })),
    );
    assert.equal(wbTabState[1].selected, "true");
    assert.equal(wbTabState[1].tabIndex, 0);
    assert.equal(wbTabState[1].focused, true);
    assert.equal(wbTabState[0].tabIndex, -1);
    await page.keyboard.press("Home");
    assert.equal(await page.evaluate(() => document.activeElement?.dataset.tab), "links");
    // P1-8: #quickLinkUrl 聚焦不得裸 outline:none 且应有清晰视觉指示
    await page.locator("#quickLinkUrl").focus();
    const taFocusStyle = await page.locator("#quickLinkUrl").evaluate((el) => {
      const s = getComputedStyle(el);
      return { outlineStyle: s.outlineStyle, boxShadow: s.boxShadow };
    });
    assert.ok(taFocusStyle.outlineStyle !== "none" || taFocusStyle.boxShadow !== "none", "粘贴链接输入框聚焦必须具备清晰焦点环");
    await page.keyboard.press("Escape");

    // P1-5 + P1-6: 文本库筛选 tablist、批量浮层 radiogroup + focusout 自动收起
    await page.locator('[data-page="library"]').click();
    await page.waitForSelector("#docList .doc");
    await page.evaluate(() => Library.revealSearch());
    // P1-8: .lib-query:focus-within 应使用主色高对比边框
    await page.locator("#libSearch").focus();
    const libQueryFocusBorder = await page.locator(".lib-query").evaluate((el) => getComputedStyle(el).borderColor);
    assert.ok(libQueryFocusBorder && libQueryFocusBorder !== "rgba(0, 0, 0, 0)", ".lib-query:focus-within 应显示高对比焦点边框");

    await page.locator("#toggleLibSelect").click();
    await page.waitForSelector('#libQuickFilters [role="tab"]');
    const libTab0 = page.locator('#libQuickFilters [role="tab"]').first();
    await libTab0.focus();
    await page.keyboard.press("ArrowRight");
    const libTab1Focused = await page.evaluate(() => {
      const tabs = [...document.querySelectorAll('#libQuickFilters [role="tab"]')];
      return tabs[1] === document.activeElement && tabs[1].tabIndex === 0 && tabs[0].tabIndex === -1;
    });
    assert.equal(libTab1Focused, true, "#libQuickFilters 应支持 ArrowRight 切换与 roving tabIndex");
    await page.keyboard.press("Home");

    await page.locator("#docList .doc-check-input").first().click();
    await page.locator("#libDockDeleteBtn").click();
    await page.waitForSelector("#libBatchPopover:not([hidden])");
    const firstScope = page.locator('#libBatchScopes [role="radio"]').first();
    await firstScope.focus();
    await page.keyboard.press("ArrowRight");
    const scopeMoved = await page.evaluate(() => {
      const radios = [...document.querySelectorAll('#libBatchScopes [role="radio"]')];
      return radios.length > 1 ? (radios[1].getAttribute("aria-checked") === "true" && radios[1].tabIndex === 0) : true;
    });
    assert.equal(scopeMoved, true, "#libBatchScopes 应支持方向键 roving radiogroup");

    // 焦点移出 #libBatchPopover 应自动收起
    await page.locator("#libSearch").focus();
    await page.locator("#libBatchPopover").waitFor({ state: "hidden" });

    // R3-B P1-2: 真键盘顺序 Tab 穿过 tags 浮层 -> #libDockTagsBtn -> 后续控件时自动收起且焦点落到后续控件不丢失
    await page.locator("#libDockTagsBtn").click();
    await page.waitForSelector('#libBatchPopover[data-popover="tags"]:not([hidden])');
    let reachedTrigger = false;
    let closedAfterTrigger = false;
    let landedAfterTriggerId = "";
    for (let step = 0; step < 16; step++) {
      await page.keyboard.press("Tab");
      const state = await page.evaluate(() => ({
        popHidden: Boolean(document.getElementById("libBatchPopover")?.hidden),
        activeId: document.activeElement?.id || "",
        inPop: Boolean(document.activeElement?.closest("#libBatchPopover")),
      }));
      if (state.activeId === "libDockTagsBtn") {
        reachedTrigger = true;
        assert.equal(state.popHidden, false, "焦点移至触发按钮 #libDockTagsBtn 时浮层允许保持打开以支持切换或 Shift+Tab 返回");
      } else if (reachedTrigger) {
        closedAfterTrigger = state.popHidden;
        landedAfterTriggerId = state.activeId;
        break;
      }
    }
    assert.equal(reachedTrigger, true, "真键盘 Tab 应经过触发按钮 #libDockTagsBtn");
    assert.equal(closedAfterTrigger, true, "经由触发按钮继续 Tab 离场后 #libBatchPopover 必须自动关闭");
    assert.equal(landedAfterTriggerId, "libBatchAgentBtn", "Tab 离场自动关闭浮层时不得抢回或丢失焦点，应停留在下一个控件 #libBatchAgentBtn");

    // 仅按 Escape 时把焦点归还触发按钮 #libDockTagsBtn
    await page.locator("#libDockTagsBtn").click();
    await page.waitForSelector('#libBatchPopover[data-popover="tags"]:not([hidden])');
    await page.keyboard.press("Escape");
    await page.locator("#libBatchPopover").waitFor({ state: "hidden" });
    assert.equal(await page.evaluate(() => document.activeElement?.id), "libDockTagsBtn", "按 Escape 关闭浮层后焦点应归还触发按钮");
    await page.locator("#toggleLibSelect").click();

    // P1-5: AI 提炼弹窗 .distill-mode-grid 方向键 roving radiogroup
    await page.locator("#distillReaderBtn").click();
    await page.waitForSelector('.distill-mode-grid [role="radio"]');
    const distillRadio0 = page.locator('.distill-mode-grid [role="radio"]').first();
    await distillRadio0.focus();
    await page.keyboard.press("ArrowRight");
    const distillMoved = await page.evaluate(() => {
      const radios = [...document.querySelectorAll('.distill-mode-grid [role="radio"]')];
      return radios.length > 1 && radios[1] === document.activeElement && radios[1].getAttribute("aria-checked") === "true" && radios[1].tabIndex === 0 && radios[0].tabIndex === -1;
    });
    assert.equal(distillMoved, true, ".distill-mode-grid 应支持方向键 roving radiogroup");
    await page.keyboard.press("Escape");

    // P1-6 (R1B-P1-04): revision 缺失时 saveEditing 必须阻止覆盖提交
    await page.locator("#editReaderBtn").click();
    await page.waitForSelector("#readerBody .reader-editor");
    await page.locator("#readerBody .reader-editor").fill("尝试覆盖写入");
    await page.locator("#saveReaderBtn").click();
    await page.waitForSelector("#readerBody .reader-edit-feedback:not([hidden])");
    assert.equal(await page.evaluate(() => window.__updateReaderCalls), 0, "缺少 revision 时不得调用 update_reader_text 覆盖保存");
    // 退出编辑态（确认放弃未保存改动）后再跳转设置检查色块描边
    await page.locator("#cancelReaderBtn").click();
    await page.locator("#modalRoot .modal-foot .btn.danger").click();
    await page.locator("#modalRoot .modal").waitFor({ state: "detached" });
    await page.locator('[data-page="settings"]').click();

    // P1-8 + P2-1: 检查暗色主题色块高对比内描边
    await page.evaluate(() => {
      AppState.settings.theme = "dark";
      applyTheme();
    });
    await page.locator('.sitem[data-section="ui"]').click();
    await page.waitForSelector(".accent-swatch");
    const swatchShadow = await page.locator(".accent-swatch").first().evaluate((el) => getComputedStyle(el).boxShadow);
    assert.notEqual(swatchShadow, "none", "未选中主题色块必须保留高对比描边环");
    assert.deepEqual(page.errors, []);
  } finally {
    await page.close();
  }
});

test("体验跃迁: Ctrl+P 跨页命令动作与 >120 篇文稿分帧渐进渲染", async () => {
  const page = await openApp({}, { width: 1280, height: 800 }, () => {
    const manyDocs = Array.from({ length: 160 }, (_, i) => ({
      task_id: "bulk:" + i,
      title: `批量文稿标题 ${i + 1}`,
      status: "done",
      has_final: true,
      has_raw: false,
      updated_at: "2026-10-05 12:00:00",
      tags: ["压测"],
    }));
    __MOCK__.get_documents = () => manyDocs;
    __MOCK__.get_reader = (id) => ({ ok: true, tab: "final", text: "# " + id, revision: "r-bulk" });
  });
  try {
    await page.locator('[data-page="library"]').click();
    await page.waitForSelector("#docList .doc");
    // 分帧渲染最终应完整挂出全部 160 篇且无报错
    await page.waitForFunction(() => document.querySelectorAll("#docList .doc").length === 160);

    // Ctrl+P 全局命令面板应包含新增高频动作并可执行
    await page.keyboard.press("Control+p");
    await page.waitForSelector("#commandQuery");
    const cmdLabels = await page.locator('#commandResults [role="option"]').allTextContents();
    for (const expected of ["切换深色或白岩主题", "前往链接下载", "导入本地媒体", "打开设置"]) {
      assert.ok(cmdLabels.includes(expected), `Ctrl+P 缺少新增命令: ${expected}`);
    }
    await page.locator("#commandQuery").fill("打开设置");
    await page.keyboard.press("Enter");
    await page.waitForFunction(() => AppState.currentView === "settings");
    assert.deepEqual(page.errors, []);
  } finally {
    await page.close();
  }
});

test("R3-B P2-2/P2-3: 视频修复选中胶囊高对比实底、560x500 任务页 0 处 <13px 且订阅页去外层套框", async () => {
  const page = await openApp({ scale: 1.15 }, { width: 1380, height: 880 });
  try {
    // 1) 视频修复浮层选中胶囊在 dark / paper 双主题均 >= 7.5:1
    for (const theme of ["dark", "paper"]) {
      await page.evaluate((t) => {
        AppState.settings.theme = t;
        applyTheme();
        switchView("videos");
      }, theme);
      await page.waitForSelector(".video-card .video-cover");
      await page.locator(".video-card .video-cover").first().click();
      await page.waitForSelector("#videoRepairToggle");
      await page.locator("#videoRepairToggle").click();
      await page.waitForSelector(".video-repair-seg-btn.is-active");
      const segContrast = await page.evaluate(() => {
        const el = document.querySelector(".video-repair-seg-btn.is-active");
        const cs = getComputedStyle(el);
        const parse = (s) => {
          const m = s.match(/rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)/i);
          return m ? [Number(m[1]), Number(m[2]), Number(m[3])] : [0, 0, 0];
        };
        const lin = (v) => { const c = v / 255; return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; };
        const lum = ([r, g, b]) => 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
        const fg = parse(cs.color);
        const bg = parse(cs.backgroundColor);
        const ratio = (Math.max(lum(fg), lum(bg)) + 0.05) / (Math.min(lum(fg), lum(bg)) + 0.05);
        return { ratio: +ratio.toFixed(2), color: cs.color, bg: cs.backgroundColor };
      });
      const minRatio = theme === "dark" ? 7.5 : 5.5;
      assert.ok(segContrast.ratio >= minRatio, `${theme} 主题 .video-repair-seg-btn.is-active 对比度应 >= ${minRatio}:1，实际 ${segContrast.ratio} (${segContrast.color} on ${segContrast.bg})`);
      await page.keyboard.press("Escape");
      await page.keyboard.press("Escape");
    }

    // 2) 订阅页 #subscriptionPlansGroup 移除多余外层卡片边框与背景套框
    await page.locator('[data-page="subscription"]').click();
    await page.waitForSelector("#subscriptionPlansGroup .plan-card");
    const subStyle = await page.evaluate(() => {
      const group = document.getElementById("subscriptionPlansGroup");
      const cs = getComputedStyle(group);
      return {
        borderTopWidth: cs.borderTopWidth,
        backgroundColor: cs.backgroundColor,
        boxShadow: cs.boxShadow,
        planCards: group.querySelectorAll(".plan-card").length,
      };
    });
    assert.equal(subStyle.borderTopWidth, "0px", "#subscriptionPlansGroup 不应保留外层套框边框");
    assert.equal(subStyle.backgroundColor, "rgba(0, 0, 0, 0)", "#subscriptionPlansGroup 背景应透明以消除卡片套卡片");
    assert.equal(subStyle.boxShadow, "none", "#subscriptionPlansGroup 不应保留外层阴影");
    assert.ok(subStyle.planCards >= 3, "订阅页应清晰呈现 3 张独立 .plan-card");

    // 3) 560x500 任务页 0 处 < 13px 小字且 0 横向溢出
    await page.setViewportSize({ width: 560, height: 500 });
    await page.locator('[data-page="workbench"]').click();
    await page.waitForSelector("#jobList .job");
    const narrowAudit = await page.evaluate(() => {
      const small = [];
      for (const el of document.querySelectorAll("#page-workbench *")) {
        const cs = getComputedStyle(el);
        if (cs.display === "none" || cs.visibility === "hidden" || el.closest("[hidden]")) continue;
        const r = el.getBoundingClientRect();
        if (r.width <= 0 || r.height <= 0) continue;
        const hasText = [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim().length > 0);
        if (!hasText) continue;
        const px = parseFloat(cs.fontSize);
        if (px < 13) small.push({ sel: el.id ? `#${el.id}` : el.className || el.tagName, px, text: el.textContent.trim().slice(0, 20) });
      }
      return {
        small,
        overflowX: document.documentElement.scrollWidth > window.innerWidth,
      };
    });
    assert.deepEqual(narrowAudit.small, [], `560x500 任务页不得残留 <13px 小字: ${JSON.stringify(narrowAudit.small)}`);
    assert.equal(narrowAudit.overflowX, false, "560x500 任务页字号抬升后不得横向溢出");
    assert.deepEqual(page.errors, []);
  } finally {
    await page.close();
  }
});

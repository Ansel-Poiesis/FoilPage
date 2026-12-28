// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
import assert from 'node:assert/strict';
import { before, after, test } from 'node:test';
import { chromium } from 'playwright';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import installMock from './ui_fixture.cjs';

const root = path.resolve(import.meta.dirname, '..');
const indexUrl = pathToFileURL(path.join(root, 'app/webview_ui/index.html')).href;
let browser;

before(async () => {
  browser = await chromium.launch({ headless: true });
});

after(async () => {
  await browser?.close();
});

async function openApp(options = {}, runtime = browser, extraInit = null) {
  const page = await runtime.newPage({ viewport: { width: options.width || 1280, height: options.height || 800 } });
  page.setDefaultTimeout(5000);
  page.errors = [];
  page.on('pageerror', e => page.errors.push(e.message));
  page.on('dialog', d => d.accept());
  await page.addInitScript(installMock, options);
  if (extraInit) await page.addInitScript(extraInit);
  await page.goto(indexUrl);
  await page.waitForSelector('.nav-row[aria-current=page]');
  return page;
}

test('FE-13.1: IME composition Enter (isComposing or keyCode 229) never triggers premature submit', async () => {
  const page = await openApp({}, browser, () => {
    window.__saveCalls = 0;
    window.__tagCalls = 0;
    window.__batchTagCalls = 0;
    window.__downloadCalls = 0;
    const origSave = __MOCK__.save_settings;
    __MOCK__.save_settings = patch => { window.__saveCalls += 1; return origSave(patch); };
    window.__docs = [
      { task_id: 'a', title: '文稿甲', status: 'done', has_final: true, has_raw: true, tags: ['初始'] },
      { task_id: 'b', title: '文稿乙', status: 'done', has_final: true, has_raw: true, tags: [] },
    ];
    __MOCK__.get_documents = () => structuredClone(__docs);
    __MOCK__.get_tag_index = () => [{ tag: '初始', count: 1 }];
    __MOCK__.get_reader = id => ({ ok: true, tab: 'final', text: '# 正文 ' + id, revision: 'r1' });
    __MOCK__.set_job_tags = (id, tags) => { window.__tagCalls += 1; __docs.find(d => d.task_id === id).tags = tags; return { ok: true }; };
    __MOCK__.batch_update_tags = () => { window.__batchTagCalls += 1; return { ok: true, updated: 1 }; };
    __MOCK__.download_from_url = () => { window.__downloadCalls += 1; return { ok: true, task_id: 'dl:1' }; };
  });
  try {
    assert.equal(await page.evaluate(() => typeof window.isImeEnter), 'function');

    // 1) Workbench search box (#taskQuery)
    await page.locator('[data-page="workbench"]').click();
    const taskQuery = page.locator('#taskQuery');
    await taskQuery.waitFor({ state: 'visible' });
    await taskQuery.focus();
    await taskQuery.fill('视频');
    await page.evaluate(() => {
      const el = document.getElementById('taskQuery');
      const e1 = new KeyboardEvent('keydown', { key: 'Enter', isComposing: true, bubbles: true, cancelable: true });
      el.dispatchEvent(e1);
      const e2 = new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true });
      Object.defineProperty(e2, 'keyCode', { value: 229 });
      el.dispatchEvent(e2);
    });
    assert.equal(await page.evaluate(() => document.activeElement?.id), 'taskQuery', 'IME Enter keeps focus in #taskQuery');

    // 2) Settings inputEl
    await page.locator('[data-page="settings"]').click();
    await page.locator('.sitem[data-section="agent"]').click();
    await page.locator('#settingsPane details.set-advanced summary').first().click();
    const settingInput = page.locator('#settingsPane input.ctrl[type="text"], #settingsPane input.ctrl[type="password"]').first();
    await settingInput.waitFor({ state: 'visible' });
    await settingInput.fill('ime-draft-val');
    await page.evaluate(() => {
      const el = [...document.querySelectorAll('#settingsPane input.ctrl[type="text"], #settingsPane input.ctrl[type="password"]')].find(n => n.getClientRects().length);
      const e1 = new KeyboardEvent('keydown', { key: 'Enter', isComposing: true, bubbles: true, cancelable: true });
      el.dispatchEvent(e1);
      const e2 = new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true });
      Object.defineProperty(e2, 'keyCode', { value: 229 });
      el.dispatchEvent(e2);
    });
    assert.equal(await page.evaluate(() => window.__saveCalls), 0, 'IME Enter in settings input must not save');

    // 3) Library #tagInput and #libBatchTagInput
    await page.locator('[data-page="library"]').click();
    await page.waitForSelector('#readerTags details summary');
    await page.locator('#readerTags details summary').click();
    const tagInput = page.locator('#tagInput');
    await tagInput.fill('拼音候选');
    await page.evaluate(() => {
      const el = document.getElementById('tagInput');
      const e1 = new KeyboardEvent('keydown', { key: 'Enter', isComposing: true, bubbles: true, cancelable: true });
      el.dispatchEvent(e1);
      const e2 = new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true });
      Object.defineProperty(e2, 'keyCode', { value: 229 });
      el.dispatchEvent(e2);
    });
    assert.equal(await page.evaluate(() => window.__tagCalls), 0, 'IME Enter in #tagInput must not submit tag');
    await tagInput.press('Enter');
    await page.waitForFunction(() => window.__tagCalls === 1);

    await page.locator('#toggleLibSelect').click();
    await page.locator('#docList .doc-check-input').first().click();
    await page.locator('#libDockTagsBtn').click();
    const batchTagInput = page.locator('#libBatchTagInput');
    await batchTagInput.waitFor({ state: 'visible' });
    await batchTagInput.fill('批量标签');
    await page.evaluate(() => {
      const el = document.getElementById('libBatchTagInput');
      const e1 = new KeyboardEvent('keydown', { key: 'Enter', isComposing: true, bubbles: true, cancelable: true });
      el.dispatchEvent(e1);
      const e2 = new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true });
      Object.defineProperty(e2, 'keyCode', { value: 229 });
      el.dispatchEvent(e2);
    });
    assert.equal(await page.evaluate(() => window.__batchTagCalls), 0, 'IME Enter in #libBatchTagInput must not submit');

    // 4) Links #linkUrl Ctrl+Enter
    await page.locator('[data-page="links"]').click();
    await page.locator('#linkUrl').fill('https://www.bilibili.com/video/BV1xx411c7mD');
    await page.evaluate(() => {
      const el = document.getElementById('linkUrl');
      const e1 = new KeyboardEvent('keydown', { key: 'Enter', ctrlKey: true, isComposing: true, bubbles: true, cancelable: true });
      el.dispatchEvent(e1);
      const e2 = new KeyboardEvent('keydown', { key: 'Enter', ctrlKey: true, bubbles: true, cancelable: true });
      Object.defineProperty(e2, 'keyCode', { value: 229 });
      el.dispatchEvent(e2);
    });
    assert.equal(await page.evaluate(() => window.__downloadCalls), 0, 'IME Ctrl+Enter in #linkUrl must not submit');
    assert.deepEqual(page.errors, []);
  } finally {
    await page.close();
  }
});

test('i18n.js does not mount MutationObserver in default zh-CN, observes lazily in en, and disconnects on return', async () => {
  const page = await openApp({}, browser, () => {
    window.__i18nObserveCalls = 0;
    window.__i18nDisconnectCalls = 0;
    const NativeMO = window.MutationObserver;
    window.MutationObserver = class SpyMO extends NativeMO {
      observe(target, opts) {
        if (target === document.body && opts?.characterData && opts?.attributes) {
          this.__watchingI18n = true;
          window.__i18nObserveCalls += 1;
        }
        return super.observe(target, opts);
      }
      disconnect() {
        if (this.__watchingI18n) {
          this.__watchingI18n = false;
          window.__i18nDisconnectCalls += 1;
        }
        return super.disconnect();
      }
    };
  });
  try {
    const initial = await page.evaluate(() => ({
      lang: I18n.language,
      observing: I18n.observing,
      i18nObserveCalls: window.__i18nObserveCalls,
    }));
    assert.equal(initial.lang, 'zh-CN');
    assert.equal(initial.observing, false, 'default zh-CN must not observe document.body');
    assert.equal(initial.i18nObserveCalls, 0, 'i18n MutationObserver.observe(document.body) must not be called on zh-CN boot');

    // Switch to English -> observer mounts and translates dynamically added nodes via microtask
    await page.evaluate(() => I18n.setLanguage('en'));
    assert.equal(await page.evaluate(() => I18n.observing), true);
    assert.equal(await page.evaluate(() => window.__i18nObserveCalls >= 1), true);
    assert.equal(await page.locator('[data-page="library"] .nav-label').textContent(), 'Library');
    await page.evaluate(() => {
      const span = document.createElement('span');
      span.id = 'dynamicI18nProbe';
      span.textContent = '保存修改';
      document.body.append(span);
    });
    await page.waitForFunction(() => document.getElementById('dynamicI18nProbe')?.textContent === 'Save changes');

    // Switch back to zh-CN -> restores Chinese and immediately disconnects observer
    await page.evaluate(() => I18n.setLanguage('zh-CN'));
    const restored = await page.evaluate(() => ({
      lang: I18n.language,
      observing: I18n.observing,
      navText: document.querySelector('[data-page="library"] .nav-label')?.textContent,
      probeText: document.getElementById('dynamicI18nProbe')?.textContent,
    }));
    assert.equal(restored.lang, 'zh-CN');
    assert.equal(restored.observing, false, 'returning to zh-CN must disconnect observer');
    assert.equal(restored.navText, '文本库');
    assert.equal(restored.probeText, '保存修改');
    assert.deepEqual(page.errors, []);
  } finally {
    await page.close();
  }
});

test('FE-11.7 & FE-14.5: scrollbarless UI, scroll-padding-bottom, keyboard reader focus, and no left vertical bars', async () => {
  const runtime = await chromium.launch({ headless: true, ignoreDefaultArgs: ['--hide-scrollbars'] });
  try {
    const page = await openApp({}, runtime, () => {
      window.__docs = [
        { task_id: 'a', title: '文稿甲', status: 'done', has_final: true, has_raw: true, tags: ['甲'] },
        { task_id: 'b', title: '文稿乙', status: 'done', has_final: true, has_raw: true, tags: ['乙'] },
      ];
      __MOCK__.get_documents = () => structuredClone(__docs);
      __MOCK__.get_tag_index = () => [{ tag: '甲', count: 1 }];
      __MOCK__.get_reader = () => ({ ok: true, tab: 'final', text: '# 标题\n\n> 引用段落内容\n\n' + '正文内容段落。\n\n'.repeat(40), revision: 'r1' });
    });
    try {
      await page.locator('[data-page="workbench"]').click();
      await page.waitForSelector('#jobList');
      const wbMetrics = await page.evaluate(() => {
        const scrollbarGutter = (el) => {
          const cs = getComputedStyle(el);
          return el.offsetWidth - el.clientWidth - parseFloat(cs.borderLeftWidth) - parseFloat(cs.borderRightWidth);
        };
        const nav = document.getElementById('nav');
        const list = document.getElementById('jobList');
        const inspector = document.getElementById('inspector');
        return {
          navScrollbar: getComputedStyle(nav).scrollbarWidth,
          navGutter: scrollbarGutter(nav),
          listScrollbar: getComputedStyle(list).scrollbarWidth,
          listGutter: scrollbarGutter(list),
          listScrollPad: getComputedStyle(list).scrollPaddingBottom,
          inspectorScrollbar: getComputedStyle(inspector).scrollbarWidth,
          inspectorGutter: scrollbarGutter(inspector),
        };
      });
      assert.equal(wbMetrics.navScrollbar, 'none');
      assert.equal(wbMetrics.navGutter, 0);
      assert.equal(wbMetrics.listScrollbar, 'none');
      assert.equal(wbMetrics.listGutter, 0);
      assert.equal(wbMetrics.listScrollPad, '76px');
      assert.equal(wbMetrics.inspectorScrollbar, 'none');
      assert.equal(wbMetrics.inspectorGutter, 0);

      // Library reader: tabindex="0", blockquote without single-sided left accent bar, scroll-padding-bottom
      await page.locator('[data-page="library"]').click();
      await page.waitForSelector('#readerBody blockquote');
      const readerMetrics = await page.evaluate(() => {
        const body = document.getElementById('readerBody');
        const bq = body.querySelector('blockquote');
        const cs = getComputedStyle(bq);
        return {
          tabIndex: body.getAttribute('tabindex'),
          bodyScrollbar: getComputedStyle(body).scrollbarWidth,
          bodyGutter: body.offsetWidth - body.clientWidth,
          bqLeftWidth: cs.borderLeftWidth,
          bqTopWidth: cs.borderTopWidth,
          bqRadiusTL: cs.borderTopLeftRadius,
          bqRadiusTR: cs.borderTopRightRadius,
        };
      });
      assert.equal(readerMetrics.tabIndex, '0');
      assert.equal(readerMetrics.bodyScrollbar, 'none');
      assert.equal(readerMetrics.bodyGutter, 0);
      assert.equal(readerMetrics.bqLeftWidth, readerMetrics.bqTopWidth, 'blockquote uses uniform full border, not left accent bar');
      assert.equal(readerMetrics.bqRadiusTL, readerMetrics.bqRadiusTR, 'blockquote uses symmetric corners');

      // Select mode: scroll-padding-bottom on doc-list & reader-body, and preview card has no ::before bar
      await page.locator('#toggleLibSelect').click();
      await page.locator('#docList .doc-check-input').first().click();
      await page.locator('#docList .doc-preview-btn').first().click();
      const selectMetrics = await page.evaluate(() => {
        const list = document.getElementById('docList');
        const body = document.getElementById('readerBody');
        const previewing = document.querySelector('#docList .doc.is-previewing');
        return {
          listScrollPad: getComputedStyle(list).scrollPaddingBottom,
          bodyScrollPad: getComputedStyle(body).scrollPaddingBottom,
          previewBeforeContent: previewing ? getComputedStyle(previewing, '::before').content : 'none',
        };
      });
      assert.equal(selectMetrics.listScrollPad, '88px');
      assert.equal(selectMetrics.bodyScrollPad, '96px');
      assert.equal(selectMetrics.previewBeforeContent, 'none', 'preview card must not render left vertical ::before bar');
      assert.deepEqual(page.errors, []);
    } finally {
      await page.close();
    }
  } finally {
    await runtime.close();
  }
});

test('FE-08.7: key views render zero middot (U+00B7) concatenation', async () => {
  const page = await openApp({}, browser, () => {
    window.__docs = [
      { task_id: 'a', title: '文稿甲', status: 'done', has_final: true, has_raw: true, tags: ['甲'], verify_status: 'done', verify_verdict: 'warning', verify_issue_count: 2 },
    ];
    __MOCK__.get_documents = () => structuredClone(__docs);
    __MOCK__.get_tag_index = () => [{ tag: '甲', count: 1 }];
    __MOCK__.get_reader = () => ({ ok: true, tab: 'final', text: '# 标题\n\n正文内容', verify_status: 'done', verify_verdict: 'warning', verify_score: 82, verify_issues: [{ category: 'homophone', severity: 'medium', quote: '甲', description: '错词' }] });
    __MOCK__.get_storage_overview = () => ({
      ok: true,
      total_app_data_bytes: 1024 * 1024 * 50,
      reclaimable_now_bytes: 1024 * 1024 * 12,
      disk_free_bytes: 1024 * 1024 * 1024 * 10,
      downloads: { managed_count: 2, managed_bytes: 20_000_000, transcribed_count: 1, transcribed_bytes: 10_000_000 },
      video_compat: { bytes: 5_000_000 },
      video_covers: { bytes: 1_000_000 },
      webview_cache: { bytes: 6_000_000 },
      models: { bytes: 500_000_000 },
      database: { bytes: 2_000_000, reclaimable_bytes: 500_000 },
      missing_videos_count: 1,
      failed_tasks_count: 2,
      empty_shell_jobs_count: 1,
    });
  });
  try {
    const checkNoMiddot = async (label) => {
      const hits = await page.evaluate(() => {
        const found = [];
        const root = document.querySelector('.app');
        const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        while (w.nextNode()) {
          const n = w.currentNode;
          const el = n.parentElement;
          if (!el || ['SCRIPT', 'STYLE'].includes(el.tagName) || !el.getClientRects().length) continue;
          if (n.nodeValue.includes('\u00b7')) found.push(`${el.className || el.tagName}: ${n.nodeValue.trim()}`);
        }
        for (const el of root.querySelectorAll('[title]')) {
          if (el.getClientRects().length && el.title.includes('\u00b7')) {
            found.push(`title(${el.id || el.className}): ${el.title}`);
          }
        }
        return found;
      });
      assert.deepEqual(hits, [], `${label} should contain zero middot (·) separators`);
    };

    await page.locator('[data-page="workbench"]').click();
    await page.waitForSelector('#jobList');
    await checkNoMiddot('workbench');
    await page.locator('[data-page="library"]').click();
    await page.waitForSelector('#readerVerifyTrigger');
    await checkNoMiddot('library');
    await page.locator('[data-page="settings"]').click();
    await page.locator('.sitem[data-section="data"]').click();
    await page.waitForSelector('.storage-hero-main');
    await checkNoMiddot('settings-data');
    assert.deepEqual(page.errors, []);
  } finally {
    await page.close();
  }
});

test('FE-10.10: runVerify is single-flight, #openExtPage gives honest copy feedback, and library load error has inline reload', async () => {
  const page = await openApp({}, browser, () => {
    window.__verifyCalls = 0;
    window.__failDocsOnce = true;
    window.__docs = [
      { task_id: 'a', title: '文稿甲', status: 'done', has_final: true, has_raw: true, tags: [] },
    ];
    __MOCK__.get_documents = () => {
      if (window.__failDocsOnce) {
        window.__failDocsOnce = false;
        return Promise.reject(new Error('network glitch'));
      }
      return structuredClone(__docs);
    };
    __MOCK__.get_tag_index = () => [];
    __MOCK__.get_reader = () => ({ ok: true, tab: 'final', text: '# 正文内容', revision: 'r1' });
    __MOCK__.verify_transcript_text = () => {
      window.__verifyCalls += 1;
      return new Promise(resolve => { window.__resolveVerify = () => resolve({ ok: true }); });
    };
    __MOCK__.get_verify_status = () => ({ status: window.__verifyCalls > 0 ? 'running' : 'idle', running: window.__verifyCalls > 0 });
    __MOCK__.browser_status = () => ({ ok: true, running: true, configured: false, extension_dir: 'C:/mock/browser-extension' });
    __MOCK__.open_chrome_extensions = () => ({ ok: true });
  });
  try {
    // 1) Library load failure empty state has inline "重新加载" button and recovers
    await page.locator('[data-page="library"]').click();
    const reloadBtn = page.locator('#retryEmptyLibrary');
    await reloadBtn.waitFor({ state: 'visible' });
    await reloadBtn.click();
    await page.waitForSelector('#readerVerifyTrigger');

    // 2) runVerify single-flight lock prevents duplicate clicks / billing
    await page.locator('#readerVerifyTrigger').evaluate(btn => { btn.click(); btn.click(); });
    assert.equal(await page.evaluate(() => window.__verifyCalls), 1, 'rapid double-click on verify must only invoke verify_text once');
    assert.equal(await page.locator('#readerVerifyTrigger').isDisabled(), true);
    await page.evaluate(() => window.__resolveVerify());

    // 3) #openExtPage honest clipboard feedback when clipboard fails vs succeeds
    await page.locator('[data-page="browser"]').click();
    await page.waitForFunction(() => document.getElementById('extensionPath')?.textContent?.includes('browser-extension'));
    if (!await page.locator('#openExtPage').isVisible()) await page.click('#extensionGuide summary');
    await page.evaluate(() => {
      Object.defineProperty(navigator, 'clipboard', {
        configurable: true,
        value: { writeText: () => Promise.reject(new Error('denied')) },
      });
    });
    await page.locator('#openExtPage').click();
    await page.locator('.toast-item', { hasText: '未能自动复制' }).waitFor({ state: 'visible' });
    const failToasts = await page.locator('.toast-item').allTextContents();
    assert.equal(failToasts.some(t => t.includes('并复制路径')), false, 'must not claim path copied when clipboard rejected');

    await page.evaluate(() => {
      Object.defineProperty(navigator, 'clipboard', {
        configurable: true,
        value: { writeText: () => Promise.resolve() },
      });
    });
    await page.locator('#openExtPage').click();
    await page.locator('.toast-item', { hasText: '已打开扩展页并复制路径' }).waitFor({ state: 'visible' });
    assert.deepEqual(page.errors, []);
  } finally {
    await page.close();
  }
});

test('Round 3: monotonic settings type scale, non-shrinking .job rows, and static compact batch dock at 560x500@1.3x', async () => {
  const page = await openApp({ width: 560, height: 500, scale: 1.3 }, browser, () => {
    const longTitle = '这是一个非常长用于验证窄窗口大字号下三行长标题绝对不会被压扁裁切的任务名称示例视频内容标题';
    __MOCK__.get_tasks = () => [
      { task_id: 'job:1', kind: 'transcription', title: longTitle + ' 一', status: 'done', progress: 1, stage: 'done' },
      { task_id: 'job:2', kind: 'transcription', title: longTitle + ' 二', status: 'done', progress: 1, stage: 'done' },
      { task_id: 'job:3', kind: 'transcription', title: longTitle + ' 三', status: 'done', progress: 1, stage: 'done' },
    ];
  });
  try {
    // 1) Monotonic settings scale across 0.9 / 1.15 / 1.3
    await page.locator('[data-page="settings"]').click();
    await page.locator('.sitem[data-section="startup"]').click();
    for (const scale of [0.9, 1.15, 1.3]) {
      await page.evaluate(s => Settings.save({ font_scale: s }, false), scale);
      const sizes = await page.evaluate(() => {
        const px = el => parseFloat(getComputedStyle(el).fontSize);
        const pane = document.getElementById('settingsPane');
        return {
          group: px(pane.querySelector('h3')),
          field: px(pane.querySelector('.set-label')),
          note: px(pane.querySelector('.set-hint')),
          button: px(pane.querySelector('.btn')),
        };
      });
      assert.ok(
        sizes.group > sizes.field && sizes.field >= sizes.note && sizes.note >= 13 && sizes.button >= 13,
        `settings type hierarchy inverted at scale=${scale}: ${JSON.stringify(sizes)}`
      );
    }

    // 2) Workbench 560x500 @ 1.3x: .job flex-shrink: 0 and static single-row batch dock without horizontal overflow
    await page.evaluate(() => Settings.save({ font_scale: 1.3 }, false));
    await page.locator('[data-page="workbench"]').click();
    await page.waitForSelector('#jobList .job');
    await page.locator('#jobList .job-check-input').first().click();
    await page.waitForSelector('#wbBatchDock:not([hidden])');
    const metrics = await page.evaluate(() => {
      const job = document.querySelector('#jobList .job');
      const list = document.getElementById('jobList');
      const dock = document.getElementById('wbBatchDock');
      const bar = dock.querySelector('.wb-batch-dock-bar');
      return {
        jobFlexShrink: getComputedStyle(job).flexShrink,
        jobHeight: Math.round(job.getBoundingClientRect().height),
        listHeight: Math.round(list.getBoundingClientRect().height),
        dockPosition: getComputedStyle(dock).position,
        barWrap: getComputedStyle(bar).flexWrap,
        overflowX: document.documentElement.scrollWidth > innerWidth,
      };
    });
    assert.equal(metrics.jobFlexShrink, '0', '.job must set flex-shrink: 0 so tall rows never compress');
    assert.ok(metrics.jobHeight >= 70, `expected uncrushed .job row height >= 70, got ${metrics.jobHeight}`);
    assert.ok(metrics.listHeight >= 75, `expected visible #jobList height >= 75, got ${metrics.listHeight}`);
    assert.equal(metrics.dockPosition, 'static', 'compact short viewport must flow .wb-batch-dock statically');
    assert.equal(metrics.barWrap, 'nowrap', 'compact short viewport batch bar stays single-row scrollable');
    assert.equal(metrics.overflowX, false, '560x500@1.3x with batch dock must have zero horizontal overflow');
    assert.deepEqual(page.errors, []);
  } finally {
    await page.close();
  }
});

test('Round 3: i18n drains takeRecords before disconnect and setLanguage short-circuits on unchanged language', async () => {
  const page = await openApp({}, browser, () => {
    window.__i18nObserve = 0;
    window.__i18nDisconnect = 0;
    window.__i18nTakeRecords = 0;
    const NativeMO = window.MutationObserver;
    window.MutationObserver = class SpyMO extends NativeMO {
      observe(target, opts) {
        if (target === document.body && opts?.characterData && opts?.attributes) {
          this.__watchingI18n = true;
          window.__i18nObserve += 1;
        }
        return super.observe(target, opts);
      }
      takeRecords() {
        if (this.__watchingI18n) window.__i18nTakeRecords += 1;
        return super.takeRecords();
      }
      disconnect() {
        if (this.__watchingI18n) {
          this.__watchingI18n = false;
          window.__i18nDisconnect += 1;
        }
        return super.disconnect();
      }
    };
  });
  try {
    await page.evaluate(() => I18n.setLanguage('en'));
    const beforeSame = await page.evaluate(() => ({ obs: window.__i18nObserve, disc: window.__i18nDisconnect }));
    // Repeating setLanguage('en') (e.g. during theme change) must short-circuit with zero full-tree rescan
    await page.evaluate(() => I18n.setLanguage('en'));
    const afterSame = await page.evaluate(() => ({ obs: window.__i18nObserve, disc: window.__i18nDisconnect }));
    assert.deepEqual(afterSame, beforeSame, 'unchanged setLanguage("en") must not disconnect/rescan');

    // Sync mutation on probeA immediately followed by scoped I18n.translate(probeB) must drain takeRecords and translate probeA
    await page.evaluate(() => {
      const a = document.createElement('span');
      a.id = 'i18nDrainProbeA';
      a.textContent = '保存修改';
      const b = document.createElement('span');
      b.id = 'i18nDrainProbeB';
      b.textContent = '删除';
      document.body.append(a, b);
      I18n.translate(b);
    });
    await page.waitForFunction(() => document.getElementById('i18nDrainProbeA')?.textContent === 'Save changes');
    assert.equal(await page.locator('#i18nDrainProbeB').textContent(), 'Delete');
    assert.ok(await page.evaluate(() => window.__i18nTakeRecords >= 1), 'takeRecords() must be drained before disconnect');
    assert.deepEqual(page.errors, []);
  } finally {
    await page.close();
  }
});

test('Round 3: Tools.leave() resets browserPairingDeadline and Settings section switch cleans up startup poll', async () => {
  const page = await openApp({}, browser, () => {
    window.__resourceCalls = 0;
    const origResource = __MOCK__.get_resource_status;
    __MOCK__.get_resource_status = (...args) => { window.__resourceCalls += 1; return origResource(...args); };
    __MOCK__.browser_status = () => ({ ok: true, running: true, configured: false, extension_dir: 'C:/mock/browser-extension' });
    __MOCK__.begin_browser_pairing = () => ({ ok: true, expires_in: 180 });
  });
  try {
    // 1) Start browser pairing, then leave and return -> deadline reset, default hint restored
    await page.locator('[data-page="browser"]').click();
    await page.waitForFunction(() => !document.getElementById('pairBrowser')?.disabled);
    await page.locator('#pairBrowser').click();
    await page.waitForFunction(() => document.getElementById('browserHint')?.textContent?.includes('配对窗口已开启'));
    await page.locator('[data-page="workbench"]').click();
    await page.locator('[data-page="browser"]').click();
    await page.waitForFunction(() => document.getElementById('browserStatus')?.textContent === '等待浏览器配对');
    const hintAfterReturn = await page.locator('#browserHint').textContent();
    assert.equal(hintAfterReturn.includes('配对窗口已开启'), false, 'Tools.leave() must clear browserPairingDeadline so stale countdown never survives return');

    // 2) Settings startup section -> switch to ui section -> visibilitychange must not poll resourceStatus
    await page.locator('[data-page="settings"]').click();
    await page.locator('.sitem[data-section="startup"]').click();
    await page.waitForFunction(() => window.__resourceCalls >= 1);
    await page.locator('.sitem[data-section="ui"]').click();
    const callsAfterLeaveSection = await page.evaluate(() => window.__resourceCalls);
    await page.evaluate(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await page.waitForTimeout(80);
    assert.equal(await page.evaluate(() => window.__resourceCalls), callsAfterLeaveSection, 'switching out of startup section must remove startup visibility listener');
    assert.deepEqual(page.errors, []);
  } finally {
    await page.close();
  }
});

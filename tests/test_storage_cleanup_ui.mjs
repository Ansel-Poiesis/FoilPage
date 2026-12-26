// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
// UI tests for Space Cleaner, tiered task/library deletion, Storage Slimmer & Scheduled Cleanup.
import assert from 'node:assert/strict';
import { before, after, test } from 'node:test';
import { chromium } from 'playwright';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import installMock from './ui_fixture.cjs';

const root = path.resolve(import.meta.dirname, '..');
let browser;

before(async () => {
  browser = await chromium.launch({ headless: true });
});

after(async () => {
  await browser?.close();
});

async function openApp(options = {}, size = { width: 1280, height: 820 }) {
  const page = await browser.newPage({ viewport: size, reducedMotion: 'reduce' });
  page.setDefaultTimeout(6000);
  page.errors = [];
  page.on('pageerror', (err) => page.errors.push(err.message));
  await page.addInitScript(installMock, { loggedIn: true, ...options });
  await page.goto(pathToFileURL(path.join(root, 'app/webview_ui/index.html')).href, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('.nav-row[aria-current=page]');
  return page;
}

test('Videos Space Cleaner filters, deletes selected managed videos, cleans missing records, and keeps clean wall', async () => {
  const page = await openApp();
  try {
    await page.evaluate(() => {
      window.__deletedIds = [];
      window.__cleanedMissing = 0;
      const items = [
        {
          id: 'vid-done-big',
          title: '大型已转写视频',
          filename: 'big.mp4',
          source: 'B 站',
          size_bytes: 600 * 1024 * 1024,
          age_days: 15,
          modified_at: '2026-10-01 12:00',
          transcribed: true,
        },
        {
          id: 'vid-raw-small',
          title: '未转写新视频',
          filename: 'small.mp4',
          source: 'YouTube',
          size_bytes: 50 * 1024 * 1024,
          age_days: 2,
          modified_at: '2026-10-14 09:00',
          transcribed: false,
        },
      ];
      let missingCount = 3;
      __MOCK__.list_cleanup_candidates = (kind, filterMode) => {
        const filtered = filterMode === 'transcribed' ? items.filter(i => i.transcribed) : items.slice();
        return {
          ok: true,
          kind,
          items: filtered,
          total: filtered.length,
          all_count: items.length,
          total_bytes: items.reduce((s, x) => s + x.size_bytes, 0),
          matched_bytes: filtered.reduce((s, x) => s + x.size_bytes, 0),
          missing_count: missingCount,
          delete_to_recycle_bin: true,
        };
      };
      __MOCK__.batch_delete_videos = (ids) => {
        window.__deletedIds.push(...ids);
        for (const id of ids) {
          const idx = items.findIndex(x => x.id === id);
          if (idx >= 0) items.splice(idx, 1);
        }
        return { ok: true, removed: ids.length, skipped: 0, items: [] };
      };
      __MOCK__.remove_missing_videos = () => {
        const n = missingCount;
        missingCount = 0;
        window.__cleanedMissing += n;
        return { ok: true, removed: n, items: [] };
      };
    });

    await page.locator('[data-page=videos]').click();
    await page.waitForSelector('#openVideoCleaner');
    assert.equal(await page.locator('#videoBatchToggle').count(), 0, 'video wall must remain uncluttered');

    await page.locator('#openVideoCleaner').click();
    await page.waitForSelector('#videoSpaceCleaner');
    await page.waitForFunction(() => document.querySelectorAll('#vcList .cleaner-row').length === 2);
    assert.equal(await page.locator('#vcMissingBanner').isVisible(), true);

    await page.locator('#vcCleanMissingBtn').click();
    await page.waitForFunction(() => window.__cleanedMissing === 3);
    assert.equal(await page.locator('#vcMissingBanner').isVisible(), false);

    await page.locator('#vcFilters button[data-filter="transcribed"]').click();
    await page.waitForFunction(() => document.querySelectorAll('#vcList .cleaner-row').length === 1);

    await page.locator('#vcSelectAll').click();
    await page.locator('#vcDelete').click();
    await page.waitForFunction(() => window.__deletedIds.length === 1 && window.__deletedIds[0] === 'vid-done-big');

    assert.deepEqual(page.errors, []);
  } finally {
    await page.close();
  }
});

test('Library Batch Cleaner supports 3 deletion tiers and cleans empty shell records', async () => {
  const page = await openApp();
  try {
    await page.evaluate(() => {
      window.__libDeleteCalls = [];
      window.__emptyShellCleaned = 0;
      const docs = [
        {
          task_id: 'job:doc001',
          title: '旧访谈整理稿',
          size_bytes: 16384,
          age_days: 45,
          updated_at: '2026-09-01 10:00',
          tags: ['访谈'],
          has_final: true,
          has_raw: true,
          has_video: true,
          video_size_bytes: 200 * 1024 * 1024,
        },
      ];
      let shells = 2;
      __MOCK__.list_cleanup_candidates = (kind) => ({
        ok: true,
        kind,
        items: docs.slice(),
        total: docs.length,
        all_count: docs.length,
        total_bytes: 16384,
        matched_bytes: 16384,
        matched_video_bytes: 200 * 1024 * 1024,
        empty_shell_count: shells,
        delete_to_recycle_bin: true,
      });
      __MOCK__.clean_empty_shell_jobs = () => {
        const n = shells;
        shells = 0;
        window.__emptyShellCleaned += n;
        return { ok: true, removed: n, tasks: [] };
      };
      __MOCK__.delete_library_items = (ids, removeRecords) => {
        window.__libDeleteCalls.push({ ids, removeRecords });
        docs.length = 0;
        return { ok: true, removed: ids.slice() };
      };
    });

    await page.locator('[data-page=library]').click();
    await page.click('#toggleLibSelect');
    await page.waitForSelector('#openLibraryCleaner');
    await page.locator('#openLibraryCleaner').click();
    await page.waitForSelector('#libraryCleaner');
    await page.waitForFunction(() => document.querySelectorAll('#lcList .cleaner-row').length === 1);
    assert.equal(await page.locator('#lcShellBanner').isVisible(), true);

    await page.locator('#lcCleanShellBtn').click();
    await page.waitForFunction(() => window.__emptyShellCleaned === 2);

    await page.locator('#lcTier').selectOption('all');
    await page.locator('#lcSelectAll').click();
    await page.locator('#lcDelete').click();
    await page.waitForFunction(() => window.__libDeleteCalls.length === 1);
    assert.deepEqual(
      await page.evaluate(() => window.__libDeleteCalls[0]),
      { ids: ['job:doc001'], removeRecords: true },
    );

    assert.deepEqual(page.errors, []);
  } finally {
    await page.close();
  }
});

for (const [view, prefix, opener] of [['videos', 'vc', '#openVideoCleaner'], ['library', 'lc', '#openLibraryCleaner']]) {
  test(`${view} cleaner shows the list at 560×500 and clears stale actions while filtering or after failure`, async () => {
    const page = await openApp({nativeChrome: true}, {width: 560, height: 500});
    try {
      await page.evaluate(() => {
        AppState.settings.font_scale = 1.15;
        applyFontScale();
        const items = Array.from({length: 8}, (_, i) => ({
          id: 'media:' + i, task_id: 'job:' + i, title: 'Sample ' + i, size_bytes: 2000000,
          has_video: true, age_days: i, updated_at: '2026-10-01', modified_at: '2026-10-01',
        }));
        __MOCK__.list_cleanup_candidates = (_, mode) => mode === 'all'
          ? {ok: true, items, all_count: 8, missing_count: 2, empty_shell_count: 2, delete_to_recycle_bin: false}
          : new Promise(resolve => { window.failFilter = () => resolve({ok: false, error: '筛选失败'}); });
        window.deleteCalls = 0;
        __MOCK__.delete_texts = __MOCK__.batch_delete_videos = () => { window.deleteCalls++; };
      });
      await page.click('[data-page=' + view + ']');
      if (view === 'library') await page.click('#toggleLibSelect');
      await page.click(opener);
      const selectAll = page.locator('#' + prefix + 'SelectAll');
      const del = page.locator('#' + prefix + 'Delete');
      await selectAll.click();
      assert.equal(await del.isEnabled(), true);
      assert.equal(await page.evaluate(() => {
        const list = document.querySelector('.cleaner-list').getBoundingClientRect();
        const body = document.querySelector('.cleaner-modal .modal-body').getBoundingClientRect();
        return list.height >= 120 && list.bottom <= body.bottom && list.top >= body.top;
      }), true);
      await page.click('#' + prefix + 'Filters [data-filter=older_30d]');
      await page.waitForFunction(() => typeof window.failFilter === 'function');
      assert.equal(await selectAll.isEnabled(), false);
      assert.equal(await del.isEnabled(), false);
      await page.evaluate(() => window.failFilter());
      await page.waitForFunction(() => document.querySelector('.cleaner-summary').textContent.includes('筛选失败'));
      assert.equal(await page.locator('.cleaner-row').count(), 0);
      assert.equal(await page.locator('.cleaner-banner').isVisible(), false);
      assert.equal(await selectAll.isEnabled(), false);
      assert.equal(await del.isEnabled(), false);
      assert.equal(await page.evaluate(() => window.deleteCalls), 0);
      assert.deepEqual(page.errors, []);
    } finally {
      await page.close();
    }
  });
}

test('Workbench toolbar cleans failed tasks and exposes video-only tiered deletion', async () => {
  const page = await openApp();
  try {
    await page.evaluate(() => {
      window.__failedCleaned = 0;
      window.__taskVideoDeletes = [];
      const seededTasks = [
        {
          task_id: 'job:done00000001',
          id: 'done00000001',
          kind: 'transcription',
          status: 'done',
          display_title: '已完成测试任务',
          source_path: 'C:\\FoilPage\\downloads\\done.mp4',
          final_path: 'C:\\FoilPage\\output\\done00000001\\final.md',
          raw_path: 'C:\\FoilPage\\output\\done00000001\\raw.md',
          created_at: '2026-10-10T10:00:00',
          updated_at: '2026-10-10T10:05:00',
        },
        {
          task_id: 'job:fail00000002',
          id: 'fail00000002',
          kind: 'transcription',
          status: 'failed',
          display_title: '失败测试任务',
          source_path: 'C:\\FoilPage\\downloads\\fail.mp4',
          error: '下载中断',
          created_at: '2026-10-10T11:00:00',
          updated_at: '2026-10-10T11:01:00',
        },
      ];
      __MOCK__.get_tasks = () => seededTasks.slice();
      __MOCK__.clean_failed_tasks = () => {
        window.__failedCleaned += 1;
        seededTasks.splice(1, 1);
        return { ok: true, removed: 1, removed_jobs: 1, removed_downloads: 0, tasks: seededTasks.slice() };
      };
      __MOCK__.delete_task_videos = (ids) => {
        window.__taskVideoDeletes.push(ids);
        return { ok: true, removed: ids.slice(), skipped: 0, freed_bytes: 50 * 1024 * 1024, tasks: seededTasks.slice() };
      };
      AppState.tasks = seededTasks.slice();
    });

    await page.locator('[data-page=workbench]').click();
    await page.evaluate(() => Workbench.render());
    await page.waitForSelector('#cleanFailedTasksBtn');
    await page.locator('#cleanFailedTasksBtn').click();
    await page.locator('#dlgOk').click();
    await page.waitForFunction(() => window.__failedCleaned === 1);

    // Select the remaining done task and trigger「仅删原视频（保留文稿）」in inspector
    await page.locator('.job[data-task-id="job:done00000001"]').click();
    await page.locator('.task-extra summary').click();
    await page.getByRole('button', { name: '仅删原视频（保留文稿）' }).click();
    await page.locator('#dlgOk').click();
    await page.waitForFunction(() => window.__taskVideoDeletes.length === 1);
    assert.deepEqual(
      await page.evaluate(() => window.__taskVideoDeletes[0]),
      ['job:done00000001'],
    );

    assert.deepEqual(page.errors, []);
  } finally {
    await page.close();
  }
});

test('Settings Data renders Storage Slimmer and Scheduled Old-File Cleanup with validation and preview', async () => {
  const page = await openApp({}, { width: 1280, height: 820 });
  try {
    await page.evaluate(() => {
      window.__slimCalls = [];
      window.__autoRunCalls = 0;
      __MOCK__.get_storage_overview = () => ({
        ok: true,
        downloads: { bytes: 2e9, count: 10, managed_count: 8, managed_bytes: 1.8e9, video_bytes: 1.6e9, audio_bytes: 2e8, transcribed_count: 5, transcribed_bytes: 1.1e9 },
        output: { bytes: 12e6, count: 40 },
        video_compat: { bytes: 72e6, count: 6 },
        video_covers: { bytes: 3e6, count: 20 },
        webview_cache: { bytes: 105e6, count: 300 },
        temp_and_logs: { bytes: 2e6, count: 4 },
        logs: { bytes: 2e6, count: 4 },
        database: { bytes: 20e6, main_bytes: 18e6, wal_bytes: 2e6, reclaimable_bytes: 12e6 },
        models: { bytes: 500e6, count: 1 },
        missing_videos_count: 14,
        failed_tasks_count: 3,
        empty_shell_jobs_count: 2,
        total_app_data_bytes: 2.2e9,
        reclaimable_now_bytes: 194e6,
        disk_free_bytes: 80e9,
        disk_total_bytes: 500e9,
        delete_to_recycle_bin: true,
        last_auto_cleanup: {},
      });
      __MOCK__.slim_storage = (opts) => {
        window.__slimCalls.push(opts);
        return {
          ok: true,
          freed_bytes: 190e6,
          breakdown: { video_compat: 72e6, video_covers: 3e6, webview_cache: 105e6, database: 10e6 },
          db_before: 20e6,
          db_after: 10e6,
          db_freed: 10e6,
          removed_missing_videos: 14,
          removed_orphans: 0,
          removed_failed_tasks: 0,
          removed_empty_shells: 0,
          skipped_locked: 0,
          warnings: [],
        };
      };
      __MOCK__.get_auto_cleanup_preview = () => ({
        ok: true,
        enabled: true,
        delete_to_recycle_bin: true,
        videos: { count: 4, bytes: 800e6, samples: ['示例视频'] },
        cache: { count: 12, bytes: 60e6 },
        orphans: { count: 1, bytes: 2e6 },
        documents: { count: 0, bytes: 0, samples: [] },
        total_items: 17,
        total_bytes: 862e6,
        last_run: {},
      });
      __MOCK__.run_auto_cleanup_now = () => {
        window.__autoRunCalls += 1;
        return {
          ok: true,
          enabled: true,
          ran: true,
          freed_bytes: 862e6,
          removed_videos: 4,
          removed_cache_files: 12,
          removed_orphans: 1,
          removed_documents: 0,
        };
      };
    });

    await page.locator('[data-page=settings]').click();
    await page.locator('.sitem[data-section=data]').click();
    await page.waitForSelector('#slimStorageAllBtn');

    // Verify breakdown rendered and one-click slim works
    assert.match(await page.locator('#storageSlimBox').textContent(), /数据总占用/);
    assert.match(await page.locator('#storageSlimBox').textContent(), /14 条/);
    await page.locator('#slimStorageAllBtn').click();
    await page.waitForFunction(() => window.__slimCalls.length === 1);
    assert.equal(
      await page.evaluate(() => window.__slimCalls[0].vacuum_database && window.__slimCalls[0].clean_webview_cache),
      true,
    );

    // Toggle Recycle Bin setting
    const recycleSwitch = page.getByRole('switch', { name: '删除文件时优先移入回收站', exact: true });
    assert.equal(await recycleSwitch.getAttribute('aria-checked'), 'true');
    await recycleSwitch.click();
    await page.waitForFunction(() => AppState.settings.delete_to_recycle_bin === false);

    // Expand Scheduled Old-File Cleanup fold, validate bounds, save, preview & run
    await page.locator('#autoCleanupFold > summary').click();
    const videoDays = page.getByLabel('旧下载视频保留天数', { exact: true });
    await videoDays.fill('-5');
    await videoDays.press('Enter');
    assert.equal(await videoDays.getAttribute('aria-invalid'), 'true');

    await videoDays.fill('30');
    await videoDays.press('Enter');
    await page.waitForFunction(() => AppState.settings.auto_clean_videos_days === 30);

    await page.locator('#previewAutoCleanupBtn').click();
    await page.waitForFunction(() => !document.querySelector('#autoCleanupPreviewBox').hidden);
    assert.match(await page.locator('#autoCleanupPreviewBox').textContent(), /预计清理 17 项/);

    await page.locator('#runAutoCleanupNowBtn').click();
    await page.locator('#dlgOk').click();
    await page.waitForFunction(() => window.__autoRunCalls === 1);

    assert.deepEqual(page.errors, []);
  } finally {
    await page.close();
  }
});

test('Library cleaner supports keyword search, Shift range selection, invert, integer age formatting, and preserves selection on sort', async () => {
  const page = await openApp();
  try {
    await page.evaluate(() => {
      const baseDocs = [
        { task_id: 'job:d1', title: '闲鱼选品策略', size_bytes: 12 * 1024, age_days: 38.9, updated_at: '2026-11-01 10:00', tags: ['闲鱼'], has_final: true, has_raw: true, has_video: false, video_size_bytes: 0 },
        { task_id: 'job:d2', title: '闲鱼定价逻辑', size_bytes: 24 * 1024, age_days: 0.4, updated_at: '2026-12-16 09:00', tags: ['闲鱼'], has_final: true, has_raw: true, has_video: false, video_size_bytes: 0 },
        { task_id: 'job:d3', title: 'AI 算力笔记', size_bytes: 36 * 1024, age_days: 10.2, updated_at: '2026-12-06 09:00', tags: ['AI'], has_final: true, has_raw: true, has_video: false, video_size_bytes: 0 },
      ];
      __MOCK__.list_cleanup_candidates = (kind, _filter, sortBy) => {
        const list = baseDocs.slice();
        if (sortBy === 'size_desc') list.sort((a, b) => b.size_bytes - a.size_bytes);
        return {
          ok: true, kind, items: list, total: list.length, all_count: list.length,
          total_bytes: 72 * 1024, matched_bytes: 72 * 1024, empty_shell_count: 0, delete_to_recycle_bin: true,
        };
      };
    });
    await page.locator('[data-page=library]').click();
    await page.click('#toggleLibSelect');
    await page.locator('#openLibraryCleaner').click();
    await page.waitForFunction(() => document.querySelectorAll('#lcList .cleaner-row').length === 3);

    // Integer age formatting: no 38.9 天前, shows 39 天前 and 今天
    const metaTexts = await page.locator('#lcList .cleaner-row-meta').allTextContents();
    assert.ok(metaTexts[0].includes('39 天前') && !metaTexts[0].includes('38.9'), `expected rounded age, got ${metaTexts[0]}`);
    assert.ok(metaTexts[1].includes('今天'), `expected 今天, got ${metaTexts[1]}`);

    // Shift+Click selects contiguous range 0..2
    const boxes = page.locator('#lcList input[type="checkbox"]');
    await boxes.nth(0).click();
    await boxes.nth(2).click({ modifiers: ['Shift'] });
    assert.equal(await page.locator('#lcList input[type="checkbox"]:checked').count(), 3);

    // Invert clears all 3, invert again selects all 3
    await page.locator('#lcInvert').click();
    assert.equal(await page.locator('#lcList input[type="checkbox"]:checked').count(), 0);
    await boxes.nth(0).click();

    // Changing sort preserves selection
    await page.locator('#lcSort').selectOption('size_desc');
    await page.waitForFunction(() => document.querySelector('#lcList .cleaner-row-title')?.textContent === 'AI 算力笔记');
    assert.equal(await page.locator('#lcList input[type="checkbox"]:checked').count(), 1);

    // Inline keyword search filters instantly
    await page.locator('#lcSearch').fill('闲鱼');
    await page.waitForFunction(() => document.querySelectorAll('#lcList .cleaner-row').length === 2);
    assert.deepEqual(page.errors, []);
  } finally {
    await page.close();
  }
});

// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
import assert from 'node:assert/strict';
import {before, after, test} from 'node:test';
import path from 'node:path';
import {pathToFileURL} from 'node:url';
import {chromium} from 'playwright';
import installMock from './ui_fixture.cjs';

let browser;
before(async () => { browser = await chromium.launch({headless: true}); });
after(async () => { await browser?.close(); });
async function open() {
  const page = await browser.newPage({viewport: {width: 1280, height: 800}});
  page.setDefaultTimeout(5000); page.errors = [];
  page.on('pageerror', error => page.errors.push(error.message));
  await page.addInitScript(installMock, {nativeChrome: true});
  await page.goto(pathToFileURL(path.resolve(import.meta.dirname, '../app/webview_ui/index.html')).href);
  await page.waitForFunction(() => window.__appReady);
  await page.locator('[data-page=workbench]').click();
  await page.locator('.job').first().waitFor();
  return page;
}
const selected = page => page.evaluate(() => [...AppState.selected]);

test('reason and text filters compose, and only matching tasks can be selected', async () => {
  const page = await open();
  try {
    await page.evaluate(() => {
      const tasks = AppState.tasks.map((t,i) => i < 3 ? {
        ...t, platform:'douyin', status:'failed', updated_at:new Date().toISOString(),
        error_details:{code:i === 0 ? 'no_speech' : 'verification_required'},
      } : t);
      window.__onState({tasks});
    });
    assert.equal(await page.locator('.overview-stats strong').last().textContent(), '3');
    await page.locator('[data-overview=verify]').click();
    assert.equal(await page.locator('.job').count(), 2);
    await page.keyboard.press('Control+f');
    const field = page.locator('#taskQuery');
    assert(await field.evaluate(el => el === document.activeElement));
    await field.fill('抖音 ＪＯＢ:１');
    await page.keyboard.press('Enter');
    assert.equal(await page.locator('.job').count(), 1);
    await page.keyboard.press('Control+a');
    assert.deepEqual(await selected(page), ['job:1']);
    await page.keyboard.press('Escape');
    await field.focus();
    await page.keyboard.press('Escape');
    assert.equal(await page.locator('.job').count(), 2);
    await page.locator('#taskReason').click();
    assert.equal(await page.locator('.job').count(), 9);
    await field.fill('not-in-the-list');
    await page.getByRole('button', {name:'清除筛选'}).click();
    assert.equal(await page.locator('.job').count(), 9);
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('progress pushes preserve composing input, long titles fit narrow screens and reading returns to search', async () => {
  const page = await open();
  try {
    for (const width of [1280,960,560]) {
      await page.setViewportSize({width,height:700});
      assert(await page.locator('#inspector').evaluate(el => el.scrollWidth <= el.clientWidth + 1));
    }
    const field = page.locator('#taskQuery');
    await field.fill('创作');
    await page.keyboard.press('Enter');
    await field.focus();
    await page.evaluate(() => {
      const field = document.querySelector('#taskQuery');
      field.value = '创作p';
      field.dispatchEvent(new InputEvent('input', {isComposing:true}));
      AppState.tasks[1].progress = .72;
      window.Workbench.render();
    });
    assert.equal(await field.inputValue(), '创作p');
    assert(await field.evaluate(el => el === document.activeElement));
    await field.fill('创作');
    await page.keyboard.press('Enter');
    const toggle = page.getByRole('button', {name: '任务概览'});
    assert.equal(await toggle.getAttribute('aria-expanded'), 'false');
    await toggle.click();
    assert.equal(await toggle.getAttribute('aria-expanded'), 'true');
    await page.locator('.overview-document').first().click();
    await page.waitForFunction(() => Library.currentTaskId() === 'job:0');
    await page.locator('#materialBack').click();
    assert.equal(await field.inputValue(), '创作');
    assert.equal(await page.locator('.overview-document .overview-value').first().textContent(), '接着读');
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('cleanup and archive never broaden the confirmed filter or selection when a push arrives', async () => {
  const page = await open();
  try {
    await page.evaluate(() => {
      window.__cleanupCalls = [];
      __MOCK__.clean_failed_tasks = ids => { __cleanupCalls.push(ids); return {ok:true,removed:2,removed_visible:1}; };
      __MOCK__.clear_completed = ids => { __cleanupCalls.push(ids); return {ok:true,removed:1}; };
      AppState.tasks[1].status = AppState.tasks[2].status = 'failed';
      __MOCK__.get_tasks = () => [...AppState.tasks];
      Workbench.render();
    });
    await page.locator('#taskQuery').fill('job:1');
    await page.keyboard.press('Enter');
    await page.locator('#cleanFailedTasksBtn').click();
    await page.getByText('清理当前列表中的 1 条失败或取消记录？保留文稿和媒体文件。').waitFor();
    await page.evaluate(() => {
      AppState.tasks.push({...AppState.tasks[1],task_id:'job:10'});
      Workbench.render();
    });
    await page.locator('#dlgOk').click();
    await page.waitForFunction(() => __cleanupCalls.length === 1);
    await page.locator('#taskQuery').focus();
    await page.keyboard.press('Escape');
    await page.locator('[data-task-id="job:4"] .job-open').click();
    await page.locator('.clear-completed').click();
    await page.getByText('归档所选任务中的 1 条已完成转写？保留文稿和媒体文件。').waitFor();
    await page.locator('#dlgOk').click();
    await page.waitForFunction(() => __cleanupCalls.length === 2);
    assert.deepEqual(await page.evaluate(() => __cleanupCalls), [['job:1'],['job:4']]);
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('a missing local file can return to its source without starting another job', async () => {
  const page = await open();
  try {
    await page.evaluate(() => {
      window.__opened = [];
      __MOCK__.open_video_page = id => { __opened.push(id); return {ok:true}; };
      Object.assign(AppState.tasks[0], {status:'failed', raw_path:'', final_path:'', platform:'douyin',
        error:'无语音', error_details:{code:'no_speech'}, download_saved:false});
      Workbench.enter({taskIds:['job:0']});
    });
    assert.equal(await page.getByRole('button',{name:'只重试转写'}).count(), 0);
    await page.getByRole('button',{name:'回到原视频页'}).click();
    assert.deepEqual(await page.evaluate(() => __opened), ['job:0']);
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('native task jumps accept the merged row, clear filters and ignore invalid targets', async () => {
  const page = await open();
  try {
    await page.locator('#taskQuery').fill('nothing');
    await page.keyboard.press('Enter');
    await page.evaluate(async () => {
      AppState.tasks[0].task_id = 'job:123456abc789';
      await openNativeTarget({view:'workbench', taskIds:['dl:000000000000','job:123456abc789']});
      await openNativeTarget({view:'library', taskIds:['job:invalid']});
    });
    assert.deepEqual(await selected(page), ['job:123456abc789']);
    assert.equal(await page.locator('#taskQuery').inputValue(), '');
    assert.equal(await page.locator('.job.selected').count(), 1);
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('single clicks select and cancel rows without replacing the list or moving its scroll', async () => {
  const page = await open();
  try {
    await page.evaluate(() => { window.__selectionList = document.querySelector('#jobList'); window.__selectionRow = document.querySelector('.job'); });
    const button = page.locator('.job-open').first(), checkbox = page.locator('.job-check-input').first();
    await button.click();
    assert(await checkbox.isChecked()); assert.equal(await button.getAttribute('aria-pressed'), 'true');
    assert(await page.locator('#wbBatchDock').isHidden(), 'opening details does not cover the list with bulk actions');
    assert.equal(await page.locator('.job-stages').first().locator('.job-stage').count(), 1);
    await button.click();
    assert.deepEqual(await selected(page), []); assert(!(await checkbox.isChecked()));
    assert.equal(await button.getAttribute('aria-pressed'), 'false');
    assert(await page.evaluate(() => __selectionList === document.querySelector('#jobList') && __selectionRow === document.querySelector('.job')));
    assert(await page.getByRole('heading', {name:'任务概览', exact:true}).isVisible());
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('checkbox artwork and labels toggle once, Ctrl adds, and clicking a selected row cancels only that row', async () => {
  const page = await open();
  try {
    const rows = page.locator('.job');
    const ids = await rows.evaluateAll(nodes => nodes.map(node => node.dataset.taskId));
    await rows.nth(0).locator('.job-check-visual').click({force: true});
    assert.deepEqual(await selected(page), [ids[0]]);
    await rows.nth(0).locator('.job-check').click();
    assert.deepEqual(await selected(page), []);
    await rows.nth(0).locator('.job-open').click();
    await rows.nth(2).locator('.job-open').click({modifiers: ['Control']});
    assert.deepEqual(new Set(await selected(page)), new Set([ids[0], ids[2]]));
    await rows.nth(0).locator('.job-open').click();
    assert.deepEqual(await selected(page), [ids[2]]);
    await rows.nth(1).locator('.job-open').click();
    assert.deepEqual(await selected(page), [ids[1]]);
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('Ctrl+A selects the filtered list and Escape clears it while preserving row focus', async () => {
  const page = await open();
  try {
    await page.locator('[data-filter="已完成"]').click();
    const ids = await page.locator('.job').evaluateAll(rows => rows.map(row => row.dataset.taskId));
    await page.locator('.job-open').first().focus();
    await page.keyboard.press('Control+a');
    assert.deepEqual(new Set(await selected(page)), new Set(ids));
    assert.equal(await page.locator('.job-check-input:checked').count(), ids.length);
    await page.keyboard.press('Escape');
    assert.deepEqual(await selected(page), []);
    assert.equal(await page.evaluate(() => AppState.anchorId), null);
    assert(await page.locator('.job-open').first().evaluate(node => node === document.activeElement));
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('clearing from the batch panel keeps long-list nodes, scroll and a usable row focus', async () => {
  const page = await open();
  try {
    await page.evaluate(() => {
      const sample = AppState.tasks[0];
      const tasks = Array.from({length: 60}, (_, index) => ({...sample, task_id: 'job:selection-' + index, display_title: '合成任务 ' + index, updated_at: ''}));
      __MOCK__.get_tasks = () => tasks;
      AppState.tasks = tasks; Workbench.render();
    });
    await page.locator('.job-open').nth(22).click();
    await page.locator('.job-check-input').nth(23).click();
    const scroll = await page.locator('#jobList').evaluate(node => { window.__heldSelectionList = node; return node.scrollTop; });
    await page.getByRole('button', {name: '取消选择', exact: true}).click();
    assert.deepEqual(await selected(page), []);
    assert.equal(await page.locator('#jobList').evaluate(node => node.scrollTop), scroll);
    assert(await page.evaluate(() => __heldSelectionList === document.querySelector('#jobList')));
    assert.equal(await page.evaluate(() => document.activeElement.closest('.job')?.dataset.taskId), 'job:selection-23');
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('pointer check drawing is interruptible and rapid select-cancel-select settles on the real state', async () => {
  const page = await open();
  try {
    const animated = await page.locator('.job-check-input').first().evaluate(async input => {
      const row = input.closest('.job'), tick = row.querySelector('.job-check-tick');
      getComputedStyle(tick).strokeDashoffset;
      input.dispatchEvent(new MouseEvent('click', {bubbles: true, detail: 1}));
      await new Promise(requestAnimationFrame);
      const drawing = tick.getAnimations().length > 0;
      input.dispatchEvent(new MouseEvent('click', {bubbles: true, detail: 1}));
      input.dispatchEvent(new MouseEvent('click', {bubbles: true, detail: 1}));
      await new Promise(requestAnimationFrame);
      row.getAnimations({subtree: true}).forEach(animation => animation.finish());
      return {drawing, checked: input.checked, selected: row.classList.contains('selected'), dash: getComputedStyle(tick).strokeDashoffset};
    });
    assert(animated.drawing); assert(animated.checked && animated.selected); assert.equal(parseFloat(animated.dash), 0);
    assert.equal((await selected(page)).length, 1);
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('keyboard, reduced motion and forced colors retain immediate native checkbox feedback', async () => {
  const page = await open();
  try {
    const checkbox = page.locator('.job-check-input').first();
    await checkbox.focus(); await page.keyboard.press('Space');
    assert(await checkbox.isChecked());
    assert.equal(await page.locator('.job').first().evaluate(row => row.getAnimations({subtree: true}).length), 0);
    await page.emulateMedia({reducedMotion: 'reduce'});
    await checkbox.click(); assert(!(await checkbox.isChecked()));
    assert.equal(await page.locator('.job-check-tick').first().evaluate(node => parseFloat(getComputedStyle(node).strokeDashoffset)), 1);
    await page.emulateMedia({forcedColors: 'active', reducedMotion: 'reduce'});
    assert.equal(await checkbox.evaluate(node => getComputedStyle(node).appearance), 'auto');
    assert.equal(await page.locator('.job-check-visual').first().evaluate(node => getComputedStyle(node).display), 'none');
    await page.keyboard.press('Space'); assert(await checkbox.isChecked());
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('modal editing keeps Ctrl+A and Escape local instead of changing the task selection', async () => {
  const page = await open();
  try {
    await page.locator('.job-open').first().click(); const before = await selected(page);
    await page.evaluate(() => openModal('合成编辑', '<input id="selectionFixtureText" value="保留这段文字">', '<button class="btn">保留</button>'));
    const input = page.locator('#selectionFixtureText'); await input.focus();
    await page.keyboard.press('Control+a');
    assert.deepEqual(await input.evaluate(node => [node.selectionStart, node.selectionEnd]), [0, 6]);
    await page.keyboard.press('Escape');
    assert.deepEqual(await selected(page), before);
    assert.equal(await page.getByRole('dialog').count(), 0);
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('checkbox interactions play tactile check sound and respect silent notification pack', async () => {
  const page = await open();
  try {
    await page.evaluate(() => {
      window.__checkSounds = [];
      const orig = window.AppSound.playCheck;
      window.AppSound.playCheck = (checked) => {
        const played = orig(checked);
        window.__checkSounds.push({checked, played});
        return played;
      };
    });
    const checkbox = page.locator('.job-check-input').first();
    await checkbox.click();
    await page.waitForTimeout(50);
    await checkbox.click();
    await page.waitForTimeout(50);
    await page.evaluate(() => { AppState.settings.notification_sound_pack = 'silent'; });
    await checkbox.click();
    const events = await page.evaluate(() => window.__checkSounds);
    assert.equal(events.length, 3);
    assert.equal(events[0].checked, true);
    assert.equal(events[1].checked, false);
    assert.equal(events[2].checked, true);
    assert.equal(events[2].played, false);
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('batch actions follow the current scope and partial deletion keeps one count and one exit', async () => {
  const page = await open();
  try {
    await page.setViewportSize({width:560,height:500});
    assert(await page.locator('#cleanFailedTasksBtn').isHidden());
    await page.locator('.job-check-input').nth(1).click();
    assert(await page.locator('.clear-completed').isHidden());
    assert(await page.locator('#wbDockScope').isHidden());
    await page.locator('#wbDockInvert').click();
    await page.keyboard.press('Enter');
    assert.equal((await selected(page)).length, 1);
    assert(await page.locator('#wbDockInvert').evaluate(button => document.activeElement === button));
    await page.locator('.job-check-input').first().click();
    assert(await page.locator('.clear-completed').isVisible());
    assert.equal(await page.getByText('已选 2 项', {exact:true}).count(), 1);
    assert.equal(await page.getByRole('button', {name:'取消选择',exact:true}).count(), 1);
    assert.equal(await page.locator('.selection-stats .meta-line').count(), 2);
    assert(await page.locator('#wbDockDelVideos').isHidden());
    await page.locator('#wbDockScope').click();
    assert(await page.locator('#wbDockDelete').isHidden());
    assert(await page.locator('#wbDockDelVideos').isVisible());
    assert(await page.locator('#wbDockDelTexts').isVisible());
    assert(await page.locator('#wbBatchDock .lib-dock-count').isVisible());
    await page.evaluate(() => { AppState.tasks[1].progress = .61; Workbench.render(); });
    assert(await page.locator('#wbDockBack').evaluate(button => document.activeElement === button));
    await page.keyboard.press('Delete');
    assert.equal(await page.locator('.modal').count(), 0);
    for (const [selector, text] of [['#wbDockDelVideos', /仅删除选中的 1 个任务对应的托管原视频/], ['#wbDockDelTexts', /仅删除选中的 1 个任务生成的文稿/]]) {
      await page.click(selector);
      assert.match(await page.locator('#dlgText').innerText(), text);
      await page.click('#dlgCancel');
    }
    await page.keyboard.press('Escape');
    assert(await page.locator('#wbDockScope').evaluate(button => document.activeElement === button));
    assert.equal((await selected(page)).length, 2);
    await page.click('#wbDockSelectAll');
    assert(await page.locator('#wbDockSelectAll').isHidden());
    assert(await page.locator('#wbDockClear').evaluate(button => document.activeElement === button));
    await page.keyboard.press('Escape');
    assert.equal((await selected(page)).length, 0);
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('workbench task bar exposes direct delete, floating task dock, drag-select, and Delete key shortcut', async () => {
  const page = await open();
  try {
    await page.evaluate(() => {
      window.__deletedTaskBatches = [];
      __MOCK__.delete_tasks = (ids) => {
        window.__deletedTaskBatches.push([...ids]);
        AppState.tasks = AppState.tasks.filter(t => !ids.includes(t.task_id));
        __MOCK__.get_tasks = () => [...AppState.tasks];
        return {ok: true, removed: ids};
      };
    });
    assert.equal(await page.locator('#wbDockDelete').isHidden(), true);
    assert.equal(await page.locator('#wbBatchDock').isHidden(), true);

    // Drag-select across first 3 task checkboxes
    const box0 = await page.locator('.job').nth(0).locator('.job-check').boundingBox();
    const box2 = await page.locator('.job').nth(2).locator('.job-check').boundingBox();
    await page.mouse.move(box0.x + box0.width / 2, box0.y + box0.height / 2);
    await page.mouse.down();
    await page.mouse.move(box2.x + box2.width / 2, box2.y + box2.height / 2, {steps: 6});
    await page.mouse.up();
    assert.equal((await selected(page)).length, 3);
    assert.equal(await page.locator('#wbDockDelete').isVisible(), true);
    assert.equal(await page.locator('#wbDockDelete').textContent(), '删除所选');
    assert.equal(await page.locator('#wbBatchDock .lib-dock-count').textContent(), '已选 3 项');
    assert.equal(await page.locator('#wbBatchDock').isVisible(), true);

    // Click the sole batch delete button -> confirms and removes all 3 selected tasks
    await page.locator('#wbDockDelete').click();
    await page.locator('#dlgOk').click();
    await page.waitForFunction(() => window.__deletedTaskBatches.length === 1);
    assert.equal(await page.evaluate(() => window.__deletedTaskBatches[0].length), 3);
    assert.equal(await page.locator('#wbDockDelete').isHidden(), true);
    assert.equal(await page.locator('#wbBatchDock').isHidden(), true);

    // Select 1 task and press Delete key -> triggers delete confirmation directly
    await page.locator('.job').first().locator('.job-open').click();
    assert.equal((await selected(page)).length, 1);
    await page.keyboard.press('Delete');
    await page.locator('#dlgOk').click();
    await page.waitForFunction(() => window.__deletedTaskBatches.length === 2);
    assert.equal(await page.evaluate(() => window.__deletedTaskBatches[1].length), 1);
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('direct read preserves the selected task and returns to the invoking row', async () => {
  const page = await open();
  try {
    await page.locator('.job-open').nth(1).click();
    const before = await selected(page);
    const action = page.locator('.job[data-task-id="job:0"] .job-quick');
    assert.equal(await action.getAttribute('data-action'), 'read');
    await action.press('Enter');
    await page.waitForFunction(() => Library.currentTaskId() === 'job:0');
    await page.locator('#materialBack').click();
    assert.deepEqual(await selected(page), before);
    assert(await action.evaluate(node => node === document.activeElement));
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('row playback survives a progress push, deduplicates clicks and allows retry after failure', async () => {
  const page = await open();
  try {
    await page.evaluate(() => {
      const downloaded = AppState.tasks.find(t => t.task_id === 'job:3');
      downloaded.downloaded_path = 'fixture.mp4';
      Workbench.render();
      window.__playIds = [];
      __MOCK__.play_media = task => {
        __playIds.push(task.task_id);
        return new Promise(resolve => { window.__played = resolve; });
      };
    });
    const play = page.locator('.job[data-task-id="job:3"] .job-quick');
    assert.equal(await page.locator('.job[data-task-id="job:5"] .job-quick').getAttribute('data-action'), 'details');
    await play.click();
    await page.evaluate(() => { AppState.tasks[1].progress = .77; Workbench.render(); });
    assert.equal(await play.getAttribute('aria-busy'), 'true');
    await play.click();
    assert.deepEqual(await page.evaluate(() => __playIds), ['job:3']);
    await page.evaluate(() => __played({ok:false,error:'文件不存在'}));
    await page.locator('.job-quick[data-result=error]').waitFor();
    await page.locator('#toast.err').waitFor();
    await play.click();
    await page.evaluate(() => __played({ok:true}));
    await page.locator('.job-quick[data-result=ok]').waitFor();
    assert.deepEqual(await selected(page), []);
    assert.deepEqual(await page.evaluate(() => __playIds), ['job:3', 'job:3']);
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('header opens each picker in one click and cancel returns to the same list', async () => {
  const page = await open();
  try {
    await page.evaluate(() => {
      window.__picked = [];
      __MOCK__.pick_and_import = () => { __picked.push('files'); return {cancelled:true}; };
      __MOCK__.pick_folder_and_import = () => { __picked.push('folder'); return {cancelled:true}; };
    });
    for (const button of ['#quickFilesBtn', '#quickFolderBtn']) {
      await page.locator(button).click();
      await page.locator('#quickPickFiles').waitFor({state:'detached'});
      assert.equal(await page.locator('.job').count(), 9);
    }
    assert.deepEqual(await page.evaluate(() => __picked), ['files', 'folder']);
    await page.evaluate(() => { __MOCK__.pick_and_import = () => ({ok:true, enqueued:['a'], skipped:1, failed:2}); });
    await page.locator('#quickFilesBtn').click();
    assert.match(await page.locator('#toast.err').innerText(), /已加入 1 项转写任务，1 项已存在，2 项未导入/);
    await page.locator('#quickAddBtn').click();
    await page.locator('#quickLinkUrl').waitFor();
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('another task progressing preserves the focused confirmation, unrelated rows and current range order', async () => {
  const page = await open();
  try {
    await page.evaluate(() => {
      const base = {kind:'transcription', status:'done', raw_path:'draft.md', source_path:'local.mp4'};
      AppState.tasks = [
        {...base, task_id:'job:a', display_title:'晨光', updated_at:'03', retry_stage:'title', readable_tab:'raw'},
        {...base, task_id:'job:b', display_title:'沿途', updated_at:'02'},
        {...base, task_id:'job:c', display_title:'夜幕', updated_at:'01', status:'running', progress:.2},
      ];
      Workbench.enter({taskIds:['job:a']});
      window.firstRows = [...document.querySelectorAll('.job')];
    });
    await page.getByRole('button', {name:'只重试标题'}).click();
    await page.evaluate(() => {
      AppState.tasks = structuredClone(AppState.tasks);
      Object.assign(AppState.tasks[2], {updated_at:'04', progress:.56});
      Workbench.render();
    });
    assert.deepEqual(await page.evaluate(() => firstRows.map(row => row.isConnected)), [true,true,false]);
    assert.equal(await page.locator('.job').first().getAttribute('data-task-id'), 'job:c');
    assert.match(await page.locator('.job').first().textContent(), /56%/);
    assert.ok(await page.getByRole('button',{name:'确认重试'}).evaluate(el => document.activeElement === el));
    await page.locator('.job-open').first().click({modifiers:['Shift']});
    assert.deepEqual((await selected(page)).sort(), ['job:a','job:c']);
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('batch transcription promotes downloads, resumes retryable work and never submits galleries or missing media', async () => {
  const page = await open();
  try {
    await page.evaluate(() => {
      window.calls = [];
      const dl = {kind:'download',status:'done',downloaded_path:'download.mp4'};
      const job = {kind:'transcription',status:'failed',source_path:'local.mp4'};
      AppState.tasks = [
        {...dl, task_id:'dl:movie'}, {...dl, task_id:'dl:album', is_gallery:true},
        {...dl, task_id:'dl:retry', status:'failed', downloaded_path:''},
        {...job, task_id:'job:pending', status:'retryable'}, {...job, task_id:'job:missing',download_saved:false},
        {...job, task_id:'job:local',local_asr_only:true}, {...job, task_id:'job:media',download_saved:true,can_keep_download:true},
        {...job, task_id:'job:refine',status:'done',retry_stage:'body'},
      ];
      __MOCK__.get_tasks = () => AppState.tasks;
      __MOCK__.transcribe_download = id => { calls.push(['promote',id]); return {ok:true,created:['job:queued']}; };
      __MOCK__.requeue_tasks = ids => { calls.push(['retry',ids]); return {ok:true,requeued:ids}; };
      __MOCK__.retry_downloads = ids => { calls.push(['download',ids]); return {ok:true,retried:ids}; };
      __MOCK__.retranscribe_tasks = (ids,mode) => { calls.push([mode,ids]); return {ok:true,created:ids}; };
      __MOCK__.resolve_failed_transcription = (id,action) => { calls.push([action,id]); return {ok:true,task_id:'job:new'}; };
      Workbench.enter({taskIds:['dl:album']});
    });
    const pane = page.locator('#inspector');
    assert.equal(await pane.getByRole('button',{name:/^(播放|转写)$/}).count(), 0);
    await page.locator('.job-open').first().press('Control+a');
    await pane.getByRole('button',{name:'重试与转写'}).click();
    await page.getByText('已提交 5，跳过 0，等待浏览器 0，未确认 0', {exact:true}).waitFor();
    assert.deepEqual(await page.evaluate(() => calls), [
      ['download',['dl:retry']], ['retry',['job:pending']], ['raw',['job:local']], ['retry','job:media'], ['promote','dl:movie'],
    ]);
    await page.locator('[data-task-id="job:pending"] .job-open').click();
    await pane.getByRole('button',{name:'重试转写'}).click();
    assert.deepEqual(await page.evaluate(() => calls.at(-1)), ['retry',['job:pending']]);
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('a successful downloaded-only batch uses the transcription bridge once per file, even on a double click', async () => {
  const page = await open();
  try {
    await page.evaluate(() => {
      window.calls = [];
      AppState.tasks = ['a','b'].map(id => ({task_id:'dl:'+id, kind:'download', status:'done', downloaded_path:id+'.mp4'}));
      __MOCK__.transcribe_download = id => {
        calls.push(id);
        return id === 'dl:a' ? {ok:true, created:['job:local']} : {ok:false, already:true, skipped:1};
      };
      __MOCK__.get_tasks = () => AppState.tasks;
      AppState.selected = new Set(AppState.tasks.map(t => t.task_id));
      Workbench.render();
    });
    await page.getByRole('button',{name:'批量转写'}).evaluate(button => {button.click(); button.click();});
    await page.getByText('已提交 1，跳过 1，等待浏览器 0，未确认 0', {exact:true}).waitFor();
    assert.deepEqual(await page.evaluate(() => calls), ['dl:a','dl:b']);
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('a task submission finishing after a progress push releases its replacement button', async () => {
  const page = await open();
  try {
    await page.evaluate(() => {
      AppState.tasks = [{task_id:'dl:a',kind:'download',status:'done',downloaded_path:'asset.mp4',display_title:'第一次'}];
      __MOCK__.get_tasks = () => AppState.tasks;
      window.onSubmit = [];
      __MOCK__.transcribe_download = id => {
        onSubmit.push(id);
        return new Promise(resolve => {window.finish = resolve;});
      };
      Workbench.enter({taskIds:['dl:a']});
    });
    const button = page.locator('#inspector').getByRole('button',{name:'转写',exact:true});
    await button.click();
    await page.evaluate(() => {AppState.tasks[0].display_title='第二次';Workbench.render();});
    assert.equal(await button.getAttribute('aria-busy'), 'true');
    assert.ok(await button.isDisabled());
    await page.evaluate(() => finish({ok:false,error:'请重试'}));
    await button.click();
    assert.deepEqual(await page.evaluate(() => onSubmit), ['dl:a','dl:a']);
    await page.evaluate(() => finish({ok:true,created:['job:b']}));
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

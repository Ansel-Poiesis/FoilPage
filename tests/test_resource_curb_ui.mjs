// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
// Settings -> Startup local service & resource curbing UI, i18n, and responsive checks.
import assert from 'node:assert/strict';
import {before, after, test} from 'node:test';
import {chromium} from 'playwright';
import fs from 'node:fs';
import path from 'node:path';
import {pathToFileURL} from 'node:url';
import installMock from './ui_fixture.cjs';

const root = path.resolve(import.meta.dirname, '..');
const shots = process.env.FOILPAGE_CURB_SCREENSHOTS || path.join(root, '.ui-audit', 'resource-curb');
let browser;
const history = [
  ['idle_curb_minutes', 'ui', 15, 120],
  ['idle_curb_mode', 'restore', 'deep', 'standard'],
  ['download_pending_timeout_minutes', 'agent', 60, 120],
  ['idle_curb_minutes', 'external', 0, 15],
  ['idle_curb_mode', 'migration', 'standard', 'deep'],
  ['idle_curb_minutes', 'local', 15, 0],
  ['idle_curb_minutes', 'baseline', null, 15],
].map(([field, source, before, after], i) => ({
  field, source, before, after, at: `2026-05-${17-i}T01:20:30.000000+00:00`,
}));

before(async () => {
  fs.mkdirSync(shots, {recursive: true});
  browser = await chromium.launch({headless: true});
});

after(async () => {
  await browser?.close();
});

async function openStartup(options = {}, size = {width: 1280, height: 800}) {
  const page = await browser.newPage({viewport: size, reducedMotion: 'reduce'});
  page.setDefaultTimeout(5000);
  page.errors = [];
  page.on('pageerror', err => page.errors.push(err.message));
  await page.addInitScript(installMock, options);
  await page.goto(pathToFileURL(path.join(root, 'app/webview_ui/index.html')).href, {waitUntil: 'domcontentloaded', timeout: 30000});
  await page.waitForSelector('.nav-row[aria-current=page]');
  await page.locator('[data-page=settings]').click();
  await page.locator('.sitem[data-section=startup]').click();
  await page.waitForSelector('#resourceCurbLabel');
  return page;
}

test('a missing startup entry offers an explicit repair only when startup is requested', async () => {
  const page = await openStartup();
  try {
    await page.evaluate(() => {
      window.__repairs = [];
      const snapshot = window.__MOCK__.get_resource_status();
      window.__MOCK__.get_resource_status = () => ({...snapshot, startup_registered:__repairs.length > 0});
      window.__MOCK__.set_launch_at_startup = value => { __repairs.push(value); return {launch_at_startup:value}; };
      AppState.settings.launch_at_startup = true;
    });
    await page.locator('.sitem[data-section=startup]').click();
    const repair = page.locator('#repairStartup');
    await repair.waitFor({state:'visible'});
    assert.deepEqual(await page.evaluate(() => __repairs), []);
    await repair.click();
    await repair.waitFor({state:'hidden'});
    assert.deepEqual(await page.evaluate(() => __repairs), [true]);
    assert.deepEqual(page.errors, []);
  } finally { await page.close(); }
});

test('settings startup resource curb controls save preferences, curb, arm window, and wake', async () => {
  const page = await openStartup({settings: {theme: 'dark', font_scale: 1.15}});
  try {
    const pane = page.locator('#settingsPane');
    assert.equal(await pane.getByRole('heading', {name: '本地服务与资源收束', exact: true}).isVisible(), true);
    assert.equal(await page.locator('#resourceCurbLabel').innerText(), '正常待命');
    assert.match(await page.locator('#resourceCurbSummary').innerText(), /空闲 15 分钟后自动收束/);
    assert.equal(await page.locator('#resourceWakeBtn').isHidden(), true);
    assert.equal(await page.locator('#resourceWindowCancelBtn').isHidden(), true);

    // Save idle timeout & curb scope.
    const idleSelect = page.locator('#idleCurbMinutesSelect');
    await idleSelect.selectOption('30');
    await page.waitForFunction(() => AppState.settings.idle_curb_minutes === 30);
    await page.waitForFunction(() => /空闲 30 分钟后自动收束/.test(document.querySelector('#resourceCurbSummary')?.textContent || ''));

    const modeSelect = page.locator('#idleCurbModeSelect');
    await modeSelect.selectOption('deep');
    await page.waitForFunction(() => AppState.settings.idle_curb_mode === 'deep');

    // Arm a 30-minute active window.
    await page.locator('#resourceWindow30Btn').click();
    await page.waitForFunction(() => document.querySelector('#resourceCurbLabel')?.textContent === '限时运行中');
    assert.equal(await page.locator('#resourceWindow30Btn').getAttribute('aria-pressed'), 'true');
    assert.equal(await page.locator('.toast-item:visible').count(), 0, 'the live status is sufficient and the cancel action stays clear');
    assert.equal(await page.locator('#resourceWindowCancelBtn').isVisible(), true);

    // Capture desktop dark screenshot in timed-window state.
    await page.locator('#resourceCurbLabel').scrollIntoViewIfNeeded();
    await page.screenshot({path: path.join(shots, 'startup-resource-curb-dark-1280.png')});

    // Cancel timed window.
    await page.locator('#resourceWindowCancelBtn').click();
    await page.waitForFunction(() => document.querySelector('#resourceCurbLabel')?.textContent === '正常待命');
    assert.equal(await page.locator('#resourceWindowCancelBtn').isHidden(), true);

    // Curb immediately (deep mode selected above).
    await page.locator('#resourceCurbNowBtn').click();
    await page.waitForFunction(() => document.querySelector('#resourceCurbLabel')?.textContent === '已深度收束');
    assert.equal(await page.locator('#localApiStatus').innerText(), '已暂停');
    assert.equal(await page.locator('#resourceCurbNowBtn').isDisabled(), true);
    assert.equal(await page.locator('#resourceWakeBtn').isVisible(), true);

    // Wake local services.
    await page.locator('#resourceWakeBtn').click();
    await page.waitForFunction(() => document.querySelector('#resourceCurbLabel')?.textContent === '正常待命');
    assert.equal(await page.locator('#localApiStatus').innerText(), '在线');
    assert.equal(await page.locator('#resourceCurbNowBtn').isDisabled(), false);
    assert.equal(await page.locator('#resourceWakeBtn').isHidden(), true);

    // Switch to English and verify full localization of the new group.
    await page.evaluate(() => Settings.save({ui_language: 'en'}, false));
    await page.waitForFunction(() => document.documentElement.lang === 'en');
    const groupText = await pane.locator('.set-group').nth(1).innerText();
    assert.match(groupText, /Local services & resource curbing/);
    assert.match(groupText, /Active standby/);
    assert.match(groupText, /Auto-curb when idle/);
    assert.match(groupText, /Timed active window/);
    assert.equal(/[\u4e00-\u9fff]/.test(groupText), false, `Unexpected Chinese text in EN mode: ${groupText}`);

    assert.deepEqual(page.errors, []);
  } finally {
    await page.close();
  }
});

test('idle and browser timeout history stays visible during service recovery and respects language changes', async () => {
  const page = await openStartup({settings:{theme:'paper', idle_curb_minutes:120}, resourceState:{
    local_api_status:'recovering',
    settings_history:[...history, {...history[0], field:'private_field', after:'private text'}],
  }});
  try {
    const log = page.locator('#resourceSettingsHistory');
    await log.waitFor();
    assert.equal(await page.locator('#localApiStatus').innerText(), '正在恢复');
    assert.equal(await log.locator('li:visible').count(), 5);
    assert.match(await log.locator('li').first().innerText(), /闲置自动收束\s*15 分钟 → 120 分钟\s*设置页/);
    assert.equal(await page.locator('#idleCurbMinutesSelect').inputValue(), '120');
    assert.equal(await log.locator('time').first().getAttribute('datetime'), '2026-05-17T01:20:30.000Z');
    assert.match(await log.innerText(), /等待浏览器超时\s*60 分钟 → 120 分钟\s*Agent/);
    assert.match(await log.innerText(), /核对时发现/);
    await log.locator('summary').click();
    assert.equal(await log.locator('li:visible').count(), 7);
    assert.match(await log.locator('li').last().innerText(), /15 分钟\s*首次记录/);
    assert.doesNotMatch(await log.innerText(), /private|null/);
    await page.evaluate(() => {
      window.__onState({resources:{state:'active', worker_idle_suspended:true, local_api_running:true,
        label:'转写已休眠', summary:'新的转写任务会自动唤醒转写服务'}});
    });
    assert.equal(await page.locator('#localApiStatus').innerText(), '正在恢复');
    assert.equal(await log.locator('li:visible').count(), 7);
    await page.evaluate(() => Settings.save({ui_language:'en'}, false));
    await page.waitForFunction(() => document.documentElement.lang === 'en');
    assert.match(await log.innerText(), /15 min → 120 min/);
    assert.match(await log.innerText(), /Detected on check/);
    assert.equal(await page.locator('#localApiStatus').innerText(), 'Recovering');
    assert.doesNotMatch(await log.innerText(), /[\u4e00-\u9fff]/);
    assert.doesNotMatch(await page.locator('#settingsPane .set-group').nth(1).innerText(), /[\u4e00-\u9fff]/);
    assert.deepEqual(page.errors, []);
  } finally {
    await page.close();
  }
});

test('saved API switches show the real pending state in both languages', async () => {
  for (const [state, label, hint, enLabel, enHint] of [
    ['pending_disable', '重启后停用', /仍在运行/, 'Disables on restart', /still running/],
    ['pending_enable', '重启后启用', /重启 FoilPage 后启用/, 'Enables on restart', /Restart FoilPage to enable/],
    ['starting', '等待启动', /即将自动启动/, 'Starting soon', /start automatically/],
  ]) {
    const page = await openStartup({
      settings: {local_api_enabled: state !== 'pending_disable'},
      resourceState: {local_api_status:state, local_api_running:state === 'pending_disable'},
    });
    try {
      const status = page.locator('#localApiStatus');
      const row = page.locator('.set-row:has(#localApiStatus)');
      await page.waitForSelector(`#localApiStatus[data-state="${state}"]`);
      assert.equal(await status.innerText(), label);
      assert.match(await row.innerText(), hint);
      await page.evaluate(() => Settings.save({ui_language:'en'}, false));
      await page.waitForFunction(() => document.documentElement.lang === 'en');
      assert.equal(await status.innerText(), enLabel);
      assert.match(await row.innerText(), enHint);
      assert.deepEqual(page.errors, []);
    } finally {
      await page.close();
    }
  }
});

test('health polling follows recovery, avoids history reads and stops outside startup settings', async () => {
  const page = await openStartup({resourceState:{settings_history:history}});
  try {
    await page.clock.install();
    await page.evaluate(() => {
      const snapshot = window.__MOCK__.get_resource_status();
      delete snapshot.settings_history;
      window.polls = [];
      window.__MOCK__.get_resource_status = (includeHistory=true) => {
        window.polls.push(includeHistory);
        if (window.polls.length === 1) throw new Error('fixture unavailable');
        const state = ['unresponsive', 'recovering', 'online'][window.polls.length - 2];
        return {...snapshot, local_api_status:state, ...(includeHistory ? {
          settings_history:[{field:'idle_curb_minutes',source:'ui',before:15,after:120,at:'2026-05-01T00:00:00Z'}],
        } : {})};
      };
      Settings.render();
    });
    const api = page.locator('#localApiStatus');
    assert.equal(await api.innerText(), '暂时无法读取');
    for (const label of ['无响应', '正在恢复', '在线']) {
      await page.clock.fastForward(5001);
      assert.equal(await api.innerText(), label);
      assert.match(await page.locator('#resourceSettingsHistory').innerText(), /15 分钟 → 120 分钟/);
    }
    await page.locator('.sitem[data-section=ui]').click();
    await page.clock.fastForward(10001);
    assert.deepEqual(await page.evaluate(() => window.polls), [true,true,false,false]);
    assert.deepEqual(page.errors, []);
  } finally {
    await page.close();
  }
});

for (const cfg of [
  {theme: 'paper', width: 1280, scale: 1.15, shot: 'startup-resource-curb-paper-1280.png'},
  {theme: 'dark', width: 1440, height: 970, scale: 1.15, shot: 'startup-resource-curb-dark-1440.png'},
  {theme: 'dark', width: 560, scale: 1.3, shot: 'startup-resource-curb-dark-560.png'},
  {theme: 'paper', width: 560, scale: 1.3, shot: 'startup-resource-curb-paper-560.png'},
]) {
  test(`settings startup resource curb fits without horizontal overflow (${cfg.theme} ${cfg.width}px scale ${cfg.scale})`, async () => {
    const page = await openStartup(
      {settings: {theme: cfg.theme, font_scale: cfg.scale, idle_curb_minutes:120}, resourceState: {settings_history:history}},
      {width: cfg.width, height: cfg.height ?? 800},
    );
    try {
      await page.locator('#resourceCurbNowBtn').click();
      await page.waitForFunction(() => document.querySelector('#resourceCurbLabel')?.textContent === '已收束占用');
      await page.locator('#resourceCurbLabel').scrollIntoViewIfNeeded();
      await page.screenshot({path: path.join(shots, cfg.shot)});
      await page.evaluate(() => window.toastManager.dismissTransient());
      await page.locator('#resourceSettingsHistory').evaluate(el => el.scrollIntoView({block:'end'}));
      await page.screenshot({path: path.join(shots, 'history-' + cfg.shot)});

      const overflow = await page.evaluate(() => {
        const pane = document.getElementById('settingsPane');
        return {
          docOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
          paneOverflow: pane ? pane.scrollWidth - pane.clientWidth : 0,
        };
      });
      assert.ok(overflow.docOverflow <= 1, `document horizontal overflow: ${JSON.stringify(overflow)}`);
      assert.ok(overflow.paneOverflow <= 1, `settingsPane horizontal overflow: ${JSON.stringify(overflow)}`);
      assert.deepEqual(page.errors, []);
    } finally {
      await page.close();
    }
  });
}

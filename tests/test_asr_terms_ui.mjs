// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
import assert from 'node:assert/strict';
import {after, before, test} from 'node:test';
import path from 'node:path';
import {pathToFileURL} from 'node:url';
import {chromium} from 'playwright';
import installMock from './ui_fixture.cjs';

const ui = pathToFileURL(path.resolve(import.meta.dirname, '../app/webview_ui/index.html')).href;
const evidence = process.env.FOILPAGE_ASR_TERMS_EVIDENCE;
let browser;
before(async () => { browser = await chromium.launch(); });
after(async () => { await browser?.close(); });

async function recognition(t, width, settings) {
  const page = await browser.newPage({viewport: {width, height: 860}});
  t.after(() => page.close());
  page.setDefaultTimeout(5000);
  await page.addInitScript(installMock, {nativeChrome: true, settings: {asr_hotwords: '', ...settings}});
  await page.goto(ui);
  await page.locator('[data-page=settings]').click();
  await page.locator('.sitem[data-section=recognition]').click();
  return page;
}

const writes = page => page.evaluate(() => __fixtureCallArgs
  .filter(([name, patch]) => name === 'save_settings' && Object.hasOwn(patch, 'asr_hotwords'))
  .map(([, patch]) => patch));

for (const [language, label, example] of [
  ['zh-CN', '优先识别词', '智谱清言，FoilPage Whisper'],
  ['en', 'Priority terms', 'FoilPage, Whisper DeepSeek'],
]) {
  for (const width of [1280, 560]) {
    test(`priority terms save and clear in ${language} at ${width}px`, async t => {
      const page = await recognition(t, width, {ui_language: language, theme: language === 'en' ? 'paper' : 'dark'});
      const input = page.getByRole('textbox', {name: label, exact: true});
      const hint = await page.locator('#asrHotwordsHint').innerText();
      assert.match(hint, language === 'en' ? /future transcriptions.*spaces or commas.*12.*160/ : /今后的转写.*不强制纠错.*空格或逗号.*12.*160/);
      assert.equal(await input.getAttribute('aria-describedby'), 'asrHotwordsHint');
      assert.equal(await input.inputValue(), '');
      assert(await input.evaluate(el => {
        const row = el.closest('.set-row');
        if (innerWidth <= 700 && el.getBoundingClientRect().width < row.clientWidth - 1) return false;
        return row.scrollWidth <= row.clientWidth + 1 && el.getBoundingClientRect().right <= innerWidth;
      }));
      const shot = async state => {
        if (evidence) await page.screenshot({path: path.join(evidence, `asr-terms-${language}-${width}-${state}.png`), animations: 'disabled'});
      };
      await shot('empty');
      await input.fill(example);
      await input.press('Enter');
      await page.waitForFunction(value => AppState.settings.asr_hotwords === value, example);
      await page.evaluate(() => Settings.render());
      assert.equal(await input.inputValue(), example);
      assert(await input.evaluate(el => el.scrollWidth <= el.clientWidth + 1));
      await shot('saved');
      await input.fill('');
      await input.press('Tab');
      await page.waitForFunction(() => AppState.settings.asr_hotwords === '');
      assert.deepEqual(await writes(page), [{asr_hotwords: example}, {asr_hotwords: ''}]);
    });
  }
}

test('existing long lists stay intact and a failed edit survives a settings rebuild', async t => {
  const existing = Array.from({length: 24}, (_, i) => 'LocalTerm' + i).join(', ');
  const page = await recognition(t, 1280, {asr_hotwords: existing});
  const input = page.getByRole('textbox', {name: '优先识别词', exact: true});
  assert.equal(await input.inputValue(), existing);
  await input.focus();
  await input.press('Tab');
  await page.evaluate(() => {
    Settings.render();
    const save = __MOCK__.save_settings;
    __MOCK__.save_settings = () => {
      __MOCK__.save_settings = save;
      return {ok: false, error: 'Synthetic failure'};
    };
  });
  assert.deepEqual(await writes(page), []);
  const draft = 'FoilPage ' + existing;
  await input.fill(draft);
  await input.press('Enter');
  await page.waitForSelector('#asrHotwords[aria-invalid=true]');
  assert.equal(await page.evaluate(() => AppState.settings.asr_hotwords), existing);
  await page.evaluate(() => Settings.render());
  assert.equal(await input.inputValue(), draft);
  assert.equal(await input.getAttribute('aria-invalid'), 'true');
  await input.press('Enter');
  await page.waitForFunction(value => AppState.settings.asr_hotwords === value, draft);
  assert.deepEqual(await writes(page), [{asr_hotwords: draft}]);
});

test('multiline settings and an uncommitted IME draft survive redisplay without a write', async t => {
  const existing = 'FoilPage\r\nWhisper';
  const page = await recognition(t, 560, {asr_hotwords: existing});
  const input = page.getByRole('textbox', {name: '优先识别词', exact: true});
  assert.equal(await input.inputValue(), 'FoilPage Whisper');
  await input.fill('智谱清言');
  await input.dispatchEvent('keydown', {key: 'Enter', isComposing: true});
  await page.evaluate(() => Settings.render());
  assert.equal(await input.inputValue(), '智谱清言');
  assert.equal(await page.evaluate(() => AppState.settings.asr_hotwords), existing);
  assert.deepEqual(await writes(page), []);
});

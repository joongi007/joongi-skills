'use strict';
const assert = require('node:assert/strict');
const { readFileSync, mkdirSync } = require('node:fs');
const { resolve, join } = require('node:path');
const { chromium } = require('playwright');
let browser;
async function main() {
  browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({ permissions: ['clipboard-read', 'clipboard-write'] });
  const errors = [];
  const localAssets = async (route) => {
    const url = new URL(route.request().url());
    if (url.href.split('#')[0] === 'https://pages.example/joongi-skills/docs/install.html')
      return route.fulfill({ contentType: 'text/html; charset=utf-8', body: '<h1>설치 안내</h1>' });
    const allowed = {
      'index.html': 'text/html',
      'style.css': 'text/css',
      'navigation.css': 'text/css',
      'tokens.css': 'text/css',
      'install.js': 'application/javascript',
      'screens/search.png': 'image/png',
      'screens/runtime.png': 'image/png',
      'screens/project-setup.png': 'image/png',
    };
    const name = url.pathname.slice('/joongi-skills/'.length) || 'index.html';
    if (!['pages.example', 'preview.local'].includes(url.hostname) || !Object.hasOwn(allowed, name))
      return route.abort();
    await route.fulfill({
      contentType: allowed[name],
      body: readFileSync(resolve(__dirname, '../site', name)),
    });
  };
  await context.route('**/*', localAssets);
  const plain = await browser.newContext({ javaScriptEnabled: false });
  await plain.route('**/*', localAssets);
  const fallback = await plain.newPage();
  await fallback.goto('https://pages.example/joongi-skills/');
  assert.equal(await fallback.locator('.install-box .copy:visible').count(), 0);
  assert.equal(await fallback.locator('.install-panel:visible').count(), 2);
  for (const os of ['shell', 'windows']) {
    await fallback.locator('#panel-' + os + ' summary').click();
    const block = fallback.locator('#' + os + '-verified-command');
    assert(await block.isVisible());
    const text = await block.innerText();
    assert(text.includes('gh attestation verify'));
    assert(text.includes('https://joongi007.github.io/joongi-skills/joongi-skills.sigstore.jsonl'));
    assert(text.includes('--source-digest'));
  }
  await plain.close();
  const page = await context.newPage();
  page.on('pageerror', (error) => errors.push(error.message));
  await page.goto('https://pages.example/joongi-skills/');
  const demos = page.locator('[name="demo"]');
  const activeParts = () =>
    page.locator('[data-part]:visible').evaluateAll((els) => els.map((el) => el.dataset.part));
  const defaultParts = ['skills', 'hub', 'runtime'];
  const choice = page.getByLabel('설치할 구성', { exact: true });
  const next = page.locator('#next-step');
  for (const width of [320, 390, 768, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    const controls = page.locator('.runtime .scene-footer :is(a, button)');
    const positions = await controls.evaluateAll((elements) =>
      elements.map((element) => {
        const { left, top, height } = element.getBoundingClientRect();
        return { x: left, y: Math.round(top + height / 2) };
      }),
    );
    assert.deepEqual(
      positions,
      [...positions].sort((a, b) => (Math.abs(a.y - b.y) < 8 ? a.x - b.x : a.y - b.y)),
      'Tab order must follow the visible actions at ' + width,
    );
  }
  for (const labels of [
    ['실행 중', '대기 중'],
    ['완료', '실행 중'],
    ['완료', '완료'],
  ]) {
    assert.deepEqual(await page.locator('.runtime .status').allTextContents(), labels);
    await next.click();
  }
  assert.deepEqual(await page.locator('.runtime .status').allTextContents(), [
    '실행 중',
    '대기 중',
  ]);
  for (const [i, mode] of ['runtime', 'skills', 'hub'].entries()) {
    const before = await choice.inputValue();
    await page.locator('label[for=demo-' + mode + ']').click();
    assert(await demos.nth(i).isChecked());
    assert.equal(await choice.inputValue(), before, 'Viewing a demo must not change installation');
    const pick = page.locator('[data-pick="' + mode + '"]');
    await pick.focus();
    await pick.press('Enter');
    await page.waitForURL('**/#install');
    assert.equal(await choice.inputValue(), mode);
    assert.deepEqual(await activeParts(), [mode]);
    await page.locator('#components:focus').waitFor({ timeout: 2000 });
    assert((await choice.boundingBox()).y < page.viewportSize().height);
  }
  await choice.selectOption('default');
  await page.setViewportSize({ width: 320, height: 800 });
  await page.locator('label[for="demo-skills"]').click();
  await page.locator('[data-pick="skills"]').click({ modifiers: ['Control'] });
  assert.equal(context.pages().length, 1);
  assert.equal(await choice.inputValue(), 'skills');
  assert.equal(await page.locator('#components:focus').count(), 1);
  await choice.selectOption('default');
  await page.setViewportSize({ width: 1280, height: 720 });
  const shell = page.locator('#shell-command');
  const windows = page.locator('#windows-command');
  assert.equal((await shell.innerText()).split('\n').length, 1);
  assert(
    (await shell.innerText()).includes(
      "curl -fsSL 'https://pages.example/joongi-skills/install.sh' | bash -s -- install",
    ),
  );
  assert(!(await shell.innerText()).includes('gh attestation'));
  const panel = page.locator('#panel-shell');
  assert.equal(await panel.locator('details').evaluate((node) => node.open), false);
  await page.getByRole('button', { name: 'Bash 간편 설치 명령 복사', exact: true }).click();
  assert.equal(await page.evaluate(() => navigator.clipboard.readText()), await shell.innerText());
  await panel.locator('summary').focus();
  await panel.locator('summary').press('Enter');
  const verified = page.locator('#shell-verified-command');
  assert((await verified.innerText()).includes('gh attestation verify'));
  assert((await verified.innerText()).includes('--source-digest "$revision"'));
  await page.getByRole('button', { name: 'Bash 서명 확인 설치 명령 복사', exact: true }).click();
  assert.equal(
    await page.evaluate(() => navigator.clipboard.readText()),
    await verified.innerText(),
  );
  await page.getByRole('tab', { name: 'macOS · Linux · WSL', exact: true }).focus();
  await page.keyboard.press('ArrowRight');
  assert.equal(
    await page.getByRole('tab', { name: 'Windows', exact: true }).getAttribute('aria-selected'),
    'true',
  );
  assert.equal(await shell.isVisible(), false);
  assert((await windows.innerText()).includes('scriptblock'));
  assert((await windows.innerText()).includes('https://pages.example/joongi-skills/install.ps1'));
  assert(
    (await page.locator('#windows-verified-command').textContent()).includes(
      'Signature verification failed',
    ),
  );
  await page.getByRole('button', { name: 'PowerShell 간편 설치 명령 복사', exact: true }).click();
  assert.equal(
    await page.evaluate(() => navigator.clipboard.readText()),
    await windows.innerText(),
  );
  // Returning to a panel retains the explicit verification disclosure state.
  await page.getByRole('tab', { name: 'Windows', exact: true }).press('Home');
  assert.equal(await panel.locator('details').evaluate((node) => node.open), true);
  for (const width of [320, 390, 768, 1440]) {
    await page.setViewportSize({ width, height: 1000 });
    assert.equal(
      await page.evaluate(() => document.documentElement.scrollWidth > innerWidth),
      false,
      'Installation overflow at ' + width,
    );
    for (const id of ['shell-command', 'shell-verified-command']) {
      assert(
        await page.locator('#' + id).evaluate((node) => node.scrollWidth <= node.clientWidth + 1),
        id + ' must wrap without clipping at ' + width,
      );
    }
    assert(
      await page
        .getByRole('button', { name: 'Bash 간편 설치 명령 복사', exact: true })
        .evaluate((node) => node.getBoundingClientRect().height >= 44),
    );
  }
  const shellVerified = await verified.textContent();
  const winVerified = await page.locator('#windows-verified-command').textContent();
  for (const [value, flags] of [
    ['runtime', ' --runtime-only'],
    ['hub', ' --hub-only'],
    ['skills', ' --skills-only'],
    ['skills,hub', " --components 'skills,hub'"],
    ['hub,runtime', " --components 'hub,runtime'"],
    ['skills,runtime', " --components 'skills,runtime'"],
    ['skills,hub,runtime', " --components 'skills,hub,runtime'"],
    ['default', ''],
  ]) {
    await page.setViewportSize({ width: 1440, height: 900 });
    await choice.selectOption(value);
    const parts = value === 'default' ? defaultParts : value.split(',');
    assert.deepEqual(
      await activeParts(),
      defaultParts.filter((part) => parts.includes(part)),
    );
    assert.equal(
      await page.locator('#runtime-prerequisites').isVisible(),
      parts.includes('runtime'),
    );
    for (const preview of [true, false]) {
      await page.locator('#dry-run').setChecked(preview);
      const suffix = flags + (preview ? ' --dry-run' : '');
      assert.equal(await page.locator('#preview-note').isVisible(), preview);
      assert.equal(await page.locator('[data-copy="shell-command"]').textContent(), '명령 복사');
      for (const os of ['windows', 'shell']) {
        await page.locator('#tab-' + os).click();
        assert.equal(await choice.inputValue(), value);
        const details = page.locator('#panel-' + os + ' details');
        if (!(await details.evaluate((d) => d.open))) await details.locator('summary').click();
        for (const id of [os + '-command', os + '-verified-command']) {
          const button = page.locator('[data-copy="' + id + '"]');
          await button.click();
          assert.equal(
            await page.evaluate(() => navigator.clipboard.readText()),
            await page.locator('#' + id).textContent(),
            value + ' ' + id,
          );
        }
      }
      assert((await shell.textContent()).endsWith(' install' + suffix));
      assert((await page.locator('#windows-command').textContent()).endsWith(' install' + suffix));
      assert.equal(
        await verified.textContent(),
        shellVerified.replace(' install)', ' install' + suffix + ')'),
      );
      assert.equal(
        await page.locator('#windows-verified-command').textContent(),
        winVerified.replace(' install\n', ' install' + suffix + '\n'),
      );
    }
    assert.equal(
      await page.locator('#component-warning').isVisible(),
      !['skills', 'default'].includes(value),
    );
    for (const width of [320, 390, 768, 1440]) {
      await page.setViewportSize({ width, height: 1000 });
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    }
  }
  await page.locator('#tab-windows').click();
  await choice.selectOption('runtime');
  assert(await page.locator('#windows-runtime').isVisible());
  await choice.selectOption('skills');
  assert(await page.locator('#windows-runtime').isHidden());
  await choice.selectOption('default');
  await page.locator('#tab-shell').click();
  await choice.selectOption('hub');
  await page.locator('#dry-run').check();
  await page.locator('#component-warning a').click();
  await page.getByRole('heading', { name: '설치 안내' }).waitFor({ timeout: 2000 });
  await page.goBack();
  assert.equal(await choice.inputValue(), 'hub');
  assert(await page.locator('#dry-run').isChecked());
  await page.locator('#preview-note:visible').waitFor({ timeout: 2000 });
  assert(await page.locator('#component-warning').isVisible());
  assert.deepEqual(await activeParts(), ['hub']);
  for (const id of [
    'shell-command',
    'windows-command',
    'shell-verified-command',
    'windows-verified-command',
  ]) {
    assert.match(await page.locator('#' + id).textContent(), / install --hub-only --dry-run/);
  }
  // Browsers can restore form controls without firing a change event.
  await choice.evaluate((select) => {
    select.value = 'runtime';
  });
  await page.locator('[data-copy="shell-command"]').click();
  assert.match(
    await page.evaluate(() => navigator.clipboard.readText()),
    / install --runtime-only --dry-run$/,
  );
  assert.deepEqual(await activeParts(), ['runtime']);
  await page.locator('#dry-run').uncheck();
  await choice.selectOption('default');
  for (const width of [320, 390]) {
    await page.setViewportSize({ width, height: 844 });
    await page.evaluate(() => {
      document.documentElement.style.fontSize = '24px';
    });
    assert(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
      'Zoomed page overflow at ' + width,
    );
    await page.evaluate(() => {
      document.documentElement.style.fontSize = '';
    });
  }
  // Clipboard failure gives a selected command and a useful live instruction.
  await page.evaluate(() => {
    navigator.clipboard.writeText = async () => {
      throw Error('denied');
    };
  });
  await page.getByRole('button', { name: 'Bash 간편 설치 명령 복사', exact: true }).click();
  assert.equal(
    await page.evaluate(() => window.getSelection().toString()),
    await shell.innerText(),
  );
  assert((await page.locator('#copy-notice').textContent()).includes('키보드로 복사'));
  await choice.selectOption('hub');
  assert.equal(await page.locator('[data-copy="shell-command"]').textContent(), '명령 복사');
  assert.equal(await page.locator('#copy-notice').textContent(), '');
  await page.goto('http://preview.local/joongi-skills/');
  assert.equal((await shell.textContent()).trim(), 'bash install.sh install');
  await choice.selectOption('runtime');
  assert.equal(await shell.textContent(), 'bash install.sh install --runtime-only');
  assert(!(await verified.textContent()).includes('--runtime-only'));
  assert(await page.locator('.install-box > .install-hint').isVisible());
  assert((await panel.locator('.install-hint').innerText()).includes('--dry-run'));
  assert.equal(await page.locator('[data-copy="shell-verified-command"]').isEnabled(), false);
  assert(!(await shell.textContent()).includes('curl'));
  assert.equal(errors.length, 0, errors.join('\n'));
  if (process.env.JOONGI_SCREENSHOT_DIR) {
    mkdirSync(process.env.JOONGI_SCREENSHOT_DIR, { recursive: true });
    await page.goto('https://pages.example/joongi-skills/');
    for (const width of [390, 1440]) {
      await page.setViewportSize({ width, height: 1000 });
      await page.screenshot({
        path: join(process.env.JOONGI_SCREENSHOT_DIR, `installation-${width}.png`),
        fullPage: true,
      });
    }
  }
  console.log(
    'Installation UX: local examples, first requests, 32 install + 32 dry-run copy combinations, short commands, optional provenance, clipboard/fallback, keyboard, panel state, preview and 320–1440 widths passed.',
  );
}
main()
  .catch((error) => {
    console.error(error);
    process.exitCode = 1;
  })
  .finally(async () => {
    if (browser) await browser.close();
  });

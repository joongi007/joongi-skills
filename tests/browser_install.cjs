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
    const allowed = {
      'index.html': 'text/html',
      'style.css': 'text/css',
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
  const choice = page.getByLabel('설치할 구성', { exact: true });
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
    await choice.selectOption(value);
    assert((await shell.textContent()).endsWith(' install' + flags));
    assert((await page.locator('#windows-command').textContent()).endsWith(' install' + flags));
    assert.equal(
      await verified.textContent(),
      shellVerified.replace(' install)', ' install' + flags + ')'),
    );
    assert.equal(
      await page.locator('#windows-verified-command').textContent(),
      winVerified.replace(' install\n', ' install' + flags + '\n'),
    );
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
    'Installation UX: short commands, optional provenance, clipboard/fallback, keyboard, panel state, preview and 320–1440 widths passed.',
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

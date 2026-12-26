'use strict';
const tour = document.querySelector('.tour-example');
if (tour) {
  const phone = window.matchMedia('(max-width: 720px)');
  if (phone.matches) tour.open = false;
  phone.addEventListener('change', (event) => {
    if (!event.matches) tour.open = true;
  });
}
const base = new URL('./', location.href);
const shellUrl = new URL('install.sh', base).href;
const windowsUrl = new URL('install.ps1', base).href;
const bundleUrl = new URL('joongi-skills.sigstore.jsonl', base).href;
const shellQuote = (text) => "'" + text.replaceAll("'", "'\\''") + "'";
const powerQuote = (text) => "'" + text.replaceAll("'", "''") + "'";
const canonical = 'https://joongi007.github.io/joongi-skills/';
for (const [id, script, url, quote] of [
  ['shell', 'install.sh', shellUrl, shellQuote],
  ['windows', 'install.ps1', windowsUrl, powerQuote],
]) {
  const block = document.querySelector('#' + id + '-verified-command');
  block.textContent = block.textContent
    .replace(quote(canonical + script), () => quote(url))
    .replace(quote(canonical + 'joongi-skills.sigstore.jsonl'), () => quote(bundleUrl));
}
document.querySelector('#shell-command').textContent =
  `curl -fsSL ${shellQuote(shellUrl)} | bash -s -- install`;
document.querySelector('#windows-command').textContent =
  `& ([scriptblock]::Create((Invoke-RestMethod ${powerQuote(windowsUrl)}))) install`;
if (location.protocol !== 'https:') {
  document.querySelector('#shell-command').textContent = 'bash install.sh install';
  document.querySelector('#windows-command').textContent =
    'powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\\install.ps1 install';
  for (const hint of document.querySelectorAll('.install-panel .install-hint'))
    hint.textContent = '설치 계획만 보려면 명령 끝에 --dry-run을 붙이세요.';
  document.querySelector('#shell-verified-command').textContent =
    '로컬 미리보기에서는 원격 서명 검증 명령을 제공하지 않습니다. 공개 사이트 또는 보안 설치 문서를 사용하세요.';
  document.querySelector('#windows-verified-command').textContent =
    document.querySelector('#shell-verified-command').textContent;
  const preview = document.createElement('p');
  preview.className = 'install-hint';
  preview.textContent = '로컬 미리보기입니다. 아래 명령은 클론한 저장소 루트에서 실행하세요.';
  document.querySelector('.install-box').prepend(preview);
  for (const link of document.querySelectorAll('a[download]')) link.hidden = true;
  for (const button of document.querySelectorAll('[data-copy$="-verified-command"]'))
    button.disabled = true;
}
const tabs = [...document.querySelectorAll('[role=tab]')];
function activate(tab) {
  for (const item of tabs) {
    const selected = item === tab;
    item.setAttribute('aria-selected', String(selected));
    item.tabIndex = selected ? 0 : -1;
    document.getElementById(item.getAttribute('aria-controls')).hidden = !selected;
  }
}
activate(tabs[0]);
document.querySelector('.install-box').classList.add('interactive');
for (const tab of tabs) {
  tab.addEventListener('click', () => activate(tab));
  tab.addEventListener('keydown', (event) => {
    if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) {
      event.preventDefault();
      const next =
        event.key === 'Home'
          ? tabs[0]
          : event.key === 'End'
            ? tabs.at(-1)
            : tabs[
                (tabs.indexOf(tab) + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) %
                  tabs.length
              ];
      activate(next);
      next.focus();
    }
  });
}
for (const button of document.querySelectorAll('[data-copy]'))
  button.addEventListener('click', async () => {
    const text = document.getElementById(button.dataset.copy).textContent;
    try {
      await navigator.clipboard.writeText(text);
      button.textContent = '복사됨 ✓';
      document.querySelector('#copy-notice').textContent =
        `${button.dataset.copy.includes('verified') ? '서명 확인 설치' : '설치'} 명령을 복사했습니다. 터미널에 붙여넣어 실행하세요.`;
      setTimeout(() => {
        button.textContent = button.dataset.copy.includes('verified') ? '복사' : '명령 복사';
      }, 2200);
    } catch {
      const range = document.createRange();
      range.selectNodeContents(document.getElementById(button.dataset.copy));
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      button.textContent = '선택됨';
      document.querySelector('#copy-notice').textContent =
        '명령이 선택되었습니다. 키보드로 복사하세요.';
    }
  });

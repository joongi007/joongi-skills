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
const choice = document.querySelector('#components');
const overview = document.querySelector('#component-info');
const warning = document.querySelector('#component-warning');
const components = new Map([
  [
    'default',
    [
      '',
      '첫 설치에는 스킬·MCP Hub·로컬 실행 관리가 포함됩니다. 다시 설치하면 기존 구성을 유지합니다.',
    ],
  ],
  [
    'skills',
    [
      ' --skills-only',
      '에이전트에 스킬만 설치하고 기존 Hub는 유지합니다. Windows에서는 WSL 없이 PowerShell로 설치할 수 있습니다.',
    ],
  ],
  [
    'hub',
    [' --hub-only', '내 스킬 폴더와 외부 MCP를 직접 연결합니다. 기본 스킬은 포함하지 않습니다.'],
  ],
  [
    'runtime',
    [
      ' --runtime-only',
      'Linux·WSL에서 Docker Compose와 k3s 중 하나를 준비하세요. 기본 스킬과 외부 MCP는 포함하지 않습니다.',
    ],
  ],
  [
    'skills,hub',
    [" --components 'skills,hub'", '기본 스킬을 설치합니다. 외부 MCP는 직접 추가하세요.'],
  ],
  [
    'hub,runtime',
    [" --components 'hub,runtime'", '기본 스킬 없이 직접 등록한 도구와 로컬 작업을 관리합니다.'],
  ],
  [
    'skills,runtime',
    [
      " --components 'skills,runtime'",
      '스킬은 에이전트에서 직접 쓰고 MCP로 로컬 작업만 관리합니다.',
    ],
  ],
  [
    'skills,hub,runtime',
    [
      " --components 'skills,hub,runtime'",
      '기본 스킬, MCP 연결, 로컬 실행 관리를 모두 설치합니다.',
    ],
  ],
]);
const commands = [...document.querySelectorAll('.install-panel pre')].map((node) => ({
  node,
  original: node.textContent,
  verified: node.id.endsWith('-verified-command'),
}));
function selectComponents() {
  const [flags, explanation] = components.get(choice.value);
  overview.textContent = explanation;
  document.querySelector('#windows-runtime').hidden =
    choice.value !== 'default' && !choice.value.includes('runtime');
  warning.hidden = choice.value === 'default' || choice.value === 'skills';
  for (const { node, original, verified } of commands) {
    if (!verified) node.textContent = original + flags;
    else if (location.protocol === 'https:') {
      node.textContent = original.replace(
        / install(?=\)$|\n  if \(\$LASTEXITCODE)/,
        () => ' install' + flags,
      );
    }
  }
  document.querySelector('#copy-notice').textContent = '';
}
choice.addEventListener('change', selectComponents);
document.querySelector('.install-choice').hidden = false;
selectComponents();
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

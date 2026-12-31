'use strict';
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
    hint.textContent = '설치 계획만 보려면 변경 사항만 확인하는 옵션을 선택하세요 (--dry-run).';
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
      '처음에는 스킬·MCP Hub·로컬 실행 관리를 모두 설치합니다. 다시 설치하면 기존 구성을 유지합니다.',
    ],
  ],
  [
    'skills',
    [
      ' --skills-only',
      '에이전트에 스킬을 복사합니다. 이미 설치한 Hub의 검색 범위와 MCP 등록은 그대로 둡니다.',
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
      '개발 서버와 테스트를 관리합니다. 기본 스킬과 외부 MCP는 포함하지 않습니다.',
    ],
  ],
  [
    'skills,hub',
    [" --components 'skills,hub'", '스킬과 MCP Hub를 설치합니다. 외부 MCP는 직접 추가하세요.'],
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
    [" --components 'skills,hub,runtime'", '스킬, MCP 연결, 로컬 실행 관리를 모두 설치합니다.'],
  ],
]);
const commands = [...document.querySelectorAll('.install-panel pre')].map((node) => ({
  node,
  original: node.textContent,
  verified: node.id.endsWith('-verified-command'),
}));
const dryRun = document.querySelector('#dry-run');
const copyNotice = document.querySelector('#copy-notice');
const copyButtons = [...document.querySelectorAll('[data-copy]')];
const labels = new Map(copyButtons.map((button) => [button, button.textContent]));
let copyTimer;
let copyVersion = 0;
let renderedFlags;
function resetCopy() {
  copyVersion++;
  clearTimeout(copyTimer);
  for (const button of copyButtons) button.textContent = labels.get(button);
  copyNotice.textContent = '';
  copyNotice.classList.add('sr-only');
}
function selectComponents() {
  const [options, explanation] = components.get(choice.value);
  const flags = options + (dryRun.checked ? ' --dry-run' : '');
  if (flags === renderedFlags) return;
  renderedFlags = flags;
  document.querySelector('#preview-note').hidden = !dryRun.checked;
  overview.textContent = explanation;

  warning.hidden = choice.value === 'default' || choice.value === 'skills';
  choice.setAttribute(
    'aria-describedby',
    warning.hidden ? 'component-info' : 'component-info component-warning',
  );
  const defaultInstall = choice.value === 'default';
  const selected = choice.value.split(',');
  for (const hint of document.querySelectorAll('#runtime-prerequisites, #windows-runtime'))
    hint.hidden = !defaultInstall && !selected.includes('runtime');
  document.querySelector('#first-use-note').hidden = !defaultInstall || dryRun.checked;
  document.querySelector('#first-use-preview').hidden = !dryRun.checked;
  document.querySelector('#first-use-title').textContent = dryRun.checked
    ? '미리보기 중입니다'
    : '첫 요청으로 확인하세요';
  document.querySelector('#session-help').hidden = dryRun.checked;
  document.querySelector('#first-use-step').textContent = dryRun.checked
    ? '아래는 실제 설치를 마친 뒤 사용할 수 있는 요청 예시입니다.'
    : '에이전트 대화창에 요청을 보내고 답변을 예시와 비교하세요.';
  document.querySelector('#session-help').textContent =
    choice.value === 'skills'
      ? '에이전트에서 새 세션을 열고 설치한 스킬을 이름으로 불러 보세요.'
      : '에이전트에서 새 세션을 열거나 joongi-hub 연결을 다시 여세요.';
  for (const item of document.querySelectorAll('[data-part]')) {
    item.hidden = !defaultInstall && !selected.includes(item.dataset.part);
  }
  for (const { node, original, verified } of commands) {
    if (!verified) node.textContent = original + flags;
    else if (location.protocol === 'https:') {
      node.textContent = original.replace(
        / install(?=\)$|\n  if \(\$LASTEXITCODE)/,
        () => ' install' + flags,
      );
    }
  }
  resetCopy();
}
choice.addEventListener('change', selectComponents);
dryRun.addEventListener('change', selectComponents);
// History navigation can restore form values without firing change.
window.addEventListener('pageshow', selectComponents);
window.addEventListener('popstate', () => setTimeout(selectComponents, 0));
document.querySelector('.install-choice').hidden = false;
selectComponents();
const tabs = [...document.querySelectorAll('[role=tab]')];
function activate(tab) {
  resetCopy();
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
for (const button of copyButtons)
  button.addEventListener('click', async () => {
    selectComponents();
    resetCopy();
    const version = copyVersion;
    const command = document.getElementById(button.dataset.copy);
    try {
      await navigator.clipboard.writeText(command.textContent);
      if (version !== copyVersion) return;
      button.textContent = '복사됨 ✓';
      copyNotice.textContent = dryRun.checked
        ? '변경 사항 확인 명령을 복사했습니다.'
        : '설치 명령을 복사했습니다. 터미널에 붙여넣어 실행하세요.';
      copyTimer = setTimeout(resetCopy, 2200);
    } catch {
      if (version !== copyVersion) return;
      const range = document.createRange();
      range.selectNodeContents(command);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      button.textContent = '선택됨';
      copyNotice.textContent = '명령이 선택되었습니다. 키보드로 복사하거나 길게 눌러 복사하세요.';
      copyNotice.classList.remove('sr-only');
    }
  });

const showcase = document.querySelector('.showcase');
showcase.classList.add('enhanced');
for (const pick of showcase.querySelectorAll('[data-pick]')) {
  pick.addEventListener('click', () => {
    choice.value = pick.dataset.pick;
    selectComponents();
    location.hash = 'install';
    document.querySelector('#install').scrollIntoView();
    choice.focus({ preventScroll: true });
  });
}

const nextStep = document.querySelector('#next-step');
const jobs = [...document.querySelectorAll('.runtime .job')];
const firstStep = jobs.map((job) => [
  job.classList.contains('running') ? 'running' : 'waiting',
  job.querySelector('.status').textContent,
  job.querySelector('p').textContent,
]);
const steps = [
  firstStep,
  [
    ['done', '완료', 'API 테스트가 끝나 자원을 반납했습니다.'],
    ['running', '실행 중', '대기하던 통합 테스트가 시작됐습니다.'],
  ],
  [
    ['done', '완료', '다음 작업에 자원을 쓸 수 있습니다.'],
    ['done', '완료', '임시 컨테이너를 정리했습니다.'],
  ],
];
let step = 0;
nextStep.hidden = false;
nextStep.addEventListener('click', () => {
  step = (step + 1) % steps.length;
  for (const [index, job] of jobs.entries()) {
    const [state, label, message] = steps[step][index];
    job.className = 'job ' + state;
    job.querySelector('.status').textContent = label;
    job.querySelector('p').textContent = message;
  }
  nextStep.firstElementChild.textContent = step === steps.length - 1 ? '처음부터 ' : '다음 단계 ';
  nextStep.lastElementChild.textContent = step === steps.length - 1 ? '↻' : '→';
});

'use strict';
const $ = (selector, parent = document) => parent.querySelector(selector);
const page = $('#page');
const notice = $('#notice');
let state = { skills: [], servers: [], tasks: [], compatibility: {} };
let currentView = 'overview';
let activeProfile = 'global';
let projects = [];
let workspaceStatus = 'loading';
let workspaceError = '';
let renderedView = '';
const viewDrafts = new Map();
const viewDisclosures = new Map();
let selectedSkill = '';
let selectedPath = 'SKILL.md';
let remoteSkill = null;
let searchQuery = '';
let csrfToken = '';
let panelMode = 'persistent';
let hasHub = true;
let hasRuntime = true;
let nextOverviewRefresh = 0;
function applyComponents(components) {
  if (!Array.isArray(components)) return;
  hasHub = components.includes('hub');
  hasRuntime = components.includes('runtime');
  document.body.classList.toggle('runtime-only', !hasHub);
  $('#search-toggle').hidden = !hasHub;
  for (const node of document.querySelectorAll('.nav [data-view]')) {
    node.hidden = !hasHub && !['tasks', 'projects', 'settings'].includes(node.dataset.view);
  }
  const firstGroup = $('.nav .menu-group');
  if (firstGroup) firstGroup.hidden = !hasHub;
  if (!hasHub && !['tasks', 'projects', 'settings'].includes(currentView)) navigate('tasks', true);
  else syncNavigation();
}
let panelSetup = null;
let setupRequest = '';
let panelPage = crypto.randomUUID();
try {
  const params = new URLSearchParams(location.hash.slice(1));
  const handoff = params.get('session');
  if (handoff && /^[A-Za-z0-9_-]{43}$/.test(handoff)) {
    csrfToken = handoff;
    panelPage = params.get('panel_page') || panelPage;
    activeProfile = params.get('profile') || 'global';
    if (params.get('view') === 'secrets') currentView = 'secrets';
    if (params.get('view') === 'connections') currentView = 'connections';
    if (params.get('view') === 'settings') currentView = 'settings';
    if (params.get('view') === 'workspace') currentView = 'tasks';
    if (params.get('view') === 'projects') {
      currentView = 'projects';
      setupRequest = params.get('setup_request') || '';
    }
    history.replaceState(null, '', location.pathname + location.search);
    sessionStorage.setItem('joongi-hub-session', handoff);
    sessionStorage.setItem('joongi-hub-profile', activeProfile);
  } else {
    csrfToken = sessionStorage.getItem('joongi-hub-session') || '';
    if (csrfToken) activeProfile = sessionStorage.getItem('joongi-hub-profile') || 'global';
  }
} catch {
  /* A disabled browser store does not enable unauthenticated access. */
}
let activeCall = null;
let appView = null;
let searchTimer;
let catalogSearch = null;
let searchOpen = false;
let searchOrigin = null;
function syncSearch() {
  const ready = workspaceStatus === 'ready' && hasHub;
  catalogSearch.hidden = !ready || !searchOpen;
  if (catalogSearch.hidden) searchOrigin = null;
  $('#search-toggle').disabled = !ready;
  $('#search-toggle').setAttribute('aria-expanded', String(!catalogSearch.hidden));
}
function showSearch(open) {
  if (!hasHub || !catalogSearch || workspaceStatus !== 'ready') return;
  if (open && $('.nav').classList.contains('expanded')) {
    if ($('.nav').contains(document.activeElement)) $('#menu-all').focus();
    expandMenu(false);
  }
  const origin = searchOrigin;
  if (open && !searchOpen) searchOrigin = { target: document.activeElement, y: window.scrollY };
  searchOpen = open;
  syncSearch();
  if (open) {
    catalogSearch.scrollIntoView({ block: 'nearest' });
    $('input[type="search"]', catalogSearch).focus();
  } else if (origin?.target.getClientRects().length && !origin.target.disabled) {
    const target = origin.target === document.body ? $('#main') : origin.target;
    target.focus({ preventScroll: true });
    window.scrollTo(0, origin.y);
  } else $('#search-toggle').focus();
}
function expandMenu(open) {
  if (open && searchOpen) {
    searchOpen = false;
    syncSearch();
  }
  $('.nav').classList.toggle('expanded', open);
  $('#menu-all').setAttribute('aria-expanded', String(open));
  $('#menu-all').textContent = open ? '메뉴 접기' : '전체 메뉴';
}
let catalogProfile = '';
let catalogGeneration = 0;
let loadCounter = 0;
let loadingId = null;
let pageRequest = null;
let permissionGeneration = 0;
let skillCounter = 0;
const expandedServers = new Set();
const toolQueries = new Map();
const skillPresentation = {
  'development-workflows': {
    label: '분야별 도구와 개발 방식',
    summary: '작업에 맞는 도구 선택과 프로젝트 인계',
  },
  'engineering-playbook': { label: '엔지니어링', summary: '개발·인프라·보안·테스트 규칙' },
  'applying-design-systems': {
    label: '디자인·UX',
    summary: '디자인 토큰과 화면 구성·조작·전환 효과',
  },
  'designing-user-flows': {
    label: '사용자 흐름',
    summary: '가입 이탈, 결제 중단, 승인과 오류 복구 과정 설계',
    aliases: '오류에서 돌아가기 취소 후 복구 승인 피로 온보딩 user flow onboarding error recovery',
  },
  'usual-korean': { label: '자연스러운 한국어', summary: '문장 교정과 기술 용어 선택' },
  'creating-diagrams': {
    label: '다이어그램·아이콘',
    summary: 'Mermaid·Excalidraw·SVG 선택과 실제 렌더 검토',
  },
  'building-procedural-3d': {
    label: '이미지 기반 3D',
    summary: 'Three.js 단계별 구현·렌더 비교·품질 기록 검사',
  },
};
function shortDescription(text = '', limit = 100) {
  const line = String(text).replace(/\s+/g, ' ').trim();
  const sentence = line.match(/^.*?[.!?。](?:\s|$)/)?.[0]?.trim() || line;
  return sentence.length > limit ? sentence.slice(0, limit - 1) + '…' : sentence;
}
function skillCopy(skill) {
  if (
    skill.bundled === true &&
    skill.scope !== 'project' &&
    Object.hasOwn(skillPresentation, skill.name)
  ) {
    return skillPresentation[skill.name];
  }
  return { label: skill.name, summary: shortDescription(skill.description) };
}
function hubToolPage(name) {
  if (/^hub_(workspace_|infra_|module_)/.test(name)) return 'tasks';
  if (/^hub_(auth_|approval_|connect$|list_servers$|call$)/.test(name)) return 'connections';
  if (name.startsWith('hub_context_')) return 'context';
  if (name.startsWith('hub_catalog_')) return 'catalog';
  if (name.startsWith('hub_skills_') || name === 'hub_read_skill') return 'skills';
  if (['hub_secret', 'hub_environment'].includes(name)) return 'secrets';
  if (['hub_update', 'hub_open_settings'].includes(name)) return 'settings';
  if (name === 'hub_project_setup') return 'projects';
  if (name === 'hub_status') return 'overview';
  return null;
}
const labels = {
  catalog: '검색 설정',
  secrets: '비밀 관리',
  settings: '연결 설정',
  projects: '프로젝트 범위',
  overview: '작업 공간',
  skills: '스킬 라이브러리',
  connections: 'MCP 연결',
  tasks: '실행 작업',
  context: '프로젝트 자료',
  compatibility: '지원 범위',
};
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === 'class') node.className = value;
    else if (key.startsWith('on')) node.addEventListener(key.slice(2).toLowerCase(), value);
    else if (key === 'text') node.textContent = value;
    else if (key === 'value') node.value = value;
    else if (key === 'hidden') node.hidden = value;
    else node.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child !== undefined && child !== null)
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}
function title(name, description, action) {
  return { name, description, action };
}
function replacePage({ name, description, action }, ...children) {
  $('.page-heading h1').textContent = name;
  $('.page-heading p').textContent = description;
  const actions = $('.page-actions');
  actions.hidden = !action;
  actions.replaceChildren(...(action ? [action] : []));
  page.replaceChildren(...children.filter((child) => child !== null && child !== undefined));
}
function button(text, action, className = '') {
  return el('button', { type: 'button', class: className, onClick: action }, text);
}
function showNotice(message, error = false, source = '') {
  notice.dataset.source = source;
  notice.replaceChildren();
  if (message) {
    notice.append(el('span', {}, message));
    if (error)
      notice.append(
        el(
          'button',
          {
            type: 'button',
            class: 'quiet small',
            'aria-label': '오류 알림 닫기',
            onClick: () => showNotice(''),
          },
          '닫기',
        ),
      );
  }
  notice.hidden = !message;
  notice.className = error ? 'notice error' : 'notice';
  notice.setAttribute('role', error ? 'alert' : 'status');
}
async function api(path, options = {}) {
  const headers = {
    Accept: 'application/json',
    'X-Hub-Profile': activeProfile,
    ...options.headers,
  };
  const profile = headers['X-Hub-Profile'];
  if (profile !== 'global') {
    const current = projects.find((p) => p.id === profile);
    if (!current?.registration || profile !== activeProfile)
      throw new Error('프로젝트 범위를 다시 선택하세요.');
    headers['X-Hub-Registration'] = current.registration;
  }
  if (!csrfToken) throw new Error('터미널에서 joongi-hub open으로 관리 화면을 다시 여세요.');
  headers['X-Hub-Token'] = csrfToken;
  if (options.method && options.method !== 'GET') {
    headers['Content-Type'] = 'application/json';
  }
  const response = await fetch(path, { ...options, headers, cache: 'no-store' });
  const renewed = response.headers.get('X-Hub-Next-Token');
  if (renewed && /^[A-Za-z0-9_-]{43}$/.test(renewed)) {
    csrfToken = renewed;
    try {
      sessionStorage.setItem('joongi-hub-session', renewed);
    } catch {
      /* Memory remains usable. */
    }
  }
  if (
    profile !== 'global' &&
    (profile !== activeProfile ||
      headers['X-Hub-Registration'] !== projects.find((p) => p.id === profile)?.registration)
  )
    throw new Error('프로젝트가 바뀌어 이전 응답을 폐기했습니다.');
  if (response.status === 204) return null;
  let data;
  try {
    data = await response.json();
  } catch {
    throw new Error('서버 응답을 읽을 수 없습니다. Hub가 실행 중인지 확인하세요.');
  }
  if (!response.ok && data.data?.registration_changed && workspaceStatus !== 'closed') {
    resetProfile('global');
    $('#profile-select').value = 'global';
    workspaceStatus = 'error';
    workspaceError = data.error;
    render();
  }
  if (!response.ok)
    throw new Error(
      typeof data.error === 'string'
        ? data.error
        : data.error?.message || data.detail || `요청 실패 (${response.status})`,
    );
  return data;
}
async function run(action, pendingButton) {
  if (pendingButton) pendingButton.disabled = true;
  try {
    return await action();
  } catch (error) {
    showNotice(error.message, true);
  } finally {
    if (pendingButton) pendingButton.disabled = false;
  }
}
function syncNavigation() {
  for (const node of document.querySelectorAll('[data-view]')) {
    if (node.dataset.view === currentView) node.setAttribute('aria-current', 'page');
    else node.removeAttribute('aria-current');
  }
  document.title = `${labels[currentView]} · ${hasHub ? 'Joongi Hub' : '로컬 실행 관리 · Joongi Hub'}`;
}
function navigate(view, fromHistory = false) {
  if (workspaceStatus === 'closed') return;
  if (!hasHub && !['tasks', 'projects', 'settings'].includes(view)) view = 'tasks';
  if (view !== currentView) showNotice('');
  if (appView) {
    appView.close().catch(() => {});
    appView = null;
  }
  currentView = Object.hasOwn(labels, view) ? view : 'overview';
  searchOpen = false;
  expandMenu(false);
  if (!fromHistory) location.hash = currentView;
  window.scrollTo(0, 0);
  syncNavigation();
  render();
  if (!page.contains(document.activeElement)) $('#main').focus({ preventScroll: true });
  if (currentView === 'connections' && workspaceStatus === 'ready') run(refreshApprovalPanel);
}
async function load({ quiet = false, poll = false } = {}) {
  if (workspaceStatus === 'closed') return;
  // Timer ticks can wait. A completed user action must always get a fresh snapshot.
  if (poll && loadingId === loadCounter) return;
  if (quiet && pageRequest?.id === loadCounter) {
    pageRequest.refresh = true;
    return;
  }
  const id = ++loadCounter;
  loadingId = id;
  if (!quiet) pageRequest = { id, refresh: false };
  ++permissionGeneration;
  try {
    const [incoming, approvals, permissions] = await Promise.all([
      api('/api/v1/state'),
      hasHub ? api('/api/v1/approvals') : [],
      hasHub ? api('/api/v1/permissions') : [],
    ]);
    if (id !== loadCounter) return;
    if (notice.dataset.source === 'refresh') showNotice('');
    workspaceStatus = 'ready';
    workspaceError = '';
    state = {
      skills: [],
      servers: [],
      tasks: [],
      compatibility: {},
      ...incoming,
      approvals,
      permissions,
    };
    state.skills = Array.isArray(state.skills) ? state.skills : [];
    state.servers = Array.isArray(state.servers) ? state.servers : [];
    state.tasks = Array.isArray(state.tasks) ? state.tasks : [];
    if (!quiet) catalogSearch?.reset();
    $('#hub-status').textContent = '로컬에서 실행 중';
    $('#hub-version').textContent = `v${state.version || '0.1.0'}`;
    $('#live-dot').style.background = 'var(--success)';
    if (!quiet) {
      render();
      page.dataset.profile = activeProfile;
      if (currentView === 'connections') run(refreshApprovalPanel);
    } else if (currentView === 'overview') {
      refreshOverviewActivity();
    } else if (currentView === 'tasks') {
      const launch = $('.workspace-launch');
      if (
        launch?.dataset.presets &&
        !$('.workspace-editor[aria-busy="true"]') &&
        (launch.dataset.presets !== JSON.stringify(state.workspace_runs?.presets || []) ||
          launch.dataset.colima !== String(state.workspace_runs?.colima?.connected))
      ) {
        launch
          .closest('.workspace-panel')
          ?.querySelector('.storage-panel')
          ?.dispatchEvent(new Event('storage-reset'));
        delete launch.dataset.presets;
        launch.replaceChildren(
          el(
            'p',
            { role: 'status' },
            '실행 구성이 변경됐습니다. 변경된 자원을 확인한 뒤 요청하세요.',
          ),
          button(
            '실행 구성 다시 보기',
            () => {
              const current = workspaceLaunch(state.workspace_runs);
              launch.replaceWith(current);
              current.querySelector('select')?.focus();
            },
            'small',
          ),
        );
      }
      launch?.dispatchEvent(
        new CustomEvent('active-jobs', { detail: state.workspace_runs?.jobs || [] }),
      );
      const live = $('#workspace-live');
      if (live) refreshWorkspaceLive(live, state.workspace_runs);
      const tasks = $('#mcp-task-list');
      if (tasks) refreshTaskRows(tasks);
    }
  } catch (error) {
    if (id !== loadCounter) return;
    $('#hub-status').textContent = '연결을 확인하세요';
    $('#live-dot').style.background = 'var(--danger)';
    showNotice(error.message, true, 'refresh');
    if (workspaceStatus !== 'ready') {
      workspaceStatus = 'error';
      workspaceError = error.message;
      render();
    }
  } finally {
    if (loadingId === id) loadingId = null;
    if (pageRequest?.id === id) {
      const { refresh } = pageRequest;
      pageRequest = null;
      if (refresh && id === loadCounter) await load({ quiet: true });
    }
  }
}
function badge(text, type = '') {
  return el('span', { class: `badge ${type}` }, text);
}
function empty(heading, description, action) {
  return el('div', { class: 'empty' }, el('strong', {}, heading), el('p', {}, description), action);
}
function statusBadge(server) {
  const status = server.status || 'registered';
  const good = ['connected', 'ready', 'online', 'ok'].includes(status);
  return badge(
    good
      ? '연결됨'
      : ['error', 'failed', 'offline'].includes(status)
        ? '연결 실패'
        : server.enabled === false
          ? '비활성'
          : '연결 확인 전',
    good ? 'success' : ['error', 'failed', 'offline'].includes(status) ? 'error' : '',
  );
}
// Keep live editing nodes in memory only. Passwords never enter browser storage.
function rememberDrafts() {
  if (!renderedView) return;
  const previous = viewDrafts.get(renderedView) || new Map();
  for (const node of page.querySelectorAll('[data-preserve]')) {
    if (node.dataset.dirty === 'true' || node.dataset.keepDraft === 'always')
      previous.set(node.dataset.preserve, node);
    else previous.delete(node.dataset.preserve);
  }
  viewDrafts.set(renderedView, previous);
  viewDisclosures.set(
    renderedView,
    new Map(
      [...page.querySelectorAll('details[data-disclosure]')].map((node) => [
        node.dataset.disclosure,
        node.open,
      ]),
    ),
  );
}
function render() {
  rememberDrafts();
  if (!catalogSearch || catalogProfile !== activeProfile) {
    ++catalogGeneration;
    const replacement = hubSearch();
    if (catalogSearch) catalogSearch.replaceWith(replacement);
    else page.before(replacement);
    catalogSearch = replacement;
    catalogProfile = activeProfile;
  }
  syncSearch();
  if (workspaceStatus !== 'ready') {
    renderedView = '';
    page.removeAttribute('data-profile');
    replacePage(
      title(
        workspaceStatus === 'error' ? '작업 공간을 불러올 수 없습니다' : '작업 공간을 불러오는 중',
        workspaceStatus === 'error'
          ? workspaceError
          : hasHub
            ? '선택한 범위의 연결과 스킬을 확인하고 있습니다.'
            : '실행 상태와 할당량을 확인하고 있습니다.',
      ),
      workspaceStatus === 'error'
        ? button('다시 연결', refreshFromButton, 'primary')
        : el('p', { role: 'status' }, '연결 확인 중…'),
    );
    return;
  }
  const key = `${activeProfile}/${currentView}`;
  ({
    catalog: renderCatalogSettings,
    secrets: renderSecrets,
    settings: renderConnectionSettings,
    projects: renderProjects,
    overview: renderOverview,
    skills: renderSkills,
    connections: renderConnections,
    tasks: renderTasks,
    context: renderProjectContext,
    compatibility: renderCompatibility,
  })[currentView]();
  if (state.storage?.temporary)
    page.prepend(
      el(
        'div',
        { class: 'notice storage-notice', role: 'status' },
        '임시 저장소를 사용 중입니다. 등록 정보가 삭제될 수 있으므로 공용 사용에는 기본 영구 저장소를 사용하세요.',
        el('code', {}, state.storage.state_dir),
      ),
    );
  for (const [identity, node] of viewDrafts.get(key) || []) {
    const replacement = [...page.querySelectorAll('[data-preserve]')].find(
      (item) => item.dataset.preserve === identity,
    );
    if (node.dataset.login && replacement?.dataset.pending !== 'true') {
      viewDrafts.get(key).delete(identity);
      continue;
    }
    if (replacement) replacement.replaceWith(node);
  }
  for (const node of page.querySelectorAll('details[data-disclosure]')) {
    const open = viewDisclosures.get(key)?.get(node.dataset.disclosure);
    if (open !== undefined) node.open = open;
  }
  renderedView = key;
  page.dataset.profile = activeProfile;
}
async function refreshWorkspace() {
  try {
    await setupPanelLifetime();
    await loadProjects();
    await load();
  } catch (error) {
    if (workspaceStatus === 'closed') return;
    showNotice(error.message, true, 'refresh');
    if (workspaceStatus !== 'ready') {
      workspaceStatus = 'error';
      workspaceError = error.message;
      render();
    }
  }
}
async function refreshFromButton({ currentTarget }) {
  const hadFocus = document.activeElement === currentTarget;
  await run(refreshWorkspace, currentTarget);
  if (hadFocus && document.activeElement === document.body) {
    const target = currentTarget.isConnected ? currentTarget : $('#main');
    target?.focus({ preventScroll: true });
  }
}
function preserveEditor(node, identity, always = false) {
  node.dataset.preserve = identity;
  if (always) node.dataset.keepDraft = 'always';
  node.addEventListener('input', () => {
    node.dataset.dirty = 'true';
  });
  node.addEventListener('change', () => {
    node.dataset.dirty = 'true';
  });
  return node;
}
function discardDraft(identity) {
  for (const [key, drafts] of viewDrafts)
    if (key.startsWith(`${activeProfile}/`)) {
      const node = drafts.get(identity);
      if (node) {
        node.dataset.dirty = 'false';
        delete node.dataset.keepDraft;
      }
      drafts.delete(identity);
    }
  for (const node of page.querySelectorAll('[data-preserve]'))
    if (node.dataset.preserve === identity) {
      node.dataset.dirty = 'false';
      delete node.dataset.keepDraft;
    }
}
function showRecommendedConnections() {
  navigate('connections');
  const panel = page.querySelector('[data-disclosure="recommended-connections"]');
  if (panel) {
    panel.open = true;
    panel.querySelector('summary')?.focus({ preventScroll: true });
    panel.scrollIntoView({ block: 'start' });
  }
}
function refreshOverviewActivity() {
  const working = state.tasks.filter((t) =>
    ['working', 'input_required'].includes(t.status),
  ).length;
  nextOverviewRefresh = performance.now() + 15000;
  const counter = $('#mcp-working');
  if (counter.textContent !== String(working)) counter.textContent = String(working);
  const work = state.workspace_runs;
  const local = $('#local-activity');
  if (!local) return;
  const active = work?.jobs?.filter((job) => job.finished == null) || [];
  const counts = work?.active_counts || {};
  const count = (key) => counts[key] ?? active.filter((job) => job.state === key).length;
  const stages = [
    ['running', '실행 중'],
    ['starting', '준비 중'],
    ['queued', '대기 중'],
    ['cleaning', '정리 중'],
  ];
  const labels = stages
    .filter(([key]) => count(key))
    .map(([key, name]) => name + ' ' + count(key) + '건');
  const warning = work?.capacity?.disk_watch;
  const status = labels.join(' · ') || (work?.jobs ? '현재 접수된 작업 없음' : '확인 전');
  const latest = active[0];
  const note = latest
    ? latest.profile +
      ' / ' +
      latest.name +
      (latest.allocation?.disk_mib
        ? ' · 디스크 예약 ' + latest.allocation.disk_mib.toLocaleString('ko-KR') + ' MiB'
        : '')
    : '';
  const heading = local.querySelector('strong');
  const title = '로컬 작업 · ' + status;
  if (heading.textContent !== title) heading.textContent = title;
  const detail = local.querySelector('p');
  const message = warning?.next || note;
  if (detail.textContent !== message) detail.textContent = message;
  detail.hidden = !detail.textContent;
  const intro = $('.intro-panel');
  if (intro) intro.hidden = Boolean(warning || labels.length);
  local.hidden = !warning && !labels.length && Boolean(intro);
}
function renderOverview() {
  const connected = state.servers.filter((s) =>
    ['connected', 'ready', 'online', 'ok'].includes(s.status),
  ).length;
  const toolCount = state.servers.reduce((n, server) => n + (server.tools?.length || 0), 0);
  const hasSkills = state.skills.length > 0;
  const skillRows = state.skills.slice(0, 4).map((skill) =>
    el(
      'div',
      { class: 'item-row' },
      el(
        'div',
        {},
        el('strong', {}, skillCopy(skill).label),
        el('p', {}, skillCopy(skill).summary),
      ),
      button('읽기 →', () => openSkill(skill.name), 'quiet small'),
    ),
  );
  const serverRows = state.servers
    .slice(0, 4)
    .map((server) =>
      el(
        'div',
        { class: 'item-row' },
        el(
          'div',
          {},
          el('strong', {}, server.name || server.id),
          el('p', {}, server.transport === 'stdio' ? '로컬 프로세스 · stdio' : server.url),
        ),
        statusBadge(server),
      ),
    );
  replacePage(
    title(
      '작업 공간',
      activeProfile === 'global'
        ? '공용 스킬과 연결 상태를 확인하세요.'
        : '현재 프로젝트에서 사용할 수 있는 스킬과 연결입니다.',
      button('에이전트 연결', () => navigate('settings'), 'primary'),
    ),
    state.approvals?.some((row) => row.status === 'pending')
      ? el(
          'section',
          { class: 'attention-line' },
          el('strong', {}, '검토할 도구 호출이 있습니다'),
          button('승인 요청 보기', () => navigate('connections')),
        )
      : null,
    hasRuntime
      ? el(
          'section',
          { class: 'attention-line', id: 'local-activity' },
          el('div', { role: 'status' }, el('strong'), el('p', { class: 'hint' })),
          button('실행 작업 보기 →', () => navigate('tasks')),
        )
      : null,
    state.servers.some((server) => server.error || server.auth_status?.login_required)
      ? el(
          'section',
          { class: 'attention-line' },
          el('strong', {}, 'MCP 연결이나 로그인이 필요합니다'),
          button('연결 확인', () => navigate('connections')),
        )
      : null,
    !state.servers.length
      ? el(
          'section',
          { class: 'intro-panel', 'aria-label': 'Hub 사용 흐름' },
          el(
            'div',
            {},
            el('div', { class: 'eyebrow' }, 'YOUR LOCAL WORKSPACE'),
            el('h2', {}, hasSkills ? '스킬부터 써 보세요' : '먼저 MCP를 연결하세요'),
            el(
              'p',
              {},
              hasSkills
                ? '에이전트에서 “Hub에 있는 스킬을 보여 줘”라고 요청하세요. Notion이나 GitHub 자료도 쓸 때는 MCP를 추가하세요.'
                : 'Notion이나 GitHub를 쓰려면 추천 목록에서 골라 등록하세요. 등록 후 계정에 로그인하거나 필요한 키를 연결합니다.',
            ),
            button('추천 MCP 보기 →', showRecommendedConnections, 'primary'),
          ),
          el(
            'div',
            { class: 'flow' },
            el('div', { class: 'flow-node' }, '내가 사용하는', el('strong', {}, 'AI 에이전트')),
            el('span', { class: 'flow-arrow', 'aria-hidden': 'true' }, '→'),
            el(
              'div',
              { class: 'flow-node flow-hub' },
              '하나의 접점',
              el('strong', {}, 'Joongi Hub'),
            ),
            el('span', { class: 'flow-arrow', 'aria-hidden': 'true' }, '→'),
            el(
              'div',
              { class: 'flow-tail' },
              hasSkills ? el('div', { class: 'flow-node' }, '스킬 · 작업 지침') : null,
              el('div', { class: 'flow-node' }, 'MCP · 실행 도구'),
            ),
          ),
        )
      : null,
    el(
      'div',
      { class: 'summary-line' },
      el('span', {}, el('strong', {}, `${state.skills.length}`), '스킬'),
      el(
        'span',
        {},
        el('strong', {}, state.servers.length ? `${connected}/${state.servers.length}` : '0'),
        'MCP 연결됨',
      ),
      el('span', {}, el('strong', {}, `${toolCount}`), '도구 발견됨'),
      el(
        'button',
        { type: 'button', class: 'summary-tasks', onClick: () => navigate('tasks') },
        el('strong', { id: 'mcp-working' }, '0'),
        'MCP 백그라운드 작업 →',
      ),
    ),
    el(
      'div',
      { class: 'split-overview' },
      el(
        'section',
        { class: 'section' },
        el(
          'div',
          { class: 'section-header' },
          el('h2', {}, '스킬 라이브러리'),
          button('전체 보기 →', () => navigate('skills'), 'quiet small'),
        ),
        skillRows.length
          ? skillRows
          : empty(
              '아직 등록된 스킬이 없습니다',
              activeProfile === 'global'
                ? '스킬 폴더를 출처로 등록하거나 스킬을 설치한 뒤 다시 확인하세요.'
                : '프로젝트 설정에서 사용할 공용 스킬을 선택하거나 프로젝트에 스킬을 추가하세요.',
              button(activeProfile === 'global' ? '스킬 관리' : '프로젝트 보기', () =>
                navigate(activeProfile === 'global' ? 'catalog' : 'projects'),
              ),
            ),
      ),
      el(
        'section',
        { class: 'section' },
        el(
          'div',
          { class: 'section-header' },
          el('h2', {}, 'MCP 연결'),
          button('관리 →', () => navigate('connections'), 'quiet small'),
        ),
        serverRows.length
          ? serverRows
          : empty(
              '첫 연결을 기다리고 있어요',
              '사용하는 MCP 서버를 등록하고 도구를 확인하세요.',
              button('추천 목록 보기', showRecommendedConnections),
            ),
      ),
    ),
  );
  refreshOverviewActivity();
}
function hubSearch() {
  const input = el('input', {
    type: 'search',
    placeholder: '스킬·MCP·도구 검색',
    'aria-label': '스킬·MCP·도구 통합 검색',
    maxlength: '1000',
  });
  const kind = el(
    'select',
    { 'aria-label': '통합 검색 종류' },
    ...[
      ['all', '전체'],
      ['skill', '스킬'],
      ['server', 'MCP 서버'],
      ['tool', '도구'],
    ].map(([value, name]) => el('option', { value }, name)),
  );
  const results = el('div', { class: 'catalog-results', 'aria-live': 'polite' });
  const detail = el('section', {
    class: 'catalog-item-detail',
    'aria-label': '검색 항목 상세',
    hidden: true,
  });
  const initialHint =
    '이름·설명 검색 → 상세·스키마 확인 → 읽기·실행 입력. 검색만으로 서버를 연결하지 않습니다.';
  const hint = el('p', { class: 'catalog-search-hint' }, initialHint);
  const submit = el('button', { type: 'submit' }, '검색');
  let generation = 0,
    detailGeneration = 0;
  const resetResults = (message) => {
    ++generation;
    ++detailGeneration;
    results.replaceChildren();
    detail.replaceChildren();
    detail.hidden = true;
    hint.textContent = message;
  };
  input.addEventListener('input', () =>
    resetResults('검색 버튼이나 Enter로 스킬·MCP·도구를 함께 찾으세요.'),
  );
  kind.addEventListener('change', () =>
    resetResults('선택한 종류에서 검색하려면 검색 버튼을 누르세요.'),
  );
  const clear = button(
    '검색 지우기',
    () => {
      section.reset();
      input.value = '';
      input.focus();
    },
    'quiet small',
  );
  async function inspectItem(item, trigger) {
    const request = ++detailGeneration,
      searchRequest = generation,
      scope = activeProfile,
      catalog = catalogGeneration;
    detail.hidden = false;
    detail.replaceChildren(el('p', { role: 'status' }, '선택한 항목의 원본 정의를 읽고 있습니다…'));
    await run(async () => {
      let data;
      try {
        data = await api(
          `/api/v1/catalog/item?kind=${encodeURIComponent(item.kind)}&name=${encodeURIComponent(item.name)}`,
        );
      } catch (error) {
        if (
          request !== detailGeneration ||
          searchRequest !== generation ||
          scope !== activeProfile ||
          catalog !== catalogGeneration
        )
          return;
        detail.replaceChildren(el('p', { class: 'connection-error' }, error.message));
        throw error;
      }
      if (
        request !== detailGeneration ||
        searchRequest !== generation ||
        scope !== activeProfile ||
        catalog !== catalogGeneration ||
        workspaceStatus !== 'ready'
      )
        return;
      const selected = data.item || data;
      const heading = el('h3', { tabindex: '-1' }, selected.name || item.name);
      const localTool =
        item.kind === 'tool' && selected.server === 'joongi-hub' && !selected.name.includes('__');
      const destination = localTool ? hubToolPage(selected.name) : null;
      const next = button(
        localTool
          ? destination
            ? labels[destination] + ' 열기 →'
            : '도구 이름 복사'
          : item.kind === 'skill'
            ? '지침 읽기 →'
            : item.kind === 'server'
              ? '연결 관리 →'
              : '도구 입력 열기 →',
        () => {
          if (localTool) {
            if (destination) {
              navigate(destination);
              if (selected.name.startsWith('hub_skills_')) openSkillManager();
            } else {
              run(async () => {
                await navigator.clipboard.writeText(selected.name);
                showNotice('도구 이름을 복사했습니다.');
              }, next);
            }
          } else if (item.kind === 'skill') {
            remoteSkill = selected.server ? selected : null;
            if (!selected.server) {
              state.skills = [selected, ...state.skills.filter((s) => s.name !== selected.name)];
            }
            openSkill(selected.name);
          } else if (item.kind === 'server') {
            navigate('connections');
            const target = [...page.querySelectorAll('[data-connection]')].find(
              (node) => node.dataset.connection === (selected.server || selected.name),
            );
            if (target) {
              target.scrollIntoView({ block: 'center' });
              target.focus();
            }
          } else {
            const server = state.servers.find(
              (server) =>
                server.id === selected.server || selected.name.startsWith(`${server.id}__`),
            );
            if (!server) {
              showNotice('연결 상태를 새로고침한 뒤 다시 검색하세요.', true);
              return;
            }
            const tool = { ...selected, name: selected.name.slice(server.id.length + 2) };
            navigate('connections');
            renderCallPanel({ server, tool });
          }
        },
        'small',
      );
      detail.replaceChildren(
        el(
          'div',
          { class: 'section-header' },
          heading,
          button(
            '상세 닫기',
            () => {
              ++detailGeneration;
              detail.hidden = true;
              detail.replaceChildren();
              trigger.focus();
            },
            'quiet small',
          ),
        ),
        el(
          'p',
          { class: 'catalog-full-description' },
          selected.description || '등록된 설명이 없습니다.',
        ),
        el(
          'p',
          { class: 'muted' },
          localTool
            ? destination
              ? '관련 화면에서 설정과 상태를 확인하세요. 도구를 자동으로 실행하지 않습니다.'
              : '이 도구는 에이전트에서 요청할 수 있습니다. 이름과 필요한 입력을 확인하세요.'
            : item.kind === 'tool'
              ? '원본 정의를 확인한 뒤 실행 입력을 여세요. 이 단계에서는 도구를 호출하지 않습니다.'
              : item.kind === 'server'
                ? '연결 관리로 이동한 뒤 직접 연결할 수 있습니다.'
                : '필요한 지침과 참조 파일을 선택해 읽으세요.',
        ),
        ...(item.kind === 'tool'
          ? [
              el(
                'details',
                { class: 'catalog-schema', open: '' },
                el('summary', {}, '원본 입력 스키마'),
                el('pre', {}, JSON.stringify(selected.inputSchema || {}, null, 2)),
              ),
            ]
          : []),
        el(
          'details',
          { class: 'catalog-definition' },
          el('summary', {}, '전체 정의 보기'),
          el('pre', {}, JSON.stringify(selected, null, 2)),
        ),
        next,
      );
      heading.focus();
    }, trigger);
  }
  const section = el(
    'section',
    { id: 'universal-search', class: 'hub-search', 'aria-label': '통합 검색' },
    el(
      'div',
      { class: 'section-header' },
      el('h2', { class: 'catalog-search-label' }, '통합 검색'),
      button('검색 범위 설정', () => navigate('catalog'), 'quiet small'),
    ),
    el(
      'form',
      {
        class: 'hub-search-form',
        onSubmit: (event) => {
          const request = ++generation,
            scope = activeProfile,
            catalog = catalogGeneration;
          ++detailGeneration;
          detail.hidden = true;
          detail.replaceChildren();
          event.preventDefault();
          run(async () => {
            hint.textContent = '스킬·MCP·도구를 검색하고 있습니다…';
            let data;
            try {
              data = await api(
                `/api/v1/search?q=${encodeURIComponent(input.value)}&kind=${kind.value}&detail=summary&limit=5`,
              );
            } catch (error) {
              if (
                request !== generation ||
                scope !== activeProfile ||
                catalog !== catalogGeneration
              )
                return;
              results.replaceChildren();
              hint.textContent = '검색하지 못했습니다. 검색 버튼으로 다시 시도하세요.';
              throw error;
            }
            if (
              request !== generation ||
              scope !== activeProfile ||
              catalog !== catalogGeneration ||
              workspaceStatus !== 'ready'
            )
              return;
            const rows = Array.isArray(data) ? data : data.results || [];
            hint.textContent = `검색 결과 ${rows.length}개${rows.length === 5 ? ' · 상위 5개, 검색어나 종류로 좁혀보세요' : ''} · 상세에서 전체 설명과 스키마를 확인하세요.`;
            results.replaceChildren(
              ...(rows.length
                ? rows.map((item) => {
                    const inspect = button('상세', () => inspectItem(item, inspect), 'small');
                    return el(
                      'div',
                      { class: 'item-row' },
                      el(
                        'div',
                        {},
                        el(
                          'div',
                          { class: 'item-title' },
                          el('strong', {}, item.name),
                          badge({ skill: '스킬', server: 'MCP 서버', tool: 'MCP 도구' }[item.kind]),
                        ),
                        el(
                          'p',
                          { class: 'description-preview' },
                          shortDescription(item.description),
                        ),
                        item.kind === 'server'
                          ? el(
                              'small',
                              {},
                              item.enabled === false
                                ? '비활성 · 연결 설정에서 변경'
                                : item.status === 'connected'
                                  ? '연결됨'
                                  : '연결 확인 전 · 도구 발견은 연결 후',
                            )
                          : null,
                      ),
                      inspect,
                    );
                  })
                : [
                    empty(
                      '검색 결과가 없습니다',
                      '다른 검색어를 사용하거나 검색 설정을 확인하세요. 도구를 찾으려면 해당 MCP 연결을 먼저 확인하세요.',
                    ),
                  ]),
            );
          }, submit);
        },
      },
      input,
      kind,
      submit,
      clear,
    ),
    hint,
    results,
    detail,
  );
  section.reset = () => resetResults(initialHint);
  return section;
}
function renderCatalogSettings() {
  const scope = activeProfile;
  const editor = preserveEditor(
    el(
      'section',
      { class: 'catalog-settings-editor', 'aria-label': '검색 설정 편집', tabindex: '-1' },
      el('p', { role: 'status' }, '검색 설정을 읽고 있습니다…'),
    ),
    'catalog-settings',
  );
  replacePage(
    title(
      '검색 설정',
      '현재 작업 범위에서 사용할 출처와 묶음을 선택하세요.',
      button(
        '변경 취소·다시 읽기',
        () => {
          discardDraft('catalog-settings');
          render();
          $('.catalog-settings-editor').focus();
        },
        'quiet small',
      ),
    ),
    editor,
  );
  run(async () => {
    const response = await api('/api/v1/catalog/settings');
    if (scope !== activeProfile || currentView !== 'catalog' || !editor.isConnected) return;
    const settings = response.settings;
    const inventory = response.inventory || { skills: [], servers: [] };
    const draft = structuredClone(settings);
    draft.disabled ||= {};
    for (const kind of ['skill', 'server', 'source', 'category']) draft.disabled[kind] ||= [];
    draft.sources ||= [];
    draft.category_overrides ||= {};
    const categoryNames = {
      development: '개발',
      documentation: '문서',
      design: '디자인',
      tools: '도구',
    };
    const categoryIds = response.categories || Object.keys(categoryNames);
    const status = el(
      'p',
      { role: 'status', class: 'catalog-settings-status' },
      '설정을 선택한 뒤 저장하세요.',
    );
    const mark = () => {
      editor.dataset.dirty = 'true';
      status.textContent = '저장하지 않은 변경이 있습니다.';
    };
    function toggle(kind, name, enabled) {
      draft.disabled[kind] = draft.disabled[kind].filter((item) => item !== name);
      if (!enabled) draft.disabled[kind].push(name);
      mark();
    }
    function choice(label, checked, change, note = '') {
      const checkbox = el('input', { type: 'checkbox' });
      checkbox.checked = checked;
      checkbox.addEventListener('change', () => {
        change(checkbox.checked);
        mark();
      });
      return el(
        'label',
        { class: 'catalog-choice' },
        checkbox,
        el('span', {}, el('strong', {}, label), note ? el('small', {}, note) : null),
      );
    }
    const categoryChoices = el(
      'div',
      { class: 'catalog-choice-list' },
      categoryIds.map((category) =>
        choice(
          categoryNames[category] || category,
          !draft.disabled.category.includes(category),
          (enabled) => toggle('category', category, enabled),
        ),
      ),
    );
    const sourceRows = el('div', { class: 'catalog-source-list' });
    function renderSources() {
      const extra = new Map(draft.disabled.source.map((id) => [id, id]));
      if (scope !== 'global') extra.set('project', '프로젝트 스킬');
      for (const skill of inventory.skills || []) {
        if (skill.scope === 'common' && skill.source && skill.source !== 'builtin') {
          extra.set(skill.source, skill.source_name || skill.source);
        }
      }
      extra.delete('builtin');
      for (const source of draft.sources) extra.delete(source.id);
      sourceRows.replaceChildren(
        choice(
          inventory.bundled_root ? '기본 제공 스킬' : '직접 지정한 스킬 폴더',
          !draft.disabled.source.includes('builtin'),
          (enabled) => toggle('source', 'builtin', enabled),
          inventory.bundled_root
            ? '배포본에 포함된 공통 지침. 프로젝트 자체 스킬과 별개입니다.'
            : 'Hub를 시작할 때 지정한 스킬입니다. 추가 출처와 프로젝트 폴더는 별도로 설정하세요.',
        ),
        ...[...extra].map(([id, name]) =>
          choice(
            name,
            !draft.disabled.source.includes(id),
            (enabled) => toggle('source', id, enabled),
            id === 'project' ? '프로젝트 폴더에서 불러오는 스킬입니다.' : '출처 ID · ' + id,
          ),
        ),
        ...draft.sources.map((source) =>
          el(
            'div',
            { class: 'catalog-source-row' },
            choice(
              source.name || source.id,
              source.enabled !== false && !draft.disabled.source.includes(source.id),
              (enabled) => {
                source.enabled = enabled;
                if (enabled)
                  draft.disabled.source = draft.disabled.source.filter((id) => id !== source.id);
              },
              source.id,
            ),
            el('code', {}, source.path),
            source.category ? badge(categoryNames[source.category] || source.category) : null,
            button(
              '목록에서 제외',
              () => {
                draft.sources = draft.sources.filter((item) => item.id !== source.id);
                mark();
                renderSources();
              },
              'quiet small',
            ),
          ),
        ),
      );
    }
    renderSources();
    const sourceId = el('input', {
      'aria-label': '스킬 출처 ID',
      placeholder: 'company',
      maxlength: '32',
    });
    const sourceName = el('input', {
      'aria-label': '스킬 출처 이름',
      placeholder: '회사 지침',
      maxlength: '100',
    });
    const sourcePath = el('input', {
      'aria-label': '스킬 출처 폴더',
      placeholder: '/absolute/path/to/company-skills',
    });
    const sourceCategory = el(
      'select',
      { 'aria-label': '스킬 출처 묶음' },
      el('option', { value: '' }, '자동 분류'),
      categoryIds.map((category) =>
        el('option', { value: category }, categoryNames[category] || category),
      ),
    );
    const sourceForm = el(
      'details',
      { class: 'catalog-source-form', 'data-disclosure': 'catalog-source-form' },
      el('summary', {}, '출처 폴더 추가'),
      el(
        'p',
        {},
        '회사·공개·개인 지침을 각각 다른 폴더에 보관할 수 있습니다. 이 컴퓨터의 기존 절대 경로를 지정하세요. 원본 파일은 복사하거나 삭제하지 않습니다.',
      ),
      el('label', {}, '출처 ID', sourceId),
      el('label', {}, '표시 이름', sourceName),
      el('label', {}, '스킬 폴더', sourcePath),
      el('label', {}, '기본 묶음', sourceCategory),
      button(
        '추가 목록에 넣기',
        () => {
          const id = sourceId.value.trim();
          if (!/^[a-z0-9][a-z0-9-]{0,31}$/.test(id) || ['builtin', 'project'].includes(id)) {
            showNotice(
              '출처 ID는 builtin·project를 제외한 영문 소문자·숫자·하이픈 32자 이내로 지정하세요.',
              true,
            );
            return;
          }
          if (draft.sources.some((source) => source.id === id)) {
            showNotice('같은 출처 ID가 이미 있습니다.', true);
            return;
          }
          if (!sourceName.value.trim() || !sourcePath.value.trim()) {
            showNotice('출처 이름과 스킬 폴더를 입력하세요.', true);
            return;
          }
          draft.sources.push({
            id,
            name: sourceName.value.trim(),
            path: sourcePath.value.trim(),
            enabled: true,
            ...(sourceCategory.value ? { category: sourceCategory.value } : {}),
          });
          sourceId.value = '';
          sourceName.value = '';
          sourcePath.value = '';
          sourceCategory.value = '';
          mark();
          renderSources();
        },
        'small',
      ),
    );
    function itemChoices(kind, items) {
      return items.length
        ? items.map((item) => {
            const name = kind === 'skill' ? item.name : item.id;
            const overrideKey = `${kind}:${name}`;
            const categories = draft.category_overrides[overrideKey];
            const grouping = el(
              'select',
              { 'aria-label': `${name} 묶음` },
              el('option', { value: '' }, '자동 분류'),
              categoryIds.map((category) =>
                el('option', { value: category }, categoryNames[category] || category),
              ),
            );
            grouping.value = categories?.length === 1 ? categories[0] : '';
            grouping.addEventListener('change', () => {
              if (grouping.value) draft.category_overrides[overrideKey] = [grouping.value];
              else delete draft.category_overrides[overrideKey];
              mark();
            });
            const selection = choice(
              kind === 'skill' ? skillCopy(item).label : item.name || item.id,
              !draft.disabled[kind].includes(name),
              (enabled) => toggle(kind, name, enabled),
              name,
            );
            selection.querySelector('input').dataset.catalogKind = kind;
            selection.querySelector('input').dataset.catalogName = name;
            return el(
              'div',
              { class: 'catalog-preference-row' },
              selection,
              el(
                'span',
                { class: 'catalog-effective-status' },
                item.search_enabled === false ? '저장 상태: 검색 제외' : '저장 상태: 검색 포함',
              ),
              grouping,
            );
          })
        : [
            el(
              'p',
              { class: 'muted' },
              kind === 'skill'
                ? '선택할 스킬이 없습니다. 출처를 추가한 뒤 저장하세요.'
                : '등록한 MCP가 없습니다.',
            ),
          ];
    }
    function selectBuiltinDesign(enabled) {
      const selected = (inventory.skills || []).filter(
        (item) =>
          item.bundled === true &&
          (draft.category_overrides[`skill:${item.name}`] || item.categories || []).includes(
            'design',
          ),
      );
      for (const item of selected) toggle('skill', item.name, enabled);
      for (const input of editor.querySelectorAll('input[data-catalog-kind=skill]'))
        input.checked = !draft.disabled.skill.includes(input.dataset.catalogName);
      status.textContent = `기본 디자인 스킬 ${selected.length}개의 개별 선택을 ${enabled ? '포함' : '제외'}으로 바꿨습니다. 저장하면 적용됩니다.`;
    }
    const exposure = el(
      'select',
      { 'aria-label': '클라이언트 도구 노출' },
      el('option', { value: 'search-first' }, '검색 중심 (기본)'),
      el('option', { value: 'compact' }, '간소화 · 핵심 도구와 Apps·Tasks만 표시'),
      el('option', { value: 'all-native' }, '연결된 전체 도구 직접 노출'),
    );
    exposure.value = draft.exposure || 'search-first';
    exposure.addEventListener('change', () => {
      draft.exposure = exposure.value;
      mark();
    });
    const usageChoice = choice(
      '이 범위의 로컬 사용 통계 수집',
      Boolean(draft.usage_enabled),
      (enabled) => {
        draft.usage_enabled = enabled;
      },
      '기본은 꺼짐. 검색어·도구 인수·내용·토큰은 저장하지 않습니다.',
    );
    const usageArea = el('div', { class: 'catalog-usage' });
    async function showUsage() {
      const data = await api('/api/v1/catalog/usage');
      if (scope !== activeProfile || !editor.isConnected) return;
      const entries = Array.isArray(data.entries) ? data.entries : [];
      usageArea.replaceChildren(
        el(
          'p',
          { class: 'muted' },
          `${data.enabled ? '수집 중' : '수집 꺼짐'} · 최근 ${data.retention_days || 30}일 · 최대 ${data.max_keys || 1000}개 집계`,
        ),
        entries.length
          ? el(
              'div',
              { class: 'table-wrap', tabindex: '0', role: 'region', 'aria-label': '사용 통계 표' },
              el(
                'table',
                {},
                el(
                  'thead',
                  {},
                  el(
                    'tr',
                    {},
                    ['날짜', '종류 · 이름', '결과', '횟수', '누적 시간'].map((name) =>
                      el('th', { scope: 'col' }, name),
                    ),
                  ),
                ),
                el(
                  'tbody',
                  {},
                  entries.map((item) =>
                    el(
                      'tr',
                      {},
                      el('td', {}, item.day),
                      el('td', {}, el('code', {}, `${item.kind} · ${item.name}`)),
                      el('td', {}, item.outcome),
                      el('td', {}, String(item.count)),
                      el('td', {}, `${Math.round(item.total_duration_ms || 0)} ms`),
                    ),
                  ),
                ),
              ),
            )
          : el('p', {}, '아직 기록된 사용 통계가 없습니다.'),
      );
    }
    async function changeSettings(path, body, message) {
      const controls = [...editor.querySelectorAll('input, select, button')].map((node) => [
        node,
        node.disabled,
      ]);
      for (const [node] of controls) node.disabled = true;
      status.textContent = '검색 설정을 적용하고 있습니다…';
      try {
        await api(path, {
          method: 'POST',
          headers: { 'X-Hub-Revision': response.revision },
          body: JSON.stringify(body),
        });
        if (scope !== activeProfile) return;
        discardDraft('catalog-settings');
        catalogSearch?.reset();
        await load();
        showNotice(message);
      } catch (error) {
        if (scope !== activeProfile || !editor.isConnected) return;
        status.textContent = error.message?.includes('변경 취소·다시 읽기')
          ? error.message
          : '변경을 적용하지 못했습니다. 입력을 확인하고 다시 시도하세요.';
        throw error;
      } finally {
        for (const [node, disabled] of controls) node.disabled = disabled;
      }
    }
    const save = button(
      '검색 설정 저장',
      () =>
        run(
          () =>
            changeSettings(
              '/api/v1/catalog/settings',
              {
                exposure: draft.exposure,
                disabled: draft.disabled,
                sources: draft.sources,
                category_overrides: draft.category_overrides,
                usage_enabled: draft.usage_enabled,
              },
              '검색 설정을 저장했습니다. 새 MCP 도구 목록은 클라이언트에서 다시 조회해야 할 수 있습니다.',
            ),
          save,
        ),
      'primary',
    );
    const reset = button(
      '이 범위의 검색 설정 초기화',
      () =>
        run(
          () =>
            changeSettings(
              '/api/v1/catalog/reset',
              {},
              '검색 설정을 기본값으로 초기화했습니다. 출처 원본 파일과 MCP 등록·인증은 유지됩니다.',
            ),
          reset,
        ),
      'quiet',
    );
    const deleteUsage = button(
      '로컬 통계 삭제',
      () =>
        run(async () => {
          await api('/api/v1/catalog/usage/reset', { method: 'POST', body: '{}' });
          if (scope === activeProfile) {
            await showUsage();
            showNotice('이 범위의 집계 통계를 삭제했습니다.');
          }
        }, deleteUsage),
      'quiet small',
    );
    editor.replaceChildren(
      el(
        'p',
        { class: 'notice' },
        'Hub의 검색·조회·도구 목록에 적용됩니다. 호출 권한·OS 격리는 별도입니다. 설치된 native 스킬은 스킬 라이브러리 → 설치 관리에서 따로 제거하세요.',
      ),
      el(
        'section',
        { class: 'section' },
        el('h2', {}, '묶음으로 선택'),
        el(
          'p',
          { class: 'muted' },
          '사용하지 않을 묶음의 체크를 해제하세요. 다른 묶음에 속해 있어도 제외한 묶음이 우선합니다.',
        ),
        categoryChoices,
        el(
          'details',
          { 'data-disclosure': 'builtin-design-selection' },
          el('summary', {}, '회사 디자인과 기본 지침 구분하기'),
          el(
            'p',
            { class: 'muted' },
            '회사·개인 출처를 유지하면서 기본 제공 디자인 스킬만 일괄 선택합니다. 전체 묶음·출처의 제외 설정이 우선합니다.',
          ),
          el(
            'div',
            { class: 'form-actions' },
            button('기본 디자인 지침만 제외', () => selectBuiltinDesign(false), 'small'),
            button(
              '기본 디자인 지침 개별 선택 복원',
              () => selectBuiltinDesign(true),
              'quiet small',
            ),
          ),
        ),
      ),
      el(
        'section',
        { class: 'section' },
        el('h2', {}, '스킬 출처'),
        ...(inventory.warnings || []).map((message) => el('p', { class: 'notice' }, message)),
        sourceRows,
        sourceForm,
      ),
      el(
        'details',
        { class: 'section', 'data-disclosure': 'catalog-skill-choices' },
        el('summary', {}, '스킬별 검색과 묶음'),
        itemChoices('skill', inventory.skills || []),
      ),
      el(
        'details',
        { class: 'section', 'data-disclosure': 'catalog-server-choices' },
        el('summary', {}, 'MCP별 검색과 묶음'),
        el(
          'p',
          { class: 'muted' },
          'MCP 검색을 끄면 해당 서버와 연결된 도구·원격 스킬을 검색 목록에서 제외합니다. 서버 프로세스 중지나 호출 차단은 별도 설정입니다.',
        ),
        itemChoices('server', inventory.servers || []),
      ),
      el(
        'section',
        { class: 'section' },
        el('h2', {}, '클라이언트 도구 목록'),
        el('label', {}, '노출 방식', exposure),
        el(
          'p',
          { class: 'muted' },
          '검색 중심은 일반 도구를 검색·상세 조회 후 사용하고 Apps·Tasks에 필요한 도구 정의만 직접 제공합니다. stdio와 HTTP에 같은 정책을 적용합니다.',
        ),
      ),
      el(
        'section',
        { class: 'section' },
        el('h2', {}, '사용 통계'),
        usageChoice,
        el(
          'p',
          { class: 'muted' },
          '집계는 이 컴퓨터의 현재 범위에만 저장합니다. 수집을 꺼도 기존 집계는 보존 기간까지 남으며 직접 삭제할 수 있습니다.',
        ),
        usageArea,
        deleteUsage,
      ),
      status,
      el('div', { class: 'form-actions catalog-settings-actions' }, save, reset),
    );
    if (document.activeElement === editor) editor.scrollIntoView({ block: 'start' });
    run(showUsage);
  });
}
function matchingSkills() {
  const query = searchQuery.trim().toLowerCase();
  return [...state.skills, ...(remoteSkill ? [remoteSkill] : [])].filter((skill) => {
    const { label, summary, aliases = '' } = skillCopy(skill);
    return `${label} ${summary} ${aliases} ${skill.name} ${skill.description}`
      .toLowerCase()
      .includes(query);
  });
}
function openSkill(name) {
  selectedSkill = '';
  searchQuery = '';
  navigate('skills');
  showSkill(name);
}
function closeSkill() {
  ++skillCounter;
  selectedSkill = '';
  selectedPath = 'SKILL.md';
  const detail = $('#skill-detail');
  detail.hidden = true;
  detail.replaceChildren();
  const selected = $('.skill-button[aria-pressed="true"]');
  selected?.setAttribute('aria-pressed', 'false');
  const target = selected || $('#skill-search');
  target.focus({ preventScroll: true });
  target.scrollIntoView({ block: 'nearest' });
}
function renderSkills() {
  const input = el('input', {
    type: 'search',
    id: 'skill-search',
    placeholder: '이름이나 작업 내용으로 스킬 검색',
    'aria-label': '스킬 검색',
    value: searchQuery,
    onInput: (event) => {
      searchQuery = event.target.value;
      clearTimeout(searchTimer);
      searchTimer = setTimeout(renderSkillList, 150);
    },
  });
  const searchIcon = el('span', { 'aria-hidden': 'true', class: 'search-glyph' }, '⌕');
  replacePage(
    title(
      '스킬 라이브러리',
      '작업에 맞는 지침을 선택하세요.',
      button('설치 관리', openSkillManager),
    ),
    el('div', { id: 'skill-manager', hidden: true, 'data-preserve': 'skill-manager' }),
    el('div', { class: 'search-wrap' }, searchIcon, input),
    el(
      'div',
      { class: 'skill-layout' },
      el('div', { class: 'skill-list', id: 'skill-list' }),
      el('section', { class: 'detail', id: 'skill-detail', 'aria-label': '스킬 상세' }),
    ),
  );
  renderSkillList();
  if (
    selectedSkill &&
    [...state.skills, ...(remoteSkill ? [remoteSkill] : [])].some((s) => s.name === selectedSkill)
  )
    showSkill(selectedSkill, selectedPath, null);
  else $('#skill-detail').hidden = true;
}
function renderSkillList() {
  const list = $('#skill-list');
  if (!list) return;
  const skills = matchingSkills();
  list.replaceChildren(
    ...(skills.length
      ? skills.map((skill) =>
          el(
            'button',
            {
              type: 'button',
              class: 'skill-button',
              value: skill.name,
              'aria-pressed': String(selectedSkill === skill.name),
              onClick: () => showSkill(skill.name),
            },
            el(
              'div',
              { class: 'item-title' },
              el('strong', {}, skillCopy(skill).label),
              badge(skill.server ? '원격 스킬' : `${skill.files?.length || 1}개 문서`),
            ),
            el('p', { class: 'description-preview' }, skillCopy(skill).summary),
            el('small', { class: 'skill-id' }, skill.name),
          ),
        )
      : [empty('검색 결과가 없습니다', '다른 이름이나 작업 내용으로 검색해보세요.')]),
  );
}
async function showSkill(name, path = 'SKILL.md', focus = 'heading') {
  selectedSkill = name;
  selectedPath = path;
  for (const node of page.querySelectorAll('.skill-button')) {
    node.setAttribute('aria-pressed', String(node.value === name));
  }
  const id = ++skillCounter;
  const detail = $('#skill-detail');
  if (!detail) return;
  detail.hidden = false;
  const skill = [...state.skills, ...(remoteSkill ? [remoteSkill] : [])].find(
    (s) => s.name === name,
  );
  const files = (skill?.files || ['SKILL.md'])
    .map((file) => (typeof file === 'string' ? file : file.path))
    .filter(Boolean);
  if (!files.includes(path)) files.unshift(path);
  const select = el(
    'select',
    {
      'aria-label': '참조 문서 선택',
      onChange: (event) => showSkill(name, event.target.value, 'select'),
    },
    files.map((file) => el('option', { value: file }, file)),
  );
  select.value = path;
  const heading = el(
    'strong',
    { id: 'skill-heading', tabindex: '-1' },
    skillCopy(skill || { name }).label,
  );
  detail.replaceChildren(
    el('div', { class: 'detail-header' }, heading, button('목록으로', closeSkill, 'small'), select),
    el(
      'div',
      { class: 'detail-body', id: 'skill-content', tabindex: '0' },
      el('div', { class: 'loading-line' }),
    ),
  );
  const target = focus === 'select' ? select : heading;
  if (focus) target.focus();
  try {
    const data = await api(
      `/api/v1/skills/${encodeURIComponent(name)}?path=${encodeURIComponent(path)}`,
    );
    if (id === skillCounter && $('#skill-content')) {
      if (data.blob) {
        const download = button(
          '파일 내려받기',
          () => {
            const bytes = Uint8Array.from(atob(data.blob), (char) => char.charCodeAt(0));
            const url = URL.createObjectURL(
              new Blob([bytes], { type: data.mimeType || 'application/octet-stream' }),
            );
            const link = el('a', { href: url, download: path.split('/').pop() });
            link.click();
            setTimeout(() => URL.revokeObjectURL(url), 1000);
          },
          'small',
        );
        $('#skill-content').replaceChildren(
          el('p', {}, `바이너리 참조 파일 · ${data.mimeType || 'application/octet-stream'}`),
          download,
        );
      } else {
        const content = data.content ?? '빈 문서입니다.';
        const metadata =
          path === 'SKILL.md' && content.match(/^---\r?\n([\s\S]*?)\r?\n---(?:\r?\n|$)/);
        const body = metadata ? content.slice(metadata[0].length).trimStart() : content;
        $('#skill-content').replaceChildren(
          ...[
            metadata
              ? el(
                  'details',
                  { class: 'document-meta' },
                  el('summary', {}, '스킬 정보'),
                  el('pre', {}, metadata[1]),
                )
              : null,
            documentView(body, name, path, files),
          ].filter(Boolean),
        );
      }
    }
  } catch (error) {
    if (id === skillCounter && $('#skill-content'))
      $('#skill-content').replaceChildren(el('p', { class: 'connection-error' }, error.message));
  }
  if (document.activeElement === target) detail.scrollIntoView({ block: 'nearest' });
}
function documentView(body, name, path, files) {
  const content = el('div', { class: 'document-view' });
  const raw = el('pre', { class: 'document-body', hidden: true }, body);
  const formatted = window.JoongiMarkdown.render(body, {
    reference: (target) => {
      const parts = path.split('/').slice(0, -1);
      for (const part of target.split('#')[0].split('/')) {
        if (part === '..') {
          if (!parts.length) return;
          parts.pop();
        } else if (part && part !== '.') parts.push(part);
      }
      const next = parts.join('/');
      if (files.includes(next)) showSkill(name, next);
      else showNotice('스킬에 포함된 참조 문서만 열 수 있습니다.', true);
    },
  });
  const toggle = button(
    '원문 보기',
    () => {
      raw.hidden = !raw.hidden;
      formatted.hidden = !raw.hidden;
      toggle.textContent = raw.hidden ? '원문 보기' : '읽기 보기';
      toggle.setAttribute('aria-pressed', String(!raw.hidden));
    },
    'quiet small',
  );
  toggle.setAttribute('aria-pressed', 'false');
  content.append(el('div', { class: 'document-toolbar' }, toggle), formatted, raw);
  return content;
}
function field(label, name, control, hint = '', full = false) {
  control.id = name;
  control.name = name;
  return el(
    'div',
    { class: `form-field${full ? ' full' : ''}` },
    el('label', { for: name }, label),
    control,
    hint ? el('small', {}, hint) : null,
  );
}
function renderConnections() {
  replacePage(
    title(
      'MCP 연결',
      state.servers.length
        ? '등록 서버 ' + state.servers.length + '개 · 서버별로 연결을 확인하고 도구를 실행하세요.'
        : '추천 서비스로 시작하거나 직접 서버를 등록하세요.',
      button('+ MCP 등록', openConnectionForm, 'primary'),
    ),
    preserveEditor(el('div', { id: 'connection-form', hidden: true }), 'new-connection'),
    el(
      'div',
      { class: 'connection-stack' },
      el('div', { id: 'pending-approvals' }),
      state.auth_cleanup_pending
        ? el(
            'section',
            { class: 'section' },
            el('h2', {}, '이전 인증정보 정리'),
            el(
              'p',
              {},
              `OS 키링에 삭제를 마치지 못한 항목이 ${state.auth_cleanup_pending}개 있습니다. 현재 연결에는 사용하지 않습니다. 키링을 잠금 해제한 뒤 다시 시도하세요.`,
            ),
            button(
              '이전 인증정보 정리 재시도',
              () =>
                run(async () => {
                  const result = await api('/api/v1/auth/cleanup', { method: 'POST', body: '{}' });
                  await load();
                  showNotice(
                    result.pending
                      ? `${result.pending}개를 지우지 못했습니다. 키링을 확인하세요.`
                      : '이전 인증정보를 정리했습니다.',
                    Boolean(result.pending),
                  );
                }),
              'small',
            ),
          )
        : null,
      recommendedConnections(),
      el('div', { id: 'connections-list' }),
      el('div', { id: 'call-area' }),
      connectionTransfer(),
      el('div', { id: 'approval-history' }),
    ),
  );
  placeApprovals();
  const list = $('#connections-list');
  if (!state.servers.length)
    list.replaceChildren(
      empty(
        '이 저장소에 등록된 MCP가 없습니다',
        `이전에 등록했다면 저장 경로가 같은지 확인하세요. 현재: ${state.storage?.state_dir || '연결 설정에서 확인'} · stdio와 HTTP는 같은 저장 경로에서 목록을 공유합니다.`,
        button('서버 등록하기', openConnectionForm),
      ),
    );
  else list.replaceChildren(...state.servers.map(connection));
  if (
    activeCall &&
    !state.servers.some(
      (s) =>
        s.id === activeCall.server.id &&
        s.connection_revision === activeCall.server.connection_revision,
    )
  )
    activeCall = null;
  if (activeCall) renderCallPanel(activeCall);
}

const recommendedMcps = [
  {
    id: 'notion',
    name: 'Notion',
    url: 'https://mcp.notion.com/mcp',
    auth: 'oauth',
    authentication: 'Notion 계정으로 로그인',
    description: '워크스페이스의 페이지와 데이터베이스',
    docs: 'https://developers.notion.com/guides/mcp/build-mcp-client',
  },
  {
    id: 'github',
    name: 'GitHub',
    url: 'https://api.githubcopilot.com/mcp/',
    auth: 'bearer',
    authentication: 'GitHub Personal Access Token 필요',
    description: '저장소, 이슈, Pull Request',
    docs: 'https://github.com/github/github-mcp-server/blob/main/docs/remote-server.md',
  },
];
function recommendedConnections() {
  const panel = el(
    'details',
    { class: 'connection-settings', 'data-disclosure': 'recommended-connections' },
    el('summary', {}, '추천 MCP'),
  );
  for (const preset of recommendedMcps) {
    const registered = state.servers.some(
      (server) => server.url?.replace(/\/$/, '') === preset.url.replace(/\/$/, ''),
    );
    const idTaken = state.servers.some((server) => server.id === preset.id);
    const prepare = button('등록 준비', () => openConnectionForm(null, preset), 'small');
    prepare.setAttribute('aria-label', `${preset.name} 등록 준비`);
    panel.append(
      el(
        'div',
        { class: 'tool-row' },
        el(
          'div',
          {},
          el('strong', {}, preset.name),
          el('p', {}, `${preset.description} · ${preset.authentication}`),
          el(
            'a',
            { href: preset.docs, target: '_blank', rel: 'noopener noreferrer' },
            '공식 연결 안내',
          ),
        ),
        registered ? badge('등록됨') : idTaken ? badge('같은 ID 사용 중') : prepare,
      ),
    );
  }
  return panel;
}

function connectionTransfer() {
  const profile = activeProfile;
  const path = '/api/v1/servers';
  const headers = { 'X-Hub-Profile': profile };
  const file = el('input', {
    type: 'file',
    accept: '.json,application/json',
    'aria-label': '가져올 MCP 설정 파일',
    hidden: true,
  });
  const fileName = el('p', { class: 'muted', 'aria-live': 'polite' });
  const preview = el('div', { 'aria-live': 'polite' });
  const panel = preserveEditor(
    el(
      'details',
      { class: 'connection-settings', 'data-disclosure': 'connection-transfer' },
      el('summary', {}, 'MCP 설정 옮기기'),
    ),
    'connection-transfer',
  );
  const download = button(
    '설정 내보내기',
    () =>
      run(async () => {
        const result = await api(`${path}/export`, { headers });
        if (profile !== activeProfile) return;
        if (!result.file.servers.length) {
          showNotice('내보낼 수 있는 원격 HTTPS 연결이 없습니다.');
          return;
        }
        const url = URL.createObjectURL(
          new Blob([JSON.stringify(result.file, null, 2) + '\n'], { type: 'application/json' }),
        );
        const link = el('a', { href: url, download: `joongi-mcp-${profile}.json` });
        panel.append(link);
        link.click();
        link.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        showNotice(
          `연결 설정 ${result.file.servers.length}개를 내보냈습니다.${result.omitted ? ` 옮길 수 없는 항목 ${result.omitted}개를 제외했습니다.` : ''}`,
        );
      }, download),
    'small',
  );
  file.addEventListener('change', () => {
    preview.replaceChildren();
    const chosen = file.files[0];
    fileName.textContent = chosen?.name || '';
    if (!chosen) return;
    panel.dataset.dirty = 'true';
    run(async () => {
      if (chosen.size > 2 * 1024 * 1024)
        throw new Error('설정 파일은 2 MiB까지 선택할 수 있습니다.');
      let doc;
      try {
        doc = JSON.parse(await chosen.text());
      } catch {
        throw new Error('JSON 설정 파일을 선택하세요.');
      }
      if (file.files[0] !== chosen || profile !== activeProfile) return;
      const result = await api(`${path}/import/preview`, {
        method: 'POST',
        headers,
        body: JSON.stringify(doc),
      });
      if (file.files[0] !== chosen || profile !== activeProfile) return;
      const existing = new Set(state.servers.map((server) => server.id));
      const selected = [];
      const rows = result.servers.map((item) => {
        const duplicate = existing.has(item.id);
        const checkbox = el('input', { type: 'checkbox' });
        checkbox.disabled = duplicate;
        checkbox.checked = !duplicate;
        selected.push({ checkbox, item });
        return el(
          'div',
          { class: 'connection-transfer-row' },
          el(
            'label',
            { class: 'checkbox-label' },
            checkbox,
            `${item.name || item.id} (${item.id})${duplicate ? ' · 이 ID는 이미 사용 중' : ''}`,
          ),
          el('p', { class: 'mono' }, `${item.url} · ${item.auth}`),
        );
      });
      const apply = button(
        '선택한 연결 가져오기',
        () =>
          run(async () => {
            if (file.files[0] !== chosen || profile !== activeProfile) return;
            const servers = selected
              .filter((row) => row.checkbox.checked && !row.checkbox.disabled)
              .map((row) => row.item);
            if (!servers.length) throw new Error('가져올 연결을 선택하세요.');
            const saved = await api(`${path}/import`, {
              method: 'POST',
              headers,
              body: JSON.stringify({ schema: 1, servers }),
            });
            if (profile !== activeProfile) return;
            discardDraft('connection-transfer');
            await load();
            showNotice(
              `${saved.added.length}개를 연결이 꺼진 상태로 추가했습니다.${saved.skipped.length ? ` 기존 ID 또는 출처와 겹친 ${saved.skipped.length}개는 건너뛰었습니다.` : ''}`,
            );
          }, apply),
        'primary small',
      );
      const update = () => {
        apply.disabled = !selected.some((row) => row.checkbox.checked && !row.checkbox.disabled);
      };
      rows.forEach((row) => row.addEventListener('change', update));
      update();
      preview.replaceChildren(
        el('p', {}, `${result.count}개 연결을 확인했습니다. 주소와 인증 방식을 검토하세요.`),
        ...rows,
        apply,
      );
    });
  });
  panel.append(
    el(
      'p',
      {},
      '현재 범위의 HTTPS 연결을 옮깁니다. 토큰, 호출 허용, 로컬 명령은 파일에서 제외합니다.',
    ),
    el(
      'div',
      { class: 'form-actions' },
      download,
      button('설정 파일 선택', () => file.click(), 'small'),
    ),
    file,
    fileName,
    preview,
  );
  return panel;
}
async function refreshApprovalPanel() {
  const profile = activeProfile,
    generation = ++permissionGeneration;
  const [approvals, permissions] = await Promise.all([
    api('/api/v1/approvals'),
    api('/api/v1/permissions'),
  ]);
  if (
    profile !== activeProfile ||
    generation !== permissionGeneration ||
    currentView !== 'connections'
  )
    return;
  if (
    JSON.stringify(state.approvals) === JSON.stringify(approvals) &&
    JSON.stringify(state.permissions) === JSON.stringify(permissions)
  )
    return;
  state.approvals = approvals;
  state.permissions = permissions;
  placeApprovals();
}
function placeApprovals() {
  const pending = $('#pending-approvals');
  const history = $('#approval-history');
  if (!pending || !history) return;
  const target = state.approvals?.length ? pending : history;
  const other = target === pending ? history : pending;
  other.replaceChildren();
  other.hidden = true;
  target.hidden = false;
  target.replaceChildren(approvalPanel());
}
function changeReview(row) {
  const decide = (approve) =>
    run(async () => {
      const result = await api('/api/v1/approvals/' + encodeURIComponent(row.id), {
        method: 'POST',
        body: JSON.stringify({ approve }),
      });
      await load();
      showNotice(
        result.status === 'registered'
          ? '서버를 등록했습니다. 로그인과 도구 실행은 별도로 요청하세요.'
          : result.status === 'applied'
            ? '스킬 변경을 적용했습니다.'
            : '요청을 거절했습니다.',
      );
    });
  return el(
    'section',
    { class: 'form-panel' },
    el('h3', {}, row.tool + ' · ' + row.server),
    el(
      'p',
      { class: 'muted' },
      new Date(row.expires_at * 1000).toLocaleTimeString('ko-KR') + '까지 검토할 수 있습니다.',
    ),
    ...Object.entries(row.arguments).map(([label, value]) =>
      el(
        'div',
        {},
        el('strong', {}, label),
        ...(Array.isArray(value) ? value : [value]).map((line) =>
          el('p', { class: 'review-detail' }, String(line)),
        ),
      ),
    ),
    el(
      'div',
      { class: 'form-actions' },
      button('거절', () => decide(false), 'quiet small'),
      button('승인하고 적용', () => decide(true), 'primary small'),
    ),
  );
}
function approvalPanel() {
  const rows = state.approvals || [];
  const grants = state.permissions || [];
  return el(
    'section',
    {
      class: 'section approval-panel' + (rows.length ? ' has-requests' : ''),
      'aria-label': '도구 호출 승인',
    },
    el('h2', {}, '도구 호출 승인'),
    rows.length
      ? el(
          'p',
          {},
          '승인하면 표시된 변경만 적용합니다. 반복 조회는 같은 세션과 인수에만 허용됩니다.',
        )
      : null,
    button('승인 요청 새로고침', () => run(refreshApprovalPanel), 'small'),
    ...(rows.length
      ? rows.map((row) =>
          row.managed
            ? changeReview(row)
            : el(
                'section',
                { class: 'form-panel' },
                el('h3', {}, `${row.server} · ${row.tool}`),
                el(
                  'p',
                  { class: 'review-detail' },
                  (row.review?.endpoint || row.review?.transport || '연결 정보 없음') +
                    ' · 서비스 요금 확인 필요',
                ),
                el(
                  'p',
                  {},
                  row.status === 'approved'
                    ? row.task_id
                      ? '승인됨 · 기존 작업이 계속됩니다.'
                      : '승인됨 · 직접 실행했다면 같은 인수로 한 번만 다시 실행하세요. 에이전트가 요청했다면 원래 대화에서 확인하세요.'
                    : '검토 대기 · 5분 후 만료',
                ),
                el(
                  'details',
                  {},
                  el('summary', {}, '실행할 인수와 이어가기 입력'),
                  el(
                    'pre',
                    {},
                    JSON.stringify(
                      { arguments: row.arguments, continuation: row.continuation },
                      null,
                      2,
                    ),
                  ),
                ),
                row.status === 'pending' ? approvalControls(row) : null,
              ),
        )
      : [
          el(
            'p',
            {},
            '검토할 호출이 없습니다. 원격 도구를 실행하면 필요한 승인 요청이 여기에 표시됩니다.',
          ),
        ]),
    el('h3', {}, '반복 허용 내역'),
    grants.some((g) => g.remaining == null)
      ? el('p', {}, '횟수 제한이 없는 이전 허용은 관리자 직접 실행에만 적용합니다.')
      : null,
    ...(grants.length
      ? grants.map((grant) =>
          el(
            'div',
            { class: 'form-panel' },
            el('strong', {}, `${grant.server} · ${grant.tool}`),
            el(
              'p',
              {},
              grant.remaining != null
                ? '같은 조회 · ' +
                    grant.remaining +
                    '회 남음 · ' +
                    new Date(grant.expires_at * 1000).toLocaleString() +
                    ' 만료'
                : grant.scope === 'auto'
                  ? '자동 읽기 · 계정이나 도구 정의가 바뀌면 재검토'
                  : grant.scope === 'always'
                    ? '항상 허용 · 직접 취소할 때까지'
                    : `1시간 허용 · ${new Date(grant.expires_at * 1000).toLocaleString()} 만료`,
            ),
            button(
              '허용 취소',
              () =>
                run(async () => {
                  await api(`/api/v1/permissions/${encodeURIComponent(grant.id)}`, {
                    method: 'DELETE',
                  });
                  await load();
                  showNotice('반복 허용을 취소했습니다. 이후 호출은 다시 확인합니다.');
                }),
              'quiet small',
            ),
          ),
        )
      : [el('p', {}, '반복 허용한 도구가 없습니다.')]),
  );
}
function approvalControls(row) {
  const scope = el(
    'select',
    { 'aria-label': `${row.server} ${row.tool} 허용 범위` },
    el('option', { value: 'once' }, '이번 호출만'),
    ...(row.repeatable
      ? [
          el('option', { value: 'session' }, '같은 조회 · 세션 동안 최대 20회'),
          el('option', { value: 'exact_hour' }, '같은 조회 · 1시간 최대 20회'),
        ]
      : []),
  );
  const decide = (approve) =>
    run(async () => {
      await api(`/api/v1/approvals/${encodeURIComponent(row.id)}`, {
        method: 'POST',
        body: JSON.stringify({ approve, scope: approve ? scope.value : 'once' }),
      });
      await refreshApprovalPanel();
    });
  const allow = button('이 호출 한 번 승인', () => decide(true), 'primary small');
  scope.addEventListener('change', () => {
    allow.textContent = {
      once: '이 호출 한 번 승인',
      session: '세션 동안 같은 조회 허용',
      exact_hour: '1시간 같은 조회 허용',
    }[scope.value];
  });
  return el(
    'div',
    { class: 'form-actions' },
    scope,
    allow,
    button('거절', () => decide(false), 'quiet small'),
  );
}
function connectionHeaders(server, profile) {
  if (profile !== activeProfile || !server.connection_revision)
    throw new Error('작업 범위와 연결 정보를 다시 확인하세요.');
  return { 'X-Hub-Profile': profile, 'X-Hub-Revision': server.connection_revision };
}
function discardSection(identity, label) {
  return button(
    label + ' 수정 취소',
    () =>
      run(async () => {
        discardDraft(identity);
        await load();
        showNotice('수정 중인 내용을 지우고 최신 설정을 불러왔습니다.');
      }),
    'quiet small',
  );
}
function saveServerSection(server, profile, section, value) {
  if (profile !== activeProfile) throw new Error('현재 프로젝트를 다시 확인하세요.');
  return api(`/api/v1/servers/${encodeURIComponent(server.id)}/settings`, {
    method: 'POST',
    headers: { 'X-Hub-Profile': profile },
    body: JSON.stringify({ section, value, revision: server.section_revisions[section] }),
  });
}
function connection(server) {
  const probe = button(
    '연결 확인',
    async () =>
      run(async () => {
        showNotice(`${server.name || server.id}에서 도구를 확인하고 있습니다.`);
        await api(`/api/v1/servers/${encodeURIComponent(server.id)}/probe`, {
          method: 'POST',
          headers: { 'X-Hub-Profile': profile, 'X-Hub-Revision': server.probe_revision },
          body: '{}',
        });
        if (profile !== activeProfile) return;
        await load();
        showNotice('연결 정보를 갱신했습니다.');
      }, probe),
    'small',
  );
  const profile = activeProfile;
  const enable = button(
    '연결 켜기',
    () =>
      run(async () => {
        await api(`/api/v1/servers/${encodeURIComponent(server.id)}/enable`, {
          method: 'POST',
          headers: connectionHeaders(server, profile),
          body: '{}',
        });
        if (profile !== activeProfile) return;
        await load();
        showNotice('연결을 켰습니다. 인증을 설정한 뒤 연결 확인을 누르세요.');
      }, enable),
    'small',
  );
  const remove = button(
    '제거',
    async () => {
      const row = remove.closest('.connection');
      const confirmation = el(
        'div',
        { class: 'notice mt-4' },
        el(
          'p',
          {},
          `${server.name || server.id} 연결을 제거할까요? 서버 프로그램 자체는 삭제하지 않습니다.`,
        ),
        el(
          'div',
          { class: 'form-actions' },
          button(
            '연결 제거',
            () =>
              run(async () => {
                await api(`/api/v1/servers/${encodeURIComponent(server.id)}`, {
                  method: 'DELETE',
                  headers: connectionHeaders(server, profile),
                });
                if (profile !== activeProfile) return;
                discardDraft(`auth:${server.id}`);
                discardDraft(`tool-policy:${server.id}`);
                activeCall = null;
                await load();
                showNotice('연결을 제거했습니다.');
              }),
            'danger',
          ),
          button('취소', () => confirmation.remove()),
        ),
      );
      remove.disabled = true;
      row.append(confirmation);
      confirmation.querySelector('button:last-child').addEventListener('click', () => {
        remove.disabled = false;
      });
    },
    'small quiet danger',
  );
  const tools = server.tools || [];
  const configuration =
    server.transport === 'http' ? server.url : [server.command, ...(server.args || [])].join(' ');
  const policyIdentity = `tool-policy:${server.id}`;
  const settings = preserveEditor(
    el(
      'details',
      { class: 'connection-settings', 'data-disclosure': `settings:${server.id}` },
      el('summary', {}, '연결 설정'),
      el('pre', {}, configuration),
      el(
        'p',
        { class: 'mono' },
        `규격 ${server.protocol_version === 'auto' ? '자동 감지' : server.protocol_version || '자동 감지'}${server.negotiated_protocol ? ' · 연결 ' + server.negotiated_protocol : ''}`,
      ),
    ),
    policyIdentity,
  );
  if (server.transport === 'stdio') {
    const browser = server.sandbox?.backend === 'first-party-browser';
    const personal = server.sandbox?.backend === 'first-party-edge';
    if (personal) {
      settings.append(
        el('p', { class: 'notice' }, '개인 Windows Edge · 기존 로그인 공유 · OS 샌드박스 없음'),
        el(
          'p',
          {},
          '공식 확장으로 새 탭 그룹을 백그라운드에서 조작합니다. 연결 승인 때 기존 탭을 선택하지 마세요. 사이트 확인은 네트워크 방화벽이 아닙니다.',
        ),
        el(
          'details',
          {},
          el('summary', {}, '준비한 연결과 권한 경계'),
          el(
            'p',
            {},
            '쿠키 조회·임의 코드·파일 업로드 도구는 제공하지 않습니다. 페이지 내용·화면·계정으로 가능한 동작은 에이전트에 전달될 수 있습니다. 연결 승인·로그인·팝업은 포커스를 바꿀 수 있습니다. 프로필·사이트 변경은 CLI에서 새로 준비합니다.',
          ),
          el(
            'pre',
            {},
            JSON.stringify(
              {
                connection: server.sandbox.edge_connection,
                fingerprint: server.sandbox.edge_fingerprint,
              },
              null,
              2,
            ),
          ),
        ),
      );
    } else {
      settings.append(
        el(
          'p',
          {},
          browser
            ? `실행 격리: Playwright 전용 컨테이너 · 허용 HTTPS 중계 · 화면 ${server.sandbox.browser_display || 'headless'}`
            : `실행 격리: ${server.sandbox?.backend || 'auto'} · 네트워크 차단 · 격리 없는 실행 거절`,
        ),
        el(
          'details',
          {},
          el('summary', {}, browser ? '브라우저 허용 사이트와 경계' : '파일 접근 범위'),
          el(
            'pre',
            {},
            JSON.stringify(
              browser
                ? {
                    origins: server.sandbox.browser_origins,
                    shared_personal_files: false,
                    display_trust:
                      server.sandbox.browser_display === 'wayland'
                        ? 'Wayland 화면 서비스·클립보드 신뢰 범위 추가'
                        : '호스트 화면 공유 없음',
                  }
                : {
                    read: server.sandbox?.read || [],
                    write: server.sandbox?.write || [],
                    mounts: server.sandbox?.mounts,
                    process_backend: server.sandbox?.process_backend,
                  },
              null,
              2,
            ),
          ),
        ),
      );
    }
  }
  const allowed = el('textarea', {
    rows: '3',
    'aria-label': `${server.name || server.id} 허용 도구`,
    value: (server.policy?.allowed_tools || []).join('\n'),
    placeholder: '신뢰한 읽기 도구 이름을 한 줄에 하나씩',
  });
  const denied = el('textarea', {
    rows: '2',
    'aria-label': `${server.name || server.id} 차단 도구`,
    value: (server.policy?.denied_tools || []).join('\n'),
  });
  if (['first-party-browser', 'first-party-edge'].includes(server.sandbox?.backend)) {
    allowed.disabled = true;
    allowed.placeholder = '브라우저 호출은 승인함에서 검토합니다.';
  }
  if (server.auto_reads?.length) {
    settings.append(
      el(
        'p',
        { class: 'hint' },
        '에이전트가 요청한 읽기 도구는 승인함에서 확인하세요. 같은 세션에서 같은 인수로 조회할 때만 최대 20회까지 허용할 수 있습니다.',
      ),
    );
  }
  const savePolicy = button(
    '도구 정책 저장',
    () =>
      run(async () => {
        await saveServerSection(server, profile, 'policy', {
          allowed_tools: allowed.value.split(/\s+/).filter(Boolean),
          denied_tools: denied.value.split(/\s+/).filter(Boolean),
        });
        if (profile !== activeProfile) return;
        discardDraft(policyIdentity);
        await load();
        showNotice('도구 정책을 저장했습니다.');
      }),
    'small',
  );
  if (server.inherited) {
    allowed.disabled = denied.disabled = savePolicy.disabled = true;
    settings.append(
      el(
        'p',
        { class: 'notice' },
        '연결 방식과 도구 정책은 공용 범위에서 수정합니다. 이 프로젝트에서만 제외하려면 프로젝트 편집에서 공용 MCP 선택을 해제하세요. 로그인과 개별 호출 승인은 프로젝트별로 관리합니다.',
      ),
    );
  }
  settings.append(
    el(
      'p',
      {},
      '차단 목록은 모든 호출에 적용됩니다. 아래 허용 목록은 관리자가 직접 실행할 때만 적용합니다. 에이전트는 별도 승인이 필요합니다. *는 모든 도구를 뜻합니다.',
    ),
    el('label', {}, '관리자 직접 실행 허용', allowed),
    el('label', {}, '차단할 도구', denied),
    el(
      'div',
      { class: 'form-actions' },
      savePolicy,
      server.inherited ? null : discardSection(policyIdentity, '정책'),
    ),
  );
  return el(
    'section',
    { class: 'connection', 'data-connection': server.id, tabindex: '-1' },
    el(
      'div',
      { class: 'connection-head' },
      el(
        'div',
        {},
        el(
          'div',
          { class: 'item-title' },
          el('h2', {}, server.name || server.id),
          server.enabled === false ? badge('연결 꺼짐') : statusBadge(server),
          badge(server.transport || 'stdio'),
        ),
      ),
      el(
        'div',
        { class: 'connection-actions' },
        server.enabled === false ? (server.inherited ? null : enable) : probe,
        server.inherited ? badge('공용에서 선택') : remove,
      ),
    ),
    server.error
      ? el(
          'p',
          { class: 'connection-error' },
          typeof server.error === 'string' ? server.error : JSON.stringify(server.error),
        )
      : null,
    settings,
    authenticationPanel(server),
    tools.length ? serverTools(server, tools) : null,
  );
}
function serverTools(server, tools) {
  const disclosure = el(
    'details',
    { class: 'server-tools', 'data-server': server.id },
    el('summary', {}, `도구 ${tools.length}개`),
  );
  disclosure.open = expandedServers.has(server.id);
  disclosure.addEventListener('toggle', () => {
    if (disclosure.open) expandedServers.add(server.id);
    else expandedServers.delete(server.id);
  });
  const rows = el('div', { class: 'tool-list' });
  const draw = (query) => {
    toolQueries.set(server.id, query);
    const matches = tools.filter((tool) =>
      `${tool.name} ${tool.description || ''}`.toLowerCase().includes(query.toLowerCase()),
    );
    rows.replaceChildren(
      ...matches.map((tool) =>
        el(
          'div',
          { class: 'tool-row' },
          el(
            'div',
            {},
            el('code', {}, tool.name),
            el('p', { class: 'description-preview' }, shortDescription(tool.description)),
          ),
          tool._meta?.ui?.visibility && !tool._meta.ui.visibility.includes('model')
            ? badge('App 전용')
            : button('실행', () => renderCallPanel({ server, tool }), 'small'),
        ),
      ),
    );
    if (!matches.length) rows.append(el('p', { class: 'muted' }, '일치하는 도구가 없습니다.'));
  };
  const input = el('input', {
    type: 'search',
    placeholder: '도구 검색',
    'aria-label': `${server.name || server.id} 도구 검색`,
    value: toolQueries.get(server.id) || '',
    onInput: (event) => draw(event.target.value),
  });
  draw(input.value);
  disclosure.append(input, rows);
  return disclosure;
}
function openConnectionForm(_event, preset) {
  const profile = activeProfile;
  const target = $('#connection-form');
  if (!target) return;
  target.hidden = false;
  target.dataset.dirty = 'true';
  if (target.children.length) {
    if (preset) showNotice('작성 중인 등록을 저장하거나 취소한 뒤 추천 MCP를 선택하세요.');
    $('#server-name').focus();
    return;
  }
  const transport = el(
    'select',
    {},
    el('option', { value: 'stdio' }, '로컬 프로세스 (stdio)'),
    el('option', { value: 'http' }, 'HTTP 서버'),
  );
  const stdioFields = el(
    'div',
    { class: 'form-field full form-grid', id: 'stdio-fields' },
    field(
      '실행 명령',
      'server-command',
      el('input', { placeholder: '예: uvx 또는 npx', autocomplete: 'off' }),
      '설치된 명령을 사용합니다. 셸과 외부 네트워크는 사용하지 않습니다.',
    ),
    field(
      '로컬 격리 방식',
      'server-isolation',
      el(
        'select',
        {},
        el('option', { value: 'auto' }, '자동 · 시스템에 맞춰 선택'),
        el('option', { value: 'landlock' }, 'Linux Landlock · Docker 없이 실행'),
        el('option', { value: 'docker-native' }, 'Docker · 설치된 명령 격리'),
      ),
      'Landlock은 지원되는 Linux 파일시스템에서만 사용하세요. WSL의 Windows 경로는 자동을 권장합니다.',
    ),
    field(
      '실행 인자',
      'server-args',
      el('input', { value: '[]', placeholder: '["package-name"]' }),
      'JSON 배열로 입력하세요.',
    ),
    field(
      '읽기 허용 경로 (선택)',
      'server-read',
      el('textarea', { rows: '2', placeholder: '/projects/example/src', spellcheck: 'false' }),
      '필요한 파일이나 폴더의 절대 경로만 한 줄에 하나씩 입력하세요.',
    ),
    field(
      '쓰기 허용 경로 (선택)',
      'server-write',
      el('textarea', { rows: '2', placeholder: '/projects/example/output', spellcheck: 'false' }),
      'MCP가 파일을 바꾸거나 지울 수 있습니다. 출력용 폴더만 지정하세요.',
    ),
  );
  const httpField = field(
    'MCP 주소',
    'server-url',
    el('input', { type: 'url', placeholder: 'http://127.0.0.1:3000/mcp' }),
    '실제로 사용하는 MCP 접속 주소를 입력하세요.',
    true,
  );
  const changeTransport = () => {
    stdioFields.hidden = transport.value !== 'stdio';
    httpField.hidden = transport.value !== 'http';
    for (const group of [stdioFields, httpField]) {
      for (const control of group.querySelectorAll('input,select,textarea'))
        control.disabled = group.hidden;
    }
  };
  changeTransport();
  transport.addEventListener('change', changeTransport);
  const submit = el('button', { type: 'submit', class: 'primary' }, '연결 등록');
  const form = el(
    'form',
    {
      class: 'form-panel',
      onSubmit: (event) => {
        event.preventDefault();
        run(async () => {
          const name = $('#server-name').value.trim();
          const id = $('#server-id').value.trim();
          const payload = {
            id,
            name,
            transport: transport.value,
            enabled: true,
            protocol_version: $('#server-version').value,
            policy: { allowed_tools: [], denied_tools: [] },
          };
          if (transport.value === 'stdio') {
            let args = [];
            try {
              args = JSON.parse($('#server-args').value);
            } catch {
              throw new Error('실행 인자는 JSON 배열로 입력하세요. 예: ["package-name"]');
            }
            if (!Array.isArray(args) || args.some((a) => typeof a !== 'string'))
              throw new Error('실행 인자는 문자열로 이루어진 JSON 배열이어야 합니다.');
            payload.command = $('#server-command').value.trim();
            payload.args = args;
            const paths = (id) =>
              $(id)
                .value.split(/\r?\n/)
                .map((p) => p.trim())
                .filter(Boolean);
            const backend = $('#server-isolation').value;
            const read = paths('#server-read'),
              write = paths('#server-write');
            if (backend !== 'auto' || read.length || write.length) {
              payload.sandbox = { backend };
              if (read.length) payload.sandbox.read = read;
              if (write.length) payload.sandbox.write = write;
            }
            if (!payload.command) throw new Error('실행 명령을 입력하세요.');
          } else {
            payload.url = $('#server-url').value.trim();
            if (!payload.url) throw new Error('MCP 주소를 입력하세요.');
          }
          if (preset && payload.url === preset.url) payload.auth = { type: preset.auth };
          await api('/api/v1/servers/new', {
            method: 'POST',
            headers: { 'X-Hub-Profile': profile },
            body: JSON.stringify(payload),
          });
          if (profile !== activeProfile) return;
          discardDraft('new-connection');
          await load();
          showNotice(
            preset
              ? '서버를 등록했습니다. 인증을 설정한 뒤 연결 확인을 누르세요.'
              : '서버를 등록했습니다. 연결 확인을 눌러 도구를 가져오세요.',
          );
        }, submit);
      },
    },
    el('h2', {}, '새 MCP 서버'),
    el(
      'p',
      {},
      '연결할 서버의 출처와 실행 명령을 확인하세요. 등록 후 연결 확인 시 로컬 프로세스가 실행될 수 있습니다.',
    ),
    el(
      'div',
      { class: 'form-grid' },
      field(
        '표시 이름',
        'server-name',
        el('input', { required: true, maxlength: '100', placeholder: '예: 코드 그래프' }),
      ),
      field(
        '고유 ID',
        'server-id',
        el('input', {
          required: true,
          pattern: '[a-z0-9][a-z0-9\\-]*',
          maxlength: '48',
          placeholder: '예: codegraph',
        }),
        '영문 소문자, 숫자, 하이픈',
      ),
      field('연결 방식', 'server-transport', transport),
      field(
        '프로토콜 버전',
        'server-version',
        el(
          'select',
          {},
          el('option', { value: 'auto' }, '자동 감지'),
          el('option', { value: '2026-07-28' }, '2026-07-28'),
          el('option', { value: '2025-11-25' }, '2025-11-25'),
          el('option', { value: '2025-06-18' }, '2025-06-18'),
        ),
      ),
      stdioFields,
      httpField,
    ),
    el(
      'div',
      { class: 'form-actions' },
      submit,
      button('취소', () => {
        discardDraft('new-connection');
        target.hidden = true;
        target.replaceChildren();
      }),
    ),
  );
  target.replaceChildren(form);
  if (preset) {
    transport.value = 'http';
    changeTransport();
    $('#server-name').value = preset.name;
    $('#server-id').value = preset.id;
    $('#server-url').value = preset.url;
    form
      .querySelector('h2')
      .after(el('p', {}, `${preset.authentication} · 등록 후 인증 설정에서 진행하세요.`));
  }
  $('#server-name').focus();
}
function renderCallPanel(selection) {
  if (appView) {
    appView.close().catch(() => {});
    appView = null;
  }
  activeCall = selection;
  const scope = activeProfile;
  const { server, tool } = selection;
  const area = $('#call-area');
  if (!area) return;
  const qualified = tool.name.startsWith(`${server.id}__`)
    ? tool.name
    : `${server.id}__${tool.name}`;
  const args = el('textarea', {
    id: 'tool-arguments',
    spellcheck: 'false',
    'aria-label': '도구 입력 JSON',
    value: '{}',
  });
  const result = el('div', {
    id: 'tool-result',
    hidden: true,
    class: 'call-result',
    'aria-live': 'polite',
  });
  const appArea = el('section', { class: 'app-area', 'aria-label': 'MCP App' });
  const openApp =
    tool._meta?.ui?.resourceUri || tool._meta?.['ui/resourceUri']
      ? button(
          'App 열기',
          () =>
            run(async () => {
              const input = JSON.parse(args.value);
              const profile = activeProfile;
              if (appView) await appView.close();
              appView = null;
              if (activeCall !== selection || profile !== activeProfile) return;
              let appSession;
              const reviews = new Map();
              async function forward(path, options) {
                const opening = path === '/api/v1/apps';
                const request = {
                  ...options,
                  headers: opening
                    ? connectionHeaders(server, profile)
                    : { 'X-Hub-Profile': profile },
                };
                const result = await api(path, request);
                if (opening) {
                  appSession = result.approval_session;
                  return result;
                }
                if (!path.endsWith('/rpc') || !appSession || !appArea.isConnected) return result;
                const call = JSON.parse(options.body);
                const isTask = call.method === 'tasks/get' && result?.status === 'input_required';
                const ticket =
                  call.method === 'tools/call' &&
                  result?._meta?.['joongi-hub/approval']?.approval_id;
                if (!ticket && !isTask) return result;
                const rows = await api('/api/v1/approvals', { headers: request.headers });
                const row = rows.find(
                  (r) =>
                    r.session === appSession &&
                    r.server === server.id &&
                    r.status === 'pending' &&
                    (isTask ? r.task_id === call.params.taskId : r.id === ticket && !r.task_id),
                );
                if (
                  !row ||
                  !appArea.isConnected ||
                  profile !== activeProfile ||
                  activeCall !== selection
                )
                  return result;
                if (!reviews.has(row.id)) {
                  const panel = el(
                    'section',
                    { class: 'form-panel', 'aria-label': 'App 호출 승인' },
                    el('h3', {}, '이 App의 요청을 허용할까요?'),
                    el('p', {}, row.server + ' · ' + row.tool + ' · 이번 한 번만'),
                    el('pre', {}, JSON.stringify(row.arguments, null, 2)),
                  );
                  appArea.prepend(panel);
                  reviews.set(
                    row.id,
                    new Promise((resolve, reject) => {
                      let busy = false;
                      const expires = setTimeout(() => {
                        panel.remove();
                        resolve(false);
                      }, 45000);
                      const decide = async (approve) => {
                        if (
                          busy ||
                          !panel.isConnected ||
                          activeProfile !== profile ||
                          selection !== activeCall
                        )
                          return;
                        busy = true;
                        clearTimeout(expires);
                        panel.remove();
                        try {
                          await api('/api/v1/approvals/' + encodeURIComponent(row.id), {
                            method: 'POST',
                            headers: request.headers,
                            body: JSON.stringify({ approve, scope: 'once' }),
                          });
                          resolve(approve);
                        } catch (error) {
                          reject(error);
                        }
                      };
                      panel.append(
                        el(
                          'div',
                          { class: 'form-actions' },
                          button('거절', () => decide(false), 'small'),
                          button('이 호출 한 번 승인', () => decide(true), 'primary small'),
                        ),
                      );
                    }),
                  );
                } else return result;
                const ok = await reviews.get(row.id);
                if (
                  !ok ||
                  !appArea.isConnected ||
                  profile !== activeProfile ||
                  selection !== activeCall
                )
                  return isTask
                    ? result
                    : {
                        isError: true,
                        content: [{ type: 'text', text: 'App request not approved.' }],
                      };
                if (!isTask) {
                  call.params._meta = { ...call.params._meta, 'joongi-hub/retryApproval': ticket };
                  request.body = JSON.stringify(call);
                }
                return api(path, request);
              }
              const mounted = await window.JoongiApps.mount(appArea, {
                server: server.id,
                tool: tool.name,
                arguments: input,
                api: forward,
              });
              if (activeCall === selection && profile === activeProfile && appArea.isConnected)
                appView = mounted;
              else await mounted.close();
            }, openApp),
          'small',
        )
      : null;
  const taskToggle = el('input', { type: 'checkbox', id: 'tool-task', class: 'task-checkbox' });
  const taskMode = tool.execution?.taskSupport;
  taskToggle.checked = taskMode === 'required';
  taskToggle.disabled = taskMode === 'required' || taskMode === 'forbidden';
  const execute = button(
    '도구 실행',
    () =>
      run(async () => {
        let parsed;
        try {
          parsed = JSON.parse(args.value);
        } catch {
          throw new Error('도구 입력이 올바른 JSON이 아닙니다.');
        }
        if (!parsed || Array.isArray(parsed) || typeof parsed !== 'object')
          throw new Error('도구 입력은 JSON 객체여야 합니다.');
        result.hidden = false;
        result.replaceChildren(el('p', { class: 'muted' }, '실행 중입니다…'));
        try {
          const view = appView;
          const data = await api('/api/v1/call', {
            method: 'POST',
            headers: connectionHeaders(server, scope),
            body: JSON.stringify({ name: qualified, arguments: parsed, task: taskToggle.checked }),
          });
          result.replaceChildren(el('pre', {}, JSON.stringify(data, null, 2)));
          if (activeCall !== selection) return;
          if (view && view === appView && !data.taskId) await view.updateResult(data);
          await load({ quiet: true });
        } catch (error) {
          result.replaceChildren(el('p', { class: 'connection-error' }, error.message));
          throw error;
        }
      }, execute),
    'primary',
  );
  area.replaceChildren(
    el(
      'section',
      { class: 'form-panel call-panel' },
      el(
        'div',
        { class: 'section-header' },
        el('h3', {}, qualified),
        button(
          '닫기',
          () => {
            if (appView) {
              appView.close().catch(() => {});
              appView = null;
            }
            activeCall = null;
            area.replaceChildren();
          },
          'quiet small',
        ),
      ),
      el('p', {}, server.name || server.id),
      el(
        'details',
        {},
        el('summary', {}, '도구 설명'),
        el('p', {}, tool.description || '등록된 설명이 없습니다.'),
      ),
      el(
        'details',
        {},
        el('summary', {}, '입력 스키마'),
        el('pre', {}, JSON.stringify(tool.inputSchema || {}, null, 2)),
      ),
      args,
      el(
        'label',
        { for: 'tool-task', class: 'label-normal' },
        taskToggle,
        '백그라운드 작업으로 실행',
      ),
      execute,
      openApp,
      appArea,
      result,
    ),
  );
  area.scrollIntoView({
    behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth',
    block: 'start',
  });
  args.focus();
}
function refreshTaskRows(container) {
  const rendered = mcpTaskList();
  const body = container.querySelector('tbody');
  const next = rendered.querySelector('tbody');
  if (!body || !next) {
    container.replaceChildren(rendered);
    return;
  }
  const rows = new Map([...body.rows].map((row) => [row.dataset.taskId, row]));
  let cursor = body.firstElementChild;
  for (const fresh of [...next.rows]) {
    const old = rows.get(fresh.dataset.taskId);
    const keep =
      old &&
      old.dataset.status === fresh.dataset.status &&
      old.querySelector('.task-input pre')?.textContent ===
        fresh.querySelector('.task-input pre')?.textContent &&
      (old.querySelector('details[open]') ||
        old.contains(document.activeElement) ||
        old.isEqualNode(fresh));
    const row = keep ? old : fresh;
    if (row !== cursor) body.insertBefore(row, cursor);
    if (old && !keep) old.remove();
    rows.delete(row.dataset.taskId);
    cursor = row.nextElementSibling;
  }
  for (const row of rows.values()) row.remove();
}
function mcpTaskList() {
  const statuses = {
    working: ['실행 중', 'warning'],
    input_required: ['입력 대기', 'warning'],
    completed: ['완료', 'success'],
    failed: ['실패', 'error'],
    cancelled: ['취소됨', ''],
  };
  const rows = state.tasks.map((task) => {
    const id = task.taskId || task.id;
    const waitingForApproval =
      task.status === 'input_required' && task._meta?.['joongi-hub/approval-wait'];
    const [label, type] = waitingForApproval
      ? ['승인 대기', 'warning']
      : statuses[task.status] || [task.status || '알 수 없음', ''];
    const cancel = button(
      '취소',
      () =>
        run(async () => {
          await api(`/api/v1/tasks/${encodeURIComponent(id)}/cancel`, {
            method: 'POST',
            body: '{}',
          });
          await load();
        }, cancel),
      'small',
    );
    const output = task.result ?? task.error;
    const inputs = waitingForApproval
      ? button('승인함 열기', () => navigate('connections'), 'small')
      : task.status === 'input_required' && Object.keys(task.inputRequests || {}).length
        ? task.input_available === false
          ? el(
              'p',
              { class: 'hint' },
              '이 작업을 시작한 에이전트나 해당 세션의 설정 화면에서 응답하세요.',
            )
          : taskInput(task)
        : null;
    return el(
      'tr',
      { 'data-task-id': id, 'data-status': task.status },
      el(
        'td',
        {},
        el('code', {}, task.name || task.tool || id),
        el('small', { class: 'mono' }, id),
      ),
      el('td', {}, badge(label, type)),
      el(
        'td',
        {},
        task.createdAt || task.created_at
          ? new Date(task.createdAt || task.created_at).toLocaleString('ko-KR')
          : '기록 없음',
      ),
      el(
        'td',
        {},
        ['working', 'input_required'].includes(task.status) ? cancel : null,
        inputs,
        output !== undefined
          ? el(
              'details',
              { class: 'task-details' },
              el('summary', {}, '결과 보기'),
              el('pre', {}, typeof output === 'string' ? output : JSON.stringify(output, null, 2)),
            )
          : task.statusMessage || task.message || '',
      ),
    );
  });
  return rows.length
    ? el(
        'div',
        { class: 'table-wrap', tabindex: '0', role: 'region', 'aria-label': 'MCP 작업 표' },
        el(
          'table',
          {},
          el(
            'thead',
            {},
            el(
              'tr',
              {},
              ['작업', '상태', '생성 시간', '결과 / 동작'].map((s) =>
                el('th', { scope: 'col' }, s),
              ),
            ),
          ),
          el('tbody', {}, rows),
        ),
      )
    : empty(
        '아직 MCP 백그라운드 작업이 없습니다',
        'MCP 도구를 백그라운드 작업으로 실행하면 진행 상태와 결과가 여기에 표시됩니다.',
        button('도구 찾기 →', () => navigate('connections')),
      );
}
const renderSecrets = window.createSecretView({
  el,
  field,
  button,
  api,
  run,
  showNotice,
  title,
  replacePage,
  getProfile: () => activeProfile,
});
const {
  workspaceRuns,
  workspaceLaunch,
  clearDiskDraft,
  refreshWorkspaceLive,
  renderProjectContext,
} = window.createProjectViews({
  el,
  badge,
  button,
  api,
  run,
  load,
  showNotice,
  title,
  replacePage,
  getProfile: () => activeProfile,
  hasHub: () => hasHub,
  getProjects: () => projects.map((p) => ({ ...p, name: projectLabel(p) })),
});

function renderTasks() {
  const globalRuns = hasRuntime && activeProfile === 'global';
  const chooseProject = () => {
    const select = $('#profile-select');
    select.focus();
    if (select.showPicker) {
      try {
        select.showPicker();
      } catch {
        // Keyboard focus still lets the user select a project.
      }
    }
  };
  replacePage(
    title(
      '실행 작업',
      !hasRuntime
        ? '연결한 MCP 서버에서 실행한 작업입니다.'
        : globalRuns
          ? projects.length
            ? '공용에서는 모든 프로젝트가 보입니다. 새 작업은 프로젝트를 선택해 시작하세요.'
            : '테스트를 실행할 프로젝트 폴더를 먼저 등록하세요.'
          : '실행할 구성을 고르면 Hub가 자원과 포트를 확인합니다.',
      globalRuns
        ? projects.length
          ? button('프로젝트 선택', chooseProject, 'small run-project')
          : button('프로젝트 등록', () => navigate('projects'), 'primary')
        : null,
    ),
    hasRuntime ? workspaceRuns(state.workspace_runs) : null,
    hasHub ? el('section', { class: 'section', id: 'mcp-task-list' }, mcpTaskList()) : null,
  );
}

function taskInput(task) {
  const requests = task.inputRequests || {};
  const sample = Object.fromEntries(
    Object.keys(requests).map((key) => [key, { action: 'accept', content: {} }]),
  );
  const input = el('textarea', {
    'aria-label': '작업 입력 응답 JSON',
    value: JSON.stringify(sample, null, 2),
  });
  return el(
    'details',
    { open: '', class: 'task-input' },
    el('summary', {}, '작업에 필요한 입력'),
    el('pre', {}, JSON.stringify(requests, null, 2)),
    input,
    button(
      '입력 보내기',
      () =>
        run(async () => {
          const inputResponses = JSON.parse(input.value);
          const endpoint = `/api/v1/tasks/${encodeURIComponent(task.taskId)}/input`;
          const params = { method: 'POST', body: JSON.stringify({ inputResponses }) };
          const result = await api(endpoint, params);
          if (result?.status === 'approval_required') {
            if (!input.isConnected) return;
            const approve = window.confirm(
              '이 응답을 ' +
                (task.name || task.tool || task.taskId) +
                ' 작업에 보낼까요?\n' +
                JSON.stringify(inputResponses, null, 2),
            );
            await api('/api/v1/approvals/' + encodeURIComponent(result.approval_id), {
              method: 'POST',
              body: JSON.stringify({ approve, scope: 'once' }),
            });
            if (!approve) return;
            const sent = await api(endpoint, params);
            if (sent?.status === 'approval_required')
              throw new Error('작업이 바뀌었습니다. 승인함에서 확인하세요.');
          }
          await load();
        }),
      'small',
    ),
  );
}
function renderCompatibility() {
  const matrix = [
    ['2025-06-18 / 2025-11-25', '초기화 기반', 'initialize로 기능을 협상하는 클라이언트와 서버'],
    ['2026-07-28', '요청별 메타데이터', 'server/discover와 요청별 버전·기능 정보를 사용하는 연결'],
    ['Skills', '지침 조회', '로컬 스킬 검색과 참조 파일 조회. 클라이언트의 자동 활성화는 별도'],
    [
      'MCP Apps',
      '로컬 샌드박스 · 리소스 전달',
      'App 열기로 직접 조작. 외부 클라이언트에는 해당 호스트의 Apps 지원 필요',
    ],
    [
      'Tasks',
      '비동기 실행 · 입력과 재개',
      '입력 요청을 제출하고 실행을 이어갑니다. 버전별 지원 범위를 확인하세요.',
    ],
  ];
  replacePage(
    title('지원 범위', '프로토콜 버전과 확장 기능을 구분해서 확인하세요.'),
    el(
      'p',
      { class: 'protocol-intro' },
      '클라이언트와 서버 양쪽의 지원 범위가 맞아야 기능을 사용할 수 있습니다. 지원하지 않는 기능은 연결했다고 자동으로 추가되지 않습니다.',
    ),
    el(
      'div',
      { class: 'table-wrap', tabindex: '0', role: 'region', 'aria-label': '지원 범위 표' },
      el(
        'table',
        {},
        el(
          'thead',
          {},
          el(
            'tr',
            {},
            ['규격 / 기능', '연결 방식', '확인할 내용'].map((s) => el('th', { scope: 'col' }, s)),
          ),
        ),
        el(
          'tbody',
          {},
          matrix.map((row) =>
            el(
              'tr',
              {},
              row.map((cell, i) => el('td', {}, i === 0 ? el('strong', {}, cell) : cell)),
            ),
          ),
        ),
      ),
    ),
    el(
      'details',
      { class: 'compat-detail', open: '' },
      el('summary', {}, '현재 Hub가 보고하는 지원 정보'),
      el('pre', {}, JSON.stringify(state.compatibility || {}, null, 2)),
    ),
    el(
      'section',
      { class: 'section' },
      el('h2', {}, '연결별 실제 기능'),
      state.servers.length
        ? state.servers.map((server) =>
            el(
              'details',
              { class: 'compat-detail' },
              el(
                'summary',
                {},
                `${server.name || server.id} · ${server.negotiated_protocol || '연결 확인 전'}`,
              ),
              el('pre', {}, JSON.stringify(server.capabilities || {}, null, 2)),
            ),
          )
        : el(
            'p',
            { class: 'protocol-intro mt-4' },
            'MCP 서버를 등록하고 연결 확인을 하면 기능 협상 결과를 볼 수 있습니다.',
          ),
    ),
  );
}
const catalogNav = el(
  'button',
  { type: 'button', 'data-view': 'catalog' },
  $('.nav [data-view="settings"] svg')?.cloneNode(true),
  '검색 설정',
);
$('.nav').insertBefore(catalogNav, $('.nav [data-view="compatibility"]'));
for (const [view, group] of [
  ['overview', '내 도구'],
  ['projects', '개발 환경'],
  ['settings', '설정과 지원'],
]) {
  $('.nav [data-view="' + view + '"]').before(el('span', { class: 'menu-group' }, group));
}
// The hash identifies the current view, including across reloads.
$('.skip').addEventListener('click', (event) => {
  event.preventDefault();
  $('#main').focus({ preventScroll: true });
  $('#main').scrollIntoView({ block: 'start' });
});
$('#menu-all').addEventListener('click', () =>
  expandMenu(!$('.nav').classList.contains('expanded')),
);
window.matchMedia('(max-width: 680px)').addEventListener('change', (event) => {
  if (!event.matches && $('.nav.expanded')) expandMenu(false);
});
$('#search-toggle').addEventListener('click', () => showSearch(!searchOpen));
document.addEventListener('keydown', (event) => {
  if (workspaceStatus === 'closed' || event.defaultPrevented || event.isComposing) return;
  if (event.key === 'Escape' && $('.nav.expanded') && $('#menu-all').offsetWidth) {
    expandMenu(false);
    $('#menu-all').focus();
    return;
  }
  if (
    (event.ctrlKey || event.metaKey) &&
    event.key.toLowerCase() === 'k' &&
    !event.altKey &&
    hasHub &&
    workspaceStatus === 'ready'
  ) {
    event.preventDefault();
    showSearch(true);
  } else if (event.key === 'Escape' && catalogSearch?.contains(event.target) && searchOpen) {
    event.preventDefault();
    showSearch(false);
  }
});
for (const node of document.querySelectorAll('[data-view]'))
  node.addEventListener('click', () => navigate(node.dataset.view));
$('#refresh').addEventListener('click', refreshFromButton);
window.addEventListener('hashchange', () => {
  const next = location.hash.slice(1) || 'overview';
  if (Object.hasOwn(labels, next) && next !== currentView) navigate(next, true);
});
currentView = Object.hasOwn(labels, location.hash.slice(1)) ? location.hash.slice(1) : currentView;
syncNavigation();
refreshWorkspace();
const statePoll = setInterval(() => {
  if (
    workspaceStatus === 'ready' &&
    !document.hidden &&
    (currentView === 'tasks' ||
      (currentView === 'overview' &&
        hasRuntime &&
        (performance.now() >= nextOverviewRefresh ||
          state.workspace_runs?.jobs?.some((j) => j.finished == null) ||
          state.workspace_runs?.capacity?.disk_watch)) ||
      state.tasks.some((task) => ['working', 'input_required'].includes(task.status)))
  )
    load({ quiet: true, poll: true });
}, 4000);

async function loadProjects() {
  const data = await api('/api/v1/projects', { headers: { 'X-Hub-Profile': 'global' } });
  if (workspaceStatus === 'closed') return;
  const before = projects.find((p) => p.id === activeProfile);
  projects = data.projects || [];
  const current = projects.find((p) => p.id === activeProfile);
  if (before && current && before.registration !== current.registration) {
    resetProfile('global');
    showNotice('프로젝트가 다시 등록되어 이전 입력을 지웠습니다. 범위를 다시 선택하세요.', true);
  }
  const select = $('#profile-select');
  select.replaceChildren(
    el('option', { value: 'global' }, '공용'),
    ...projects.map((p) => el('option', { value: p.id }, projectLabel(p))),
  );
  if (activeProfile !== 'global' && !projects.some((p) => p.id === activeProfile)) {
    resetProfile('global');
    showNotice('선택한 프로젝트가 없어 공용 범위로 돌아왔습니다. 작업 범위를 확인하세요.', true);
  }
  select.value = activeProfile;
}
function projectLabel(project) {
  return project.name && project.name !== project.id
    ? project.name + ' · ' + project.id
    : project.id;
}
function resetProfile(profile) {
  activeProfile = profile;
  try {
    sessionStorage.setItem('joongi-hub-profile', profile);
  } catch {
    /* Keep the in-memory selection. */
  }
  workspaceStatus = 'loading';
  workspaceError = '';
  state = { skills: [], servers: [], tasks: [], compatibility: {} };
  viewDrafts.clear();
  clearDiskDraft();
  viewDisclosures.clear();
  renderedView = '';
  ++loadCounter;
  ++skillCounter;
  if (appView) {
    appView.close().catch(() => {});
    appView = null;
  }
  selectedSkill = '';
  remoteSkill = null;
  activeCall = null;
  searchQuery = '';
  expandedServers.clear();
  toolQueries.clear();
  render();
}
$('#profile-select').addEventListener('change', (event) =>
  run(async () => {
    resetProfile(event.target.value);
    showNotice('');
    await load();
  }),
);
function choices(items, checked = []) {
  const node = el(
    'div',
    { class: 'choice-list' },
    items.map((item) => {
      const value = typeof item === 'string' ? item : item.id;
      const control = el('input', { type: 'checkbox', value });
      control.checked = checked.includes(value);
      return el('label', {}, control, typeof item === 'string' ? item : item.name || value);
    }),
  );
  node.values = () => [...node.querySelectorAll('input:checked')].map((input) => input.value);
  return node;
}
const projectSetup = window.createProjectSetup({
  el,
  api,
  button,
  badge,
  run,
  choices,
  getProfile: () => activeProfile,
  refresh: async () => {
    await loadProjects();
    const list = $('#registered-projects');
    if (list) list.replaceChildren(...registeredProjects());
  },
});
let projectEditGeneration = 0;
function invalidateProjectEdit() {
  ++projectEditGeneration;
}
function renderProjects() {
  invalidateProjectEdit();
  const requests = el('div', {
    class: 'setup-list',
    hidden: true,
    'data-focus-request': setupRequest,
  });
  const target = preserveEditor(el('div', { id: 'project-form' }), 'project-form');
  target.addEventListener('input', invalidateProjectEdit);
  target.addEventListener('change', invalidateProjectEdit);
  replacePage(
    title(
      '프로젝트 범위',
      hasHub
        ? '에이전트가 보낸 요청을 확인하고, 폴더별로 사용할 공용 스킬과 MCP를 선택하세요.'
        : '폴더별로 실행 구성을 관리합니다. 같은 저장소의 다른 worktree는 별도 프로젝트로 등록하세요.',
      button('+ 프로젝트', () => run(() => editProject($('#project-form')))),
    ),
    requests,
    target,
    el('div', { id: 'registered-projects' }, registeredProjects()),
  );
  if (hasHub) projectSetup.mount(requests);
}
function registeredProjects() {
  return [
    ...projects.map((project) =>
      el(
        'section',
        { class: 'connection' },
        el(
          'div',
          { class: 'connection-head' },
          el(
            'div',
            {},
            el('h2', {}, projectLabel(project)),
            el('p', { class: 'mono' }, project.root),
          ),
          el(
            'div',
            { class: 'form-actions' },
            button('설정', () => run(() => editProject($('#project-form'), project))),
            button(
              '등록 해제',
              () =>
                run(async () => {
                  if (
                    !window.confirm(
                      '프로젝트 등록을 해제할까요? 대기 작업을 취소하고 공유와 승인을 해제합니다. 프로젝트 파일은 남지만 다시 등록해도 이전 키와 실행 구성은 복구되지 않습니다. 필요한 키를 별도로 보관했거나 재발급할 수 있는지 먼저 확인하세요.',
                    )
                  )
                    return;
                  await api(`/api/v1/projects/${encodeURIComponent(project.id)}`, {
                    method: 'DELETE',
                    headers: {
                      'X-Hub-Profile': 'global',
                      'X-Hub-Project-Revision': project.revision,
                    },
                  });
                  await loadProjects();
                  await load();
                  showNotice('등록을 해제했습니다. 프로젝트 파일은 보존했습니다.');
                }),
              'quiet',
            ),
          ),
        ),
        el(
          'p',
          {},
          hasHub
            ? `공용 스킬 ${project.common_skills.length}개 · 공용 MCP ${project.common_servers.length}개`
            : button(
                '실행 작업 보기',
                () =>
                  run(async () => {
                    resetProfile(project.id);
                    $('#profile-select').value = project.id;
                    navigate('tasks');
                    await load();
                  }),
                'small',
              ),
        ),
        el(
          'details',
          {},
          el('summary', {}, '에이전트 연결 설정'),
          el(
            'p',
            {},
            '이 프로젝트의 MCP 설정에 아래 command와 args를 사용하세요. 다른 범위의 Hub 연결은 함께 등록하지 않는 것을 권장합니다.',
          ),
          el('pre', {}, JSON.stringify(project.connection, null, 2)),
        ),
      ),
    ),
    projects.length
      ? null
      : empty(
          '등록한 프로젝트가 없습니다',
          hasHub
            ? '프로젝트 파일을 옮기지 않고, 선택한 공용 도구와 함께 사용할 수 있습니다.'
            : '위의 + 프로젝트를 눌러 실행할 폴더를 등록하세요.',
        ),
  ];
}
async function editProject(target, project = {}) {
  const opener = document.activeElement;
  const request = ++projectEditGeneration;
  const current = () => request === projectEditGeneration && target.isConnected;
  let global;
  try {
    if (hasHub)
      global = await api('/api/v1/project-setup/catalog', {
        headers: { 'X-Hub-Profile': 'global' },
      });
  } catch (error) {
    if (current()) throw error;
    return;
  }
  if (!current()) return;
  const id = el('input', {
    required: true,
    pattern: '[a-z0-9][a-z0-9\\-]*',
    maxlength: '48',
    value: project.id || '',
  });
  if (project.id) id.readOnly = true;
  const name = el('input', { required: true, value: project.name || '' });
  const root = el('input', {
    required: true,
    value: project.root || '',
    placeholder: '/mnt/d/Project/my-project',
  });
  if (!hasHub && project.id) root.readOnly = true;
  const sources = hasHub
    ? projectSetup.scope(global.skills, global.servers, project, true)
    : { node: null, values: () => ({}) };
  if (!project.id) {
    let customName = false,
      customId = false;
    name.addEventListener('input', () => {
      customName = Boolean(name.value);
    });
    id.addEventListener('input', () => {
      customId = Boolean(id.value);
    });
    root.addEventListener('input', () => {
      const part = root.value.trim().split(/[\\/]/).filter(Boolean).pop() || '';
      if (!customName) name.value = part.slice(0, 100);
      const slug =
        part
          .toLowerCase()
          .replace(/[^a-z0-9]+/g, '-')
          .replace(/^-|-$/g, '')
          .slice(0, 40) || 'project';
      let unique = slug,
        index = 1;
      while (unique === 'global' || projects.some((p) => p.id === unique))
        unique = slug + '-' + ++index;
      if (!customId) id.value = unique;
    });
  }
  const save = el('button', { type: 'submit', class: 'primary' }, '범위 저장');
  target.replaceChildren(
    el(
      'form',
      {
        class: 'form-panel',
        onSubmit: (event) => {
          event.preventDefault();
          invalidateProjectEdit();
          run(async () => {
            const payload = {
              id: id.value,
              name: name.value,
              root: root.value,
              ...sources.values(),
            };
            if (
              project.root &&
              project.root !== payload.root &&
              !window.confirm(
                '루트 경로를 변경할까요? 이전 경로의 공유와 승인을 해제하고 대기 작업을 취소합니다. 이전 키와 실행 구성은 새 경로로 옮겨지지 않습니다. 필요한 키를 별도로 보관했거나 재발급할 수 있는지 먼저 확인하세요.',
              )
            )
              return;
            if (hasHub && project.skill_paths) payload.skill_paths = project.skill_paths;
            await api('/api/v1/projects', {
              method: 'POST',
              headers: {
                'X-Hub-Profile': 'global',
                ...(project.id ? { 'X-Hub-Project-Revision': project.revision } : {}),
              },
              body: JSON.stringify(payload),
            });
            discardDraft('project-form');
            await loadProjects();
            await load();
            showNotice('프로젝트 범위를 저장했습니다. 위의 작업 범위에서 선택하세요.');
          }, save);
        },
      },
      el('h2', {}, project.id ? '프로젝트 설정' : '프로젝트 등록'),
      el(
        'div',
        { class: 'form-grid' },
        field('프로젝트 경로', 'project-root', root, '현재 컴퓨터에 있는 절대 경로', true),
        field('ID', 'project-id', id),
        field('이름', 'project-name', name),
      ),
      sources.node,
      el(
        'p',
        { class: 'muted' },
        hasHub
          ? '프로젝트의 .agents/skills 등에서 같은 이름의 스킬을 찾으면 프로젝트 스킬을 우선합니다. 에이전트가 직접 읽는 전역 스킬의 우선순위는 각 에이전트 설정을 따릅니다.'
          : '다른 폴더를 사용하려면 새 프로젝트를 등록하세요. 기존 프로젝트의 키와 실행 구성을 복사하지 않습니다.',
      ),
      el(
        'div',
        { class: 'form-actions' },
        save,
        button('닫기', () => {
          invalidateProjectEdit();
          discardDraft('project-form');
          target.replaceChildren();
        }),
      ),
    ),
  );
  target.dataset.dirty = 'true';
  if (document.activeElement === opener) root.focus();
}
async function openSkillManager(event) {
  const target = $('#skill-manager');
  if (!target) return;
  target.hidden = false;
  delete target.dataset.keepDraft;
  const profile = activeProfile;
  const heading = el(
    'h2',
    { tabindex: '-1' },
    profile === 'global' ? '내 에이전트에 설치' : '프로젝트에 설치',
  );
  const loading = el('p', { role: 'status' }, '설치 상태를 확인하고 있습니다…');
  target.replaceChildren(
    el(
      'section',
      { class: 'form-panel' },
      el(
        'div',
        { class: 'section-header' },
        heading,
        button('닫기', () => {
          target.hidden = true;
          $('.page-actions button')?.focus();
        }),
      ),
      loading,
    ),
  );
  if (event?.currentTarget) {
    heading.focus({ preventScroll: true });
    heading.scrollIntoView({ block: 'center' });
  }
  await run(async () => {
    const current = () => profile === activeProfile && !target.hidden && loading.isConnected;
    let info;
    try {
      info = await api('/api/v1/skill-management/status');
    } catch (error) {
      if (current())
        loading.replaceWith(
          el(
            'p',
            { role: 'alert', class: 'connection-error' },
            `${error.message} 설치 관리를 다시 열어 주세요.`,
          ),
        );
      return;
    }
    if (!current()) return;
    target.dataset.keepDraft = 'always';
    const names = choices(
      [...new Set([...info.available, ...info.installed.map((item) => item.name)])],
      info.available,
    );
    const agents = choices(info.agents);
    const operation = el(
      'select',
      { 'aria-label': '스킬 관리 작업' },
      ...[
        ['install', '설치'],
        ['update', '업데이트'],
        ['remove', '제거'],
        ['pin', '버전 고정'],
        ['unpin', '고정 해제'],
      ].map(([value, label]) => el('option', { value }, label)),
    );
    const refresh = el('input', { type: 'checkbox' });
    const review = el('div', { 'aria-live': 'polite' });
    let revision = 0;
    const invalidate = () => {
      revision++;
      if (review.childNodes.length)
        review.replaceChildren(
          el('p', { role: 'status' }, '선택이 바뀌었습니다. 변경 계획을 다시 확인하세요.'),
        );
    };
    for (const control of [names, agents, operation, refresh])
      control.addEventListener('change', invalidate);
    const make = button(
      '변경 계획 보기',
      () =>
        run(async () => {
          const plannedRevision = ++revision;
          const plan = await api('/api/v1/skill-management/plan', {
            method: 'POST',
            headers: { 'X-Hub-Profile': profile },
            body: JSON.stringify({
              operation: operation.value,
              names: names.values(),
              agents: agents.values(),
              refresh: refresh.checked,
            }),
          });
          if (revision !== plannedRevision || profile !== activeProfile) return;
          const blocked = plan.actions.some((action) => action.action === 'blocked');
          const apply = button(
            '이 계획 적용',
            () =>
              run(async () => {
                if (
                  revision !== plannedRevision ||
                  profile !== activeProfile ||
                  Date.now() >= plan.expires_at * 1000
                ) {
                  invalidate();
                  throw new Error('계획이 변경되었거나 만료되었습니다. 다시 확인하세요.');
                }
                for (const control of target.querySelectorAll('input, select, button'))
                  control.disabled = true;
                try {
                  await api('/api/v1/skill-management/apply', {
                    method: 'POST',
                    headers: { 'X-Hub-Profile': profile },
                    body: JSON.stringify({ plan_id: plan.id }),
                  });
                } catch (error) {
                  for (const control of target.querySelectorAll('input, select, button'))
                    control.disabled = false;
                  throw error;
                }
                if (profile !== activeProfile) return;
                showNotice('스킬 변경을 적용했습니다. 에이전트에서 새 세션을 시작하면 반영됩니다.');
                await openSkillManager();
              }, apply),
            'primary',
          );
          apply.disabled = blocked || !plan.actions.length;
          review.replaceChildren(
            el('h3', {}, '적용할 변경'),
            ...plan.actions.map((action) =>
              el(
                'div',
                { class: 'item-row' },
                el(
                  'div',
                  {},
                  el('strong', {}, `${action.agent} · ${action.name}`),
                  el('p', { class: 'mono' }, action.path),
                ),
                badge(
                  {
                    install: '설치',
                    update: '업데이트',
                    remove: '제거',
                    pin: '고정',
                    unpin: '고정 해제',
                    unchanged: '변경 없음',
                    blocked: '보호됨',
                  }[action.action] || action.action,
                  action.action === 'blocked' ? 'error' : '',
                ),
                action.reason ? el('small', {}, action.reason) : null,
              ),
            ),
            el(
              'p',
              { class: 'muted' },
              '계획은 15분 동안 유효합니다. 직접 수정한 파일이나 다른 도구가 만든 파일은 덮어쓰지 않습니다.',
            ),
            apply,
          );
        }, make),
      'primary',
    );
    loading.replaceWith(
      el(
        'p',
        {},
        activeProfile === 'global'
          ? '선택한 에이전트의 사용자 스킬 폴더에 설치합니다.'
          : '선택한 프로젝트에 복사하고 기본으로 버전을 고정합니다.',
      ),
      el('h3', {}, '스킬'),
      names,
      el('h3', {}, '에이전트'),
      agents,
      el(
        'div',
        { class: 'form-actions' },
        operation,
        el('label', {}, refresh, ' 등록된 배포 출처 갱신'),
        make,
      ),
      review,
      el(
        'details',
        {},
        el('summary', {}, `설치 상태 ${info.installed.length}개`),
        ...info.installed.map((item) =>
          el(
            'p',
            {},
            `${item.agent} · ${item.name}${item.pinned ? ' · 고정' : ''}${item.modified ? ' · 직접 수정됨' : ''}`,
          ),
        ),
      ),
    );
  });
}
function credentialStorageDescription(storage) {
  const descriptions = {
    'windows-dpapi': 'Windows DPAPI로 암호화한 파일에 저장합니다.',
    'wsl-windows-dpapi': 'Windows PowerShell을 통해 Windows DPAPI로 암호화한 파일에 저장합니다.',
    'macos-keychain': 'macOS Keychain에 비밀 값을 저장하고 로컬 파일에는 항목 식별자만 기록합니다.',
    'linux-secret-service':
      'Linux Secret Service의 로그인 키링에 비밀 값을 저장하고 로컬 파일에는 항목 식별자만 기록합니다.',
  };
  return Object.hasOwn(descriptions, storage)
    ? descriptions[storage]
    : 'OS 보안 저장 방식을 확인할 수 없습니다. 저장소 상태를 확인하세요. 평문 파일로 우회하지 않습니다.';
}
function authenticationPanel(server) {
  const auth = server.auth || { type: server.auth_status?.type || 'none' };
  const status = server.auth_status || {};
  const profile = activeProfile;
  const identity = `auth:${server.id}`;
  const names = {
    none: '인증 없음',
    bearer: 'Bearer 토큰',
    api_key: 'API key',
    basic: '사용자 이름·비밀번호',
    oauth: 'OAuth 브라우저 로그인',
    device_code: 'Device Code',
    client_credentials: 'Client Credentials',
    external: '서버 자체 인증',
  };
  const panel = preserveEditor(
    el('details', { class: 'connection-settings', 'data-disclosure': identity }),
    identity,
  );
  const summary = el('summary');
  panel.dataset.pending = String(!!status.pending);
  const hint = el('p', { class: 'auth-hint', role: 'status' });
  const result = el('div', { 'aria-live': 'polite' });
  const types = server.transport === 'stdio' ? ['none', 'external'] : Object.keys(names);
  const type = el(
    'select',
    { 'aria-label': `${server.id} 인증 방식` },
    types.map((value) => el('option', { value }, names[value])),
  );
  type.value = auth.type;
  const config = el('div', { class: 'auth-fields' });
  const manual = el('div');
  const fields = {};
  const drafts = { ...auth, scopes: (auth.scopes || []).join(' ') };
  let dirty = false;
  const advanced = el('textarea', {
    'aria-label': `${server.id} 고급 인증 설정 JSON`,
    spellcheck: 'false',
    value: JSON.stringify(
      Object.fromEntries(
        Object.entries(auth).filter(
          ([key]) =>
            ![
              'type',
              'token_env',
              'username_env',
              'password_env',
              'header',
              'prefix',
              'client_id',
              'issuer',
              'client_secret_env',
              'scopes',
            ].includes(key),
        ),
      ),
      null,
      2,
    ),
  });
  const authCall = (action, body = {}) =>
    api(`/api/v1/auth/${encodeURIComponent(server.id)}/${action}`, {
      method: 'POST',
      headers: connectionHeaders(server, profile),
      body: JSON.stringify(body),
    });
  const login = button(
    '로그인 시작',
    () =>
      run(async () => {
        if (dirty) throw new Error('인증 설정을 먼저 저장하세요.');
        const data = await authCall('login');
        if (data.status === 'authenticated') {
          await load();
          showNotice('인증을 완료했습니다.');
          return;
        }
        panel.dataset.keepDraft = 'always';
        panel.dataset.login = 'pending';
        result.replaceChildren(
          data.url
            ? el(
                'a',
                { href: data.url, target: '_blank', rel: 'noopener noreferrer' },
                '브라우저에서 계속 →',
              )
            : el('p', {}, '인증을 완료했습니다. 연결 확인을 눌러 주세요.'),
        );
        if (data.user_code) {
          result.append(
            el('p', {}, '입력할 코드: ', el('strong', { class: 'mono' }, data.user_code)),
          );
          const poll = button('로그인 완료 확인', () =>
            run(async () => {
              const token = await authCall('poll', { login_id: data.login_id });
              if (token.status === 'pending')
                showNotice(
                  `인증을 기다리고 있습니다. ${token.interval || data.interval || 5}초 뒤 다시 확인하세요.`,
                );
              else if (profile === activeProfile) {
                discardDraft(identity);
                showNotice('로그인했습니다.');
                await load();
              }
            }, poll),
          );
          result.append(poll);
        }
      }, login),
    'small',
  );
  const update = () => {
    panel.dataset.dirty = String(dirty);
    summary.textContent = `인증 · ${names[type.value]}${dirty ? ' · 저장 전' : status.login_required ? ' · 로그인 필요' : status.configured ? ' · 준비됨' : ''}`;
    hint.textContent = dirty
      ? '변경한 설정을 먼저 저장한 뒤 로그인하거나 비밀 값을 입력하세요.'
      : '인증 방식을 저장한 뒤 필요한 로그인 또는 비밀 값 입력을 진행하세요.';
    if (server.inherited) {
      type.disabled = advanced.disabled = true;
      for (const input of Object.values(fields)) input.disabled = true;
      hint.textContent =
        '인증 방식은 공용에서 설정합니다. 계정 로그인은 이 프로젝트에만 적용됩니다.';
    }
    login.hidden = !['oauth', 'device_code', 'client_credentials'].includes(type.value);
    login.disabled = dirty;
    const fieldset = manual.querySelector('fieldset');
    if (fieldset) fieldset.disabled = dirty;
  };
  const changed = () => {
    dirty = true;
    result.replaceChildren();
    delete panel.dataset.keepDraft;
    delete panel.dataset.login;
    update();
  };
  const draw = () => {
    for (const [key, input] of Object.entries(fields)) drafts[key] = input.value;
    for (const key of Object.keys(fields)) delete fields[key];
    const kind = type.value;
    const definitions =
      kind === 'basic'
        ? [
            ['username_env', '사용자 이름 환경변수'],
            ['password_env', '비밀번호 환경변수'],
          ]
        : ['bearer', 'api_key'].includes(kind)
          ? [
              ['token_env', '토큰 환경변수'],
              ...(kind === 'api_key'
                ? [
                    ['header', '헤더 이름'],
                    ['prefix', '접두사'],
                  ]
                : []),
            ]
          : ['oauth', 'device_code', 'client_credentials'].includes(kind)
            ? [
                ['client_id', 'Client ID'],
                ['issuer', 'Issuer URL'],
                ['client_secret_env', 'Client secret 환경변수'],
                ['scopes', '요청 권한'],
              ]
            : [];
    config.replaceChildren(
      ...definitions.map(([key, label]) => {
        fields[key] = el('input', {
          value: drafts[key] || '',
          autocomplete: 'off',
          onInput: changed,
        });
        return field(
          label,
          `${server.id}-auth-${key}`,
          fields[key],
          key === 'scopes' ? '공백으로 구분하세요.' : '',
        );
      }),
    );
    manual.replaceChildren();
    if (['bearer', 'api_key', 'basic'].includes(kind)) {
      const token = el('input', {
        type: 'password',
        autocomplete: 'new-password',
        'aria-label': `${server.id} 비밀 값`,
      });
      const username = el('input', {
        autocomplete: 'off',
        'aria-label': `${server.id} 사용자 이름`,
      });
      const store = button(
        '비밀 값 저장',
        () =>
          run(async () => {
            if (dirty) throw new Error('인증 설정을 먼저 저장하세요.');
            await authCall(
              'credentials',
              kind === 'basic'
                ? { username: username.value, password: token.value }
                : { token: token.value },
            );
            token.value = '';
            username.value = '';
            if (profile === activeProfile) {
              discardDraft(identity);
              await load();
              showNotice('로컬 인증 정보를 저장했습니다.');
            }
          }, store),
        'small',
      );
      const inputArea = el(
        'fieldset',
        {},
        el('legend', {}, '이 컴퓨터에 저장할 인증 정보'),
        kind === 'basic' ? field('사용자 이름', `${server.id}-manual-username`, username) : null,
        field(kind === 'basic' ? '비밀번호' : '토큰', `${server.id}-manual-secret`, token),
        store,
      );
      manual.append(
        el(
          'details',
          { 'data-disclosure': `manual:${server.id}` },
          el('summary', {}, '환경변수 대신 이 컴퓨터에 저장'),
          el('p', {}, credentialStorageDescription(status.storage)),
          inputArea,
        ),
      );
    }
    update();
  };
  type.addEventListener('change', () => {
    dirty = true;
    draw();
    changed();
  });
  advanced.addEventListener('input', changed);
  const save = button(
    '인증 설정 저장',
    () =>
      run(async () => {
        let settings;
        try {
          settings = JSON.parse(advanced.value);
        } catch {
          throw new Error('고급 인증 설정은 JSON 객체로 입력하세요.');
        }
        if (!settings || Array.isArray(settings) || typeof settings !== 'object')
          throw new Error('인증 설정은 객체여야 합니다.');
        settings.type = type.value;
        for (const [key, input] of Object.entries(fields))
          if (input.value.trim())
            settings[key] = key === 'scopes' ? input.value.trim().split(/\s+/) : input.value.trim();
        await saveServerSection(server, profile, 'auth', settings);
        if (profile === activeProfile) {
          discardDraft(identity);
          await load();
          showNotice('인증 설정을 저장했습니다.');
        }
      }, save),
    'small',
  );
  save.disabled = !!server.inherited;
  panel.append(
    summary,
    hint,
    el('div', { class: 'form-grid' }, field('인증 방식', `${server.id}-auth-type`, type), config),
    el(
      'details',
      { 'data-disclosure': `advanced:${server.id}` },
      el('summary', {}, '고급 설정'),
      el(
        'p',
        {},
        'client_auth_method, client_metadata_url, 개별 endpoint를 JSON으로 지정할 수 있습니다.',
      ),
      advanced,
    ),
    el(
      'div',
      { class: 'form-actions' },
      save,
      discardSection(identity, '인증'),
      login,
      auth.type !== 'none' && auth.type !== 'external'
        ? button(
            '저장된 인증 해제',
            () =>
              run(async () => {
                const data = await authCall('logout');
                if (profile === activeProfile) {
                  discardDraft(identity);
                  await load();
                  showNotice(
                    data.revoked
                      ? '서비스 토큰을 철회하고 로컬 인증을 지웠습니다.'
                      : '로컬 인증을 지웠습니다. 환경변수와 서비스 계정 설정은 별도로 관리하세요.',
                  );
                }
              }),
            'quiet small',
          )
        : null,
    ),
    result,
    manual,
  );
  if (server.transport === 'stdio')
    panel.append(
      el(
        'p',
        {},
        'stdio는 서버 자체 로그인이나 등록된 env 매핑을 사용합니다. 필요한 CLI 로그인은 터미널에서 진행하세요.',
      ),
    );
  draw();
  return panel;
}

function renderHubUpdates(panel) {
  const path = '/api/v1/updates';
  const labels = {
    notify: '알림만 받기',
    manual: '수동 확인',
    auto: '자동 업데이트',
    pinned: '현재 버전 고정',
  };
  const states = {
    unchecked: '아직 새 배포본을 확인하지 않았습니다.',
    pinned: '현재 버전을 유지합니다. 확인하려면 먼저 고정을 해제하세요.',
    current: '최신 버전을 사용하고 있습니다.',
    available: '새 배포본을 설치할 수 있습니다.',
    pending: '에이전트가 업데이트를 요청했습니다. 적용할 범위를 확인하세요.',
    updated: '설치했습니다. MCP를 다시 연결하면 새 버전이 적용됩니다.',
    check_failed: '새 버전을 확인하지 못했습니다. 네트워크 연결을 확인하세요.',
    verify_failed: '다운로드 또는 서명 검증에 실패했습니다. GitHub CLI와 네트워크를 확인하세요.',
    install_failed: '설치하지 못했습니다. 로컬 변경과 설치 잠금을 확인하세요.',
    recovery_required:
      '자동 복구에 실패해 수동 업데이트로 바꿨습니다. 다시 설치하기 전에 대상 폴더의 .joongi-backup-*/original과 현재 파일을 확인하세요.',
    partial: '일부 대상은 업데이트하지 못했습니다. 아래에서 사유를 확인하세요.',
    review: '새 에이전트 등록이나 배포 권한 변경을 확인하세요.',
  };
  const resultText = {
    updated: '업데이트 완료',
    shared: 'Windows와 공유',
    external_path: '외부 연결 경로 제외',
    review: '등록 승인 필요',
    local_conflict: '직접 수정했거나 고정한 파일 보호',
    failed: '설치 실패',
    recovery_required: '자동 복구 실패 · 백업 확인 필요',
    unlinked: '다른 Hub에 연결됨',
    unavailable: '설치 경로 확인 필요',
    managed: '관리 중',
    new: '새로 발견',
  };
  async function refresh(body) {
    if (!panel.isConnected || activeProfile !== 'global') return;
    panel.setAttribute('aria-busy', 'true');
    const message = el(
      'p',
      { role: 'status' },
      body?.revision
        ? '서명과 설치 상태를 확인하고 있습니다…'
        : '업데이트 정보를 확인하고 있습니다…',
    );
    panel.replaceChildren(el('h2', {}, 'Hub 업데이트'), message);
    let data;
    try {
      data = await api(path, body ? { method: 'POST', body: JSON.stringify(body) } : {});
    } catch (err) {
      message.textContent = '업데이트 정보를 불러오지 못했습니다.';
      throw err;
    } finally {
      panel.removeAttribute('aria-busy');
    }
    if (!panel.isConnected || activeProfile !== 'global') return;
    if (data.status === 'unmanaged') {
      panel.hidden = true;
      return;
    }
    message.textContent = states[data.status] || '상태를 다시 확인하세요.';
    const mode = el(
      'select',
      { 'aria-label': '업데이트 방식' },
      Object.entries(labels).map(([value, label]) => el('option', { value }, label)),
    );
    mode.value = data.mode;
    mode.onchange = () => {
      if (
        mode.value === 'auto' &&
        !confirm('다음 연결부터 서명을 검증한 공식 배포본을 기존 에이전트에 자동으로 설치할까요?')
      ) {
        mode.value = data.mode;
        return;
      }
      run(() => refresh({ mode: mode.value }), mode);
    };
    const buttons = el('div', { class: 'form-actions' }, mode);
    if (data.mode !== 'pinned')
      buttons.append(
        button('새 버전 확인', () => run(() => refresh({ action: 'check' })), 'small'),
      );
    const version = (sha) => (sha ? sha.slice(0, 10) : '기록 없음');
    panel.append(
      el(
        'p',
        {},
        '설치 ' +
          version(data.current) +
          ' · 공개 ' +
          version(data.latest) +
          (data.checked
            ? ' · ' + new Date(data.checked * 1000).toLocaleString('ko-KR') + ' 확인'
            : ''),
      ),
      buttons,
    );
    const rows = el('div', { class: 'vault-fields' });
    const results = data.result || {};
    for (const [host, agents] of Object.entries({
      local: { ...data.agents, ...results.local },
      windows: results.windows || {},
    })) {
      for (const [name, value] of Object.entries(agents))
        rows.append(
          el(
            'div',
            { class: 'vault-line' },
            el('strong', {}, (host === 'windows' ? 'Windows · ' : '') + name),
            el('span', {}, resultText[value] || value),
          ),
        );
    }
    const details = el('details', {}, el('summary', {}, '에이전트별 상태'), rows);
    panel.append(details);
    if (data.status === 'recovery_required') details.open = true;
    if (
      ['pending', 'review', 'partial', 'available'].includes(data.status) &&
      data.latest &&
      data.mode !== 'pinned'
    ) {
      details.open = true;
      panel.append(
        el(
          'p',
          { class: 'vault-hint' },
          '공식 배포본으로 Hub와 공용 스킬을 업데이트합니다. 새로 발견한 에이전트와 같은 WSL Hub에 연결된 Windows 설치도 포함합니다. 프로젝트 파일은 유지됩니다.',
        ),
        button('확인하고 업데이트', () => run(() => refresh({ revision: data.latest })), 'primary'),
      );
    }
    panel.append(
      el(
        'p',
        {},
        '알림과 자동 업데이트는 stdio 연결 시 하루에 한 번 확인합니다. 자동 모드에서도 새 에이전트 등록은 직접 승인합니다.',
      ),
    );
  }
  run(() => refresh());
}
async function renderConnectionSettings() {
  const profile = activeProfile;
  const updatePanel = el('section', { class: 'panel vault-section', 'aria-label': 'Hub 업데이트' });
  const target = preserveEditor(
    el('div', { 'data-preserve': 'connection-settings' }),
    'connection-settings',
  );
  replacePage(
    title(
      '연결 설정',
      profile === 'global'
        ? '에이전트가 Hub에 연결하는 기본 방식을 선택하세요.'
        : '이 프로젝트의 연결 방식을 선택하세요. 스킬·인증 저장소는 유지됩니다.',
    ),
    profile === 'global' ? updatePanel : null,
    target,
  );
  if (profile === 'global') renderHubUpdates(updatePanel);
  await run(async () => {
    const info = await api('/api/v1/connection');
    if (!target.isConnected || profile !== activeProfile) return;
    const mode = el(
      'select',
      { 'aria-label': 'Hub 연결 방식' },
      el('option', { value: 'stdio' }, 'stdio · 에이전트가 자동 실행'),
      el('option', { value: 'hybrid' }, 'stdio + HTTP · 실행 중인 Hub 공유'),
      el('option', { value: 'http' }, 'HTTP · 서버에 직접 연결'),
    );
    mode.value = info.settings.mode;
    const url = el('input', {
      type: 'url',
      value: info.configured ? info.settings.url : info.runtime.url,
      placeholder: 'http://127.0.0.1:8765',
    });
    const fallback = el(
      'select',
      {},
      el('option', { value: 'stdio' }, 'stdio로 자체 실행'),
      el('option', { value: 'error' }, '오류를 표시하고 연결 중단'),
    );
    fallback.value = info.settings.fallback;
    const inherit = el('input', { type: 'checkbox' });
    inherit.checked = info.inherited;
    const explanation = el('p', { class: 'muted', role: 'status' });
    const fields = el(
      'div',
      { class: 'form-grid' },
      field('연결 방식', 'connection-mode', mode, '', true),
      field('HTTP Hub 주소', 'connection-url', url),
      field('HTTP Hub가 꺼져 있을 때', 'connection-fallback', fallback),
    );
    const help = {
      stdio:
        'HTTP 서버를 찾지 않습니다. 에이전트가 연결할 때 Hub를 실행하고 연결을 닫으면 종료합니다.',
      hybrid:
        '연결을 시작할 때 같은 저장소의 HTTP Hub를 찾습니다. 연결한 뒤에는 방식을 바꾸거나 도구 호출을 다시 실행하지 않습니다.',
      http: '에이전트가 로컬 stdio 브리지를 통해 HTTP Hub에 연결합니다. 브리지가 토큰을 읽습니다. 먼저 HTTP Hub를 실행하세요.',
    };
    const update = () => {
      mode.disabled = profile !== 'global' && inherit.checked;
      url.disabled = mode.disabled || mode.value === 'stdio';
      fallback.disabled = mode.disabled || mode.value !== 'hybrid';
      url.closest('.form-field').hidden = mode.value === 'stdio';
      fallback.closest('.form-field').hidden = mode.value !== 'hybrid';
      explanation.textContent = help[mode.value];
    };
    mode.addEventListener('change', update);
    inherit.addEventListener('change', update);
    update();
    const preview = el('div');
    const save = button(
      '연결 방식 저장',
      () =>
        run(async () => {
          const payload =
            profile !== 'global' && inherit.checked
              ? { inherit: true }
              : { mode: mode.value, url: url.value, fallback: fallback.value };
          await api('/api/v1/connection', {
            method: 'POST',
            headers: { 'X-Hub-Profile': profile },
            body: JSON.stringify(payload),
          });
          if (profile !== activeProfile) return;
          discardDraft('connection-settings');
          await loadProjects();
          await load();
          showNotice(
            '연결 방식을 저장했습니다. 에이전트 등록을 반영한 뒤 MCP 연결이나 세션을 다시 시작하세요.',
          );
        }, save),
      'primary',
    );
    const agents = choices(Object.keys(info.agents));
    const review = el('div', { 'aria-live': 'polite' });
    let generation = 0;
    agents.addEventListener('change', () => {
      generation++;
      review.replaceChildren();
    });
    const plan = button('에이전트 등록 계획 보기', () =>
      run(async () => {
        if (target.dataset.dirty === 'true') throw new Error('연결 방식을 먼저 저장하세요.');
        const id = ++generation;
        const result = await api('/api/v1/connection/plan', {
          method: 'POST',
          headers: { 'X-Hub-Profile': profile },
          body: JSON.stringify({ agents: agents.values() }),
        });
        if (generation !== id || profile !== activeProfile) return;
        const apply = button(
          '에이전트 등록 적용',
          () =>
            run(async () => {
              if (id !== generation || profile !== activeProfile || target.dataset.dirty === 'true')
                throw new Error('연결 설정이 바뀌었습니다. 계획을 다시 확인하세요.');
              await api('/api/v1/connection/apply', {
                method: 'POST',
                headers: { 'X-Hub-Profile': profile },
                body: JSON.stringify({ plan_id: result.id }),
              });
              review.replaceChildren();
              showNotice('에이전트에 연결을 등록했습니다. 새 세션을 시작하세요.');
            }, apply),
          'primary',
        );
        review.replaceChildren(
          el('h3', {}, '변경할 설정 파일'),
          ...result.paths.map((path) => el('p', { class: 'mono' }, path)),
          el(
            'p',
            {},
            '선택한 에이전트의 joongi-hub 항목을 등록합니다. 기존 또는 직접 수정한 같은 이름의 항목은 덮어쓰지 않습니다.',
          ),
          apply,
        );
      }, plan),
    );
    // Registration selections are not unsaved transport edits.
    agents.addEventListener('input', (event) => event.stopPropagation());
    agents.addEventListener('change', (event) => event.stopPropagation());
    let previewId = 0;
    const editorChanged = () => {
      generation++;
      previewId++;
      preview.replaceChildren();
      review.replaceChildren();
      code.textContent = '변경한 연결 방식을 저장하면 새 설정이 표시됩니다.';
      copy.disabled = true;
      windows.disabled = true;
    };
    fields.addEventListener('change', editorChanged);
    fields.addEventListener('input', editorChanged);
    inherit.addEventListener('change', editorChanged);
    const client = el(
      'select',
      { 'aria-label': '설정을 볼 에이전트' },
      ...Object.keys(info.agents).map((name) => el('option', { value: name }, name)),
    );
    client.value = 'codex';
    client.addEventListener('input', (event) => event.stopPropagation());
    const code = el('pre');
    const snippet = (agent, config) => {
      if (agent === 'codex') {
        return (
          '[mcp_servers."joongi-hub"]\ncommand = ' +
          JSON.stringify(config.command) +
          '\nargs = ' +
          JSON.stringify(config.args)
        );
      }
      return JSON.stringify(
        { [agent === 'opencode' ? 'mcp' : 'mcpServers']: { 'joongi-hub': config } },
        null,
        2,
      );
    };
    const drawCode = () => {
      previewId++;
      preview.replaceChildren();
      if (target.dataset.dirty !== 'true')
        code.textContent = snippet(client.value, info.agents[client.value]);
    };
    client.addEventListener('change', (event) => {
      event.stopPropagation();
      drawCode();
    });
    drawCode();
    const copy = button(
      '연결 설정 복사',
      () =>
        run(async () => {
          await navigator.clipboard.writeText(code.textContent);
          showNotice('연결 설정을 복사했습니다. 선택한 에이전트의 MCP 설정 형식에 맞춰 넣으세요.');
        }),
      'small',
    );
    const distro = el('input', { value: info.wsl_distribution || '', placeholder: '예: Ubuntu' });
    distro.addEventListener('input', (event) => {
      event.stopPropagation();
      previewId++;
      preview.replaceChildren();
    });
    distro.addEventListener('change', (event) => event.stopPropagation());
    const windows = button(
      'Windows용 WSL 연결 생성',
      () =>
        run(async () => {
          const distribution = distro.value.trim();
          if (!distribution) throw new Error('WSL 배포판 이름을 입력하세요.');
          const id = ++previewId;
          const data = await api('/api/v1/connection?wsl=' + encodeURIComponent(distribution), {
            headers: { 'X-Hub-Profile': profile },
          });
          if (id !== previewId || profile !== activeProfile || target.dataset.dirty === 'true')
            return;
          const text = snippet(client.value, data.agents[client.value]);
          preview.replaceChildren(
            el(
              'p',
              {},
              'Windows 에이전트의 MCP 서버 항목에 넣으세요. 아래 자동 등록은 현재 환경의 설정을 변경하므로 Windows 설정에는 별도로 복사해야 합니다.',
            ),
            el('pre', {}, text),
            button(
              'Windows용 설정 복사',
              () =>
                run(async () => {
                  await navigator.clipboard.writeText(text);
                  showNotice('Windows용 연결 설정을 복사했습니다.');
                }),
              'small',
            ),
          );
        }),
      'small',
    );
    target.append(
      el(
        'section',
        { class: 'form-panel' },
        profile !== 'global'
          ? el('label', { class: 'checkbox-label' }, inherit, ' 공용 기본 설정 따르기')
          : null,
        fields,
        explanation,
        el('div', { class: 'form-actions' }, save),
      ),
      el(
        'details',
        { class: 'compat-detail' },
        el('summary', {}, '이 범위의 상태 저장소'),
        el('pre', {}, info.state_dir),
        el('p', {}, '연결 방식이 달라져도 이 저장소의 설정·인증·기록을 사용합니다.'),
      ),
      el(
        'section',
        { class: 'section' },
        el('h2', {}, profile === 'global' ? '내 에이전트에 등록' : '이 프로젝트에 등록'),
        el(
          'p',
          {},
          '현재 환경에서 선택한 에이전트의 설정만 변경합니다. 설치할 스킬 선택은 스킬 라이브러리에서 관리합니다.',
        ),
        agents,
        plan,
        review,
      ),
      el(
        'details',
        { class: 'compat-detail' },
        el('summary', {}, '수동 연결 설정'),
        el(
          'p',
          {},
          '기존 설정 파일이 있으면 joongi-hub 항목만 추가하세요. 같은 이름의 설정이 이미 있는지 먼저 확인하세요.',
        ),
        client,
        code,
        copy,
        el(
          'details',
          {},
          el('summary', {}, 'Windows 에이전트에서 WSL 사용'),
          field('WSL 배포판 이름', 'wsl-distribution', distro),
          windows,
          preview,
        ),
      ),
      el(
        'details',
        { class: 'compat-detail' },
        el('summary', {}, '웹 UI 실행·종료'),
        el(
          'p',
          {},
          `${panelMode === 'temporary' ? '이 창은 임시 설정 화면입니다. 닫으면 웹만 정리되며 stdio는 유지됩니다. 상시 웹은 joongi-hub open으로 시작하세요.' : '웹 탭을 닫아도 HTTP Hub는 계속 실행됩니다. 중지하면 HTTP로 연결된 에이전트와 진행 중인 작업도 영향을 받습니다.'}`,
        ),
        el(
          'pre',
          {},
          'joongi-hub start\njoongi-hub stop\njoongi-hub restart\njoongi-hub status\njoongi-hub open',
        ),
        panelMode === 'temporary'
          ? null
          : button(
              'HTTP Hub 중지 확인',
              () => {
                const confirm = el(
                  'div',
                  { class: 'notice' },
                  el(
                    'p',
                    {},
                    'HTTP 연결과 실행 중인 작업이 종료됩니다. 다시 켜려면 터미널에서 joongi-hub start를 실행하세요.',
                  ),
                  button(
                    'HTTP Hub 중지',
                    () =>
                      run(async () => {
                        await api('/api/v1/runtime/stop', {
                          method: 'POST',
                          body: JSON.stringify({ instance: info.runtime.instance }),
                        });
                        workspaceStatus = 'error';
                        workspaceError =
                          'HTTP Hub를 중지했습니다. joongi-hub start로 다시 실행하세요.';
                        render();
                      }),
                    'danger',
                  ),
                  button('취소', () => confirm.remove()),
                );
                target.append(confirm);
              },
              'quiet small',
            ),
      ),
    );
    for (const group of target.querySelectorAll('details')) {
      group.addEventListener('input', (event) => event.stopPropagation());
      group.addEventListener('change', (event) => event.stopPropagation());
    }
  });
}

function setupPanelLifetime() {
  if (!panelSetup)
    panelSetup = configurePanelLifetime().catch((error) => {
      panelSetup = null;
      throw error;
    });
  return panelSetup;
}
async function configurePanelLifetime() {
  const info = await api('/api/v1/panel', { headers: { 'X-Hub-Profile': 'global' } });
  panelMode = info.mode;
  applyComponents(info.components);
  if (panelMode !== 'temporary') return;
  let ended = false;
  const body = () => JSON.stringify({ page: panelPage });
  const heartbeat = () =>
    api('/api/v1/panel/heartbeat', {
      method: 'POST',
      body: body(),
      headers: { 'X-Hub-Profile': 'global' },
    });
  await heartbeat();
  const timer = setInterval(() => {
    if (!ended)
      heartbeat().catch(() => {
        clearInterval(timer);
        showNotice(
          '임시 설정 연결이 끝났습니다. 에이전트에 설정 화면을 다시 열어 달라고 요청하세요.',
          true,
        );
      });
  }, 20000);
  const release = () => {
    if (ended) return;
    ended = true;
    clearInterval(timer);
    fetch('/api/v1/panel/close', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Hub-Token': csrfToken },
      body: body(),
      keepalive: true,
    }).catch(() => {});
  };
  window.addEventListener('pagehide', release);
  window.addEventListener('pageshow', (event) => {
    if (event.persisted && ended) location.reload();
  });
  const banner = el(
    'aside',
    { class: 'notice', id: 'temporary-panel' },
    el(
      'p',
      {},
      setupRequest
        ? '이 창을 닫아도 에이전트 연결과 실행 중인 작업은 유지됩니다.'
        : '임시 설정 창입니다. 설정은 저장되며, 창을 닫으면 약 5초 뒤 웹만 종료됩니다. stdio 연결은 유지됩니다.',
    ),
    button(
      '이 설정 창 닫기',
      () => {
        release();
        workspaceStatus = 'closed';
        ++loadCounter;
        clearInterval(statePoll);
        clearTimeout(searchTimer);
        document.body.replaceChildren(
          el(
            'main',
            { class: 'main' },
            el('h1', {}, '설정 창 연결을 종료했습니다.'),
            el(
              'p',
              {},
              '이 창을 닫아도 됩니다. 다른 설정 창이 없다면 임시 웹이 종료되며 stdio는 유지됩니다.',
            ),
          ),
        );
      },
      'small',
    ),
  );
  notice.before(banner);
}

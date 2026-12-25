'use strict';

window.createProjectSetup = ({ el, api, button, badge, run, choices, getProfile, refresh }) => {
  const route = '/api/v1/project-setup';
  const note = (message) => el('p', { class: 'setup-note' }, message);
  function scope(skills, servers, project = {}, manual = false, saved = null, launching = false) {
    const existing = Boolean(project.id);
    const exceeded = skills.length > 100 || servers.length > 100;
    const skillsByName = skills.map((s) => (typeof s === 'string' ? s : s.name));
    const serverIds = servers.map((s) => (typeof s === 'string' ? s : s.id));
    const list = (items, selected = []) =>
      choices(
        [
          ...items,
          ...selected
            .filter((x) => !items.includes(x))
            .map((id) => ({ id, name: id + ' · 현재 사용 불가' })),
        ],
        existing || saved ? selected : exceeded ? [] : items,
      );
    const skillList = list(
        skillsByName,
        saved ? saved.common_skills.filter((k) => skillsByName.includes(k)) : project.common_skills,
      ),
      serverList = list(
        serverIds,
        saved ? saved.common_servers.filter((k) => serverIds.includes(k)) : project.common_servers,
      );
    const values = () => ({
      common_skills: skillList.values(),
      common_servers: serverList.values(),
    });
    const mode = el(
      'select',
      { 'aria-label': '이 프로젝트에서 쓸 공용 항목' },
      exceeded ? null : el('option', { value: 'all' }, '현재 공용 목록 사용'),
      el('option', { value: 'some' }, '직접 선택'),
      el('option', { value: 'none' }, '프로젝트 전용 항목만 사용'),
    );
    mode.value = saved
      ? saved.mode === 'all' &&
        (values().common_skills.length !== skillsByName.length ||
          values().common_servers.length !== serverIds.length)
        ? 'some'
        : saved.mode
      : existing || exceeded
        ? 'some'
        : 'all';
    const title = el('summary', {}),
      section = el(
        'details',
        { class: 'setup-pick' },
        title,
        el('h3', {}, '가져올 공용 스킬'),
        skillList,
        el('h3', {}, '가져올 공용 MCP'),
        serverList,
      );
    const total = () => {
      const v = values();
      title.textContent =
        '스킬 ' +
        v.common_skills.length +
        '개 · MCP ' +
        v.common_servers.length +
        '개 확인 및 변경';
    };
    const mark = (list, available) => {
      for (const box of list.querySelectorAll('input'))
        box.checked = mode.value === 'all' && available.includes(box.value);
    };
    let previous = values();
    mode.onchange = () => {
      if (mode.value === 'some' && previous) {
        for (const [items, active] of [
          [skillList, previous.common_skills],
          [serverList, previous.common_servers],
        ])
          for (const box of items.querySelectorAll('input'))
            box.checked = active.includes(box.value);
      } else if (mode.value !== 'some') {
        mark(skillList, skillsByName);
        mark(serverList, serverIds);
      }
      section.open = mode.value === 'some';
      total();
    };
    section.onchange = () => {
      mode.value = 'some';
      previous = values();
      total();
    };
    section.open = manual || mode.value === 'some';
    total();
    return {
      values,
      snapshot: () => ({ ...values(), mode: mode.value }),
      node: el(
        'div',
        { class: 'setup-scope' },
        el('div', { class: 'setup-scope-row' }, el('strong', {}, '공용 스킬과 MCP'), mode),
        section,
        exceeded && !existing
          ? note('항목이 많아 직접 선택해야 합니다. 종류별로 최대 100개까지 고를 수 있습니다.')
          : null,
        note(
          '지금 선택한 목록만 연결합니다. 새 항목은 직접 추가하세요. 로그인 정보는 복사하지 않습니다.' +
            (launching ? ' 이번 실행의 키는 환경변수에서 따로 고릅니다.' : ''),
        ),
      ),
    };
  }

  function variable(item, plan, preview, previous) {
    const inputs = el('div', { class: 'setup-fill' });
    const source = el('select', { 'aria-label': item.name + ' 출처' });
    function option(value, label) {
      source.append(el('option', { value }, label));
    }
    function label(ref) {
      const [, area, alias, field] = ref.match(/^hub:\/\/(global|project)\/([^/]+)\/([^?]+)/) || [];
      const expiry = plan.options[ref];
      return [
        area === 'global' ? '공용' : '프로젝트',
        alias,
        field,
        expiry ? new Date(expiry * 1000).toLocaleDateString('ko-KR') + ' 만료' : null,
      ]
        .filter(Boolean)
        .join(' · ');
    }
    for (const ref of Object.keys(plan.options)) option(ref, label(ref));
    if (item.source.endsWith('?fallback=dotenv'))
      option(item.source, '.env · ' + item.source.split('/')[3] + ' 별칭 없음');
    if (item.live) option('dotenv-live', '이 폴더의 .env');
    if (['SESSION_SECRET', 'COOKIE_SECRET', 'JWT_SECRET'].includes(item.name))
      option('generate', '이번 실행에 쓸 난수 생성');
    option('input', '이번에만 입력');
    option('omit', '전달하지 않음');
    source.value = previous ? previous.get(item.name) || 'omit' : item.source;
    if (source.selectedIndex < 0) source.value = 'omit';
    source.disabled = preview;
    const value = el('input', {
      type: 'password',
      'aria-label': item.name + ' 값',
      autocomplete: 'new-password',
      placeholder: '이 창에서만 입력',
      spellcheck: 'false',
      maxlength: '32768',
    });
    const hint = item.note && !preview ? note(item.note) : null;
    function sync() {
      if (hint) hint.hidden = source.value !== item.source;
      value.value = '';
      value.required = !preview && source.value === 'input';
      inputs.replaceChildren(...(value.required ? [value] : []));
      inputs.hidden = !value.required;
    }
    source.onchange = sync;
    sync();
    const row = el(
      'div',
      { class: 'setup-variable' },
      el('code', {}, item.name),
      source,
      inputs,
      hint,
    );
    return {
      row,
      selected: () => [item.name, source.value],
      read: () => [
        item.name,
        { source: source.value, ...(source.value === 'input' ? { value: value.value } : {}) },
      ],
    };
  }

  function commandEditor(plan, update) {
    const args = el('div', { class: 'setup-args' });
    function add(text) {
      const input = el('input', {
        'aria-label': args.children.length ? '명령 인수' : '실행 파일',
        value: text,
        autocomplete: 'off',
        spellcheck: 'false',
      });
      const wrapper = el(
        'div',
        { class: 'setup-arg' },
        input,
        args.children.length ? button('삭제', () => wrapper.remove(), 'small') : null,
      );
      args.append(wrapper);
      return input;
    }
    for (const piece of plan.command.length ? plan.command : ['']) add(piece);
    const preview = button(
      '명령 다시 확인',
      () => update([...args.querySelectorAll('input')].map((n) => n.value)),
      'small',
    );
    return el(
      'details',
      { class: 'setup-edit', ...(plan.warning ? { open: '' } : {}) },
      el('summary', {}, '명령 수정'),
      note(
        '실행 파일과 인수를 한 칸에 하나씩 적으세요. 키는 아래 환경변수로 전달하세요. 명령을 바꾸면 입력한 값은 지워집니다.',
      ),
      args,
      el(
        'div',
        { class: 'form-actions' },
        button('+ 인수', () => add('').focus(), 'small'),
        preview,
      ),
    );
  }
  const states = {
    running: '실행 중',
    registered: '등록 확인',
    stopping: '중지 중',
    stopped: '중지됨',
    failed: '실행 실패',
    denied: '거절됨',
    reviewed: '확인 완료',
    completed: '실행 완료',
  };
  function mount(host) {
    const profile = getProfile(),
      cards = new Map();
    let sequence = 0;
    const valid = () => host.isConnected && profile === getProfile();
    async function post(id, action, props = {}) {
      if (!valid()) throw new Error('프로젝트 범위가 바뀌었습니다.');
      return api(route, {
        method: 'POST',
        body: JSON.stringify({ id, action, profile, ...props }),
      });
    }
    function lockForm(card) {
      const enabled = [...card.querySelectorAll('button:enabled,input:enabled,select:enabled')];
      for (const field of enabled) field.disabled = true;
      return () => {
        for (const field of enabled) field.disabled = false;
      };
    }
    const marker = (row) => '요청 ' + row.id.slice(0, 8);
    const expiry = (row) =>
      note(
        marker(row) +
          ' · ' +
          new Date(row.expires * 1000).toLocaleTimeString('ko-KR') +
          '까지 검토할 수 있습니다.',
      );
    function decision(card, row, action, body = {}) {
      if (card.getAttribute('aria-busy') === 'true') return;
      card.setAttribute('aria-busy', 'true');
      const unlock = lockForm(card);
      const report = card.querySelector('.setup-report');
      report.textContent = action === 'approve' ? '확인하고 있습니다…' : '처리하고 있습니다…';
      run(async () => {
        let result;
        try {
          result = await post(row.id, action, body);
        } catch (error) {
          if (card.contains(report)) {
            card.querySelectorAll('input[type=password]').forEach((n) => (n.value = ''));
            report.textContent = error.message;
            report.classList.add('setup-error');
            unlock();
            const confirm = card.querySelector('.setup-confirm');
            if (confirm) confirm.disabled = true;
          } else throw error;
          return;
        } finally {
          card.removeAttribute('aria-busy');
        }
        if (!valid() || !card.isConnected) return;
        sequence++;
        if (action === 'dismiss') {
          cards.delete(row.id);
          card.remove();
        } else {
          renderOutcome(card, { ...row, ...result });
          if (result.created) await refresh();
        }
        await sync();
      });
    }
    function renderOutcome(card, row) {
      delete card.snapshot;
      card.dataset.status = row.status;
      const running = ['running', 'stopping'].includes(row.status);
      const action = running ? 'stop' : 'dismiss';
      const control = button(
        running ? '중지' : '목록에서 닫기',
        () => decision(card, row, action),
        'small',
      );
      control.disabled = row.status === 'stopping';
      card.replaceChildren(
        el(
          'div',
          { class: 'setup-scope-row' },
          el(
            'strong',
            { role: 'status' },
            row.registered === false && row.status === 'failed'
              ? '등록 실패'
              : states[row.status] || row.status,
          ),
          control,
        ),
        note(marker(row)),
        el('code', { class: 'setup-root' }, row.root),
        note(
          [
            row.created ? '프로젝트를 등록했습니다.' : null,
            row.status === 'running'
              ? '프로세스를 시작했습니다. 서버의 응답 여부는 별도 확인이 필요합니다.'
              : null,
            row.status === 'failed' && row.started === false
              ? row.registered === false
                ? '등록에 실패했습니다. 폴더와 저장 권한을 확인하세요. 프로그램은 실행하지 않았습니다.'
                : '프로그램이 시작되지 않았습니다. 명령과 키를 확인하고 다시 제안해 주세요.'
              : null,
            row.status === 'reviewed' ? '변경 사항 없이 미리보기를 마쳤습니다.' : null,
            row.status === 'denied' ? '요청을 적용하지 않았습니다.' : null,
            row.exit_code != null ? '종료 코드 ' + row.exit_code : null,
          ]
            .filter(Boolean)
            .join(' '),
        ),
        el('div', { class: 'setup-report', role: 'status' }),
      );
    }
    function form(card, row, plan) {
      const preview = plan.intent === 'preview',
        launch = plan.intent === 'run';
      const project = plan.project;
      const saved = card.snapshot?.();
      const shared =
        plan.existing || preview
          ? null
          : scope(plan.skills, plan.servers, {}, false, saved?.scope, launch);
      const entries = (plan.variables || []).map((v) => variable(v, plan, preview, saved?.sources));
      card.snapshot = () => ({
        scope: shared?.snapshot(),
        sources: new Map(entries.map((v) => v.selected())),
      });
      const actionName = preview
        ? '확인하고 닫기'
        : launch
          ? '승인하고 실행'
          : plan.existing
            ? '등록 확인'
            : '승인하고 등록';
      const cancel = button('거절', () => decision(card, row, 'deny'), 'quiet');
      const retry = button(
        '다시 검토',
        () => {
          const command = editor
            ? [...editor.querySelectorAll('.setup-args input')].map((input) => input.value)
            : null;
          review(
            card,
            row,
            command?.length && (command[0] || plan.command.length) ? command : null,
          );
        },
        'small',
      );
      const action = el('form', {
        autocomplete: 'off',
        class: preview || launch ? 'setup-plan' : 'setup-only',
        onSubmit: (e) => e.preventDefault(),
      });
      const accept = button(
        actionName,
        () => {
          if (accept.disabled || !valid() || !action.reportValidity()) return;
          decision(card, row, 'approve', {
            revision: plan.revision,
            ...(shared ? shared.values() : {}),
            ...(launch ? { variables: Object.fromEntries(entries.map((v) => v.read())) } : {}),
          });
        },
        'primary setup-confirm',
      );
      accept.disabled = launch && !plan.executable;
      const command = plan.command
        ?.map((arg) => (/\s|["']/.test(arg) ? JSON.stringify(arg) : arg))
        .join(' ');
      const editor = launch ? commandEditor(plan, (args) => review(card, row, args)) : null;
      editor?.addEventListener('input', () => {
        accept.disabled = true;
      });
      editor?.addEventListener('click', (event) => {
        if (event.target.closest('button')) accept.disabled = true;
      });
      const picked = plan.existing
        ? project.common_skills.length +
          '개 스킬 · MCP ' +
          project.common_servers.length +
          '개를 그대로 사용합니다.'
        : null;
      action.append(
        el(
          'div',
          { class: 'setup-scope-row' },
          el(
            'h2',
            {},
            preview ? '변경 사항 미리보기' : launch ? '실행 전 확인' : '프로젝트 등록 확인',
          ),
          badge(plan.existing ? '등록된 프로젝트' : '새 프로젝트'),
        ),
        el(
          'div',
          { class: 'setup-identity' },
          el('strong', {}, project.name + (project.name !== project.id ? ' · ' + project.id : '')),
          el('code', { class: 'setup-root' }, project.root),
        ),
        expiry(row),
        note(
          preview
            ? '미리보기만 합니다. 등록하거나 실행하지 않습니다.'
            : (plan.existing ? '기존 등록을 유지합니다. ' : '이 폴더를 Hub에 등록합니다. ') +
                (launch ? '아래 명령을 한 번 실행합니다.' : '프로그램은 실행하지 않습니다.') +
                ' 에이전트 연결 설정은 그대로입니다.',
        ),
      );
      const catalog = shared
        ? shared.node
        : el(
            'div',
            { class: 'setup-scope' },
            el('strong', {}, '공용 스킬과 MCP'),
            note(
              picked ||
                '등록할 때 스킬 ' +
                  plan.skills.length +
                  '개와 MCP ' +
                  plan.servers.length +
                  '개 중에서 고를 수 있습니다.',
            ),
          );
      const sharedNotice = el('p', { class: 'setup-selection', role: 'status' });
      function summarize() {
        const sending = entries
          .map((v) => v.selected())
          .filter(([, s]) => s.startsWith('hub://global/') && !s.endsWith('?fallback=dotenv'));
        sharedNotice.hidden = !sending.length;
        sharedNotice.textContent =
          (preview ? '공용 키 사용 제안  ' : '이번 실행에 전달할 공용 키  ') +
          sending.map(([name, ref]) => ref.split('/')[3] + ' → ' + name).join(', ');
      }
      summarize();
      action.addEventListener('change', summarize);
      if (launch || preview) {
        action.append(
          el(
            'section',
            { class: 'setup-run' },
            el('h3', {}, '실행 명령'),
            command ? el('code', { class: 'setup-command' }, command) : null,
            plan.executable ? note('실행 파일  ' + plan.executable) : null,
            plan.warning ? el('p', { class: 'setup-error' }, plan.warning) : null,
            editor,
          ),
          el(
            'div',
            { class: 'setup-cost' },
            el('strong', {}, '예상 비용'),
            el(
              'div',
              {},
              el(
                'strong',
                {},
                'Hub 이용료 0원 · ' +
                  (plan.estimate
                    ? '외부 예상 ' + plan.estimate.estimated_total + ' ' + plan.estimate.currency
                    : '외부 요금 미정'),
              ),
              plan.estimate
                ? note(
                    '요청에 적은 단가 ' +
                      plan.estimate.per_call +
                      ' ' +
                      plan.estimate.currency +
                      ' × ' +
                      plan.estimate.calls +
                      '회 기준입니다. 실제 청구액과 다를 수 있습니다.',
                  )
                : null,
              note(
                (plan.estimate
                  ? ''
                  : preview
                    ? '다음 요청에 건당 단가와 예상 호출 횟수를 포함하면 금액을 볼 수 있습니다. '
                    : '금액을 먼저 확인하려면 거절한 뒤 건당 단가와 예상 호출 횟수를 포함해 다시 요청하세요. ') +
                  'Hub는 CPU와 메모리를 제한하지 않습니다.',
              ),
            ),
          ),
          el(
            'section',
            { class: 'setup-env' },
            el('h3', {}, '환경변수'),
            entries.length ? entries.map((v) => v.row) : note('전달할 환경변수가 없습니다.'),
            plan.blocked?.length
              ? note('Hub에서 전달하지 않는 항목  ' + plan.blocked.join(', '))
              : null,
          ),
          catalog,
          preview
            ? el(
                'aside',
                { class: 'setup-risk' },
                el('strong', {}, '미리보기에서는 키를 전달하지 않습니다.'),
                sharedNotice,
                note(
                  '실행을 요청할 때 키의 출처를 바꾸거나 이번에 쓸 값을 직접 입력할 수 있습니다.',
                ),
              )
            : el(
                'aside',
                { class: 'setup-risk' },
                el('strong', {}, '신뢰하는 코드인지 확인하세요.'),
                sharedNotice,
                note(
                  '이 프로그램과 하위 프로세스는 격리되지 않습니다. 선택한 값과 폴더의 .env를 읽을 수 있습니다.',
                ),
                note(
                  '입력값과 실행 구성은 저장하지 않습니다. ' +
                    (row.stateless
                      ? '이 HTTP 요청은 최대 1시간 실행됩니다.'
                      : '에이전트 연결이 끝나면 실행 중인 작업을 중지합니다.'),
                ),
              ),
        );
      } else
        action.append(
          catalog,
          note('Hub 등록 비용 0원 · 외부 서비스에 로그인하거나 키를 연결하지 않습니다.'),
        );
      action.append(
        el('div', { class: 'setup-report', role: 'status' }),
        el('div', { class: 'form-actions' }, retry, cancel, accept),
      );
      card.replaceChildren(action);
      if (saved || row.id === host.dataset.focusRequest) {
        card.tabIndex = -1;
        card.focus({ preventScroll: true });
        card.scrollIntoView({ block: 'start' });
      }
      if (saved)
        card.querySelector('.setup-report').textContent =
          '다시 검토했습니다. 직접 입력한 값은 지웠습니다. 출처와 명령을 확인하세요.';
    }
    async function review(card, row, command) {
      if (!valid() || !card.isConnected || card.getAttribute('aria-busy') === 'true') return;
      card.setAttribute('aria-busy', 'true');
      const unlock = lockForm(card);
      card.querySelector('.setup-report').textContent = '설정을 확인하고 있습니다…';
      try {
        const plan = await post(row.id, 'review', command ? { command } : {});
        if (valid() && card.isConnected && card.dataset.status === 'pending') form(card, row, plan);
      } catch (error) {
        const report = card.querySelector('.setup-report');
        if (report) {
          report.textContent = error.message;
          report.classList.add('setup-error');
        }
      } finally {
        unlock();
        card.removeAttribute('aria-busy');
      }
    }
    function pending(card, row) {
      card.dataset.status = 'pending';
      card.replaceChildren(
        el(
          'h2',
          {},
          { preview: '프로젝트 미리보기', register: '등록 요청', run: '실행 요청' }[row.intent],
        ),
        el('code', { class: 'setup-root' }, row.root),
        expiry(row),
        note(
          row.intent === 'register'
            ? '경로와 사용할 공용 항목을 확인합니다.'
            : '이 폴더의 설정에서 실행 명령과 환경변수 이름을 확인합니다.',
        ),
        el('div', { class: 'setup-report', role: 'status' }),
        el(
          'div',
          { class: 'form-actions' },
          button('거절', () => decision(card, row, 'deny'), 'quiet'),
          button('내용 확인', () => review(card, row), 'primary'),
        ),
      );
    }
    async function sync() {
      if (!valid()) return;
      const cursor = ++sequence;
      const result = await api(route);
      if (cursor !== sequence || !valid()) return;
      for (const [id, card] of cards) {
        if (!result.requests.some((item) => item.id === id)) {
          cards.delete(id);
          if (card.dataset.status !== 'pending') {
            card.remove();
            continue;
          }
          delete card.snapshot;
          card.dataset.status = 'closed';
          card.replaceChildren(
            el('strong', { role: 'status' }, marker({ id }) + ' · 검토 종료'),
            note(
              '다른 창에서 처리했거나 요청이 만료되어 입력한 값을 지웠습니다. 다시 실행하기 전에 에이전트에게 처리 결과를 확인하세요.',
            ),
            button(
              '목록에서 닫기',
              () => {
                card.remove();
                host.hidden = !host.childElementCount;
              },
              'small',
            ),
          );
        }
      }
      for (const row of result.requests) {
        let card = cards.get(row.id);
        if (!card) {
          card = el('section', { class: 'setup-card', 'data-setup': row.id });
          cards.set(row.id, card);
          host.append(card);
        }
        if (card.dataset.status === row.status || card.getAttribute('aria-busy') === 'true')
          continue;
        if (row.status !== 'pending') {
          renderOutcome(card, row);
          continue;
        }
        pending(card, row);
        if (row.id === host.dataset.focusRequest) {
          host.prepend(card);
          run(() => review(card, row));
        }
      }
      host.hidden = !host.childElementCount;
    }
    async function poll() {
      if (!valid()) return;
      if (!document.hidden) await run(sync);
      if (valid())
        window.setTimeout(
          poll,
          [...cards.values()].some((c) => ['running', 'stopping'].includes(c.dataset.status))
            ? 1200
            : 3500,
        );
    }
    run(poll);
  }
  return { mount, scope };
};

'use strict';

window.createSecretView = ({
  el,
  field,
  button,
  api,
  run,
  showNotice,
  title,
  replacePage,
  getProfile,
}) =>
  function renderSecrets() {
    const scope = getProfile(),
      root = el('div', { class: 'vault-view' });
    replacePage(
      title('비밀 관리', '현재 범위에 등록한 자격 증명과 에이전트 사용 권한을 관리합니다.'),
      root,
    );
    const kinds = {
      api_key: 'API Key',
      bearer: 'Bearer 토큰',
      basic: 'Basic 인증',
      access_key: 'Access Key',
      aws_sso: 'AWS SSO',
      database: '데이터베이스',
      private_key: '개인키',
      custom: '사용자 정의',
    };
    const modes = {
      project: '프로젝트 환경 전용',
      https: 'HTTPS GET',
      aws: 'AWS S3 버킷 접근 확인',
      docker: '격리된 Docker 검사',
    };
    const names = {
      key: 'API Key',
      token: '토큰',
      username: '사용자 이름',
      password: '비밀번호',
      host: '호스트',
      port: '포트',
      access_key_id: 'Access Key ID',
      secret_access_key: 'Secret Access Key',
      session_token: 'Session Token (선택)',
      profile: '로그인한 AWS CLI SSO 프로필',
      private_key: '개인키',
      passphrase: '암호 (선택)',
      json: 'JSON 객체 (문자열 값)',
    };
    const events = {
      configure: '구성 보관',
      run: '구성 실행',
      forget: '구성 삭제',
      export: '.env 내보내기',
      cleanup: '.env 원본 삭제',
      enable: '켜기',
      disable: '끄기',
      clear: '전체 회수',
      revoke: '저장 항목 삭제',
      request: '사용 승인',
      save: '저장·교체',
      schedule: '교체 예약',
      rotate: '예약 교체',
      cancel_rotation: '예약 취소',
      use: '사용 시도',
      release: '권한 회수',
      disconnect: '연결 종료',
    };
    const at = (t) => new Date(t * 1000).toLocaleString('ko-KR');
    const select = (options) =>
      el(
        'select',
        {},
        Object.entries(options).map(([value, label]) => el('option', { value }, label)),
      );
    const section = (text, ...children) =>
      el('section', { class: 'panel vault-section' }, el('h2', {}, text), ...children);
    const line = (text, sub, ...buttons) =>
      el(
        'div',
        { class: 'vault-line' },
        el('div', {}, el('strong', {}, text), el('p', {}, sub)),
        el('div', { class: 'form-actions' }, buttons),
      );
    const current = () => root.isConnected && getProfile() === scope;
    const endpoint = '/api/v1/secrets';
    let seq = 0;
    function submit(label, get, warning = '', css = 'small', path = endpoint) {
      const b = button(
        label,
        () =>
          run(async () => {
            if (!current() || (warning && !window.confirm(warning))) return;
            const body = { ...get(), profile: scope };
            try {
              await api(path, { method: 'POST', body: JSON.stringify(body) });
              if (current()) {
                showNotice('비밀 관리에 반영했습니다.');
                renderSecrets();
              }
            } finally {
              delete body.values;
              delete body.variables;
            }
          }, b),
        css,
      );
      return b;
    }
    run(async () => {
      const data = await api(endpoint);
      if (!current()) return;
      const available = !['unavailable', 'temporary'].includes(data.storage);
      const storage = available
        ? {
            'wsl-windows-dpapi': 'WSL · Windows DPAPI',
            'windows-dpapi': 'Windows DPAPI',
            'linux-secret-service': 'Linux · Secret Service',
            'macos-keychain': 'macOS Keychain',
          }[data.storage] || data.storage
        : 'OS 저장소를 찾지 못했습니다. 임시 사용만 가능합니다.';
      root.append(
        section(
          scope === 'global' ? '공용' : scope,
          line(
            data.enabled ? '비밀 관리 켜짐' : '비밀 관리 꺼짐',
            storage,
            submit(
              data.enabled ? '끄기' : '비밀 관리 켜기',
              () => ({ action: data.enabled ? 'disable' : 'enable' }),
              data.enabled ? '이 범위의 사용 권한을 모두 회수합니다. 저장 항목은 남습니다.' : '',
              data.enabled ? 'small' : 'primary',
            ),
          ),
        ),
      );
      if (scope !== 'global' && data.enabled) {
        const path = '/api/v1/environment';
        const panel = section('프로젝트 환경');
        root.append(panel);
        run(async () => {
          const e = await api(path);
          if (!current()) return;
          const send = (label, get, warning = '', css = 'small') =>
            submit(label, get, warning, css, path);
          const note = (text) => el('p', {}, text);
          const risk =
            '이 프로젝트의 코드와 하위 프로세스가 선택한 값을 읽을 수 있습니다. 신뢰하는 코드에서만 허용하세요.';
          panel.append(
            note(e.root),
            note('필요한 변수만 골라 실행 구성에 연결하세요. .env 원본은 그대로 유지됩니다.'),
          );
          function setup(req, existing) {
            const id = 'recipe-' + ++seq + '-';
            const name = el('input', { autocomplete: 'off' });
            name.value = req?.name || existing || 'dev';
            name.readOnly = !!(req || existing);
            const mode = select({
              process: '프로세스 환경변수',
              file: '임시 .env 파일',
              ...(!req?.command?.length && Object.keys(e.compose).length
                ? { compose: '실행 작업 · Compose secrets' }
                : {}),
            });
            const argv = el('input', {
              autocomplete: 'off',
              placeholder: '["npm","run","dev"]',
            });
            if (req?.command?.length) {
              argv.value = JSON.stringify(req.command);
              argv.readOnly = true;
            }
            const remember = el('input', { type: 'checkbox' }),
              auto = el('input', { type: 'checkbox' });
            const rows = el('div', { class: 'vault-fields' });
            const sources = { skip: '사용 안 함', input: '직접 입력' };
            for (const [alias, item] of Object.entries(data.saved)) {
              if (data.expired?.includes(alias)) continue;
              for (const key of e.fields[item.kind])
                sources['hub://project/' + alias + '/' + key] = alias + ' / ' + key;
            }
            const suggested = new Map();
            for (const [alias, item] of Object.entries(data.saved)) {
              if (item.preset !== name.value || data.expired?.includes(alias)) continue;
              for (const [key, f] of Object.entries(item.env || {})) {
                const src = 'hub://project/' + alias + '/' + f;
                suggested.set(key, suggested.has(key) ? null : src);
              }
            }
            for (const [key, src] of Object.entries(req?.bindings || {})) suggested.set(key, src);
            const variables = new Map();
            function add(key, source) {
              if (!/^[a-zA-Z_][a-zA-Z_0-9]{0,79}$/.test(key) || variables.has(key)) return;
              const choice = select({
                ...sources,
                ...(source === 'dotenv' ? { dotenv: '.env에서 복사' } : {}),
              });
              const value = el('input', {
                type: 'password',
                autocomplete: 'new-password',
                'aria-label': key + ' 값',
              });
              const ref = e.references[key];
              const src = suggested.get(key);
              choice.value =
                req &&
                src &&
                (src === 'input' || Object.hasOwn(sources, src)) &&
                (!ref || ref === src) &&
                source !== 'dotenv'
                  ? src
                  : 'skip';
              choice.onchange = () => {
                value.hidden = choice.value !== 'input';
                value.value = '';
              };
              choice.onchange();
              variables.set(key, { choice, value });
              rows.append(
                el(
                  'div',
                  { class: 'env-pair' },
                  field(
                    key,
                    id + key,
                    choice,
                    ref && Object.hasOwn(sources, ref) ? '프로젝트 제안 · ' + sources[ref] : '',
                  ),
                  value,
                ),
              );
            }
            for (const item of e.variables) if (!item.blocked) add(item.name, item.source);
            if (req) for (const key of suggested.keys()) add(key);
            const extra = el('input', {
              placeholder: 'API_KEY',
              'aria-label': '추가할 변수 이름',
            });
            const command = field(
              '실행 명령 (JSON 배열)',
              id + 'argv',
              argv,
              '명령에 키를 넣지 마세요. 임시 파일은 HUB_ENV_FILE 또는 별도 인수 {env_file}로 전달합니다.',
            );
            const target = note('');
            function update() {
              const compose = mode.value === 'compose';

              command.hidden = compose;
              const config = Object.hasOwn(e.compose, name.value) && e.compose[name.value];
              target.textContent = compose
                ? config
                  ? JSON.stringify(config)
                  : '실행 작업에서 허용된 구성 이름을 입력하세요. ' +
                    Object.keys(e.compose).join(', ')
                : '';
              remember.disabled = !req || compose || !available;
              if (!req || compose) remember.checked = available;
              auto.disabled = !remember.checked || compose;
              if (auto.disabled) auto.checked = compose;
            }
            mode.onchange = name.oninput = remember.onchange = update;
            update();
            return el(
              'div',
              { class: 'vault-editor' },
              field('실행 구성 이름', id + 'name', name),
              field('전달 방식', id + 'mode', mode),
              command,
              target,
              rows,
              el(
                'div',
                { class: 'env-pair' },
                extra,
                button(
                  '변수 추가',
                  () => {
                    add(extra.value.trim());
                    extra.value = '';
                  },
                  'small',
                ),
              ),
              el('label', { class: 'vault-remember' }, remember, 'OS 저장소로 보호해 이 구성 보관'),
              el(
                'label',
                { class: 'vault-remember' },
                auto,
                '다음부터 같은 구성을 에이전트가 승인 없이 실행하도록 허용',
              ),
              el(
                'p',
                { class: 'vault-hint' },
                risk + ' 자동 실행은 소스 코드 변경까지 검사하지 않습니다.',
              ),
              send(
                req ? '이 구성 승인' : '실행 구성 저장',
                () => {
                  const preset = name.value;
                  const old = Object.hasOwn(e.presets, preset) ? e.presets[preset] : null;
                  if (old && !existing && !req)
                    throw new Error('기존 구성의 다시 설정을 사용하세요.');
                  const selected = Object.create(null);
                  let command = [];
                  if (mode.value !== 'compose') {
                    try {
                      command = JSON.parse(argv.value);
                    } catch {
                      throw new Error('실행 명령을 JSON 배열로 입력하세요.');
                    }
                  }
                  for (const [key, { choice, value }] of variables) {
                    if (choice.value === 'skip') continue;
                    selected[key] = {
                      source: choice.value,
                      value: choice.value === 'input' ? value.value : undefined,
                    };
                    value.value = '';
                  }
                  if (!Object.keys(selected).length)
                    throw new Error('전달할 변수를 하나 이상 선택하세요.');
                  return {
                    action: 'configure',
                    preset,
                    id: req?.id,
                    ref: old?.ref,
                    variables: selected,
                    mode: mode.value,
                    command,
                    remember: remember.checked,
                    auto: auto.checked,
                  };
                },
                existing || (req && Object.hasOwn(e.presets, req.name))
                  ? '보관을 선택하면 기존 구성 전체를 교체합니다. 계속할까요?'
                  : '',
                'primary',
              ),
            );
          }
          for (const req of e.requests) {
            const old = Object.hasOwn(e.presets, req.name) ? e.presets[req.name] : null;
            const details = el('details', {}, el('summary', {}, '명령과 변수 선택'), setup(req));
            details.open = !old?.command;
            panel.append(
              line(
                req.name + ' 실행 준비',
                req.command?.length
                  ? JSON.stringify(req.command)
                  : '에이전트가 입력을 요청했습니다. 미리 선택된 변수와 실행 명령을 확인하세요.',
                send('요청 거절', () => ({
                  action: 'deny',
                  preset: req.name,
                  id: req.id,
                })),
              ),
            );
            if (old?.command?.length)
              panel.append(
                line(
                  JSON.stringify(old.command),
                  old.mode + ' · ' + old.variables.join(', '),
                  send(
                    '기존 구성으로 한 번 허용',
                    () => ({
                      action: 'allow',
                      preset: req.name,
                      id: req.id,
                      ref: old.ref,
                    }),
                    risk,
                  ),
                ),
              );
            panel.append(details);
          }
          for (const [preset, item] of Object.entries(e.presets)) {
            const act = (label, action, warn) =>
              send(label, () => ({ action, preset, ref: item.ref }), warn);
            const busy = e.running.includes(preset);
            const status = busy
              ? '실행 중'
              : { failed: '실패', completed: '완료', stopped: '중지됨' }[
                  e.results[preset]?.status
                ] || '대기';
            panel.append(
              line(
                preset + ' · ' + (item.mode === 'compose' ? '실행 작업에서 관리' : status),
                [item.mode, item.auto ? '자동 허용' : '매번 승인', ...item.variables].join(' · '),
                item.mode === 'compose'
                  ? null
                  : busy
                    ? act('중지', 'stop')
                    : act('시작', 'run', risk),
                act(
                  '.env 내보내기',
                  'export',
                  '프로젝트에 평문 .env를 새로 만듭니다. 기존 파일은 덮어쓰지 않습니다. 계속할까요?',
                ),
                item.verified && item.imported
                  ? act(
                      '원본 .env 삭제',
                      'cleanup',
                      '검증한 구성과 같은 원본 .env 파일을 삭제할까요?',
                    )
                  : null,
                act('구성 삭제', 'forget', '저장한 구성과 전용 값을 삭제할까요?'),
              ),
              el('details', {}, el('summary', {}, preset + ' 다시 설정'), setup(null, preset)),
            );
          }
          for (const preset of e.running)
            if (!Object.hasOwn(e.presets, preset))
              panel.append(
                line(
                  preset,
                  '임시 실행 중',
                  send('중지', () => ({ action: 'stop', preset })),
                ),
              );
          if (available)
            panel.append(el('details', {}, el('summary', {}, '실행 구성 추가'), setup()));
          panel.append(button('환경 새로고침', renderSecrets, 'small'));
        });
      }
      function editor(req = null, alias = '', old = null, scheduled = false) {
        const id = 'secret-' + ++seq + '-';
        const fixed = !!(old || req);
        const kind = select(kinds),
          nickname = el('input', {
            autocomplete: 'off',
            placeholder: 'billing',
          });
        const body = el('div', { class: 'vault-fields' });
        if (fixed) kind.value = req?.kind || old.kind;
        function draw() {
          const type = kind.value;
          const existing = !!(req && old);
          const inputs = {};
          const options =
            type === 'aws_sso'
              ? ['aws']
              : type === 'access_key'
                ? ['aws', 'docker']
                : ['basic', 'api_key', 'bearer'].includes(type)
                  ? ['https', 'docker']
                  : ['docker'];
          if (scope !== 'global' && available) options.push('project');
          const mode = select(Object.fromEntries(options.map((x) => [x, modes[x]])));
          const target = el('input', {
            autocomplete: 'off',
            value: old?.target || req?.target || '',
          });
          const hint = el('p', { class: 'vault-hint' });
          const duration = select({
            once: '한 번만 · 10분 안에 사용',
            hour: '1시간',
            session: '세션 종료까지 · 최대 8시간',
          });
          const remember = el('input', { type: 'checkbox' });
          if (old) mode.value = old.mode;
          else if (req?.mode && options.includes(req.mode)) mode.value = req.mode;
          if (req?.lifetime) duration.value = req.lifetime;
          const mapping = old?.env || req?.env;
          const bind = el('input', { type: 'checkbox' });
          const envInputs = new Map();
          const targetField = field(
            '사용 대상',
            id + 'target',
            target,
            '대상과 별칭은 기록됩니다. 비밀을 넣지 마세요.',
          );
          const grantField = field('사용 기간', id + 'duration', duration);
          const preset = el('input', { value: old?.preset || req?.preset || 'dev' });
          const mapPanel = el(
            'div',
            { class: 'vault-fields' },
            field('실행 구성', id + 'preset', preset),
          );
          if (mapping && !existing && !scheduled && available) {
            bind.checked = remember.checked = true;
            for (const [variable, key] of Object.entries(mapping)) {
              const entry = el('input', { value: variable, autocomplete: 'off' });
              envInputs.set(entry, key);
              mapPanel.append(field(names[key] + ' 연결 변수', id + 'env-' + key, entry));
            }
          }
          const starts = el('input', { type: 'datetime-local' });
          const ends = el('input', { type: 'datetime-local' });
          if (req?.expires_at && !existing) {
            const dt = new Date(req.expires_at * 1000);
            ends.step = '1';
            ends.value = new Date(dt.getTime() - dt.getTimezoneOffset() * 60000)
              .toISOString()
              .slice(0, 19);
          }
          const summary = el('div', { class: 'vault-hint' });
          const compact = req?.mode && (req.target || req.mode === 'project') && !existing;
          const settings = compact ? el('div', { class: 'vault-fields' }) : body;
          if (scheduled) mode.disabled = target.disabled = true;
          function update() {
            const project = mode.value === 'project';
            targetField.hidden = grantField.hidden = project;
            if (project || bind.checked) remember.checked = true;
            remember.disabled = project || bind.checked;
            mapPanel.hidden = !bind.checked;
            const docker = mode.value === 'docker';
            target.placeholder = docker
              ? 'sha256:…'
              : mode.value === 'aws'
                ? 'my-bucket'
                : 'https://api.example.com/v1/me';
            hint.textContent = project
              ? 'OS 저장소에 보관합니다. 외부에 보내지 않으며, 실행 구성은 별도로 확인합니다.'
              : docker
                ? '이미지의 /app/check가 원문을 읽습니다. 직접 검토한 로컬 이미지만 사용하세요. 네트워크 없이 60초간 실행합니다.'
                : mode.value === 'aws'
                  ? 'AWS CLI로 지정한 버킷 접근만 확인합니다. SSO는 먼저 aws sso login으로 로그인하세요.'
                  : '지정한 공개 HTTPS 주소로만 키를 보냅니다. 조회 전용 경로를 사용하세요. API Key는 X-API-Key 헤더로 보냅니다.';
            duration.disabled = docker || req?.once_only === true;
            if (duration.disabled) duration.value = 'once';
            if (compact) {
              const destination = project
                ? '외부 전송 없음'
                : target.value.trim() || '대상 입력 필요';
              const variables = bind.checked
                ? preset.value +
                  ' → ' +
                  Array.from(
                    envInputs,
                    ([entry, key]) => entry.value + ' (' + names[key] + ')',
                  ).join(', ')
                : '';
              const end = ends.value
                ? '키 만료 ' + new Date(ends.value).toLocaleString('ko-KR')
                : '키 기한 없음';
              summary.replaceChildren(
                el('strong', {}, modes[mode.value] + ' · ' + destination),
                el(
                  'p',
                  {},
                  [
                    project ? '' : duration.selectedOptions[0].textContent,
                    end,
                    remember.checked ? 'OS 저장소에 보관' : '임시 사용',
                  ]
                    .filter(Boolean)
                    .join(' · '),
                ),
              );
              if (variables) summary.append(el('p', {}, variables));
              if (!project) summary.append(el('p', {}, '키를 전달할 대상이 맞는지 확인하세요.'));
            }
          }
          settings.oninput = update;
          bind.onchange = () => {
            if (!bind.checked && mode.value !== 'project') remember.checked = false;
            update();
          };
          mode.onchange = () => {
            target.value = '';
            update();
            if (req) send.textContent = mode.value === 'project' ? '프로젝트에 저장' : '사용 승인';
          };
          update();
          body.replaceChildren();
          if (existing) body.append(line(modes[old.mode], old.target));
          else {
            if (compact) body.append(summary);
            settings.append(field('사용 방식', id + 'mode', mode), targetField);
            for (const key of data.fields[type]) {
              const multi = ['json', 'private_key'].includes(key);
              inputs[key] = el(multi ? 'textarea' : 'input', {
                ...(multi ? { rows: 4 } : { type: 'password' }),
                autocomplete: 'new-password',
                spellcheck: 'false',
              });
              body.append(field(names[key], id + key, inputs[key]));
            }
          }
          if (!existing) {
            if (scheduled)
              settings.append(
                field('교체 시각', id + 'start', starts, '이 기기의 현지 시각으로 입력하세요.'),
              );
            settings.append(
              field(
                '사용 만료 시각 (선택)',
                id + 'end',
                ends,
                '비워 두면 Hub에서 기한을 제한하지 않습니다. 발급처의 만료일은 바뀌지 않습니다.',
              ),
            );
          }
          if (envInputs.size)
            settings.append(
              el('label', { class: 'vault-remember' }, bind, '실행 구성에 이 연결을 미리 선택'),
              mapPanel,
            );
          if (compact && mode.value === 'docker') body.append(hint);
          else settings.append(hint);
          if (req) {
            settings.append(grantField);
            if (!existing && available)
              settings.append(
                el(
                  'label',
                  { class: 'vault-remember' },
                  remember,
                  '이 범위의 OS 저장소에도 계속 보관',
                ),
              );
          }
          if (compact)
            body.append(el('details', {}, el('summary', {}, '사용 설정 변경'), settings));
          const send = submit(
            scheduled
              ? '예약 저장'
              : req
                ? mode.value === 'project'
                  ? '프로젝트에 저장'
                  : '사용 승인'
                : old
                  ? '교체하고 기존 권한 회수'
                  : 'OS 저장소에 등록',
            () => {
              const start = starts.value ? new Date(starts.value).getTime() : null;
              const end = ends.value ? new Date(ends.value).getTime() : null;
              if (scheduled && !(start > Date.now()))
                throw new Error('미래의 교체 시각을 선택하세요.');
              if (!existing && mode.value !== 'project' && !target.value.trim())
                throw new Error('사용 설정에서 대상 주소를 입력하세요.');
              if (ends.value && !(end > (start || Date.now())))
                throw new Error('만료 시각은 사용 시작 이후로 선택하세요.');
              const pairs = Array.from(envInputs, ([entry, key]) => [entry.value.trim(), key]);
              if (
                bind.checked &&
                new Set(pairs.map(([name]) => name.toUpperCase())).size !== pairs.length
              )
                throw new Error('변수 이름이 중복됩니다.');
              const values = {};
              for (const [key, input] of Object.entries(inputs)) {
                values[key] = input.value;
                input.value = '';
              }
              return {
                action: scheduled ? 'schedule' : req ? 'approve' : 'save',
                starts_at: start ? start / 1000 : undefined,
                expires_at: end ? end / 1000 : undefined,
                id: req?.id,
                alias: fixed ? alias : nickname.value,
                kind: type,
                mode: mode.value,
                target: mode.value === 'project' ? '' : target.value.trim(),
                ...(bind.checked
                  ? { env: Object.fromEntries(pairs), preset: preset.value.trim() }
                  : {}),
                values,
                version: old?.ref,
                lifetime: duration.value,
                remember: remember.checked,
              };
            },
            scheduled
              ? '지정한 시각에 기존 권한을 회수하고 키를 교체할까요?'
              : old && !req
                ? '지금 교체하고 이전 사용 권한과 모든 교체 예약을 취소할까요?'
                : '',
            'primary',
          );
          body.append(
            el(
              'div',
              { class: 'form-actions' },
              send,
              req ? submit('거절', () => ({ action: 'deny', id: req.id })) : null,
            ),
          );
        }
        kind.onchange = draw;
        draw();
        return el(
          'div',
          { class: 'vault-editor' },
          fixed
            ? null
            : field(
                '별칭',
                id + 'alias',
                nickname,
                '영문 소문자로 시작하고 숫자, _ 또는 -를 포함해 최대 40자입니다.',
              ),
          fixed ? null : field('종류', id + 'kind', kind),
          body,
        );
      }
      for (const req of data.pending) {
        const old = Object.hasOwn(data.saved, req.alias) ? data.saved[req.alias] : null;
        const card = section(
          '요청 확인 · ' + (req.alias || events[req.action]),
          el('p', {}, (kinds[req.kind] || events[req.action]) + ' · 요청 만료 ' + at(req.expires)),
        );
        const reject = submit('거절', () => ({ action: 'deny', id: req.id }));
        if (req.action === 'request' && !data.enabled)
          card.append(
            el('p', {}, '위에서 비밀 관리를 켠 뒤 이 요청을 승인할 수 있습니다.'),
            reject,
          );
        else if (
          req.action === 'request' &&
          (data.expired?.includes(req.alias) || req.version !== (old?.ref ?? null))
        )
          card.append(
            el('p', {}, '키가 만료되었거나 변경됐습니다. 유효한 키를 확인한 뒤 다시 요청하세요.'),
            reject,
          );
        else if (req.mode === 'project' && !available)
          card.append(el('p', {}, '프로젝트 전용 등록에는 OS 저장소가 필요합니다.'), reject);
        else if (req.action === 'request') card.append(editor(req, req.alias, old));
        else
          card.append(
            el(
              'div',
              { class: 'form-actions' },
              submit(
                events[req.action] + ' 승인',
                () => ({ action: 'approve', id: req.id }),
                req.action === 'enable' ? '' : '기존 사용 권한이 회수됩니다. 계속할까요?',
                'primary',
              ),
              reject,
            ),
          );
        root.insertBefore(card, root.querySelector('.vault-section:nth-child(2)') || null);
      }
      if (data.enabled) {
        const grants = Object.entries(data.leases);
        if (grants.length)
          root.append(
            section(
              '사용 중인 권한',
              grants.map(([id, v]) =>
                line(
                  v.alias,
                  (v.once ? '한 번 · ' : '') + v.target + ' · ' + at(v.expires) + ' 만료',
                  submit('회수', () => ({ action: 'release', id })),
                ),
              ),
              submit(
                '모두 회수',
                () => ({ action: 'clear' }),
                '이 범위의 미사용 권한도 모두 회수할까요?',
              ),
            ),
          );
        const entries = Object.entries(data.saved);
        const list = section(
          '저장한 비밀 ' + entries.length + '개',
          el(
            'p',
            {},
            '원문은 다시 표시하지 않습니다. 여기서 삭제해도 발급처의 키는 유효할 수 있습니다.',
          ),
        );
        for (const [alias, old] of entries) {
          const slot = el('div');
          list.append(
            line(
              alias + ' · ' + kinds[old.kind],
              (old.target || modes[old.mode]) +
                (old.env ? ' · ' + old.preset + ' → ' + Object.keys(old.env).join(', ') : '') +
                (old.expires_at
                  ? ' · ' +
                    at(old.expires_at) +
                    (data.expired?.includes(alias) ? ' 만료됨' : ' 만료 예정')
                  : ' · 기한 없음'),
              available && (data.rotations?.[alias]?.length || 0) < 8
                ? button(
                    '교체 예약',
                    () => slot.replaceChildren(editor(null, alias, old, true)),
                    'small',
                  )
                : null,
              button('교체', () => slot.replaceChildren(editor(null, alias, old)), 'small'),
              submit(
                '삭제',
                () => ({ action: 'revoke', alias, version: old.ref }),
                '저장한 비밀과 교체 예약, 사용 권한을 모두 제거할까요?',
              ),
            ),
            slot,
          );
          for (const next of data.rotations?.[alias] || [])
            list.append(
              line(
                alias + ' · ' + at(next.starts_at) + ' 교체',
                next.expires_at ? at(next.expires_at) + ' 만료' : '기한 없음',
                submit(
                  '예약 취소',
                  () => ({
                    action: 'cancel_rotation',
                    alias,
                    version: old.ref,
                    scheduled_ref: next.ref,
                  }),
                  '예약한 키를 삭제할까요?',
                ),
              ),
            );
        }
        if (available) list.append(el('details', {}, el('summary', {}, '새 비밀 등록'), editor()));
        root.append(list);
      }
      if (data.history.length)
        root.append(
          el(
            'details',
            { class: 'panel vault-section' },
            el('summary', {}, '최근 기록'),
            data.history
              .reverse()
              .map((r) => line([r.alias, events[r.event]].filter(Boolean).join(' · '), at(r.time))),
          ),
        );
    });
  };

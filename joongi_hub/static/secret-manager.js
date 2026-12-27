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
  function renderSecrets(previous = null) {
    const scope = getProfile(),
      root = el('div', { class: 'vault-view' });
    // Keep other pending requests only in this tab's live form during a successful save.
    const drafts = new Map();
    if (previous instanceof HTMLElement && previous.dataset.scope === scope)
      for (const card of previous.querySelectorAll('[data-request]'))
        drafts.set(card.dataset.request, card);
    previous = null;
    root.dataset.scope = scope;
    function restore(card, signature) {
      card.dataset.request = signature;
      const old = drafts.get(signature);
      drafts.delete(signature);
      if (!old) return;
      const controls = 'input,textarea,select,details';
      const before = [...old.querySelectorAll(controls)];
      const after = [...card.querySelectorAll(controls)];
      if (
        before.length !== after.length ||
        before.some(
          (a, i) =>
            a.tagName !== after[i].tagName ||
            a.type !== after[i].type ||
            (a.tagName === 'SELECT' && ![...after[i].options].some((o) => o.value === a.value)),
        )
      )
        return;
      after.forEach((node, i) => {
        const prior = before[i];
        if (node.tagName === 'DETAILS') node.open = prior.open;
        else if (node.type === 'checkbox') node.checked = prior.checked;
        else if (!node.readOnly) node.value = prior.value;
        if (node.tagName === 'SELECT') node.dispatchEvent(new Event('change'));
        node.dispatchEvent(new Event('input', { bubbles: true }));
      });
    }
    replacePage(
      title('비밀 관리', '현재 범위에 등록한 자격 증명과 에이전트 사용 권한을 관리합니다.'),
      root,
    );
    const kinds = {
      api_key: 'API Key',
      password: '비밀번호',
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
      store: '보관만 · 외부 전송 없음',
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
      check_blocked: '검사 차단',
      check_completed: '검사 성공',
      check_failed: '검사 실패',
      deny: '요청 거절',
      release: '권한 회수',
      disconnect: '연결 종료',
      confirm_handoff_once: '원문 1회 전달 승인',
      handed_off_once: '에이전트 원문 수신',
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
            const payload = get();
            if (!payload) return;
            const body = { ...payload, profile: scope };
            try {
              await api(path, { method: 'POST', body: JSON.stringify(body) });
              if (current()) {
                showNotice('비밀 관리에 반영했습니다.');
                renderSecrets(
                  ['approve', 'deny', 'configure', 'allow'].includes(body.action) ? root : null,
                );
              }
            } finally {
              delete body.values;
              delete body.entry;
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
              data.enabled
                ? '이 범위의 사용 권한을 모두 회수합니다. 연결된 실행이 중지될 수 있습니다. 저장 항목은 남습니다.'
                : '',
              data.enabled ? 'small' : 'primary',
            ),
          ),
        ),
      );
      const automation = select({
        auto: '허용 범위 안에서 자동 진행',
        manual: '키 사용과 외부 MCP 도구 호출 매번 확인',
        away: '자리 비움 · 새 승인 요청 보류',
        paused: '새 실행 일시 중지',
      });
      automation.value = data.automation.mode;
      const automationNote = el('p', { class: 'vault-hint' });
      const explainMode = () => {
        automationNote.textContent = {
          auto: '승인한 대상과 남은 횟수 안에서 진행합니다. 추가 권한이 필요하면 확인 창을 엽니다.',
          manual:
            '키 사용과 외부 MCP 도구 호출을 매번 확인합니다. 공유 DB 임대와 앱 시작은 직접 하세요. 허용한 키 없는 검사는 계속됩니다.',
          away: '새 승인 요청만 보류합니다. 돌아오면 이 화면에서 자동 또는 수동 모드로 바꾸세요. 창을 닫았다면 joongi-hub open으로 여세요.',
          paused:
            '이 범위에서 새 도구 호출과 실행을 막습니다. 실행 중인 작업은 해당 작업 화면에서 중지하세요.',
        }[automation.value];
      };
      automation.onchange = explainMode;
      explainMode();
      root.append(
        section(
          '에이전트 실행',
          el(
            'div',
            { class: 'form-actions execution-mode' },
            field('실행 모드', 'automation-mode', automation),
            submit('모드 적용', () => ({
              action: 'automation',
              mode: automation.value,
              revision: data.automation.revision,
            })),
          ),
          automationNote,
          el(
            'p',
            {},
            '현재 작업 범위에만 적용됩니다. 호스트 명령 실행과 에이전트에 키 원문을 보내는 작업은 매번 승인해야 합니다.',
          ),
        ),
      );
      for (const receipt of data.receiving || [])
        root.append(
          line(
            receipt.alias + ' · 원문 수신 대기',
            '세션 ' + receipt.recipient + ' · ' + at(receipt.expires) + ' 만료',
            submit('전달 취소', () => ({ action: 'release', id: receipt.id })),
          ),
        );
      if (data.cleanup_pending)
        root.append(
          section(
            'OS 저장소 정리 대기',
            line(
              '이전 항목 ' + data.cleanup_pending + '개',
              '사용 권한은 회수됐습니다. OS 저장소 잠금을 풀고 남은 사본을 정리하세요.',
              submit('정리 다시 시도', () => ({ action: 'cleanup_retired' })),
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
            note(
              e.global_enabled
                ? '공용 키를 선택하면 이 구성만 해당 버전을 사용합니다. 키를 바꾼 뒤에는 다시 연결하세요.'
                : '공용 키를 쓰려면 공용 범위에서 비밀 관리를 먼저 켜세요.',
            ),
            note('필요한 변수만 골라 실행 구성에 연결하세요. .env 원본은 그대로 유지됩니다.'),
          );
          const isolated = (mode) => ['compose', 'k3s'].includes(mode);
          const describe = (config) =>
            [
              config.backend === 'k3s' ? 'k3s' : 'Compose',
              config.image,
              config.command.length ? JSON.stringify(config.command) : '이미지 기본 명령',
              config.backend === 'k3s'
                ? config.context + '/' + config.namespace + ' · NetworkPolicy 적용 필요'
                : '외부 통신 차단',
              config.limits.cpu_millicores + 'm CPU',
              config.limits.memory_mib + ' MiB',
              '최대 ' + config.seconds + '초',
            ].join(' · ');
          function permission(req) {
            const id = 'work-permit-' + ++seq;
            const duration = select({
              once: '한 번만 · 최대 10분',
              hour: '같은 세션에서 1시간',
              session: '세션 종료까지 · 최대 8시간',
            });
            duration.disabled =
              !req || req.once_only || ['manual', 'paused'].includes(e.automation);
            const count = el('input', { type: 'number', min: 1, max: 100, value: '20' });
            const uses = field(
              '최대 실행 횟수',
              id + '-uses',
              count,
              '1~100회 · 새 작업을 제출할 때 차감합니다.',
            );
            duration.onchange = () => {
              uses.hidden = duration.value === 'once';
            };
            duration.onchange();
            const view = el(
              'div',
              { class: 'vault-fields' },
              field(
                '이 구성의 실행 허용 기간',
                id,
                duration,
                '기간이 끝나거나 허용을 회수하면 이 권한으로 시작한 작업도 종료됩니다.',
              ),
              uses,
            );
            return {
              view,
              value() {
                if (view.hidden || !req) return {};
                if (duration.value !== 'once' && (!count.value || !count.checkValidity()))
                  throw new Error('실행 횟수를 1~100 사이의 정수로 입력하세요.');
                return {
                  lifetime: duration.value,
                  max_uses: duration.value === 'once' ? 1 : Number(count.value),
                };
              },
            };
          }
          function setup(req, existing, saved) {
            const id = 'recipe-' + ++seq + '-';
            const name = el('input', { autocomplete: 'off' });
            name.value = req?.name || existing || 'dev';
            name.readOnly = !!(req || existing);
            const mode = select({
              process: '프로세스 환경변수',
              file: '임시 .env 파일',
              ...(!req?.host_only && !req?.command?.length
                ? Object.fromEntries(
                    Object.values(e.compose).map((c) => [
                      c.backend,
                      c.backend === 'compose'
                        ? '실행 작업 · Compose secrets'
                        : '실행 작업 · k3s Secret',
                    ]),
                  )
                : {}),
            });
            const argv = el('input', {
              autocomplete: 'off',
              placeholder: '["node","server.js"]',
            });
            if (saved) {
              if (['compose', 'k3s'].includes(saved.mode) && !Object.hasOwn(e.compose, existing))
                return note('실행 작업에서 고정된 이미지와 격리 조건을 다시 확인하세요.');
              mode.value = saved.mode;
            } else if (
              req &&
              !req.host_only &&
              !req.command?.length &&
              Object.hasOwn(e.compose, name.value)
            ) {
              mode.value = e.compose[name.value].backend;
            }
            const original = saved?.command || e.presets[existing || req?.name]?.command;
            if (original?.length) argv.value = JSON.stringify(original);
            if (req?.command?.length) {
              argv.value = JSON.stringify(req.command);
              argv.readOnly = true;
            }
            const remember = el('input', { type: 'checkbox' });
            const grant = permission(req);
            const hint = el('p', { class: 'vault-hint' });
            const rows = el('div', { class: 'vault-fields' });
            const sources = { skip: '사용 안 함', input: '직접 입력' };
            const versions = new Map();
            for (const [alias, item] of Object.entries(e.global_keys || {})) {
              if (item.expired) continue;
              for (const key of e.fields[item.kind]) {
                const src = 'hub://global/' + alias + '/' + key;
                sources[src] = '공용 · ' + alias + ' / ' + key;
                versions.set(src, item.ref);
              }
            }
            for (const [alias, item] of Object.entries(data.saved)) {
              if (data.expired?.includes(alias)) continue;
              for (const key of e.fields[item.kind]) {
                const src = 'hub://project/' + alias + '/' + key;
                sources[src] = '프로젝트 · ' + alias + ' / ' + key;
                versions.set(src, item.ref);
              }
            }
            const suggested = new Map();
            for (const [alias, item] of Object.entries(data.saved)) {
              if (item.preset !== name.value || data.expired?.includes(alias)) continue;
              for (const [key, f] of Object.entries(item.env || {})) {
                const src = 'hub://project/' + alias + '/' + f;
                suggested.set(key, suggested.has(key) ? null : src);
              }
            }
            if (saved) suggested.clear();
            for (const [key, src] of Object.entries(saved?.bindings || req?.bindings || {}))
              suggested.set(key, src);
            const variables = new Map();
            function add(key, source) {
              if (!/^[a-zA-Z_][a-zA-Z_0-9]{0,79}$/.test(key))
                return '변수 이름은 영문자나 밑줄로 시작하고 영문자·숫자·밑줄로 80자 이내로 입력하세요.';
              if (variables.has(key)) return '이미 목록에 있는 변수입니다. 위에서 값을 선택하세요.';
              if (e.variables.some((item) => item.name === key && item.blocked))
                return '이 변수는 실행 환경 보호를 위해 사용할 수 없습니다.';
              const variableId = id + 'variable-' + key;
              const ref = Object.hasOwn(e.references, key) ? e.references[key] : null;
              const explicit = Object.keys(req?.bindings || {}).length > 0;
              const src = suggested.get(key) || (saved || explicit ? null : ref);
              const fallback = '?fallback=dotenv';
              const hasLocal = source === 'dotenv';
              const alt = Object.create(null);
              if (saved && src === 'saved') alt.saved = '기존 보관 값 유지';
              if (hasLocal) alt['dotenv-live'] = '.env에서 실행할 때마다 읽기';
              if (hasLocal && e.global_enabled)
                alt['shared-fallback'] = '공용 별칭이 없을 때만 .env';
              if (src?.endsWith(fallback)) {
                const primary = src.slice(0, -fallback.length);
                const [, scope, alias] = primary.match(/^hub:\/\/(global|project)\/([^/]+)/) || [];
                const missing =
                  scope === 'global'
                    ? e.global_enabled && !Object.hasOwn(e.global_keys, alias)
                    : scope === 'project' && !Object.hasOwn(data.saved, alias);
                if (Object.hasOwn(sources, primary) || (missing && hasLocal))
                  alt[src] = (sources[primary] || primary) + ' · 없을 때만 .env';
              }
              const choice = select({
                ...sources,
                ...alt,
                ...(hasLocal ? { dotenv: '.env에서 지금 복사' } : {}),
              });
              const value = el('input', {
                type: 'password',
                autocomplete: 'new-password',
                'aria-label': key + ' 값',
              });
              const proposed =
                (!!req || !!saved) &&
                src &&
                (Object.hasOwn(sources, src) || Object.hasOwn(alt, src)) &&
                (saved || !ref || ref === src) &&
                (!hasLocal || src !== 'input');
              choice.value = proposed ? src : 'skip';
              const fallbackAlias = el('input', {
                placeholder: 'billing',
                autocomplete: 'off',
                maxLength: '40',
              });
              const fallbackFields = [...new Set(Object.values(e.fields).flat())];
              const fallbackField = select(
                Object.fromEntries(fallbackFields.map((key) => [key, key])),
              );
              fallbackField.value = 'key';
              const shared =
                hasLocal && e.global_enabled
                  ? el(
                      'div',
                      { class: 'vault-fields' },
                      field(key + ' 공용 별칭', variableId + '-alias', fallbackAlias),
                      field(
                        key + ' 키 필드',
                        variableId + '-field',
                        fallbackField,
                        '승인할 때 별칭이 없으면 실행할 때마다 .env에서 읽습니다. 별칭이 등록되면 다시 승인하세요.',
                      ),
                    )
                  : null;
              const summary = el('small', {
                class: 'binding-summary',
                id: variableId + '-selection',
                'aria-live': 'polite',
              });
              choice.setAttribute('aria-describedby', summary.id);
              choice.onchange = () => {
                summary.hidden = !choice.value.startsWith('hub://');
                summary.textContent = summary.hidden ? '' : choice.selectedOptions[0].textContent;
                value.hidden = choice.value !== 'input';
                if (shared) shared.hidden = choice.value !== 'shared-fallback';
                value.value = '';
              };
              choice.onchange();
              variables.set(key, { choice, value, fallbackAlias, fallbackField });
              rows.append(
                el(
                  'div',
                  { class: 'env-pair' },
                  field(
                    key,
                    variableId,
                    choice,
                    src && !proposed ? '연결 제안 · ' + src + ' (직접 선택 필요)' : '',
                  ),
                  value,
                  shared,
                  summary,
                ),
              );
            }
            for (const item of e.variables) if (!item.blocked) add(item.name, item.source);
            if (req || existing) for (const key of suggested.keys()) add(key);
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
              const compose = ['compose', 'k3s'].includes(mode.value);

              command.hidden = compose;
              const config = Object.hasOwn(e.compose, name.value) && e.compose[name.value];
              target.textContent = compose
                ? config && config.backend === mode.value
                  ? describe(config)
                  : '실행 작업에서 허용된 구성 이름을 입력하세요. ' +
                    Object.keys(e.compose).join(', ')
                : '';
              remember.disabled = !req || compose || !available;
              if (!req || compose) remember.checked = available;
              grant.view.hidden = !compose || !req;
              hint.textContent = compose
                ? '선택한 값을 이 이미지의 /run/secrets/ 아래에 파일로 연결합니다. 에이전트의 실행 권한은 별도입니다. 실행 비용은 추정치입니다.'
                : risk + ' 호스트 명령은 실행할 때마다 승인해야 합니다.';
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
                    const key = extra.value.trim();
                    const issue = add(key);
                    if (issue) {
                      extra.setAttribute('aria-invalid', 'true');
                      showNotice(issue, true);
                      extra.focus();
                      return;
                    }
                    extra.removeAttribute('aria-invalid');
                    extra.value = '';
                    showNotice('');
                    variables.get(key).choice.focus();
                  },
                  'small',
                ),
              ),
              el('label', { class: 'vault-remember' }, remember, 'OS 저장소로 보호해 이 구성 보관'),
              hint,
              grant.view,
              send(
                req ? '이 구성 승인' : '실행 구성 저장',
                () => {
                  const preset = name.value;
                  const old = Object.hasOwn(e.presets, preset) ? e.presets[preset] : null;
                  if (old && !existing && !req)
                    throw new Error('기존 구성의 다시 설정을 사용하세요.');
                  const selected = Object.create(null);
                  let command = [];
                  if (!['compose', 'k3s'].includes(mode.value)) {
                    try {
                      command = JSON.parse(argv.value);
                    } catch {
                      throw new Error('실행 명령을 JSON 배열로 입력하세요.');
                    }
                  }
                  for (const [key, { choice, value, fallbackAlias, fallbackField }] of variables) {
                    if (choice.value === 'skip') continue;
                    let source = choice.value;
                    if (source === 'shared-fallback') {
                      const alias = fallbackAlias.value.trim();
                      if (!/^[a-z][a-z0-9_-]{0,39}$/.test(alias))
                        throw new Error(
                          key +
                            '에 사용할 공용 별칭을 확인하세요. 영문 소문자로 시작하고 숫자, 밑줄, 하이픈을 쓸 수 있습니다.',
                        );
                      if (Object.hasOwn(e.global_keys, alias))
                        throw new Error(
                          '이미 등록된 공용 별칭입니다. 공용 목록에서 해당 키를 선택하거나 만료 여부를 확인하세요.',
                        );
                      source =
                        'hub://global/' + alias + '/' + fallbackField.value + '?fallback=dotenv';
                    }
                    selected[key] = {
                      source,
                      version: source.startsWith('hub://')
                        ? versions.get(source.split('?')[0]) || null
                        : undefined,
                      value: source === 'input' ? value.value : undefined,
                    };
                  }
                  if (!Object.keys(selected).length)
                    throw new Error('전달할 변수를 하나 이상 선택하세요.');
                  const sharedVariables = Object.entries(selected).filter(([, v]) =>
                    v.source.startsWith('hub://global/'),
                  );
                  if (
                    sharedVariables.length &&
                    !window.confirm(
                      '이 프로젝트의 실행 구성에 공용 키를 전달할까요?\n' +
                        sharedVariables.map(([k, v]) => k + ' ← ' + v.source).join('\n') +
                        '\n' +
                        (isolated(mode.value)
                          ? '위에서 선택한 격리 환경에만 연결합니다.'
                          : '승인한 실행에서만 사용합니다.'),
                    )
                  )
                    return null;
                  return {
                    action: 'configure',
                    preset,
                    id: req?.id,
                    ref: old?.ref,
                    variables: selected,
                    mode: mode.value,
                    command,
                    remember: remember.checked,
                    auto: isolated(mode.value),
                    workspace_revision: isolated(mode.value)
                      ? e.compose[preset]?.revision
                      : undefined,
                    ...grant.value(),
                  };
                },
                existing || (req && Object.hasOwn(e.presets, req.name))
                  ? '보관을 선택하면 기존 구성 전체를 교체하고 해당 구성으로 실행 중인 프로그램을 중지합니다. 계속할까요?'
                  : '',
                'primary',
              ),
            );
          }
          for (const approval of e.approvals || [])
            panel.append(
              line(
                approval.name + ' · 실행 전',
                '한 번 승인 · ' +
                  at(approval.expires) +
                  ' 만료' +
                  (approval.auto
                    ? ' · 이번 승인만 회수하면 기존 자동 실행 허용은 유지됩니다.'
                    : ''),
                send('이번 승인 회수', () => ({
                  action: 'cancel_approval',
                  preset: approval.name,
                  id: approval.id,
                })),
              ),
            );
          for (const grant of e.grants || []) {
            panel.append(
              line(
                grant.name + ' · ' + (grant.lifetime === 'once' ? '한 번 허용' : '반복 허용'),
                '세션 ' +
                  grant.recipient +
                  ' · ' +
                  grant.remaining +
                  '회 남음 · ' +
                  at(grant.expires) +
                  ' 만료',
                send(
                  '실행 허용 회수',
                  () => ({ action: 'cancel_grant', preset: grant.name, id: grant.id }),
                  '이 권한에 연결된 작업도 종료됩니다. 허용을 회수할까요?',
                ),
              ),
            );
          }
          for (const req of e.requests) {
            const old = Object.hasOwn(e.presets, req.name) ? e.presets[req.name] : null;
            const details = el('details', {}, el('summary', {}, '명령과 변수 선택'), setup(req));
            const newBindings = Object.keys(req.bindings || {}).length > 0;
            const workspace =
              !req.host_only &&
              old?.auto &&
              isolated(old.mode) &&
              e.compose[req.name]?.backend === old.mode;
            const canReuse =
              (workspace || old?.command?.length) &&
              !old.needs_review &&
              !newBindings &&
              (!req.command?.length || JSON.stringify(req.command) === JSON.stringify(old.command));
            details.open = !canReuse;
            restore(
              details,
              JSON.stringify([
                req.id,
                e.automation,
                old?.ref,
                old?.needs_review,
                req.bindings,
                e.variables,
                e.references,
                e.global_enabled,
                e.global_keys,
                e.fields,
                e.compose,
                data.storage,
                data.env_epoch,
                Object.entries(data.saved).map(([alias, item]) => [alias, item.ref]),
                data.expired,
              ]),
            );
            panel.append(
              line(
                req.name + ' 실행 준비 · 세션 ' + req.recipient,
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
            if (old?.command_changed)
              panel.append(
                note(
                  '실행 파일이나 프로젝트 설정이 바뀌었습니다. 명령과 변수를 확인하고 다시 승인하세요.',
                ),
              );
            if (canReuse) {
              const grant = permission(req);
              grant.view.hidden = !workspace;
              panel.append(
                grant.view,
                line(
                  workspace ? describe(e.compose[req.name]) : JSON.stringify(old.command),
                  old.mode +
                    (workspace ? ' · /run/secrets/ · ' : ' · ') +
                    old.variables
                      .map((name) =>
                        old.fixed_sources?.[name] ? name + ' ← ' + old.fixed_sources[name] : name,
                      )
                      .join(', '),
                  send(
                    workspace ? '선택한 범위로 실행 허용' : '기존 구성으로 한 번 허용',
                    () => ({
                      action: 'allow',
                      preset: req.name,
                      id: req.id,
                      ref: old.ref,
                      ...grant.value(),
                    }),
                    workspace ? '' : risk,
                  ),
                ),
              );
            }
            panel.append(details);
          }
          for (const [preset, item] of Object.entries(e.presets)) {
            const act = (label, action, warn) =>
              send(
                label,
                () => ({
                  action,
                  preset,
                  ref: item.ref,
                  include_global: action === 'export' && !!Object.keys(item.shared || {}).length,
                }),
                warn,
              );
            const edit = el('details', {}, el('summary', {}, preset + ' 다시 설정'));
            edit.addEventListener('toggle', () => {
              if (!edit.open || edit.dataset.loaded) return;
              edit.dataset.loaded = 'true';
              const loading = note('명령과 변수 연결을 확인하고 있습니다…');
              edit.append(loading);
              run(async () => {
                try {
                  const plan = await api(path, {
                    method: 'POST',
                    body: JSON.stringify({ profile: scope, action: 'edit', preset, ref: item.ref }),
                  });
                  if (current()) loading.replaceWith(setup(null, preset, plan));
                } catch (error) {
                  delete edit.dataset.loaded;
                  loading.remove();
                  throw error;
                }
              });
            });
            const busy = e.running.includes(preset);
            const status = busy
              ? '실행 중'
              : { failed: '실패', completed: '완료', stopped: '중지됨' }[
                  e.results[preset]?.status
                ] || '대기';
            panel.append(
              line(
                preset +
                  ' · ' +
                  (['compose', 'k3s'].includes(item.mode) ? '실행 작업에서 관리' : status),
                [
                  item.mode,
                  item.needs_review
                    ? item.command_changed
                      ? '명령과 변수를 다시 확인하세요'
                      : '실행 구성을 다시 확인하세요'
                    : item.auto
                      ? '키 연결됨 · 세션별로 허용'
                      : '매번 승인',
                  ...item.variables,
                ].join(' · '),
                ['compose', 'k3s'].includes(item.mode)
                  ? null
                  : busy
                    ? act('중지', 'stop')
                    : item.needs_review
                      ? null
                      : act('시작', 'run', risk),
                item.needs_review
                  ? null
                  : act(
                      '.env 내보내기',
                      'export',
                      (Object.keys(item.shared || {}).length
                        ? '공용 키도 이 파일에 저장됩니다. '
                        : '') +
                        '프로젝트에 평문 .env를 새로 만듭니다. 기존 파일은 덮어쓰지 않습니다. 계속할까요?',
                    ),
                item.verified && item.imported
                  ? act(
                      '원본 .env 삭제',
                      'cleanup',
                      '원본 .env 파일을 삭제할까요? 등록 해제 후 다시 등록해도 저장한 값은 복구되지 않습니다. 별도 백업이나 재발급 수단을 먼저 확인하세요.',
                    )
                  : null,
                act(
                  '구성 삭제',
                  'forget',
                  '저장한 구성과 전용 값을 삭제할까요? 이 구성으로 실행 중인 프로그램도 중지됩니다.',
                ),
              ),
              edit,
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
          drafts.clear();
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
          if (available) options.push(scope === 'global' ? 'store' : 'project');
          if (available && scope !== 'global' && (req?.mode === 'store' || old?.mode === 'store'))
            options.push('store');
          const storeOnly = () => ['store', 'project'].includes(mode.value);
          const storeLabel = scope === 'global' ? '공용에 저장' : '프로젝트에 저장';
          const mode = select(Object.fromEntries(options.map((x) => [x, modes[x]])));
          const target = el('input', {
            autocomplete: 'off',
            value: old?.target || req?.target || '',
          });
          const hint = el('p', { class: 'vault-hint' });
          const duration = select({
            once: '한 번만 · 10분 안에 사용',
            hour: '1시간',
            ...(req?.lifetime === 'hour' ? {} : { session: '세션 종료까지 · 최대 8시간' }),
          });
          const remember = el('input', { type: 'checkbox' });
          if (old) mode.value = old.mode;
          else if (available && !req) mode.value = scope === 'global' ? 'store' : 'project';
          else if (req?.mode && options.includes(req.mode)) mode.value = req.mode;
          duration.value = 'once';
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
          const count = el('input', { type: 'number', min: 1, max: 100, value: '20' });
          const countField = field(
            '최대 사용 횟수',
            id + 'uses',
            count,
            '1~100회 · 같은 세션과 대상에만 적용',
          );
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
              mapPanel.append(field(names[key] + ' 연결 변수', id + 'env-' + variable, entry));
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
          const compact =
            req?.mode && (req.target || ['store', 'project'].includes(req.mode)) && !existing;
          const settings = compact ? el('div', { class: 'vault-fields' }) : body;
          if (scheduled) mode.disabled = target.disabled = true;
          function update() {
            const project = storeOnly();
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
            duration.disabled =
              docker || req?.once_only === true || data.automation.mode === 'manual';
            if (duration.disabled) duration.value = 'once';
            countField.hidden = project || duration.value === 'once';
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
            if (!bind.checked && !storeOnly()) remember.checked = false;
            update();
          };
          mode.onchange = () => {
            target.value = '';
            update();
            if (req) send.textContent = storeOnly() ? storeLabel : '사용 승인';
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
                '만료되면 이 키에 연결된 실행이 중지될 수 있습니다. 비워 두면 Hub는 기한을 제한하지 않습니다. 발급처의 만료일은 바뀌지 않습니다.',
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
            settings.append(grantField, countField);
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
                ? storeOnly()
                  ? storeLabel
                  : '사용 승인'
                : old
                  ? '교체하고 기존 권한 회수'
                  : 'OS 저장소에 등록',
            () => {
              const start = starts.value ? new Date(starts.value).getTime() : null;
              const end = ends.value ? new Date(ends.value).getTime() : null;
              if (scheduled && !(start > Date.now()))
                throw new Error('미래의 교체 시각을 선택하세요.');
              if (!existing && !storeOnly() && !target.value.trim())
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
              }
              return {
                action: scheduled ? 'schedule' : req ? 'approve' : 'save',
                starts_at: start ? start / 1000 : undefined,
                expires_at: end ? end / 1000 : undefined,
                id: req?.id,
                alias: fixed ? alias : nickname.value,
                kind: type,
                mode: mode.value,
                target: storeOnly() ? '' : target.value.trim(),
                ...(bind.checked
                  ? { env: Object.fromEntries(pairs), preset: preset.value.trim() }
                  : {}),
                values,
                version: old?.ref,
                lifetime: duration.value,
                max_uses: duration.value === 'once' ? 1 : Number(count.value),
                remember: remember.checked,
              };
            },
            scheduled
              ? '지정한 시각에 기존 권한을 회수하고 키를 교체할까요? 이 키에 연결된 실행이 중지될 수 있습니다.'
              : old && !req
                ? '지금 교체하고 이전 사용 권한과 모든 교체 예약을 취소할까요? 이 키에 연결된 실행이 중지될 수 있습니다.'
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
        const old =
          req.shared || (Object.hasOwn(data.saved, req.alias) ? data.saved[req.alias] : null);
        const card = section(
          (req.shared ? '공용 키 사용 · ' : '요청 확인 · ') + (req.alias || events[req.action]),
          el('p', {}, (kinds[req.kind] || events[req.action]) + ' · 요청 만료 ' + at(req.expires)),
        );
        if (req.action !== 'handoff') card.append(el('p', {}, '요청한 세션 · ' + req.recipient));
        const reject = submit('거절', () => ({ action: 'deny', id: req.id }));
        if (req.action === 'handoff') {
          const entry = el('input', { type: 'password', autocomplete: 'new-password' });
          const acknowledge = el('input', { type: 'checkbox' });
          card.append(
            el('strong', {}, '에이전트가 원문을 요청했습니다'),
            el('p', {}, '수신 세션 ' + req.recipient + ' · ' + names[req.field]),
            el('p', {}, '요청자가 적은 목적 · ' + req.purpose),
            el(
              'p',
              {},
              '프로그램 실행에는 이 절차가 필요 없습니다. 아래에 직접 입력한 값은 60초 안에 한 번 전달되며, 대화 기록에 남을 수 있습니다.',
            ),
            field('이번에 전달할 값', 'handoff-' + req.id, entry),
            el(
              'label',
              { class: 'vault-remember' },
              acknowledge,
              '에이전트가 받은 값은 회수할 수 없음을 확인했습니다.',
            ),
            el(
              'div',
              { class: 'form-actions' },
              reject,
              submit(
                '원문 한 번 전달',
                () => {
                  if (!acknowledge.checked || !entry.value)
                    throw new Error('전달할 값과 수신 세션을 확인하세요.');
                  const value = entry.value;
                  entry.value = '';
                  acknowledge.checked = false;
                  return {
                    action: 'handoff_once',
                    id: req.id,
                    recipient: req.recipient,
                    entry: value,
                    acknowledged: true,
                  };
                },
                '',
                'danger',
              ),
            ),
          );
          root.insertBefore(card, root.children[1] || null);
          continue;
        }
        if (req.shared)
          card.append(
            el(
              'p',
              {},
              '이 프로젝트에서 지정된 대상에만 사용합니다. 저장된 키 원문은 에이전트에게 전달되지 않습니다. 서비스 요금이 발생할 수 있습니다.',
            ),
          );
        if (req.action === 'request' && !data.enabled)
          card.append(
            el('p', {}, '위에서 비밀 관리를 켠 뒤 이 요청을 승인할 수 있습니다.'),
            reject,
          );
        else if (
          req.action === 'request' &&
          ((!req.shared && data.expired?.includes(req.alias)) || req.version !== (old?.ref ?? null))
        )
          card.append(
            el('p', {}, '키가 만료되었거나 변경됐습니다. 유효한 키를 확인한 뒤 다시 요청하세요.'),
            reject,
          );
        else if (['store', 'project'].includes(req.mode) && !available)
          card.append(el('p', {}, '보관하려면 OS 저장소가 필요합니다.'), reject);
        else if (req.action === 'request') card.append(editor(req, req.alias, old));
        else
          card.append(
            el(
              'div',
              { class: 'form-actions' },
              submit(
                events[req.action] + ' 승인',
                () => ({ action: 'approve', id: req.id }),
                req.action === 'enable'
                  ? ''
                  : '기존 사용 권한이 회수되고 연결된 실행이 중지될 수 있습니다. 계속할까요?',
                'primary',
              ),
              reject,
            ),
          );
        restore(card, [req.id, old?.ref, data.storage, data.env_epoch].join('/'));
        root.insertBefore(card, root.querySelector('.vault-section:nth-child(2)') || null);
      }
      if (scope === 'global' || !data.enabled) drafts.clear();
      if (data.enabled) {
        const grants = Object.entries(data.leases);
        root.append(
          section(
            '사용 중인 권한',
            el(
              'p',
              {},
              '모두 회수하면 이 범위의 다른 세션과 자동 실행에도 적용됩니다. 보관한 값은 남습니다.',
            ),
            grants.map(([id, v]) =>
              line(
                v.alias,
                (v.scope === 'global' || scope === 'global' ? '공용' : '프로젝트') +
                  ' · 세션 ' +
                  (v.recipient || '확인 불가') +
                  ' · ' +
                  (v.once ? '한 번 · ' : (v.remaining ?? 0) + '회 남음 · ') +
                  v.target +
                  ' · ' +
                  at(v.expires) +
                  ' 만료',
                submit('회수', () => ({ action: 'release', id })),
              ),
            ),
            submit(
              '모두 회수',
              () => ({ action: 'clear' }),
              '모든 사용 권한과 자동 실행 허용을 회수합니다. 연결된 실행도 중지될 수 있습니다. 계속할까요?',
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
                '저장한 비밀과 교체 예약, 사용 권한을 모두 제거할까요? 이 키에 연결된 실행이 중지될 수 있습니다.',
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
              .map((r) =>
                line(
                  [
                    r.alias,
                    { global: '공용', project: '프로젝트' }[r.source],
                    { once: '한 번', hour: '1시간', session: '세션' }[r.lifetime],
                    events[r.event] || r.event,
                  ]
                    .filter(Boolean)
                    .join(' · '),
                  at(r.time),
                ),
              ),
          ),
        );
    });
  };

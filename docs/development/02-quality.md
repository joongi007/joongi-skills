# 테스트와 문서 정합성

문서 ID: DEV-QUALITY · 요구사항: REQ-PROCESS, REQ-KNOWLEDGE

## 검사 수준

| 수준 | 증명할 것 | 대표 실패 |
|---|---|---|
| 단위 | 독립 함수·상태 전이 | 경계값·잘못된 입력·허용하지 않은 전이 |
| 계약 | 버전별 요청·응답·오류 | metadata 누락·다른 schema·ID 충돌 |
| 통합 | 실제 transport와 저장소 연결 | 세션·재연결·파일 갱신·timeout |
| 수용 | 사용자의 처음부터 끝까지 흐름 | 설치 후 새 프로세스 실행 불가·제거 시 손상 |
| 문서 | 설명과 실제 계약 일치 | CLI 인자·경로·지원 표가 코드와 다름 |

## 이 저장소의 기본 검증

문서 사이트 빌드 검사를 위해 개발 가상환경에서 빌드 전용 패키지를 준비한다.

```bash
python3 -m pip install --require-hashes --only-binary=:all: -r requirements-docs.txt
./build.sh --check
python3 scripts/check_docs.py
python3 scripts/check_contracts.py
python3 -m joongi_hub --help
```

코드를 바꿨다면 프로젝트에 설정된 타입 검사와 린트·포맷을 로컬에서 실행하고 관련 테스트부터 돌린다.
런타임 전반을 바꿨거나 변경을 통합 검증할 때 전체 테스트를 실행한다.

```bash
python3 -m joongi_hub sandbox --prepare
python3 -m unittest discover -s tests -v
```

lint·문서 검사·mutation 결과는 [검증 기록](03-verification.md)에 실제 명령과 함께 적는다.
실행하지 않은 검사는 통과했다고 쓰지 않는다.
로컬과 CI의 실행 범위, 느린 검사와 캐시의 판단 기준은 [플레이북 §26](../../skills/engineering-playbook/references/documentation-testing.md)을 따른다.

## 린트와 포맷

Git으로 클론한 Linux·WSL 환경에서 Python 개발 가상환경과 Node 22.13 이상을 준비한다.
GNU `as`와 [actionlint 1.7.12](https://github.com/rhysd/actionlint/releases/tag/v1.7.12)를 PATH에 둔다.
ARM Linux·WSL에서는 i386 fixture 검사에 `i686-linux-gnu-as`를 사용한다.
전체 검사를 하려면 `pwsh`와 PSScriptAnalyzer 1.24.0도 준비한다.

```bash
npm ci --ignore-scripts
python3 -m pip install --only-binary=:all: -r scripts/quality/requirements.txt
pwsh -NoProfile -Command 'Install-Module PSScriptAnalyzer -RequiredVersion 1.24.0 -Repository PSGallery -Scope CurrentUser'
python3 -B scripts/check_quality.py
```

CI에서도 마지막 명령을 실행한다. 포맷을 적용하려면 `--write`를 추가하고 diff를 확인한다.
PowerShell이 없는 환경에서는 `--scope posix`로 나머지를 검사할 수 있다. PowerShell만 확인하려면 `--scope powershell`을 사용한다.

| 대상 | 검사와 포맷 |
| --- | --- |
| Python, JavaScript | Ruff, ESLint와 Prettier |
| Bash, PowerShell | ShellCheck와 shfmt, PSScriptAnalyzer와 Invoke-Formatter |
| HTML, CSS | Prettier 구문·포맷, Stylelint 및 별도 사이트 빌드와 브라우저 검증 |
| JSON, YAML, TOML | 중복 JSON 키, Prettier, GitHub Actions의 actionlint, TOML의 Taplo |
| Markdown, i386 어셈블리 fixture | UTF-8·LF·파일 끝 줄바꿈, 문서 계약 검사와 GNU `as --32` 구문 검사 |

새 파일도 Git의 제외 규칙에 걸리지 않으면 검사한다. 생성된 앱 번들·보고서·`AGENTS.md`, lockfile, vendored 코드, `.local/`은 소스 포맷 범위에서 제외한다.
Markdown 본문의 줄바꿈과 공백은 작성자의 배치를 유지한다.
이 표는 Joongi Hub 저장소의 검사 범위다. Rust·Go·Java·C·C++·C# 등 다른 프로젝트에서는 [플레이북의 언어별 검사 도구](../../skills/engineering-playbook/references/lint-toolchains.md)를 참고한다.

## 테스트 설계

기대값은 명세의 독립 값으로 정한다. 같은 구현 helper로 actual과 expected를 만들지 않는다.
정상 호출과 함께 timeout, broken JSON, 비정상 subprocess 종료, 잘못된 경로,
취소·중복 요청, 서버명·도구명 충돌, 기존 설정 변경을 검증한다.
fixture는 실제 JSON-RPC를 읽고 응답해야 하며 실제 client adapter가 이를 호출해야 한다.
외부 계정 인증 없이 재현 가능한 fixture와 외부 제품의 실접속 결과를 구분한다.

## AST 뮤테이션 테스트

`scripts/mutation_check.py`는 Python AST에서 비교 연산자 반전, and/or 교체, not 제거,
if 분기 고정, boolean 반전·정수 경계 변경을 자동 열거한다. 각 변이는 임시 소스에서
독립 실행되며 원본 파일을 수정하지 않는다. 기본 캠페인은 소유권과 지속성 경계인
`storage.py` 전체를 `tests.test_storage_contracts`로 검증한다.

기본 캠페인도 여러 번 실행하면 시간이 오래 걸린다. 용도에 맞는 명령 하나를 고른다.

| 목적 | 명령 |
|---|---|
| 보고서 생성 | `python3 scripts/mutation_check.py --report dist/mutation-report.json` |
| 살아남은 변이가 있으면 실패 처리 | `python3 scripts/mutation_check.py --fail-on-survivor` |
| 대상·테스트·변이 연산자 지정 | `python3 scripts/mutation_check.py --target joongi_hub/storage.py --tests tests.test_storage_contracts --operators comparison,boolean,branch` |

baseline 통과를 먼저 확인하고 killed·survived·timeout·invalid를 별도 기록한다.
구문 오류를 테스트가 잡아낸 결함으로 세지 않는다. 기본 명령은 살아남은 변이도 모두 보고하며,
모든 변이를 검토한 대상에서만 `--fail-on-survivor`를 사용한다. 특정 모듈의 탐지율을 전체
코드의 mutation coverage로 부르지 않는다. 재현 결과와 동등 변이 판단은
[mutation 보고서](mutation-report.json)를 본다.

이 저장소의 기존 CI는 Linux·Python 3.14 한 조합에서 storage 캠페인을 `--fail-on-survivor`로
실행해 미탐·invalid·timeout·baseline 실패를 차단한다. 예외 허용 목록은 없다.
새 대상이나 전체 캠페인은 로컬의 별도 검증 시간에 실행하고, CI에 추가할 때는 소요 시간과 적용 범위를 검토한다.
JSON 표현만 바꾸는 변이도 Registry의 4 MiB 제한과 결합하면 재조회 실패를 일으킬 수 있다.
ASCII·한국어 대용량 레코드의 실제 저장·재조회를 포함해 검사한다.
변이 수와 결과는 검사한 커밋에 따라 달라진다. 현재 변경의 결과는 해당 CI 실행에서 확인한다.

1. 초기 대상: 경로 허용 판단, 설치 소유권·hash 판단, 버전 분기, task 전이.
2. 분기 반전·경계 변경·반환 변경·검사 제거 후 기존 테스트가 실패하는지 확인한다.
3. 살아남은 변이는 테스트 누락·동등 변이·의도한 지원 범위 밖으로 분류한다.
4. 중요한 변이만 기준으로 삼고 생성 UI 코드나 외부 schema 전체에 점수 목표를 강제하지 않는다.

뮤테이션을 구현했다는 사실과 실행 결과는 다르다. 도구·대상·변이 수·kill/survive·시간을 기록한다.
수동 seed 결함 테스트와 AST 자동 생성 캠페인의 결과를 구분한다.

브라우저 CI는 Chrome 라이브러리가 설치된 GitHub 호스트에서 Playwright Chromium을 사용한다.
OS 패키지를 매번 다시 설치하지 않고, 한글 렌더링용 Noto Sans KR은 Google Fonts의 고정 commit·
SHA-256으로 검증해 CI 홈에만 설치한다. 폰트는 사용자 런타임이나 Pages 번들에 포함하지 않는다.
출처·라이선스: [Google Fonts Noto Sans KR](https://github.com/google/fonts/tree/b38c5c93af322c45f633e17ac440ec1e6c94d489/ofl/notosanskr), SIL Open Font License 1.1.

## 문서 정합성 절차

변경한 REQ-ID에서 설계·ADR·테스트·운영 예제로 이동하여 같은 동작을 설명하는지 확인한다.
로컬 링크, routing의 참조 파일, 중복 ID, 폐기 용어와 설정 키를 검사한다.
문법·링크 검사는 의미의 일치까지 증명하지 않으므로 별도 검토한다.
새 ADR은 [설계 결정 목차](../adr/00-index.md)에 등록한다. 과거 ADR을 대체하면 양쪽과 현재 정책 문서의 링크를 갱신한다.

검색의 limit/detail과 노출 정책도 실행 계약으로 검사한다. stdio·HTTP의 기본값과 예외,
정확한 상세 조회, source·분류·프로필의 off 동작, metadata 변경 후 캐시, 통계의 비밀 비기록,
native 설치 제외의 새 에이전트·업데이트·복원까지 실제 fixture로 확인한다.
[검사 계획과 독립 조사](07-catalog-contract-audit.md)를 따른다.

명시적 인터페이스·버전·capability·경로 주장은 [실행 가능한 계약](../architecture/04-contracts.md)으로
관리한다. `check_docs.py`는 contracts.json이 있는 저장소에서 이 검사도 함께 실행하므로,
링크만 맞고 실제 API나 CLI·설치 경로가 달라진 변경을 통과시키지 않는다.

## 정적 문서 사이트 검사

Python 테스트 전에 빌드 전용 패키지를 준비한다. Hub 런타임 의존성과는 별개다.

```bash
python3 -m pip install --require-hashes --only-binary=:all: -r requirements-docs.txt
python3 -B -m unittest tests.test_site_docs tests.test_pages tests.test_publication -v
```

`npm run test:browser`에는 생성된 HTML의 JavaScript 없는 탐색·본문 목차·모바일 레이아웃 검사도 포함된다.
Python 테스트는 전체 문서의 상대 링크·제목 앵커, 코드 예제·표·안전한 HTML 출력과 공개 경로 제외를 확인한다.

## 인증 저장소와 문서 도표 보안

`tests/test_security_boundaries.py`는 무인증 HTTP·범위 바꾸기·승인 재사용·비밀 반사를 검사한다.
`tests/test_credential_store.py`는 키링 잠금·저장 실패·명시적 이전·새 인스턴스 읽기를 검사한다.
`native-vault` CI는 Linux Secret Service, Windows DPAPI, macOS Keychain을 실제 사용한다.
로컬에서 native 검사를 실행하면 임시 가짜 토큰을 OS 키링에 저장한 뒤 지운다.

```bash
JOONGI_TEST_NATIVE_VAULT=1 python3 -B -m unittest tests.test_credential_store.NativeCredentialStoreTests -v
node tests/mermaid_security.mjs
```

Mermaid 보안 검사는 정상 도표, SVG 스크립트·이벤트·foreignObject 제거,
설정 재정의·click·외부 CSS 거절을 포함한다. 문서 브라우저 검사는 JavaScript를 끈 상태에서
실제 SVG 표시·링크·모바일 폭을 확인한다. 배포 후 검사도 공개 SVG를 다시 내려받는다.

Linux CI는 실제 Landlock·Docker 경계 검사를 수행한다. Windows의 프로토콜 단위 fixture에는
테스트 전용 executor를 사용하며 제품의 미격리 실행 경로를 만들지 않는다. Docker boundary 검사는
Linux/WSL에서 실제 프로세스로 수행한다.

## 실제 에이전트의 도구 선택 확인

선택 검사로 `python3 scripts/evaluate_hub.py`를 실행합니다. 로컬 Codex 로그인과 모델 사용량이 필요합니다. 요청 예문, 도구 메타데이터와 읽은 스킬이 모델에 전달되므로 공개 가능한 체크아웃에서만 실행하세요. 일반 CI에는 넣지 않습니다.

기본은 gpt-5.6-luna, effort low입니다. 계정에서 사용할 수 없다면 `--model`로 변경합니다. `--case guided`는 Hub 호출을 명시하고 `--case consent`는 자유 질문에서 측정 범위와 동의를 확인합니다. 모델이 호출 없이 추측하거나, 조회 중 변경을 시도하거나, 필요한 가이드를 읽지 않으면 실패로 기록합니다. JSON 출력은 자동 채점 보조 자료입니다. 답변이 측정값을 과장하거나 사용자 동의를 가정했는지 사람이 별도로 확인하세요.

제품명을 질문에서 뺀 세 사례는 다음 명령으로 확인합니다. 각 사례는 모의 서버만 등록한 임시 프로필에서 실행합니다.
해당 참조 문서를 읽었는지, 원본 링크와 적용 기준을 답했는지, 외부 서비스 호출을 시도했는지 확인합니다.

```bash
python3 scripts/evaluate_hub.py --case motion --case storage --case reliability
```

### 도구 목록과 실제 사용량 비교

측정은 두 가지로 나눕니다. 첫 번째는 도구 목록과 주고받은 JSON의 크기입니다. 두 번째는 에이전트가 실제로 작업할 때 보고한 사용량입니다. 둘을 합산하거나 한쪽에서 관찰한 차이를 요금 절감률로 해석하지 마세요.

#### 직렬화한 토큰 수

별도 가상환경에 `tiktoken==0.14.0`을 준비하고 아래 명령을 실행합니다. 처음에는 `o200k_base` 인코딩 자료를 다운로드할 수 있습니다. 외부 계정이나 실제 도구는 호출하지 않습니다.

```bash
python3 scripts/measure_hub_tokens.py --samples 5
python3 scripts/measure_hub_tokens.py --samples 5 --decision wait
python3 scripts/measure_hub_tokens.py --samples 5 --decision deny
```

초깃값은 지침과 도구 목록의 합입니다. 전체 값에는 인자와 응답도 포함합니다. 직접 연결은 모의 서버를 한 번 호출합니다. Hub의 전체 노출은 알려진 이름으로, 기본 검색과 간소화는 검색과 상세 조회를 거쳐 같은 도구를 호출합니다. 승인 실험에서는 세 모드 모두 응답을 확인하고 승인 ID로 다시 요청합니다. 대기·거절 실험은 결정을 확인한 뒤 종료합니다. `completed`는 올바른 인자가 모의 서버에 한 번만 도달하고 결과까지 일치한 경우입니다. `pending`과 `denied`는 서버 도달 0회여야 합니다. 기대하지 않은 응답은 `failed`로 분류합니다.

아래는 같은 이름 규칙과 인자 하나를 쓰는 외부 도구 100개에서 한 도구를 선택한 측정값입니다. 전체 값은 5회 중앙값이며 승인 ID에 따라 조금씩 달라집니다.

| 연결 | 처음 보이는 도구 | 초기 토큰 | 완료까지 전체 토큰 |
|---|---:|---:|---:|
| 직접 연결 | 100 | 4,204 | 4,230 |
| Hub 전체 노출 | 130 | 11,314 | 11,783 |
| Hub 기본 검색 | 30 | 6,214 | 6,872 |
| Hub 간소화 | 7 | 1,712 | 2,370 |

외부 도구 하나에서는 직접 연결 72, 기본 검색 6,865, 간소화 2,370토큰이었습니다. 200개에서는 각각 8,430, 6,865, 2,377토큰이었습니다. 도구 수가 적으면 검색과 승인에 드는 비용이 더 클 수 있습니다. 외부 도구 0개는 로컬 가이드를 찾아 읽는 별도 사례입니다. 직접 연결과 비교하지 않습니다.

#### 실제 에이전트의 도구 선택

```bash
python3 scripts/evaluate_hub.py --compare-local runtime compact search-first direct
python3 scripts/evaluate_hub.py --compact --case setup-preview --case setup-register --case setup-launch --case setup-denied --case notes --case guided --case consent --case update-check --case secret-project --case skip
```

`gpt-5.6-luna`, 추론 강도 `low`로 같은 질문을 구성별로 한 번씩 실행했습니다. 공용 자원 상한과 실측값 구분, 실행 중인 주소 확인, 개발 서비스 예약, DB·API 통합 테스트 예약의 네 사례입니다. 직접 연결은 실행 전용과 같은 스키마의 도구 세 개만 노출한 대조군입니다. 기본 검색과 간소화는 제출 도구의 필수 인자가 다르고, 기존 승인 ID를 전달하는 `permit`도 지원합니다. 모든 구성에서 이 세 도구를 바로 호출할 수 있습니다. 별도 임시 프로필과 모의 실행 기록을 사용합니다. 실행기는 띄우지 않으며 두 예약은 SQLite 대기열에 각각 한 건만 들어가야 합니다.

| 구성 | 성공 | MCP 호출 합계 | 잘못된 호출 / 불필요한 추가 호출 | 전체 입력 | 그중 캐시 입력 | 출력 |
|---|---:|---:|---:|---:|---:|---:|
| 직접 연결 | 4/4 | 6 | 0 / 0 | 183,320 | 162,939 | 1,116 |
| 기본 검색 | 4/4 | 6 | 0 / 0 | 275,755 | 230,246 | 1,069 |
| 간소화 | 4/4 | 6 | 0 / 0 | 250,956 | 194,209 | 998 |
| 실행 전용 | 4/4 | 6 | 0 / 0 | 169,882 | 141,417 | 1,048 |

입력에는 클라이언트의 지침과 여러 차례의 대화가 포함됩니다. 캐시 입력은 전체 입력의 일부입니다. 실행 전용의 총 입력은 가장 적었지만 캐시를 제외한 입력은 직접 연결보다 많았습니다. 요청 순서, 모델과 클라이언트 버전, 캐시 상태를 함께 확인하세요. 간소화 모드의 별도 10개 사례도 모두 통과했습니다. 이 결과는 실서비스 호출, 부하 처리나 모든 질문의 성공률을 보장하지 않습니다.

### Colima의 검증 범위

[macOS 실행과 검증 범위](../operations/21-colima.md#검증-범위)를 먼저 확인하세요. `python3 -B -m unittest tests.test_workspace_colima tests.test_ci_colima tests.test_ci_colima_install`은 VM을 띄우지 않는 로컬 검사입니다. [실제 VM 검사](../../tests/test_colima_live.py)는 일회용 GitHub 호스팅 러너에서만 실행하도록 제한합니다. 일반 단위 검사에서 건너뛴 항목을 통과로 세지 마세요.

[도구 설치 코드](../../scripts/ci_colima_install.py)에서 가상화 사전 확인과 버전·무결성 검사를, [결과 수집 코드](../../scripts/ci_colima.py)에서 단계별 상태와 정리 결과를 확인하세요. 러너를 배정받지 못하면 해당 러너에서 보고서를 만들 수 없습니다. GitHub 배정 기록을 먼저 확인하고 실행이 시작된 뒤의 테스트 실패와 구분하세요.

[Colima의 Intel Mac 검사](https://github.com/abiosoft/colima/actions/runs/38473496670/job/115558293666)에서는 Docker와 k3s를 함께 시작하는 단계가 9분 53초 뒤 성공했습니다. Mac에서 k3s를 처음 설치할 때의 제한은 20분입니다. CI는 설치에 이미 쓴 시간과 정리 시간을 제외하고도 부팅과 초기 확인에 쓸 시간이 남았는지 검사합니다. 시간 초과 시에는 `markers`와 `progress`에 기록된 단계와 실제 종료 상태를 대조하세요.

일회용 VM은 Ubuntu에서 2 vCPU, Intel Mac에서 3 vCPU를 사용합니다. 메모리 4 GiB와 가상 디스크 20 GiB는 두 환경에서 같습니다. 작업이 대기할 때 CPU뿐 아니라 [공용 한도와 예약량](../operations/21-colima.md#자원-확인-기준)도 확인하세요. Mac의 개별 시나리오는 최대 8분, Ubuntu는 6분으로 제한합니다. 전체 검사에는 60분을 배정하고 정리와 보고에 쓸 시간을 미리 남깁니다.

시나리오를 진행하는 프로세스에서 `cpu_samples`는 작업을 배정할 때, `recheck_cpu_samples`는 실행 직전에 호스트와 VM의 CPU 여유를 함께 읽은 횟수입니다. 별도 프로세스로 시작한 작업 관리자의 측정값은 여기에 포함되지 않습니다. `cpu_host_min_m`·`cpu_host_max_m`, `cpu_vm_min_m`·`cpu_vm_max_m`의 단위는 밀리코어입니다. 두 곳의 최댓값을 서로 다른 시각에 관측했을 수 있습니다. 어느 한 시점에 두 곳 모두 얼마나 여유가 있었는지 보려면 매번 두 값 중 작은 값을 택한 뒤 그중 최댓값을 기록한 `cpu_joint_max_m`을 확인하세요. 이 수치는 보호 여유와 예약량을 빼기 전 값입니다. 실행 직전 값에는 `recheck_`가 붙습니다. 측정한 쌍이 없으면 횟수만 0으로 기록합니다.

Ubuntu CI에서만 일회용 러너의 그룹에 `/dev/kvm` 읽기·쓰기를 허용합니다. [통합 검사 워크플로](../../.github/workflows/colima.yml)는 VM을 다시 켤 때 장치가 재생성돼도 권한이 유지되도록 `/run/udev/rules.d`에 임시 규칙을 둡니다. 사용자 PC에 이 규칙을 설치하지 않습니다.

정리 결과에서는 `remaining`이 0인지 확인하세요. `containers_seen` 등은 확인하는 동안 관찰한 최대 개수입니다. [kubelet은 사용하지 않는 컨테이너를 1분 주기로 정리합니다](https://kubernetes.io/docs/concepts/architecture/garbage-collection/#container-image-garbage-collection). 테스트 네임스페이스에서 종료된 Pod 컨테이너만 남았으면 재확인 시간을 20초에서 85초로 늘립니다. 추가 삭제 명령은 보내지 않습니다. 끝까지 남은 자원이 있거나 정리 여부를 확인하지 못하면 실패입니다.

### 여러 프로젝트의 실행과 정리

[실행 예제](../operations/20-workload-runs.md)의 DB, API, 검사 컨테이너를 [실제 런타임 테스트](../../tests/fixtures/workloads.py)에서 실행합니다. CI의 `workspaces (compose)`와 `workspaces (k3s)`는 각각 별도의 Linux 실행기를 사용합니다. CPU 전용이며 k3s는 단일 노드입니다. 컨테이너, HTTP 요청, 실행 결과와 정리는 실제로 확인합니다. 호스트 여유량은 같은 조건으로 비교하기 위해 고정 입력을 사용하며, 동시 실행 한도는 2개, 메모리 예산은 768MiB입니다.

아래는 [Compose 실행 기록](https://github.com/joongi007/joongi-skills/actions/runs/52261910928/job/161617627378)과 [k3s 실행 기록](https://github.com/joongi007/joongi-skills/actions/runs/52261910928/job/161617627197)에서 조건별로 한 번씩 측정한 결과입니다. 대기는 접수부터 자원 예약까지, 전체 시간은 동시 요청 시작부터 마지막 작업 정리까지입니다.

| 실행기 | 프로젝트 | 최대 동시 예약 | 최장 대기(초) | 전체 시간(초) | 작업 RSS 합계(MiB) | 호스트 시작 / 최고(MiB) | 상태 DB 증가(KiB) |
|---|---:|---:|---:|---:|---:|---:|---:|
| compose | 1 | 1 | 0.01 | 19.29 | 59.56 | 1037 / 1089 | 0 |
| compose | 3 | 2 | 16.53 | 33.67 | 59.48 | 980 / 1116 | 16 |
| compose | 5 | 2 | 33.82 | 49.94 | 59.56 | 976 / 1110 | 32 |
| k3s | 1 | 1 | 0.01 | 24.22 | 59.14 | 1600 / 1671 | 0 |
| k3s | 3 | 2 | 23.25 | 46.00 | 59.64 | 1606 / 1716 | 16 |
| k3s | 5 | 2 | 136.74 | 160.93 | 59.43 | 1625 / 1752 | 28 |

작업 RSS 합계는 각 프로세스가 보고한 `ru_maxrss`를 작업별로 합한 값 중 최댓값입니다. 서로 다른 순간의 최댓값을 더할 수 있습니다. 호스트 사용량은 약 250ms마다 Linux의 `MemTotal - MemAvailable`을 읽은 값으로 실행기와 다른 프로세스도 포함합니다. 전체 18개 작업이 성공했습니다. 작업 소유로 확인된 잔여 객체는 0개, 각 프로젝트 `.local`에 남은 파일은 0바이트였습니다. 상태 DB의 파일 크기 변화는 별도로 표시했습니다. 이미지 캐시, 다른 프로젝트의 볼륨, WSL 가상 디스크까지 줄었다는 의미는 아닙니다.

5개 프로젝트의 k3s 결과에는 대기 시간이 최대 136.74초인 작업이 있습니다. 이 작업은 예약 뒤 정리까지 약 24초 걸렸습니다. 먼저 자리를 받은 두 작업은 각각 약 97초, 101초 동안 자리를 사용했습니다. [같은 설정의 다른 실행](https://github.com/joongi007/joongi-skills/actions/runs/52252157348/job/161585730381)은 5개가 54.67초에 끝났습니다. 실행기 부하나 특정 단계의 지연을 원인으로 단정할 수 없습니다.

다음 실행에서는 `WORKLOAD_RESULT`의 `wait_s`(대기), `reserved_s`(예약 후 정리까지), `transitions_s`(각 작업에서 관찰한 상태와 시점, 최대 16개)를 확인하세요. 관찰 사이에 짧은 상태가 빠질 수 있습니다. 개별 작업 기한은 120초로 유지합니다. 테스트 전체의 대기 한도는 두 개씩 실행하는 횟수에 120초를 곱하고 정리 여유 60초를 더합니다.

[후속 실행](https://github.com/joongi007/joongi-skills/actions/runs/52269505666/job/161642691245)에서는 k3s 검사 하나가 실패했습니다. 당시에는 어느 단계가 늦었는지 구분할 기록이 없었습니다. 이후 k3s 검사는 워커처럼 한 번 확인한 뒤 5초 기다립니다. 실패하면 `WORKLOAD_FAILURE`에서 단계별 상태와 마지막으로 확인한 Job·Pod의 시작과 종료 시각, 가장 오래 걸린 조회 시간, 정리 결과를 함께 확인하세요. 단계별 값은 상태, 시작 확인 여부, 재시작 횟수, 사유, 시작·종료 시각 순입니다. 측정을 위해 조회를 추가하거나 기한을 늘리지 않습니다. 정리 전후의 Job 응답과 마지막 Pod 조회도 같은 방식으로 기록합니다.

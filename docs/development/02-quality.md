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

선택 검사 환경에 `tiktoken`을 설치하고 `python3 scripts/measure_hub_tokens.py`를 실행합니다. 최초 실행에서 인코딩 자료를 내려받을 수 있습니다. `o200k_base`로 초기 지침과 도구 목록, 한 번의 조회에 든 인자와 결과를 합산합니다. 외부 도구가 없는 경우는 로컬 문서 조회입니다. 외부 도구가 있는 경우는 같은 모의 도구를 전체 노출에서 직접 호출하고 나머지 모드에서는 검색·상세·호출합니다. 모델의 내부 지침, 캐시, 추론 비용은 제외합니다.

`python3 scripts/evaluate_hub.py --compact --case reserve --case endpoints --case consent`로 실제 모델을 확인합니다. `reserve`는 임시 프로젝트의 가짜 Docker 소켓과 실행기가 없는 대기열을 사용합니다. 이 사례의 임시 Codex 설정에서만 `hub_workspace_submit`을 사전 승인하고 실제 대기열에 한 건만 등록됐는지 확인합니다. `endpoints`는 모의 실행 기록을 조회합니다. 기본 모드와 같은 질문을 반복해 `usage`의 전체 입력과 캐시 입력, 답변 품질을 함께 비교합니다. 단일 실행이나 직렬화 수치만으로 요금 절감률을 추정하지 않습니다.

모의 외부 도구 100개 중 하나를 호출한 예시에서 전체 노출은 8,274토큰, 기본 검색은 3,350토큰, 간소화 모드는 1,556토큰이었습니다. 도구가 하나라면 직접 호출이 3,225토큰으로 기본 검색보다 저렴했습니다. 검색할 후보가 적으면 상세 조회에 드는 비용도 고려하세요.

같은 질문을 모드별로 한 번씩 실행한 결과입니다. 모델은 `gpt-5.6-luna`, 추론 강도는 `low`였습니다. 캐시를 포함한 전체 입력 토큰은 클라이언트의 기본 지침과 대화 횟수에 따라서도 달라집니다.

| 질문 | 기본 검색 | 간소화 |
| --- | ---: | ---: |
| 실행 중인 서비스 주소 조회 | 55,131 | 53,434 |
| docs와 notes 구분 | 79,731 | 79,653 |
| 도구 없이 답할 수 있는 질문 | 11,276 | 11,853 |

# 연결 방식과 웹 UI 실행

문서 ID: OPS-CONNECTION-MODES · 요구사항: REQ-REGISTRY, REQ-PROTOCOL, REQ-INSTALL, REQ-UI

기본값은 순수 stdio다. 에이전트가 MCP 연결 시 Hub를 실행하므로 사용자가 먼저 서버를 켤 필요는 없다.
웹 UI는 연결·인증·스킬을 관리할 때 선택적으로 실행한다. Hub 본체는 로컬에 설치한다.
Hub에서 Compose·k3s로 개발 서비스를 실행하려면 [로컬 개발 환경 실행과 정리](18-local-workspaces.md)를 참고한다.

## 필요할 때만 설정 창 열기

에이전트에 “Hub 설정 화면 열어줘”라고 요청하면 `hub_open_settings({"mode":"temporary"})`를
사용한다. 기본 모드이며 로컬 stdio 연결에서만 열 수 있다. 관리 URL·토큰은 OS 브라우저에만
전달하고 MCP 응답에는 모드와 열기 성공 여부만 돌려준다. stdio→HTTP 로컬 중계에서도 지원한다.

임시 화면은 기존 상태 저장소를 사용한다. 설정을 저장해도 계속 열려 있고, 창을 닫거나
**이 설정 창 닫기**를 누르면 약 5초 뒤 웹만 정리한다. 여러 탭 중 하나라도 연결을 유지하면
계속 실행한다. 새로고침은 새 문서 lease로 이어진다. 종료 신호가 빠지면 마지막 화면 연결 확인 후
120초 이내에 정리하며 절대 수명은 8시간이다. stdio 종료 시에도 정리한다.
임시 UI는 MCP HTTP 서버로 사용할 수 없으며 `endpoint.json`에도 등록하지 않는다.

계속 관리하려면 `hub_open_settings({"mode":"persistent"})` 또는 로컬 터미널의 `joongi-hub open`을
사용한다. 이미 같은 저장소의 상시 웹이 실행 중이면 일반 설정 요청은 그 웹을 재사용하며,
이때는 화면에 상시 모드를 안내하고 창을 닫아도 서버를 중지하지 않는다. 종료는 `joongi-hub stop`이다.
공용·프로젝트·연결 설정 변경은 같은 저장소에 저장되므로 두 화면 사이에서 유지된다.

비밀과 프로젝트 환경의 입력 요청은 해당 연결에서만 유지한다. 소유자가 입력 창을 닫았거나 브라우저가 열리지 않았다면 같은 stdio 또는 로컬 브리지에서 `hub_open_settings({"view":"secrets"})`로 임시 창을 다시 연다. 이때 `persistent`는 사용할 수 없다. HTTP URL과 인증 헤더를 에이전트에 직접 등록했다면 연결한 HTTP Hub의 **비밀 관리**에서 요청을 확인한다.

프로젝트 등록과 첫 실행 요청은 **프로젝트 범위**에서 확인한다. 같은 stdio 연결에서 `hub_open_settings({"view":"projects"})`로 다시 열 수 있다. 직접 HTTP 연결은 해당 웹의 프로젝트 범위에서 **내용 확인**을 누른다. [단건 승인과 상태 조회](05-auth-project-skills.md#프로젝트-첫-실행과-단건-승인)

## 세 가지 방식

| 설정 | 에이전트 연결 | HTTP Hub가 없을 때 |
|---|---|---|
| stdio | 자체 Hub 프로세스. HTTP 탐색도 하지 않음 | 정상 실행 |
| stdio + HTTP (`hybrid`) | stdio 접점을 통해 같은 저장소의 HTTP Hub 공유 | 기본은 stdio 자체 실행, 오류로 중단하도록 선택 가능 |
| HTTP (`http`) | 자동 등록은 stdio 브리지를 거쳐 HTTP Hub에 연결. URL과 인증 헤더를 직접 등록한 경우에만 Streamable HTTP로 직접 연결 | 오류. HTTP Hub를 별도로 시작해야 함 |

혼합 모드의 결정은 연결 시작 시 한 번만 한다. 초기 health 검사로 같은 상태 저장소·실행 인스턴스를
확인한다. 연결된 HTTP Hub가 나중에 종료돼도 요청을 stdio에서 다시 실행하지 않는다.
이미 실행 중인 stdio가 나중에 켠 HTTP Hub로 옮겨가지도 않는다. MCP 연결 또는 에이전트 세션을 다시 연다.
에이전트가 연결을 유지하는 동안 stdio 프로세스도 대기한다. 정상 EOF와 WSL/POSIX의 SIGTERM은
Hub가 실행한 MCP 프로세스도 정리한다. Windows의 강제 TerminateProcess나 전원 종료는
정상 종료와 같지 않으므로 에이전트의 정상 연결 종료 또는 stop을 사용한다. 사용하지 않는 upstream의 자동 유휴 종료는
현재 구현하지 않았다. 여러 에이전트에서 MCP 프로세스를 공유하려면 혼합 또는 HTTP 모드를 사용한다.

검색의 기본값과 native 도구 노출 정책은 세 방식 모두 같은 Hub 서비스에서 처리한다.
기본은 5개/summary 검색 → 정확한 상세 → 호출이며, App·명시적 Task 도구만 직접 노출한다.
[검색 계약](08-catalog-search.md)과 [선호의 owner 경계](14-catalog-preferences.md)를 따른다.
연결 방식은 전송 선택이고, 카탈로그 설정은 사용할 항목·출처 선택이다.

## 설정하기

웹의 **연결 설정**에서 방식을 저장한다. 공용 설정은 기본값이고, 프로젝트 범위는 이를 상속하거나
별도 방식으로 바꿀 수 있다. 방식 변경은 연결 설정만 바꾸며 스킬·인증·Tasks 저장소를 이동하지 않는다.
독립 stdio 프로세스들의 자격증명 갱신은 재진입 가능한 OS 파일 잠금으로 직렬화한다.

CLI에서도 같은 설정을 쓴다. `joongi-hub state`에서는 실제 저장 경로·백업 위치를 확인한다.
MCP의 `hub_status`는 절대 경로 없이 등록 수·임시 저장소 경고·백업 유무를 반환한다. [저장소 일관성과 복구](07-state-consistency.md)를 참고한다.

다음 중 저장할 설정 하나만 선택한다. `my-project`는 등록한 프로젝트 ID로 바꾼다.

| 저장할 설정 | 명령 |
|---|---|
| 공용 stdio | `joongi-hub configure --mode stdio` |
| 공용 hybrid, HTTP 연결 실패 시 stdio | `joongi-hub configure --mode hybrid --fallback stdio` |
| 특정 프로젝트의 HTTP 연결 | `joongi-hub configure --profile my-project --mode http --url http://127.0.0.1:8765` |

`--state-dir`을 지정했다면 모든 명령과 에이전트 연결에서 동일하게 지정한다. 연결 설정 파일은
공용 `connection.json`, 프로젝트는 해당 프로젝트의 Hub 상태 폴더 아래 `connection.json`이다.
웹의 **공용 기본 설정 따르기**는 프로젝트 재정의를 제거한다.

일회성 실행에서는 저장값보다 CLI 인자가 우선한다.

| 이번 연결에 쓸 방식 | 에이전트가 실행할 명령 |
|---|---|
| stdio | `joongi-hub stdio --mode stdio` |
| hybrid, HTTP 연결 실패 시 오류 반환 | `joongi-hub stdio --mode hybrid --fallback error` |
| HTTP 전용 브리지 | `joongi-hub stdio --mode http --url http://127.0.0.1:8765` |

프로젝트 연결에는 현재 등록을 식별하는 `--registration` 값이 포함된다. 프로젝트를 지우고 같은 ID로 다시 등록하면 이전 연결은 종료하고 이 프로젝트에서 다시 등록한다. `--profile`만 있고 `--registration`이 없는 기존 설정은 다시 적용하기 전까지 같은 ID의 새 프로젝트에 연결될 수 있다.

`configure`는 기본적으로 토큰이 없는 명령과 인수만 표시한다. HTTP 주소와 헤더를 직접 입력해야 하는 클라이언트에 한해 `configure --mode http --direct-http`를 사용한다. 출력에는 유효한 Bearer 토큰이 있으므로 채팅·로그·저장소에 남기지 않는다.

HTTP 전용 브리지도 에이전트와는 stdio로 통신한다. 설치기와 관리 화면의 자동 등록은
현재 토큰을 읽는 stdio credential bridge를 사용해 HTTP Hub에 연결한다.
사용자가 직접 native HTTP 설정을 작성할 때만 URL과 범위별 Authorization 헤더를 함께 등록한다.
만료 시 해당 헤더를 갱신해야 한다. Hub 주소는 loopback HTTP만 허용하며,
localhost 입력은 127.0.0.1로 정규화한다. HTTP 전용 bridge는 지정한 URL을 그대로 우선하며
혼합 모드만 같은 저장소의 실행 중인 endpoint를 우선 탐색한다.
현재 원격 서버·다중 사용자 인증·TLS 역방향 프록시 배포를 제공하는 기능은 아니다.

## 에이전트에 반영하기

설정 저장 후 **내 에이전트에 등록** 또는 **이 프로젝트에 등록**에서 에이전트를 고른다.
**에이전트 등록 계획 보기 → 에이전트 등록 적용** 순서로 대상 파일을 검토한다.
다른 설정과 스킬은 유지하고, 다른 도구 소유이거나 직접 수정한 `joongi-hub` 항목은 덮어쓰지 않는다.
계획의 설정·manifest·대상 파일이 바뀌거나 15분이 지나면 다시 계획해야 한다.
현재 에이전트의 MCP 연결·세션은 다시 열어야 한다. 신뢰할 프로젝트의 설정을 로드하는 절차는
각 에이전트의 기능이며 Hub가 대신 승인하지 않는다.

공용 등록은 기존 installer manifest를 재사용하고, 프로젝트 등록은 프로젝트 밖의 해당 Hub profile 저장소
`managed-installations/connections/installation.json`에 소유권을 기록한다.
프로젝트 안의 이전 `.joongi/private/mcp-installation.json`은 신뢰하거나 자동 이전하지 않는다.
이전 기록만 있으면 기존 등록을 미관리 설정으로 보호해 변경이 차단될 수 있다. 프로젝트 연결 파일 경로는 다음과 같다.

| 에이전트 | 프로젝트 설정 파일 |
|---|---|
| Claude Code | `.mcp.json` |
| Codex | `.codex/config.toml` |
| Cursor | `.cursor/mcp.json` |
| Copilot CLI | `.github/mcp.json` |
| Gemini CLI | `.gemini/settings.json` |
| OpenCode | `opencode.json` 또는 기존 `opencode.jsonc` |

공용 MCP URL은 `/mcp`, 프로젝트 URL은 `/mcp/projects/프로젝트ID`다. URL로 고정된 프로젝트와
header·metadata·legacy session의 범위가 다르면 요청을 거절한다.
HTTP에는 범위별 Bearer 자격증명이 필요하므로 URL만 복사하면 401을 반환한다.
관리되는 설정은 credential bridge가 Authorization을 적용한다. 직접 native HTTP를 설정한다면
클라이언트 형식에 맞는 headers 또는 http_headers가 필요하다.
기존 URL만 등록했다면 에이전트 등록 계획을 다시 적용한다. 이 설정도 비밀이므로 공개 커밋하지 않는다.
관리 UI는 별도의 토큰을 사용하며 `joongi-hub open`으로 연다. 순수 stdio에는 HTTP 토큰이 필요 없다.

### 연결별 권한과 종료

- stdio는 연결 프로세스별로 분리한다. 기존 HTTP 초기화 방식은 `initialize`가 돌려준 `Mcp-Session-Id`를 유지한다.
- 세션 없는 프로토콜을 사용하는 직접 HTTP 클라이언트에는 Hub 전용 선택 헤더 `X-Joongi-Connection`이 있다. 연결 시작 시 안전한 난수 32바이트를 패딩 없는 base64url 43자로 만들고 같은 연결의 요청과 종료 시 `DELETE`에만 쓴다. 예를 들어 Python의 `secrets.token_urlsafe(32)`를 사용한다. 공용 설정 파일·로그·모델 입력에 이 값을 넣지 않는다. Bearer 인증은 그대로 필요하다.
- 연결을 끊으면 해당 권한을 정리한다. HTTP 연결의 유휴 만료는 8시간이다. 직접 HTTP로 관리하는 작업의 세션별 임대는 더 짧다. 120초가 지나기 전에 같은 연결에서 요청 또는 `ping`을 보내야 한다. 자동 등록한 혼합·HTTP 브리지는 로컬 stdio 프로세스가 실행 작업을 맡아 30초마다 갱신하고, 그 프로세스가 닫히면 반납한다.
- 두 식별자 모두 없는 무상태 HTTP로는 작업 제출·중지·임대, MCP Task 시작과 원문 수신이 불가능하다. 작업 제출·중지·임대 도구는 목록과 검색 결과에서도 빠진다. 직접 HTTP에는 `hub_open_settings`가 없으므로 관리 화면은 터미널에서 `joongi-hub open`으로 연다. 동기 외부 도구의 일회 승인 후 같은 요청을 재개하려면 `params._meta["joongi-hub/retryApproval"]`에 원래 승인 ID를 넣는다. 호스트 프로그램은 시작 후 받은 `control`로 상태를 확인하거나 중지한다. 승인 ID와 제어 값도 비공개로 관리한다.

프로젝트 연결이 공용 연결을 대체하는 우선순위는 에이전트마다 확인해야 한다. 에이전트가 직접 읽는
전역 스킬이나 다른 이름의 MCP를 Hub가 숨기지는 않는다.

**수동 연결 설정**에는 선택한 에이전트 형식의 서버 항목을 표시한다.
Windows 에이전트에서 WSL을 사용한다면 **Windows 에이전트에서 WSL 사용**을 펼친다. 배포판 이름을 확인하고 **Windows용 WSL 연결 생성 → Windows용 설정 복사**를 누른다.
배포판 이름과 현재 Linux Python·소스·상태 경로를 `wsl.exe -d 배포판 --exec …`의 인자 배열로 만든다.
이 결과는 Windows 쪽 설정에 복사한다. 현재 환경의 자동 등록 버튼이 Windows 설정을 자동 수정하지는 않는다.
HTTP 방식은 WSL 안에서 HTTP Hub를 실행하고 Windows에서 해당 localhost 주소에 접근할 수 있어야 한다.
Windows↔WSL localhost 전달은 사용자 WSL 네트워크 설정에 따라 달라진다.

## 설치와 함께 고르기

| 하려는 일 | 클론 루트에서 실행할 명령 |
|---|---|
| stdio로 설치 | `bash install.sh install --mode stdio` |
| hybrid로 설치하고 관리 웹 시작 | `bash install.sh install --mode hybrid --start` |
| HTTP로 바꾸고 관리 웹 시작 | `bash install.sh update --mode http --url http://127.0.0.1:8765 --start` |

Windows PowerShell에서는 동일한 인자를 `install.ps1`에 전달한다. `--dry-run`은 설정·런타임을
쓰거나 서버를 시작하지 않는다. `--start --port 8766`으로 포트를 바꿀 때 HTTP 등록 주소도
`--url http://127.0.0.1:8766`으로 맞춘다. 시작 실패가 이미 완료한 설치를 제거하지는 않는다.
다운로드 설치의 `--start`도 임시 다운로드 폴더가 아닌 설치된 런타임에서 실행한다.
일반 `joongi-skills update`는 기존 에이전트의 등록을 유지하고, 새 에이전트에는 저장한 연결 방식을 적용한다. `--mode`, `--url`, `--fallback`, `--wsl-distribution`을 지정하면 등록을 다시 생성할 수 있다. 별도 상태 경로나 스킬 경로를 사용한다면 해당 Hub의 **연결 설정**에서 대상과 경로를 먼저 확인한다.

## 필요할 때 켜고 끄기

| 하려는 일 | 명령 |
|---|---|
| 백그라운드 실행 | `joongi-hub start` |
| 실행 상태 확인 | `joongi-hub status` |
| 브라우저 열기, 필요하면 시작 | `joongi-hub open` |
| 백그라운드 서버 종료 | `joongi-hub stop` |
| 서버 다시 시작 | `joongi-hub restart` |
| 터미널에서 직접 실행하고 Ctrl+C로 종료 | `joongi-hub serve` |

브라우저 탭을 닫는 것과 HTTP Hub를 종료하는 것은 다르다. 웹에서도 **웹 UI 실행·종료**를 펼쳐
확인 후 중지할 수 있다. HTTP 연결과 진행 중인 작업은 종료의 영향을 받는다.
Hub가 시작한 stdio upstream은 정리하지만 외부 HTTP 서버까지 종료하지 않는다.
공용 연결 주소를 바꾼 뒤 `restart`를 실행하면 새 포트를 사용한다. `--port`를 지정하면 해당 값이 우선한다. 정상 종료·재시작은 설정·인증·기록을 보존하며 진행 중 작업을 자동 재개하지 않는다.
stdout은 stdio 모드에서 JSON-RPC 전용이다. daemon의 시작 오류는 상태 폴더의 `runtime.log`에 기록한다.

## 공식 에이전트 형식 근거

조회: 2026-11-08. 설정 형식 확인과 각 제품 전체의 실제 UI 검증은 구분한다.

- [Codex MCP](https://learn.chatgpt.com/docs/extend/mcp?surface=cli): native HTTP `url`.
- [Claude Code MCP](https://code.claude.com/docs/en/mcp): `type: http`, `url`.
- [Cursor MCP](https://prod.cursor.com/docs/mcp): `url`.
- [Gemini CLI MCP](https://geminicli.com/docs/tools/mcp-server/): Streamable HTTP `httpUrl`.
- [Copilot CLI](https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-command-reference): `type: http`, `url`, tools 및 프로젝트 `.github/mcp.json`.
- [OpenCode MCP](https://opencode.ai/docs/mcp-servers/): `type: remote`, `url`.

HTTP 모드의 관리되는 에이전트 설정은 자동 갱신 stdio credential bridge를 통해 HTTP Hub에 연결한다.
만료되는 Bearer를 에이전트 설정에 영구 저장하지 않는다. 사용자 정의 직접 HTTP 연결의 만료와
재발급은 [로컬 토큰 수명](10-security-boundaries.md#로컬-토큰-자동-교체)을 따른다.

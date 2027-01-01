# Joongi Skills & Hub

여러 AI 에이전트에서 같은 작업 지침과 도구를 쓰고, 프로젝트별 개발 서버와 테스트가 내 컴퓨터의 자원을 나눠 쓰도록 관리합니다.
**0.1.0 · 초기 릴리스**입니다. 개인 컴퓨터에서 사용하는 단일 사용자 도구이며, 인터넷 공개 서버로 제공하지 않습니다.

[소개와 제공 기능](https://joongi007.github.io/joongi-skills/guide.html) · [설치 사이트](https://joongi007.github.io/joongi-skills/) · [처음 사용하기](docs/getting-started/00-index.md) · [전체 문서](docs/00-index.md)

| 하고 싶은 일 | 처음 설치할 때 붙일 옵션 | 설치 후 확인 |
|---|---|---|
| 글쓰기·리뷰 지침을 에이전트에서 바로 쓰기 | `--skills-only` | 새 대화에서 `usual-korean`으로 문장을 다듬어 보세요. |
| 내 지침과 외부 도구만 연결하기 | `--hub-only` | 기본 스킬과 등록된 외부 서버가 없습니다. 내장 도구로 스킬 폴더나 서버를 추가합니다. |
| 여러 프로젝트의 테스트와 개발 서버 관리 | `--runtime-only` | [Linux·WSL에서 첫 작업 실행](docs/operations/20-workload-runs.md) · [macOS에서 Colima 연결](docs/operations/21-colima.md) (실험 단계) |
| 세 가지를 함께 쓰기 | 옵션 생략 | 기본 스킬 7개와 `joongi-hub` MCP 연결을 확인합니다. |

둘만 골라도 됩니다. 예를 들어 `--components 'hub,runtime'`은 기본 스킬 없이 MCP와 실행 관리를 설치합니다. 기존 설치를 바꾸기 전에는 [변경되는 범위](docs/installation/00-index.md#설치-구성-선택)를 확인하세요. 옵션 없이 다시 설치하면 기존 선택을 유지합니다.

**스킬**은 필요한 작업에서 읽는 Markdown 지침입니다. 폴더를 직접 복사해도 됩니다. **MCP**는 에이전트가 외부 도구를 찾고 호출하는 프로토콜입니다. 실행 관리만 설치해도 같은 이름의 `joongi-hub`를 통해 필요한 실행 도구를 제공합니다. 기본 stdio 연결은 에이전트가 시작하므로 별도 웹 서버가 필요 없습니다.

## 설치

Python 3.10 이상과 [GitHub CLI](https://cli.github.com/)를 먼저 준비하세요.
설치기가 기존 에이전트 설정 폴더를 감지합니다. 아래 명령 끝에 원하는 옵션을 붙이세요.
사용자 홈에 설치하며 에이전트 앱, 외부 MCP 서버, Docker 및 k3s는 별도로 준비합니다.

### macOS · Linux · WSL

Bash 터미널에서 실행하세요.

```bash
curl -fsSL 'https://joongi007.github.io/joongi-skills/install.sh' | bash -s -- install
```

### Windows PowerShell

```powershell
& ([scriptblock]::Create((Invoke-RestMethod 'https://joongi007.github.io/joongi-skills/install.ps1'))) install
```

위 간편 명령은 HTTPS로 받은 설치 스크립트를 바로 실행합니다. 스크립트가 설치 번들의
서명·출처·현재 main 커밋을 검증한 뒤 설치합니다. **최초 스크립트까지 실행 전에 검증하려면
[보안 설치](docs/installation/04-verified-install.md)를 사용하세요.** 검증을 생략하는 옵션은 없습니다.

소스를 직접 관리하려면 [클론 설치](docs/installation/00-index.md#클론에서-설치)를 선택하세요.
변경 경로를 확인하는 `--dry-run`, 에이전트를 지정하는 `--agent codex`, 설치 경로와 충돌 복구는
[설치 상세](docs/installation/00-index.md)에 있습니다.

처음부터 한국어 스킬 하나만 쓰려면 `--skills-only --skill usual-korean`을 붙이세요. [OS별 스킬 전용 설치](docs/installation/00-index.md#스킬만-설치하기)

## 설치 후 첫 사용

**스킬만** 설치했다면 새 세션에서 스킬 이름을 지정하세요. Hub 연결은 필요 없습니다.

**로컬 실행 관리**를 선택했다면 Linux·WSL에서 [프로젝트 등록과 첫 검사](docs/operations/20-workload-runs.md)부터 진행하세요. [macOS의 Colima 실행](docs/operations/21-colima.md)은 실험 단계입니다. [macOS 26 Intel 러너](https://github.com/joongi007/joongi-skills/actions/runs/53144697611/job/164570112408)에서 Compose와 단일 노드 k3s의 실행·복구·정리를 확인했습니다. Apple Silicon은 아직 검증하지 못했습니다. 저장 공간 조회와 용량 추정에는 VM이 필요 없습니다.

**MCP Hub**를 선택했다면 다음 순서로 확인하세요.

1. 에이전트에서 `joongi-hub` 연결을 다시 엽니다. MCP만 재연결할 수 없다면 새 세션을 엽니다.
2. 기본 스킬도 함께 설치했다면 “Hub에서 usual-korean 스킬을 찾아 읽어줘”라고 요청합니다.
3. “Hub 설정 화면 열어줘”라고 요청합니다. 내 스킬 폴더는 검색 설정에서, Notion·GitHub는 **추천 MCP**에서 추가합니다.
4. 추가한 서버의 **연결 확인**을 누르고 필요한 서비스에 로그인합니다. 등록·연결·로그인은 서로 다른 단계입니다.

**처음 설치한 Hub의 외부 MCP 목록은 비어 있습니다.** 개발자의 MCP 등록·인증은 배포하지 않습니다.
Notion 등의 서비스는 사용할 사람이 자신의 연결과 권한을 설정해야 합니다.
[첫 사용 안내](docs/getting-started/00-index.md) · [인증과 호출 승인](docs/operations/05-auth-project-skills.md).

이미 허용한 요청은 범위 안에서 자동으로 진행합니다. 새 승인은 [에이전트 앱이나 로컬 웹 화면](site/docs/mcp.md#승인은-어디에서-하나요)에서 받습니다. 키 입력과 로그인은 별도로 진행합니다.

[프로젝트 등록과 첫 실행](site/docs/start.md#프로젝트를-한-번에-등록하고-실행하기)은 공용 연결에서 요청할 수 있습니다. 현재 폴더와 실행 명령, 환경변수에 연결할 키, 예상 비용을 한 화면에서 확인하고 승인하세요. 기존 `.env`와 에이전트 설정은 그대로 둡니다. 키를 보관하려면 [비밀 관리](site/docs/secrets.md)를 켜세요.

자리를 비울 때는 [비밀 관리에서 실행 모드](site/docs/secrets.md#자리를-비울-때)를 확인하세요. 허용한 앱과 같은 조회만 정해진 범위에서 반복합니다. 호스트 프로그램은 실행마다 확인하고, 에이전트에 원문을 보낼 때는 매번 따로 승인합니다.
Linux·WSL에서는 [키 없는 스크립트 검사와 개발 DB](site/docs/workspace.md)를 Docker Compose 또는 [준비한 로컬 k3s](docs/operations/19-k3s.md)에서 사용할 수 있습니다.

다른 PC로 옮길 때는 [MCP 설정 옮기기](site/docs/mcp.md#mcp-설정-옮기기)에서 인증 비밀을 제외한 HTTPS 등록 정보를 내보낼 수 있습니다.

## 함께 설치되는 스킬

| 스킬 | 사용할 때 |
|---|---|
| [development-workflows](skills/development-workflows/SKILL.md) | [작업별 도구 선택](skills/development-workflows/references/toolkits.md), 개발 방식 선택, 프로젝트 위키 검색, 이전 작업 이어받기 |
| [engineering-playbook](skills/engineering-playbook/SKILL.md) | 개발 전반의 판단 기준과 Codex Security CLI 검수 절차 |
| [usual-korean](skills/usual-korean/SKILL.md) | 자연스러운 한국어와 기술 용어 선택 |
| [designing-user-flows](skills/designing-user-flows/SKILL.md) | 가입 이탈, 신청·결제 중단, 승인과 오류 복구 등 [사용자 흐름 설계와 검토](site/docs/skills.md#사용자-흐름과-화면-구성) |
| [applying-design-systems](skills/applying-design-systems/SKILL.md) | 디자인 토큰과 명세 선택, 화면 배치·조판·컨트롤·전환 효과 검토 |
| [creating-diagrams](skills/creating-diagrams/SKILL.md) | Mermaid·Excalidraw·SVG 다이어그램, 아이콘·캡처 선택 |
| [building-procedural-3d](skills/building-procedural-3d/SKILL.md) | 이미지 기반 Three.js 제작과 단계별 렌더 비교 |

스킬은 제작·검토 지침입니다. Excalidraw·snapdom·img2threejs 같은 외부 엔진 전체를 설치하는 것은 아닙니다.
자동 선택과 같은 이름의 스킬 우선순위는 에이전트마다 다릅니다. [시각 자료 제작 예시](docs/operations/13-visual-workflows.md).

더 필요한 작업은 해당 안내에서 선택하세요.

- [개발 방식과 작업 재개](site/docs/skills.md#개발-방식과-작업-재개)에서 새 프로젝트를 시작하거나 이전 세션을 이어받는 방법을 확인하세요.
- [실행 작업과 자원 관리](site/docs/workspace.md)에서 웹으로 개발 환경을 등록하거나 MCP 설정 제안을 검토하세요. 여러 프로젝트가 CPU·메모리·디스크 예산을 공유합니다. 관리 화면과 CLI, 에이전트에서 같은 작업 ID로 [대기 원인과 결과](site/docs/workspace.md#계속-대기-중이라면)를 확인할 수 있습니다.
- [보안 검수](docs/operations/15-codex-security.md): 플레이북으로 Codex Security의 사용 절차를 안내합니다. 공식 CLI·로그인·서비스 권한은 별도입니다.
- [브라우저 조작](docs/operations/16-browser-automation.md): 격리 Playwright를 선택 설치합니다. 기본 설치에는 브라우저 이미지나 MCP 등록을 포함하지 않습니다.

## 관리·업데이트·제거

Hub를 연결했다면 “내 Hub에 새 버전이 있는지 확인해 줘” 또는 “Hub와 공용 스킬을 업데이트해 줘”라고 요청할 수 있습니다. **공용 → 연결 설정 → Hub 업데이트**에서 자동 업데이트와 버전 고정을 선택합니다. [승인 방식과 Windows·WSL 연동](site/docs/install.md#에이전트에게-업데이트-맡기기)

원하는 작업의 명령 한 줄만 실행하세요. [Windows 명령 안내](docs/installation/00-index.md#windows)

| 하려는 일 | macOS·Linux·WSL | Windows PowerShell |
|---|---|---|
| 설치 상태 확인 | `~/.local/bin/joongi-skills status` | `& "$HOME/.local/bin/joongi-skills.cmd" status` |
| 업데이트 | `~/.local/bin/joongi-skills update` | `& "$HOME/.local/bin/joongi-skills.cmd" update` |
| 관리 화면 열기 | `~/.local/bin/joongi-hub open` | `& "$HOME/.local/bin/joongi-hub.cmd" open` |
| 관리 웹 종료 | `~/.local/bin/joongi-hub stop` | `& "$HOME/.local/bin/joongi-hub.cmd" stop` |
| 제거 대상 미리 보기 | `~/.local/bin/joongi-skills uninstall --dry-run` | `& "$HOME/.local/bin/joongi-skills.cmd" uninstall --dry-run` |
| 설치 파일 제거 | `~/.local/bin/joongi-skills uninstall` | `& "$HOME/.local/bin/joongi-skills.cmd" uninstall` |

**구성 선택 기능이 없는 이전 버전**에서 처음 갱신할 때는 [최신 설치기로 업데이트](docs/installation/00-index.md#업데이트)하세요. 웹에서 연결만 한 에이전트와 스킬을 따로 고른 에이전트의 설정을 유지할 수 있습니다.

원격 설치는 같은 배포 주소에서 갱신하고, 클론 설치는 저장소에서 `git pull --ff-only` 후 업데이트합니다.
업데이트할 때 새로 발견한 에이전트도 등록합니다. 제거는 관리 중인 설치 파일을 대상으로 하며
사용자 수정본·다른 설정·Hub의 서버 등록·작업·인증은 보존합니다.
임시 설정 화면은 창을 닫으면 정리되고, `open`으로 연 관리 웹은 `stop`으로 중지합니다.
[stdio·HTTP와 웹 실행](docs/operations/06-connection-modes.md).

## 지원 범위와 준비 사항

Claude Code·Codex·Cursor·Copilot CLI·Gemini CLI·OpenCode를 지원합니다.
Hub는 클라이언트와 외부 서버의 MCP 버전을 각각 협상합니다. Apps·Tasks 등은
[기능별 호환성 표](docs/architecture/02-compatibility.md)에서 확인하세요.

외부 stdio MCP에는 Linux/WSL 격리 또는 Docker 등 [실행 환경 준비](docs/operations/10-security-boundaries.md)가 필요합니다.
격리할 수 없으면 연결을 거절합니다. 서비스 토큰은 OS 보안 저장소로 보호하며,
Linux에서 토큰을 저장하려면 Secret Service와 열린 로그인 키링이 필요합니다.
[환경별 인증 준비](docs/operations/05-auth-project-skills.md).

기본은 stdio·HTTP 공통의 검색 중심 모드입니다. 일반 도구는 **상위 5개 한 줄 검색 → 정확한 상세·schema 조회 → 호출**로 사용합니다.
App·명시적 Task 지원 외부 도구는 native 목록에 남겨 원래 호스트 계약을 유지합니다.
[검색 범위와 예외](docs/operations/08-catalog-search.md).

회사·개인 스킬 출처와 개발·문서·디자인·도구 묶음은 [검색 설정](docs/operations/14-catalog-preferences.md)에서 선택합니다.
Hub 선택과 에이전트의 native 설치는 별개입니다. native 기본 디자인 지침도 제외하려면 설치 명령에
`--exclude-category design`을 추가하세요. 제외는 업데이트에도 유지하며 `--reset-skill-selection`으로 복원합니다.
사용 통계는 기본 꺼짐이며 선택한 경우에만 로컬 집계를 저장합니다.

Prompts는 연결한 MCP 서버가 제공하는 대화 템플릿입니다. 별도 기본 번들은 없습니다.
브라우저 조작은 선택 설치입니다. [격리 Playwright](docs/operations/16-browser-automation.md)와
기존 로그인을 공유하는 [개인 Windows Edge 백그라운드 연결](docs/operations/17-personal-edge.md)을 구분해 선택합니다.
개인 Edge 모드는 공식 확장과 사용자 연결 승인이 필요하며 OS 샌드박스가 아닙니다.

## 기여와 배포

[스킬 기여 안내](CONTRIBUTING.md) · [선택 기능과 공용 DB](site/docs/modules.md)

[개발 절차](docs/development/00-index.md) · [테스트 준비와 검증](docs/development/02-quality.md) ·
[스킬 작성](docs/skill-authoring.md) · [Pages 배포](docs/installation/02-github-pages.md).

현재 CI 결과는 [GitHub Actions](https://github.com/joongi007/joongi-skills/actions)에서 확인합니다.
[검증 기록](docs/development/03-verification.md)은 날짜별 실행 이력이며, 과거의 테스트 수는 최신 상태를 뜻하지 않습니다.
프로젝트는 [MIT License](LICENSE)를 따릅니다. 서드파티 라이선스와 NOTICE는 각각 유지합니다.

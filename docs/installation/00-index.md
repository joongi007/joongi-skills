# 설치·업데이트·제거

AI 에이전트용 스킬과 `joongi-hub` MCP 연결을 사용자 홈에 설치합니다.
관리자 권한은 필요하지 않습니다. 에이전트 앱과 외부 MCP 서버는 별도로 준비합니다.
처음 사용하는 분은 [설치 후 첫 사용](../getting-started/00-index.md)도 함께 읽으세요.

## 준비 사항

| 항목 | 필요한 경우 |
|---|---|
| Python 3.10 이상 | 모든 설치와 Hub 실행. Windows는 `py -3`, POSIX는 `python3` 확인 |
| GitHub CLI (`gh attestation verify`) | 다운로드 설치와 원격 업데이트의 서명 검증 |
| Bash·curl 또는 PowerShell | 해당 OS의 다운로드 명령 |
| 에이전트 설정 폴더 | 자동 등록 대상 감지. 없으면 에이전트별 복사와 등록 생략 |
| OS 보안 저장소 | 서비스 인증 저장. Linux는 Secret Service·열린 키링과 `secret-tool`·`gdbus` 필요 |
| Linux/WSL 격리 또는 Docker | 외부 stdio MCP 실행. 단순 스킬 검색·원격 HTTPS MCP와는 구분 |

[환경별 보안 준비](../operations/10-security-boundaries.md) · [인증 저장소](../operations/05-auth-project-skills.md).
기본은 순수 stdio로, 에이전트가 필요할 때 Hub를 실행합니다. 관리 웹을 미리 켤 필요는 없습니다.

## 설치 구성 선택

아래 옵션은 OS별 설치 명령의 마지막 `install` 뒤에 붙인다. 처음에 생략하면 세 가지가 모두 설치된다. 옵션을 지정하지 않은 재설치와 업데이트는 현재 구성을 유지한다.

| 처음 설치할 때 | 에이전트 스킬 사본 | Hub의 기본 스킬 검색 | 외부 MCP 연결 | 로컬 실행 관리 |
|---|---|---|---|---|
| `--skills-only` | 예 | — | — | — |
| `--hub-only` | — | — | 예 | — |
| `--runtime-only` | — | — | — | 예 |
| `--components 'skills,hub'` | 예 | 예 | 예 | — |
| `--components 'skills,runtime'` | 예 | — | — | 예 |
| `--components 'hub,runtime'` | — | — | 예 | 예 |
| `--components 'skills,hub,runtime'` 또는 `--with-hub` | 예 | 예 | 예 | 예 |

- **스킬만** 쓰면 관리 명령 `joongi-skills`로 사본을 관리한다. MCP가 필요한 조합은 모두 같은 `joongi-hub`를 등록한다. 실행 전용도 MCP·CLI·웹을 제공한다.
- **로컬 실행 관리**는 [Linux·WSL의 첫 검사](../operations/20-workload-runs.md)에서 시작한다. [macOS의 Colima 실행](../operations/21-colima.md)은 실험 단계다. 설치기는 Colima를 설치하거나 기존 VM의 설정을 바꾸지 않는다.
- `--components`와 `--hub-only`, `--runtime-only`는 기존 구성을 교체한다. 하나의 실행 파일을 공유하는 에이전트 전체가 영향을 받는다. `--dry-run`으로 제거 대상을 먼저 확인한다. 실행 관리를 빼려면 대기 중인 작업과 상시 서비스를 포함해 작업을 중지하고 회수를 마친다. 등록 정보와 인증정보, 보관 데이터는 남는다. 변경 후 실행 중인 HTTP 서버와 에이전트의 MCP 연결을 다시 연다.
- `--skills-only`는 기존 Hub가 있으면 에이전트 사본만 다룬다. 관리 중인 MCP 등록까지 제거하려면 `--components skills`를 쓴다. 수정된 설정이나 사용자 파일은 그대로 두고 충돌을 확인한다.
- `joongi-skills status`에서 `components`(활성 구성), `native_copies`(에이전트별 사본), `bundled_source`(Hub에 포함된 검색 원본)를 나눠 본다. 실제 검색 범위는 출처·카테고리·프로젝트 선택에 따라 달라진다. [검색 설정](../operations/14-catalog-preferences.md)을 확인한다.

## 클론 없이 설치

macOS·Linux·WSL의 Bash에서 실행합니다.

```bash
curl -fsSL 'https://joongi007.github.io/joongi-skills/install.sh' | bash -s -- install
```

Windows는 아래 [Windows](#windows)의 PowerShell 명령을 사용합니다.
이 간편 방식은 HTTPS로 받은 설치 스크립트를 바로 실행합니다. 스크립트 내부의 설치 번들
서명·출처 검증은 필수입니다. 최초 스크립트도 실행 전에 검증하려면 [보안 설치](04-verified-install.md)를 선택하세요.

설치 계획만 확인하거나 특정 에이전트를 선택할 수 있습니다. 다음 예시는 Bash입니다.

```bash
curl -fsSL 'https://joongi007.github.io/joongi-skills/install.sh' | bash -s -- install --dry-run
```

Codex에만 설치하려면 다음 명령을 실행하세요.

```bash
curl -fsSL 'https://joongi007.github.io/joongi-skills/install.sh' | bash -s -- install --agent codex
```

`--dry-run`은 변경 계획만 출력하며 설치하지 않습니다. 계획을 확인했다면 `--dry-run` 없이 다시 실행하세요.
설치 후 에이전트에서 `joongi-hub` 연결을 다시 열고 “Hub에서 usual-korean 스킬을 찾아 읽어줘”라고 요청합니다.
외부 MCP 목록이 비어 있는 것은 정상입니다. 사용할 서비스는 [직접 등록·로그인](../getting-started/00-index.md#4-외부-mcp-등록연결로그인하기)합니다.

## 클론에서 설치

```bash
git clone https://github.com/joongi007/joongi-skills.git
cd joongi-skills
bash install.sh install --dry-run
```

설치 경로를 확인한 뒤 아래 명령으로 적용하고 결과를 확인하세요.

```bash
bash install.sh install
~/.local/bin/joongi-skills status
```

설치 후 에이전트의 MCP 연결을 다시 연다. 에이전트가 stdio 프로세스를 실행하므로 웹을 켤 필요가 없다.
선택적으로 `~/.local/bin/joongi-hub open`을 실행하면 관리 화면을 연다.
`~/.local/bin`이 PATH에 있으면 명령에서 해당 경로를 생략할 수 있다. Hub의 상태·서버 등록 정보는
`~/.local/share/joongi-hub`에 별도로 보관한다.

설치기는 지원하는 6개 에이전트의 설정 폴더를 찾고, 선택한 구성에 따라 스킬을 복사하거나 MCP를 등록합니다.
감지한 에이전트가 없으면 설치 구성은 유지하고 에이전트별 복사와 등록을 건너뜁니다.
나중에 에이전트를 한 번 실행한 뒤 설치를 다시 실행하거나 `--agent`로 직접 지정하세요.

| 설치 대상 | 명령 |
|---|---|
| Claude와 Codex만 | `bash install.sh install --agent claude --agent codex` |
| 6종 전체, 없는 에이전트의 경로도 생성 | `bash install.sh install --all` |
| 설치 상태 확인 | `bash install.sh status` |

기본 묶음의 native 설치를 제외할 수 있다. `--exclude-category`는 반복 가능하며 제외를 설치 manifest에 저장한다.
이후 업데이트·새 에이전트 설치에도 적용하고, `--reset-skill-selection`은 저장한 이름·제외 목록과 에이전트별 선택을 모두 초기화한 뒤 새 선택을 적용한다.
여러 분류에 속한 스킬은 하나의 제외에만 해당해도 설치하지 않는다. 예를 들어 문서 제외는 engineering-playbook도 제외한다.

| 선택을 바꾸려면 | 명령 |
|---|---|
| 처음부터 디자인 제외 | `bash install.sh install --exclude-category design` |
| 문서와 도구도 제외 | `bash install.sh update --exclude-category documentation --exclude-category tools` |
| 모든 선택을 초기화하고 전체 설치 | `bash install.sh update --reset-skill-selection` |

위 옵션은 Windows PowerShell 명령에도 전달한다. 기존 관리된 제외 사본은 수정되지 않았을 때만 제거하고
회사·다른 도구 소유 사본과 수정본은 보호한다. Hub 원본과 카탈로그 선호는 바꾸지 않는다.
[카탈로그 선택과 native 설치 차이](../operations/14-catalog-preferences.md#회사-기본값과-native-설치-구분).

지원 에이전트와 정확한 설치 경로는 [01-agent-paths.md](01-agent-paths.md)를 본다.
에이전트의 현재 세션에서는 새 스킬·MCP가 즉시 보이지 않을 수 있으므로 새 세션을 연다.

## 스킬만 설치하기

클론 루트에서 아래 명령을 실행한다. 설치 관리 명령과 선택한 스킬 사본을 설치하며, Hub 실행 파일과 에이전트의 MCP 설정은 그대로 둔다. 간편 설치는 명령 끝에, 보안 설치는 블록 안에서 설치 스크립트를 실행하는 줄의 `install` 뒤에 같은 옵션을 붙인다. Bash에서는 마지막 `)` 앞에, PowerShell에서는 종료 코드 검사 전의 `-File` 줄에 넣는다.

```bash
bash install.sh install --skills-only --agent codex --skill usual-korean
~/.local/bin/joongi-skills status
```

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 install --skills-only --agent codex --skill usual-korean
& "$HOME/.local/bin/joongi-skills.cmd" status
```

- 최초 설치에서 `--skill`을 생략하면 전체를 선택한다. 처음으로 `--skill`을 쓰면 지정한 이름만 기본 업데이트 대상이 된다. 이후 공통 설치에서 `--skill`을 반복하면 이름이 누적되며 새 에이전트에도 적용된다. 기존 Hub에서 `install --skills-only --agent codex --skill usual-korean`으로 추가한 사본은 Codex에만 반영한다. 다른 에이전트의 업데이트 대상과 Hub 검색 원본은 유지한다. 웹 설치 관리나 CLI로 처음 스킬만 따로 설치한 에이전트는 `native_only_agents`에 표시한다. 새 에이전트에 이름을 골라 설치했다면 다음 버전의 새 스킬도 자동으로 추가하지 않는다.
- 공통 설정에서 `--reset-skill-selection`으로 이름·제외 목록과 에이전트별 선택을 비운다. 기존 Hub에서 `--skills-only --agent codex`와 함께 쓰면 Codex만 초기화한다. `--skill`을 따로 지정하지 않으면 Codex는 공통 제외 목록에 있던 스킬도 다시 설치하고 이후 업데이트에서 유지한다. 같은 명령에 `--skill`을 붙여 새 목록을 정하거나 생략해 전체를 선택한다. 선택을 초기화하면서 이름을 줄이면 기존에 관리하던 미선택 사본이 제거될 수 있다. 카테고리 제외에 따른 제거 대상은 `--dry-run`으로 확인한다.
- Hub가 이미 설치된 환경에서 스킬만 갱신하거나 제거하려면 `update --skills-only`, `uninstall --skills-only`를 사용한다. 기존 Hub 실행 파일·MCP 등록은 계속 사용하며 설치 계약상 수정된 사본과 타 도구 소유 파일은 보호한다.
- 스킬만 설치한 뒤 MCP Hub를 추가하려면 `install --components 'skills,hub'`를 사용한다. `install --with-hub`는 실행 관리까지 포함한 세 가지 구성을 모두 켠다.

## 업데이트

클론에서 최신 소스를 받은 뒤 업데이트한다. `install`은 명시적으로 설치할 때, `update`는 기존 선택과 설치 출처를 유지하면서 갱신할 때 사용한다. Hub를 남기고 `uninstall --skills-only`를 실행한 경우 일반 업데이트에서 네이티브 스킬을 다시 설치하지 않는다. 이전에 선택한 사본을 복원하려면 `update --skills-only`를 사용한다. 기존 Hub에서 `--agent codex`까지 지정하면 Codex의 선택만 복원한다. MCP 연결만 등록한 에이전트에는 스킬을 따로 선택할 수 있다. 개인·팀 폴더에서 설치한 사본은 삭제해도 출처 구분을 유지한다. 기본 배포본으로 대체하지 않으므로 원래 폴더를 연결한 뒤 설치 관리에서 다시 선택한다.

클론 루트에서 새 버전을 받고 변경 계획을 확인한다.

```bash
git pull --ff-only
bash install.sh update --dry-run
```

계획을 확인한 뒤 `bash install.sh update`를 실행한다.

**이전 버전에서 처음 갱신할 때** 기존 `status` 결과에 `components`가 없다면 최신 설치 스크립트로 이전한다. 예전 관리 명령이나 Hub의 승인 버튼은 구버전 설치 코드를 실행하므로 개별 선택이나 개인 스킬 사본을 덮어쓸 수 있다. 이번 버전부터 MCP 없이 사용하는 에이전트의 사본도 갱신하므로 자동 업데이트는 권한 변경을 감지하면 검토를 기다린다.

1. 다운로드 설치는 배포가 끝난 뒤 [설치 명령](#클론-없이-설치)의 마지막 `install`을 `update --dry-run`으로 바꾼다. 클론은 최신 커밋을 받은 뒤 위의 명령을 쓴다. WSL에 연결된 Windows 설치가 있으면 WSL에서 먼저 실행한다.
2. 이전 관리 기록의 에이전트별 파일 목록과 연결을 대조한다. MCP만 등록한 에이전트에 기본 스킬을 복사하지 않는다. 사본만 관리하던 에이전트에 MCP를 등록하지 않는다. 직접 실행한 Hub에서 사본만 설치한 경우에도 같은 원칙을 적용한다.
3. 변경 대상을 확인하고 `--dry-run`을 빼고 실행한다. 이전 기록만으로 출처를 확인할 수 없는 사본은 보존한다. Hub에서 같은 파일이 있는 원본 폴더를 선택하고 해당 스킬을 다시 설치해 출처를 확인한다. 파일이 다르면 차이를 먼저 검토한다. 이미 덮어쓴 파일이나 사라진 선택은 복원할 수 없다.

구버전 Hub가 설치되어 있다면 첫 갱신은 `--skills-only` 없이 실행한다. 이 옵션은 기존 Hub와 관리 명령을 유지하므로 첫 이관에는 사용할 수 없다. 처음부터 스킬만 설치한 환경은 일반 `update`를 실행해도 스킬 전용으로 유지된다.

이전 버전이 개인 스킬 폴더나 수정한 포크를 `runtime/skills`에 복사한 경우도 있다. 최초 이관에서는 검증된 배포 이력이 있거나 구성 선택 도입 직전 공개본(`ca40930`)의 스킬 파일 목록과 내용이 일치하는지 확인한다. 출처를 확인할 수 없는 사본은 자동으로 바꾸지 않는다. 저장된 클론이 구성 선택을 지원하지 않으면 최신 클론에서 실행한 `bash install.sh update`가 이번 클론을 사용한다. `--source`로 구버전 클론을 직접 지정하면 적용 전에 중단한다.

일반 `update`는 기존 관리 대상의 에이전트 등록과 직접 수정하거나 삭제한 등록을 그대로 둔다. 새로 발견한 에이전트는 저장한 기본 연결 방식으로 등록한다. 스킬 전용으로 확인한 에이전트는 새 MCP 등록 대상에서 제외한다. 에이전트를 지정하지 않은 `update`와 `update --skills-only`에서 직접 수정한 사본과 충돌하면 그 에이전트를 건너뛰고 나머지를 반영한 뒤 종료 코드 2를 반환한다. 연결을 바꾸려면 [연결 설정](../operations/06-connection-modes.md#설치와-함께-고르기)을 확인한다.

설치기에서 갱신할 파일을 읽는 경로와 에이전트가 Hub를 실행하는 경로는 별개다. 클론에서 직접 실행한 Hub로 등록한 경우 기존 명령이 이전 클론을 가리킬 수 있다. 새 Hub의 **연결 설정**에서 같은 공용 또는 프로젝트 범위를 선택하고 등록 계획을 검토한 뒤 경로를 변경한다. 프로젝트 등록은 유지한다.

| 이후 업데이트 출처 | 설치된 관리 명령 |
|---|---|
| 기존 출처 | `~/.local/bin/joongi-skills update` |
| 지정한 클론으로 변경 | `~/.local/bin/joongi-skills update --source /path/to/joongi-skills` |
| 공식 배포본으로 변경 | `~/.local/bin/joongi-skills update --download-base https://joongi007.github.io/joongi-skills` |

기존 에이전트에는 각자 선택한 사본만 갱신한다. 새 에이전트에는 저장된 기본 선택을 적용한다. 관리하는 스킬 디렉터리를 교체하면 소스에서 삭제한 참조 파일도 설치본에서 사라진다.
Pages 설치는 다운로드 주소를 기억하므로 이후 `joongi-skills update`만 실행하면 된다.
클론 설치는 원래 클론의 현재 파일을 사용한다. Git pull은 사용자가 실행하며,
원래 클론이 사라지면 설치된 스냅샷으로 기존 선택을 유지하며 새 에이전트를 탐지한다. 구성 확장, 일부 스킬만 담긴 스냅샷에서 전체 선택 복원, 스냅샷 밖에서 따로 추가한 에이전트별 사본 갱신에는 전체 소스가 필요하다. 이때 `joongi-skills update --source /path/to/joongi-skills`로 새 클론을 지정한다.
`--source`를 명시하면 기억한 원격 다운로드 주소를 해제하고 로컬 소스로 전환한다.

## 제거

먼저 제거 대상을 확인한다. Hub를 계속 사용하려면 두 단계 모두 `--skills-only`를 붙인다.

```bash
~/.local/bin/joongi-skills uninstall --dry-run
```

확인한 항목을 제거할 때만 다음을 실행한다. 클론에서는 `bash install.sh uninstall`을 사용할 수도 있다.

```bash
~/.local/bin/joongi-skills uninstall
```

이 도구가 설치한 변경되지 않은 스킬·실행 파일·런타임과 관리 중인 MCP 등록만 제거한다.
다른 스킬·MCP·설정은 남긴다. 사용자가 설치 후 수정한 파일이나 MCP 등록은 보존하고
경로를 알려준다. Hub 서버 등록·작업·인증 정보도 자동 삭제하지 않는다.

설치 상태 기록인 `~/.local/share/joongi-skills/installation.json`은 남겨서 보존된 파일을
추적한다. 모든 잔여 파일을 확인한 후 이 작은 기록을 수동 삭제할 수 있다.

## 충돌과 복구

- 최초 설치나 대상 에이전트를 지정한 설치·갱신에서는 다른 도구 소유의 파일이나 수정된 관리 파일과 충돌하면 적용을 중단한다.
- 에이전트를 지정하지 않은 Hub 전체 업데이트는 충돌한 에이전트를 건너뛰고 나머지를 갱신할 수 있다. 로컬 수정과 충돌하면 CLI는 `local_conflict`를 표시하고 종료 코드 2를 반환한다. `status`의 `skipped_agents`에서 대상을 확인하고 수정한 내용을 따로 보존한 뒤 다시 갱신한다. 설치 계획이 만들어진 뒤 대상이 바뀌면 전체 적용을 중단한다.
- 심볼릭 링크 대상에는 쓰지 않는다. 기존 `build.sh --link` 설치를 사용했다면 링크를
  다른 곳에 보관하거나 제거한 후 새 설치기를 사용한다.
- 쓰기나 실행 점검에 실패하면 이번 변경을 되돌린다. 설치 중 설정 파일을 다른 곳에서 저장했다면 새 편집본을 덮어쓰지 않고 복구가 필요한 경로를 알린다. 강제 종료나 전원 장애까지 복구할 수는 없다.
- **자동 복구를 완료하지 못했습니다**가 표시되면 재설치 전에 현재 파일과 같은 폴더의 `.joongi-backup-*/original`을 확인한다. CLI 오류에 나온 위치에 원본이 있으면 두 파일을 따로 보관한 뒤 차이를 대조해 복원한다. 설정에는 인증 정보가 있을 수 있으므로 백업 원문을 채팅이나 이슈에 올리지 않는다. Hub에서 업데이트 중이었다면 `recovery_required` 상태로 바뀌고 이후 업데이트 방식은 **수동 확인**이 된다.
- 동시 설치를 막는 `install.lock`이 남았다면 다른 설치 프로세스가 없는지 확인한 후
  해당 파일만 제거한다. 실행 중인 설치기의 잠금은 지우지 않는다.

## Windows

PowerShell에서 간편 설치합니다. 전역 실행 정책은 바꾸지 않습니다.

```powershell
& ([scriptblock]::Create((Invoke-RestMethod 'https://joongi007.github.io/joongi-skills/install.ps1'))) install
```

계획만 확인하려면 같은 명령 끝에 `--dry-run`을 추가하고, 설치할 때는 제거합니다.
실행 전 최초 스크립트 서명까지 확인하려면 [보안 설치](04-verified-install.md#windows-powershell)를 사용합니다.

클론에서 설치하는 경우에는 저장소 루트에서 다음을 실행합니다.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 install
```

계획만 보려면 위 명령 끝에 `--dry-run`을 붙인다. 설치한 후 필요한 작업만 선택한다.

| 작업 | PowerShell |
|---|---|
| 상태 확인 | `& "$HOME/.local/bin/joongi-skills.cmd" status` |
| 업데이트 | `& "$HOME/.local/bin/joongi-skills.cmd" update` |
| 제거 대상 확인 | `& "$HOME/.local/bin/joongi-skills.cmd" uninstall --dry-run` |
| 설치 파일 제거 | `& "$HOME/.local/bin/joongi-skills.cmd" uninstall` |

자식 PowerShell의 실행 정책만 지정하며 사용자 전역 정책은 바꾸지 않는다.
세부 옵션은 Python 진입점을 직접 호출하면 셸별 인수 해석 차이가 없다.

```powershell
py -3 -B scripts/install_manager.py install --agent codex --dry-run
```

PowerShell은 `py -3`, `python3`, `python` 순으로 Python 3.10 이상을 찾는다.
PATH의 `python.exe`가 오래된 버전이어도 지원 버전이 `py`에 등록돼 있으면 사용할 수 있다.
특정 실행 파일은 `JOONGI_PYTHON`으로 지정한다.

Windows PowerShell 설치와 실제 공개 URL의 설치·업데이트·제거는 CI와 로컬 Windows에서 검증했다.
사용한 환경·명령·제한은 [검증 기록](../development/03-verification.md)을 본다.

## WSL에서 사용하기

WSL 안에서 실행하는 에이전트는 WSL 터미널에서 설치합니다. Windows 앱은 Windows PowerShell에서 설치합니다.
두 환경은 홈과 MCP 등록·인증 상태가 기본적으로 다르므로, 같은 PC라고 자동 공유하지는 않습니다.

Windows 에이전트도 이미 설치된 WSL Hub 하나를 사용하려면 Windows 설치 명령에
`--wsl-distribution 배포판이름`을 명시합니다. 설치된 배포판 이름은 `wsl.exe --list --quiet`로 확인합니다.
구성을 바꿀 때는 WSL에서 먼저 변경한 뒤 Windows에서 같은 구성을 선택합니다. `delegated_to_wsl`이 `true`이면 `bundled_source`는 WSL의 `joongi-skills status`에서 확인하세요.
수동으로 등록하려면 WSL 관리 화면의 **연결 설정 → 수동 연결 설정**에서 에이전트를 고르세요. **Windows 에이전트에서 WSL 사용**을 펼쳐 배포판 이름을 확인하고 **Windows용 WSL 연결 생성 → Windows용 설정 복사**를 누릅니다. Windows 에이전트에 붙여 넣고 실행 명령이 `wsl.exe`인지 확인하세요.
[상태 경로와 공유](../operations/07-state-consistency.md) · [연결 설정](../operations/06-connection-modes.md).

## 설치가 안 될 때

| 증상 | 다음 행동 |
|---|---|
| Python 또는 gh를 찾을 수 없음 | 필요한 도구를 설치하고 터미널을 다시 엽니다. Python은 `JOONGI_PYTHON`으로 지정 가능 |
| 서명·main 커밋 불일치 | 설치하지 않습니다. GitHub Actions의 최신 배포가 완료됐는지 확인하고 다시 받습니다 |
| 같은 이름의 스킬·MCP 충돌 | 표시된 경로의 소유권을 확인합니다. 수정 내용을 보관하고 출처를 정리한 뒤 다시 실행합니다 |
| 에이전트가 감지되지 않음 | 에이전트를 한 번 실행해 설정 폴더를 만들거나 `--agent codex`처럼 명시합니다 |
| 설치 후 명령을 찾을 수 없음 | 이 문서의 전체 경로 명령을 쓰거나 `~/.local/bin`을 PATH에 추가합니다 |
| 설치 후 Hub가 보이지 않음 | 에이전트의 MCP 연결을 다시 엽니다. 새 스킬 목록은 새 세션이 필요할 수 있습니다 |
| 원격 설치를 오프라인에서 실행 | 다운로드·검증은 네트워크가 필요합니다. 신뢰한 로컬 클론의 설치는 원격 설치와 구분합니다 |

## 테스트용 경로

Bash에서 임시 홈을 만들고 Claude용 설치를 확인한다.

```bash
test_home=$(mktemp -d) && python3 -B scripts/install_manager.py install --home "$test_home" --agent claude
```

같은 터미널에서 확인을 마친 뒤 아래 명령으로 테스트 설치를 제거한다.

```bash
python3 -B scripts/install_manager.py uninstall --home "${test_home:?임시 홈을 먼저 만드세요}"
```

`--home`을 지정하면 탐지·설치·상태 기록 모두 해당 경로 아래에만 생성한다.
테스트는 임시 홈에서만 수행한다.

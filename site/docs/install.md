# 설치·업데이트·제거

[설치 페이지](../index.html#install)에서 **설치할 구성**을 고르고 운영체제에 맞는 명령을 복사하세요. 기본 설치는 처음에 세 가지를 모두 설치합니다. 재설치와 업데이트에서는 이전 선택을 유지합니다.

[운영체제별 설치 명령 복사](../index.html#install) · [클론에서 설치](#클론에서-설치) · [업데이트와 제거](#관리-명령)

## 설치 전에 확인할 것

- Python 3.10 이상이 필요합니다. 다운로드 설치와 원격 업데이트에는 `gh attestation verify`를 지원하는 GitHub CLI도 필요합니다.
- 설치기는 현재 사용자 계정에서 에이전트를 찾습니다. 에이전트를 나중에 추가했다면 같은 명령을 다시 실행하세요.
- 테스트와 개발 서버를 관리하려면 Linux·WSL에 Docker Compose나 k3s와 실행 이미지를 준비하세요. [Mac의 Colima 실행](workspace.md#mac에서-colima로-시험하기)은 실험 단계입니다. Hub를 설치해도 가상 머신이나 컨테이너가 자동으로 시작되지는 않습니다.

## 설치 구성 바꾸기

아래 옵션은 간편 설치 명령의 마지막 `install` 뒤에 붙입니다. 보안 설치를 쓴다면 [설치 페이지](../index.html#install)에서 구성을 먼저 고르세요. 복사할 명령에 옵션이 포함됩니다.

| 원하는 결과 | 옵션 | 설치 후 첫 확인 |
|---|---|---|
| 에이전트에서 스킬만 사용 | `--skills-only` | 새 세션에서 [스킬 요청](skills.md#요청-예시) |
| 내 스킬 폴더나 외부 MCP만 연결 | `--hub-only` | 기본 스킬과 외부 서버 없이 시작합니다. 내장 도구에서 [외부 MCP를 등록](mcp.md)하세요. |
| 개발 서버와 테스트만 관리 | `--runtime-only` | [실행 작업](workspace.md)에서 공용 예산 확인 |
| 기본 스킬 없이 두 기능 사용 | `--components 'hub,runtime'` | 에이전트의 MCP 목록에 `joongi-hub` 한 개 등록 |

`--components`에는 `skills`, `hub`, `runtime` 중 원하는 이름을 쉼표로 연결해 적으세요. 전체 구성으로 돌아가려면 `--components 'skills,hub,runtime'`을 사용합니다. `skills,runtime` 조합에서 에이전트는 스킬을 직접 읽고, MCP로는 실행 작업을 관리합니다.

**기존 설치를 변경할 때** `--components`, `--hub-only`, `--runtime-only`는 같은 실행 파일을 쓰는 모든 에이전트의 구성을 교체합니다.

먼저 **설치 없이 변경 사항만 확인**을 체크하고 명령을 실행하세요. 선택란이 보이지 않으면 간편 설치 명령 끝에 `--dry-run`을 직접 붙이세요. 예를 들어 `install --hub-only --dry-run`으로 끝나면 제거 대상과 에이전트별 변경 사항만 표시합니다. 실제 설치할 때는 체크를 풀고 명령을 다시 복사하거나 `--dry-run`을 빼세요. [보안 설치에서 옵션을 넣는 위치](#보안-설치)도 확인할 수 있습니다.

- **스킬만 추가**하려면 `--skills-only`를 쓰세요. 기존 MCP 등록과 Hub 검색 범위는 유지됩니다. **MCP 등록도 제거**하려면 `--components skills`를 사용하세요.
- 실행 관리를 빼려면 대기 중인 작업과 상시 서비스를 포함해 모든 작업을 중지하고 회수가 끝날 때까지 기다리세요. 프로젝트 데이터와 인증정보는 그대로 남습니다.
- Windows 에이전트가 WSL의 Hub에 연결돼 있다면 WSL에서 먼저 변경하고 Windows에도 같은 구성을 지정하세요.
- 변경 후 `joongi-skills status`의 `components`(활성 기능), `native_copies`(에이전트 사본), `bundled_source`(Hub의 기본 검색 출처)를 확인하세요. Windows가 WSL에 위임한다면 검색 출처는 WSL에서 확인합니다. 이미 실행 중인 Hub와 에이전트의 MCP 연결을 다시 여세요.

## macOS·Linux·WSL

Bash에서 실행합니다.

```bash
curl -fsSL 'https://joongi007.github.io/joongi-skills/install.sh' | bash -s -- install
```

설치 계획만 보려면 끝에 `--dry-run`을 추가합니다. Codex에만 설치하려면 `--agent codex`를 추가합니다.

## Windows

Windows용 에이전트에는 PowerShell로 설치하세요. 스킬과 MCP Hub는 WSL 없이도 쓸 수 있습니다. WSL 안에서 에이전트를 쓴다면 해당 터미널에서 Bash 명령을 실행하세요.

```powershell
& ([scriptblock]::Create((Invoke-RestMethod 'https://joongi007.github.io/joongi-skills/install.ps1'))) install
```

**Windows 에이전트에서 개발 서버와 테스트를 관리하려면** 다음 순서를 따르세요.

1. PowerShell에서 `wsl.exe -l -q`로 설치한 배포판 이름을 확인하세요. WSL 터미널에서 Docker Compose와 단일 노드 k3s 중 하나를 준비하세요.
2. WSL에서 Bash 명령으로 로컬 실행 관리를 포함해 설치하세요. 실행만 필요하면 `--runtime-only`를 붙입니다.
3. Windows에서도 같은 구성을 고르세요. PowerShell 간편 설치는 명령 끝에, [보안 설치](#보안-설치)는 블록 안에서 `install.ps1`을 실행하는 줄에 `--wsl-distribution 'Ubuntu'`를 추가하세요. `Ubuntu`는 1단계에서 확인한 이름으로 바꾸세요.
4. PowerShell에서 `& "$HOME/.local/bin/joongi-skills.cmd" status`를 실행해 `delegated_to_wsl`이 `true`인지 확인하세요. 작업 관리자와 실행 이미지는 WSL에서 관리합니다.

`LocalApplicationData is unavailable`이 뜨면 Windows 사용자 프로필에서 `AppData\Local` 폴더에 접근할 수 있는지 확인한 뒤 다시 실행하세요.

## 보안 설치

간편 설치는 스크립트가 실행된 다음 설치 번들의 서명을 확인합니다. 스크립트도 실행 전에 검증하려면 [설치 페이지](../index.html#install)에서 **보안 설치**를 펼치세요. JavaScript를 끈 브라우저에서는 두 운영체제의 명령이 모두 표시됩니다.

**실행 관리만 설치하기 전에 변경 목록을 보려면** `--runtime-only --dry-run`을 씁니다. 아래는 복사한 블록에서 설치 스크립트를 실행하는 줄의 끝부분입니다. 옵션을 추가한 뒤 서명 검증을 포함한 전체 블록을 실행하세요.

- Bash에서는 닫는 괄호 **앞**에 넣습니다. 예를 들어 `bash "$install_dir/install.sh" install --runtime-only --dry-run)`으로 끝납니다.
- PowerShell에서는 `-File "$installDir\install.ps1" install --runtime-only --wsl-distribution 'Ubuntu' --dry-run`처럼 같은 줄에 이어 씁니다. 다음 줄의 종료 코드 검사와 `finally` 블록은 그대로 둡니다.

명령은 공식 저장소와 현재 `main` 커밋, 서명한 워크플로를 확인합니다. 검증에 실패하면 설치하지 않습니다. 배포 직후라면 새 버전의 배포가 끝난 뒤 다시 시도하세요.

## 스킬만 설치하기

**파일만 복사하려면** [usual-korean 폴더](https://github.com/joongi007/joongi-skills/tree/main/skills/usual-korean)를 `SKILL.md`와 `references/`까지 통째로 복사하세요. Codex에서는 `~/.agents/skills/usual-korean/`, Claude Code에서는 `~/.claude/skills/usual-korean/`에 둡니다. 같은 이름의 폴더가 있다면 덮어쓰기 전에 내용을 확인하세요. 새 세션을 열고 [첫 요청](start.md#설치하고-첫-연결-확인하기)을 보내면 됩니다. 이 방법은 Python이나 GitHub CLI가 필요 없고, 업데이트와 제거도 직접 합니다.

**설치기로 관리하려면** `--skills-only`를 붙입니다. 아래 예시는 `usual-korean` 하나를 Codex에 설치합니다.

```bash
curl -fsSL 'https://joongi007.github.io/joongi-skills/install.sh' | bash -s -- install --skills-only --agent codex --skill usual-korean
```

```powershell
& ([scriptblock]::Create((Invoke-RestMethod 'https://joongi007.github.io/joongi-skills/install.ps1'))) install --skills-only --agent codex --skill usual-korean
```

처음 설치할 때 `--skill`을 생략하면 기본 스킬 전체가 대상입니다. 여러 개를 고르려면 `--skill`을 반복하세요. 그다음부터는 이전 선택을 기억합니다.

- 이름을 골라 설치했다면 `--skill engineering-playbook`으로 기존 목록에 하나를 더할 수 있습니다. 전체를 설치한 뒤 처음으로 `--skill`을 쓰면 그때 지정한 이름만 기본 업데이트 대상이 됩니다. 나머지 사본은 남습니다.
- 디자인 묶음을 제외하려면 `--exclude-category design`을 붙이세요. 이 경우 설치기가 관리하는 미수정 사본은 제거 대상입니다.
- 기존 Hub에서 `install --skills-only --agent codex --reset-skill-selection`을 실행하면 Codex의 선택만 초기화합니다. 새 이름이나 제외 항목을 지정하지 않으면 Codex에는 다음 업데이트에도 모든 기본 스킬을 설치합니다.
- 공통 설정에서 `update --reset-skill-selection`을 실행하면 이름 선택, 제외 목록, 에이전트별 선택을 지웁니다. 다른 옵션을 주지 않으면 다시 전체를 선택합니다. `--reset-skill-selection --skill usual-korean`은 `usual-korean`만 선택합니다. 나머지 스킬 중 설치기가 관리하는 사본은 수정하거나 버전을 고정하지 않았다면 제거될 수 있습니다. 먼저 `--dry-run`으로 파일 변경 계획을 확인하세요.
- 스킬에 MCP Hub만 추가하려면 `joongi-skills install --components 'skills,hub'`를 실행하세요. 원래 설치한 전체 저장소나 서명된 배포본을 가져올 수 있어야 합니다. 실행 관리까지 모두 켜려면 `joongi-skills install --with-hub`를 쓰세요.

기존 Hub에서 새 에이전트에 스킬 하나만 추가하려면 공용 설치 관리에서 대상과 이름을 고르거나 `joongi-skills install --skills-only --agent codex --skill usual-korean`을 실행하세요. 다음 업데이트에서 이 에이전트에 다른 스킬이나 MCP 연결을 자동으로 추가하지 않습니다. 나중에 MCP도 연결하려면 `joongi-skills install --agent codex`를 실행하세요.

스킬만 설치한 환경에서도 아래의 `joongi-skills status`, `update`, `uninstall` 명령을 그대로 씁니다. 이미 Hub가 있다면 `uninstall --skills-only`로 에이전트의 스킬 사본만 제거할 수 있습니다. 일반 업데이트로는 복원되지 않습니다. 이전에 고른 스킬을 다시 설치하려면 `update --skills-only`를 쓰세요. `--agent codex`를 붙이면 Codex에만 복원합니다. 개인·팀 폴더의 스킬은 원래 폴더를 연결한 뒤 [설치 관리](skills.md)에서 다시 고르세요. 같은 이름의 기본 스킬로 자동 교체하지 않습니다.

## 클론에서 설치

```bash
git clone https://github.com/joongi007/joongi-skills.git
cd joongi-skills
bash install.sh install
```

Windows에서는 클론한 저장소의 PowerShell에서 다음 명령을 실행합니다. 실행 정책은 이 명령이 시작한 PowerShell에만 적용됩니다.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 install
```

## 에이전트에게 업데이트 맡기기

**처음 업데이트한다면** [설치 상태](#관리-명령)를 확인하세요. `components` 항목이 없다면 최신 설치 스크립트로 먼저 갱신하세요. 예전 Hub에서 바로 승인하면 개인 스킬을 덮어쓸 수 있습니다.

이후에는 Hub에 연결한 에이전트에게 이렇게 말해 보세요.

> 내 Hub에 새 버전이 있는지만 확인해 줘. 설치는 하지 마.

> Hub와 함께 설치한 공용 스킬을 업데이트해 줘. 끝나면 어떤 에이전트에 적용했는지도 알려 줘.

기본 설정에서는 두 번째 요청을 받으면 승인을 기다립니다. stdio에서는 **공용 → 연결 설정 → Hub 업데이트** 화면이 열립니다. HTTP를 쓰거나 창이 열리지 않으면 직접 이 메뉴로 이동하세요. 에이전트별 상태를 보고 **확인하고 업데이트**를 누르세요. 승인 대기 중에는 아직 설치되지 않았습니다.

[![Hub 업데이트 화면에서 설치한 버전과 공개 버전, 에이전트별 상태를 검토하는 예시](../screens/updates.png)](../screens/updates.png)

### 매번 승인해야 하나요?

| 업데이트 방식 | 동작 |
|---|---|
| 알림만 받기 (기본) | 새 stdio 연결에서 하루 한 번 공개 버전을 확인합니다. 설치하려면 직접 승인하세요. |
| 수동 확인 | 요청하거나 **새 버전 확인**을 눌렀을 때만 확인합니다. |
| 자동 업데이트 | 새 stdio 연결에서 하루 한 번 확인하고, 서명을 검증한 공식 배포본을 적용합니다. 명시적인 업데이트 요청으로도 실행할 수 있습니다. |
| 현재 버전 고정 | Hub를 통한 확인과 설치를 중단합니다. 고정을 풀려면 화면에서 다른 방식을 선택하세요. |

자동 모드에서도 새 에이전트 등록과 배포본의 권한 선언 변경은 직접 승인해야 합니다. 스킬만 쓰도록 등록해 둔 에이전트는 선택한 사본만 갱신하고 MCP 연결은 추가하지 않습니다. 설정을 바꿀 권한은 관리 화면에만 있습니다. 상시 실행하는 업데이트 서버는 없습니다. HTTP만 쓰는 경우에는 에이전트에게 확인을 요청하세요.

### 업데이트가 끝나면

- **적용 범위**는 Hub와 관리 중인 공용 스킬입니다. 프로젝트에 직접 작성한 스킬은 그대로 둡니다. 에이전트 한 곳에 수정했거나 고정한 스킬이 있어 충돌하면 그 에이전트를 건너뛰고 나머지를 진행합니다.
- **Windows와 WSL**을 함께 쓰면 WSL에서 시작하세요. 같은 배포판과 Hub 실행 경로를 사용하는 Windows 설치 기록이 있을 때만 Windows 사용자 계정의 설치본도 갱신합니다. 외부로 연결된 폴더에는 WSL이 직접 쓰지 않습니다. Windows 쪽에 지원하는 Python이 없거나 연결이 다르면 해당 환경에서 별도로 업데이트하세요.
- **Windows 쪽만 빠졌다면** WSL에서 `joongi-skills update`를 실행하세요. 에이전트가 배포판 이름을 전달하지 않아도 Hub는 `wslpath`로 현재 배포판을 확인합니다. 같은 공식 버전을 양쪽에 설치한 뒤 **에이전트별 상태**에서 공유 경로가 **Windows와 공유**로 바뀌었는지 확인하세요. 다른 배포판에 연결됐거나 직접 수정한 파일이 있으면 자동으로 덮어쓰지 않습니다.
- **버전 표시**에는 배포 커밋 앞자리를 씁니다. 이전 설치에 기록이 없으면 ‘기록 없음’으로 표시됩니다. GitHub CLI로 서명을 검증할 수 없거나 검토한 커밋이 바뀌면 설치하지 않습니다. 실행 점검 실패 시 변경을 되돌립니다. 자동 복구에 실패하면 업데이트 방식이 **수동 확인**으로 바뀝니다. 다시 설치하기 전에 현재 파일과 같은 폴더의 `.joongi-backup-*/original`을 대조하세요. **Windows** 항목에서 실패했다면 Windows의 해당 폴더를 확인하세요. 백업에는 비밀이 포함될 수 있습니다.
- **새 기능**은 MCP를 다시 연결하면 쓸 수 있습니다. 기존 세션은 강제로 종료하지 않습니다. 상시 HTTP 서버는 필요할 때 `joongi-hub restart`로 다시 시작하세요.

Hub 자체를 업데이트하면 이후 업데이트 출처로 공식 배포 주소를 사용합니다. 로컬에서 수정한 소스를 계속 쓰려면 **수동 확인**을 선택하고 아래 CLI에서 `--source`로 클론 경로를 지정하세요. 스킬만 설치했거나 이전 버전에 `hub_update` 도구가 없다면 먼저 아래 명령으로 업데이트하세요.

## 관리 명령

| 하려는 일 | macOS·Linux·WSL | Windows PowerShell |
|---|---|---|
| 설치 상태 확인 | `~/.local/bin/joongi-skills status` | `& "$HOME/.local/bin/joongi-skills.cmd" status` |
| 업데이트 | `~/.local/bin/joongi-skills update` | `& "$HOME/.local/bin/joongi-skills.cmd" update` |
| 관리 화면 열기 | `~/.local/bin/joongi-hub open` | `& "$HOME/.local/bin/joongi-hub.cmd" open` |
| 관리 웹 종료 | `~/.local/bin/joongi-hub stop` | `& "$HOME/.local/bin/joongi-hub.cmd" stop` |
| 제거 대상 미리 보기 | `~/.local/bin/joongi-skills uninstall --dry-run` | `& "$HOME/.local/bin/joongi-skills.cmd" uninstall --dry-run` |
| 설치 파일 제거 | `~/.local/bin/joongi-skills uninstall` | `& "$HOME/.local/bin/joongi-skills.cmd" uninstall` |

위 표의 `update` 명령은 기존 연결을 유지하고 새로 발견한 에이전트를 등록합니다. 스킬만 쓰던 에이전트에는 MCP를 추가하지 않고, MCP만 연결한 에이전트에 스킬을 복사하지 않습니다. 직접 수정한 파일과 충돌하면 해당 에이전트를 건너뛰고 다른 에이전트부터 갱신합니다. 이때 종료 코드 2와 함께 건너뛴 대상이 표시됩니다. 클론에서 설치했다면 먼저 저장소에서 `git pull --ff-only`를 실행하세요. 제거해도 직접 수정한 파일과 Hub의 등록·인증 상태는 남습니다.

**이전 버전에서 처음 업데이트할 때**는 설치 상태에 `components`가 있는지 확인하세요. 이 항목이 없다면 예전 명령이나 Hub 승인 버튼을 누르기 전에 최신 설치 스크립트를 사용하세요. 이전 설치기는 웹에서 골랐던 스킬과 개인 사본을 덮어쓸 수 있습니다.

- [다운로드 설치](../index.html#install)는 기본 명령 끝의 `install`을 `update --dry-run`으로 바꾸세요. 적용할 대상을 확인한 뒤 `--dry-run`을 뺍니다.
- 최신 클론에서는 `bash install.sh update`를 실행하세요. Windows PowerShell에서는 `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 update`를 실행하세요. 이전 설치에 사용한 클론이 구성 선택을 지원하지 않으면 지금 실행한 최신 클론을 이후 업데이트에도 사용합니다.

처음 한 번은 `--skills-only`를 붙이지 마세요. 구버전 Hub가 있으면 이 옵션이 이전 설치기를 그대로 남겨 갱신이 중단됩니다. 스킬만 쓰던 환경은 일반 `update`로도 스킬만 갱신합니다.

이번 버전부터는 MCP를 연결하지 않은 에이전트의 스킬 사본도 갱신하므로 자동 모드에서도 처음에는 검토를 기다립니다. 개인 포크처럼 출처가 불분명한 스킬은 그대로 둡니다. 원본 폴더에 같은 내용이 있다면 Hub에서 해당 스킬을 다시 설치해 출처를 연결할 수 있습니다.

**클론에서 Hub를 직접 실행해 연결한 경우** 에이전트가 이전 클론의 경로를 계속 사용할 수 있습니다. 새 Hub의 **연결 설정**에서 같은 범위와 에이전트를 선택하고 등록 계획의 실행 경로를 확인하세요. 경로를 바꿨다면 등록을 적용한 뒤 MCP를 다시 연결하세요. 프로젝트를 삭제하거나 다시 만들 필요는 없습니다.

스킬만 설치했다면 에이전트의 새 세션에서 스킬 이름을 요청하세요. Hub도 설치했다면 [첫 연결을 확인하세요](start.md#설치하고-첫-연결-확인하기).

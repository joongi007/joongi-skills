# 설치·업데이트·제거

운영체제에 맞는 명령으로 쓰던 에이전트에 스킬과 Hub 연결을 추가합니다. 작업 지침만 필요하다면 [스킬 전용 설치](#스킬만-설치하기)를 선택하세요.

[운영체제별 설치 명령 복사](../index.html#install) · [클론에서 설치](#클론에서-설치) · [업데이트와 제거](#관리-명령)

## 설치 전에 확인할 것

- Python 3.10 이상이 필요합니다. 다운로드 설치와 원격 업데이트에는 `gh attestation verify`를 지원하는 GitHub CLI도 필요합니다.
- 설치기가 기존 에이전트를 찾아 사용자 홈에 등록합니다. 에이전트가 아직 없으면 Hub가 먼저 설치됩니다. 에이전트를 준비한 뒤 설치 명령을 다시 실행하세요.

## macOS·Linux·WSL

Bash에서 실행합니다.

```bash
curl -fsSL 'https://joongi007.github.io/joongi-skills/install.sh' | bash -s -- install
```

설치 계획만 보려면 끝에 `--dry-run`을 추가합니다. Codex에만 설치하려면 `--agent codex`를 추가합니다.

## Windows

PowerShell에서 실행합니다. WSL에 설치하려면 WSL 터미널에서 Bash 명령을 사용하세요.

```powershell
& ([scriptblock]::Create((Invoke-RestMethod 'https://joongi007.github.io/joongi-skills/install.ps1'))) install
```

## 보안 설치

간편 설치도 내려받는 번들의 서명을 확인합니다. 처음 받은 스크립트까지 실행 전에 검증하려면 설치 페이지에서 운영체제를 선택하고 **보안 설치**를 펼치세요. [보안 설치 명령 열기](../index.html#install)

## 스킬만 설치하기

Hub 없이 에이전트의 스킬 폴더에 직접 설치하려면 `--skills-only`를 붙입니다. 예시는 `usual-korean` 하나를 Codex에 설치합니다.

```bash
curl -fsSL 'https://joongi007.github.io/joongi-skills/install.sh' | bash -s -- install --skills-only --agent codex --skill usual-korean
```

```powershell
& ([scriptblock]::Create((Invoke-RestMethod 'https://joongi007.github.io/joongi-skills/install.ps1'))) install --skills-only --agent codex --skill usual-korean
```

`--skill`을 생략하면 기본 제공 스킬 전체를 선택합니다. 스킬을 더 선택하려면 `--skill`을 반복합니다. 스킬만 설치한 환경에서도 아래의 `joongi-skills status`, `update`, `uninstall` 명령을 그대로 씁니다. 이미 Hub가 있다면 스킬만 제거할 때 `uninstall --skills-only`를 사용하세요.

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

Hub를 연결해 두었다면 에이전트에게 이렇게 말해 보세요.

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

자동 모드에서도 새 에이전트 등록과 배포본의 권한 선언 변경은 직접 승인해야 합니다. 설정을 바꿀 권한은 관리 화면에만 있습니다. 상시 실행하는 업데이트 서버는 없습니다. HTTP만 쓰는 경우에는 에이전트에게 확인을 요청하세요.

### 업데이트가 끝나면

- **적용 범위**는 Hub와 관리 중인 공용 스킬입니다. 프로젝트에 직접 작성한 스킬은 그대로 둡니다. 에이전트 한 곳에 수정했거나 고정한 스킬이 있어 충돌하면 그 에이전트를 건너뛰고 나머지를 진행합니다.
- **Windows와 WSL**을 함께 쓰면 WSL에서 시작하세요. 같은 배포판과 Hub 실행 경로를 사용하는 Windows 설치 기록이 있을 때만 Windows 사용자 계정의 설치본도 갱신합니다. 외부로 연결된 폴더에는 WSL이 직접 쓰지 않습니다. Windows 쪽에 지원하는 Python이 없거나 연결이 다르면 해당 환경에서 별도로 업데이트하세요.
- **버전 표시**에는 배포 커밋 앞자리를 씁니다. 이전 설치에 기록이 없으면 ‘기록 없음’으로 표시됩니다. GitHub CLI로 서명을 검증할 수 없거나 검토한 커밋이 바뀌면 설치하지 않습니다. 설치 중 실행 점검이 실패하면 해당 운영체제에서 이번 변경을 되돌립니다.
- **새 기능**은 MCP를 다시 연결하면 쓸 수 있습니다. 기존 세션은 강제로 종료하지 않습니다. 상시 HTTP 서버는 필요할 때 `joongi-hub restart`로 다시 시작하세요.

Hub 자체를 업데이트하면 이후 업데이트 출처로 공식 배포 주소를 사용합니다. 로컬에서 수정한 소스를 계속 쓰려면 **수동 확인**을 선택하고 아래 CLI에서 `--source`로 클론 경로를 지정하세요. 스킬만 설치했거나 이전 버전에 `hub_update` 도구가 없다면 먼저 아래 명령으로 업데이트하세요.

## 관리 명령

| 하려는 일 | macOS·Linux·WSL | Windows PowerShell |
|---|---|---|
| 설치 상태 | `~/.local/bin/joongi-skills status` | `& "$HOME/.local/bin/joongi-skills.cmd" status` |
| 업데이트 | `~/.local/bin/joongi-skills update` | `& "$HOME/.local/bin/joongi-skills.cmd" update` |
| 관리 화면 열기 | `~/.local/bin/joongi-hub open` | `& "$HOME/.local/bin/joongi-hub.cmd" open` |
| 관리 웹 종료 | `~/.local/bin/joongi-hub stop` | `& "$HOME/.local/bin/joongi-hub.cmd" stop` |
| 설치 파일 제거 | `~/.local/bin/joongi-skills uninstall` | `& "$HOME/.local/bin/joongi-skills.cmd" uninstall` |

클론에서 설치했다면 업데이트 전에 저장소에서 `git pull --ff-only`를 실행합니다. 업데이트할 때 새 에이전트도 감지합니다. 직접 수정한 파일과 Hub의 등록·인증 상태는 제거 후에도 보존됩니다.

스킬만 설치했다면 에이전트의 새 세션에서 스킬 이름을 요청하세요. Hub도 설치했다면 [첫 연결을 확인하세요](start.md#설치하고-첫-연결-확인하기).

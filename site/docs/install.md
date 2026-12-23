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

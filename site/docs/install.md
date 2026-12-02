# 설치·업데이트·제거

Hub는 사용자 홈에 설치됩니다. 이미 사용하는 에이전트를 찾아 스킬과 Hub 연결을 추가합니다. 해당하는 에이전트가 아직 없으면 Hub만 설치됩니다.

## 설치 전에 확인할 것

Python 3.10 이상이 필요합니다. 다운로드 설치와 원격 업데이트에는 `gh attestation verify`를 지원하는 GitHub CLI도 필요합니다.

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

설치가 끝나면 [첫 연결을 확인하세요](start.md#설치하고-첫-연결-확인하기).

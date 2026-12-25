# 브라우저 연결

에이전트가 화면을 읽고 클릭하거나 입력할 수 있도록 브라우저 MCP를 선택해 연결합니다. 브라우저 준비와 등록은 사용할 때 따로 진행합니다.

## 목적에 맞는 방식 고르기

| 하려는 일 | 방식 | 준비 |
|---|---|---|
| 개인 프로필과 분리해 공개 사이트 다루기 | 격리 Playwright | Linux 또는 WSL, Docker, 허용할 HTTPS 사이트 |
| 로그인된 Windows Edge 계정으로 작업하기 | 개인 Edge | Windows Python, Playwright 확장, 승인할 전용 탭 |

## 격리 Playwright

Hub를 설치한 Linux 또는 WSL에서 실행합니다.

```bash
joongi-hub browser --prepare
```

출력의 `image` 값을 아래 예시의 이미지 ID 자리에 넣고 방문할 HTTPS 사이트를 지정합니다. 기본은 창을 띄우지 않는 headless입니다. 실제 화면이 필요하면 등록할 때 `--display wayland`를 추가합니다.

```bash
joongi-hub browser --register --image sha256:ACTUAL_IMAGE_ID --origin https://example.com
```

에이전트에게 “격리 Playwright로 이 사이트 화면을 확인해줘”라고 요청합니다. 로그인 중 다른 도메인으로 이동하면 그 도메인도 허용해야 합니다. 이 방식은 내부망과 localhost에 접속할 수 없습니다.

이미 등록한 사이트를 변경하려면 `--register --replace`를 함께 쓰세요. 기존 목록 전체를 교체하므로 계속 쓸 사이트도 `--origin`으로 하나씩 지정합니다. 이미지와 화면 모드도 다시 확인하세요.

```bash
joongi-hub browser --register --replace --image sha256:ACTUAL_IMAGE_ID \
  --origin https://example.com --origin https://login.example.com
```

## 개인 Windows Edge

Edge에 [Playwright 확장](https://chromewebstore.google.com/detail/playwright-extension/mmlmfjhmonkocbjadbfplnigmagldckm)을 설치합니다. Windows에 Hub를 설치했다면 PowerShell에서 허용할 사이트를 지정합니다.

```powershell
& "$HOME/.local/bin/joongi-hub.cmd" edge-browser --prepare --register --origin https://example.com
```

WSL의 Hub에서 준비할 때는 `--windows-python`에 실제 Windows Python 실행 파일 경로를 지정합니다. `--origin`을 반복하면 여러 사이트를 지정할 수 있습니다.

Edge에서 연결을 승인할 때 **기존 탭이나 그룹을 선택하지 않습니다.** 확장이 만든 전용 탭에서 기존 프로필의 로그인 권한으로 작업하므로 사이트와 요청 내용을 확인하세요.

## 조작을 끝냈을 때

에이전트에게 브라우저 연결을 닫아 달라고 요청하세요. 메시지 전송, 결제, 삭제 같은 동작에서 오류가 나면 다시 실행하기 전에 화면이나 서비스 기록에서 첫 요청의 결과를 확인합니다.

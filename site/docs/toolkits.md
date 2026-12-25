# 분야별 도구 검색

어떤 도구를 쓸지 고민될 때는 에이전트에게 **사용 중인 프로그램과 원하는 결과물**을 알려 주세요. 기본 스킬 `development-workflows`에서 작업에 맞는 도구를 찾을 수 있습니다.

> ROS 2로 기록한 센서 로그를 그래프로 보고 싶어. Hub에서 관련 도구를 찾아서 지금 쓸 수 있는 것과 설치가 필요한 것을 나눠 줘.

## 어떤 결과가 나오나요?

예를 들어 에이전트는 기록을 읽을 때 rosbag2를, 그래프로 확인할 때 Foxglove를 검토할 수 있습니다. 이때 프로젝트에서 쓰는 기록 형식과 이미 설치한 도구를 먼저 확인합니다. **추천 목록을 읽어도 프로그램이 설치되거나 MCP가 등록되지는 않습니다.**

[관리 화면](start.md#관리-화면-열기)에서 직접 찾으려면 **통합 검색**에 `로봇 알고리즘 도구`를 입력하세요. 검색 결과에서 **development-workflows → 상세 → 지침 읽기**를 엽니다. **참조 문서 선택**에서 `references/toolkits-robotics.md`를 고르면 로봇·센서 도구의 용도와 원본 링크가 나옵니다.

[![통합 검색에서 로봇 알고리즘 도구를 찾고 development-workflows 상세를 연 화면. 아래에 지침 읽기 버튼이 있습니다.](../screens/workflow.png)](../screens/workflow.png)

## 보안 도구 고르기

> Git 이력에 API 키를 올린 적이 있는지 확인하고 싶어. 도구 하나만 추천해 줘. 아직 실행하지 마.

이 경우에는 **Gitleaks**를 먼저 추천합니다. 과거 커밋에서 키로 보이는 문자열을 찾을 수 있습니다. 그 키가 지금도 유효한지, 누군가 사용했는지는 발급처에서 따로 확인해야 합니다.

Hub에서 `보안 검수`를 검색하면 `engineering-playbook`에서 선택 기준을 볼 수 있습니다. 아래는 **추천 후보**입니다. 설치된 MCP 목록은 [관리 화면](start.md#관리-화면-열기)에서 확인하세요.

| 확인하고 싶은 것 | 먼저 볼 도구나 자료 |
|---|---|
| Git 이력의 비밀값 노출 | [Gitleaks](https://github.com/gitleaks/gitleaks) |
| 코드에서 팀의 보안 규칙을 어긴 부분 | [Semgrep](https://github.com/semgrep/semgrep) |
| 컨테이너 이미지와 의존성의 알려진 취약점 | [Trivy](https://github.com/aquasecurity/trivy) |
| 설계에서 놓친 신뢰 경계와 검토 범위 | [Cloudflare 보안 검토 스킬](https://github.com/cloudflare/security-audit-skill) |
| 운영 로그에서 이상 징후를 찾는 규칙 | [Sigma](https://github.com/SigmaHQ/sigma) |
| Kubernetes에서 실행 중인 컨테이너의 동작 | [NeuVector](https://github.com/neuvector/neuvector) |
| 공개된 CVE의 원본 기록 | [cvelistV5](https://github.com/CVEProject/cvelistV5) |
| Linux 서버 보안 설정 항목 | [Linux 서버 보안 가이드](https://github.com/imthenachoman/How-To-Secure-A-Linux-Server) |

## 영상·음향

> media에서 인터뷰 영상의 자막과 장면을 시간순으로 정리할 방법을 찾아줘. 로컬에서 처리할 수 있는 후보부터 보여줘.

`media`를 통합 검색하면 미디어 도구를 안내하는 기본 스킬을 찾을 수 있습니다. 아래 프로젝트들은 별도 설치나 연결이 필요한 후보입니다.

| 하고 싶은 일 | 후보 |
|---|---|
| 사이트별 글과 영상 출처 찾기 | [Agent Reach](https://github.com/Panniantong/Agent-Reach) |
| 이용 권한이 있는 영상의 메타데이터와 자막 가져오기 | [yt-dlp](https://github.com/yt-dlp/yt-dlp) |
| 영상 프레임과 대사를 같은 시간대에 맞춰 분석하기 | [claude-video의 /watch](https://github.com/bradautomates/claude-video) |
| 게임이나 UI에 넣을 효과음 만들기 | [earshot](https://github.com/Leonxlnx/earshot) |
| 여러 장면을 편집하고 영상 시안 만들기 | [OpenMontage](https://github.com/OpenMontageInc/OpenMontage) |

기존 자막이나 로컬 파일이 있다면 먼저 활용하세요. 외부 전사나 렌더링 서비스에 원본을 보낼 때는 전송 범위와 비용을 확인하세요.

## UI 전환 효과

> 저장이 끝났다는 걸 버튼에서 알려 주고 싶어. 움직임을 줄인 환경에서도 알아볼 수 있게 해 줘.

[transitions.dev](https://github.com/Jakubantalik/transitions.dev)에서 전환 효과를 미리 보고 앱의 모션 설정에 맞춥니다. 애니메이션을 꺼도 ‘저장 완료’ 문구가 남아야 합니다. 공개 효과를 제품에 쓸 때는 [재배포 조건](https://github.com/Jakubantalik/transitions.dev/blob/main/LICENSE)도 확인하세요.

## 3D·게임·디자인

| 에이전트에게 이렇게 요청해 보세요 | 살펴볼 도구 |
|---|---|
| Maya에서 만든 캐릭터가 Unity에서 다르게 보여. 리깅과 재질을 어디서 비교할까? | Maya, Unity. GLB로 넘겼다면 glTF Validator |
| 픽셀 아트 애니메이션을 Godot에서 확인하고 싶어. | Aseprite 또는 Pixelorama, Godot |
| 웹 3D 장면의 프레임 시간을 확인해 줘. | Three.js, PlayCanvas |
| 디자인 원본과 실제 버튼의 상태를 비교해 줘. | Figma, Penpot, Sketch와 Storybook, Histoire |

## 백엔드·AI·데이터

| 에이전트에게 이렇게 요청해 보세요 | 살펴볼 도구 |
|---|---|
| API 계약이 바뀌었어. 우리 프로젝트에 맞는 검사 도구를 찾아줘. | OpenAPI는 Spectral, Protobuf는 Buf |
| 모델을 바꾼 뒤 품질과 지연 시간이 어떻게 달라졌는지 비교해 줘. | MLflow, Weights & Biases |
| 브라우저에서 결제 화면의 키보드 동작을 확인해 줘. | Playwright, Cypress |
| 로컬 Parquet 파일에서 월별 주문량을 집계하고 싶어. | DuckDB |

## AI 평가와 학습 인프라

**에이전트가 엉뚱한 서비스를 열어요.** 모의 서비스에서 같은 질문을 반복하고, 답변과 실제 호출 기록을 함께 비교하세요. [NVIDIA garak](https://github.com/NVIDIA/garak)은 모델의 정보 노출이나 환각 등을 평가할 때 참고할 수 있습니다. Hub가 자동으로 검사를 실행하지는 않습니다.

**학습 상태를 저장할 때마다 GPU가 기다려요.** 워커 수에 따라 저장 시간이 어떻게 달라지는지 확인하세요. 여러 서버에서 동시에 쓸 때만 느리다면 [DeepSeek 3FS](https://github.com/deepseek-ai/3FS)의 분산 저장 구조를 살펴볼 만합니다. 저장이 도중에 멈춰도 직전 체크포인트에서 재개할 수 있는지 함께 검증하세요.

Hub에서 `UI 전환 효과`, `AI 신뢰성`, `체크포인트 복구`를 검색하면 각 주제의 지침을 찾을 수 있습니다.

## 로봇·센서

| 에이전트에게 이렇게 요청해 보세요 | 살펴볼 도구 |
|---|---|
| 기구 설계와 PCB 설계 규칙을 각각 확인하고 싶어. | FreeCAD, SOLIDWORKS와 KiCad, Altium Designer |
| 로봇 제어 알고리즘을 시뮬레이션으로 먼저 비교해 줘. | MuJoCo, Gazebo, Webots |
| 저장해 둔 로직 분석기 기록을 열어 신호를 비교하고 싶어. | PulseView, Saleae Logic 2 |

## 연결한 도구만 찾으려면

“현재 프로젝트의 Hub에 연결된 MCP에서 쓸 수 있는 도구만 보여 줘”라고 요청하세요. [MCP 목록](tools.md)에서 기본 제공 범위를, [연결과 승인](mcp.md)에서 외부 서버 등록 방법을 확인할 수 있습니다.

스킬이 보이지 않으면 **검색 설정**에서 공용 스킬의 검색 범위를 확인하세요. 프로젝트 전용 연결이라면 [가져올 공용 스킬](start.md#새-프로젝트나-하던-작업에-쓰기)에 `development-workflows`가 포함되어 있는지도 확인하세요.

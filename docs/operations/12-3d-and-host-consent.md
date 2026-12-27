# 3D 작업과 GUI 호스트 승인 사용 예시

문서 ID: OPS-3D-HOST-CONSENT · 작성일: 2026-11-18

## 이미지에서 Three.js 모델 만들기

사용자 요청 예시: “이 의자 사진으로 회전해서 볼 수 있는 Three.js 모델을 만들어줘.”

1. 에이전트가 `hub_search(query="building-procedural-3d", kind="skill")`로 찾고
   `hub_read_skill(name="building-procedural-3d")`와 선택된 참조를 읽는다.
2. 실제 이미지를 보고 구성요소·특징·불확실한 면·카메라·성능 예산을 기록한다.
3. blockout부터 한 단계씩 구현하고 프로젝트 preview에서 실제로 렌더·캡처·비교한다.
4. `hub_3d_review(target_stage="blockout", report=...)`로 manifest를 검사한다.
   이전 단계 누락·연결되지 않은 detail·증거 누락·거절된 review가 있으면 `status: blocked`다.
5. 최적화까지 통과하면 모델 factory·preview·증거·측정·알려진 근사를 함께 전달한다.

입력 예시는 [스킬의 workflow](../../skills/building-procedural-3d/references/workflow.md)에 있다.
도구 결과의 `verification: manifest_only`는 **제출 기록 검사**를 뜻한다. 파일 존재·이미지 유사도·
실제 성능 측정의 진위까지 인증하지 않는다. 숫자만 바꿔 통과시키지 말고 실제 실패를 고친다.
스킬이 모델의 모든 행동을 강제하지도 않는다. 중요한 정확도는 사용자 수용 검사를 포함한다.

[img2threejs](https://github.com/img2threejs/img2threejs)는 원본 skill·forge·플러그인을 제공한다.
이 저장소는 그 방법을 참고한 독립 스킬과 작은 manifest 검사를 제공하며, upstream 엔진을
vendoring하거나 원본 스크립트를 실행하지 않는다. 전체 원본 파이프라인이 필요하면 별도 설치를 검토한다.

## GUI 앱 안에서 호출 선택

Hub는 실행 모드와 기존 허용을 먼저 확인한다. 새 권한이 필요하면 로컬 연결을 실행한 에이전트 앱에 선택 항목을 보낸다. 앱이 직접 사용자에게 선택을 받는다는 전제다. 채팅 문장, 모델의 `approved` 인수, MCP Apps 화면의 버튼이나 일반 도구로는 승인할 수 없다.

| 클라이언트가 Hub에 연결하는 방식 | 사용자 확인 경로 |
|---|---|
| 로컬 stdio · 2025-11-25 · `elicitation.form` 또는 `elicitation: {}` | Hub가 `elicitation/create`를 보낸다. 무작위 ID가 맞고 기한 내에 도착한 응답만 처리한다. |
| 로컬 stdio · 2026-07-28 · 요청에 `elicitation.form` 선언 | Hub가 `input_required`와 `inputRequests`를 반환한다. 같은 세션·프로필·도구·인수와 일회용 `requestState`에 결합한 `inputResponses`만 받는다. |
| 설치 프로그램의 혼합·HTTP 연결 | 앱과 로컬 브리지 사이는 stdio다. 위 두 경로를 사용한다. |
| HTTP 주소로 직접 연결, 2025-06-18, 폼 미지원 또는 URL만 지원, Tasks | 로컬 웹 화면에서 처리한다. HTTP 인증 헤더나 클라이언트가 보낸 기능 선언만으로 소유자를 확인할 수 없다. |

클라이언트가 사용자 확인을 지원해도 정책에 따라 대화 없이 거절할 수 있다. 예를 들어 Codex App Server의 `approvalPolicy: "never"`에서 받은 `decline`은 사용자가 직접 누른 거절과 같은 결과다. 대화에서 결정하려면 `on-request`처럼 질문을 허용하는 정책을 사용한다. [검증 기록](../development/03-verification.md)에서 실제 클라이언트와 SDK의 시험 범위를 확인할 수 있다.

### 어떤 결정을 받을 수 있나

- **외부 도구**는 호출 대상과 인수를 보여 준다. 같은 세션의 일반 동기 호출을 최대 8건까지 묶는다. 처음 표시한 항목 중 선택한 것만 승인한다. 쓰기·전송·결제는 수신자, 내용, 금액 등 실제 인수를 확인하고 한 번만 허용한다. 호출 결과가 불확실하면 다시 전송하지 않는다.
- **지정한 대상에 대한 키 사용**은 저장한 HTTPS 조회 또는 S3 접근 확인에 한한다. 키를 새로 받거나 내보내지 않는다. 승인 후 에이전트는 반환된 인수로 `hub_secret`의 `use`를 한 번 호출한다. 등록된 Compose·k3s 작업은 별도의 실행 요청이 있어야 제출한다.
- **변경 제안**은 공개 HTTPS MCP 신규 등록과 선택한 스킬 변경을 다룬다. 등록해도 서버에 로그인하거나 도구를 호출하지 않는다. 스킬 변경은 승인과 함께 적용한다. [실행 절차](05-auth-project-skills.md#스킬-설치업데이트제거)를 확인한다.
- **반복 허용**은 자동 모드에서 조건을 만족한 단일 조회·검사·격리 작업에만 별도 선택지가 있다. 한 번이 기본이다. 세션에서 최초 사용을 포함해 최대 20회, 최장 8시간이다. 외부 도구의 인수, 계정 또는 정의가 바뀌면 다른 요청으로 처리한다.

### 폼으로 처리할 수 없는 경우

비밀 입력, OAuth 로그인, 일회용 원문 전달, 임의 명령·가변 파일에 키를 연결하는 작업, 영구 권한 변경은 별도 검토가 필요하다. 승인 폼에 키를 입력하지 않는다. 브라우저에서 입력하더라도 같은 OS 계정으로 코드를 실행하는 악성 클라이언트를 막을 수는 없다.

폼은 24,000바이트 이내다. 45초 안에 응답하지 못하면 앱에서 승인할 수 있는 시간이 끝난다. 검토 요청 자체가 유효하면 사용자가 명시적으로 같은 연결의 웹 화면을 다시 열 수 있다. 잘못된 응답, 기한 만료, 상태 변경은 실행 권한을 만들지 않는다. 거절·취소 뒤에는 두 번째 창을 띄우지 않는다. 자리 비움에서는 새 요청을 보류하고 다른 작업을 계속한다.

## 검증 범위

- `tests/test_sculpt_review.py`: 단계 누락·순서·구성요소 연결·잘못된 수치·예산 초과·실제 Hub 검색/호출.
- `tests/test_native_consent.py`: 협상된 form·현재 snapshot·입력 위조·거절·상태 변경·request ID·취소·메시지 보존.
- `tests/test_host_approval.py`는 세션·승인 기한·대상 변경, 공용 키 교체와 실행 조건, 중복 결정을 검사한다.
- `tests/sdk_native_consent.cjs`는 두 버전의 공식 SDK로 순수 stdio와 로컬 HTTP 브리지에서 외부 호출과 키 사용을 검사한다. 실제 제품의 화면을 조작하는 시험은 별도다.
- `tests/browser_host_review.cjs`는 직접 HTTP로 등록한 요청을 웹에서 승인·거절하고 스킬 파일의 실제 설치 범위를 확인한다.

입력 계약은 [MCP 2026-07-28](https://modelcontextprotocol.io/specification/2026-07-28/client/elicitation), [MCP 2025-11-25](https://modelcontextprotocol.io/specification/2025-11-25/client/elicitation),
[MCP Apps](https://modelcontextprotocol.io/extensions/apps/overview)를 참고한다.

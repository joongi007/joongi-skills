# 사용자 흐름을 설계하고 검토할 때 참고한 자료 50건

2026-12-30에 확인했다. 사용자가 다음 행동을 고르고 중단한 일을 마치는 데 도움이 될 판단 기준을 정리했다.
색상·간격·조판과 컨트롤은 기존 디자인 지침에 맡기고, 여기서는 선택의 순서와 결과 확인, 실패 후 복구를 다룬다.

## 목차

- [자료를 해석하는 기준](#자료를-해석하는-기준)
- [문제와 근거의 연결](#문제와-근거의-연결)
- [논문과 연구 보고](#논문과-연구-보고)
- [국내 서비스와 플랫폼 지침](#국내-서비스와-플랫폼-지침)
- [웹 접근성과 입력 오류](#웹-접근성과-입력-오류)
- [신청·결제와 제출 이후](#신청결제와-제출-이후)
- [운영 화면과 특수 환경](#운영-화면과-특수-환경)
- [평가 방법과 해설](#평가-방법과-해설)

## 자료를 해석하는 기준

- 연구 10건과 표준·기관 지침·제품 사례·해설 40건을 문서별로 세었다. 같은 발행처와 표준에서 온 문서가 여러 개 있다. 독립적인 효과 검증을 50번 했다고 볼 수 없다.
- 표의 앞쪽은 자료의 성격과 다룬 범위다. 마지막 열은 제품에 적용하기 전 확인할 가설과 한계다. 원문 전체를 체계적으로 평가한 문헌고찰이나 각 서비스의 인증·규제 적합성 검토는 수행하지 않았다.
- 고정된 판이 없는 온라인 문서는 위 확인일의 공개본을 기준으로 삼았다. 표시된 발행일·갱신일과 제품 버전을 구분한다. 실제 적용 시 서비스의 대상 국가, 플랫폼·버전, 프로젝트가 채택한 표준과 예외를 확인한다.
- 원문이나 그림·컴포넌트 코드는 배포물에 복제하지 않았다. 지침의 사례와 시험 과제는 새로 작성했다. 동일 연구의 저자 소개와 논문 본문, 동일 지침의 HTML과 Markdown은 한 건으로 묶었다.

## 문제와 근거의 연결

| 관찰할 문제 | 조건에 따른 설계 판단 | 검증할 행동 | 자료 번호 |
|---|---|---|---|
| 현재 단계가 불분명해 같은 요청을 반복한다 | 접수·진행·결과를 구분한다. 진행량을 모르면 현재 단계와 다음 확인 조건을 알려 준다. | 사용자가 기다릴 때와 직접 조치할 때를 구분하는가 | 02·18·19·28·36·43 |
| 오류가 나면 처음부터 다시 한다 | 값을 고칠 수 있으면 그 위치로 돌아간다. 원격 결과가 불확실하면 같은 요청부터 조회한다. | 다시 입력하거나 중복 처리하지 않고 남은 일을 마치는가 | 14·15·26·27·35·39 |
| 승인에 지쳐 내용을 읽지 않는다 | 기존 허용 범위와 되돌릴 수 있는지를 먼저 확인한다. 비용이나 삭제 범위가 달라지면 결정부터 받는다. | 거절·수정이 가능한가. 이미 처리된 범위를 아는가 | 09·10·17·20·23·40 |
| 앞에서 본 값을 외워야 한다 | 처음 쓰는 사람에게 필요한 도움과 여러 대상을 비교하는 사람에게 필요한 기준을 구분한다. | 상세에서 돌아와 선택한 대상과 조건을 복원하는가 | 03·12·21·27·41·42·44·48 |
| 형식적인 단계가 늘고 같은 질문이 반복된다 | 정해진 순서에는 단계 표시를, 순서가 자유로운 일에는 과업별 상태를 검토한다. | 앞선 답을 고치고 영향받는 값만 다시 확인하는가 | 31·32·33·34·37·38 |
| 설정이나 인증에 다른 입력 장치가 필요하다 | 실제 입력 방식과 대안, 플랫폼별 기준 및 예외를 함께 본다. | 사용하던 장치만으로 실수에서 복구하고 본래 일로 돌아오는가 | 04·05·22·24·25·29·30·46 |
| AI의 설명을 믿고 부적절한 제안을 수락한다 | 확인할 수 있는 근거와 한계, 거절·범위 수정 수단을 제공한다. | 잘못된 승인과 올바른 제안의 거절이 각각 어떻게 바뀌는가 | 06·07·08·09 |
| 첫 반응이 빠르거나 예뻐 보여 개선됐다고 판단한다 | 주관적 선호, 첫 피드백, 최종 결과와 소요 시간을 분리한다. | 같은 과업에서 도움 없이 완료한 비율과 오류가 달라졌는가 | 01·02·03·47·49·50 |

## 논문과 연구 보고

| 번호 | 원문과 성격 | 관찰 범위와 비교 | 적용할 때의 한계 |
|---|---|---|---|
| 01 | [Google HEART, CHI 2010](https://research.google/pubs/measuring-the-user-experience-on-a-large-scale-user-centered-metrics-for-web-applications/) · 측정 방법 | 웹 제품의 목표에서 관측할 사용자 행동과 지표를 정하는 절차와 사례를 소개한다. | 가입 성공과 첫 작업 완료처럼 분모와 결과를 구분한다. 특정 지표의 개선 폭을 예측하지 않는다. |
| 02 | [Harrison 외, 2007](https://chrisharrison.net/projects/progressbars/ProgBarHarrison.pdf) · 진행 표시 실험 | 두 연구소 참가자 22명이 9종의 진행 패턴을 짝지어 체감 속도를 비교했다. | 체감 시간과 실제 대기를 분리한다. 근거 없는 퍼센트나 완료 예정 시간을 만들어도 된다는 뜻은 아니다. |
| 03 | [Tuch 외, 2012](https://research.google/pubs/the-role-of-visual-complexity-and-prototypicality-regarding-first-impression-of-websites-working-towards-understanding-aesthetic-judgments/) · 웹 첫인상 연구 | 공개 초록의 첫 실험에서는 사이트 화면 119장을 노출 시간별로 보여 주고 복잡도·전형성과 미적 평가의 관계를 살폈다. | 화면 119장은 참가자 수가 아니다. 정적 화면의 첫인상으로 신청 성공이나 작업 속도를 추정할 수 없다. |
| 04 | [MacKenzie, 1992](https://www.yorku.ca/mack/hci1992.html) · 포인팅 연구 검토 | 목표 크기·이동 거리와 수행 속도의 모델을 검토한다. 실험마다 성과 측정 방식이 달라 비교가 어렵다는 점도 다룬다. | 데스크톱 포인팅 연구를 모바일 터치 영역의 단일 최솟값으로 바꾸지 않는다. |
| 05 | [Wobbrock 외, 2011](https://faculty.washington.edu/wobbrock/pubs/taccess-11.pdf) · 접근성 설계 원칙 | 사용자가 할 수 있는 조작에 맞춰 환경과 기술을 조정하는 접근과 사례를 제안한다. | 입력 대안은 장치와 사용 상황별로 시험한다. 하나의 실험에서 모든 장치의 효과를 검증한 자료는 아니다. |
| 06 | [Amershi 외, CHI 2019](https://www.microsoft.com/en-us/research/publication/guidelines-for-human-ai-interaction/) · 사람과 AI의 상호작용 지침 | 설계 실무자 49명이 AI 제품 20개에 지침을 적용한 평가를 포함한다. | 지침 적용 가능성에 대한 평가다. 특정 자동 실행 기능이 안전하거나 오류가 줄었다는 증거로 확대하지 않는다. |
| 07 | [사람의 직관과 AI, 2023](https://www.microsoft.com/en-us/research/publication/understanding-the-role-of-human-intuition-on-reliance-in-human-ai-decision-making-with-explanations/) · [논문](https://arxiv.org/pdf/2301.07255) | 참가자 26명이 소득 예측이나 인물 소개문 분류를 수행했다. 특성·예시 기반 설명과 자신의 판단을 어떻게 활용하는지 비교했다. | 이 연구의 특성 기반 설명은 판단을 개선하지 못하고 과신을 늘렸다. 설명 유형과 과업이 바뀌면 효과도 다시 확인한다. |
| 08 | [LLM의 설명·출처와 의존도, CHI 2025](https://www.microsoft.com/en-us/research/publication/fostering-appropriate-reliance-on-large-language-models-the-role-of-explanations-sources-and-inconsistencies/) · [논문](https://arxiv.org/pdf/2502.08554) | 미국 성인의 정답이 있는 문답 실험에서 최종 308건을 분석했다. 설명은 정답·오답에 대한 의존을 함께 높였고, 출처나 설명의 모순은 오답 의존을 줄였다. | 출처를 표시해도 내용을 직접 검토했다고 볼 수 없다. 업무상 삭제 승인은 별도 시험이 필요하다. |
| 09 | [Buçinca 외, 2021](https://arxiv.org/abs/2102.09692) · [논문](https://arxiv.org/pdf/2102.09692) | 음식 재료 대체 과제에서 분석 대상 199명의 세 가지 숙고 유도 조건, 두 가지 설명 조건과 AI 없이 푼 조건을 비교했다. 과신을 가장 많이 줄인 방식은 주관적 평가가 낮았다. | 모든 클릭에서 숙고를 요구할 근거는 없다. 중요한 결정에서 잘못된 승인과 사용자 부담을 함께 확인한다. |
| 10 | [Mathur 외, 2019, v2](https://arxiv.org/abs/1907.07032) · 쇼핑 사이트 관찰 연구 | 약 1만 1천 개 사이트의 상품 페이지 약 5만 3천 개에서 사용자의 선택을 왜곡할 수 있는 패턴을 분류했다. | 거절하기 어렵게 만든 화면을 찾는 단서다. 특정 문구가 구매를 늘리는 인과 효과까지 측정한 연구는 아니다. |

## 국내 서비스와 플랫폼 지침

| 번호 | 원문과 성격 | 대상과 확인한 내용 | 적용 범위와 예외 |
|---|---|---|---|
| 11 | [KRDS 가이드라인 소개](https://www.krds.go.kr/html/site/utility/utility_07.html) · 국내 공공 지침 | 중앙행정기관·공공기관·지방자치단체 등의 웹과 앱에서 적용 기준과 예외를 구분한다. | 기관과 서비스 유형부터 확인한다. 민간 제품 전체에 일률적으로 적용하지 않는다. |
| 12 | [KRDS 도움](https://www.krds.go.kr/html/site/global/global_02.html) · 공공 UI 패턴 | 항상 제공하는 도움과 요청 시 여는 도움을 구분한다. | 결정을 바꿀 필수 조건은 항목 가까이에서 읽을 수 있어야 한다. 숙련자의 비교를 방해하는 반복 설명은 따로 제공할 수 있다. |
| 13 | [앱인토스 사용자 경험 가이드](https://developers-apps-in-toss.toss.im/design/consumer-ux-guide) · 플랫폼 기준 | 미니앱 제공 주체와 서비스 맥락을 구별할 수 있는지 살핀다. | 출시 심사 조건은 앱인토스에 한정한다. 다른 서비스에서는 동의 대상과 요청 주체를 이해했는지 시험한다. |
| 14 | [토스 오류 안내 시스템, 2022-11-04](https://toss.tech/article/introducing-toss-error-message-system) · 실무 사례 | 반복되는 문제의 원인과 해결 방법을 분류해 안내를 일관되게 관리한다. | 오류 코드가 같더라도 저장이 끝났는지에 따라 다음 행동은 달라진다. |
| 15 | [토스 오류 안내 원칙, 2022-09-21](https://toss.tech/article/how-to-write-error-message) · 실무 사례 | 사용자가 이해할 수 있는 원인과 해결 방법, 안내할 위치를 다룬다. | 재시도로 중복 실행될 수 있으면 먼저 결과를 조회할 길이 있어야 한다. |
| 16 | [Laws of UX](https://lawsofux.com/) · 개념 해설 | 사용자의 선택과 기억 부담을 설명할 후보 개념을 찾는 색인이다. | 메뉴 수나 단계 수에 절대적인 기준을 세우기 전에 원 연구와 실제 과업을 확인한다. |
| 17 | [Apple HIG 경고](https://developer.apple.com/design/human-interface-guidelines/alerts) · [공식 Markdown](https://developer.apple.com/design/human-interface-guidelines/alerts.md) | Apple 플랫폼에서 중요한 판단이 필요한 시점에 경고를 사용한다. | 단순 상태 안내로 진행을 중단하지 않는다. 되돌릴 수 있는지와 기존 승인 범위는 서비스에서 확인한다. |
| 18 | [Apple HIG 진행 상태](https://developer.apple.com/design/human-interface-guidelines/progress-indicators) · [공식 Markdown](https://developer.apple.com/design/human-interface-guidelines/progress-indicators.md) | Apple 플랫폼에서 진행량을 아는지에 따라 표시 방식을 고르고 가능한 경우 중단 수단을 제공한다. | 요청이 이미 반영됐다면 중단으로 이전 결과가 사라진다고 약속할 수 없다. |
| 19 | [Material Design 3 진행 표시](https://m3.material.io/components/progress-indicators/guidelines) · [공식 개요](https://m3.material.io/components/progress-indicators/overview/) | 처리 중인 일의 진행 상태를 전달하는 컴포넌트다. | 한 과정의 진행을 보여 주더라도 개별 작업의 실패와 취소 조건을 확인할 수 있는지 본다. |
| 20 | [Material Design 3 스낵바](https://m3.material.io/components/snackbar/guidelines) · [공식 개요](https://m3.material.io/components/snackbar/overview) | 작업을 방해하지 않으면서 짧은 소식을 알린다. 자동으로 사라지거나 조작할 때까지 남을 수 있다. | 중요한 결과를 나중에 다시 찾을 수 있는지 확인한다. 자동으로 사라지는 형식만 있다고 가정하지 않는다. |
| 21 | [Android Compose 화면 구성, 2026-12-09 갱신](https://developer.android.com/develop/ui/compose/layouts/adaptive/canonical-layouts) · 플랫폼 지침 | 창 크기가 달라질 때 목록과 상세를 함께 보거나 전환하는 구성을 다룬다. | 좁은 화면에서도 선택한 대상과 비교 기준으로 복귀할 수 있는지 본다. |
| 22 | [Android Compose 접근성, 2026-12-09 갱신](https://developer.android.com/develop/ui/compose/accessibility/api-defaults) · 플랫폼 지침 | 48 dp 터치 영역과 화면에 그려진 요소의 크기를 구분한다. | Android의 단위와 기본 동작을 웹의 CSS px 기준으로 옮기지 않는다. |
| 23 | [Android 런타임 권한, 2026-12-24 갱신](https://developer.android.com/training/permissions/requesting) · 플랫폼 지침 | Android 6.0(API 23) 이상에서 실행 중 요청하는 위험 권한과 거절 후 동작을 다룬다. | 필요한 기능을 사용할 때 요청한다. 거절해도 관계없는 기능을 쓸 수 있어야 한다. 권한 종류와 지원 버전별 동작은 다시 확인한다. |

19·20번은 본문을 불러오는 데 JavaScript가 필요했다. 이번 확인에서는 이전의 개별 지침 검토 기록을 공식 개요의 검색 색인과 대조했다.
최신 지침의 세부 동작이나 필수 조건을 이 두 문서만으로 확정하지 않았다.

## 웹 접근성과 입력 오류

웹의 규범은 [WCAG 2.2 권고판](https://www.w3.org/TR/WCAG22/)을 기준으로 확인했다. 확인한 판은 2024-12-12 발행본이다.
이하의 해설과 패턴 예제는 적용 방법을 이해하기 위한 자료다. 개별 기능을 점검한 결과만으로 제품 전체의 적합성을 판정하지 않는다.

| 번호 | 원문과 성격 | 대상과 내용 | 적용 범위와 예외 |
|---|---|---|---|
| 24 | [WCAG 2.2 §2.4.11 AA](https://www.w3.org/TR/WCAG22/#focus-not-obscured-minimum) · 웹 표준 | 키보드 포커스를 받은 요소 전체가 작성자가 제공한 콘텐츠에 가려지는지 확인한다. | 고정 머리글과 실행 영역, 확대 상태를 포함한다. 일부도 가리면 안 되는 강화 기준과 구별한다. |
| 25 | [WAI-ARIA APG 대화상자](https://www.w3.org/WAI/ARIA/apg/patterns/dialog-modal/) · 패턴 지침 | 모달을 열 때 적절한 곳으로 초점을 옮기고 안에서 이동하다 닫을 때 복귀한다. | 호출한 항목이 삭제됐으면 하던 일을 이어 갈 다음 위치를 정한다. |
| 26 | [WAI 폼 결과 안내](https://www.w3.org/WAI/tutorials/forms/notifications/) · 튜토리얼 | 오류가 난 위치, 고치는 방법과 제출 결과를 알리는 방식을 다룬다. | 사용자가 직접 바꿀 수 없는 오류라면 수정 요구 대신 상태 확인이나 문의로 연결한다. |
| 27 | [W3C COGA, 2021-04-29](https://www.w3.org/TR/coga-usable/) · 작업반 노트 | 인지·학습에 어려움이 있는 사용자를 위해 기억 의존과 실수를 줄이는 방법을 다룬다. | WCAG 성공 기준과 구분하는 보완 지침이다. |
| 28 | [WCAG 2.2 §4.1.3 AA 해설](https://www.w3.org/WAI/WCAG22/Understanding/status-messages.html) | 상태 메시지가 있을 때 포커스를 이동하지 않아도 보조 기술이 이를 전달할 수 있는지 확인한다. | 남은 시간의 초 단위 변화보다 접수·실패·완료처럼 판단에 필요한 전환을 중심으로 알림을 시험한다. |
| 29 | [WCAG 2.2 §2.5.8 AA 해설](https://www.w3.org/WAI/WCAG22/Understanding/target-size-minimum.html) | 포인터로 누르는 대상의 24×24 CSS px 기준과 간격·동등한 조작·인라인 등 예외를 설명한다. | 작은 아이콘의 그림 크기만으로 판정하지 않는다. [끌기 조작 §2.5.7 AA](https://www.w3.org/TR/WCAG22/#dragging-movements)의 단일 포인터 대안과 예외도 확인한다. |
| 30 | [WCAG 2.2 §3.3.8 AA 해설](https://www.w3.org/WAI/WCAG22/Understanding/accessible-authentication-minimum.html) | 인증 과정의 인지 과제와 대체 경로·보조 수단을 설명한다. | 비밀번호 관리자, 복사·붙여넣기와 대체 로그인 등 실제 지원 경로를 시험한다. |

## 신청·결제와 제출 이후

| 번호 | 원문과 성격 | 대상과 내용 | 적용 범위와 예외 |
|---|---|---|---|
| 31 | [GOV.UK 서비스 표준 1항](https://www.gov.uk/service-manual/service-standard/point-1-understand-user-needs) · 영국 공공 서비스 지침 | 사용자가 풀려는 문제와 현재 해결 방법을 파악한다. | 특정 기능을 요청한 배경을 확인하되 사용자가 정한 과업을 임의로 바꾸지 않는다. |
| 32 | [GOV.UK 답변 검토](https://design-system.service.gov.uk/patterns/check-answers/) · 신청 패턴 | 제출 전 해당 답만 고치고 검토로 돌아올 수 있게 한다. | 앞선 답이 달라지면 영향을 받는 질문만 다시 확인한다. |
| 33 | [GOV.UK 여러 과업 완료](https://design-system.service.gov.uk/patterns/complete-multiple-tasks/) · 신청 패턴 | 순서를 선택할 수 있는 긴 신청에서 과업별 상태와 재개 방법을 안내한다. | 선행 조건이 있으면 왜 먼저 해야 하는지 설명한다. |
| 34 | [USWDS 단계 표시](https://designsystem.digital.gov/components/step-indicator/) · 미국 공공 웹 지침 | 순서대로 진행하는 절차에서 현재 위치를 알린다. | 순서가 자유롭거나 단계 수가 달라지는 흐름에는 일괄 적용하지 않는다. |
| 35 | [GOV.UK 오류 요약](https://design-system.service.gov.uk/components/error-summary/) · 입력 패턴 | 오류 요약으로 포커스를 옮기고 해당 항목으로 가는 링크를 제공한다. | 필드에 표시한 내용과 일치시킨다. 포커스를 옮기는 오류 요약과 상태 알림을 구분한다. |
| 36 | [GOV.UK 확인 화면](https://design-system.service.gov.uk/patterns/confirmation-pages/) · 완료 패턴 | 처리된 범위, 참조 번호, 다음 단계와 시점을 확인할 수 있게 한다. | 접수와 심사 결과가 다르면 끝난 부분만 확정한다. |
| 37 | [Baymard 결제 입력, 2024-06-26](https://baymard.com/blog/checkout-flow-average-form-fields) · 전자상거래 사용성 사례 | 결제 과정에서 표면적인 단계 수 외에 입력하는 값의 수를 살핀다. | 전문가용 업무에서 필수 조건까지 제거할 근거는 없다. |
| 38 | [Baymard 필수·선택 표기, 2018-10-02](https://baymard.com/blog/required-optional-form-fields) · 전자상거래 사례 | 입력하려는 사람이 어떤 값을 건너뛸 수 있는지 알아보는지 확인한다. | 별표가 모든 사용자의 언어와 맥락에서 똑같이 해석된다고 가정하지 않는다. |
| 39 | [Baymard 검증 오류, 2023-12-14](https://baymard.com/blog/adaptive-validation-error-messages) · 전자상거래 사례 | 같은 입력란에서 오류 원인별로 고치는 방법을 달리 안내한다. | 일시적인 부족과 고정 한도 초과도 해결 방법이 다르다는 제품 가설로 확장했다. |
| 40 | [WCAG 2.2 §3.3.4 AA 해설](https://www.w3.org/WAI/WCAG22/Understanding/error-prevention-legal-financial-data.html) · 웹 접근성 해설 | 적용되는 법적·금융 거래와 데이터 변경 등에 되돌리기, 입력 검사와 수정, 검토·확인 등 보호 방법을 제시한다. | 모든 제출에 확인창을 요구하지 않는다. 거래 확정·취소·환불의 실제 조건은 당사 서비스에서 확인한다. |

## 운영 화면과 특수 환경

| 번호 | 원문과 성격 | 대상과 내용 | 적용 범위와 예외 |
|---|---|---|---|
| 41 | [Carbon 데이터 표, 2026-09-30 갱신](https://carbondesignsystem.com/components/data-table/usage/) · 제품 디자인 시스템 | 행 선택과 일괄 동작의 관계를 설명한다. | 필터를 바꾼 뒤 화면 밖에 남은 선택까지 사용자가 파악하는지 확인한다. |
| 42 | [Carbon 빈 상태, 2026-08-11 갱신](https://carbondesignsystem.com/patterns/empty-states-pattern/) · 제품 디자인 시스템 | 최초 사용과 작업 결과, 오류 등 데이터가 없는 상황을 구분한다. | 조회 실패나 권한 부족을 단순한 결과 없음으로 처리하지 않는다. |
| 43 | [Windows 진행 상태, 2026-07-08 갱신](https://learn.microsoft.com/en-us/windows/apps/design/controls/progress-controls) · 앱 지침 | 진행량을 알고 있는지와 다른 조작을 계속할 수 있는지에 따라 표시를 고른다. | 다른 작업까지 막아야 하는지, 중단 후 무엇이 남는지 별도로 판단한다. |
| 44 | [Grafana 대시보드 운영](https://grafana.com/docs/grafana/latest/dashboards/build-dashboards/best-practices/) · 제품 문서의 latest 경로 | 조건만 다르게 보려는 목적으로 대시보드를 복제하는 대신 공통 화면과 매개변수를 활용한다. | 제품 버전과 비교 대상·시간 범위를 확인한다. latest는 고정 버전이 아니다. |
| 45 | [NHS 중요 경고](https://service-manual.nhs.uk/design-system/components/warning-callout) · 영국 보건 서비스 디자인 지침 | 화면을 훑어보는 사람도 중요한 경고를 찾고 이해할 수 있게 한다. | 일상 안내에 반복하지 않는다. 실제 위험도와 후속 조치는 담당자가 검토한 기준을 따른다. |
| 46 | [Game Accessibility Guidelines 기본 조작](https://gameaccessibilityguidelines.com/basic/) · 업계 권장 사례 | 입력 재배정, 메뉴 탐색과 다양한 조작 제약을 살핀다. | 설정을 바꾼 뒤 같은 장치로 게임에 돌아올 수 있는지 실제 환경에서 확인한다. |

## 평가 방법과 해설

| 번호 | 원문과 성격 | 대상과 내용 | 적용 범위와 예외 |
|---|---|---|---|
| 47 | [Nielsen의 사용성 휴리스틱, 2024-01-30 검토](https://www.nngroup.com/articles/ten-usability-heuristics/) · 전문가 지침 | 시스템 상태, 사용자 통제와 실수 예방 등을 검토할 때 쓸 질문을 제시한다. | 전문가가 예상한 문제와 사용자에게 관찰된 문제를 따로 기록한다. |
| 48 | [NN/g 단계적 정보 공개, 2006-12-03](https://www.nngroup.com/articles/progressive-disclosure/) · 설계 해설 | 일상적인 조작을 중심에 두고 필요한 시점에 고급 기능을 제공한다. | 가격, 권한, 되돌릴 수 없는 범위는 선택 전에 알 수 있게 한다. |
| 49 | [GOV.UK 관찰형 사용성 시험](https://www.gov.uk/service-manual/user-research/using-moderated-usability-testing) · 공공 서비스 연구 안내 | 참가자에게 구체적인 목표를 중립적으로 제시하고 실제 행동을 관찰한다. | 답이나 버튼 이름을 알려 주지 않는다. 모델의 설계 답안과 사람이 수행한 시험을 따로 기록한다. |
| 50 | [web.dev INP, 2025-09-02 갱신](https://web.dev/articles/inp) · 웹 성능 지표 해설 | 클릭·탭·키보드 입력에 화면이 반응하는 시간을 측정한다. | 네트워크 작업이 끝나거나 사용자 목표를 달성할 때까지의 전체 지연은 별도로 측정한다. |

---
name: applying-design-systems
description: 디자인 시스템의 토큰과 공통 제품 UX 원칙을 선택·적용한다. UI 전환 효과와 transitions.dev 활용은 references/product-ux.md를 읽는다. UI 제작·개선, 색상·글꼴·한국어 조판·레이아웃·컨트롤·정보 밀도를 다룰 때 사용한다. 기존 프로젝트의 토큰을 우선하고, 없으면 open-design·DESIGN.md 등의 후보를 비교해 하나를 선택한다. 단계적 정보 공개와 GTMUX에서 추출한 공통 UX 원칙을 포함한다.
---

# 디자인 시스템과 UX

기존 디자인 시스템을 먼저 사용한다. 없다면 open-design의 토큰 패키지를 기본 후보로 삼고,
다른 DESIGN.md 명세도 목적에 맞춰 비교한다. 한 프로젝트의 기준은 하나로 정하고 시각 토큰과 상호작용을 함께 설계한다.
가입이나 승인 절차에서 막히는 지점과 복구 방법까지 설계한다면 `designing-user-flows`가 있을 때 함께 활용한다. 색상·간격·배치만 바꿀 때는 기존 절차를 유지한다.

## 작업 순서

1. 프로젝트 문맥에서 제품·사용자·주요 행동을 파악한다.
2. 기존 토큰과 컴포넌트를 재사용한다. 없다면 카탈로그에서 패키지 하나를 고르고 브랜드를 섞지 않는다.
3. 토큰 패키지는 `tokens.css`부터, DESIGN.md는 필요한 영역부터 읽는다. 선택한 출처·버전·라이선스·로컬 토큰 매핑을 남긴다.
4. 의미에 맞는 토큰을 사용하고, 상태 색상과 강조 색상을 구분한다.
5. 키보드·좁은 화면·긴 내용·실패 상태에서 실제 동작을 확인한다.

```text
https://raw.githubusercontent.com/nexu-io/open-design/main/design-systems/<slug>/tokens.css
```

## 작업에 필요한 자료만 읽기

| 작업 | 참조 |
|---|---|
| 디자인 정책·DESIGN.md 비교, 모션 사례 탐색, 모델이 구성하는 생성형 UI | `references/design-policies.md` |
| 브랜드·시각적 방향 선택 | `references/catalog.md` |
| 토큰 이름·역할·예시·테마 보완 | `references/token-contract.md` |
| React·Tailwind·MUI·독립 HTML에 적용 | `references/integration.md` |
| 제품 레이아웃·컨트롤·정보 밀도·상태·모션·전환 효과(transitions.dev)·UX 검토 | `references/product-ux.md` |
| 한국어·한영 혼용 본문, 행 길이·줄바꿈·읽는 순서·시각적 비교 검수 | `references/korean-typesetting.md` |

## 기본 원칙

- 이름·현재 상태·다음 행동부터 보여주고, 자세한 지침과 설정은 필요할 때 펼쳐 제공한다.
- 에이전트용 기술 메타데이터는 보존한다. 화면의 짧은 요약으로 원래 설명이나 schema를 대체하지 않는다.
- 기존 컨트롤을 재사용하고, 갱신 중에도 사용자의 선택과 입력을 유지한다.
- 오류와 중요한 동작의 영향은 잘 보이게 둔다. 간결한 화면에도 명확한 label과 focus가 필요하다.
- 토큰은 시각적 값을 제공한다. 레이아웃·컴포넌트·엔지니어링 규칙은 프로젝트 관례에 맞춘다.
- 한국어 화면은 실제 한영 혼용 문장으로 조판을 확인한다. 문체·용어는 `usual-korean`, 행 길이·줄바꿈·시각적 위계는 조판 참조를 따른다.
- 패키지를 가져오지 못해 값을 직접 정했다면 공식 패키지의 값인 것처럼 설명하지 않는다.

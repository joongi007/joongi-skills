# 언어에 맞게 디자인 패턴 선택하기 (PLAYBOOK §27)

## 목차

- [분기가 생긴 이유부터 확인하기](#분기가-생긴-이유부터-확인하기)
- [코드 수준 패턴 고르기](#코드-수준-패턴-고르기)
- [언어별 구현 수단](#언어별-구현-수단)
- [작은 예시와 검증 기준](#작은-예시와-검증-기준)
- [현대적인 적용과 운영 패턴](#현대적인-적용과-운영-패턴)

## 분기가 생긴 이유부터 확인하기

API·CLI·worker가 같은 업무를 수행하면 [공통 코어](architecture.md#중복-구현과-확장-지점-4)의 입력·출력,
불변식, 실패 처리부터 확인한다. 같은 규칙이 여러 호출 경로에서 반복되면 하나로 모으고, 달라져야 할 지점만 명시한다.
서로 다른 업무가 우연히 같은 절차를 밟는다면 각 모듈의 변경 이유와 소유권을 먼저 비교한다.

| 무엇이 달라지나 | 검토할 구현 |
|---|---|
| 값이나 한도 | 타입이 있는 설정·데이터 테이블. 필수 항목과 범위를 시작 시 또는 경계에서 검증한다. |
| 종류가 정해진 입력·결과 | 함수 한 곳의 `switch`·`match`. 언어가 지원하면 모든 경우를 처리했는지 컴파일러가 확인하도록 한다. |
| 호출자별 알고리즘·업무 정책 | Strategy에 맞는 작은 함수나 인터페이스. 허용된 정책을 고르는 코드를 진입점이나 조립 지점에 모은다. |
| 데이터 원천이나 프로토콜 | 코어가 사용하는 계약과 외부 구현을 Adapter로 연결한다. 실패·취소·데이터 손실의 의미도 맞춘다. |
| 실행 순서·유효한 상태 전이 | Pipeline 또는 명시적 상태 기계. 단계 순서와 실패 처리, 현재 상태에서 허용하는 이벤트를 드러낸다. |

값을 검사하는 guard clause, 업무 조건, 닫힌 종류를 처리하는 짧은 분기는 코드에 명확히 둔다.
특히 권한·무결성·트랜잭션 순서는 모든 호출이 거치는 경계에서 지킨다. 분기 개수만으로 품질을 판단하면
중복된 규칙이 클래스나 설정 파일로 옮겨 갔는지 놓칠 수 있다.

## 코드 수준 패턴 고르기

| 패턴 | 적용 예 | 설계·검증할 점 |
|---|---|---|
| Strategy | 견적 코어가 채널별 할인 계산 함수를 받음 | 허용 정책의 선택 위치, 공통 불변식, 기존 정책과 새 정책의 계약 테스트 |
| Factory와 의존성 주입(DI) | 실행 모드에 따라 실제 저장소와 테스트 저장소를 선택하고 생성자에 전달 | 생성·수명 관리는 조립 지점에서 담당하고, 필요한 의존성은 호출자가 확인할 수 있게 전달 |
| Adapter | HTTP API·배치 입력을 동일한 주문 유스케이스 타입으로 변환 | 잘못된 입력, timeout·취소·외부 오류를 어떻게 전달하는지 통합 검사 |
| Decorator / Middleware | 외부 조회에 추적·timeout·캐시를 조합하거나 HTTP 요청에 공통 처리를 적용 | 감싸는 순서와 캐시 범위를 확인하고, 재시도 계층마다 호출 횟수가 곱해지는지 검증 |
| Chain of Responsibility | 여러 처리기 중 담당하는 처리기가 요청을 맡음 | 우선순위, 어느 처리기도 맡지 않는 경우, 처리기가 실패했을 때 다음 처리기로 넘길 조건 |
| Pipes and Filters / Pipeline | 가져오기 → 정규화 → 검증 → 저장을 입력·출력 계약이 있는 단계로 구성 | 필수 단계의 순서, 중간 실패, 재실행 시의 중복. 한 프로세스의 함수 조합으로도 구현 가능 |
| State / 상태 기계 | 작업 상태에 따라 행동이 달라지면 State로 해당 행동을 묶고, 상태 기계로 `queued`·`running`·`completed`의 허용 전이를 정의 | 상태·이벤트별 전이, 잘못된 전이, 이벤트가 동시에 도착할 때의 저장 조건 |
| Command / Handler | API와 배치가 동일한 주문 취소 명령을 처리 | 호출 경로가 달라도 권한·검증·중복 처리가 동일한지 확인 |
| Observer / 이벤트 발행·구독 | 주문 확정 후 알림이나 통계 갱신을 별도 처리기에 전달 | 순서, 실패 전달, 구독 해제, 이벤트 유실·중복 시 동작. 프로세스 밖으로 보내면 전달 계약도 명시 |
| Facade | 외부 호출자가 주문·결제 모듈의 안정된 진입점을 통해 필요한 작업을 요청 | 호출 순서와 오류 흐름을 어디서 책임지는지 정하고, 내부 모듈 규칙의 소유권을 유지 |

전략을 고르는 dispatch table이나 registry는 추가할 종류가 열려 있을 때 유용하다. 알 수 없는 키를 명시적으로 거절하고,
시작 시 설정에 있는 키와 등록된 키가 일치하는지 확인한다. 설정의 문자열을 실행 코드나 모듈 경로로 직접 사용하면
권한과 실패 범위가 달라지므로, 선택 후보를 코드에서 명시한다.

패턴의 원전과 비교할 때는 이름보다 적용 조건과 비용을 확인한다. [GoF 『Design Patterns』 출판사 자료](https://www.informit.com/store/design-patterns-elements-of-reusable-object-oriented-9780321770462) · [Adapter 원전 발췌](https://www.informit.com/articles/article.aspx?p=1398600).

## 언어별 구현 수단

채널마다 계산 정책을 바꾸는 상황과 정해진 결과 종류를 처리하는 상황을 각각 예로 든다.

| 언어 | 정책을 바꾸는 방법 | 종류가 정해진 경우 |
|---|---|---|
| Java | 함수형 인터페이스와 람다, 상태가 필요하면 작은 인터페이스 구현 | Java 21의 sealed 타입과 pattern matching `switch` |
| Python | 함수와 `Callable`, 여러 메서드의 계약이 필요하면 `Protocol` | Python 3.10+ `match`로 경우를 드러내고 누락 여부를 테스트하거나 타입 검사 도구로 확인 |
| TypeScript | 함수 타입을 인자로 받고, 유한한 키의 dispatch table은 `Record<Key, Handler>`로 누락 검사 | discriminated union과 `never`로 분기 누락 검사. JSON 입력은 경계에서 런타임 검증 |
| Go | 함수 타입이나 소비자가 정의하는 작은 interface를 주입 | `switch`와 알 수 없는 값 처리. 모든 경우를 다뤘는지는 테스트로 확인 |
| Rust | 함수·closure나 trait를 사용하고, 런타임에 서로 다른 구현을 담아야 하면 `dyn Trait` 검토 | `enum`과 `match`로 모든 variant 처리. 새 경우를 빠뜨렸는지 확인할 때는 포괄적인 `_` arm의 사용을 검토 |

근거는 사용하는 언어 버전에 맞춰 확인한다. [Java 21 switch](https://docs.oracle.com/en/java/javase/21/language/pattern-matching-switch.html) · [Python Callable·Protocol](https://docs.python.org/3/library/typing.html) · [TypeScript narrowing](https://www.typescriptlang.org/docs/handbook/2/narrowing.html#exhaustiveness-checking) · [Go 언어 명세](https://go.dev/ref/spec) · [Rust match](https://doc.rust-lang.org/book/ch06-02-match.html) · [Rust trait object](https://doc.rust-lang.org/book/ch18-02-trait-objects.html).

## 작은 예시와 검증 기준

API와 배치가 같은 견적 계산을 호출하는 Python 예시다. 외부 입력은 각 진입점에서 `int`와 `str`로 검증한다.
공통 코어는 수량과 계산 결과 조건을 검사하고, 정책은 정수 단위로 금액을 계산한다.

```python
from collections.abc import Callable

PricePolicy = Callable[[int], int]


def standard_price(quantity: int) -> int:
    return quantity * 100


def bulk_price(quantity: int) -> int:
    return quantity * (80 if quantity >= 10 else 100)


def quote(quantity: int, price_policy: PricePolicy) -> int:
    if quantity <= 0:
        raise ValueError("quantity must be positive")
    subtotal = price_policy(quantity)
    if subtotal < 0:
        raise ValueError("price policy returned a negative subtotal")
    return subtotal


PRICE_POLICIES: dict[str, PricePolicy] = {
    "standard": standard_price,
    "bulk": bulk_price,
}


def quote_for_plan(quantity: int, plan: str) -> int:
    policy = PRICE_POLICIES.get(plan)
    if policy is None:
        raise ValueError("unknown price plan")
    return quote(quantity, policy)
```

정책을 추가할 때는 등록 한 곳과 정책 구현·테스트를 수정한다. 기본 정책, 할인 경계,
잘못된 정책 키·수량, 정책의 잘못된 반환값을 검사한다. 기존 API·배치의 대표 입력을 돌려
결과와 실패 계약이 유지되는지도 확인한다.

리뷰에서는 **새 변형을 추가할 때 고치는 위치**, **업무 규칙이 중복된 곳**, **장애 경로를 추적하는 비용**을 비교한다.
성능을 이유로 패턴을 바꿨다면 같은 입력·부하에서 지연과 리소스 사용량을 측정한다.

## 현대적인 적용과 운영 패턴

| 기법 | 사용할 만한 조건과 예 | 검증 |
|---|---|---|
| Functional Core, Imperative Shell | 견적·상태 전이처럼 입력이 같으면 결과가 같은 계산을 코어에 둔다. shell에서 시각·설정·DB 데이터를 받아 전달하고 결과를 저장한다. | 코어는 함수 입력과 결과로 검사한다. shell은 의존성·원자성·실패 시 재실행을 따로 검사한다. |
| 합 타입(sum type)과 exhaustiveness checking | 성공·실패·재인증 필요처럼 각 경우의 데이터가 다를 때 discriminated union이나 enum으로 유효한 조합을 표현한다. 합 타입은 Algebraic Data Type(ADT)의 한 종류다. | 새로운 경우의 처리 누락과 직렬화 경계에 들어오는 잘못된 데이터를 확인한다. |
| Durable Execution | 재시작 후에도 이어서 처리할 장기 작업이 있을 때 workflow와 외부 효과를 내는 activity의 경계를 정한다. | 재시작·타임아웃·취소·버전 변경 뒤의 재개와 외부 호출 중복을 검증한다. |
| Transactional Outbox + Idempotent Consumer | DB 변경과 발행할 이벤트를 한 로컬 트랜잭션에 기록하고, relay의 재전송을 소비자가 처리한다. | DB commit 직후 장애, 발행 직후 장애, 중복·순서 변경을 검사한다. |
| Saga | 독립 서비스마다 로컬 트랜잭션을 확정해야 하는 여러 단계 작업에 보상과 복구 경로를 둔다. | 일부 단계와 보상 자체가 실패하는 경우, 취소할 수 없는 외부 효과와 수동 복구를 확인한다. |

코어 내부의 코드 구조는 프로젝트의 언어 기능으로 우선 구현한다. 영속 작업과 분산 패턴은 재시작·전달·복구 요구가 생길 때
[작업 실행 계약](background-jobs.md)과 [규모에 맞는 패턴](patterns-scale.md)의 도입 조건을 확인한다.

코드 구성과 작업 재개, 메시지 전달의 세부 조건은 각 원전과 공식 문서에서 확인한다. [Functional Core, Imperative Shell](https://www.destroyallsoftware.com/screencasts/catalog/functional-core-imperative-shell) · [Pipes and Filters](https://learn.microsoft.com/en-us/azure/architecture/patterns/pipes-and-filters) · [Temporal Workflow](https://docs.temporal.io/workflows) · [AWS Transactional Outbox](https://docs.aws.amazon.com/prescriptive-guidance/latest/cloud-design-patterns/transactional-outbox.html) · [Azure Saga](https://learn.microsoft.com/en-us/azure/architecture/patterns/saga).

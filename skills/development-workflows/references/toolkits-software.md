# 소프트웨어와 데이터 도구

| 작업 | 도구와 산출물 |
|---|---|
| AI 학습 인프라 | 병렬 저장이 병목이면 [3FS](https://github.com/deepseek-ai/3FS)의 설계를 참고한다. `engineering-playbook`의 `references/distributed-storage.md`에서 체크포인트 복구 절차를 확인한다. |
| AI 신뢰성 | [NVIDIA garak](https://github.com/NVIDIA/garak)의 평가 범주를 참고한다. 자동 실행하지 않는다. 에이전트의 권한과 호출 기록은 `engineering-playbook`의 `references/ai-evaluation.md`를 따른다. |
| 백엔드 개발·API 계약 | OpenAPI를 쓰면 [Spectral](https://github.com/stoplightio/spectral), Protobuf 계약은 [Buf](https://buf.build/docs/lint/)와 해당 프로젝트 테스트로 검사한다. DB는 [PostgreSQL EXPLAIN](https://www.postgresql.org/docs/current/using-explain.html), [MySQL EXPLAIN](https://dev.mysql.com/doc/refman/8.4/en/explain.html), [SQL Server 실행 계획](https://learn.microsoft.com/en-us/sql/relational-databases/performance/display-an-actual-execution-plan)처럼 실제 엔진의 도구를 사용한다. |
| AI 엔지니어링·데이터 라벨링 | 실험을 기록하는 곳이 [MLflow](https://mlflow.org/docs/latest/tracking/)인지 [W&B](https://docs.coreweave.com/products/wandb/track)인지 확인한다. 데이터 라벨은 Shelf의 [Label Studio](https://github.com/HumanSignal/label-studio)나 영상·이미지 중심의 [CVAT](https://www.cvat.ai/)에서 기존 포맷에 맞춰 검토한다. 모델·데이터 버전, 실패 사례, 품질·지연·비용을 기록한다. |
| QA·접근성·성능 검증 | 프로젝트에서 쓰는 [Playwright](https://playwright.dev/)나 [Cypress](https://docs.cypress.io/)로 사용자 흐름을 검증한다. 부하는 [Grafana k6](https://grafana.com/docs/k6/latest/) 또는 기존 테스트 구성으로, 소유하거나 허가된 환경에서 실행한다. 동시 실행량·시간·중단 조건을 정한다. |
| SRE·플랫폼 엔지니어링 | [OpenTelemetry](https://opentelemetry.io/docs/) 계측과 기존 Grafana·[Datadog](https://docs.datadoghq.com/opentelemetry/) 같은 관측 백엔드를 확인한다. 조회 범위와 시각을 정하고 근거 링크·그래프·확인 결과를 공유한다. |
| 데이터 분석·분석 엔지니어링 | 로컬 CSV·Parquet 사본은 [DuckDB](https://duckdb.org/docs/stable/) 등으로 집계한다. 이미 [BigQuery](https://docs.cloud.google.com/bigquery/docs/introduction) 같은 웨어하우스에 있다면 승인된 위치에서 조회하고 대상·비용을 확인한다. 쿼리와 집계 기준을 결과에 남긴다. |
| 테크니컬 라이팅·문서 편집 | 문서 사본을 Markdown으로 가져올 때는 Shelf의 [MarkItDown](https://github.com/microsoft/markitdown), 여러 문서 형식을 주고받을 때는 [Pandoc](https://pandoc.org/MANUAL.html)의 지원 형식을 확인한다. 표·수식·누락 여부를 원문과 대조한다. |

DHL Express 스위스팀은 인프라의 클라우드 이전 과정에서 k6로 응답 시간과 부하를 비교했다.
Comcast 머신러닝 팀은 Databricks에 포함된 MLflow로 모델 수명주기를 관리한다고 공개했다.
[DHL 발표를 정리한 Grafana 글](https://grafana.com/blog/reduce-mttr-with-grafana-grafana-k6-and-prometheus-inside-dhls-observability-stack/)
· [Comcast 사례](https://www.databricks.com/customers/comcast)

Shelf의 [Code Review Graph](https://github.com/tirth8205/code-review-graph)는 백엔드와 QA가 변경 영향
범위를 좁힐 때 활용할 수 있는 MCP다. Hub에 등록할 때 저장소별 인덱스를 사용한다. [ChartDB](https://github.com/chartdb/chartdb)는 DB 구조를 검토할 때 참고할 수 있다.

DB 조회는 가능한 한 읽기 전용 계정과 필요한 데이터만 쓰고, 운영 데이터 변경 권한은 분리한다.
AI 실험에서는 모델·데이터·외부 평가자에게 보내는 내용과 비용을 확인한다. 문서 변환은 파일 사본을
대상으로 하며 외부 플러그인, 원격 변환 옵션과 개인정보 처리 범위를 확인한다.

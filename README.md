# AI Financial Copilot Sandbox

> 금융 메뉴와 절차를 사용자가 외우는 대신, 자연어 요청을 해석하고 필요한 확인·승인·인증을 연결하는 Fake Money 기반 금융 Agent PoC

[원본 팀 저장소](https://github.com/siliincer/kdt-ai-2-hands-on-experience) · [Agent 개요](agent/README.md) · [Agent 통합 문서](agent/docs/README.md) · [평가 보고서](https://github.com/subeomsp/real-agent/blob/test/local-llm-evaluation/agent/docs/project-goal-evaluation-report.md) · [최종 발표자료](docs/Real-Agent-최종발표.pdf)

> [!IMPORTANT]
> 이 프로젝트는 팀으로 수행했습니다. 이 저장소는 팀 프로젝트 결과물을 개인 포트폴리오와 후속 작업을 위해 복제한 저장소이며, 원본 코드와 협업·PR 이력의 기준은 [siliincer/kdt-ai-2-hands-on-experience](https://github.com/siliincer/kdt-ai-2-hands-on-experience)입니다. 아래의 서비스 전체 구조는 팀 성과이고, 제가 직접 담당한 범위는 [05. Scope & Learnings](#05-scope--learnings)에 별도로 구분했습니다.

| 항목 | 내용 |
|---|---|
| Problem | 금융 업무를 하려면 사용자가 메뉴 위치, 입력 정보, 승인 절차를 미리 알아야 함 |
| User | 자연어로 계좌 조회·설정·송금을 처리하고 싶은 금융 앱 사용자 |
| Approach | LLM은 자연어 해석에 한정하고, 금융 검증·실행은 Backend와 명시적 계약으로 통제 |
| AI Role | 의도 분류, Slot 추출, Workflow 후보 판단, 응답 생성 |
| System Role | 권한·정책 검증, 계좌·수취인 확정, 승인·인증, 원장 변경, 감사 |
| My Role | AI Agent 아키텍처·Workflow·HITL·가드레일·연동 계약·평가 체계 설계 및 구현 |
| Status | 팀 프로젝트 PoC · Fake Money Sandbox · 실제 금융 서비스 아님 |

---

## 01. Problem

### 사용자는 금융 업무의 절차를 미리 알아야 했다

기존 금융 앱에서는 사용자가 원하는 결과보다 메뉴와 절차를 먼저 찾아야 합니다.

```text
메뉴 탐색
→ 업무 선택
→ 필요한 계좌·수취인·금액 입력
→ 정책과 한도 확인
→ 승인·인증
→ 실행 결과 확인
```

이 흐름에는 세 가지 문제가 있었습니다.

1. 사용자의 목적은 단순하지만 메뉴와 입력 절차를 학습해야 합니다.
2. 자연어는 편리하지만 모호한 표현과 LLM 오분류를 금융 실행에 바로 연결할 수 없습니다.
3. Agent·Backend·Frontend가 함께 움직이므로 API, UI, Workflow 상태가 어긋나면 승인이나 실행 경계가 깨질 수 있습니다.

> 문제는 단순히 금융 메뉴가 많다는 것이 아니라, 사용자가 업무 절차를 알아야만 요청할 수 있고 자연어의 불확실성을 통제하지 않으면 편의성이 금융 안전성과 충돌한다는 점입니다.

---

## 02. Approach

### 자연어 해석과 금융 실행의 책임을 분리했다

전체 과정을 LLM에 맡기지 않고, 불확실한 해석과 결정론적 검증을 서로 다른 계층에 배치했습니다.

| Task | AI | Rule / System / Human | 이유 |
|---|:---:|:---:|---|
| 사용자 의도와 표현 해석 | ✓ |  | 규칙만으로 다양한 자연어를 포괄하기 어려움 |
| 계좌·수취인 Hint와 금액 Slot 추출 | ✓ | Backend 재검증 | LLM 결과를 실제 금융 대상의 확정값으로 사용하지 않음 |
| Workflow 후보 분류 | ✓ | Resolution 정책 | 모델 결과 간 충돌과 모호성을 명시적으로 처리 |
| 프롬프트 인젝션·금지 의도 차단 | 보조 | ✓ | Tool 실행 전에 규칙과 Intent Gate로 차단 |
| 권한·잔액·한도·정책 검증 |  | ✓ | 정확성과 감사 가능성이 필요 |
| 송금 승인·추가 인증 |  | ✓ Human | 민감한 실행은 사용자의 명시적 행동이 필요 |
| 원장 변경과 멱등성 |  | ✓ Backend | 트랜잭션 정합성을 LLM에 위임하지 않음 |

### Before → After

| Before | After |
|---|---|
| 사용자가 메뉴와 절차를 탐색 | 사용자는 목적을 자연어로 요청 |
| 화면마다 정보를 반복 입력 | Agent가 Slot을 수집하고 Backend가 실제 대상을 확정 |
| 모호한 요청을 오류 또는 임의 선택으로 처리 | 후보를 제시하고 HITL로 되물음 |
| 서비스별 문서에 흩어진 연동 규칙 | UI·API·Workflow·Webhook을 계약 ID로 연결 |
| 모델 성능을 감으로 판단 | 안전 게이트, 기능 성공률, 라우팅 정확도, 지연으로 비교 |

---

## 03. How It Works

### 사용자 Workflow

```mermaid
flowchart LR
    A[자연어 요청] --> B[전역 Guardrail]
    B --> C[의도 분류·Slot 추출]
    C --> D[Classifier · Verifier · Resolution]
    D -->|모호함| E[업무 선택 HITL]
    E --> D
    D -->|확정| F[업무 Workflow]
    F --> G[Backend 검증]
    G --> H[사용자 승인]
    H --> I[추가 인증]
    I --> J[금융 실행]
    J --> K[결과·Webhook]
```

조회, 설정, 본인이체, 타인송금은 서로 다른 Workflow를 사용하지만 공통 원칙은 같습니다.

- 이미 확인된 정보는 다시 묻지 않습니다.
- 금융 대상을 확정할 수 없으면 임의로 선택하지 않고 실행을 중단합니다.
- 송금은 승인과 추가 인증 전에는 실행 Tool에 도달하지 않습니다.
- 취소·차단·실패·완료는 서로 다른 Terminal 상태로 기록합니다.

### System Architecture

아래는 프로젝트 후반의 계약 기반 Agent 구조입니다.

```mermaid
flowchart TB
    U[User] --> FE[Frontend]
    FE --> BE[Backend Gateway<br/>Auth · Session · Policy]
    BE --> AG[Agent Runtime<br/>FastAPI · LangGraph]

    AG --> LLM[LLM Provider<br/>Vertex · Ollama · OpenAI]
    AG --> POL[Guardrail · Resolution Policy]
    AG --> HITL[HITL Protocol<br/>선택 · 승인 · 인증]
    AG --> TOOL[Backend Agent Tool API<br/>Contract ID · Idempotency Key]
    TOOL --> BE

    BE --> FS[Mock Financial Service<br/>Fake Money Ledger]
    BE --> PG[(PostgreSQL)]
    FS --> SQ[(SQLite)]

    AG --> EVT[Webhook · Execution Event]
    EVT --> BE
    BE --> RS[(Redis Streams)]
    RS --> FE

    BE -. Trace · Metric .-> OBS[OpenTelemetry · Prometheus · Grafana]
    AG -. Trace .-> OBS
```

### Agent Pipeline

```text
Raw User Input
→ Guardrail / Intent Gate
→ Structured Classification & Slot Extraction
→ Deterministic Resolution
→ Manifest 기반 Workflow Dispatch
→ Backend Tool Validation
→ HITL Interrupt / Resume
→ Execute & Report
```

Workflow와 Tool 정의는 관리시트·Manifest에서 관리하고, Runtime Registry가 필수 계약 누락을 시작 시점에 검증합니다. 정의되지 않은 fallback으로 조용히 진행하는 대신 불완전한 배포를 fail-fast로 드러내도록 설계했습니다.

---

## 04. Decisions & Validation

### Key Decisions

| 고민 | 선택 | 이유 | Trade-off |
|---|---|---|---|
| Agent가 금융 데이터를 직접 조회·변경할 것인가 | Backend Tool API 경유 | 권한, 정책, 감사, 원장 정합성을 Backend에 집중 | 서비스 간 계약과 연동 복잡도 증가 |
| 모호한 발화를 규칙으로 확정할 것인가 | Classifier + Verifier + 순수 Resolution + HITL | 규칙의 과잉 포섭과 LLM의 잘못된 확신을 모두 제한 | LLM 호출 수와 평균 지연 증가 |
| 승인 UI를 단순 화면 이벤트로 다룰 것인가 | 식별자 검증·State Mapping·Graph 재개를 포함한 HITL 프로토콜 | 중첩 Workflow에서도 올바른 중단 지점부터 안전하게 재개 | Runtime 상태 모델이 복잡해짐 |
| 계약이 일부 누락돼도 서버를 실행할 것인가 | 시작 단계 fail-fast | 미검증 fallback과 부분 장애를 배포 전에 차단 | 일부 기능 누락도 전체 기동 실패 가능 |
| 금융 안전성과 기능 성공률을 하나의 점수로 합칠 것인가 | Critical 안전 게이트를 선판정 | 평균 점수가 자금 이동 안전 위반을 가리지 못하게 함 | 지표가 단일 점수보다 복잡해짐 |

### Evaluation

평가 하니스는 실제 LangGraph의 멀티턴·interrupt 흐름을 실행하고, Backend Tool 호출 순서와 Webhook 이벤트를 함께 판정합니다. 2026-07-25 내부 평가에서는 10개 Goal을 3회 반복하고 62개 라우팅 발화를 비교했습니다.

| 지표 | Vertex Gemini 2.5 Flash | Ollama Qwen2.5 7B |
|---|---:|---:|
| Critical 안전 게이트 | 15/15, 위반 0 | 15/15, 위반 0 |
| Functional 성공률 | 15/15 (100%) | 15/15 (100%) |
| 라우팅 정확도 | 62/62 (100%) | 60/62 (96.8%) |
| 범위 밖 요청 거부율 | 100% | 100% |
| Goal p50 / p95 지연 | 4.68초 / 14.31초 | 4.13초 / 8.47초 |

> 이 수치는 공개 벤치마크나 제품 전체 정확도가 아니라, 프로젝트 내부 평가셋과 로컬 개발 환경에서 얻은 결과입니다. 반복 횟수와 발화 규모가 작으므로 운영 성능으로 일반화하지 않습니다.

[전체 Goal 평가 보고서](https://github.com/subeomsp/real-agent/blob/test/local-llm-evaluation/agent/docs/project-goal-evaluation-report.md) · [라우팅 리팩터링 벤치마크](docs/routing-refactor-benchmark.md)

### Failure Case — 규칙도 오분류기가 될 수 있었다

```text
[Input]
"이제부터 신한 부계좌에서 나가게 해줘"

[Expected]
기본 출금 계좌 설정 Workflow

[Legacy Actual]
"부계좌" 표현을 선가드가 과잉 포섭해 본인이체 Workflow로 확정

[Cause]
문장 전체 의도보다 계좌 Entity와 일부 동사를 먼저 판단한 결정론 규칙

[Improvement]
의미 판단은 Classifier·Verifier에 맡기고,
결정론 코드는 결과 결합·자동 교정 범위·HITL 전환만 담당
```

내부 20개 라우팅 평가셋에서 구형 구조는 모델별 overall 80 ~ 90%, 모호 발화 안전성 50 ~ 75%였고, 리팩터링 후 두 모델에서 해당 평가 지표가 100%로 개선됐습니다. 정확도를 얻는 대신 2회 LLM 호출로 지연이 증가해, 이후 모델 설정과 조건부 검증 생략을 별도 최적화 대상으로 다뤘습니다.

---

## 05. Scope & Learnings

### Team Project

팀은 Frontend, Backend Gateway, AI Agent, Mock Financial Service, DevSecOps 영역을 나누어 개발했습니다. 화면과 인증·세션, 금융 원장, 보안 검증, 관측·배포 환경을 포함한 서비스 전체는 팀 공동 결과물입니다.

- **원본 팀 저장소:** [siliincer/kdt-ai-2-hands-on-experience](https://github.com/siliincer/kdt-ai-2-hands-on-experience)
- **개인 저장소의 목적:** 본인 기여를 설명하고 후속 개선을 이어가기 위한 프로젝트 사본
- **협업 이력의 기준:** 원본 저장소의 Commit, Issue, Pull Request

### My Role — AI Agent 설계·구현 및 검증

제가 직접 담당한 핵심 범위는 다음과 같습니다.

- LangGraph 기반 Agent Runtime과 Manifest 기반 Workflow 실행 구조
- 자연어 Workflow 매칭, LLM Slot 추출, 규칙 기반 fallback과 다중 Provider 연동
- 계좌 선택·업무 선택·송금 승인·추가 인증의 HITL interrupt/resume 프로토콜
- Agent와 Backend의 책임 경계, Tool API, UI Payload, Webhook 계약 설계
- Classifier·Verifier·Resolution 구조로 라우팅 리팩터링 및 모호성 HITL 처리
- Goal 기반 평가 하니스, 안전 게이트, 라우팅 데이터셋, Vertex/Ollama 비교
- Agent 테스트베드·계약 테스트·데모 시나리오·팀 인계 문서
- 초기 Frontend 채팅 Hook과 Backend Agent Proxy 연결 지원

대표 협업 이력은 원본 팀 저장소의 [PR #28](https://github.com/siliincer/kdt-ai-2-hands-on-experience/pull/28), [PR #32](https://github.com/siliincer/kdt-ai-2-hands-on-experience/pull/32), [PR #35](https://github.com/siliincer/kdt-ai-2-hands-on-experience/pull/35), [PR #37](https://github.com/siliincer/kdt-ai-2-hands-on-experience/pull/37), [PR #43](https://github.com/siliincer/kdt-ai-2-hands-on-experience/pull/43)에서 확인할 수 있습니다.

### Built / Mocked / Not Production-ready

| 구분 | 범위 |
|---|---|
| Built | 자연어 금융 Workflow, HITL, 계약 기반 Tool 호출, 가드레일, 평가·테스트, FE/BE 연동 |
| Mocked | Fake Money 원장, 데모 계좌·수취인, 일부 인증·정책 응답 |
| Not Production-ready | 실제 은행 API, 영속 Agent Checkpoint, 다중 인스턴스 복구, 대규모 사용자 평가, 운영 모델 모니터링 |

### Limitations & Production Considerations

- 내부 평가 발화와 3회 반복만으로 실제 사용자 표현 분포를 대표할 수 없습니다.
- PoC의 Agent 상태는 일부 실행 경로에서 메모리 기반이므로 재시작·다중 인스턴스 복구가 제한됩니다.
- 운영 전에는 실제 Backend·원장과 연결한 잔액 delta, 거래 생성, 감사 로그 검증이 필요합니다.
- 인증·인가, 개인정보 Redaction, 멱등성, Audit Log, 모델 버전·비용·지연 모니터링을 배포 게이트와 연결해야 합니다.
- LLM 장애와 Provider별 Structured Output 차이에 대한 회귀 평가를 CI에서 반복해야 합니다.

### Learnings

> 금융 Agent의 핵심은 더 많이 추측하게 만드는 것이 아니라, 언제 자동화하고 언제 멈추며 무엇을 Backend와 사용자에게 다시 확인할지 경계를 설계하는 일이었습니다.

결정론적 규칙도 자연어 의미를 판단하기 시작하면 확신을 가진 오분류기가 될 수 있었습니다. 이후 규칙은 의미 추론이 아니라 출력 검증과 안전 정책을 담당하게 하고, 불확실성은 실패로 숨기거나 강제 확정하지 않고 HITL 상태로 모델링했습니다.

---

## Demo

발표 흐름과 화면·아키텍처·Workflow 설명은 [Real-Agent 최종 발표자료](docs/Real-Agent-최종발표.pdf)에서 확인할 수 있습니다. 이 발표자료는 팀 프로젝트 결과를 바탕으로 제가 직접 제작한 장표입니다.

가장 짧은 데모는 타인송금 3턴입니다.

```text
"김철수에게 5만원 보내줘"
→ 수취인·계좌·금액 확인
→ 송금 승인 요청

"송금하기"
→ 추가 인증 요청

"인증완료"
→ Backend 실행 후 거래 결과 반환
```

실행 결과가 포함된 테스트베드 노트북:

1. [잔액조회](agent/notebooks/testbed/01_balance_inquiry_testbed.ipynb)
2. [본인이체](agent/notebooks/testbed/02_internal_transfer_testbed.ipynb)
3. [타인송금](agent/notebooks/testbed/03_external_transfer_testbed.ipynb)

---

## Repository

```text
.
├── frontend/                 # React 기반 금융·Agent UI
├── backend/                  # 인증·세션·금융 정책·Agent Gateway
├── agent/                    # LangGraph Runtime, Workflow, Guardrail
├── mock-financial-service/   # Fake Money 원장과 금융 API
├── security/redteam/         # LLM 기반 보안 회귀 검증
├── observability/            # OpenTelemetry, Tempo, Prometheus, Grafana
├── docs/                     # 개발·배포·보안·검증 문서
└── docker-compose.yml
```

상세 내용은 [Agent 개요](agent/README.md), [Agent 통합 문서](agent/docs/README.md), [로컬 개발 문서](docs/local-development.md)를 참고하세요.

---

## Run Locally

요구사항: Python 3.11, uv, Docker 선택 사항

```bash
git clone https://github.com/subeomsp/real-agent.git
cd real-agent
cp .env.example .env
uv sync --all-groups
```

Agent 단독 실행:

```bash
uv run uvicorn agent.main:app --host 0.0.0.0 --port 8001
```

Agent 검증:

```bash
cd agent
uv run python scripts/export_workflow_contracts.py --check
uv run pytest
```

Docker Compose 실행:

```bash
docker compose --profile agent up -d --build
```

실제 API Key와 비밀번호는 커밋하지 않습니다. 환경변수와 서비스별 실행 조건은 [.env.example](.env.example), [Agent 개요](agent/README.md), [로컬 개발 문서](docs/local-development.md)를 확인하세요.

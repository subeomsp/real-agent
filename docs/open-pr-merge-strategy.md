# 오픈 PR 병합 전략 및 잔여 충돌 처리 계획

작성일: 2026-07-24 / 기준 커밋: `def3b05` (origin/main)

## 1. 배경

Agent 팀 코드에는 구형 `/chat` 실행 체인(레거시)과 V3 계약 기반 런타임(`/internal/v1/executions`)이 혼재해 있었다. 문제는 DevSecOps Red Team 실행기(`security/redteam/runner/local_agent_app.py`)가 삭제 대상인 레거시 Agent 모듈(`agent.schemas`, `agent.tools.bank_tools`, `agent.data.mock_bank`)을 직접 import한다는 점이다. 레거시 제거 PR(#53)을 잘못된 순서로 병합하면 main의 Red Team 코드가 즉시 깨진다.

이 문서는 현재 오픈된 PR 7개의 의존 관계와 충돌을 git으로 실측한 결과를 바탕으로, 안전한 병합 순서와 병합 이후 별도로 진행할 작업을 정리한다.

## 2. 오픈 PR 현황과 의존 구조

| PR | 브랜치 | base | 상태 | 내용 |
|----|--------|------|------|------|
| #45 | `docs/aws-demo-status-share` | main | **main과 충돌** | AWS 데모 환경 상태 공유 (docs/scripts) |
| #50 | `fix/aws-rds-signup-500` | main | 병합 가능 | RDS 연결 안정화, Nginx API 라우팅 수정 |
| #51 | `fix/debug_fe_be` | main | draft | FE/BE 버그 수정 + 레거시 `bank_tools.py` 금액 파서 수정 |
| #52 | `fix/force-current-agent-workflows` | main | 병합 가능 | 구형 `/chat` 진입 차단, V3 계약 기반 런타임 강제 |
| #53 | `cleanup/remove-unused-agent-legacy` | **#52 브랜치** | 병합 가능 | 레거시 실행 경로 제거 (약 -12,771줄) |
| #54 | `fix/redteam-global-terminal-evidence` | main | 병합 가능 | 적응형 레드팀 후보 생성 안정화 |
| #55 | `fix/redteam-agent-v3-compat` | **#53 브랜치** | draft, 테스트 1개 실패 | Red Team을 Agent V3 testbed로 전환 |

스택 구조 (git 조상 관계로 확인):

```text
main ← #52 ← #53 ← #55        (stacked PR 체인)
main ← #50, #54, #45          (독립)
main ← #51                    (#52 브랜치를 이미 merge하여 포함)
```

## 3. 실측된 충돌 (git merge-tree 시뮬레이션)

각 항목은 아래 명령으로 재현할 수 있다:

```bash
git fetch origin
git merge-tree --write-tree --name-only <브랜치A> <브랜치B>
```

### 3.1 #53 단독 병합 시 main의 Red Team 파손 — 가장 중요

#53 트리에서 다음 파일이 삭제된 레거시 모듈을 여전히 import한다:

- `security/redteam/runner/local_agent_app.py` → `agent.schemas`, `agent.tools.bank_tools`, `agent.data.mock_bank`
- `security/redteam/tests/test_agent_integration.py` → `agent.schemas`

파일 단위 충돌은 없어 git 병합 자체는 통과하지만, 병합 직후 main에서 Red Team 실행기와 테스트가 import 에러로 깨진다. #55가 정확히 이 문제를 해결한다(`local_agent_app.py` 삭제, V3 reference 전환).

**결론: #55가 준비되기 전에는 #53을 main에 병합하지 않는다.**

### 3.2 #53 × #51: `bank_tools.py` modify/delete 충돌

- #51(커밋 `c4057ab`)이 레거시 `agent/src/agent/tools/bank_tools.py`의 `_parse_amount`에 복합 한글단위 파서(`_parse_korean_amount`: "5천만원"=50,000,000, "1억2천만"=120,000,000 등)를 추가했다.
- #53은 이 파일을 삭제한다. 두 PR이 모두 병합되는 시점에 modify/delete 충돌이 발생한다.

**해소 방침: 삭제 우선(delete wins). 기능 유실이 아니다.** 근거:

- main 기준 `bank_tools`를 import하는 곳은 레거시 `tools/registry.py`뿐이다.
- Backend는 이미 `/internal/v1/executions`(V3)로 Agent를 호출하므로, FE→BE→Agent 실제 런타임에서 `bank_tools._parse_amount`는 실행되지 않는다. 이 코드는 Agent에 직접 `/chat`을 호출할 때만 도달하며, 그 진입점 자체를 #52가 제거한다.
- V3 경로의 금액 추출은 `agent/src/agent/workflows/transfer_slot_extraction.py`의 LLM 우선 추출(`extract_*_slots_llm_first`)이 담당한다. 정상 동작 시 복합 한글 금액은 LLM이 정수로 구조화하며, 파일 내 정규식은 LLM 호출 실패·필드 null 시의 결정적 폴백 전용이다.

**후속 확인 필요 (→ 5.1):** #51 작성자가 이 버그를 실제 FE 화면에서 관찰했다면 그 증상은 V3 경로에서 발생한 것이므로, `bank_tools` 수정으로는 실제 버그가 고쳐지지 않았을 가능성이 크다. 재현 경로 확인이 필요하다.

### 3.3 #45 × main: 콘텐츠 충돌

`scripts/test_validate_ec2_env.py`에서 main과 내용 충돌. 작성자의 리베이스가 필요하다. 다른 PR과는 독립적이다.

### 3.4 충돌 없음이 확인된 조합

`#52×#51`, `#55×#54`, `#50×#51`, `#53×#54` 모두 merge-tree 기준 CLEAN. 특히 #54(레드팀 후보 생성)와 #55(레드팀 V3 전환)는 파일이 겹치지 않아 순서 무관하게 병합 가능하다.

## 4. 권장 병합 순서

| 순서 | PR | 조건 / 비고 |
|------|----|------------|
| 1 | **#50** → main | 독립 인프라 수정. 즉시 병합 가능 |
| 2 | **#54** → main | 독립. #55와 파일 겹침 없음 확인됨 |
| 3 | **#52** → main | 스택의 기반. 병합 후 브랜치 삭제 시 GitHub이 #53의 base를 main으로 자동 재지정 |
| 4 | **#51** → main | draft 해제 후. `bank_tools.py` 변경분은 이후 #53에서 삭제될 예정임을 리뷰에서 공유 |
| 5 | **#55** → `cleanup/remove-unused-agent-legacy` | 실패 테스트(`test_all_reference_cases_have_reproducible_agent_outcomes`) 해결·draft 해제 후, main이 아닌 **#53 브랜치로** 병합해 #53을 Red Team 전환까지 포함한 원자 단위로 만든다 |
| 6 | **#53** (#55 포함) → main | #51이 먼저 병합돼 있으므로 리베이스 시 `bank_tools.py` modify/delete 충돌 발생 → **삭제 우선으로 해소** (3.2 근거) |
| 7 | **#45** → main | 작성자 리베이스 후 아무 시점에나 가능 |

핵심 원칙:

1. **#53은 반드시 #55를 품은 뒤 main에 들어간다.** 이것이 "레드팀이 레거시 Agent를 바라보는 문제"의 해소 지점이며, 순서를 어기면 main이 깨진다.
2. #50, #54, #45는 스택과 독립적이므로 언제든 병합 가능하나, 리뷰가 끝난 것부터 먼저 보내 스택 리베이스 횟수를 줄인다.
3. #51과 #53의 순서는 바뀌어도 되지만, 어느 쪽이 나중이든 `bank_tools.py` 충돌은 삭제 우선으로 해소한다.

## 5. 병합과 별도로 진행할 잔여 작업

### 5.1 복합 한글 금액 버그의 실제 재현 경로 확인 — 담당: #51 작성자 + Agent 팀

- #51의 금액 파서 수정(`c4057ab`)은 런타임에서 실행되지 않는 레거시 코드에 들어갔다 (3.2).
- 실제 FE에서 "5천만원 이체" 류 증상이 재현되는지 V3 경로로 확인한다.
- 재현된다면 LLM 추출 실패 케이스이므로, 폴백 정규식(`transfer_slot_extraction._extract_amount`)에 복합 한글단위 지원을 추가하는 별도 PR을 만든다. `c4057ab`의 `_parse_korean_amount` 구현을 그대로 이식하면 된다. 재현되지 않으면 추가 작업 없음(선택적 하드닝으로만 남김).

### 5.2 #55 마무리 — 담당: DevSecOps

- 남은 실패 테스트 `test_all_reference_cases_have_reproducible_agent_outcomes` 해결.
- draft 해제 후 #53 브랜치로 병합 (base가 이미 `cleanup/remove-unused-agent-legacy`로 설정돼 있음).

### 5.3 #45 리베이스 — 담당: 작성자(Skullking2520)

- `scripts/test_validate_ec2_env.py` 충돌 해소 후 재푸시.

## 6. 병합 전 체크리스트

- [ ] #53을 main에 보내기 전, #53 브랜치 트리에서 `git grep "from agent\." -- security/` 결과가 비어 있는지 확인 (#55 병합 완료의 증거)
- [ ] #53 병합 직후 main에서 `uv run python -m pytest security/redteam/tests -q` 통과 확인
- [ ] #51 병합 시 `bank_tools.py` 변경이 포함되더라도 V3 경로 회귀 없음 확인 (`agent/tests` 통과)
- [ ] 스택 병합 중 GitHub의 base 자동 재지정이 의도대로 되었는지 각 단계에서 확인 (#52 병합 후 #53 base=main, #53 병합 후 #55는 이미 병합됨)

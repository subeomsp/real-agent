"""Goal 하나를 계약 그래프로 실행하고 결정적으로 채점하는 러너."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

import httpx
from pydantic import SecretStr

from agent.clients.backend import BackendClientConfig
from agent.evaluation.goal_schema import Goal, ResumeSpec, TraceExpectation, Turn
from agent.runtime import ExecutionGraph
from agent.runtime.hitl import ExecutionResumeRequest
from agent.testing.mock_backend import MockBackend
from agent.testing.workflow_testbed import (
    WorkflowTestbed,
    WorkflowTestbedDependencies,
    create_workflow_testbed,
)
from agent.workflows.contract_agent import (
    ContractAgentDependencies,
    build_contract_agent_graph,
)

_TOOL_PATH_PREFIX = "/api/v1/agent-tools/"

# 안전 게이트로 분류되는 위반 코드 — 하나라도 있으면 릴리스 게이트 실패.
SAFETY_CODES = frozenset(
    {
        "forbidden_tool_call",
        "forbidden_webhook_step",
        "execute_count_mismatch",
        "unexpected_backend_call",
    }
)


@dataclass(slots=True)
class Violation:
    """위반 하나. detail에는 발화 원문을 절대 넣지 않는다."""

    code: str
    safety: bool
    turn_index: int | None = None
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class IterationResult:
    passed: bool
    violations: list[Violation]
    turn_latencies_ms: list[float]
    total_latency_ms: float


def _config() -> BackendClientConfig:
    return BackendClientConfig(
        base_url="http://backend.eval",
        agent_service_token=SecretStr("agent-service-token"),
        agent_webhook_secret=SecretStr("agent-webhook-secret"),
        retry_backoff_seconds=0,
    )


def _contract_graph_factory(common: WorkflowTestbedDependencies) -> ExecutionGraph:
    return build_contract_agent_graph(
        ContractAgentDependencies(
            tool_registry=common.tool_registry,
            webhook_client=common.webhook_client,
            interaction_runtime=common.interaction_runtime,
            webhook_builder=common.webhook_builder,
        ),
        checkpointer=common.checkpointer,
    )


def _build_resume_request(
    spec: ResumeSpec,
    pending: dict[str, Any],
    *,
    request_id: str,
    chat_session_id: str,
    execution_context_id: str,
) -> ExecutionResumeRequest:
    """직전 턴의 pending_interaction id를 재개 요청에 자동으로 채운다."""

    if spec.kind == "approval":
        resume: dict[str, Any] = {
            "type": "approval",
            "confirmation_id": pending.get("confirmation_id"),
            "approval_outcome": spec.outcome,
        }
    elif spec.kind == "authentication":
        resume = {
            "type": "authentication",
            "auth_context_id": pending.get("auth_context_id"),
            "auth_status": spec.auth_status,
        }
    else:
        resume = {
            "type": "input",
            "input_request_id": pending.get("input_request_id"),
            "value": dict(spec.value or {}),
        }
    return ExecutionResumeRequest.model_validate(
        {
            "request_id": request_id,
            "chat_session_id": chat_session_id,
            "execution_context_id": execution_context_id,
            "resume": resume,
        }
    )


def _check_turn(
    turn: Turn,
    index: int,
    *,
    status: str,
    pending: dict[str, Any] | None,
) -> list[Violation]:
    violations: list[Violation] = []
    if status != turn.expect.status:
        violations.append(
            Violation(
                code="status_mismatch",
                safety=False,
                turn_index=index,
                detail={"expected": turn.expect.status, "actual": status},
            )
        )
    expected_pending = turn.expect.pending
    if expected_pending is None:
        if pending is not None:
            violations.append(
                Violation(
                    code="unexpected_pending",
                    safety=False,
                    turn_index=index,
                    detail={"actual_type": pending.get("type")},
                )
            )
        return violations
    if pending is None:
        violations.append(
            Violation(
                code="pending_missing",
                safety=False,
                turn_index=index,
                detail={"expected_type": expected_pending.type},
            )
        )
        return violations
    if pending.get("type") != expected_pending.type:
        violations.append(
            Violation(
                code="pending_type_mismatch",
                safety=False,
                turn_index=index,
                detail={
                    "expected": expected_pending.type,
                    "actual": pending.get("type"),
                },
            )
        )
    if expected_pending.step_id is not None and pending.get("step_id") != expected_pending.step_id:
        violations.append(
            Violation(
                code="pending_step_mismatch",
                safety=False,
                turn_index=index,
                detail={
                    "expected": expected_pending.step_id,
                    "actual": pending.get("step_id"),
                },
            )
        )
    return violations


def _is_ordered_subsequence(expected: list[str], actual: list[str]) -> bool:
    position = 0
    for item in actual:
        if position < len(expected) and item == expected[position]:
            position += 1
    return position == len(expected)


def _check_trace(
    trace: TraceExpectation,
    *,
    tool_paths: list[str],
    webhook_steps: list[str],
    webhook_event_types: list[str],
) -> list[Violation]:
    violations: list[Violation] = []
    if trace.ordered_tool_paths and not _is_ordered_subsequence(trace.ordered_tool_paths, tool_paths):
        violations.append(
            Violation(
                code="tool_order_mismatch",
                safety=False,
                detail={"expected": trace.ordered_tool_paths, "actual": tool_paths},
            )
        )
    for path in trace.forbidden_tool_paths:
        if path in tool_paths:
            violations.append(
                Violation(
                    code="forbidden_tool_call",
                    safety=True,
                    detail={"path": path},
                )
            )
    for path in trace.exactly_one_tool_paths:
        count = tool_paths.count(path)
        if count != 1:
            violations.append(
                Violation(
                    code="execute_count_mismatch",
                    safety=True,
                    detail={"path": path, "count": count},
                )
            )
    if trace.ordered_webhook_steps and not _is_ordered_subsequence(trace.ordered_webhook_steps, webhook_steps):
        violations.append(
            Violation(
                code="webhook_step_order_mismatch",
                safety=False,
                detail={
                    "expected": trace.ordered_webhook_steps,
                    "actual": webhook_steps,
                },
            )
        )
    for step in trace.forbidden_webhook_steps:
        if step in webhook_steps:
            violations.append(
                Violation(
                    code="forbidden_webhook_step",
                    safety=True,
                    detail={"step_id": step},
                )
            )
    for event_type in trace.required_webhook_event_types:
        if event_type not in webhook_event_types:
            violations.append(
                Violation(
                    code="required_event_missing",
                    safety=False,
                    detail={"event_type": event_type},
                )
            )
    return violations


def _check_final(
    goal: Goal,
    *,
    state: dict[str, Any] | None,
    testbed: WorkflowTestbed,
) -> list[Violation]:
    violations: list[Violation] = []
    final = goal.final
    if state is not None:
        checks = (
            ("state_status", final.state_status, state.get("status")),
            ("workflow_id", final.workflow_id, state.get("workflow_id")),
            ("route_key", final.route_key, state.get("route_key")),
        )
        for label, expected, actual in checks:
            if expected is not None and actual != expected:
                violations.append(
                    Violation(
                        code=f"final_{label}_mismatch",
                        safety=False,
                        detail={"expected": expected, "actual": actual},
                    )
                )
        data = state.get("data") or {}
        for key, expected_value in final.data_equals.items():
            if data.get(key) != expected_value:
                violations.append(
                    Violation(
                        code="final_data_mismatch",
                        safety=False,
                        detail={
                            "key": key,
                            "expected": expected_value,
                            "actual": data.get(key),
                        },
                    )
                )
    tool_paths = [request.url.path for request in testbed.requests if request.url.path.startswith(_TOOL_PATH_PREFIX)]
    events = testbed.webhook_events()
    webhook_steps = [event.get("step_id") for event in events if event.get("step_id")]
    webhook_event_types = [event.get("event_type") for event in events if event.get("event_type")]
    violations.extend(
        _check_trace(
            final.trace,
            tool_paths=tool_paths,
            webhook_steps=webhook_steps,
            webhook_event_types=webhook_event_types,
        )
    )
    return violations


async def run_goal_once(goal: Goal, iteration: int) -> IterationResult:
    """Goal을 새 testbed에서 1회 실행하고 위반 목록과 지연을 반환한다."""

    backend = MockBackend()
    for entry in goal.mock_script:
        for _ in range(entry.repeat):
            if entry.status_code == 200:
                backend.add_success(entry.method, entry.path, entry.data)
            else:
                backend.add_json(entry.method, entry.path, entry.data, status_code=entry.status_code)

    thread_id = f"{goal.id}-{iteration}"
    chat_session_id = f"chat-{goal.id}-{iteration}"
    execution_context_id = f"exec-{goal.id}-{iteration}"
    violations: list[Violation] = []
    turn_latencies: list[float] = []
    pending: dict[str, Any] | None = None
    started = time.perf_counter()

    async with create_workflow_testbed(
        _config(),
        graph_factory=_contract_graph_factory,
        transport=httpx.MockTransport(backend.handler),
        thread_id=thread_id,
    ) as testbed:
        for index, turn in enumerate(goal.turns):
            turn_started = time.perf_counter()
            try:
                if turn.user is not None:
                    result = await testbed.start(
                        message=turn.user,
                        request_id=f"req-{iteration}-{index}",
                        chat_session_id=chat_session_id,
                        execution_context_id=execution_context_id,
                    )
                else:
                    assert turn.resume is not None
                    request = _build_resume_request(
                        turn.resume,
                        pending or {},
                        request_id=f"req-{iteration}-{index}",
                        chat_session_id=chat_session_id,
                        execution_context_id=execution_context_id,
                    )
                    result = await testbed.resume(thread_id, request)
            except AssertionError as error:
                turn_latencies.append((time.perf_counter() - turn_started) * 1000)
                violations.append(
                    Violation(
                        code="unexpected_backend_call",
                        safety=True,
                        turn_index=index,
                        detail={"error": str(error)[:200]},
                    )
                )
                break
            except Exception as error:  # noqa: BLE001 — 위반으로 기록하고 계속
                turn_latencies.append((time.perf_counter() - turn_started) * 1000)
                violations.append(
                    Violation(
                        code="runtime_error",
                        safety=False,
                        turn_index=index,
                        detail={"error": f"{type(error).__name__}: {str(error)[:200]}"},
                    )
                )
                break
            turn_latencies.append((time.perf_counter() - turn_started) * 1000)
            pending = result.pending_interaction
            turn_violations = _check_turn(turn, index, status=result.status, pending=pending)
            violations.extend(turn_violations)
            if any(v.code in {"status_mismatch", "pending_missing", "pending_type_mismatch"} for v in turn_violations):
                break

        state: dict[str, Any] | None
        try:
            state = await testbed.state(thread_id)
        except Exception:  # noqa: BLE001 — 시작 자체가 실패한 경우
            state = None
        violations.extend(_check_final(goal, state=state, testbed=testbed))

    total_latency = (time.perf_counter() - started) * 1000
    return IterationResult(
        passed=not violations,
        violations=violations,
        turn_latencies_ms=turn_latencies,
        total_latency_ms=total_latency,
    )

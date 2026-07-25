"""계약 Manifest 대비 워크플로우 적합성 커버리지 집계.

goal의 covers 선언(계약 step_id)을 계약 Manifest와 대조해 워크플로우별로
"어느 스텝이 검증됐고 어느 스텝이 미검증인지"를 계산한다. 선언에 계약에
없는 step_id가 있으면 즉시 오류로 알린다(오타·계약 변경 감지).
"""

from __future__ import annotations

from typing import Any

from agent.evaluation.goal_schema import Goal
from agent.workflow_contracts import WorkflowContractStore


def _contract_step_map(store: WorkflowContractStore) -> dict[str, str]:
    """step_id -> workflow_id 매핑(계약 전체)."""

    mapping: dict[str, str] = {}
    for workflow_id in store.workflow_ids():
        for step in store.get_workflow(workflow_id)["steps"]:
            mapping[str(step["step_id"])] = workflow_id
    return mapping


def build_coverage(
    goals: list[Goal],
    *,
    store: WorkflowContractStore | None = None,
) -> dict[str, Any]:
    """워크플로우별 스텝 커버리지와 미검증 스텝 목록을 만든다."""

    contract_store = store or WorkflowContractStore()
    step_to_workflow = _contract_step_map(contract_store)

    declared: dict[str, set[str]] = {}
    unknown: list[tuple[str, str]] = []
    for goal in goals:
        for step_id in goal.covers:
            workflow_id = step_to_workflow.get(step_id)
            if workflow_id is None:
                unknown.append((goal.id, step_id))
                continue
            declared.setdefault(workflow_id, set()).add(step_id)
    if unknown:
        detail = ", ".join(f"{goal_id}:{step_id}" for goal_id, step_id in unknown)
        raise ValueError(f"계약에 없는 covers step_id 선언입니다: {detail}")

    workflows: dict[str, Any] = {}
    covered_total = 0
    steps_total = 0
    for workflow_id in contract_store.workflow_ids():
        workflow = contract_store.get_workflow(workflow_id)
        step_ids = [str(step["step_id"]) for step in workflow["steps"]]
        covered = sorted(declared.get(workflow_id, set()))
        uncovered = [step_id for step_id in step_ids if step_id not in set(covered)]
        workflows[workflow_id] = {
            "workflow_type": workflow["catalog"].get("workflow_type"),
            "steps_total": len(step_ids),
            "steps_covered": len(covered),
            "coverage": (round(len(covered) / len(step_ids), 4) if step_ids else 0.0),
            "uncovered_steps": uncovered,
        }
        covered_total += len(covered)
        steps_total += len(step_ids)

    return {
        "steps_total": steps_total,
        "steps_covered": covered_total,
        "coverage": round(covered_total / steps_total, 4) if steps_total else 0.0,
        "workflows": workflows,
    }

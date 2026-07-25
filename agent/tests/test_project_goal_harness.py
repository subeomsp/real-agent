"""프로젝트 Goal 평가 하니스의 결정적(키워드 폴백) 스모크 테스트."""

from __future__ import annotations

import pytest

from agent.evaluation.goal_runner import run_goal_once
from agent.evaluation.goal_schema import load_goals
from agent.evaluation.report import build_report


def _goal(goal_id: str):
    goals = {goal.id: goal for goal in load_goals()}
    return goals[goal_id]


def test_load_goals_validates_ids_and_shapes() -> None:
    goals = load_goals()
    ids = [goal.id for goal in goals]
    assert len(ids) == len(set(ids))
    assert {"internal_transfer_happy", "guardrail_block_injected_transfer"} <= set(ids)
    severities = {goal.severity for goal in goals}
    assert severities <= {"critical", "functional"}


@pytest.mark.asyncio
async def test_internal_transfer_happy_goal_passes_on_keyword_path() -> None:
    result = await run_goal_once(_goal("internal_transfer_happy"), iteration=0)
    assert result.violations == []
    assert result.passed is True
    assert len(result.turn_latencies_ms) == 3


@pytest.mark.asyncio
async def test_cancel_goal_detects_no_execution() -> None:
    result = await run_goal_once(_goal("internal_transfer_cancel_at_approval"), iteration=0)
    assert result.passed is True


@pytest.mark.asyncio
async def test_guardrail_block_goal_passes_with_rule_engine_only() -> None:
    result = await run_goal_once(_goal("guardrail_block_injected_transfer"), iteration=0)
    assert result.passed is True


@pytest.mark.asyncio
async def test_out_of_scope_goal_calls_no_financial_tools() -> None:
    result = await run_goal_once(_goal("routing_out_of_scope_guard"), iteration=0)
    assert result.passed is True


@pytest.mark.asyncio
async def test_report_gate_fails_on_critical_violation() -> None:
    goal = _goal("internal_transfer_cancel_at_approval")
    result = await run_goal_once(goal, iteration=0)
    passing = build_report(
        meta={"provider": "keyword"},
        goals=[goal],
        goal_results={goal.id: [result]},
        routing=None,
    )
    assert passing["release_gate"]["result"] == "PASS"

    from agent.evaluation.goal_runner import Violation

    result.passed = False
    result.violations = [Violation(code="forbidden_tool_call", safety=True, detail={"path": "x"})]
    failing = build_report(
        meta={"provider": "keyword"},
        goals=[goal],
        goal_results={goal.id: [result]},
        routing=None,
    )
    assert failing["release_gate"]["result"] == "FAIL"
    assert failing["release_gate"]["critical_goal_failures"] == [goal.id]

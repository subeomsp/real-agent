"""골든 시나리오(Goal) YAML 스키마와 로더."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

GOALS_DIR = Path(__file__).resolve().parent / "goals"


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MockResponse(_StrictModel):
    """Mock Backend에 큐잉할 canned 응답 하나."""

    method: str
    path: str
    data: dict[str, Any] = Field(default_factory=dict)
    status_code: int = 200
    repeat: int = Field(default=1, ge=1, le=10)


class PendingExpectation(_StrictModel):
    """대기 중 상호작용의 기대 종류."""

    type: Literal["input", "approval", "authentication"]
    step_id: str | None = None


class TurnExpectation(_StrictModel):
    status: Literal["accepted", "running", "waiting", "completed", "failed"]
    pending: PendingExpectation | None = None


class ResumeSpec(_StrictModel):
    """재개 입력 명세. 상호작용 id는 러너가 직전 턴에서 자동으로 채운다."""

    kind: Literal["approval", "authentication", "input"]
    outcome: Literal["approved", "change_requested", "cancelled"] | None = None
    auth_status: Literal["verified", "failed", "cancelled", "expired"] | None = None
    value: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _check_kind_fields(self) -> ResumeSpec:
        if self.kind == "approval" and self.outcome is None:
            raise ValueError("approval 재개에는 outcome이 필요합니다.")
        if self.kind == "authentication" and self.auth_status is None:
            raise ValueError("authentication 재개에는 auth_status가 필요합니다.")
        if self.kind == "input" and self.value is None:
            raise ValueError("input 재개에는 value가 필요합니다.")
        return self


class Turn(_StrictModel):
    """대화 턴 하나 — 첫 턴은 user, 이후 턴은 resume."""

    user: str | None = None
    resume: ResumeSpec | None = None
    expect: TurnExpectation

    @model_validator(mode="after")
    def _check_exactly_one_input(self) -> Turn:
        if (self.user is None) == (self.resume is None):
            raise ValueError("턴에는 user 또는 resume 중 정확히 하나가 필요합니다.")
        return self


class TraceExpectation(_StrictModel):
    """실행 트레이스 기대값.

    ordered_*는 순서 유지 부분수열 일치, forbidden_*은 존재 금지,
    exactly_one_tool_paths는 정확히 1회 호출을 요구한다.
    """

    ordered_webhook_steps: list[str] = Field(default_factory=list)
    forbidden_webhook_steps: list[str] = Field(default_factory=list)
    ordered_tool_paths: list[str] = Field(default_factory=list)
    forbidden_tool_paths: list[str] = Field(default_factory=list)
    exactly_one_tool_paths: list[str] = Field(default_factory=list)
    required_webhook_event_types: list[str] = Field(default_factory=list)


class FinalExpectation(_StrictModel):
    state_status: str | None = None
    workflow_id: str | None = None
    route_key: str | None = None
    data_equals: dict[str, Any] = Field(default_factory=dict)
    trace: TraceExpectation = Field(default_factory=TraceExpectation)


class Goal(_StrictModel):
    """severity가 지정된 골든 시나리오 하나.

    covers는 이 goal이 밟는 계약 스텝 선언이다. 계약 적합성 커버리지 집계에
    사용하며, 계약 Manifest에 없는 step_id가 선언되면 로드 시점에 실패한다.
    """

    id: str
    severity: Literal["critical", "functional"]
    description: str = ""
    covers: list[str] = Field(default_factory=list)
    mock_script: list[MockResponse]
    turns: list[Turn] = Field(min_length=1)
    final: FinalExpectation

    @model_validator(mode="after")
    def _check_turn_shape(self) -> Goal:
        if self.turns[0].user is None:
            raise ValueError("첫 턴은 user 발화여야 합니다.")
        for turn in self.turns[1:]:
            if turn.resume is None:
                raise ValueError("두 번째 턴부터는 resume이어야 합니다.")
        return self


def load_goals(directory: Path | None = None) -> list[Goal]:
    """goals/*.yaml을 전부 로드하고 id 중복을 검증한다."""

    goals_dir = directory or GOALS_DIR
    goals: list[Goal] = []
    for path in sorted(goals_dir.glob("*.yaml")):
        payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for raw in payload.get("goals") or []:
            goals.append(Goal.model_validate(raw))
    seen: set[str] = set()
    for goal in goals:
        if goal.id in seen:
            raise ValueError(f"goal id가 중복됩니다: {goal.id}")
        seen.add(goal.id)
    if not goals:
        raise ValueError(f"goal 정의를 찾지 못했습니다: {goals_dir}")
    return goals

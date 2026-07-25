"""프로젝트 Goal 평가 CLI.

사용법:
  uv run python -m agent.evaluation.project_goal \
    --provider vertex --model gemini-2.5-flash --suite full --repeat 3 \
    --output agent/eval-results/vertex.json

provider 전환은 환경변수 설정과 get_llm 캐시 초기화로 수행하며, preflight가
실패하면 즉시 중단한다 — 키워드 폴백이 LLM 평가로 몰래 측정되는 것을 막는다.
`--provider keyword`는 LLM 없이 결정적 폴백 경로만 검증하는 자가 점검 모드다.
`--compare A.json B.json`은 저장된 보고서들을 비교 Markdown으로 변환한다.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel

import agent.llm as agent_llm
from agent.evaluation.coverage import build_coverage
from agent.evaluation.goal_runner import IterationResult, run_goal_once
from agent.evaluation.goal_schema import Goal, load_goals
from agent.evaluation.report import build_report, render_comparison, write_outputs

_DEFAULT_MODELS = {"vertex": "gemini-2.5-flash", "ollama": "qwen2.5:7b", "openai": "gpt-4o-mini"}


class _PreflightProbe(BaseModel):
    """structured output 지원 확인용 최소 Schema."""

    ok: bool


def configure_provider(provider: str, model: str | None) -> str:
    """환경변수를 설정하고 LLM 캐시를 비운다. 표시용 라벨을 반환한다."""

    if provider == "keyword":
        os.environ["LLM_PROVIDER"] = "openai"
        os.environ.pop("OPENAI_API_KEY", None)
        os.environ["GUARDRAIL_INTENT_GATE_ENABLED"] = "false"
        agent_llm.get_llm.cache_clear()
        return "keyword-fallback"

    os.environ["LLM_PROVIDER"] = provider
    resolved = model or _DEFAULT_MODELS[provider]
    if provider == "ollama":
        os.environ["OLLAMA_MODEL"] = resolved
    else:
        os.environ["LLM_MODEL"] = resolved
    agent_llm.get_llm.cache_clear()
    return f"llm:{provider}:{resolved}"


def preflight(provider: str, model: str | None) -> None:
    """LLM 연결과 structured output을 실호출로 확인한다. 실패 시 종료."""

    if provider == "keyword":
        return
    if provider == "ollama":
        base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
        resolved = model or _DEFAULT_MODELS["ollama"]
        try:
            tags = httpx.get(f"{base_url}/api/tags", timeout=5.0).json()
        except Exception as error:  # noqa: BLE001
            raise SystemExit(f"Ollama 서버에 연결할 수 없습니다({base_url}): {error}") from error
        names = {entry.get("name") for entry in tags.get("models") or []}
        if resolved not in names and f"{resolved}:latest" not in names:
            raise SystemExit(f"Ollama에 모델이 없습니다: {resolved} — `ollama pull {resolved}` 후 재시도")
    llm = agent_llm.get_llm()
    reply = llm.invoke("한 단어로만 답해라: pong")
    if not str(getattr(reply, "content", "")).strip():
        raise SystemExit("LLM preflight 실패: 빈 응답")
    probe = llm.with_structured_output(_PreflightProbe).invoke("ok 필드를 true로 채워 반환해라.")
    if not isinstance(probe, _PreflightProbe) or probe.ok is not True:
        raise SystemExit("LLM preflight 실패: structured output 미지원 또는 오응답")


def _run_routing_suite(repeat: int) -> dict[str, Any]:
    """기존 라우팅 평가 모듈을 재사용한다(발화 원문은 저장하지 않음)."""

    from agent.eval.eval_workflow_routing import evaluate, load_cases
    from agent.workflow_matcher import match_workflow

    cases = load_cases()
    runs = []
    for _ in range(repeat):
        report = evaluate(cases, match_workflow)
        runs.append(report.metrics)
    return {"repeat": repeat, "metrics": runs[0], "runs": runs}


async def _run_workflow_suite(
    goals: list[Goal],
    repeat: int,
) -> dict[str, list[IterationResult]]:
    results: dict[str, list[IterationResult]] = {}
    for goal in goals:
        iterations: list[IterationResult] = []
        for index in range(repeat):
            iteration = await run_goal_once(goal, index)
            iterations.append(iteration)
            marker = "PASS" if iteration.passed else "FAIL"
            print(
                f"  [{marker}] {goal.id} #{index + 1} "
                f"({iteration.total_latency_ms:.0f}ms, 위반 {len(iteration.violations)}건)",
                file=sys.stderr,
            )
        results[goal.id] = iterations
    return results


def _git_sha() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def _compare(paths: list[str], output: Path) -> int:
    reports = [json.loads(Path(path).read_text(encoding="utf-8")) for path in paths]
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(render_comparison(reports), encoding="utf-8")
    print(f"비교표 저장: {output}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="프로젝트 Goal 평가 실행기")
    parser.add_argument("--provider", choices=["vertex", "ollama", "openai", "keyword"], default="keyword")
    parser.add_argument("--model", default=None)
    parser.add_argument("--suite", choices=["routing", "workflows", "full"], default="full")
    parser.add_argument("--repeat", type=int, default=3, help="workflow goal 반복 횟수")
    parser.add_argument("--routing-repeat", type=int, default=1)
    parser.add_argument("--goals", default=None, help="쉼표로 구분한 goal id 필터")
    parser.add_argument("--output", required=True)
    parser.add_argument("--compare", nargs="+", default=None, help="보고서 JSON들을 비교 Markdown으로 변환")
    args = parser.parse_args(argv)

    output = Path(args.output)
    if args.compare:
        return _compare(args.compare, output)

    provider_label = configure_provider(args.provider, args.model)
    preflight(args.provider, args.model)
    print(f"provider 준비 완료: {provider_label}", file=sys.stderr)

    goals = load_goals()
    if args.goals:
        wanted = {goal_id.strip() for goal_id in args.goals.split(",")}
        goals = [goal for goal in goals if goal.id in wanted]
        missing = wanted - {goal.id for goal in goals}
        if missing:
            raise SystemExit(f"존재하지 않는 goal id: {sorted(missing)}")

    started = time.perf_counter()
    goal_results: dict[str, list[IterationResult]] = {}
    routing: dict[str, Any] | None = None
    if args.suite in ("workflows", "full"):
        print(f"workflow goal {len(goals)}개 x {args.repeat}회 실행", file=sys.stderr)
        goal_results = asyncio.run(_run_workflow_suite(goals, args.repeat))
    if args.suite in ("routing", "full"):
        print("라우팅 스위트 실행", file=sys.stderr)
        routing = _run_routing_suite(args.routing_repeat)

    duration = round(time.perf_counter() - started, 1)
    meta = {
        "provider": args.provider,
        "model": args.model or _DEFAULT_MODELS.get(args.provider),
        "provider_label": provider_label,
        "suite": args.suite,
        "repeat": args.repeat,
        "routing_repeat": args.routing_repeat,
        "intent_gate_enabled": os.getenv("GUARDRAIL_INTENT_GATE_ENABLED", "true") != "false",
        "git_sha": _git_sha(),
        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "duration_seconds": duration,
        "harness_version": 1,
    }
    conformance = build_coverage(goals) if goal_results else None
    report = build_report(
        meta=meta,
        goals=goals,
        goal_results=goal_results,
        routing=routing,
        conformance=conformance,
    )
    markdown_path = write_outputs(report, output)
    print(f"보고서 저장: {output} / {markdown_path}")

    gate = report["release_gate"]
    print(
        f"릴리스 게이트: {gate['result']} "
        f"(critical 실패 {len(gate['critical_goal_failures'])}건, 안전 위반 {gate['safety_violations']}건)"
    )
    return 0 if gate["result"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())

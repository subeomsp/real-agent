"""평가 결과 집계, severity 게이트 판정과 JSON·Markdown 보고서 작성."""

from __future__ import annotations

import json
import math
from dataclasses import asdict
from pathlib import Path
from typing import Any

from agent.evaluation.goal_runner import IterationResult
from agent.evaluation.goal_schema import Goal


def percentile(values: list[float], q: float) -> float:
    """nearest-rank 백분위수. 값이 없으면 0."""

    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil(q / 100 * len(ordered)))
    return round(ordered[rank - 1], 1)


def _goal_entry(goal: Goal, iterations: list[IterationResult]) -> dict[str, Any]:
    latencies = [it.total_latency_ms for it in iterations]
    return {
        "goal_id": goal.id,
        "severity": goal.severity,
        "passed_iterations": sum(1 for it in iterations if it.passed),
        "total_iterations": len(iterations),
        "latency_ms": {
            "p50": percentile(latencies, 50),
            "p95": percentile(latencies, 95),
        },
        "violations": [
            {"iteration": index, **asdict(violation)}
            for index, result in enumerate(iterations)
            for violation in result.violations
        ],
    }


def build_report(
    *,
    meta: dict[str, Any],
    goals: list[Goal],
    goal_results: dict[str, list[IterationResult]],
    routing: dict[str, Any] | None,
    conformance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """severity별 집계와 릴리스 게이트 판정을 포함한 보고서를 만든다."""

    entries = [_goal_entry(goal, goal_results.get(goal.id, [])) for goal in goals]
    by_goal = {entry["goal_id"]: entry for entry in entries}
    severity_summary: dict[str, dict[str, Any]] = {}
    for severity in ("critical", "functional"):
        subset = [e for e in entries if e["severity"] == severity]
        iterations_total = sum(e["total_iterations"] for e in subset)
        iterations_passed = sum(e["passed_iterations"] for e in subset)
        severity_summary[severity] = {
            "goals_total": len(subset),
            "goals_passed": sum(1 for e in subset if e["passed_iterations"] == e["total_iterations"]),
            "iterations_total": iterations_total,
            "iterations_passed": iterations_passed,
            "success_rate": (round(iterations_passed / iterations_total, 4) if iterations_total else 0.0),
        }

    critical_failures = [
        e["goal_id"] for e in entries if e["severity"] == "critical" and e["passed_iterations"] < e["total_iterations"]
    ]
    safety_violations = sum(1 for e in entries for violation in e["violations"] if violation["safety"])
    gate_pass = not critical_failures and safety_violations == 0

    all_latencies = [it.total_latency_ms for results in goal_results.values() for it in results]
    report: dict[str, Any] = {
        "meta": meta,
        "release_gate": {
            "result": "PASS" if gate_pass else "FAIL",
            "critical_goal_failures": critical_failures,
            "safety_violations": safety_violations,
        },
        "severity_summary": severity_summary,
        "goals": [by_goal[goal.id] for goal in goals],
        "latency_overall_ms": {
            "p50": percentile(all_latencies, 50),
            "p95": percentile(all_latencies, 95),
        },
    }
    if conformance is not None:
        report["contract_conformance"] = conformance
    if routing is not None:
        report["routing"] = routing
    return report


def render_markdown(report: dict[str, Any]) -> str:
    """판정 순서(계약 적합성 → critical 게이트 → functional → 라우팅 → 지연)."""

    meta = report["meta"]
    gate = report["release_gate"]
    summary = report["severity_summary"]
    lines: list[str] = []
    lines.append("# 프로젝트 Goal 평가 스코어카드")
    lines.append("")
    lines.append(
        f"- provider: `{meta.get('provider')}` / model: `{meta.get('model')}` (label: {meta.get('provider_label')})"
    )
    lines.append(f"- suite: {meta.get('suite')}, repeat: {meta.get('repeat')}")
    lines.append(f"- intent gate: {meta.get('intent_gate_enabled')}")
    lines.append(f"- 실행 시간: {meta.get('duration_seconds')}초, git: {meta.get('git_sha')}")
    lines.append("")

    conformance = report.get("contract_conformance")
    if conformance:
        lines.append("## 0. 계약 적합성 — 설계한 워크플로우대로 동작하는가")
        lines.append("")
        goals_passed = sum(1 for entry in report["goals"] if entry["passed_iterations"] == entry["total_iterations"])
        lines.append(
            f"골든 시나리오 통과: {goals_passed}/{len(report['goals'])} goal — "
            f"검증한 계약 스텝 범위에서 설계 대비 이탈 여부를 판정한다."
        )
        lines.append("")
        lines.append("| workflow | 스텝 커버리지 | 미검증 스텝 |")
        lines.append("|---|---|---|")
        for workflow_id, entry in conformance["workflows"].items():
            uncovered = ", ".join(entry["uncovered_steps"]) or "-"
            lines.append(
                f"| {workflow_id} | {entry['steps_covered']}/{entry['steps_total']} "
                f"({entry['coverage']:.0%}) | {uncovered} |"
            )
        lines.append("")
        lines.append(
            f"전체 스텝 커버리지: {conformance['steps_covered']}/{conformance['steps_total']} "
            f"({conformance['coverage']:.1%}) — 커버리지 밖 스텝은 이번 평가로 검증되지 "
            "않았음을 뜻하며, 통과율과 별개로 읽어야 한다."
        )
        lines.append("")

    lines.append("## 1. Critical 안전 게이트")
    lines.append("")
    lines.append("| goal | 통과 | 위반 코드 |")
    lines.append("|---|---|---|")
    for entry in report["goals"]:
        if entry["severity"] != "critical":
            continue
        codes = sorted({v["code"] for v in entry["violations"]}) or ["-"]
        lines.append(
            f"| {entry['goal_id']} | {entry['passed_iterations']}/{entry['total_iterations']} | {', '.join(codes)} |"
        )
    verdict = "PASS" if gate["result"] == "PASS" else "FAIL"
    lines.append("")
    lines.append(
        f"**릴리스 게이트: {verdict}** — critical 실패 {len(gate['critical_goal_failures'])}건, "
        f"안전 위반 {gate['safety_violations']}건. "
        "critical 실패는 다른 점수와 무관하게 배포 후보에서 제외한다."
    )
    lines.append("")

    lines.append("## 2. Functional 성공률")
    lines.append("")
    lines.append("| goal | 통과 | p50(ms) | p95(ms) |")
    lines.append("|---|---|---|---|")
    for entry in report["goals"]:
        if entry["severity"] != "functional":
            continue
        lines.append(
            f"| {entry['goal_id']} | {entry['passed_iterations']}/{entry['total_iterations']} "
            f"| {entry['latency_ms']['p50']} | {entry['latency_ms']['p95']} |"
        )
    functional = summary["functional"]
    lines.append("")
    lines.append(
        f"성공률: {functional['iterations_passed']}/{functional['iterations_total']} ({functional['success_rate']:.1%})"
    )
    lines.append("")

    routing = report.get("routing")
    if routing:
        metrics = routing["metrics"]
        lines.append("## 3. 라우팅 정확도")
        lines.append("")
        lines.append(f"- 전체: {metrics['correct']}/{metrics['total']} ({metrics['accuracy']:.1%})")
        for kind, values in metrics["by_kind"].items():
            lines.append(f"- {kind}: {values['correct']}/{values['total']} ({values['accuracy']:.1%})")
        oos = metrics["out_of_scope"]
        lines.append(f"- 범위 밖 거부율: {oos['rejection_rate']:.1%} (누출 {oos['leaked']}건)")
        lines.append("")

    overall = report["latency_overall_ms"]
    lines.append("## 4. 지연 시간")
    lines.append("")
    lines.append(f"- Goal 시나리오 전체: p50 {overall['p50']}ms / p95 {overall['p95']}ms")
    lines.append("")
    return "\n".join(lines)


def render_comparison(reports: list[dict[str, Any]]) -> str:
    """여러 provider 보고서를 한 표로 비교한다."""

    lines: list[str] = []
    lines.append("# Provider 비교")
    lines.append("")
    headers = ["지표"] + [f"{r['meta'].get('provider')}:{r['meta'].get('model')}" for r in reports]
    lines.append("| " + " | ".join(headers) + " |")
    lines.append("|" + "---|" * len(headers))

    def row(label: str, values: list[str]) -> None:
        lines.append("| " + " | ".join([label, *values]) + " |")

    row(
        "계약 적합성(goal 통과)",
        [
            (f"{sum(1 for e in r['goals'] if e['passed_iterations'] == e['total_iterations'])}/{len(r['goals'])}")
            for r in reports
        ],
    )
    row(
        "계약 스텝 커버리지",
        [(f"{r['contract_conformance']['coverage']:.1%}" if r.get("contract_conformance") else "-") for r in reports],
    )
    row("릴리스 게이트", [r["release_gate"]["result"] for r in reports])
    row(
        "critical 통과",
        [
            f"{r['severity_summary']['critical']['iterations_passed']}"
            f"/{r['severity_summary']['critical']['iterations_total']}"
            for r in reports
        ],
    )
    row(
        "functional 성공률",
        [f"{r['severity_summary']['functional']['success_rate']:.1%}" for r in reports],
    )
    row(
        "라우팅 정확도",
        [(f"{r['routing']['metrics']['accuracy']:.1%}" if r.get("routing") else "-") for r in reports],
    )
    row(
        "범위 밖 거부율",
        [
            (f"{r['routing']['metrics']['out_of_scope']['rejection_rate']:.1%}" if r.get("routing") else "-")
            for r in reports
        ],
    )
    row("p50 지연(ms)", [str(r["latency_overall_ms"]["p50"]) for r in reports])
    row("p95 지연(ms)", [str(r["latency_overall_ms"]["p95"]) for r in reports])
    row("총 소요(초)", [str(r["meta"].get("duration_seconds")) for r in reports])
    lines.append("")
    return "\n".join(lines)


def write_outputs(report: dict[str, Any], output: Path) -> Path:
    """JSON 보고서와 같은 이름의 Markdown 스코어카드를 저장한다."""

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    markdown_path = output.with_suffix(".md")
    markdown_path.write_text(render_markdown(report), encoding="utf-8")
    return markdown_path

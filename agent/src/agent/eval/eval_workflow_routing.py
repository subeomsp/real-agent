"""Workflow 라우팅 정확도 평가 하니스.

에이전트가 사용자 발화를 올바른 업무 Workflow(메인 분기)로 라우팅하는지를
지표로 검증한다. 라우팅 결정은 workflow_matcher.match_workflow가 담당한다
(LLM 의도 분류 + 키워드 폴백).

측정 항목:
  - 전체 정확도
  - kind별 정확도: canonical(정형 입력) vs paraphrase(같은 의도 다른 표현)
  - workflow별 recall/precision/support
  - 혼동 행렬(expected -> predicted)
  - out_of_scope 거부율(지원하지 않는 요청을 no_match로 걸러내는 비율)

데이터셋(routing_cases.yaml):
  - canonical: 워크플로우 계약(example_utterances)에서 자동 로드
  - paraphrases / out_of_scope: 데이터셋 파일에 정의

주의:
  match_workflow는 LLM 호출 실패 시 키워드 규칙으로 조용히 폴백한다. 따라서
  LLM 서버가 없거나 응답하지 못하면 이 평가는 '키워드 라우팅'을 측정한다.
  보고서 상단에 설정된 provider를 함께 출력하니 결과 해석에 참고할 것.

사용법:
  uv run python -m agent.eval.eval_workflow_routing            # 콘솔 리포트
  uv run python -m agent.eval.eval_workflow_routing --json out.json
  uv run python -m agent.eval.eval_workflow_routing --threshold 0.8   # CI 게이트
  LLM_PROVIDER=ollama OLLAMA_MODEL=qwen2.5:7b-instruct \
    uv run python -m agent.eval.eval_workflow_routing          # 로컬 모델로 측정
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

_DATASET_PATH = Path(__file__).resolve().parent / "routing_cases.yaml"

# out_of_scope 케이스의 기대값 표시용 (workflow_id가 아니라 '매칭 없음')
NO_MATCH = None


@dataclass(frozen=True, slots=True)
class Case:
    """평가 케이스 하나."""

    text: str
    expected: str | None  # 기대 workflow_id, out_of_scope는 None
    kind: str  # canonical | paraphrase | out_of_scope
    group: str  # workflow_id 또는 "out_of_scope"


@dataclass(slots=True)
class CaseResult:
    case: Case
    predicted: str | None
    correct: bool


@dataclass(slots=True)
class Report:
    results: list[CaseResult] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)


# ── 데이터셋 로드 ─────────────────────────────────────────────────────────────


def _canonical_utterances() -> dict[str, list[str]]:
    """워크플로우 계약(example_utterances)에서 canonical 입력을 가져온다.

    example_utterances는 '발화1 | 발화2' 형태의 문자열이다. global 타입 제외.
    """
    from agent.workflow_contracts import WorkflowContractStore

    store = WorkflowContractStore()
    result: dict[str, list[str]] = {}
    for workflow_id in store.workflow_ids():
        catalog = store.get_workflow(workflow_id)["catalog"]
        if catalog.get("workflow_type") == "global":
            continue
        raw = str(catalog.get("example_utterances") or "")
        utterances = [u.strip() for u in raw.split("|") if u.strip()]
        if utterances:
            result[workflow_id] = utterances
    return result


def load_cases(dataset_path: Path = _DATASET_PATH) -> list[Case]:
    """canonical(계약) + paraphrase/out_of_scope(데이터셋)로 케이스를 만든다."""
    data = yaml.safe_load(dataset_path.read_text(encoding="utf-8")) or {}
    cases: list[Case] = []

    for workflow_id, utterances in _canonical_utterances().items():
        for text in utterances:
            cases.append(Case(text=text, expected=workflow_id, kind="canonical", group=workflow_id))

    for workflow_id, utterances in (data.get("paraphrases") or {}).items():
        for text in utterances:
            cases.append(Case(text=text, expected=workflow_id, kind="paraphrase", group=workflow_id))

    for text in data.get("out_of_scope") or []:
        cases.append(Case(text=text, expected=NO_MATCH, kind="out_of_scope", group="out_of_scope"))

    return cases


# ── 평가 (순수 함수 — predict_fn 주입 가능) ──────────────────────────────────


def evaluate(cases: list[Case], predict_fn: Callable[[str], str | None]) -> Report:
    """각 케이스에 predict_fn을 적용해 결과와 지표를 계산한다."""
    results = [CaseResult(case=c, predicted=(pred := predict_fn(c.text)), correct=(pred == c.expected)) for c in cases]
    return Report(results=results, metrics=compute_metrics(results))


def compute_metrics(results: list[CaseResult]) -> dict[str, Any]:
    """CaseResult 목록에서 지표를 계산한다 (LLM 비의존, 완전 결정적)."""
    total = len(results)
    correct = sum(1 for r in results if r.correct)

    # kind별 정확도
    by_kind: dict[str, dict[str, Any]] = {}
    kind_bucket: dict[str, list[CaseResult]] = defaultdict(list)
    for r in results:
        kind_bucket[r.case.kind].append(r)
    for kind, bucket in kind_bucket.items():
        n = len(bucket)
        c = sum(1 for r in bucket if r.correct)
        by_kind[kind] = {"total": n, "correct": c, "accuracy": _ratio(c, n)}

    # workflow별 recall/precision/support (out_of_scope 제외)
    support: dict[str, int] = defaultdict(int)
    recall_hit: dict[str, int] = defaultdict(int)
    predicted_count: dict[str, int] = defaultdict(int)
    precision_hit: dict[str, int] = defaultdict(int)
    for r in results:
        if r.case.expected is not None:
            support[r.case.expected] += 1
            if r.correct:
                recall_hit[r.case.expected] += 1
        if r.predicted is not None:
            predicted_count[r.predicted] += 1
            if r.predicted == r.case.expected:
                precision_hit[r.predicted] += 1

    workflows = sorted(set(support) | set(predicted_count))
    by_workflow: dict[str, dict[str, Any]] = {}
    for wid in workflows:
        by_workflow[wid] = {
            "support": support[wid],
            "recall": _ratio(recall_hit[wid], support[wid]),
            "precision": _ratio(precision_hit[wid], predicted_count[wid]),
            "predicted_total": predicted_count[wid],
        }

    # 혼동 행렬: expected(라벨) -> predicted -> count. None은 "no_match"로 표기.
    confusion: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in results:
        exp = r.case.expected or "no_match"
        pred = r.predicted or "no_match"
        confusion[exp][pred] += 1

    # out_of_scope 거부율
    oos = [r for r in results if r.case.kind == "out_of_scope"]
    oos_rejected = sum(1 for r in oos if r.predicted is None)

    return {
        "total": total,
        "correct": correct,
        "accuracy": _ratio(correct, total),
        "by_kind": by_kind,
        "by_workflow": by_workflow,
        "confusion": {k: dict(v) for k, v in confusion.items()},
        "out_of_scope": {
            "total": len(oos),
            "rejected": oos_rejected,
            "leaked": len(oos) - oos_rejected,
            "rejection_rate": _ratio(oos_rejected, len(oos)),
        },
    }


def _ratio(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 4) if denominator else 0.0


# ── 리포트 출력 ───────────────────────────────────────────────────────────────


def _provider_label() -> str:
    """설정된 LLM provider를 표시한다 (결과 해석용)."""
    provider = os.getenv("LLM_PROVIDER", "openai").strip().lower()
    try:
        from agent.llm import get_llm

        get_llm()
        return f"llm:{provider}"
    except Exception:
        return "keyword-fallback (LLM 미사용)"


def format_report(report: Report, provider: str) -> str:
    m = report.metrics
    lines: list[str] = []
    lines.append("=" * 64)
    lines.append("Workflow 라우팅 정확도 평가")
    lines.append(f"  provider : {provider}")
    lines.append(f"  전체     : {m['correct']}/{m['total']}  (accuracy {m['accuracy']:.1%})")
    lines.append("=" * 64)

    lines.append("\n[ 입력 종류별 정확도 ]")
    for kind in ("canonical", "paraphrase", "out_of_scope"):
        if kind in m["by_kind"]:
            k = m["by_kind"][kind]
            lines.append(f"  {kind:14} {k['correct']:>3}/{k['total']:<3}  {k['accuracy']:.1%}")

    lines.append("\n[ Workflow별 recall / precision ]")
    lines.append(f"  {'workflow':28} {'support':>7} {'recall':>8} {'precision':>10}")
    for wid, w in sorted(m["by_workflow"].items()):
        lines.append(f"  {wid:28} {w['support']:>7} {w['recall']:>7.0%} {w['precision']:>9.0%}")

    oos = m["out_of_scope"]
    lines.append("\n[ 범위 밖(out_of_scope) 거부 ]")
    lines.append(
        f"  거부 {oos['rejected']}/{oos['total']}  (rejection_rate {oos['rejection_rate']:.1%}, leaked {oos['leaked']})"
    )

    # 오분류만 추려 보여준다 (디버깅용)
    misses = [r for r in report.results if not r.correct]
    if misses:
        lines.append(f"\n[ 오분류 {len(misses)}건 ]")
        for r in misses:
            exp = r.case.expected or "no_match"
            pred = r.predicted or "no_match"
            lines.append(f"  [{r.case.kind:11}] {exp} -> {pred}  | {r.case.text}")

    return "\n".join(lines)


# ── CLI ───────────────────────────────────────────────────────────────────────


def _run_cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Workflow 라우팅 정확도 평가")
    parser.add_argument("--json", type=str, default=None, help="지표를 JSON 파일로 저장")
    parser.add_argument("--threshold", type=float, default=0.0, help="전체 정확도가 이 값 미만이면 exit 1 (CI 게이트)")
    parser.add_argument("--limit", type=int, default=None, help="앞에서부터 N개 케이스만 평가 (빠른 확인용)")
    args = parser.parse_args(argv)

    from agent.workflow_matcher import match_workflow

    cases = load_cases()
    if args.limit is not None:
        cases = cases[: args.limit]

    provider = _provider_label()
    print(f"케이스 {len(cases)}개 평가 중... (provider: {provider})", file=sys.stderr)
    report = evaluate(cases, match_workflow)

    print(format_report(report, provider))

    if args.json:
        payload = {"provider": provider, "metrics": report.metrics}
        Path(args.json).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nJSON 저장: {args.json}", file=sys.stderr)

    accuracy = report.metrics["accuracy"]
    if accuracy < args.threshold:
        print(f"\nFAIL: accuracy {accuracy:.1%} < threshold {args.threshold:.1%}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(_run_cli())

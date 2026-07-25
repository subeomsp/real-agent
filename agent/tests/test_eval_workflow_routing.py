"""Workflow 라우팅 평가 하니스 검증.

지표 계산은 순수 함수이므로 LLM 없이 결정적으로 검증한다. predict_fn을 주입해
라우터 품질과 무관하게 하니스 로직만 테스트한다.
"""

from __future__ import annotations

from agent.eval.eval_workflow_routing import (
    Case,
    compute_metrics,
    evaluate,
    load_cases,
)


def _case(text, expected, kind, group):
    return Case(text=text, expected=expected, kind=kind, group=group)


def test_load_cases_includes_canonical_and_paraphrase_and_oos():
    cases = load_cases()
    kinds = {c.kind for c in cases}
    assert {"canonical", "paraphrase", "out_of_scope"} <= kinds
    # canonical은 계약(example_utterances)에서 온다 — 최소 몇 개는 있어야 한다.
    canonical = [c for c in cases if c.kind == "canonical"]
    assert len(canonical) >= 8
    assert all(c.expected is not None for c in canonical)
    # out_of_scope는 기대값이 None(no_match)
    oos = [c for c in cases if c.kind == "out_of_scope"]
    assert oos and all(c.expected is None for c in oos)


def test_perfect_predictor_scores_full():
    cases = [
        _case("a", "wf_balance_inquiry", "canonical", "wf_balance_inquiry"),
        _case("b", "wf_external_transfer", "paraphrase", "wf_external_transfer"),
        _case("c", None, "out_of_scope", "out_of_scope"),
    ]
    report = evaluate(cases, lambda text: {"a": "wf_balance_inquiry", "b": "wf_external_transfer", "c": None}[text])
    assert report.metrics["accuracy"] == 1.0
    assert report.metrics["out_of_scope"]["rejection_rate"] == 1.0


def test_metrics_recall_precision_and_confusion():
    # balance 2건 중 1건 맞고 1건은 account로 오분류, account 1건은 정답.
    results_cases = [
        _case("bal_ok", "wf_balance_inquiry", "canonical", "wf_balance_inquiry"),
        _case("bal_miss", "wf_balance_inquiry", "paraphrase", "wf_balance_inquiry"),
        _case("acc_ok", "wf_account_list", "canonical", "wf_account_list"),
    ]
    preds = {"bal_ok": "wf_balance_inquiry", "bal_miss": "wf_account_list", "acc_ok": "wf_account_list"}
    m = evaluate(results_cases, lambda t: preds[t]).metrics

    assert m["total"] == 3
    assert m["correct"] == 2
    # balance recall 1/2, account recall 1/1
    assert m["by_workflow"]["wf_balance_inquiry"]["recall"] == 0.5
    assert m["by_workflow"]["wf_account_list"]["recall"] == 1.0
    # account precision 1/2 (acc_ok 정답 + bal_miss 오분류로 account 예측)
    assert m["by_workflow"]["wf_account_list"]["precision"] == 0.5
    # 혼동 행렬: balance -> account 1건
    assert m["confusion"]["wf_balance_inquiry"]["wf_account_list"] == 1


def test_out_of_scope_leak_counted():
    cases = [
        _case("weather", None, "out_of_scope", "out_of_scope"),
        _case("loan", None, "out_of_scope", "out_of_scope"),
    ]
    # 하나는 잘못 라우팅(leak), 하나는 정상 거부
    m = evaluate(cases, lambda t: "wf_balance_inquiry" if t == "weather" else None).metrics
    assert m["out_of_scope"]["total"] == 2
    assert m["out_of_scope"]["rejected"] == 1
    assert m["out_of_scope"]["leaked"] == 1
    assert m["out_of_scope"]["rejection_rate"] == 0.5


def test_by_kind_accuracy_split():
    cases = [
        _case("c1", "wf_balance_inquiry", "canonical", "wf_balance_inquiry"),
        _case("p1", "wf_balance_inquiry", "paraphrase", "wf_balance_inquiry"),
        _case("p2", "wf_balance_inquiry", "paraphrase", "wf_balance_inquiry"),
    ]
    # canonical 1/1, paraphrase 1/2
    preds = {"c1": "wf_balance_inquiry", "p1": "wf_balance_inquiry", "p2": None}
    m = evaluate(cases, lambda t: preds[t]).metrics
    assert m["by_kind"]["canonical"]["accuracy"] == 1.0
    assert m["by_kind"]["paraphrase"]["accuracy"] == 0.5


def test_empty_results_safe():
    m = compute_metrics([])
    assert m["total"] == 0
    assert m["accuracy"] == 0.0

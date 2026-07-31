# -*- coding: utf-8 -*-
"""AI 上链路与反馈闭环的纯函数测试。"""
from core.summary import (build_review_reason_draft,
                          build_threshold_calibration_draft,
                          numeric_facts_unchanged, restructure_summary)


def test_llm_numeric_guard_and_template_fallback_preserve_facts():
    source = "截至2026-06-30，覆盖率92.5%，高风险18人。"
    assert numeric_facts_unchanged(source, "截至2026-06-30，覆盖率92.5%，其中高风险18人。")
    assert not numeric_facts_unchanged(source, "高风险18人；覆盖率92.5%，截至2026-06-30。")
    assert not numeric_facts_unchanged(source, "截至2026-06-30，覆盖率93.5%，高风险18人。")
    fallback = restructure_summary(source + "\n第二段：未来90天。")
    assert numeric_facts_unchanged(source + "\n第二段：未来90天。", fallback)


def test_review_reason_draft_only_uses_case_evidence():
    case = {"score": 0.731}
    run = {"window_days": 90, "data_cutoff_date": "2026-06-30", "snapshot_date": "2026-06-30"}
    draft = build_review_reason_draft(
        case, run, [{"name": "加班负荷偏高", "contribution": 0.123}])
    assert "0.731" in draft and "0.123" in draft and "2026-06-30" in draft
    assert "相关性" in draft and "独立风险判断" not in draft


def test_threshold_calibration_draft_is_versioned_and_bounded():
    rows = [
        {"human_band": "低", "model_band": "mid", "score": 0.36},
        {"human_band": "低", "model_band": "mid", "score": 0.40},
        {"human_band": "高", "model_band": "mid", "score": 0.55},
        {"human_band": "高", "model_band": "high", "score": 0.70},
    ]
    backtest = [{"label": "高风险", "n": 20, "actual_rate": 0.4}]
    draft = build_threshold_calibration_draft(
        rows, backtest, {"version": "threshold-v1.0", "low": 0.30, "high": 0.60})
    assert draft["version"] == "threshold-v1.1"
    assert 0.05 <= draft["low"] < draft["high"] <= 0.95
    assert draft["high"] - draft["low"] >= 0.10
    assert draft["disagreement_count"] == 3 and "实际离职率40.0%" in draft["reason"]

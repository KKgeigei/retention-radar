# -*- coding: utf-8 -*-
"""核心业务规则测试：90天标签公式、质量检查、评分与不可评分口径。
运行：python3 -m pytest tests/ -v
"""
import os
import sys
from datetime import date

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core.data_io import normalize_field_names
from core.quality import check_batch, summarize
from core.scoring import (KEY_FEATURES, THRESHOLDS, band_of,
                          label_voluntary_exit_90d, score_employee)

SNAP = date(2025, 12, 31)
OBS = date(2026, 6, 30)          # 观察截止：窗口(2026-03-31)已成熟


# ---------------- 90天自愿离职标签公式 ----------------
def test_label_day90_is_true():
    """第90天（=窗口末日）自愿离职 → true（边界：第90天计入）"""
    assert label_voluntary_exit_90d("active", SNAP, date(2026, 3, 31), "voluntary", OBS) is True


def test_label_day91_is_false():
    """第91天自愿离职 → false（不属于本窗口）"""
    assert label_voluntary_exit_90d("active", SNAP, date(2026, 4, 1), "voluntary", OBS) is False


def test_label_competing_event_excluded():
    """窗口内非自愿离职（竞争事件）→ 排除（空），不是 false"""
    assert label_voluntary_exit_90d("active", SNAP, date(2026, 2, 1), "involuntary", OBS) is None
    assert label_voluntary_exit_90d("active", SNAP, date(2026, 3, 2), "contract_end", OBS) is None


def test_label_non_active_excluded():
    """快照日非 active → 排除"""
    assert label_voluntary_exit_90d("on_leave", SNAP, None, None, OBS) is None


def test_label_immature_window_excluded():
    """观察窗未成熟（observation_end < window_end）→ 排除，不得当作 false"""
    assert label_voluntary_exit_90d("active", SNAP, None, None, date(2026, 2, 1)) is None


def test_label_no_event_mature_is_false():
    """窗口完整观察且无事件 → false"""
    assert label_voluntary_exit_90d("active", SNAP, None, None, OBS) is False


# ---------------- 阈值与风险区 ----------------
def test_band_thresholds():
    """低 p<0.30；中 0.30≤p<0.60；高 p≥0.60（边界取值）"""
    assert band_of(0.29) == "low"
    assert band_of(THRESHOLDS["low"]) == "mid"
    assert band_of(0.59) == "mid"
    assert band_of(THRESHOLDS["high"]) == "high"
    assert band_of(None) == "unscorable"


# ---------------- 不可评分口径 ----------------
def _base_row(**kw):
    row = {"employee_id": "T1", "snapshot_date": "2026-06-30", "employment_status": "active",
           "hire_date": "2022-01-01", "department": "测试部", "job_family": "测试",
           "overtime_hours_3m": "50", "compa_ratio": "0.95", "months_since_promotion": "12",
           "engagement_score": "70", "engagement_change": "0", "manager_change_count_12m": "0",
           "team_turnover_rate_12m": "0.1", "salary_increase_12m": "0.05",
           "performance_rating": "3.5", "performance_change": "0"}
    row.update(kw)
    return row


def test_unscorable_when_key_features_missing():
    """关键特征缺失>50% → 不可评分，且绝不归入低风险"""
    row = _base_row(**{k: "" for k in KEY_FEATURES[:6]})
    res = score_employee(row)
    assert res["band"] == "unscorable"
    assert res["score"] is None
    assert "缺失" in res["unscorable_reason"]


def test_non_active_excluded_from_scoring():
    res = score_employee(_base_row(employment_status="on_leave"))
    assert res["band"] == "excluded"


def test_high_risk_profile_scores_higher():
    """高危画像（加班高/薪酬低/久未晋升/敬业度暴跌）得分显著高于健康画像"""
    healthy = score_employee(_base_row())
    risky = score_employee(_base_row(overtime_hours_3m="90", compa_ratio="0.70",
                                     months_since_promotion="40", engagement_score="30",
                                     engagement_change="-20", manager_change_count_12m="3",
                                     team_turnover_rate_12m="0.4", salary_increase_12m="0",
                                     hire_date="2025-06-30"))
    assert risky["score"] > healthy["score"] + 0.25
    assert risky["contributions"], "高危画像必须给出驱动因素解释"


# ---------------- 质量检查（QA场景） ----------------
HDRS = ["employee_id", "snapshot_date", "employment_status", "hire_date",
        "department", "job_family"]


def _q(rows, headers=None, role="scoring"):
    return check_batch(headers or HDRS, rows, role)


def test_qa001_missing_employee_id_blocks_row():
    issues = _q([_min_row(employee_id="")])
    assert any(i["action"] == "reject_row" and i["field"] == "employee_id" for i in issues)


def test_qa002_unknown_enum_requires_mapping():
    issues = _q([_min_row(employment_status="working")])
    hit = [i for i in issues if i["action"] == "require_mapping"]
    assert hit and hit[0].get("suggest") == "active"


def test_qa003_future_hire_date_blocks():
    issues = _q([_min_row(hire_date="2027-01-01")])
    assert any(i["action"] == "reject_row" and i["field"] == "hire_date" for i in issues)


def test_qa005_label_leakage_column_rejected():
    headers = HDRS + ["label_voluntary_exit_90d"]
    issues = _q([_min_row(label_voluntary_exit_90d="true")], headers=headers)
    assert any(i["action"] == "reject_column" and i["severity"] == "block" for i in issues)


def test_qa006_duplicate_key_resolve():
    issues = _q([_min_row(), _min_row()])
    assert any(i["action"] == "resolve_duplicate" for i in issues)


def test_qa007_missing_engagement_is_warning_only():
    headers = HDRS + ["engagement_score"]
    issues = _q([_min_row(engagement_score="")], headers=headers)
    warn = [i for i in issues if i["field"] == "engagement_score"]
    assert warn and warn[0]["severity"] == "warning"
    assert all(i["severity"] != "block" for i in issues)


def test_summarize_counts():
    issues = _q([_min_row(employee_id=""), _min_row()])
    s = summarize(issues)
    assert s["n_block"] >= 1 and 1 in s["blocked_rows"]


def test_header_alias_mapping_is_traceable_and_conflicts_block():
    headers, rows, mappings = normalize_field_names(
        ["员工编号", "快照日期", "在职状态", "入职日期", "部门", "岗位族"],
        [{"员工编号": "E1", "快照日期": "2026-06-30", "在职状态": "active",
          "入职日期": "2022-01-01", "部门": "销售部", "岗位族": "销售"}])
    assert headers[:3] == ["employee_id", "snapshot_date", "employment_status"]
    assert rows[0]["department"] == "销售部"
    assert mappings and mappings[0]["version"] == "header-alias-v1"
    with pytest.raises(ValueError):
        normalize_field_names(["员工编号", "employee_id"],
                              [{"员工编号": "E1", "employee_id": "E2"}])


def test_direct_identifier_isolated_and_immature_training_label_blocks():
    headers = HDRS + ["姓名"]
    issues = _q([_min_row(**{"姓名": "不应入库"})], headers=headers)
    assert any(i["field"] == "姓名" and i["action"] == "reject_column"
               and i["severity"] == "block" for i in issues)
    training_headers = HDRS + ["termination_date", "termination_type",
                               "label_voluntary_exit_90d"]
    row = _min_row(snapshot_date="2099-01-01", hire_date="2090-01-01",
                   termination_date="", termination_type="",
                   label_voluntary_exit_90d="false")
    issues = _q([row], headers=training_headers, role="training")
    assert any("观察窗尚未成熟" in i["message"] for i in issues)


def _min_row(**kw):
    row = {"employee_id": "E1", "snapshot_date": "2026-06-30", "employment_status": "active",
           "hire_date": "2022-01-01", "department": "销售部", "job_family": "销售"}
    row.update(kw)
    return row

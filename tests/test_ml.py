# -*- coding: utf-8 -*-
"""监督学习管线（lr-v1.0）测试：训练可复现、区分度达标、预测边界。"""
import csv
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from core.ml_model import _auc, predict, top_coefficients, train  # noqa: E402

SAMPLE = os.path.join(os.path.dirname(__file__), "..", "sample_data", "training_data.csv")


@pytest.fixture(scope="module")
def model():
    with open(SAMPLE, encoding="utf-8-sig") as f:
        rows = [dict(r) for r in csv.DictReader(f)]
    return train(rows), rows


def test_train_produces_valid_model(model):
    m, _ = model
    assert m["version"] == "lr-v1.0" and len(m["weights"]) == len(m["features"])
    assert m["n_train"] >= 50 and 0.05 <= m["positive_rate"] <= 0.25


def test_cv_oof_auc_beats_random(model):
    m, _ = model
    assert m["auc_oof"] is not None and m["auc_oof"] > 0.65   # 4折池化袋外AUC明显优于随机

def test_predictions_in_range_and_separate_classes(model):
    m, rows = model
    pos, neg = [], []
    for r in rows:
        lbl = str(r.get("label_voluntary_exit_90d", "")).lower()
        if r.get("employment_status") != "active" or lbl not in ("true", "false"):
            continue
        p = predict(m, r)
        assert p is not None and 0.0 <= p <= 1.0
        (pos if lbl == "true" else neg).append(p)
    assert sum(pos) / len(pos) > sum(neg) / len(neg)   # 正样本平均概率显著更高


def test_missing_features_fall_back_to_means(model):
    m, _ = model
    p = predict(m, {"hire_date": "2024-01-01", "snapshot_date": "2026-06-30"})
    assert p is not None and 0.0 <= p <= 1.0           # 仅司龄可用时用均值填充


def test_coefficients_interpretable(model):
    m, _ = model
    top = top_coefficients(m, top=5)
    assert len(top) == 5 and all(t["direction"] in ("风险↑", "风险↓") for t in top)


def test_auc_helper_edges():
    assert _auc([0.9, 0.1], [1.0, 0.0]) == 1.0
    assert _auc([0.5], [1.0]) is None                   # 单一类别无AUC

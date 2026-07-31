# -*- coding: utf-8 -*-
"""
监督学习训练管线（lr-v1.0）：纯 Python 逻辑回归，零外部依赖。
与规则模型 rules-v1.0 构成双轨对照（多方案并存，各自标识方法与限制）：
- 训练数据：training_data 中标签成熟的 true/false 样本（active，标签按 25.4 复核）
- 特征：与规则模型同一组可解释特征；缺失值用训练集均值填充并记录
- 训练：批量梯度下降 + L2 正则；标准化系数可直接解读方向
- 验证：留出法 AUC + 分风险区实际离职率（与规则模型同表对照，见方案说明页）
边界：不使用受保护属性；输出为概率估计而非事实；样本量小时须显示限制说明。
"""
import json
import math
import os
import random

from core.scoring import KEY_FEATURES, _tenure_months

MODEL_VERSION = "lr-v1.0"
MODEL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lr_model.json")

# 与规则模型共用同一份特征口径（不含受保护属性），仅追加日期派生的司龄
FEATURES = list(KEY_FEATURES) + ["tenure_months"]

FEATURE_LABELS = {
    "overtime_hours_3m": "近3月加班时长", "compa_ratio": "薪酬带宽位置",
    "months_since_promotion": "距上次晋升月数", "engagement_score": "敬业度",
    "engagement_change": "敬业度变化", "manager_change_count_12m": "经理更换次数",
    "team_turnover_rate_12m": "团队离职率", "salary_increase_12m": "近12月调薪",
    "performance_rating": "绩效评分", "performance_change": "绩效变化",
    "tenure_months": "司龄（月）",
}


def _sigmoid(z):
    return 1.0 / (1.0 + math.exp(-max(-30, min(30, z))))


def _z(w, b, x):
    return b + sum(wj * xj for wj, xj in zip(w, x))


def labelled_active(rows):
    """训练/验证共用的样本口径：active 且标签为 true/false。返回 [(row, y)]。"""
    out = []
    for r in rows:
        if r.get("employment_status") != "active":
            continue
        lbl = str(r.get("label_voluntary_exit_90d", "")).strip().lower()
        if lbl in ("true", "false"):
            out.append((r, 1.0 if lbl == "true" else 0.0))
    return out


def _extract(row):
    """行 → 特征向量（None 表示缺失，训练/预测时用均值填充）"""
    vec = []
    for f in FEATURES:
        if f == "tenure_months":
            vec.append(_tenure_months(row))
            continue
        v = row.get(f, "")
        try:
            vec.append(float(v))
        except (TypeError, ValueError):
            vec.append(None)
    return vec


def _fit(Xn, y, idx, n_feat, epochs, lr, l2):
    """在给定下标集合上做批量梯度下降，返回 (w, b)"""
    w = [0.0] * n_feat
    b = 0.0
    n = len(idx)
    for _ in range(epochs):
        gw = [0.0] * n_feat
        gb = 0.0
        for i in idx:
            xi = Xn[i]
            err = _sigmoid(_z(w, b, xi)) - y[i]
            for j, xj in enumerate(xi):
                gw[j] += err * xj
            gb += err
        for j in range(n_feat):
            w[j] -= lr * (gw[j] / n + l2 * w[j])
        b -= lr * gb / n
    return w, b


def train(rows, epochs=400, lr=0.1, l2=0.01, seed=42, folds=4):
    """从训练行学习模型。验证方式：k 折交叉验证的池化 OOF AUC
    （小样本下单次留出切分方差过大，池化袋外预测更稳健）。最终模型用全量数据拟合。"""
    rnd = random.Random(seed)
    samples = labelled_active(rows)
    X = [_extract(r) for r, _ in samples]
    y = [label for _, label in samples]
    if len(X) < 50 or sum(y) < 10:
        raise ValueError("有效训练样本不足（需≥50行且正样本≥10），无法完成监督式训练")

    n_feat = len(FEATURES)
    # 均值填充 + 标准化参数
    means, stds = [], []
    for j in range(n_feat):
        vals = [x[j] for x in X if x[j] is not None]
        mu = sum(vals) / len(vals) if vals else 0.0
        sd = math.sqrt(sum((v - mu) ** 2 for v in vals) / len(vals)) if vals else 1.0
        means.append(mu)
        stds.append(sd if sd > 1e-9 else 1.0)
    Xn = [[((x[j] if x[j] is not None else means[j]) - means[j]) / stds[j]
           for j in range(n_feat)] for x in X]

    # k 折交叉验证：正负样本分别洗牌分桶（近似分层），池化所有袋外预测算一个 AUC
    pos_idx = [i for i, v in enumerate(y) if v == 1.0]
    neg_idx = [i for i, v in enumerate(y) if v == 0.0]
    rnd.shuffle(pos_idx)
    rnd.shuffle(neg_idx)
    buckets = [[] for _ in range(folds)]
    for k, i in enumerate(pos_idx + neg_idx):
        buckets[k % folds].append(i)
    oof_scores, oof_labels = [], []
    for k in range(folds):
        tr = [i for kk in range(folds) if kk != k for i in buckets[kk]]
        w, b = _fit(Xn, y, tr, n_feat, epochs, lr, l2)
        for i in buckets[k]:
            oof_scores.append(_sigmoid(_z(w, b, Xn[i])))
            oof_labels.append(y[i])
    auc_oof = _auc(oof_scores, oof_labels)

    # 最终模型：全量拟合
    w, b = _fit(Xn, y, list(range(len(Xn))), n_feat, epochs, lr, l2)
    model = {
        "version": MODEL_VERSION, "features": FEATURES,
        "weights": [round(v, 4) for v in w], "bias": round(b, 4),
        "means": [round(v, 4) for v in means], "stds": [round(v, 4) for v in stds],
        "n_train": len(Xn), "cv_folds": folds,
        "positive_rate": round(sum(y) / len(y), 4),
        "auc_oof": round(auc_oof, 4) if auc_oof is not None else None,
        "limitations": "小样本演示模型：系数方向可解读，概率未经校准；不含受保护属性；"
                       "跨组织使用须重新训练并验证。",
    }
    return model


def auc(scores, labels):
    """Mann-Whitney U 法 AUC；单一类别时返回 None"""
    pos = [s for s, l in zip(scores, labels) if l == 1.0]
    neg = [s for s, l in zip(scores, labels) if l == 0.0]
    if not pos or not neg:
        return None
    wins = 0.0
    for p in pos:
        for q in neg:
            wins += 1.0 if p > q else (0.5 if p == q else 0.0)
    return wins / (len(pos) * len(neg))


_auc = auc   # 向后兼容别名


def rules_auc_reference(rows, thresholds=None):
    """规则模型在同一标签样本上的参照 AUC（双轨对照的模型层机制）。"""
    from core.scoring import score_employee
    scores, labels = [], []
    for r, y in labelled_active(rows):
        res = score_employee(r, thresholds)
        if res["score"] is not None:
            scores.append(res["score"])
            labels.append(y)
    value = auc(scores, labels) if scores else None
    return round(value, 4) if value is not None else None


def predict(model, row):
    """返回 0~1 概率；关键特征全缺失时返回 None（不可评分口径由调用方判断）"""
    vec = _extract(row)
    if all(v is None for v in vec):
        return None
    z = model["bias"]
    for j, f in enumerate(model["features"]):
        v = vec[j] if vec[j] is not None else model["means"][j]
        z += model["weights"][j] * (v - model["means"][j]) / model["stds"][j]
    return round(_sigmoid(z), 4)


def top_coefficients(model, top=5):
    """标准化系数绝对值排序 → 可解释的因子方向表"""
    items = sorted(zip(model["features"], model["weights"]), key=lambda x: -abs(x[1]))
    return [{"feature": f, "label": FEATURE_LABELS.get(f, f), "weight": w,
             "direction": "风险↑" if w > 0 else "风险↓"} for f, w in items[:top]]


def save(model, path=MODEL_PATH):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(model, f, ensure_ascii=False, indent=1)


def load(path=MODEL_PATH):
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)

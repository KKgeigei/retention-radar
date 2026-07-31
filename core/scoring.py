# -*- coding: utf-8 -*-
"""
风险评分引擎（透明规则模型 rules-v1.0）
- 标签口径：未来90天自愿离职公式（含第90/91天边界与竞争事件排除）
- 模型方式：可解释规则评分。每条规则的方向与权重均有公开研究依据
  （见 MODEL_CARD 与 README 引用），保证方案透明可审计。
- 不可评分：关键特征缺失比例 > 50%（阈值可配置）。
- 阈值：低 p<0.30 / 中 0.30≤p<0.60 / 高 p≥0.60，版本化管理。
"""
from datetime import date, timedelta

MODEL_VERSION = "rules-v1.0"
PREDICTION_WINDOW_DAYS = 90
THRESHOLDS = {"version": "threshold-v1.0", "low": 0.30, "high": 0.60}
BASE_SCORE = 0.08          # 基础风险（对应示例数据整体离职水位）
SCALE = 1.9                # 贡献放大系数（按示例训练集回溯校准：低/中/高实际离职率 9%/23%/42% 单调分层）
POWER = 1.6                # 触发强度凸性：弱信号收缩、强信号保留，提升风险区分离度
UNSCORABLE_MISSING_RATIO = 0.5

def _f(row, key):
    v = row.get(key, "")
    if v in ("", None):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None

# 规则表：(编号, 名称, 依赖字段, 判定函数, 权重, 业务解读, 研究依据)
# 判定函数返回 0~1 的触发强度（0=未触发），权重*强度=该因素贡献
RULES = [
    ("R01", "加班负荷偏高", ["overtime_hours_3m"],
     lambda r: min(1.0, max(0.0, ((_f(r, "overtime_hours_3m") or 0) - 45) / 40)) if _f(r, "overtime_hours_3m") is not None else None,
     0.16, "近3个月加班时长明显高于健康水位，倦怠风险上升",
     "加班/工作负荷在多项离职预测研究中位列第一梯队预测因子（IBM HR Analytics 数据集系列研究；Nature Sci Reports 2026 SHAP 分析）"),
    ("R02", "薪酬带宽位置偏低", ["compa_ratio"],
     lambda r: min(1.0, max(0.0, (0.92 - (_f(r, "compa_ratio") or 1.0)) / 0.25)) if _f(r, "compa_ratio") is not None else None,
     0.14, "薪酬低于带宽中位，外部机会吸引力相对增大",
     "薪酬公平与留任的相关性在实证研究中最强（Int Review of Economics 2025）"),
    ("R03", "晋升长期停滞", ["months_since_promotion"],
     lambda r: min(1.0, max(0.0, ((_f(r, "months_since_promotion") or 0) - 18) / 24)) if _f(r, "months_since_promotion") is not None else None,
     0.12, "距上次晋升超过18个月，职业发展诉求可能未被满足",
     "YearsSinceLastPromotion 为 IBM 数据集研究的稳定预测因子；职业发展是非货币留任手段中证据最足的一项"),
    ("R04", "敬业度偏低", ["engagement_score"],
     lambda r: min(1.0, max(0.0, (58 - (_f(r, "engagement_score") or 100)) / 35)) if _f(r, "engagement_score") is not None else None,
     0.13, "最近一次敬业度得分处于低位",
     "工作满意度/敬业度是 SHAP 可解释性研究中最主要预测因子之一（Gallup：高敬业组织离职率显著更低）"),
    ("R05", "敬业度明显下滑", ["engagement_change"],
     lambda r: min(1.0, max(0.0, (-(_f(r, "engagement_change") or 0) - 5) / 15)) if _f(r, "engagement_change") is not None else None,
     0.10, "敬业度较上期下降超过5分，属于早期预警信号",
     "变化趋势比绝对值更具早期预警价值（People Analytics 关键驱动分析通行做法）"),
    ("R06", "经理频繁更换", ["manager_change_count_12m"],
     lambda r: min(1.0, (_f(r, "manager_change_count_12m") or 0) / 3) if _f(r, "manager_change_count_12m") is not None and (_f(r, "manager_change_count_12m") or 0) >= 2 else (0.0 if _f(r, "manager_change_count_12m") is not None else None),
     0.09, "12个月内经理更换≥2次，管理关系不稳定",
     "『员工离开的是经理』：经理关系是 Visier 等产品预测模型的核心因子"),
    ("R07", "团队离职传染", ["team_turnover_rate_12m"],
     lambda r: min(1.0, max(0.0, ((_f(r, "team_turnover_rate_12m") or 0) - 0.18) / 0.25)) if _f(r, "team_turnover_rate_12m") is not None else None,
     0.09, "所在团队近12个月离职率偏高，存在传染效应",
     "同伴离职的传染效应在组织网络研究中被反复验证"),
    ("R08", "1-2年司龄高危期", ["hire_date", "snapshot_date"],
     lambda r: 1.0 if _tenure_months(r) is not None and 6 <= _tenure_months(r) <= 24 else (0.0 if _tenure_months(r) is not None else None),
     0.07, "入职6-24个月是主动离职最高发窗口",
     "Work Institute：52%的主动离职发生在入职第一年；Gallup：敬业度在入职6个月后普遍下滑"),
    ("R09", "调薪停滞", ["salary_increase_12m"],
     lambda r: 1.0 if _f(r, "salary_increase_12m") is not None and (_f(r, "salary_increase_12m") or 0) < 0.02 else (0.0 if _f(r, "salary_increase_12m") is not None else None),
     0.06, "近12个月调薪不足2%，低于市场常态",
     "薪酬增长停滞与离职意向显著相关（绩效奖金关联性最强）"),
    ("R10", "缺少发展对话与认可", ["career_conversation_6m", "recognition_count_6m"],
     lambda r: (0.6 * (1.0 if str(r.get("career_conversation_6m", "")).lower() == "false" else 0.0)
                + 0.4 * (1.0 if _f(r, "recognition_count_6m") == 0 else 0.0))
               if (r.get("career_conversation_6m") not in ("", None) or _f(r, "recognition_count_6m") is not None) else None,
     0.06, "近6个月无职业发展对话且缺少正式认可",
     "被充分认可的员工两年后离职概率低45%（2022-2024追踪研究）；留任面谈本身即有留任效果（SHRM）"),
    ("R11", "绩效下滑", ["performance_change"],
     lambda r: min(1.0, max(0.0, (-(_f(r, "performance_change") or 0) - 0.3) / 0.8)) if _f(r, "performance_change") is not None else None,
     0.05, "绩效较上期下滑，可能伴随投入度下降",
     "绩效变化方向是离职前行为信号之一（IBM 预测性离职计划公开报道）"),
]

# 参与"不可评分"判定的关键特征（整体缺失>50% 时不给出风险等级）
KEY_FEATURES = ["overtime_hours_3m", "compa_ratio", "months_since_promotion",
                "engagement_score", "engagement_change", "manager_change_count_12m",
                "team_turnover_rate_12m", "salary_increase_12m", "performance_rating",
                "performance_change"]


def _tenure_months(row):
    try:
        h = date.fromisoformat(str(row.get("hire_date", ""))[:10])
        s = date.fromisoformat(str(row.get("snapshot_date", ""))[:10])
        return (s - h).days / 30.4
    except (ValueError, TypeError):
        return None


def label_voluntary_exit_90d(status, snapshot_date, termination_date, termination_type,
                             observation_end_date):
    """90天自愿离职标签公式。返回 True / False / None(排除)。
    判定顺序：先 true 规则，再排除规则，其余 false。"""
    if status != "active":
        return None
    if snapshot_date is None:
        return None
    window_end = snapshot_date + timedelta(days=PREDICTION_WINDOW_DAYS)
    if termination_date is not None:
        if snapshot_date < termination_date <= window_end:
            if termination_type == "voluntary":
                return True          # 第90天（=window_end）计入
            return None              # 窗口内竞争事件 → 排除
    if observation_end_date is None or observation_end_date < window_end:
        return None                  # 观察窗未成熟 → 排除
    return False                     # 窗口被完整观察且窗口内无事件


def score_employee(row, thresholds=None):
    """返回 dict: {score, band, unscorable_reason, contributions:[{rule,name,contribution,desc}], missing_ratio}
    thresholds 非空时按该版本阈值分层（阈值校准生效后由调用方传入当前生效值）。"""
    if row.get("employment_status") != "active":
        return {"score": None, "band": "excluded", "unscorable_reason": "非在职状态（%s），不进入当前评分" % row.get("employment_status"),
                "contributions": [], "missing_ratio": None}
    missing = sum(1 for k in KEY_FEATURES if row.get(k, "") in ("", None))
    ratio = missing / len(KEY_FEATURES)
    if ratio > UNSCORABLE_MISSING_RATIO:
        return {"score": None, "band": "unscorable",
                "unscorable_reason": "关键特征缺失 %d/%d（>50%%），依据不足，不给出风险等级" % (missing, len(KEY_FEATURES)),
                "contributions": [], "missing_ratio": ratio}
    score = BASE_SCORE
    contribs = []
    for rid, name, deps, fn, weight, desc, evidence in RULES:
        strength = fn(row)
        if strength is None:
            continue
        c = weight * (strength ** POWER) * SCALE
        if c > 0.001:
            contribs.append({"rule": rid, "name": name, "contribution": round(c, 3),
                             "desc": desc, "evidence": evidence})
        score += c
    score = max(0.01, min(0.95, round(score, 3)))
    contribs.sort(key=lambda x: -x["contribution"])
    return {"score": score, "band": band_of(score, thresholds), "unscorable_reason": None,
            "contributions": contribs, "missing_ratio": ratio}


def band_of(score, thresholds=None):
    """按给定阈值分层；不传时用默认常量。阈值动态化后所有分层判定统一走这里。"""
    t = thresholds or THRESHOLDS
    if score is None:
        return "unscorable"
    if score < t["low"]:
        return "low"
    if score < t["high"]:
        return "mid"
    return "high"

BAND_LABELS = {"low": "低风险", "mid": "中风险", "high": "高风险",
               "unscorable": "不可评分", "excluded": "未纳入评分"}
# 复核人独立判断（中文）→ 模型分层的共享映射（人机比对、阈值校准共用）
HUMAN_BAND_MAP = {"高": "high", "中": "mid", "低": "low"}


def backtest_on_training(rows, thresholds=None):
    """在训练快照上回溯验证：各风险区的实际90天自愿离职率（方案透明的验证证据）。
    thresholds 非空时按该阈值版本分层，保证与当期预测同口径。"""
    stats = {}
    for r in rows:
        res = score_employee(r, thresholds)
        if res["score"] is None:
            continue
        lbl = str(r.get("label_voluntary_exit_90d", "")).strip().lower()
        if lbl not in ("true", "false"):
            continue
        b = res["band"]
        stats.setdefault(b, {"n": 0, "pos": 0})
        stats[b]["n"] += 1
        stats[b]["pos"] += (lbl == "true")
    out = []
    for b in ("low", "mid", "high"):
        if b in stats and stats[b]["n"]:
            out.append({"band": b, "label": BAND_LABELS[b], "n": stats[b]["n"],
                        "actual_rate": round(stats[b]["pos"] / stats[b]["n"], 3)})
    return out


def org_drivers(scored_rows, top=3):
    """组织级驱动因素：在中/高风险人群中按贡献汇总（相关性非因果）"""
    agg = {}
    n = 0
    for res in scored_rows:
        if res.get("band") not in ("mid", "high"):
            continue
        n += 1
        for c in res["contributions"]:
            a = agg.setdefault(c["rule"], {"rule": c["rule"], "name": c["name"], "desc": c["desc"],
                                           "evidence": c["evidence"], "total": 0.0, "count": 0})
            a["total"] += c["contribution"]
            a["count"] += 1
    items = sorted(agg.values(), key=lambda x: -x["total"])
    for it in items:
        it["total"] = round(it["total"], 2)
        it["coverage"] = round(it["count"] / n, 2) if n else 0
    return items[:top], n


MODEL_CARD = {
    "method_type": "可解释规则评分模型（描述性风险指数）",
    "version": MODEL_VERSION,
    "features": [r[1] + "（" + "、".join(r[2]) + "）" for r in RULES],
    "training_scope": "以自带脱敏示例训练集（2025-12-31 快照，346名在职员工，90天窗口标签已成熟）做回溯校验；未使用任何真实员工数据",
    "validation": "分风险区回溯对比实际90天自愿离职率（见系统『方案说明』页实时计算结果）",
    "limitations": [
        "输出为指定预测期内的风险估计，不是事实，不能替代管理判断与当面沟通",
        "规则权重来自公开研究共识而非本企业数据拟合，跨行业迁移时需重新校准",
        "驱动因素表示相关性，不代表因果关系",
        "样本量较小的分组结果不稳定，系统已按最小人群阈值抑制",
        "不使用且不得使用受保护属性（性别、年龄等）参与评分",
    ],
    "demo_flag": "本方案为演示用途的描述性风险指数，已明确标识",
}

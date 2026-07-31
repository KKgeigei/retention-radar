# -*- coding: utf-8 -*-
"""
示例数据生成器（四类标准数据模板）
- 四类数据集：training_data / current_scoring / history_snapshots / quality_anomalies + dataset_metadata
- 全部为虚构脱敏数据（EMP/MGR 匿名ID），不含任何真实个人信息
- 预埋 8 个质量异常场景（QA-001~QA-008），行号与 quality_anomalies 清单一致
- 数据内置真实业务规律：加班高/薪酬带宽偏低/久未晋升/敬业度下滑/经理频繁更换 → 离职概率更高，
  使风险模型的洞察在演示中可被业务解读（模式参考公开的 IBM HR Analytics 数据集特征分布规律）
标签口径：label_voluntary_exit_90d 按90天自愿离职公式生成（第90天计入 / 第91天不计入 /
竞争事件与非active排除为空），并预埋边界样例。
"""
import csv
import os
import random
from datetime import date, timedelta

random.seed(42)

BASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sample_data")

TRAIN_SNAP = date(2025, 12, 31)          # 训练快照
TRAIN_WINDOW_END = TRAIN_SNAP + timedelta(days=90)   # 2026-03-31
OBS_END = date(2026, 6, 30)              # 观察截止（标签已成熟）
SCORE_SNAP = date(2026, 6, 30)           # 当前评分快照
HIST_SNAPS = [date(2026, 3, 31), date(2026, 6, 30)]

DEPTS = [
    # (部门, 团队列表, 岗位族, 基础风险, 人数)
    ("销售中心", ["华东销售一部", "华东销售二部", "华北销售部"], "销售", 0.16, 78),
    ("产品研发", ["平台研发组", "数据产品组", "质量工程组"], "研发", 0.09, 92),
    ("客户成功", ["大客户服务部", "在线支持部"], "客户运营", 0.13, 55),
    ("运营支持", ["供应链组", "综合运营组"], "运营", 0.11, 44),
    ("人力资源", ["HRBP组", "共享服务组"], "HR", 0.07, 26),
    ("财务部", ["核算组", "资金组"], "财务", 0.06, 21),
    ("法务部", ["法务组"], "法务", 0.05, 4),   # 小样本部门：演示 <10 人抑制
]
LOCATIONS = ["上海", "北京", "深圳", "杭州"]
LEVELS = ["P2", "P3", "P4", "P5", "M1", "M2"]
BANDS = ["S1", "S2", "S3", "S4", "S5"]

FIELDS_COMMON = [
    "employee_id", "snapshot_date", "employment_status", "hire_date", "department",
    "team", "job_family", "job_level", "location", "manager_id", "contract_type",
    "performance_rating", "performance_change", "salary_band", "compa_ratio",
    "salary_increase_12m", "promotion_count_36m", "months_since_promotion",
    "internal_move_count_24m", "manager_change_count_12m", "training_hours_12m",
    "career_conversation_6m", "overtime_hours_3m", "absence_days_12m",
    "leave_balance_days", "engagement_score", "engagement_survey_date",
    "engagement_change", "recognition_count_6m", "project_load_index",
    "team_turnover_rate_12m", "critical_role",
]
FIELDS_TRAIN = FIELDS_COMMON + ["termination_date", "termination_type", "label_voluntary_exit_90d"]


def rnd(a, b, nd=2):
    return round(random.uniform(a, b), nd)


def make_employee(idx, dept_cfg, snap):
    """生成一名员工在给定快照日的特征行；返回 dict + 潜在风险值(0~1)"""
    dept, teams, family, base_risk, _ = dept_cfg
    emp_id = f"EMP{idx:04d}"
    tenure_m = max(2, int(random.gauss(38, 26)))
    hire = snap - timedelta(days=int(tenure_m * 30.4))
    months_since_promo = min(tenure_m, max(0, int(random.gauss(16, 12))))
    compa = max(0.62, min(1.45, random.gauss(0.98, 0.14)))
    overtime = max(0, rnd(4, 95, 1))
    eng = max(15, min(98, int(random.gauss(68, 13))))
    eng_change = int(random.gauss(-2, 9))
    mgr_changes = random.choices([0, 1, 2, 3], weights=[52, 30, 13, 5])[0]
    perf = max(1.0, min(5.0, round(random.gauss(3.6, 0.6), 1)))
    salary_inc = max(0.0, round(random.gauss(0.045, 0.03), 3))
    team_tr = max(0.0, min(0.6, round(random.gauss(0.14, 0.08), 2)))

    # 潜在风险：系数方向参考公开研究共识（加班、薪酬带宽位置、晋升停滞、
    # 敬业度及其变化、经理更换、团队离职传染、司龄U型）
    risk = base_risk * 0.7
    risk += 0.18 * max(0.0, (overtime - 45) / 50)
    risk += 0.16 * max(0.0, (0.95 - compa) / 0.3)
    risk += 0.13 * max(0.0, (months_since_promo - 18) / 24)
    risk += 0.13 * max(0.0, (60 - eng) / 45)
    risk += 0.10 * max(0.0, (-eng_change - 5) / 20)
    risk += 0.08 * (mgr_changes >= 2)
    risk += 0.08 * max(0.0, (team_tr - 0.18) / 0.3)
    risk += 0.07 * (6 <= tenure_m <= 24)          # 1-2年新人高危
    risk -= 0.05 * (salary_inc > 0.06)
    risk = max(0.01, min(0.92, risk))

    row = {
        "employee_id": emp_id,
        "snapshot_date": snap.isoformat(),
        "employment_status": "active",
        "hire_date": hire.isoformat(),
        "department": dept,
        "team": random.choice(teams),
        "job_family": family,
        "job_level": random.choice(LEVELS),
        "location": random.choice(LOCATIONS),
        "manager_id": f"MGR{random.randint(1, 40):03d}",
        "contract_type": random.choices(["permanent", "fixed_term", "intern"], weights=[86, 11, 3])[0],
        "performance_rating": perf,
        "performance_change": round(random.gauss(0, 0.4), 1),
        "salary_band": random.choice(BANDS),
        "compa_ratio": round(compa, 2),
        "salary_increase_12m": salary_inc,
        "promotion_count_36m": random.choices([0, 1, 2], weights=[55, 36, 9])[0],
        "months_since_promotion": months_since_promo,
        "internal_move_count_24m": random.choices([0, 1, 2], weights=[74, 21, 5])[0],
        "manager_change_count_12m": mgr_changes,
        "training_hours_12m": rnd(0, 60, 1),
        "career_conversation_6m": random.choices(["true", "false"], weights=[45, 55])[0],
        "overtime_hours_3m": overtime,
        "absence_days_12m": rnd(0, 12, 1),
        "leave_balance_days": rnd(0, 15, 1),
        "engagement_score": eng,
        "engagement_survey_date": (snap - timedelta(days=random.randint(20, 70))).isoformat(),
        "engagement_change": eng_change,
        "recognition_count_6m": random.choices([0, 1, 2, 3], weights=[42, 34, 17, 7])[0],
        "project_load_index": rnd(0.6, 1.8),
        "team_turnover_rate_12m": team_tr,
        "critical_role": random.choices(["true", "false"], weights=[12, 88])[0],
    }
    return row, risk


def label_by_formula(status, term_date, term_type, snap, window_end, obs_end):
    """90天自愿离职标签公式（与 core/scoring.py 中实现保持一致，用于生成一致数据）"""
    if status != "active":
        return ""
    if term_date:
        if snap < term_date <= window_end:
            if term_type == "voluntary":
                return "true"
            return ""            # 窗口内竞争事件 → 排除
        # 窗口外的终止事件：窗口本身被完整观察且窗口内无事件 → false
    if obs_end >= window_end:
        return "false"
    return ""


def build_training():
    rows = []
    idx = 1
    for dept_cfg in DEPTS:
        n = dept_cfg[4] + random.randint(2, 6)   # 训练期人数略多
        for _ in range(n):
            row, risk = make_employee(idx, dept_cfg, TRAIN_SNAP)
            idx += 1
            term_date, term_type = "", ""
            r = random.random()
            if r < risk * 0.85:   # 窗口内自愿离职（正样本）
                d = TRAIN_SNAP + timedelta(days=random.randint(10, 89))
                term_date, term_type = d.isoformat(), "voluntary"
            elif r < risk * 0.85 + 0.02:   # 竞争事件 → 排除
                d = TRAIN_SNAP + timedelta(days=random.randint(15, 85))
                term_date = d.isoformat()
                term_type = random.choice(["involuntary", "contract_end", "retirement"])
            elif r < risk * 0.85 + 0.05:   # 窗口后自愿离职 → false
                d = TRAIN_WINDOW_END + timedelta(days=random.randint(2, 60))
                term_date, term_type = d.isoformat(), "voluntary"
            if random.random() < 0.02:
                row["employment_status"] = "on_leave"   # 非active → 标签为空
            row["termination_date"] = term_date
            row["termination_type"] = term_type
            td = date.fromisoformat(term_date) if term_date else None
            row["label_voluntary_exit_90d"] = label_by_formula(
                row["employment_status"], td, term_type, TRAIN_SNAP, TRAIN_WINDOW_END, OBS_END)
            rows.append(row)

    # 预埋边界样例（第90天=true / 第91天=false 的口径演示）
    b1, _ = make_employee(idx, DEPTS[0], TRAIN_SNAP); idx += 1
    b1["termination_date"] = TRAIN_WINDOW_END.isoformat()          # 第90天 → true
    b1["termination_type"] = "voluntary"
    b1["label_voluntary_exit_90d"] = "true"
    b2, _ = make_employee(idx, DEPTS[1], TRAIN_SNAP); idx += 1
    b2["termination_date"] = (TRAIN_WINDOW_END + timedelta(days=1)).isoformat()  # 第91天 → false
    b2["termination_type"] = "voluntary"
    b2["label_voluntary_exit_90d"] = "false"
    rows.extend([b1, b2])

    # 预埋 QA-003（第7行 hire_date=2027-01-01）与 QA-004（第9行 termination 早于快照）
    rows[6]["hire_date"] = "2027-01-01"
    rows[8]["termination_date"] = "2025-11-30"
    rows[8]["termination_type"] = "voluntary"
    return rows, idx


def build_scoring(start_idx):
    rows = []
    risks = {}
    idx = start_idx
    for dept_cfg in DEPTS:
        for _ in range(dept_cfg[4]):
            row, risk = make_employee(idx, dept_cfg, SCORE_SNAP)
            idx += 1
            if random.random() < 0.03:
                row["employment_status"] = "on_leave"   # 应被排除并显示原因
            rows.append(row)
            risks[row["employee_id"]] = risk
    # 让约6%的员工关键特征大面积缺失 → 演示"不可评分"
    for row in random.sample(rows, max(1, len(rows) * 6 // 100)):
        for f in ["performance_rating", "compa_ratio", "engagement_score", "engagement_survey_date",
                  "overtime_hours_3m", "months_since_promotion", "salary_increase_12m",
                  "manager_change_count_12m", "team_turnover_rate_12m", "engagement_change",
                  "performance_change", "training_hours_12m", "project_load_index",
                  "recognition_count_6m", "absence_days_12m", "leave_balance_days"]:
            row[f] = ""

    # 预埋异常（行号=去表头后从1数）
    rows[11]["employee_id"] = ""                     # QA-001 第12行 缺员工ID → block
    rows[17]["employment_status"] = "working"        # QA-002 第18行 未知枚举 → 需映射
    rows[21]["engagement_score"] = ""                # QA-007 第22行 敬业度缺失 → warning
    rows[21]["engagement_survey_date"] = ""
    rows[24]["department"] = ""                      # QA-008 第25行 部门缺失 → block
    return rows, risks


def build_history(scoring_rows):
    """两期快照，包含与评分同口径的全部比较字段（趋势重算需同口径特征，
    否则历史行按不可评分口径无法参与趋势计算）。
    第二期(2026-06-30)与当前评分一致；第一期(2026-03-31)按业务逻辑回溯：
    风险特征普遍更温和 → 高风险占比低于当期，形成"风险上升"的可解释趋势。"""
    def _num(h, key):
        try:
            return float(h.get(key, ""))
        except (TypeError, ValueError):
            return None

    rows = []
    for r in scoring_rows:
        if not r["employee_id"] or not r["department"]:
            continue
        if r["employment_status"] not in ("active", "on_leave", "terminated"):
            continue          # 预埋的枚举异常只保留在 current_scoring（与QA清单一致）
        for snap in HIST_SNAPS:
            if date.fromisoformat(r["hire_date"]) > snap:
                continue          # 快照日尚未入职的员工不应出现在该期快照
            h = {k: r.get(k, "") for k in FIELDS_COMMON}
            h["snapshot_date"] = snap.isoformat()
            if snap == HIST_SNAPS[0]:
                eng, ch = _num(h, "engagement_score"), _num(h, "engagement_change")
                if eng is not None:
                    h["engagement_score"] = int(min(98, eng - (ch or 0)))
                    h["engagement_change"] = int(random.gauss(0, 4))
                if h.get("engagement_survey_date"):
                    h["engagement_survey_date"] = (snap - timedelta(days=random.randint(25, 60))).isoformat()
                mp = _num(h, "months_since_promotion")
                if mp is not None:
                    h["months_since_promotion"] = max(0, int(mp) - 3)
                ot = _num(h, "overtime_hours_3m")
                if ot is not None:
                    h["overtime_hours_3m"] = round(max(0.0, ot - random.uniform(4, 16)), 1)
                mc = _num(h, "manager_change_count_12m")
                if mc is not None:
                    h["manager_change_count_12m"] = max(0, int(mc) - random.choice([0, 1]))
                tt = _num(h, "team_turnover_rate_12m")
                if tt is not None:
                    h["team_turnover_rate_12m"] = round(max(0.0, tt - 0.04), 2)
                pc = _num(h, "performance_change")
                if pc is not None:
                    h["performance_change"] = round(pc + 0.2, 1)
            rows.append(h)
    rows.sort(key=lambda x: (x["snapshot_date"], x["employee_id"]))
    # QA-006：第4行 制造 employee_id+snapshot_date 重复
    rows.insert(3, dict(rows[2]))
    return list(FIELDS_COMMON), rows


QUALITY_MANIFEST = [
    ["QA-001", "current_scoring", "12", "employee_id", "空", "block", "reject_row", "阻断该行并显示行号与必填说明"],
    ["QA-002", "current_scoring", "18", "employment_status", "working", "block", "require_mapping", "要求确认映射到active/on_leave/terminated"],
    ["QA-003", "training_data", "7", "hire_date", "2027-01-01", "block", "reject_row", "hire_date不得晚于snapshot_date"],
    ["QA-004", "training_data", "9", "termination_date", "2025-11-30", "block", "reject_row", "termination_date早于snapshot_date"],
    ["QA-005", "current_scoring", "", "label_voluntary_exit_90d", "true", "block", "reject_column", "评分数据中的标签泄漏，隔离该列"],
    ["QA-006", "history_snapshots", "4", "employee_id+snapshot_date", "重复", "block", "resolve_duplicate", "展示冲突记录，不自动覆盖"],
    ["QA-007", "current_scoring", "22", "engagement_score", "空", "warning", "allow_with_degradation", "允许导入，显示覆盖率与解释降级"],
    ["QA-008", "current_scoring", "25", "department", "空", "block", "reject_row", "不可进入组织分析；保留批次供修复"],
]

METADATA = [
    ["dataset_id", "dataset_role", "schema_version", "purpose_code", "data_cutoff_date",
     "observation_end_date", "data_owner", "source_system", "created_at"],
    ["DS-2025-1231-TRN", "training", "rr-data-v1", "RETENTION_RISK_SUPPORT", "2025-12-31",
     "2026-06-30", "People Analytics", "HRIS_DEMO", "2026-07-01T09:30:00+08:00"],
    ["DS-2026-0630-SCR", "scoring", "rr-data-v1", "RETENTION_RISK_SUPPORT", "2026-06-30",
     "", "People Analytics", "HRIS_DEMO", "2026-07-01T09:30:00+08:00"],
    ["DS-2026-0630-HIS", "history", "rr-data-v1", "RETENTION_RISK_SUPPORT", "2026-06-30",
     "", "People Analytics", "HRIS_DEMO", "2026-07-01T09:30:00+08:00"],
    ["DS-2026-0701-QAT", "quality_test", "rr-data-v1", "RETENTION_RISK_SUPPORT", "",
     "", "People Analytics", "HRIS_DEMO", "2026-07-01T09:30:00+08:00"],
]


def write_csv(path, fields, rows):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(fields)
        for r in rows:
            if isinstance(r, dict):
                w.writerow([r.get(k, "") for k in fields])
            else:
                w.writerow(r)


def main():
    os.makedirs(BASE, exist_ok=True)
    train_rows, nxt = build_training()
    score_rows, _ = build_scoring(nxt)
    hist_fields, hist_rows = build_history(score_rows)

    # current_scoring 预埋 QA-005：整列标签泄漏（列级问题，行号留空）
    scoring_fields = FIELDS_COMMON + ["label_voluntary_exit_90d"]
    for i, r in enumerate(score_rows):
        r["label_voluntary_exit_90d"] = "true" if i == 19 else ""

    write_csv(os.path.join(BASE, "training_data.csv"), FIELDS_TRAIN, train_rows)
    write_csv(os.path.join(BASE, "current_scoring.csv"), scoring_fields, score_rows)
    write_csv(os.path.join(BASE, "history_snapshots.csv"), hist_fields, hist_rows)
    write_csv(os.path.join(BASE, "quality_anomalies.csv"),
              ["scenario_id", "source_template", "row_number", "field_name", "invalid_value",
               "expected_severity", "expected_action", "expected_result"], QUALITY_MANIFEST)
    write_csv(os.path.join(BASE, "dataset_metadata.csv"), METADATA[0], METADATA[1:])

    # 同时生成单一 XLSX（五个工作表）
    try:
        from openpyxl import Workbook
        wb = Workbook()
        wb.remove(wb.active)
        sheets = [
            ("training_data", FIELDS_TRAIN, train_rows),
            ("current_scoring", scoring_fields, score_rows),
            ("history_snapshots", hist_fields, hist_rows),
            ("quality_anomalies",
             ["scenario_id", "source_template", "row_number", "field_name", "invalid_value",
              "expected_severity", "expected_action", "expected_result"], QUALITY_MANIFEST),
            ("dataset_metadata", METADATA[0], METADATA[1:]),
        ]
        for name, fields, rows in sheets:
            ws = wb.create_sheet(name)
            ws.append(fields)
            for r in rows:
                if isinstance(r, dict):
                    ws.append([r.get(k, "") for k in fields])
                else:
                    ws.append(r)
        wb.save(os.path.join(BASE, "retention_radar_sample.xlsx"))
    except ImportError:
        pass

    pos = sum(1 for r in train_rows if r["label_voluntary_exit_90d"] == "true")
    act = sum(1 for r in train_rows if r["employment_status"] == "active")
    print(f"training rows={len(train_rows)} active={act} positive={pos} rate={pos/act:.1%}")
    print(f"scoring rows={len(score_rows)}  history rows={len(hist_rows)}")


if __name__ == "__main__":
    main()

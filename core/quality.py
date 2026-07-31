# -*- coding: utf-8 -*-
"""
数据质量检查
- 严重级别两级：block / warning
- 五种处理动作（封闭枚举）：reject_row / reject_column / require_mapping /
  resolve_duplicate / allow_with_degradation
- 行号口径：去除表头后的数据行号，首个数据行为1；列级问题行号为空
"""
from datetime import date, timedelta

VALID_STATUS = {"active", "on_leave", "terminated"}
VALID_TERM_TYPE = {"voluntary", "involuntary", "retirement", "contract_end", "other", ""}
STATUS_ALIAS_HINT = {"working": "active", "在职": "active", "leave": "on_leave", "离职": "terminated"}

REQUIRED = {
    "training": ["employee_id", "snapshot_date", "employment_status", "hire_date",
                 "department", "job_family", "termination_date", "termination_type",
                 "label_voluntary_exit_90d"],
    "scoring": ["employee_id", "snapshot_date", "employment_status", "hire_date",
                "department", "job_family"],
    "history": ["employee_id", "snapshot_date", "employment_status", "hire_date", "department"],
}
# 必填字段中允许单元格为空的列（列必须存在，值按业务规则可空）
ROW_OPTIONAL_VALUE = {"termination_date", "termination_type", "label_voluntary_exit_90d"}
# 评分数据中禁止出现的标签/未来字段（QA-005 标签泄漏）
FORBIDDEN_IN_SCORING = ["termination_date", "termination_type", "label_voluntary_exit_90d"]
DIRECT_IDENTIFIERS = {
    "name", "employee_name", "full_name", "姓名", "员工姓名",
    "email", "personal_email", "邮箱", "phone", "mobile", "手机号", "电话",
    "id_card", "id_number", "身份证号", "证件号",
}


def _parse_date(v):
    try:
        return date.fromisoformat(str(v).strip()[:10])
    except (ValueError, TypeError):
        return None


def check_batch(headers, rows, dataset_role):
    """返回 issues 列表。issue: {row_number, field, value, severity, action, message}
    row_number 为 int 或 None（列级问题）。"""
    issues = []
    role = dataset_role

    # 0) 列级检查：必填列缺失 / 评分数据标签泄漏
    for col in REQUIRED.get(role, []):
        if col not in headers:
            issues.append(dict(row_number=None, field=col, value="(整列缺失)", severity="block",
                               action="reject_row", scope="column_missing",
                               message="模板必填列 %s 缺失：请对照模板补充该列或完成字段映射后重新上传" % col))
    if role == "scoring":
        for col in FORBIDDEN_IN_SCORING:
            if col in headers:
                has_value = any(str(r.get(col, "")).strip() not in ("", "false") for r in rows)
                issues.append(dict(row_number=None, field=col, value="存在取值" if has_value else "空列",
                                   severity="block" if has_value else "warning",
                                   action="reject_column",
                                   message="评分数据不得包含标签/离职结果字段 %s（未来信息泄漏），系统将隔离该列后继续" % col))
    for col in headers:
        if str(col).strip().lower() in DIRECT_IDENTIFIERS or str(col).strip() in DIRECT_IDENTIFIERS:
            issues.append(dict(row_number=None, field=col, value="检测到直接标识字段",
                               severity="block", action="reject_column",
                               message="直接标识字段 %s 不进入分析库、模型或页面；系统将隔离该列后继续" % col))

    seen_keys = {}
    team_departments = {}
    active_n = 0
    for i, r in enumerate(rows, start=1):
        emp = str(r.get("employee_id", "")).strip()
        snap = _parse_date(r.get("snapshot_date"))
        # 1) 必填值缺失
        for col in REQUIRED.get(role, []):
            if col not in headers or col in ROW_OPTIONAL_VALUE:
                continue
            if str(r.get(col, "")).strip() == "":
                issues.append(dict(row_number=i, field=col, value="空", severity="block",
                                   action="reject_row",
                                   message="第%d行必填字段 %s 为空，该行被阻断（可下载错误清单修复后重新上传）" % (i, col)))
        # 2) 枚举校验（未知值要求映射确认，不自动翻译）
        st = str(r.get("employment_status", "")).strip()
        if st == "active":
            active_n += 1
        if st and st not in VALID_STATUS:
            hint = STATUS_ALIAS_HINT.get(st.lower())
            issues.append(dict(row_number=i, field="employment_status", value=st, severity="block",
                               action="require_mapping", suggest=hint,
                               message="第%d行 employment_status=%s 不在标准枚举内%s" %
                                       (i, st, "，建议映射为 %s（需人工确认）" % hint if hint else "，请确认映射")))
        tt = str(r.get("termination_type", "")).strip()
        if role == "training" and tt not in VALID_TERM_TYPE:
            issues.append(dict(row_number=i, field="termination_type", value=tt, severity="block",
                               action="require_mapping",
                               message="第%d行 termination_type=%s 不在标准枚举内，不得自动视为 voluntary" % (i, tt)))
        team = str(r.get("team", "")).strip()
        dept = str(r.get("department", "")).strip()
        if team and dept:
            team_departments.setdefault(team, set()).add(dept)
        # 3) 日期逻辑
        hire = _parse_date(r.get("hire_date"))
        if str(r.get("hire_date", "")).strip() and hire is None:
            issues.append(dict(row_number=i, field="hire_date", value=r.get("hire_date"),
                               severity="block", action="reject_row",
                               message="第%d行 hire_date 非法（应为YYYY-MM-DD）" % i))
        if hire and snap and hire > snap:
            issues.append(dict(row_number=i, field="hire_date", value=str(r.get("hire_date")),
                               severity="block", action="reject_row",
                               message="第%d行 hire_date 晚于 snapshot_date，时间逻辑非法，该行被阻断" % i))
        term = _parse_date(r.get("termination_date"))
        if str(r.get("termination_date", "")).strip() and term is None:
            issues.append(dict(row_number=i, field="termination_date", value=r.get("termination_date"),
                               severity="block", action="reject_row",
                               message="第%d行 termination_date 非法日期" % i))
        if term and snap and term <= snap:
            issues.append(dict(row_number=i, field="termination_date", value=str(r.get("termination_date")),
                               severity="block", action="reject_row",
                               message="第%d行 termination_date 早于或等于 snapshot_date（标签口径要求必须晚于快照日）" % i))
        if role == "training":
            label = str(r.get("label_voluntary_exit_90d", "")).strip().lower()
            if label not in {"", "true", "false"}:
                issues.append(dict(row_number=i, field="label_voluntary_exit_90d", value=label,
                                   severity="block", action="require_mapping",
                                   message="第%d行标签必须为 true/false/空，不得自动猜测" % i))
            if label == "true" and not (
                    term and snap and snap < term <= snap + timedelta(days=90)
                    and tt == "voluntary"):
                issues.append(dict(row_number=i, field="label_voluntary_exit_90d", value=label,
                                   severity="block", action="reject_row",
                                   message="第%d行标签与90天内自愿离职事实不一致，该行被阻断" % i))
            if label == "false" and snap and date.today() < snap + timedelta(days=90):
                issues.append(dict(row_number=i, field="label_voluntary_exit_90d", value=label,
                                   severity="block", action="reject_row",
                                   message="第%d行观察窗尚未成熟，不得将未观察到离职当作负样本" % i))
        # 4) 唯一键重复（employee_id + snapshot_date）
        if emp and snap:
            key = (emp, snap.isoformat())
            if key in seen_keys:
                issues.append(dict(row_number=i, field="employee_id+snapshot_date",
                                   value="%s@%s（与第%d行重复）" % (emp, snap, seen_keys[key]),
                                   severity="block", action="resolve_duplicate",
                                   message="第%d行与第%d行唯一键重复，展示冲突记录，不自动覆盖" % (i, seen_keys[key])))
            else:
                seen_keys[key] = i
        # 5) 选填字段缺失 → 覆盖率/解释降级警告
        if role == "scoring" and "engagement_score" in headers and str(r.get("engagement_score", "")).strip() == "":
            issues.append(dict(row_number=i, field="engagement_score", value="空", severity="warning",
                               action="allow_with_degradation",
                               message="第%d行敬业度缺失：允许导入，该员工解释能力降级并计入覆盖率提示" % i))
    for team, departments in team_departments.items():
        if len(departments) > 1:
            issues.append(dict(row_number=None, field="department+team", value=team,
                               severity="warning", action="allow_with_degradation",
                               message="团队 %s 同时归属多个部门（%s），组织下钻按当前文件关系展示，请核对主数据"
                                       % (team, "、".join(sorted(departments)))))
    if rows and active_n < 10:
        issues.append(dict(row_number=None, field="sample_coverage", value=str(active_n),
                           severity="warning", action="allow_with_degradation",
                           message="当前在职样本仅%d人，低于默认小样本阈值10；允许完成质量检查，但组织细分将被抑制"
                                   % active_n))
    return issues


def summarize(issues):
    blocks = [x for x in issues if x["severity"] == "block"]
    warnings = [x for x in issues if x["severity"] == "warning"]
    blocked_rows = sorted({x["row_number"] for x in blocks
                           if x["row_number"] and x["action"] in ("reject_row", "resolve_duplicate")})
    mapping_rows = sorted({x["row_number"] for x in blocks if x["action"] == "require_mapping" and x["row_number"]})
    rejected_columns = sorted({x["field"] for x in blocks if x["action"] == "reject_column"})
    return {"n_block": len(blocks), "n_warning": len(warnings),
            "blocked_rows": blocked_rows, "mapping_rows": mapping_rows,
            "rejected_columns": rejected_columns}

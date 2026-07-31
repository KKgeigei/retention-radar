# -*- coding: utf-8 -*-
"""CSV/XLSX 解析与模板下载。"""
import csv
import io

ROLE_SHEETS = {"training": "training_data", "scoring": "current_scoring",
               "history": "history_snapshots"}

# 常见客户字段名 → 系统标准字段。这里只做字段语义推荐，最终仍需用户在批次页确认。
HEADER_ALIASES = {
    "员工编号": "employee_id", "员工id": "employee_id", "employee_no": "employee_id",
    "快照日期": "snapshot_date", "数据日期": "snapshot_date",
    "在职状态": "employment_status", "雇佣状态": "employment_status",
    "入职日期": "hire_date", "部门": "department", "团队": "team",
    "岗位族": "job_family", "职族": "job_family", "职级": "job_level",
    "地点": "location", "离职日期": "termination_date",
    "离职类型": "termination_type", "敬业度": "engagement_score",
    "近3月加班时长": "overtime_hours_3m", "薪酬带宽位置": "compa_ratio",
}
MAPPING_VERSION = "header-alias-v1"


def normalize_field_names(headers, rows):
    """推荐并应用安全的表头别名，返回标准表头、标准行及待人工确认的映射记录。

    映射后若两个源字段落到同一标准字段，直接阻断，避免静默覆盖。
    """
    normalized, mappings, seen = [], [], {}
    for source in headers:
        clean = str(source or "").strip()
        target = HEADER_ALIASES.get(clean.lower(), HEADER_ALIASES.get(clean, clean))
        if target in seen and seen[target] != clean:
            raise ValueError("字段映射冲突：%s 与 %s 都映射到 %s，请保留一个字段后重试"
                             % (seen[target], clean, target))
        seen[target] = clean
        normalized.append(target)
        if target != clean:
            mappings.append({"source": clean, "target": target, "version": MAPPING_VERSION})
    if not mappings:
        return normalized, rows, []
    out = []
    for row in rows:
        converted = {}
        for source, target in zip(headers, normalized):
            converted[target] = row.get(source, "")
        out.append(converted)
    return normalized, out, mappings


def parse_upload(file_storage, dataset_role):
    """解析上传文件 → (headers, rows[dict])。XLSX 按角色读取同名工作表（不静默读取其他表）。"""
    name = (file_storage.filename or "").lower()
    raw = file_storage.read()
    if len(raw) > 50 * 1024 * 1024:
        raise ValueError("文件超过50MB建议上限，请拆分后上传")
    if name.endswith(".xlsx"):
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        target = ROLE_SHEETS.get(dataset_role)
        if target and target in wb.sheetnames:
            ws = wb[target]
        elif len(wb.sheetnames) == 1:
            ws = wb[wb.sheetnames[0]]
        else:
            raise ValueError("XLSX 中未找到工作表 %s；本次导入角色为 %s，系统不会猜测其他工作表用途"
                             % (target, dataset_role))
        it = ws.iter_rows(values_only=True)
        headers = [str(c).strip() if c is not None else "" for c in next(it)]
        rows = []
        for vals in it:
            if vals is None or all(v in (None, "") for v in vals):
                continue
            rows.append({h: _cell(v) for h, v in zip(headers, vals)})
        return headers, rows
    if name.endswith(".csv"):
        text = raw.decode("utf-8-sig", errors="replace")
        reader = csv.DictReader(io.StringIO(text))
        headers = [h.strip() for h in (reader.fieldnames or [])]
        rows = [{(k.strip() if k else k): (v.strip() if isinstance(v, str) else ("" if v is None else str(v)))
                 for k, v in r.items() if k is not None} for r in reader]
        return headers, rows
    raise ValueError("仅支持 UTF-8 CSV 或 XLSX 文件（当前文件：%s）" % (file_storage.filename or "未知"))


def _cell(v):
    if v is None:
        return ""
    if hasattr(v, "isoformat"):          # date/datetime
        return v.isoformat()[:10]
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def rows_to_csv(headers, rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(headers)
    for r in rows:
        w.writerow([r.get(h, "") for h in headers])
    return "﻿" + buf.getvalue()

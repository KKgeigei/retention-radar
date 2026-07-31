# -*- coding: utf-8 -*-
"""跨视图共享的只读查询与聚合助手。"""
import json
from datetime import date

from core import db
from core.scoring import MODEL_VERSION, score_employee
from webapp import active_thresholds


def latest_batch(conn, role, status="可分析"):
    return conn.execute("SELECT * FROM batches WHERE dataset_role=? AND status=? ORDER BY id DESC",
                        (role, status)).fetchone()


def latest_run(conn):
    return conn.execute("SELECT * FROM runs WHERE status='已发布' ORDER BY id DESC").fetchone()


def dept_breakdown(conn, run_id, min_group, dept=None):
    """部门/团队聚合 + 小样本抑制。返回 (rows, suppressed)"""
    field = "team" if dept else "department"
    where = " AND department=?" if dept else ""
    args = [run_id] + ([dept] if dept else [])
    rows, suppressed = [], []
    for r in conn.execute(
            "SELECT %s g, COUNT(*) n,"
            " SUM(band='high') high_n, SUM(band='mid') mid_n, SUM(band='low') low_n,"
            " SUM(band='unscorable') uns_n, AVG(CASE WHEN score IS NOT NULL THEN score END) avg_score"
            " FROM predictions WHERE run_id=?%s AND band!='excluded' GROUP BY %s ORDER BY high_n*1.0/COUNT(*) DESC"
            % (field, where, field), args).fetchall():
        name = r["g"] or "（未分配）"
        if r["n"] < min_group:
            suppressed.append(name)
            continue
        scored = r["high_n"] + r["mid_n"] + r["low_n"]
        rows.append({"department": name, "n": r["n"], "scored_n": scored,
                     "high_n": r["high_n"], "mid_n": r["mid_n"], "low_n": r["low_n"],
                     "uns_n": r["uns_n"],
                     "high_rate": (r["high_n"] / scored) if scored else 0,
                     "avg_score": round(r["avg_score"], 2) if r["avg_score"] else None})
    return rows, suppressed


def run_metrics(conn, run, dept=None):
    """dept 非空时按部门范围从预测明细重算指标（HRBP/业务经理的授权范围视图）。"""
    if dept is None:
        st = json.loads(run["stats"])
    else:
        r = conn.execute(
            "SELECT SUM(band='low') low, SUM(band='mid') mid, SUM(band='high') high,"
            " SUM(band='unscorable') unscorable, SUM(band='excluded') excluded"
            " FROM predictions WHERE run_id=? AND department=?", (run["id"], dept)).fetchone()
        st = {k: (r[k] or 0) for k in ("low", "mid", "high", "unscorable", "excluded")}
    scored = st["low"] + st["mid"] + st["high"]
    in_scope = scored + st["unscorable"]
    return {"cutoff": run["data_cutoff_date"] or run["snapshot_date"],
            "snapshot": run["snapshot_date"], "window_days": run["window_days"],
            "in_scope": in_scope, "scored": scored,
            "coverage": (round(scored / in_scope, 3) if in_scope else 0) if dept else st.get("coverage", 0),
            "high_n": st["high"], "mid_n": st["mid"],
            "low_n": st["low"], "unscorable_n": st["unscorable"], "excluded_n": st.get("excluded", 0),
            "high_rate": (st["high"] / scored) if scored else 0,
            "min_group": db.cfg(conn, "min_group_size", "10")}


def scored_results(conn, run_id, dept=None):
    q = "SELECT band,contributions FROM predictions WHERE run_id=?" + (" AND department=?" if dept else "")
    args = (run_id, dept) if dept else (run_id,)
    out = []
    for p in conn.execute(q, args):
        out.append({"band": p["band"], "contributions": json.loads(p["contributions"])})
    return out


def history_trend(conn, dept=None):
    """基于历史快照重算风险，并计算敬业度均值走势；dept 限定范围"""
    hb = latest_batch(conn, "history")
    if not hb:
        return None
    th = active_thresholds(conn)
    snaps = {}
    for r in db.batch_rows(conn, hb["id"]):
        if r.get("employment_status") != "active":
            continue
        if dept and r.get("department") != dept:
            continue
        s = r.get("snapshot_date", "")
        d = snaps.setdefault(s, {"n": 0, "eng_sum": 0, "eng_n": 0, "risk_sum": 0, "risk_n": 0})
        d["n"] += 1
        try:
            d["eng_sum"] += float(r.get("engagement_score")); d["eng_n"] += 1
        except (TypeError, ValueError):
            pass
        res = score_employee(r, th)
        if res["score"] is not None:
            d["risk_sum"] += res["score"]; d["risk_n"] += 1
            d["high_n"] = d.get("high_n", 0) + (res["band"] == "high")
    pts = []
    for s in sorted(snaps):
        d = snaps[s]
        pts.append({"snapshot": s, "n": d["n"],
                    "avg_engagement": round(d["eng_sum"] / d["eng_n"], 1) if d["eng_n"] else None,
                    "avg_risk": round(d["risk_sum"] / d["risk_n"], 3) if d["risk_n"] else None,
                    "high_rate": round(d.get("high_n", 0) / d["risk_n"] * 100, 1) if d["risk_n"] else None})
    if len(pts) < 2:
        return None
    return {"points": pts, "note": "基于历史快照按当前模型重算（%s），仅两期数据时展示两点对比" % MODEL_VERSION}


def employee_history(conn, employee_id):
    hb = latest_batch(conn, "history")
    if not hb:
        return []
    th = active_thresholds(conn)
    out = []
    for r in db.batch_rows(conn, hb["id"]):
        if r.get("employee_id") == employee_id:
            res = score_employee(r, th)
            out.append({"snapshot": r.get("snapshot_date"), "engagement": r.get("engagement_score"),
                        "risk": res["score"]})
    return sorted(out, key=lambda x: x["snapshot"])


def actions_stats(conn):
    today = date.today().isoformat()
    r = conn.execute(
        "SELECT SUM(status='进行中') o, SUM(status='已完成') d,"
        " SUM(status='进行中' AND due_date<?) ov FROM actions", (today,)).fetchone()
    return {"open": r["o"] or 0, "done": r["d"] or 0, "overdue": r["ov"] or 0}


def action_effect(conn):
    """行动效果观察：基线=行动创建时点的当期风险；观察窗=下一评分周期（90天）。相关非因果。"""
    r1 = conn.execute("SELECT COUNT(DISTINCT case_id) c FROM actions WHERE case_id IS NOT NULL").fetchone()["c"]
    r2 = conn.execute("SELECT COUNT(*) c FROM cases WHERE band='high'").fetchone()["c"]
    confirmed = conn.execute("SELECT COUNT(*) c FROM cases WHERE status='已确认'").fetchone()["c"]
    done = conn.execute("SELECT COUNT(*) c FROM actions WHERE case_id IS NOT NULL AND status='已完成'").fetchone()["c"]
    cov = conn.execute("SELECT AVG(score) v FROM cases WHERE id IN"
                       " (SELECT DISTINCT case_id FROM actions WHERE case_id IS NOT NULL)").fetchone()["v"]
    uncov = conn.execute("SELECT AVG(score) v FROM cases WHERE band IN ('high','mid') AND id NOT IN"
                         " (SELECT DISTINCT case_id FROM actions WHERE case_id IS NOT NULL)").fetchone()["v"]
    return {"covered_cases": r1, "high_cases": r2, "confirmed": confirmed, "done": done,
            "avg_covered": round(cov, 2) if cov else None,
            "avg_uncovered": round(uncov, 2) if uncov else None,
            "note": "基线口径：行动创建时点的当期风险指数；观察窗：下一评分周期（90天），新一期结果发布后"
                    "对同一对象自动对比风险与敬业度变化。按 Gallup 公开口径，替换一名员工的成本约为其年薪的"
                    "50%–200%，可据留任结果估算避免损失。本页展示相关变化，不构成因果证明。"}

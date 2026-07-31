"""Organization overview and insight routes."""

import os

from flask import g, redirect, render_template, request, url_for

from core import db
from core.scoring import org_drivers
from core.summary import ACTION_LIBRARY, ai_available, build_summary, polish_with_llm
from views.shared import (actions_stats, dept_breakdown, history_trend, latest_run,
                          run_metrics, scored_results)
from webapp import BASE_DIR, app, require, user_scope


@app.route("/")
@require("dashboard")
def dashboard():
    conn = db.get_conn()
    run = latest_run(conn)
    if not run:
        has_sample = os.path.exists(os.path.join(BASE_DIR, "sample_data", "current_scoring.csv"))
        conn.close()
        return render_template("empty.html", has_sample=has_sample)
    scope = user_scope()
    m = run_metrics(conn, run, scope)
    min_group = int(m["min_group"])
    depts, suppressed = dept_breakdown(conn, run["id"], min_group, dept=scope)
    drivers, driver_n = org_drivers(scored_results(conn, run["id"], scope))
    pq = "SELECT COUNT(*) c FROM cases WHERE run_id=? AND status='待复核'" + (" AND department=?" if scope else "")
    pending = conn.execute(pq, (run["id"], scope) if scope else (run["id"],)).fetchone()["c"]
    act = actions_stats(conn)
    summary_text, mode = build_summary(m, drivers, depts, act, suppressed)
    polished = polish_with_llm(summary_text)
    ai_note = None
    if polished:
        summary_text, mode = polished, "llm"
    elif ai_available():
        ai_note = "AI 服务暂不可用：以下摘要由内置可追溯规则模板生成（降级模式），全部数字来自系统计算，非 AI 功能不受影响。"
    else:
        ai_note = "未配置外部 AI 服务：以下摘要由内置可追溯规则模板生成，全部数字来自系统计算；配置 RETENTION_AI_API_KEY 后可启用大模型润色。"
    trend = history_trend(conn, scope)
    db.audit_log(conn, g.user["username"], g.user["role"], "view",
                 "dashboard:%s" % (scope or "ALL"))
    conn.close()
    return render_template("dashboard.html", run=run, m=m, depts=depts, suppressed=suppressed,
                           drivers=drivers, driver_n=driver_n, pending=pending, act=act,
                           summary_text=summary_text, summary_mode=mode, ai_note=ai_note,
                           trend=trend, min_group=min_group, scope=scope)


@app.route("/insights")
@require("insights")
def insights():
    conn = db.get_conn()
    run = latest_run(conn)
    if not run:
        conn.close()
        return redirect(url_for("dashboard"))
    scope = user_scope()
    m = run_metrics(conn, run, scope)
    min_group = int(m["min_group"])
    dept = request.args.get("dept") or None
    if scope:
        dept = scope          # 范围用户强制收敛到授权部门，忽略越权查询参数（服务端校验）
    depts, suppressed = dept_breakdown(conn, run["id"], min_group, dept)
    drivers, driver_n = org_drivers(scored_results(conn, run["id"], scope or dept))
    trend = history_trend(conn, scope)
    db.audit_log(conn, g.user["username"], g.user["role"], "view", "insights:%s" % (dept or "ALL"))
    conn.close()
    return render_template("insights.html", run=run, m=m, depts=depts, suppressed=suppressed,
                           drivers=drivers, driver_n=driver_n, dept=dept, trend=trend,
                           min_group=min_group, action_library=ACTION_LIBRARY)

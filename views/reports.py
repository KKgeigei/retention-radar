"""Management report generation, editing, polishing, and print routes."""

import json

from flask import abort, flash, g, redirect, render_template, request, url_for

from core import db
from core.scoring import MODEL_CARD, org_drivers
from core.summary import build_summary, polish_with_llm, restructure_summary
from views.shared import (actions_stats, dept_breakdown, latest_run, run_metrics,
                          scored_results)
from webapp import app, log, require


@app.route("/report", methods=["GET", "POST"])
@require("report")
def report_page():
    conn = db.get_conn()
    run = latest_run(conn)
    if not run:
        conn.close()
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        try:
            m = run_metrics(conn, run)
            depts, suppressed = dept_breakdown(conn, run["id"], int(m["min_group"]))
            drivers, _ = org_drivers(scored_results(conn, run["id"]))
            act = actions_stats(conn)
            summary_text, _ = build_summary(m, drivers, depts, act, suppressed)
            content = {"metrics": m, "depts": depts, "suppressed": suppressed,
                       "drivers": drivers, "actions": act,
                       "model_version": run["model_version"],
                       "threshold_version": run["threshold_version"],
                       "generated_at": db.now(), "run_id": run["id"]}
            cur = conn.execute(
                "INSERT INTO reports(run_id,title,scope,status,summary_text,content,created_by,created_at)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (run["id"], "组织离职风险管理摘要 · %s" % m["snapshot"], "全公司", "草稿",
                 summary_text, json.dumps(content, ensure_ascii=False), g.user["username"], db.now()))
            conn.commit()
            db.audit_log(conn, g.user["username"], g.user["role"], "report_generate",
                         "report:%d" % cur.lastrowid)
            conn.close()
            return redirect(url_for("report_edit", report_id=cur.lastrowid))
        except Exception as e:
            log.exception("report failed")
            flash("报告生成失败：%s。已保留配置，可安全重试（不会产生重复报告）。" % e)
    reports = conn.execute("SELECT * FROM reports ORDER BY id DESC").fetchall()
    conn.close()
    return render_template("report_list.html", reports=reports, run=run)


@app.route("/report/<int:report_id>", methods=["GET", "POST"])
@require("report")
def report_edit(report_id):
    conn = db.get_conn()
    r = conn.execute("SELECT * FROM reports WHERE id=?", (report_id,)).fetchone()
    if not r:
        abort(404)
    if request.method == "POST":
        text = request.form.get("summary_text", "").strip()
        conn.execute("UPDATE reports SET summary_text=?, summary_confirmed=1, status='已发布' WHERE id=?",
                     (text, report_id))
        conn.commit()
        db.audit_log(conn, g.user["username"], g.user["role"], "report_confirm",
                     "report:%d" % report_id)
        flash("摘要已确认，报告发布。可下载 PDF。")
        conn.close()
        return redirect(url_for("report_edit", report_id=report_id))
    content = json.loads(r["content"])
    conn.close()
    return render_template("report_edit.html", r=r, content=content)


@app.route("/report/<int:report_id>/polish", methods=["POST"])
@require("report")
def report_polish(report_id):
    """AI 仅组织语言；数字硬校验失败或服务不可用时自动降级为规则重组。"""
    conn = db.get_conn()
    r = conn.execute("SELECT * FROM reports WHERE id=?", (report_id,)).fetchone()
    if not r:
        conn.close()
        abort(404)
    source = request.form.get("summary_text", "").strip() or r["summary_text"]
    if not source:
        conn.close()
        flash("摘要为空，无法润色")
        return redirect(url_for("report_edit", report_id=report_id))
    polished = polish_with_llm(source)
    if polished:
        text, mode = polished, "llm"
        note = "已由 LLM 润色；所有数字经服务端一致性校验，仍需人工确认。"
    else:
        text, mode = restructure_summary(source), "template"
        note = ("AI 服务未配置或调用/数字校验失败，已降级为可追溯规则模板重组；"
                "非 AI 功能不受影响，仍需人工确认。")
    conn.execute(
        "UPDATE reports SET summary_text=?, summary_confirmed=0, status='草稿' WHERE id=?",
        (text, report_id))
    conn.commit()
    db.audit_log(conn, g.user["username"], g.user["role"], "report_ai_polish",
                 "report:%d" % report_id, "ok", mode)
    conn.close()
    flash(note)
    return redirect(url_for("report_edit", report_id=report_id, polish_mode=mode))


@app.route("/report/<int:report_id>/print")
@require("report")
def report_print(report_id):
    conn = db.get_conn()
    r = conn.execute("SELECT * FROM reports WHERE id=?", (report_id,)).fetchone()
    if not r:
        abort(404)
    if not r["summary_confirmed"]:
        flash("AI 摘要须经人工确认后方可进入正式报告")
        conn.close()
        return redirect(url_for("report_edit", report_id=report_id))
    content = json.loads(r["content"])
    db.audit_log(conn, g.user["username"], g.user["role"], "report_print", "report:%d" % report_id)
    conn.close()
    return render_template("report_print.html", r=r, content=content,
                           model_card=MODEL_CARD, printed_at=db.now())

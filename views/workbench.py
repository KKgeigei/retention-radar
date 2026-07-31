"""Risk queue, case review, and assignment routes."""

import json

from flask import abort, flash, g, redirect, render_template, request, url_for

from core import db
from core.summary import (DECISION_TO_STATUS, REVIEW_DECISIONS,
                          build_review_reason_draft, suggest_actions)
from views.shared import employee_history, latest_run
from webapp import app, current_user, require, scope_allows, scope_denied, user_scope


@app.route("/workbench")
@require("workbench")
def workbench():
    conn = db.get_conn()
    run = latest_run(conn)
    if not run:
        conn.close()
        return redirect(url_for("dashboard"))
    scope = user_scope()
    status = request.args.get("status", "")
    q = "SELECT * FROM cases WHERE run_id=?"
    args = [run["id"]]
    if scope:
        q += " AND department=?"
        args.append(scope)
    if status:
        q += " AND status=?"
        args.append(status)
    cases = conn.execute(q + " ORDER BY CASE band WHEN 'high' THEN 0 ELSE 1 END, score DESC",
                         args).fetchall()
    cq = "SELECT status, COUNT(*) c FROM cases WHERE run_id=?" + (" AND department=?" if scope else "")
    counts = {r["status"]: r["c"] for r in conn.execute(
        cq + " GROUP BY status", (run["id"], scope) if scope else (run["id"],))}
    conn.close()
    return render_template("workbench.html", cases=cases, run=run, status=status, counts=counts)


@app.route("/case/<int:case_id>", methods=["GET", "POST"])
@require("case")
def case_detail(case_id):
    conn = db.get_conn()
    c = conn.execute("SELECT * FROM cases WHERE id=?", (case_id,)).fetchone()
    if not c:
        abort(404)
    scope = user_scope()
    if scope and c["department"] != scope:      # 服务端组织范围校验：越权访问拒绝并审计
        db.audit_log(conn, g.user["username"], g.user["role"], "access_denied",
                     "case:%d(out_of_scope:%s)" % (case_id, scope), "denied")
        conn.close()
        return render_template("denied.html", u=current_user(), page="case"), 403
    if request.method == "POST":
        decision = request.form.get("decision")
        reason = request.form.get("reason", "").strip()
        human_band = request.form.get("human_band", "")
        if decision not in REVIEW_DECISIONS:
            flash("无效的复核结论")
        elif not reason:
            flash("请填写复核理由（审计要求）")
        else:
            conn.execute("INSERT INTO reviews(case_id,reviewer,decision,reason,human_band,created_at)"
                         " VALUES(?,?,?,?,?,?)",
                         (case_id, g.user["username"], decision, reason, human_band, db.now()))
            conn.execute("UPDATE cases SET status=?, updated_at=? WHERE id=?",
                         (DECISION_TO_STATUS[decision], db.now(), case_id))
            conn.commit()
            db.audit_log(conn, g.user["username"], g.user["role"], "case_review",
                         "case:%d" % case_id, "ok", "%s:%s" % (decision, reason[:80]))
            flash("复核已记录：%s（案例状态 → %s）" % (decision, DECISION_TO_STATUS[decision]))
        conn.close()
        return redirect(url_for("case_detail", case_id=case_id))
    p = conn.execute("SELECT * FROM predictions WHERE run_id=? AND employee_id=?",
                     (c["run_id"], c["employee_id"])).fetchone()
    run = conn.execute("SELECT * FROM runs WHERE id=?", (c["run_id"],)).fetchone()
    contributions = json.loads(p["contributions"]) if p else []
    review_reason_draft = build_review_reason_draft(c, run, contributions)
    # 该员工的特征快照（脱敏ID，无姓名）
    features = {}
    b = conn.execute("SELECT * FROM batches WHERE id=?", (run["batch_id"],)).fetchone()
    for r in db.batch_rows(conn, b["id"]):
        if r.get("employee_id") == c["employee_id"]:
            features = r
            break
    hist = employee_history(conn, c["employee_id"])
    reviews = conn.execute("SELECT * FROM reviews WHERE case_id=? ORDER BY id DESC", (case_id,)).fetchall()
    acts = conn.execute("SELECT * FROM actions WHERE case_id=? ORDER BY id DESC", (case_id,)).fetchall()
    suggestions = suggest_actions(contributions)
    db.audit_log(conn, g.user["username"], g.user["role"], "case_view", "case:%d" % case_id)
    conn.close()
    return render_template("case.html", c=c, p=p, run=run, contributions=contributions,
                           features=features, hist=hist, reviews=reviews, acts=acts,
                           suggestions=suggestions, decisions=REVIEW_DECISIONS,
                           review_reason_draft=review_reason_draft)


@app.route("/case/<int:case_id>/assign", methods=["POST"])
@require("case")
def case_assign(case_id):
    """设置风险案例负责人，并记录操作审计。"""
    conn = db.get_conn()
    c = conn.execute("SELECT * FROM cases WHERE id=?", (case_id,)).fetchone()
    if not c:
        conn.close()
        abort(404)
    if not scope_allows(department=c["department"]):
        return scope_denied(conn, "case:%d/assign" % case_id, "case")
    owner = request.form.get("owner", "").strip()
    if not owner:
        conn.close()
        flash("案例负责人不能为空")
        return redirect(url_for("case_detail", case_id=case_id))
    conn.execute("UPDATE cases SET owner=?, updated_at=? WHERE id=?",
                 (owner, db.now(), case_id))
    conn.commit()
    db.audit_log(conn, g.user["username"], g.user["role"], "case_assign",
                 "case:%d" % case_id, "ok", owner)
    conn.close()
    flash("案例负责人已更新：%s" % owner)
    return redirect(url_for("case_detail", case_id=case_id))

"""Conversational analysis and Copilot routes."""

from flask import abort, flash, g, jsonify, redirect, render_template, request, session, url_for

from core import db
from views.actions import _insert_action
from views.shared import latest_run, run_metrics
from webapp import ROLE_PAGES, app, current_user, require, user_scope


def _copilot_history(run):
    """当前 run 的最近5轮问答元数据（Copilot 与分析问答页共用同一会话机制）。"""
    if not run:
        return []
    return [x for x in session.get("copilot_history", []) if x.get("run_id") == run["id"]][-5:]


def _copilot_remember(run, question, result):
    history = _copilot_history(run)
    history.append({"run_id": run["id"], "question": question,
                    "intent": result.get("intent"), "topic": result.get("topic"),
                    "actions": result.get("actions", [])})
    session["copilot_history"] = history[-5:]
    return session["copilot_history"]


def _copilot_latest_actions(run):
    return next((t["actions"] for t in reversed(_copilot_history(run)) if t.get("actions")), [])


@app.route("/qa", methods=["GET", "POST"])
@require("insights")
def qa_page():
    from core.qa import answer
    conn = db.get_conn()
    run = latest_run(conn)
    if not run:
        conn.close()
        return redirect(url_for("dashboard"))
    result, question = None, ""
    if request.method == "POST":
        scope = user_scope()
        question = request.form.get("question", "").strip()[:200]
        m = run_metrics(conn, run, scope)
        result = answer(question, conn, run, m, int(m["min_group"]), scope,
                        context=_copilot_history(run))
        _copilot_remember(run, question, result)
        db.audit_log(conn, g.user["username"], g.user["role"], "qa_ask",
                     "run:%d" % run["id"], "ok" if result["answered"] else "fallback", question[:100])
    conn.close()
    return render_template("qa.html", result=result, question=question)


@app.route("/api/copilot", methods=["POST"])
def api_copilot():
    """多轮 Copilot：保留当前 run 最近5轮元数据，继承权限、范围和小样本规则。"""
    from core.qa import answer
    u = current_user()
    if not u or "insights" not in ROLE_PAGES.get(u["role"], set()):
        abort(403)
    g.user = u
    conn = db.get_conn()
    run = latest_run(conn)
    if not run:
        conn.close()
        return jsonify({"answer": "当前还没有已发布的风险结果，请先完成数据上传与预测发布。",
                        "caliber": "", "evidence": [["组织总览", "/"]]})
    scope = user_scope()
    question = (request.get_json(silent=True) or {}).get("question", "").strip()[:200]
    m = run_metrics(conn, run, scope)
    result = answer(question, conn, run, m, int(m["min_group"]), scope,
                    context=_copilot_history(run))
    history = _copilot_remember(run, question, result)
    db.audit_log(conn, u["username"], u["role"], "copilot_ask", "run:%d" % run["id"],
                 "ok" if result["answered"] else "fallback", question[:100])
    conn.close()
    return jsonify({"answer": result["answer"], "caliber": result["caliber"],
                    "evidence": [[l, url] for l, url in result["evidence"]],
                    "actions": result.get("actions", []), "history_size": len(history),
                    "can_adopt": "actions" in ROLE_PAGES.get(u["role"], set())})


@app.route("/copilot/actions/adopt", methods=["POST"])
def copilot_action_adopt():
    """把 Copilot 最近一轮的候选建议采纳为组织级草稿行动。"""
    u = current_user()
    if not u:
        return redirect(url_for("login"))
    conn = db.get_conn()
    if "actions" not in ROLE_PAGES.get(u["role"], set()):
        db.audit_log(conn, u["username"], u["role"], "access_denied",
                     "copilot_action_adopt", "denied")
        conn.close()
        abort(403)
    run = latest_run(conn)
    action_key = request.form.get("action_type", "").strip()
    requested_target = request.form.get("org_target", "").strip()
    options = _copilot_latest_actions(run)
    chosen = next((a for a in options if a.get("key") == action_key
                   and a.get("target") == requested_target), None)
    if not chosen:
        db.audit_log(conn, u["username"], u["role"], "copilot_action_adopt",
                     "invalid_suggestion", "denied")
        conn.close()
        abort(400)
    g.user = u
    target = user_scope() or requested_target or "全公司"
    _insert_action(conn, case_id=None, org_target=target)
    db.audit_log(conn, u["username"], u["role"], "copilot_action_adopt",
                 "org:%s" % target, "ok", action_key)
    conn.close()
    flash("已采纳 Copilot 建议并创建组织级草稿；请补充负责人和截止日期后推进。")
    return redirect(url_for("actions_page"))

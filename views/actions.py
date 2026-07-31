"""Individual and organization action-loop routes."""

from flask import abort, flash, g, redirect, render_template, request, url_for

from core import db
from core.summary import ACTION_LIBRARY
from views.shared import action_effect, actions_stats
from webapp import (ROLE_PAGES, app, current_user, require, scope_allows,
                    scope_denied, user_scope)


@app.route("/case/<int:case_id>/action", methods=["POST"])
@require("case")
def action_create(case_id):
    conn = db.get_conn()
    c = conn.execute("SELECT * FROM cases WHERE id=?", (case_id,)).fetchone()
    if not c:
        conn.close()
        abort(404)
    if not scope_allows(department=c["department"]):
        return scope_denied(conn, "case:%d/action" % case_id, "actions")
    if c["status"] != "已确认":
        flash("风险案例须先经人工复核确认，方可创建个体级行动")
        conn.close()
        return redirect(url_for("case_detail", case_id=case_id))
    _insert_action(conn, case_id=case_id, org_target="")
    conn.close()
    return redirect(url_for("case_detail", case_id=case_id))


@app.route("/actions/create_org", methods=["POST"])
@require("actions")
def action_create_org():
    conn = db.get_conn()
    target = request.form.get("org_target", "组织级").strip()
    if user_scope():
        target = user_scope()  # 范围用户不得通过篡改表单创建跨部门组织行动
    _insert_action(conn, case_id=None, org_target=target)
    conn.close()
    return redirect(url_for("actions_page"))


def _insert_action(conn, case_id, org_target):
    lib = {a["key"]: a for a in ACTION_LIBRARY}
    a = lib.get(request.form.get("action_type"), ACTION_LIBRARY[0])
    owner = request.form.get("owner", "").strip()
    due = request.form.get("due_date", "").strip()
    goal = request.form.get("goal", "").strip() or a["how"]
    if not owner or not due:
        flash("行动必须指定负责人与截止日期（缺失时仅能保存草稿）")
        status = "草稿"
    else:
        status = "进行中"
    conn.execute(
        "INSERT INTO actions(case_id,org_target,action_type,title,goal,owner,due_date,status,"
        "metric,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (case_id, org_target, a["key"], a["name"], goal, owner, due, status,
         a["metric"], g.user["username"], db.now(), db.now()))
    conn.commit()
    db.audit_log(conn, g.user["username"], g.user["role"], "action_create",
                 "case:%s/%s" % (case_id, org_target), "ok", a["name"])
    flash("行动已创建：%s（%s）" % (a["name"], status))


@app.route("/actions", methods=["GET"])
def actions_page():
    u = current_user()
    if not u:
        return redirect(url_for("login"))
    page = "actions" if u["role"] in ("hr_head", "hrbp") else "actions_org"
    if page not in ROLE_PAGES.get(u["role"], set()):
        return render_template("denied.html", u=u, page="actions"), 403
    g.user = u
    conn = db.get_conn()
    scope = user_scope()
    if u["role"] == "manager":      # 经理仅见组织级行动，且不见个体ID；范围用户限本部门
        q = "SELECT * FROM actions WHERE case_id IS NULL"
        args = []
        if scope:
            q += " AND org_target IN (?, '全公司')"
            args.append(scope)
        acts = conn.execute(q + " ORDER BY id DESC", args).fetchall()
    elif scope:                     # HRBP：本部门的个体行动 + 本部门/全公司的组织行动
        acts = conn.execute(
            "SELECT a.* FROM actions a LEFT JOIN cases c ON a.case_id=c.id"
            " WHERE (a.case_id IS NOT NULL AND c.department=?)"
            " OR (a.case_id IS NULL AND a.org_target IN (?, '全公司'))"
            " ORDER BY a.id DESC", (scope, scope)).fetchall()
    else:
        acts = conn.execute("SELECT * FROM actions ORDER BY id DESC").fetchall()
    if scope:
        editable_action_ids = {
            r["id"] for r in conn.execute(
                "SELECT a.id FROM actions a LEFT JOIN cases c ON a.case_id=c.id "
                "WHERE (a.case_id IS NOT NULL AND c.department=?) "
                "OR (a.case_id IS NULL AND a.org_target=?)", (scope, scope)).fetchall()
        }
    else:
        editable_action_ids = {a["id"] for a in acts}
    stats = actions_stats(conn)
    effect = action_effect(conn)
    conn.close()
    return render_template("actions.html", acts=acts, stats=stats, effect=effect,
                           action_library=ACTION_LIBRARY, is_mgr=(u["role"] == "manager"),
                           editable_action_ids=editable_action_ids)


@app.route("/actions/<int:action_id>/update", methods=["POST"])
@require("actions")
def action_update(action_id):
    conn = db.get_conn()
    a = conn.execute(
        "SELECT a.*, c.department case_department FROM actions a "
        "LEFT JOIN cases c ON a.case_id=c.id WHERE a.id=?", (action_id,)).fetchone()
    if not a:
        conn.close()
        abort(404)
    allowed = (scope_allows(department=a["case_department"]) if a["case_id"]
               else scope_allows(org_target=a["org_target"]))
    if not allowed:
        return scope_denied(conn, "action:%d" % action_id, "actions")
    status = request.form.get("status")
    outcome = request.form.get("outcome", "").strip()
    if status not in {"草稿", "进行中", "已完成", "已取消"}:
        flash("无效的行动状态")
    elif status == "已完成" and not outcome:
        flash("关闭行动必须填写结果摘要")
    else:
        conn.execute("UPDATE actions SET status=?, outcome=?, updated_at=? WHERE id=?",
                     (status, outcome, db.now(), action_id))
        conn.commit()
        db.audit_log(conn, g.user["username"], g.user["role"], "action_update",
                     "action:%d" % action_id, "ok", status)
        flash("行动状态已更新")
    conn.close()
    return redirect(url_for("actions_page"))

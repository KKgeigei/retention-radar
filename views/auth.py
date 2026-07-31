"""Authentication, session, health-check, and fallback routes."""

from flask import flash, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash

from core import db
from core.scoring import MODEL_VERSION
from webapp import APP_VERSION, app, current_user


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        conn = db.get_conn()
        row = conn.execute("SELECT * FROM users WHERE username=?",
                           (request.form.get("username", "").strip(),)).fetchone()
        if row and check_password_hash(row["password_hash"], request.form.get("password", "")):
            session["user"] = {"username": row["username"], "display_name": row["display_name"],
                               "role": row["role"], "org_scope": row["org_scope"] or "ALL"}
            session.pop("copilot_history", None)
            db.audit_log(conn, row["username"], row["role"], "login", "session")
            conn.close()
            if row["role"] == "admin":
                home = url_for("admin")
            elif row["role"] == "compliance":
                home = url_for("governance")
            else:
                home = url_for("dashboard")
            return redirect(request.args.get("next") or home)
        db.audit_log(conn, request.form.get("username", "?"), "-", "login_failed", "session", "denied")
        conn.close()
        flash("用户名或口令错误")
    return render_template("login.html", demo_users=db.DEMO_USERS)


@app.route("/logout")
def logout():
    u = current_user()
    if u:
        conn = db.get_conn()
        db.audit_log(conn, u["username"], u["role"], "logout", "session")
        conn.close()
    session.clear()
    return redirect(url_for("login"))


@app.route("/healthz")
def healthz():
    """运维健康检查：无需认证，不暴露业务数据。"""
    conn = db.get_conn()
    try:
        conn.execute("SELECT 1")
        db_ok = True
    except Exception:
        db_ok = False
    finally:
        conn.close()
    return jsonify({"status": "ok" if db_ok else "degraded", "version": APP_VERSION,
                    "model": MODEL_VERSION}), (200 if db_ok else 503)


@app.errorhandler(404)
def nf(e):
    return render_template("denied.html", u=current_user(), page="404"), 404

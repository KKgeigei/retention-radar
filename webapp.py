# -*- coding: utf-8 -*-
"""Flask 应用实例与跨领域 Web 基础设施。"""
import logging
import os
from functools import wraps

from flask import (Flask, abort, g, redirect, render_template, request, session,
                   url_for)

from core import db
from core.scoring import (BAND_LABELS, MODEL_VERSION, PREDICTION_WINDOW_DAYS,
                          THRESHOLDS)
from core.summary import ai_available

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
try:
    with open(os.path.join(BASE_DIR, "VERSION")) as _f:
        APP_VERSION = _f.read().strip()
except OSError:
    APP_VERSION = "unknown"

app = Flask(__name__)


def _load_or_create_secret():
    """会话密钥：环境变量优先；否则首启生成随机密钥并落盘（不入库、不进版本库）。"""
    env = os.environ.get("RETENTION_SECRET")
    if env:
        return env
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".secret_key")
    if os.path.exists(path):
        with open(path) as f:
            return f.read().strip()
    import secrets
    key = secrets.token_hex(32)
    with open(path, "w") as f:
        f.write(key)
    os.chmod(path, 0o600)
    return key


app.secret_key = _load_or_create_secret()

os.makedirs(os.path.join(BASE_DIR, "logs"), exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[logging.FileHandler(os.path.join(BASE_DIR, "logs", "app.log"), encoding="utf-8"),
              logging.StreamHandler()])
log = logging.getLogger("retention_radar")

ROLE_PAGES = {
    "admin": {"admin", "model", "batches", "upload"},
    "hr_head": {"dashboard", "insights", "workbench", "case", "actions", "report",
                "model", "batches", "upload"},
    "hrbp": {"dashboard", "insights", "workbench", "case", "actions", "model"},
    "manager": {"dashboard", "insights", "actions_org", "model"},
    "analyst": {"dashboard", "insights", "model", "batches", "upload"},
    "compliance": {"governance", "model"},
}


def user_scope():
    """组织范围：None=全公司；否则返回被授权的部门名。所有数据查询按此收敛（服务端强制）。"""
    u = current_user() or {}
    s = u.get("org_scope") or "ALL"
    return None if s == "ALL" else s


def scope_allows(department=None, org_target=None):
    """服务端对象级权限：范围用户只能操作本部门的案例/行动。"""
    scope = user_scope()
    if scope is None:
        return True
    if department is not None:
        return department == scope
    return org_target == scope


def scope_denied(conn, obj, page):
    u = current_user()
    db.audit_log(conn, u["username"], u["role"], "access_denied", obj, "denied",
                 "组织范围=%s" % (user_scope() or "ALL"))
    conn.close()
    return render_template("denied.html", u=u, page=page), 403


def current_user():
    """读取当前用户并与数据库权限同步，确保撤权/改范围在下一请求生效。"""
    if hasattr(g, "auth_user"):
        return g.auth_user
    cached = session.get("user")
    if not cached:
        g.auth_user = None
        return None
    conn = db.get_conn()
    row = conn.execute("SELECT username,display_name,role,org_scope FROM users WHERE username=?",
                       (cached.get("username"),)).fetchone()
    conn.close()
    if not row:
        session.clear()
        g.auth_user = None
        return None
    fresh = {"username": row["username"], "display_name": row["display_name"],
             "role": row["role"], "org_scope": row["org_scope"] or "ALL"}
    if fresh != cached:
        session["user"] = fresh
    g.auth_user = fresh
    return fresh


def require(page, roles=None):
    """页面权限 + 可选角色白名单（roles 非空时仅白名单角色可访问），拒绝统一审计。"""
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            u = current_user()
            if not u:
                return redirect(url_for("login", next=request.path))
            allowed = ROLE_PAGES.get(u["role"], set())
            if page not in allowed or (roles and u["role"] not in roles):
                conn = db.get_conn()
                db.audit_log(conn, u["username"], u["role"], "access_denied", request.path, "denied")
                conn.close()
                return render_template("denied.html", u=u, page=page), 403
            g.user = u
            return fn(*a, **kw)
        return wrapper
    return deco


def is_manager():
    return current_user() and current_user()["role"] == "manager"


def active_thresholds(conn=None):
    """当前生效阈值：一条 SQL、按请求缓存于 g；历史 run 继续使用其落库时的版本。
    分层判定统一走 core.scoring.band_of(score, thresholds)，不在应用层复制口径。"""
    cached = getattr(g, "_thresholds", None)
    if cached:
        return cached
    own = conn is None
    c = conn or db.get_conn()
    vals = {r["key"]: r["value"] for r in c.execute(
        "SELECT key, value FROM config WHERE key IN"
        " ('threshold_version','threshold_low','threshold_high')")}
    if own:
        c.close()
    t = {"version": vals.get("threshold_version", THRESHOLDS["version"]),
         "low": float(vals.get("threshold_low", THRESHOLDS["low"])),
         "high": float(vals.get("threshold_high", THRESHOLDS["high"]))}
    try:
        g._thresholds = t
    except RuntimeError:
        pass
    return t


def csrf_token():
    if "_csrf" not in session:
        import secrets
        session["_csrf"] = secrets.token_hex(16)
    return session["_csrf"]


@app.before_request
def csrf_protect():
    """CSRF 防护：POST 必须携带会话令牌（表单 _csrf 字段或 X-CSRF 头）。"""
    if request.method != "POST":
        return None
    if app.config.get("TESTING") and not app.config.get("CSRF_STRICT"):
        return None
    sent = request.form.get("_csrf") or request.headers.get("X-CSRF")
    if not sent or sent != session.get("_csrf"):
        log.warning("CSRF blocked: %s", request.path)
        abort(400)
    return None


@app.context_processor
def inject_globals():
    return dict(u=current_user(), BAND_LABELS=BAND_LABELS, MODEL_VERSION=MODEL_VERSION,
                THRESHOLDS=active_thresholds(), WINDOW=PREDICTION_WINDOW_DAYS,
                ROLE_LABELS=db.ROLE_LABELS, ai_on=ai_available(), CSRF_TOKEN=csrf_token())

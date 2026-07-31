# -*- coding: utf-8 -*-
"""SQLite 存储层：批次、预测、案例、行动、报告、审计、用户。"""
import json
import os
import sqlite3
from datetime import datetime

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "retention_radar.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY, username TEXT UNIQUE, password_hash TEXT,
  display_name TEXT, role TEXT, org_scope TEXT DEFAULT 'ALL');
CREATE TABLE IF NOT EXISTS batches (
  id INTEGER PRIMARY KEY, dataset_role TEXT, filename TEXT, status TEXT,
  headers TEXT, n_rows INTEGER, n_valid INTEGER, snapshot_date TEXT,
  data_cutoff_date TEXT, mapping TEXT DEFAULT '{}', quality TEXT DEFAULT '[]',
  note TEXT DEFAULT '', created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS batch_rows (
  id INTEGER PRIMARY KEY, batch_id INTEGER, row_number INTEGER,
  data TEXT, excluded INTEGER DEFAULT 0, exclude_reason TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY, batch_id INTEGER, status TEXT, model_version TEXT,
  threshold_version TEXT, window_days INTEGER, snapshot_date TEXT,
  data_cutoff_date TEXT, stats TEXT DEFAULT '{}', created_at TEXT, published_at TEXT,
  fail_reason TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS predictions (
  id INTEGER PRIMARY KEY, run_id INTEGER, employee_id TEXT, department TEXT,
  team TEXT, job_family TEXT, score REAL, band TEXT, reason TEXT,
  contributions TEXT, missing_ratio REAL);
CREATE TABLE IF NOT EXISTS cases (
  id INTEGER PRIMARY KEY, run_id INTEGER, employee_id TEXT, department TEXT,
  band TEXT, score REAL, status TEXT DEFAULT '待复核', owner TEXT DEFAULT '',
  created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS reviews (
  id INTEGER PRIMARY KEY, case_id INTEGER, reviewer TEXT, decision TEXT,
  reason TEXT, human_band TEXT DEFAULT '', created_at TEXT);
CREATE TABLE IF NOT EXISTS actions (
  id INTEGER PRIMARY KEY, case_id INTEGER, org_target TEXT DEFAULT '',
  action_type TEXT, title TEXT, goal TEXT, owner TEXT, due_date TEXT,
  status TEXT DEFAULT '进行中', outcome TEXT DEFAULT '', metric TEXT DEFAULT '',
  created_by TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS reports (
  id INTEGER PRIMARY KEY, run_id INTEGER, title TEXT, scope TEXT, status TEXT,
  summary_text TEXT, summary_confirmed INTEGER DEFAULT 0, content TEXT,
  created_by TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY, actor TEXT, role TEXT, action TEXT, object TEXT,
  result TEXT, detail TEXT DEFAULT '', ip TEXT DEFAULT '', created_at TEXT);
CREATE TABLE IF NOT EXISTS config (key TEXT PRIMARY KEY, value TEXT);
"""

DEMO_USERS = [
    # (用户名, 明文口令[仅演示], 显示名, 角色, 组织范围：ALL=全公司，否则限定该部门)
    ("admin", "Admin@2026", "系统管理员", "admin", "ALL"),
    ("hrhead", "Hr@2026", "HR负责人-王敏", "hr_head", "ALL"),
    ("hrbp_sales", "Hrbp@2026", "HRBP-陈晓（销售中心）", "hrbp", "销售中心"),
    ("manager", "Mgr@2026", "业务经理-李强（产品研发）", "manager", "产品研发"),
    ("analyst", "Data@2026", "人才分析-周宁", "analyst", "ALL"),
    ("compliance", "Gov@2026", "员工代表/合规-赵岚", "compliance", "ALL"),
]

ROLE_LABELS = {"admin": "系统管理员", "hr_head": "HR负责人（全公司）",
               "hrbp": "HRBP（授权部门·含个体复核）", "manager": "业务经理（本部门·仅聚合）",
               "analyst": "人才分析/数据团队（去标识化）",
               "compliance": "员工代表/合规（治理审计）"}


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def init_db():
    from werkzeug.security import generate_password_hash
    conn = get_conn()
    conn.executescript(SCHEMA)
    for u, p, d, r, scope in DEMO_USERS:
        conn.execute("INSERT OR IGNORE INTO users(username,password_hash,display_name,role,org_scope)"
                     " VALUES(?,?,?,?,?)", (u, generate_password_hash(p), d, r, scope))
    conn.execute("INSERT OR IGNORE INTO config(key,value) VALUES('min_group_size','10')")
    conn.execute("INSERT OR IGNORE INTO config(key,value) VALUES('threshold_low','0.30')")
    conn.execute("INSERT OR IGNORE INTO config(key,value) VALUES('threshold_high','0.60')")
    conn.commit()
    conn.close()


def cfg(conn, key, default=None):
    row = conn.execute("SELECT value FROM config WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def cfg_json(conn, key, default="null"):
    """读取 JSON 类型配置项，容错解析（值损坏时回落到默认）。"""
    try:
        return json.loads(cfg(conn, key, default))
    except (TypeError, ValueError):
        return json.loads(default)


def audit_log(conn, actor, role, action, obj, result="ok", detail=""):
    conn.execute("INSERT INTO audit(actor,role,action,object,result,detail,created_at) VALUES(?,?,?,?,?,?,?)",
                 (actor, role, action, obj, result, detail, now()))
    conn.commit()


def insert_batch(conn, dataset_role, filename, headers, rows, snapshot_date, cutoff):
    cur = conn.execute(
        "INSERT INTO batches(dataset_role,filename,status,headers,n_rows,n_valid,snapshot_date,"
        "data_cutoff_date,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (dataset_role, filename, "校验中", json.dumps(headers, ensure_ascii=False),
         len(rows), 0, snapshot_date, cutoff, now(), now()))
    bid = cur.lastrowid
    conn.executemany(
        "INSERT INTO batch_rows(batch_id,row_number,data) VALUES(?,?,?)",
        [(bid, i, json.dumps(r, ensure_ascii=False)) for i, r in enumerate(rows, start=1)])
    conn.commit()
    return bid


def batch_rows(conn, batch_id, include_excluded=False):
    q = "SELECT * FROM batch_rows WHERE batch_id=?" + ("" if include_excluded else " AND excluded=0")
    out = []
    for r in conn.execute(q + " ORDER BY row_number", (batch_id,)):
        d = json.loads(r["data"])
        d["_row_number"] = r["row_number"]
        out.append(d)
    return out

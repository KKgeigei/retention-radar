"""Data ingestion, quality, batch, template, and prediction-run routes."""

import io
import json

from flask import abort, flash, g, redirect, render_template, request, send_file, url_for

from core import db
from core.data_io import normalize_field_names, parse_upload, rows_to_csv
from core.quality import REQUIRED, check_batch, summarize
from core.scoring import (MODEL_VERSION, PREDICTION_WINDOW_DAYS,
                          backtest_on_training, score_employee)
from views.shared import latest_batch
from webapp import active_thresholds, app, log, require


@app.route("/upload", methods=["GET", "POST"])
@require("upload")
def upload():
    conn = db.get_conn()
    if request.method == "POST":
        f = request.files.get("file")
        role = request.form.get("dataset_role", "scoring")
        if not f or not f.filename:
            flash("请选择文件")
        else:
            try:
                headers, rows = parse_upload(f, role)
                if not rows:
                    raise ValueError("文件为空或未解析出数据行")
                headers, rows, field_mappings = normalize_field_names(headers, rows)
                snap = rows[0].get("snapshot_date", "")
                bid = db.insert_batch(conn, role, f.filename, headers, rows, snap, snap)
                issues = check_batch(headers, rows, role)
                s = summarize(issues)
                # 字段别名是推荐结果，必须由用户在批次页确认后才能进入分析。
                mapping = {"version": "header-alias-v1", "fields": field_mappings,
                           "confirmed": not bool(field_mappings), "resolved": not bool(field_mappings)}
                status = "需修复" if s["n_block"] or field_mappings else "可分析"
                conn.execute("UPDATE batches SET status=?, quality=?, mapping=?, n_valid=?, updated_at=? WHERE id=?",
                             (status, json.dumps(issues, ensure_ascii=False),
                              json.dumps(mapping, ensure_ascii=False),
                              len(rows) - len(s["blocked_rows"]), db.now(), bid))
                conn.commit()
                db.audit_log(conn, g.user["username"], g.user["role"], "upload",
                             "batch:%d(%s,%s)" % (bid, role, f.filename))
                log.info("upload batch=%s role=%s rows=%s blocks=%s", bid, role, len(rows), s["n_block"])
                conn.close()
                return redirect(url_for("batch_detail", batch_id=bid))
            except Exception as e:      # 失败恢复：保留页面与提示，不产生半成品批次
                log.exception("upload failed")
                flash("上传失败：%s（已保留本页，修复后可重试）" % e)
    batches = conn.execute("SELECT * FROM batches ORDER BY id DESC LIMIT 20").fetchall()
    conn.close()
    return render_template("upload.html", batches=batches)


@app.route("/templates/<dataset_role>.csv")
@require("upload")
def template_download(dataset_role):
    """下载可直接填写的标准 CSV 模板。"""
    if dataset_role not in REQUIRED:
        abort(404)
    optional = ["team", "job_level", "location", "overtime_hours_3m", "compa_ratio",
                "months_since_promotion", "engagement_score", "engagement_change",
                "manager_change_count_12m", "team_turnover_rate_12m"]
    headers = list(dict.fromkeys(REQUIRED[dataset_role] + optional))
    conn = db.get_conn()
    db.audit_log(conn, g.user["username"], g.user["role"], "template_download",
                 "template:%s" % dataset_role)
    conn.close()
    return send_file(io.BytesIO(rows_to_csv(headers, []).encode("utf-8")),
                     mimetype="text/csv", as_attachment=True,
                     download_name="%s_template.csv" % dataset_role)


@app.route("/batches/<int:batch_id>")
@require("batches")
def batch_detail(batch_id):
    conn = db.get_conn()
    b = conn.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
    if not b:
        abort(404)
    issues = json.loads(b["quality"])
    s = summarize(issues)
    mapping = json.loads(b["mapping"] or "{}")
    resolved = mapping.get("resolved", False)
    conn.close()
    return render_template("quality.html", b=b, issues=issues, s=s, resolved=resolved,
                           field_mappings=mapping.get("fields", []))


@app.route("/batches/<int:batch_id>/errors.csv")
@require("batches")
def batch_errors(batch_id):
    conn = db.get_conn()
    b = conn.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
    issues = json.loads(b["quality"])
    headers = ["row_number", "field", "value", "severity", "action", "message"]
    rows = [{k: str(i.get(k, "")) for k in headers} for i in issues]
    db.audit_log(conn, g.user["username"], g.user["role"], "export_errors", "batch:%d" % batch_id)
    conn.close()
    return send_file(io.BytesIO(rows_to_csv(headers, rows).encode("utf-8")),
                     mimetype="text/csv", as_attachment=True,
                     download_name="batch%d_errors.csv" % batch_id)


@app.route("/batches/<int:batch_id>/resolve", methods=["POST"])
@require("batches")
def batch_resolve(batch_id):
    """应用修复动作：隔离阻断行 / 隔离泄漏列 / 保留重复首条 / 确认枚举映射（人工确认）"""
    conn = db.get_conn()
    b = conn.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
    issues = json.loads(b["quality"])
    s = summarize(issues)
    mapping = json.loads(b["mapping"] or "{}")
    field_mappings = mapping.get("fields", [])
    mapping_confirm = request.form.get("confirm_mapping") == "on"
    if field_mappings and not mapping_confirm:
        conn.close()
        flash("请先确认字段映射建议，再批准批次进入分析")
        return redirect(url_for("batch_detail", batch_id=batch_id))
    n_row_excl = n_col = n_map = 0
    for i in issues:
        if i["severity"] != "block":
            continue
        if i["action"] in ("reject_row", "resolve_duplicate") and i["row_number"]:
            conn.execute("UPDATE batch_rows SET excluded=1, exclude_reason=? WHERE batch_id=? AND row_number=?",
                         (i["message"], batch_id, i["row_number"]))
            n_row_excl += 1
        elif i["action"] == "reject_column":
            for r in conn.execute("SELECT id,data FROM batch_rows WHERE batch_id=?", (batch_id,)).fetchall():
                d = json.loads(r["data"])
                if i["field"] in d:
                    d.pop(i["field"])
                    conn.execute("UPDATE batch_rows SET data=? WHERE id=?",
                                 (json.dumps(d, ensure_ascii=False), r["id"]))
            n_col += 1
        elif i["action"] == "require_mapping":
            if not mapping_confirm:
                conn.close()
                flash("存在需要人工确认的枚举映射（如 working→active），请勾选确认后再提交")
                return redirect(url_for("batch_detail", batch_id=batch_id))
            if i["row_number"] and i.get("suggest"):
                r = conn.execute("SELECT id,data FROM batch_rows WHERE batch_id=? AND row_number=?",
                                 (batch_id, i["row_number"])).fetchone()
                d = json.loads(r["data"])
                d[i["field"]] = i["suggest"]
                conn.execute("UPDATE batch_rows SET data=? WHERE id=?",
                             (json.dumps(d, ensure_ascii=False), r["id"]))
                n_map += 1
            elif i["row_number"]:
                conn.execute("UPDATE batch_rows SET excluded=1, exclude_reason=? WHERE batch_id=? AND row_number=?",
                             ("枚举无标准映射，人工确认隔离", batch_id, i["row_number"]))
                n_row_excl += 1
    n_valid = conn.execute("SELECT COUNT(*) c FROM batch_rows WHERE batch_id=? AND excluded=0",
                           (batch_id,)).fetchone()["c"]
    mapping.update({"resolved": True, "confirmed": True, "excluded_rows": n_row_excl,
                    "rejected_columns": n_col, "mapped_values": n_map})
    conn.execute("UPDATE batches SET status='可分析', n_valid=?, mapping=?, updated_at=? WHERE id=?",
                 (n_valid, json.dumps(mapping, ensure_ascii=False),
                  db.now(), batch_id))
    conn.commit()
    db.audit_log(conn, g.user["username"], g.user["role"], "quality_resolve",
                 "batch:%d" % batch_id, "ok",
                 "隔离%d行/隔离%d列/确认映射%d处" % (n_row_excl, n_col, n_map))
    conn.close()
    flash("修复已应用：隔离 %d 行、隔离 %d 列、确认映射 %d 处。批次进入可分析状态。" % (n_row_excl, n_col, n_map))
    return redirect(url_for("batch_detail", batch_id=batch_id))


@app.route("/runs/create", methods=["POST"])
@require("batches")
def run_create():
    conn = db.get_conn()
    batch_id = int(request.form["batch_id"])
    b = conn.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
    if not b or b["status"] != "可分析":
        conn.close()
        flash("批次未通过质量检查，阻断级问题未解决时不得进入正式预测")
        return redirect(url_for("upload"))
    try:
        rows = db.batch_rows(conn, batch_id)
        thresholds = active_thresholds(conn)
        cur = conn.execute(
            "INSERT INTO runs(batch_id,status,model_version,threshold_version,window_days,"
            "snapshot_date,data_cutoff_date,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (batch_id, "运行中", MODEL_VERSION, thresholds["version"],
             PREDICTION_WINDOW_DAYS, b["snapshot_date"], b["data_cutoff_date"], db.now()))
        run_id = cur.lastrowid
        stats = {"total": len(rows), "low": 0, "mid": 0, "high": 0, "unscorable": 0, "excluded": 0}
        for r in rows:
            res = score_employee(r, thresholds)
            stats[res["band"]] = stats.get(res["band"], 0) + 1
            conn.execute(
                "INSERT INTO predictions(run_id,employee_id,department,team,job_family,score,band,"
                "reason,contributions,missing_ratio) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (run_id, r.get("employee_id"), r.get("department"), r.get("team"),
                 r.get("job_family"), res["score"], res["band"], res["unscorable_reason"] or "",
                 json.dumps(res["contributions"][:6], ensure_ascii=False), res["missing_ratio"]))
        scored = stats["low"] + stats["mid"] + stats["high"]
        in_scope = scored + stats["unscorable"]
        stats["coverage"] = round(scored / in_scope, 3) if in_scope else 0
        # 回溯验证（若有训练批次）
        tb = latest_batch(conn, "training")
        if tb:
            stats["backtest"] = backtest_on_training(db.batch_rows(conn, tb["id"]), thresholds)
            stats["training_batch"] = tb["id"]
        conn.execute("UPDATE runs SET status='已发布', stats=?, published_at=? WHERE id=?",
                     (json.dumps(stats, ensure_ascii=False), db.now(), run_id))
        # 高风险 + 中风险前10 建立待复核案例
        for p in conn.execute(
                "SELECT * FROM predictions WHERE run_id=? AND (band='high' OR band='mid') "
                "ORDER BY CASE band WHEN 'high' THEN 0 ELSE 1 END, score DESC", (run_id,)).fetchall():
            if p["band"] == "mid":
                c = conn.execute("SELECT COUNT(*) c FROM cases WHERE run_id=? AND band='mid'",
                                 (run_id,)).fetchone()["c"]
                if c >= 10:
                    continue
            conn.execute("INSERT INTO cases(run_id,employee_id,department,band,score,created_at,updated_at) "
                         "VALUES(?,?,?,?,?,?,?)",
                         (run_id, p["employee_id"], p["department"], p["band"], p["score"],
                          db.now(), db.now()))
        conn.commit()
        db.audit_log(conn, g.user["username"], g.user["role"], "run_publish", "run:%d" % run_id,
                     "ok", json.dumps(stats, ensure_ascii=False)[:200])
        log.info("run %s published: %s", run_id, stats)
    except Exception as e:              # 失败不产生半成品正式结果
        conn.execute("UPDATE runs SET status='失败', fail_reason=? WHERE id=?", (str(e), run_id))
        conn.execute("DELETE FROM predictions WHERE run_id=?", (run_id,))
        conn.commit()
        log.exception("run failed")
        flash("预测任务失败：%s。已保留任务记录，可安全重试。" % e)
        conn.close()
        return redirect(url_for("upload"))
    conn.close()
    return redirect(url_for("dashboard"))

"""Model transparency, calibration, administration, governance, and demo routes."""

import json
import os

from flask import abort, flash, g, redirect, render_template, request, url_for

from core import db
from core import ml_model as ml
from core.quality import check_batch, summarize
from core.scoring import HUMAN_BAND_MAP, MODEL_CARD
from core.summary import build_threshold_calibration_draft
from views.shared import latest_batch, latest_run
from webapp import BASE_DIR, ROLE_PAGES, active_thresholds, app, current_user, require


@app.route("/model")
@require("model")
def model_card():
    conn = db.get_conn()
    run = latest_run(conn)
    backtest = json.loads(run["stats"]).get("backtest") if run else None
    active_thresholds(conn)     # 预热请求级缓存，模板经 THRESHOLDS 统一读取
    calibration_draft = db.cfg_json(conn, "threshold_draft", "null")
    threshold_history = db.cfg_json(conn, "threshold_history", "[]")
    from core.scoring import RULES
    # 人机比对：复核人的独立风险判断 vs 模型分层（分歧样本反哺阈值与规则迭代）
    hm = {"total": 0, "agree": 0, "disagree": 0, "uncertain": 0}
    for r in conn.execute(
            "SELECT r.human_band hb, c.band mb FROM reviews r JOIN cases c ON r.case_id=c.id"
            " WHERE r.human_band != ''").fetchall():
        hm["total"] += 1
        if r["hb"] == "不确定":
            hm["uncertain"] += 1
        elif HUMAN_BAND_MAP.get(r["hb"]) == r["mb"]:
            hm["agree"] += 1
        else:
            hm["disagree"] += 1
    judged = hm["agree"] + hm["disagree"]
    hm["rate"] = round(hm["agree"] / judged * 100, 1) if judged else None
    conn.close()
    lr = ml.load()
    lr_top = ml.top_coefficients(lr) if lr else []
    return render_template("model.html", card=MODEL_CARD, rules=RULES, backtest=backtest,
                           run=run, hm=hm,
                           calibration_draft=calibration_draft,
                           threshold_history=threshold_history, lr=lr, lr_top=lr_top)


@app.route("/model/calibration/draft", methods=["POST"])
@require("model", roles=("hr_head", "admin"))
def threshold_calibration_draft():
    """HR负责人/管理员基于最新 run 的人机分歧生成草案，不直接改线上阈值。"""
    conn = db.get_conn()
    run = latest_run(conn)
    if not run:
        conn.close()
        flash("尚无已发布预测，无法生成校准草案")
        return redirect(url_for("model_card"))
    rows = conn.execute(
        "SELECT r.human_band human_band, c.band model_band, c.score score "
        "FROM reviews r JOIN cases c ON r.case_id=c.id "
        "WHERE c.run_id=? AND r.human_band!='' ORDER BY r.id", (run["id"],)).fetchall()
    backtest = json.loads(run["stats"]).get("backtest") or []
    draft = build_threshold_calibration_draft(rows, backtest, active_thresholds(conn))
    draft.update({"generated_at": db.now(), "generated_by": g.user["username"],
                  "source_run_id": run["id"]})
    conn.execute("INSERT OR REPLACE INTO config(key,value) VALUES('threshold_draft',?)",
                 (json.dumps(draft, ensure_ascii=False),))
    conn.commit()
    db.audit_log(conn, g.user["username"], g.user["role"], "threshold_calibration_draft",
                 "run:%d" % run["id"], "ok",
                 "%s low=%.2f high=%.2f disagreements=%d" % (
                     draft["version"], draft["low"], draft["high"],
                     draft["disagreement_count"]))
    conn.close()
    flash("阈值校准建议草案已生成；仅管理员确认后才会影响新建预测。")
    return redirect(url_for("model_card"))


@app.route("/admin", methods=["GET", "POST"])
@require("admin")
def admin():
    conn = db.get_conn()
    if request.method == "POST":
        v = request.form.get("min_group_size", "10")
        if v.isdigit() and 3 <= int(v) <= 50:
            conn.execute("UPDATE config SET value=? WHERE key='min_group_size'", (v,))
            conn.commit()
            db.audit_log(conn, g.user["username"], g.user["role"], "config_change",
                         "min_group_size=%s" % v)
            flash("最小人群阈值已更新为 %s（变更已记录审计）" % v)
    users = conn.execute("SELECT id,username,display_name,role,org_scope FROM users ORDER BY id").fetchall()
    audits = conn.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 200").fetchall()
    min_group = db.cfg(conn, "min_group_size", "10")
    active_thresholds(conn)     # 预热请求级缓存，模板经 THRESHOLDS 统一读取
    calibration_draft = db.cfg_json(conn, "threshold_draft", "null")
    threshold_history = db.cfg_json(conn, "threshold_history", "[]")
    conn.close()
    return render_template("admin.html", users=users, audits=audits, min_group=min_group,
                           calibration_draft=calibration_draft,
                           threshold_history=threshold_history)


@app.route("/admin/threshold/confirm", methods=["POST"])
@require("admin")
def threshold_calibration_confirm():
    """管理员确认草案并写入版本化 config；旧 run 的阈值版本和结果保持不变。"""
    conn = db.get_conn()
    draft = db.cfg_json(conn, "threshold_draft", "null")
    if not draft:
        conn.close()
        flash("当前没有待确认的阈值草案")
        return redirect(url_for("admin"))
    current = active_thresholds(conn)
    low, high = float(draft["low"]), float(draft["high"])
    if (draft.get("current_version") != current["version"]
            or float(draft.get("current_low", -1)) != current["low"]
            or float(draft.get("current_high", -1)) != current["high"]):
        conn.close()
        flash("草案基于旧阈值版本，已失效；请重新生成")
        return redirect(url_for("admin"))
    if not (0.05 <= low < high <= 0.95 and round(high - low, 2) >= 0.10):
        conn.close()
        flash("草案阈值不合法，未生效")
        return redirect(url_for("admin"))
    record = dict(draft)
    record.update({"confirmed_at": db.now(), "confirmed_by": g.user["username"]})
    history = db.cfg_json(conn, "threshold_history", "[]")
    history.append(record)
    conn.executemany(
        "INSERT OR REPLACE INTO config(key,value) VALUES(?,?)",
        [("threshold_low", "%.2f" % low),
         ("threshold_high", "%.2f" % high),
         ("threshold_version", draft["version"]),
         ("threshold_history", json.dumps(history[-20:], ensure_ascii=False))])
    conn.execute("DELETE FROM config WHERE key='threshold_draft'")
    conn.commit()
    db.audit_log(conn, g.user["username"], g.user["role"], "threshold_calibration_confirm",
                 draft["version"], "ok", "low=%.2f high=%.2f" % (low, high))
    conn.close()
    flash("%s 已生效：低阈值 %.2f，高阈值 %.2f；仅影响后续新建预测。"
          % (draft["version"], low, high))
    return redirect(url_for("admin"))


@app.route("/governance")
@require("governance")
def governance():
    """合规角色的只读治理视图，不暴露个体风险或审计详情中的业务备注。"""
    conn = db.get_conn()
    audits = conn.execute(
        "SELECT created_at,actor,role,action,object,result FROM audit "
        "ORDER BY id DESC LIMIT 200").fetchall()
    counts = {r["result"]: r["c"] for r in conn.execute(
        "SELECT result,COUNT(*) c FROM audit GROUP BY result").fetchall()}
    min_group = db.cfg(conn, "min_group_size", "10")
    db.audit_log(conn, g.user["username"], g.user["role"], "governance_view",
                 "governance:audit")
    conn.close()
    return render_template("governance.html", audits=audits, counts=counts,
                           min_group=min_group)


@app.route("/admin/users/<int:user_id>/access", methods=["POST"])
@require("admin")
def user_access_update(user_id):
    """管理员分配角色和组织范围；角色与范围组合在服务端即时用于后续登录。"""
    conn = db.get_conn()
    target = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if not target:
        conn.close()
        abort(404)
    role = request.form.get("role", "").strip()
    org_scope = request.form.get("org_scope", "ALL").strip() or "ALL"
    if role not in ROLE_PAGES:
        conn.close()
        flash("无效角色")
        return redirect(url_for("admin"))
    if target["username"] == g.user["username"] and role != "admin":
        conn.close()
        flash("为避免锁死管理后台，当前管理员不能移除自己的管理员角色")
        return redirect(url_for("admin"))
    before = "%s/%s" % (target["role"], target["org_scope"] or "ALL")
    conn.execute("UPDATE users SET role=?, org_scope=? WHERE id=?", (role, org_scope, user_id))
    conn.commit()
    db.audit_log(conn, g.user["username"], g.user["role"], "permission_change",
                 "user:%s" % target["username"], "ok",
                 "%s → %s/%s；目标用户下一请求生效" % (before, role, org_scope))
    conn.close()
    flash("已更新 %s 的角色与组织范围；目标用户下一请求生效" % target["username"])
    return redirect(url_for("admin"))


@app.route("/demo/load", methods=["POST"])
def demo_load():
    """一键载入自带示例数据并跑通至风险发布（质量修复动作以推荐值应用并全程审计）。"""
    u = current_user()
    if not u or u["role"] not in ("admin", "hr_head"):
        abort(403)
    g.user = u
    conn = db.get_conn()
    import csv as _csv
    sd = os.path.join(BASE_DIR, "sample_data")
    for role, fname in [("training", "training_data.csv"), ("history", "history_snapshots.csv"),
                        ("scoring", "current_scoring.csv")]:
        with open(os.path.join(sd, fname), encoding="utf-8-sig") as f:
            reader = _csv.DictReader(f)
            headers = reader.fieldnames
            rows = [dict(r) for r in reader]
        snap = rows[0].get("snapshot_date", "")
        bid = db.insert_batch(conn, role, fname, headers, rows, snap, snap)
        issues = check_batch(headers, rows, role)
        s = summarize(issues)
        conn.execute("UPDATE batches SET status=?, quality=?, n_valid=? WHERE id=?",
                     ("需修复" if s["n_block"] else "可分析",
                      json.dumps(issues, ensure_ascii=False), len(rows) - len(s["blocked_rows"]), bid))
        conn.commit()
        db.audit_log(conn, u["username"], u["role"], "demo_upload", "batch:%d(%s)" % (bid, role))
    conn.close()
    flash("示例数据已载入：请在『数据与质量』中查看每个批次的质量检查结果，应用修复后发布预测。"
          "（预埋的8个异常场景将被逐一拦截，用于演示质量闭环）")
    return redirect(url_for("upload"))


@app.route("/model/train_lr", methods=["POST"])
@require("model", roles=("hr_head", "admin", "analyst"))
def train_lr():
    """训练监督对照模型 lr-v1.0（双轨验证）：与规则模型同数据同口径对比，只作对照展示。"""
    conn = db.get_conn()
    tb = latest_batch(conn, "training")
    if not tb:
        conn.close()
        flash("尚无可分析的训练数据批次，无法训练对照模型")
        return redirect(url_for("model_card"))
    rows = db.batch_rows(conn, tb["id"])
    try:
        model = ml.train(rows)
        model["rules_auc_reference"] = ml.rules_auc_reference(rows, active_thresholds(conn))
        model["trained_at"] = db.now()
        model["training_batch"] = tb["id"]
        ml.save(model)
        db.audit_log(conn, g.user["username"], g.user["role"], "train_lr",
                     "batch:%d" % tb["id"], "ok",
                     "oof_auc=%s rules_auc=%s" % (model["auc_oof"], model["rules_auc_reference"]))
        flash("监督对照模型已训练：4折OOF AUC=%s（规则模型参照 AUC=%s）。仅作双轨对照展示，"
              "正式风险分层仍由已发布方案产生。" % (model["auc_oof"], model["rules_auc_reference"]))
    except ValueError as e:
        db.audit_log(conn, g.user["username"], g.user["role"], "train_lr",
                     "batch:%d" % tb["id"], "failed", str(e))
        flash("训练失败：%s" % e)
    conn.close()
    return redirect(url_for("model_card"))

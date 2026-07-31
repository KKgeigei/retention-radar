# -*- coding: utf-8 -*-
"""集成测试：登录/权限隔离/端到端闭环/小样本抑制/失败恢复/报告守门（Flask test_client）。"""
import io
import json
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from core import db as core_db  # noqa: E402


@pytest.fixture(scope="module")
def client():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    core_db.DB_PATH = path
    import app as app_module
    app_module.app.config["TESTING"] = True
    core_db.init_db()
    with app_module.app.test_client() as c:
        yield c
    os.unlink(path)


def login(c, user, pwd):
    return c.post("/login", data={"username": user, "password": pwd}, follow_redirects=True)


def test_login_success_and_failure(client):
    r = login(client, "hrhead", "Hr@2026")
    assert r.status_code == 200 and "组织离职预测分析系统".encode() in r.data
    r = client.post("/login", data={"username": "hrhead", "password": "wrong"})
    assert "用户名或口令错误".encode() in r.data


def test_unauthenticated_redirects_to_login(client):
    client.get("/logout")
    r = client.get("/workbench")
    assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_e2e_demo_to_published_run(client):
    login(client, "hrhead", "Hr@2026")
    assert client.post("/demo/load", follow_redirects=True).status_code == 200
    for bid in (1, 2, 3):
        client.post("/batches/%d/resolve" % bid, data={"confirm_mapping": "on"})
    r = client.post("/runs/create", data={"batch_id": 3}, follow_redirects=True)
    assert r.status_code == 200
    home = client.get("/").data.decode()
    assert "预测期" in home and "不可评分" in home and "未来 90 天" in home


def test_small_group_suppressed_on_dashboard(client):
    login(client, "hrhead", "Hr@2026")
    home = client.get("/").data.decode()
    assert "人数不足" in home and "法务部" in home          # 小样本部门只出现在抑制提示里
    assert "法务组" not in home                              # 不泄漏小样本团队明细


def test_manager_cannot_reach_individual_pages(client):
    login(client, "manager", "Mgr@2026")
    assert client.get("/workbench").status_code == 403
    assert client.get("/case/1").status_code == 403
    assert client.get("/report").status_code == 403
    assert client.get("/batches/3/errors.csv").status_code == 403
    body = client.get("/actions").data.decode()
    assert "EMP" not in body                                  # 经理页面不出现员工ID
    assert client.get("/").status_code == 200                 # 聚合总览可用


def test_admin_cannot_reach_business_pages(client):
    login(client, "admin", "Admin@2026")
    assert client.get("/workbench").status_code == 403
    assert client.get("/report").status_code == 403
    assert client.get("/admin").status_code == 200


def test_analyst_and_compliance_have_separate_least_privilege_roles(client):
    login(client, "analyst", "Data@2026")
    assert client.get("/").status_code == 200
    assert client.get("/upload").status_code == 200
    assert client.get("/workbench").status_code == 403
    assert client.get("/actions").status_code == 403
    assert client.get("/admin").status_code == 403
    login(client, "compliance", "Gov@2026")
    page = client.get("/governance")
    assert page.status_code == 200 and "不访问个体风险结果".encode() in page.data
    assert client.get("/").status_code == 403
    assert client.get("/admin").status_code == 403
    assert client.get("/case/1").status_code == 403


def test_upload_failure_keeps_page(client):
    login(client, "hrhead", "Hr@2026")
    r = client.post("/upload", data={"dataset_role": "scoring",
                                     "file": (io.BytesIO("x".encode()), "bad.txt")},
                    content_type="multipart/form-data", follow_redirects=True)
    assert r.status_code == 200 and "上传失败".encode() in r.data


def test_template_download_and_header_mapping_confirmation(client):
    login(client, "hrhead", "Hr@2026")
    r = client.get("/templates/scoring.csv")
    assert r.status_code == 200 and b"employee_id" in r.data and b"snapshot_date" in r.data
    csv_text = (
        "员工编号,快照日期,在职状态,入职日期,部门,岗位族\n"
        "T-MAP-1,2026-06-30,active,2022-01-01,销售中心,销售\n"
    )
    r = client.post("/upload", data={"dataset_role": "scoring",
                                     "file": (io.BytesIO(csv_text.encode("utf-8")), "mapped.csv")},
                    content_type="multipart/form-data", follow_redirects=True)
    body = r.data.decode()
    assert "字段映射建议" in body and "员工编号" in body and "employee_id" in body
    conn = core_db.get_conn()
    bid = conn.execute("SELECT MAX(id) id FROM batches").fetchone()["id"]
    assert conn.execute("SELECT status FROM batches WHERE id=?", (bid,)).fetchone()["status"] == "需修复"
    conn.close()
    r = client.post("/batches/%d/resolve" % bid, data={}, follow_redirects=True)
    assert "请先确认字段映射建议" in r.data.decode()
    client.post("/batches/%d/resolve" % bid, data={"confirm_mapping": "on"})
    conn = core_db.get_conn()
    assert conn.execute("SELECT status FROM batches WHERE id=?", (bid,)).fetchone()["status"] == "可分析"
    conn.close()


def test_review_requires_reason_and_gates_action(client):
    login(client, "hrhead", "Hr@2026")
    r = client.post("/case/2", data={"decision": "确认关注", "reason": ""}, follow_redirects=True)
    assert "请填写复核理由".encode() in r.data
    r = client.post("/case/3/action", data={"action_type": "stay_interview", "owner": "T",
                                            "due_date": "2026-08-01"}, follow_redirects=True)
    assert "须先经人工复核确认".encode() in r.data          # 未确认案例禁止创建个体行动


def test_report_print_gated_until_confirmed(client):
    login(client, "hrhead", "Hr@2026")
    client.post("/report", follow_redirects=True)
    r = client.get("/report/1/print", follow_redirects=True)
    assert "人工确认".encode() in r.data                     # 未确认 → 拦截并提示
    client.post("/report/1", data={"summary_text": "已确认的摘要"})
    r = client.get("/report/1/print")
    assert r.status_code == 200 and "执行摘要".encode() in r.data


def test_qa_traceable_answers_and_small_group_refusal(client):
    login(client, "hrhead", "Hr@2026")
    r = client.post("/qa", data={"question": "哪个部门风险最高"}).data.decode()
    assert "已回答·可追溯" in r and "口径：预测期未来90天" in r
    r = client.post("/qa", data={"question": "法务部情况如何"}).data.decode()
    assert "人数不足" in r or "小样本" in r                  # 小样本部门拒绝给出细分数值
    r = client.post("/qa", data={"question": "EMP0500的风险是多少"}).data.decode()
    assert "无法回答" in r                                    # 个体问题走降级说明


def test_qa_available_to_manager_aggregate_only(client):
    login(client, "manager", "Mgr@2026")
    r = client.post("/qa", data={"question": "高风险有多少人"})
    assert r.status_code == 200 and "已回答·可追溯".encode() in r.data


def test_hrbp_scoped_to_own_department(client):
    login(client, "hrbp_sales", "Hrbp@2026")
    home = client.get("/").data.decode()
    assert "销售中心（授权范围）" in home
    assert "产品研发" not in home                             # 总览不出现范围外部门
    wb = client.get("/workbench").data.decode()
    assert "产品研发" not in wb                                # 队列只含本部门案例
    conn = core_db.get_conn()
    other = conn.execute("SELECT id FROM cases WHERE department!='销售中心' LIMIT 1").fetchone()
    own = conn.execute("SELECT id FROM cases WHERE department='销售中心' LIMIT 1").fetchone()
    conn.close()
    assert client.get("/case/%d" % other["id"]).status_code == 403   # 跨部门个体 → 403
    assert client.get("/case/%d" % own["id"]).status_code == 200     # 本部门个体可复核


def test_manager_scoped_and_copilot_respects_scope(client):
    login(client, "manager", "Mgr@2026")
    home = client.get("/").data.decode()
    assert "产品研发（授权范围）" in home and "销售中心" not in home
    own = client.post("/api/copilot", json={"question": "产品研发为什么风险高"}).get_json()
    assert "产品研发" in own["answer"]
    r = client.post("/api/copilot", json={"question": "销售中心为什么风险高"})
    body = r.get_json()
    assert r.status_code == 200 and "授权范围" in body["answer"]     # 越权提问被拒并说明
    r = client.post("/api/copilot", json={"question": "高风险有多少人"})
    assert "授权范围：产品研发" in r.get_json()["caliber"]
    action_answer = client.post("/api/copilot", json={"question": "该怎么办"}).get_json()
    assert action_answer["actions"] and not action_answer["can_adopt"]
    assert client.post("/copilot/actions/adopt",
                       data={"action_type": action_answer["actions"][0]["key"],
                             "org_target": "产品研发"}).status_code == 403


def test_csrf_blocks_post_without_token(client):
    import app as app_module
    login(client, "hrhead", "Hr@2026")
    client.get("/")                                # 渲染页面 → 会话获得 CSRF 令牌
    app_module.app.config["CSRF_STRICT"] = True
    try:
        r = client.post("/qa", data={"question": "高风险有多少人"})
        assert r.status_code == 400                # 无令牌 POST 被拦截
        page = client.get("/qa").data.decode()
        import re
        token = re.search(r'name="_csrf" value="([^"]+)"', page).group(1)
        r = client.post("/qa", data={"question": "高风险有多少人", "_csrf": token})
        assert r.status_code == 200                # 携带令牌正常放行
        r = client.post("/api/copilot", json={"question": "概况"},
                        headers={"X-CSRF": token})
        assert r.status_code == 200                # JSON 接口经 X-CSRF 头放行
    finally:
        app_module.app.config["CSRF_STRICT"] = False


def test_audit_records_denied_access(client):
    login(client, "manager", "Mgr@2026")
    client.get("/workbench")
    login(client, "admin", "Admin@2026")
    body = client.get("/admin").data.decode()
    assert "access_denied" in body


def test_hrbp_cannot_mutate_out_of_scope_action_and_can_assign_own_case(client):
    conn = core_db.get_conn()
    own = conn.execute("SELECT id FROM cases WHERE department='销售中心' LIMIT 1").fetchone()["id"]
    other = conn.execute("SELECT id FROM cases WHERE department!='销售中心' LIMIT 1").fetchone()["id"]
    cur = conn.execute(
        "INSERT INTO actions(case_id,title,org_target,status,created_at,updated_at) "
        "VALUES(?,?,?,?,datetime('now'),datetime('now'))",
        (other, "越权测试行动", "", "进行中"))
    action_id = cur.lastrowid
    conn.commit()
    conn.close()
    login(client, "hrbp_sales", "Hrbp@2026")
    assert client.post("/case/%d/assign" % other, data={"owner": "X"}).status_code == 403
    assert client.post("/actions/%d/update" % action_id,
                       data={"status": "已取消", "outcome": ""}).status_code == 403
    r = client.post("/case/%d/assign" % own, data={"owner": "HRBP-陈晓"},
                    follow_redirects=True)
    assert r.status_code == 200 and "案例负责人已更新".encode() in r.data


def test_admin_can_assign_role_and_scope_with_audit(client):
    login(client, "admin", "Admin@2026")
    conn = core_db.get_conn()
    uid = conn.execute("SELECT id FROM users WHERE username='manager'").fetchone()["id"]
    conn.close()
    r = client.post("/admin/users/%d/access" % uid,
                    data={"role": "manager", "org_scope": "销售中心"},
                    follow_redirects=True)
    assert r.status_code == 200 and "已更新 manager".encode() in r.data
    conn = core_db.get_conn()
    row = conn.execute("SELECT role,org_scope FROM users WHERE id=?", (uid,)).fetchone()
    assert row["role"] == "manager" and row["org_scope"] == "销售中心"
    assert conn.execute("SELECT COUNT(*) c FROM audit WHERE action='permission_change'").fetchone()["c"] >= 1
    conn.execute("UPDATE users SET org_scope='产品研发' WHERE id=?", (uid,))
    conn.commit()
    conn.close()


def test_copilot_keeps_five_turns_resolves_followup_and_adopts_action(client):
    login(client, "hrhead", "Hr@2026")
    first = client.post("/api/copilot", json={"question": "产品研发为什么风险高"}).get_json()
    assert "产品研发" in first["answer"] and "驱动因素" in first["answer"]
    follow = client.post("/api/copilot", json={"question": "那销售中心呢"}).get_json()
    assert "销售中心" in follow["answer"] and "驱动因素" in follow["answer"]
    for q in ("高风险有多少人", "不可评分有多少人", "哪个部门风险最高", "为什么",
              "销售中心该怎么办"):
        last = client.post("/api/copilot", json={"question": q}).get_json()
    assert last["history_size"] == 5 and last["actions"] and last["can_adopt"]
    chosen = last["actions"][0]
    r = client.post("/copilot/actions/adopt",
                    data={"action_type": chosen["key"], "org_target": chosen["target"]},
                    follow_redirects=True)
    assert r.status_code == 200 and "创建组织级草稿".encode() in r.data
    conn = core_db.get_conn()
    action = conn.execute("SELECT * FROM actions ORDER BY id DESC LIMIT 1").fetchone()
    assert action["status"] == "草稿" and action["org_target"] == "销售中心"
    assert conn.execute(
        "SELECT COUNT(*) c FROM audit WHERE action='copilot_action_adopt' AND result='ok'"
    ).fetchone()["c"] >= 1
    conn.close()
    with client.session_transaction() as sess:
        assert len(sess["copilot_history"]) == 5


def test_copilot_action_adoption_has_server_side_permission(client):
    login(client, "analyst", "Data@2026")
    assert client.post("/copilot/actions/adopt",
                       data={"action_type": "stay_interview",
                             "org_target": "全公司"}).status_code == 403


def test_case_review_ai_draft_is_collapsed_and_does_not_prefill_human_judgment(client):
    login(client, "hrhead", "Hr@2026")
    conn = core_db.get_conn()
    case_id = conn.execute("SELECT id FROM cases ORDER BY id LIMIT 1").fetchone()["id"]
    score = conn.execute("SELECT score FROM cases WHERE id=?", (case_id,)).fetchone()["score"]
    conn.close()
    body = client.get("/case/%d" % case_id).data.decode()
    assert "<details" in body and "参考 AI 草稿" in body and ("%.3f" % score) in body
    assert "AI 草稿仅供参考，提交前请按事实核实" in body
    select = body.split('name="human_band"', 1)[1].split("</select>", 1)[0]
    assert "selected" not in select


def test_report_ai_polish_falls_back_and_requires_reconfirmation(client, monkeypatch):
    monkeypatch.delenv("RETENTION_AI_API_KEY", raising=False)
    monkeypatch.delenv("RETENTION_AI_API_URL", raising=False)
    login(client, "hrhead", "Hr@2026")
    client.post("/report", follow_redirects=True)
    conn = core_db.get_conn()
    report = conn.execute("SELECT * FROM reports ORDER BY id DESC LIMIT 1").fetchone()
    report_id, source = report["id"], report["summary_text"]
    conn.close()
    r = client.post("/report/%d/polish" % report_id,
                    data={"summary_text": source}, follow_redirects=True)
    body = r.data.decode()
    assert r.status_code == 200 and "降级状态" in body and "规则模板" in body
    conn = core_db.get_conn()
    report = conn.execute("SELECT * FROM reports WHERE id=?", (report_id,)).fetchone()
    assert report["summary_confirmed"] == 0 and report["status"] == "草稿"
    assert conn.execute(
        "SELECT COUNT(*) c FROM audit WHERE action='report_ai_polish' AND detail='template'"
    ).fetchone()["c"] >= 1
    conn.close()
    login(client, "hrbp_sales", "Hrbp@2026")
    assert client.post("/report/%d/polish" % report_id,
                       data={"summary_text": source}).status_code == 403


def test_threshold_calibration_draft_confirm_and_new_run_version(client):
    conn = core_db.get_conn()
    run = conn.execute("SELECT * FROM runs WHERE status='已发布' ORDER BY id DESC LIMIT 1").fetchone()
    cases = conn.execute("SELECT id,band,score FROM cases WHERE run_id=? ORDER BY id LIMIT 4",
                         (run["id"],)).fetchall()
    for index, case in enumerate(cases):
        human = "低" if index < 2 else "高"
        conn.execute(
            "INSERT INTO reviews(case_id,reviewer,decision,reason,human_band,created_at) "
            "VALUES(?,?,?,?,?,datetime('now'))",
            (case["id"], "calibration-test", "暂缓", "校准测试", human))
    conn.commit()
    old_version = run["threshold_version"]
    conn.close()

    login(client, "analyst", "Data@2026")
    assert client.post("/model/calibration/draft").status_code == 403
    login(client, "hrhead", "Hr@2026")
    r = client.post("/model/calibration/draft", follow_redirects=True)
    assert r.status_code == 200 and "待确认草案".encode() in r.data
    conn = core_db.get_conn()
    draft = json.loads(core_db.cfg(conn, "threshold_draft"))
    assert draft["version"] == "threshold-v1.1" and draft["source_run_id"] == run["id"]
    conn.close()
    assert client.post("/admin/threshold/confirm").status_code == 403

    login(client, "admin", "Admin@2026")
    r = client.post("/admin/threshold/confirm", follow_redirects=True)
    assert r.status_code == 200 and "threshold-v1.1".encode() in r.data
    conn = core_db.get_conn()
    assert core_db.cfg(conn, "threshold_version") == "threshold-v1.1"
    history = json.loads(core_db.cfg(conn, "threshold_history"))
    assert history[-1]["version"] == "threshold-v1.1"
    assert conn.execute("SELECT threshold_version FROM runs WHERE id=?",
                        (run["id"],)).fetchone()["threshold_version"] == old_version
    conn.close()

    login(client, "hrhead", "Hr@2026")
    client.post("/runs/create", data={"batch_id": 3}, follow_redirects=True)
    conn = core_db.get_conn()
    newest = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    assert newest["threshold_version"] == "threshold-v1.1"
    low = float(core_db.cfg(conn, "threshold_low"))
    high = float(core_db.cfg(conn, "threshold_high"))
    for prediction in conn.execute(
            "SELECT score,band FROM predictions WHERE run_id=? AND score IS NOT NULL",
            (newest["id"],)).fetchall():
        expected = "low" if prediction["score"] < low else (
            "mid" if prediction["score"] < high else "high")
        assert prediction["band"] == expected
    assert conn.execute(
        "SELECT COUNT(*) c FROM audit WHERE action='threshold_calibration_confirm'"
    ).fetchone()["c"] >= 1
    conn.close()

# -*- coding: utf-8 -*-
"""
自然语言分析问答（可追溯实现）
- 意图规则 + 系统真实指标计算，答案逐条附口径与证据页面链接；
- 继承权限与小样本抑制：低于最小人群阈值的分组回答"人数不足"，不返回可反推数值；
- 不使用生成模型编数字；无法回答时明确说明并给出可问示例（与 AI 降级原则一致）。
"""
from core.scoring import BAND_LABELS, org_drivers

# 意图关键词（单一事实来源：新增意图词只改这里）
DRIVER_KEYS = ("为什么", "原因", "驱动", "因素")
ACTION_KEYS = ("怎么办", "行动", "建议", "措施", "干预")
UNSCORABLE_KEYS = ("不可评分", "无法评估", "评不了")
RANKING_KEYS = ("哪个部门", "哪些部门", "最高", "最危险", "重点")
OVERVIEW_KEYS = ("高风险", "多少人", "几个", "总体", "概况", "覆盖")
EXPLICIT_KEYS = DRIVER_KEYS + ACTION_KEYS + UNSCORABLE_KEYS + ("多少", "概况", "覆盖", "最高", "重点")


def _dept_stats(conn, run_id, min_group):
    out, suppressed = [], []
    for r in conn.execute(
            "SELECT department g, COUNT(*) n, SUM(band='high') h, SUM(band='mid') m,"
            " SUM(band='low') l, SUM(band='unscorable') u FROM predictions"
            " WHERE run_id=? AND band!='excluded' GROUP BY department", (run_id,)).fetchall():
        name = r["g"] or "（未分配）"
        if r["n"] < min_group:
            suppressed.append(name)
            continue
        scored = r["h"] + r["m"] + r["l"]
        out.append({"dept": name, "n": r["n"], "high": r["h"], "mid": r["m"], "low": r["l"],
                    "uns": r["u"], "rate": (r["h"] / scored) if scored else 0})
    out.sort(key=lambda x: -x["rate"])
    return out, suppressed


def _drivers_for(conn, run_id, dept=None, top=3):
    import json
    q = ("SELECT band, contributions FROM predictions WHERE run_id=?"
        " AND band IN ('high','mid')" + (" AND department=?" if dept else ""))
    args = (run_id, dept) if dept else (run_id,)
    rows = [{"band": p["band"], "contributions": json.loads(p["contributions"])}
            for p in conn.execute(q, args)]
    return org_drivers(rows, top=top)


def answer(question, conn, run, metrics, min_group, scope=None, context=None):
    """返回 {answer, caliber, evidence:[(label,url)], answered:bool}。
    scope 非空时=提问者的组织授权范围（部门名），所有回答收敛到该范围内。
    context 为最近最多5轮对话元数据，只用于指代与意图承接，不参与数值计算。"""
    q = (question or "").strip()
    context = context or []
    caliber = "口径：预测期未来%d天 · 数据截止 %s · 模型 %s（相关性分析，非因果）" % (
        run["window_days"], run["data_cutoff_date"] or run["snapshot_date"], run["model_version"])
    if scope:
        caliber += " · 授权范围：%s" % scope
    depts, suppressed = _dept_stats(conn, run["id"], min_group)
    if scope:
        other = [d["dept"] for d in depts if d["dept"] != scope] + [s for s in suppressed if s != scope]
        if any(o and o in q for o in other):
            return {"answered": False, "caliber": caliber,
                    "answer": "该问题涉及你授权范围（%s）之外的组织，按权限规则不提供其细分数据。可询问本部门或全公司聚合口径以外的问题请联系HR负责人。" % scope,
                    "evidence": [("组织总览", "/")], "intent": "denied", "topic": scope}
        depts = [d for d in depts if d["dept"] == scope]
        suppressed = [s for s in suppressed if s == scope]
    known_depts = [d["dept"] for d in depts]
    hit_dept = next((d for d in known_depts if d and d in q), None)
    sup_dept = next((s for s in suppressed if s and s in q), None)
    explicit_intent = any(k in q for k in EXPLICIT_KEYS)
    previous = context[-1] if context else {}
    is_followup = any(k in q for k in ("那", "该部门", "这个部门", "它", "呢", "继续"))
    inherited_intent = previous.get("intent") if (is_followup or (hit_dept and not explicit_intent)) else None
    if not hit_dept and is_followup and previous.get("topic") in known_depts:
        hit_dept = previous["topic"]

    if not q:
        return _fallback(caliber, "问题为空。")
    if sup_dept:
        return {"answered": True, "caliber": caliber,
                "answer": "%s 人数低于最小人群阈值（%d人），按小样本保护规则不提供细分风险数值，仅计入全公司聚合。" % (sup_dept, min_group),
                "evidence": [("组织总览", "/")], "intent": "suppressed", "topic": sup_dept}
    if hit_dept and (any(k in q for k in DRIVER_KEYS)
                     or inherited_intent == "drivers"):
        drv, n = _drivers_for(conn, run["id"], hit_dept)
        if not drv:
            return _fallback(caliber, "%s 暂无足够的中高风险样本支撑驱动因素分析。" % hit_dept)
        txt = "；".join("%s（覆盖该部门 %.0f%% 中高风险人群）" % (d["name"], d["coverage"] * 100) for d in drv)
        return {"answered": True, "caliber": caliber,
                "answer": "%s 中高风险人群（%d人）的主要驱动因素：%s。以上为相关性，不代表因果，进入个体行动前须人工复核。" % (hit_dept, n, txt),
                "evidence": [("风险洞察-%s" % hit_dept, "/insights?dept=" + hit_dept), ("方案说明", "/model")],
                "intent": "drivers", "topic": hit_dept}
    action_request = any(k in q for k in ACTION_KEYS)
    if action_request or inherited_intent == "action":
        target = hit_dept or scope or "全公司"
        drv, _ = _drivers_for(conn, run["id"], hit_dept or scope)
        from core.summary import suggest_actions
        acts = suggest_actions([{"rule": d["rule"]} for d in drv])[:3]
        txt = "；".join("%s（%s级）" % (a["name"], a["level"]) for a in acts)
        return {"answered": True, "caliber": caliber,
                "answer": "基于%s当前主要驱动因素，预置行动库匹配的候选行动：%s。"
                          "以下仅为可选择方案；采纳后先创建组织级草稿，再补充负责人、期限并人工推进。"
                          % (target, txt),
                "evidence": [("行动中心-行动库", "/actions"), ("风险洞察", "/insights")],
                "actions": [{"key": a["key"], "name": a["name"], "level": a["level"],
                             "target": target} for a in acts],
                "intent": "action", "topic": target}
    if hit_dept:
        d = next(x for x in depts if x["dept"] == hit_dept)
        return {"answered": True, "caliber": caliber,
                "answer": "%s 纳入评分 %d 人：高风险 %d、中风险 %d、低风险 %d、不可评分 %d，高风险占比 %.1f%%（全公司 %.1f%%）。" % (
                    hit_dept, d["n"], d["high"], d["mid"], d["low"], d["uns"],
                    d["rate"] * 100, metrics["high_rate"] * 100),
                "evidence": [("风险洞察-%s" % hit_dept, "/insights?dept=" + hit_dept)],
                "intent": "overview", "topic": hit_dept}
    if any(k in q for k in RANKING_KEYS):
        if not depts:
            return _fallback(caliber, "暂无可展示的部门分组（可能均低于最小人群阈值）。")
        top3 = depts[:3]
        txt = "；".join("%s %.1f%%（%d/%d人）" % (d["dept"], d["rate"] * 100, d["high"], d["n"]) for d in top3)
        note = "另有 %d 个分组因人数不足被隐藏。" % len(suppressed) if suppressed else ""
        if scope:
            note += "（你的授权范围为 %s，仅展示该范围数据）" % scope
        return {"answered": True, "caliber": caliber,
                "answer": "按高风险占比排序的重点%s：%s。%s" % ("组织" if not scope else "范围", txt, note),
                "evidence": [("风险洞察-组织对比", "/insights"), ("组织总览", "/")],
                "intent": "ranking", "topic": top3[0]["dept"]}
    if any(k in q for k in DRIVER_KEYS):
        drv, n = _drivers_for(conn, run["id"], scope)
        txt = "；".join("%s（覆盖 %.0f%% 中高风险人群）" % (d["name"], d["coverage"] * 100) for d in drv)
        return {"answered": True, "caliber": caliber,
                "answer": "%s中高风险人群（%d人）的主要驱动因素：%s。以上为相关性，不代表因果。" % (
                    (scope + " ") if scope else "全公司", n, txt),
                "evidence": [("风险洞察-驱动因素", "/insights"), ("方案说明", "/model")],
                "intent": "drivers", "topic": scope or "全公司"}
    if any(k in q for k in UNSCORABLE_KEYS):
        return {"answered": True, "caliber": caliber,
                "answer": "本期不可评分 %d 人（关键特征缺失超过50%%，依据不足，不得归入低风险）。建议优先补齐这些员工的敬业度、薪酬带宽与加班数据后重跑预测。" % metrics["unscorable_n"],
                "evidence": [("组织总览-指标卡", "/"), ("数据与质量", "/upload")],
                "intent": "data_quality", "topic": scope or "全公司"}
    if any(k in q for k in OVERVIEW_KEYS):
        return {"answered": True, "caliber": caliber,
                "answer": "本期纳入评分 %d 人，可评分覆盖率 %.1f%%：高风险 %d 人（占可评分 %.1f%%）、中风险 %d、低风险 %d、不可评分 %d（单列）。" % (
                    metrics["in_scope"], metrics["coverage"] * 100, metrics["high_n"],
                    metrics["high_rate"] * 100, metrics["mid_n"], metrics["low_n"], metrics["unscorable_n"]),
                "evidence": [("组织总览", "/")], "intent": "overview",
                "topic": scope or "全公司"}
    return _fallback(caliber, "该问题超出当前问答能力范围（仅支持基于已发布结果的聚合分析问答，不回答个体身份、敏感属性或系统外信息）。")


def _fallback(caliber, reason):
    return {"answered": False, "caliber": caliber,
            "answer": reason + " 可尝试：『哪个部门风险最高』『销售中心为什么风险高』『不可评分有多少人』『高风险该怎么办』。",
            "evidence": [("组织总览", "/")], "intent": "fallback", "topic": None}

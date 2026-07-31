# -*- coding: utf-8 -*-
"""
AI 管理摘要与行动建议。
实现策略：
- 默认使用"可追溯规则模板"生成摘要：每一个数字都来自系统计算，逐条附证据链接；
- 若配置了环境变量 RETENTION_AI_API_KEY（OpenAI 兼容接口），则调用大模型润色叙事，
  失败时自动降级回规则模板并显示降级说明——AI 不可用不影响任何非 AI 功能。
"""
import json
import os
import re
import statistics
import urllib.request

AI_ENV_KEY = "RETENTION_AI_API_KEY"
AI_ENV_URL = "RETENTION_AI_API_URL"     # 如 https://api.openai.com/v1/chat/completions
AI_ENV_MODEL = "RETENTION_AI_MODEL"


def ai_available():
    return bool(os.environ.get(AI_ENV_KEY) and os.environ.get(AI_ENV_URL))


def build_summary(metrics, drivers, dept_stats, actions_stats, suppressed_groups):
    """规则模板摘要：结构=发生了什么/影响哪里/可能原因/建议下一步/重要限制。
    返回 (text, mode)。text 中 [证据] 标注均可在对应页面复核。"""
    m = metrics
    lines = []
    lines.append("【本期概况】截至 %s（预测期：未来%d天），纳入评分 %d 人，可评分覆盖率 %.0f%%；"
                 "高风险 %d 人（占可评分 %.1f%%），中风险 %d 人，不可评分 %d 人（已单列，未计入低风险）。[证据：组织总览-指标卡]"
                 % (m["cutoff"], m["window_days"], m["in_scope"], m["coverage"] * 100,
                    m["high_n"], m["high_rate"] * 100, m["mid_n"], m["unscorable_n"]))
    if dept_stats:
        top = dept_stats[0]
        lines.append("【重点组织】%s 高风险占比最高（%.1f%%，%d/%d 人），建议优先关注。[证据：风险洞察-组织对比]"
                     % (top["department"], top["high_rate"] * 100, top["high_n"], top["scored_n"]))
    if drivers:
        d_txt = "；".join("%s（覆盖 %.0f%% 的中高风险人群）" % (d["name"], d["coverage"] * 100) for d in drivers)
        lines.append("【可能原因】中高风险人群的主要驱动因素为：%s。以上为相关性分析，不代表因果结论。[证据：风险洞察-驱动因素]" % d_txt)
    if actions_stats["open"] or actions_stats["done"]:
        lines.append("【行动进展】进行中留任行动 %d 项，已完成 %d 项，逾期 %d 项。[证据：行动中心]"
                     % (actions_stats["open"], actions_stats["done"], actions_stats["overdue"]))
    else:
        lines.append("【建议下一步】当前尚无进行中的留任行动：建议对高风险且已人工确认的对象优先安排留任面谈"
                     "（Gallup 调研：52%的主动离职本可被组织的及时动作阻止），并对重点部门启动薪酬带宽位置回顾。[证据：行动中心-行动库]")
    limits = "【重要限制】风险为指定预测期内的估计而非事实，须经人工复核方可进入个体行动"
    if suppressed_groups:
        limits += "；%d 个小样本分组（<%s人）已按隐私规则隐藏明细" % (len(suppressed_groups), m["min_group"])
    if m["unscorable_n"]:
        limits += "；%d 人因关键特征缺失被标记为不可评分，请优先补齐数据" % m["unscorable_n"]
    lines.append(limits + "。")
    return "\n".join(lines), "template"


def polish_with_llm(template_text):
    """可选：调用 OpenAI 兼容接口润色（不注入新数字）。失败返回 None → 调用方降级。"""
    if not ai_available():
        return None
    try:
        req = urllib.request.Request(
            os.environ[AI_ENV_URL],
            headers={"Authorization": "Bearer " + os.environ[AI_ENV_KEY],
                     "Content-Type": "application/json"},
            data=json.dumps({
                "model": os.environ.get(AI_ENV_MODEL, "gpt-4o-mini"),
                "messages": [
                    {"role": "system",
                     "content": "你是HR分析助手。请把给定的管理摘要润色为更流畅的中文段落，"
                                "但绝对不得修改、新增或删除任何数字与结论，保留[证据：…]标注。"},
                    {"role": "user", "content": template_text}],
                "temperature": 0.2}).encode("utf-8"))
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        polished = data["choices"][0]["message"]["content"].strip()
        # 模型即使收到约束仍可能改数字；服务端做硬校验，不通过则强制降级。
        return polished if numeric_facts_unchanged(template_text, polished) else None
    except Exception:
        return None


def numeric_facts_unchanged(source, candidate):
    """确保 LLM 没有新增、删除或修改任何数字事实。"""
    pattern = r"\d+(?:\.\d+)?%?"
    # 顺序也必须一致，避免模型把两个数字互换后改变其业务归属。
    return re.findall(pattern, source or "") == re.findall(pattern, candidate or "")


def restructure_summary(template_text):
    """无 LLM 时的可追溯段落重组；只改变换行，不改任何事实或数字。"""
    lines = [line.strip() for line in (template_text or "").splitlines() if line.strip()]
    return "\n\n".join(lines)


def build_review_reason_draft(case_row, run_row, contributions):
    """基于案例真实证据生成复核理由草稿；不得代替人的独立风险判断。"""
    score = case_row["score"]
    cutoff = run_row["data_cutoff_date"] or run_row["snapshot_date"]
    factors = ["%s（相对贡献 +%.3f）" % (i["name"], i["contribution"]) for i in contributions[:3]]
    factor_text = "、".join(factors) if factors else "当前没有足够的稳定驱动因素"
    return (
        "参考 AI 草稿：该案例在未来%d天预测期内的风险指数为%.3f，"
        "数据截止日为%s。当前可追溯的主要相关因素为%s。"
        "上述因素仅表示与模型输出的相关性，不代表员工离职意图或因果关系；"
        "提交复核前需结合实际业务背景、近期变化及与员工的合规沟通逐项核实。"
        % (run_row["window_days"], score, cutoff, factor_text)
    )


def next_threshold_version(current_version):
    """threshold-v1.0 → threshold-v1.1；无法解析时从 v1.1 开始。"""
    match = re.fullmatch(r"threshold-v(\d+)\.(\d+)", current_version or "")
    if not match:
        return "threshold-v1.1"
    return "threshold-v%d.%d" % (int(match.group(1)), int(match.group(2)) + 1)


def build_threshold_calibration_draft(review_rows, backtest, current_thresholds):
    """用人机分歧分布生成保守的阈值校准草案，不自动生效。"""
    from core.scoring import HUMAN_BAND_MAP
    rows = [dict(r) for r in review_rows]
    decisive = [r for r in rows if r.get("human_band") in HUMAN_BAND_MAP
                and r.get("score") is not None]
    disagreements = [
        r for r in decisive
        if HUMAN_BAND_MAP[r["human_band"]] != r["model_band"]
    ]
    low_scores = [float(r["score"]) for r in decisive if r["human_band"] == "低"]
    high_scores = [float(r["score"]) for r in decisive if r["human_band"] == "高"]
    low = float(current_thresholds["low"])
    high = float(current_thresholds["high"])
    reasons = []

    if len(low_scores) >= 2:
        observed_low = statistics.median(low_scores)
        low = round(min(0.45, max(0.15, (low + observed_low) / 2)), 2)
        reasons.append("人工判为低风险的%d个样本中位分为%.3f" % (len(low_scores), observed_low))
    else:
        reasons.append("人工低风险样本不足2个，低阈值保持当前值")
    if len(high_scores) >= 2:
        observed_high = statistics.median(high_scores)
        high = round(min(0.80, max(0.45, (high + observed_high) / 2)), 2)
        reasons.append("人工判为高风险的%d个样本中位分为%.3f" % (len(high_scores), observed_high))
    else:
        reasons.append("人工高风险样本不足2个，高阈值保持当前值")
    if high - low < 0.10:
        midpoint = (high + low) / 2
        low, high = round(midpoint - 0.05, 2), round(midpoint + 0.05, 2)
        reasons.append("为避免中风险区过窄，保留至少0.10的阈值间隔")

    backtest_text = "暂无可用回溯分层"
    if backtest:
        backtest_text = "；".join(
            "%s%d人/实际离职率%.1f%%" % (x["label"], x["n"], x["actual_rate"] * 100)
            for x in backtest
        )
    return {
        "version": next_threshold_version(current_thresholds["version"]),
        "low": low,
        "high": high,
        "current_low": float(current_thresholds["low"]),
        "current_high": float(current_thresholds["high"]),
        "current_version": current_thresholds["version"],
        "review_count": len(rows),
        "decisive_count": len(decisive),
        "disagreement_count": len(disagreements),
        "reason": "；".join(reasons) + "。回溯依据：" + backtest_text
                  + "。本结果仅为校准草案，需管理员确认后才影响新预测。",
    }


# 预置行动库（每类附公开研究依据与适配的驱动因素）
ACTION_LIBRARY = [
    {"key": "stay_interview", "name": "留任面谈（Stay Interview）", "level": "个体",
     "triggers": ["R04", "R05", "R10"],
     "how": "由直线经理或HRBP发起30-45分钟一对一，围绕SHRM推荐的5个核心问题：什么让你留下/什么可能让你离开/想学什么/想被如何认可/我能做什么",
     "evidence": "Gallup 2021：52%的主动离职者表示公司本可做点什么留住他们；SHRM 将其列为最有效的前置留任工具，面谈本身即传递被重视感",
     "metric": "面谈完成率；30天后敬业度脉冲分变化"},
    {"key": "comp_review", "name": "薪酬带宽位置回顾", "level": "个体/团队",
     "triggers": ["R02", "R09"],
     "how": "对 compa_ratio<0.92 或近12个月零调薪的对象做市场对标，输出调整建议进入薪酬评审流程（系统不自动调薪）",
     "evidence": "实证研究中薪酬公平与留任相关性最强，绩效关联奖金影响最大（Int Review of Economics 2025）",
     "metric": "完成对标人数；调整建议采纳率"},
    {"key": "career_plan", "name": "职业发展计划与晋升评审", "level": "个体",
     "triggers": ["R03", "R10"],
     "how": "为晋升停滞>18个月者制定6个月发展计划（导师、轮岗、关键项目），纳入最近一次晋升评审名单",
     "evidence": "职业发展是非货币留任手段中证据最足的一项；被充分认可员工两年后离职概率低45%（2022-2024追踪研究）",
     "metric": "发展计划覆盖率；6个月内晋升/轮岗落地数"},
    {"key": "workload", "name": "工作负荷与排班调整", "level": "团队",
     "triggers": ["R01"],
     "how": "对近3个月加班>60小时的团队做负荷诊断：补员、需求排期削减、明确非紧急免打扰时段",
     "evidence": "加班/倦怠是几乎所有离职预测研究的第一梯队因子（IBM HR Analytics 系列研究）",
     "metric": "月均加班时长下降幅度；缺勤率变化"},
    {"key": "manager_coach", "name": "经理辅导与团队诊断", "level": "团队",
     "triggers": ["R06", "R07"],
     "how": "对经理频繁更换或团队离职率>18%的单元，安排经理一对一辅导 + 团队敬业度焦点小组，产出改进承诺",
     "evidence": "经理关系是 Visier 等留任产品预测模型的核心因子；同伴离职传染效应被组织网络研究反复验证",
     "metric": "团队敬业度分变化；后续90天团队离职率"},
    {"key": "onboarding_check", "name": "新人早期留任检查（3/6个月节点）", "level": "个体",
     "triggers": ["R08"],
     "how": "对司龄6-24个月员工执行结构化检查：入职体验回访、角色清晰度确认、导师匹配",
     "evidence": "Work Institute：52%的主动离职发生在入职第一年；Gallup 发现敬业度在入职6个月后普遍下滑",
     "metric": "首年留任率；新人敬业度分"},
]

REVIEW_DECISIONS = ["确认关注", "证据不足", "已知事件", "数据问题", "不适用", "暂缓"]
# 复核结论 → 案例状态 映射
DECISION_TO_STATUS = {"确认关注": "已确认", "证据不足": "已驳回", "已知事件": "已驳回",
                      "数据问题": "已驳回", "不适用": "已驳回", "暂缓": "待复核"}


def suggest_actions(contributions):
    """按个体/组织驱动因素匹配行动库（IBM『预测+处方』思路）"""
    trig = {c["rule"] for c in contributions}
    out = [a for a in ACTION_LIBRARY if trig & set(a["triggers"])]
    return out or ACTION_LIBRARY[:2]

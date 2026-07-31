# -*- coding: utf-8 -*-
"""
RetentionRadar · 组织离职预测分析系统
七步业务闭环：数据接入 → 质量检查 → 风险生成 → 组织洞察 → 原因解释 → 人工复核与行动 → 管理输出
启动：python app.py   （首次启动自动建库与演示账号；登录页有一键载入示例数据）
"""
import os

from core import db
from webapp import app, log

# 导入即向同一个 Flask 实例注册路由；顺序只约束 AI 路由复用行动写入助手。
from views import actions, ai, auth, data, governance, insights, reports, workbench  # noqa: E402,F401


if __name__ == "__main__":
    db.init_db()
    log.info("组织离职预测分析系统 starting at http://127.0.0.1:5050")
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5050")), debug=False)

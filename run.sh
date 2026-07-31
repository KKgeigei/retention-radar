#!/usr/bin/env bash
# 一键启动：安装依赖 → 启动服务（首次启动自动建库与演示账号）
set -e
cd "$(dirname "$0")"
python3 -m pip install -r requirements.txt
echo "启动组织离职预测分析系统：http://127.0.0.1:5050  （演示账号见 README）"
python3 app.py

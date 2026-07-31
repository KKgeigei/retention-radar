@echo off
rem 一键启动（Windows）：安装依赖 → 启动服务
cd /d %~dp0
python -m pip install -r requirements.txt
echo 启动组织离职预测分析系统：http://127.0.0.1:5050 （演示账号见 README）
python app.py

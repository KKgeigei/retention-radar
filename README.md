# RetentionRadar · 组织离职预测分析系统

> AI 原生决策支持系统：把员工数据变成 **风险 → 原因 → 行动 → 效果** 的完整留任业务闭环。
> 可解释规则模型与机器学习双轨对照，人机比对反馈闭环，隐私与权限治理内建。
> 全部示例数据为程序生成的虚构数据，不含任何真实个人信息、密钥或口令。MIT 开源。

**核心特性**：七步业务闭环（数据质检 → 风险评分 → 组织洞察 → 原因解释 → 人工复核 → 行动跟踪 → 管理报告）·
多轮 AI Copilot（追问指代 + 建议一键采纳转行动）· 复核页 AI 理由草稿（折叠式，不污染人的独立判断）·
报告 AI 润色（数字硬校验）· 人机比对 → 阈值校准的完整反馈闭环（版本化生效）·
纯 Python 逻辑回归与规则模型双轨对照（交叉验证 AUC 实时展示）· 六类角色 × 组织范围权限 · CSRF 防护 · Docker 一键部署。

---

## 1. 一分钟跑起来

环境要求：Python 3.9+（无需 Node、无需数据库服务，SQLite 内置）

```bash
# macOS / Linux
bash run.sh

# Windows
run.bat

# 或手动
pip install -r requirements.txt
python app.py
```

打开 http://127.0.0.1:5050 ，用演示账号登录（首次启动自动建库）：

| 账号 | 口令 | 角色 | 能看到什么 |
|---|---|---|---|
| `hrhead` | `Hr@2026` | HR负责人 | 完整业务闭环：总览/洞察/工作台/行动/报告/数据 |
| `hrbp_sales` | `Hrbp@2026` | HRBP | 销售中心范围内的聚合洞察、授权个体复核与行动 |
| `manager` | `Mgr@2026` | 业务经理 | 仅聚合视图与组织级行动，**接触不到任何个体数据** |
| `analyst` | `Data@2026` | 人才分析/数据团队 | 数据上传、质量、组织聚合与方案验证；不能复核或建行动 |
| `compliance` | `Gov@2026` | 员工代表/合规 | 只读治理、审计与方案说明；不能访问业务明细 |
| `admin` | `Admin@2026` | 系统管理员 | 配置与审计，**默认不见业务明细** |

> 口令为演示值，数据库中以哈希存储（werkzeug PBKDF2），权限在服务端校验。

## 2. 三分钟体验动线

1. 以 `hrhead` 登录 → 空状态页点击 **「一键载入自带示例数据」**（320 名虚构员工，含预埋异常）。
2. 进入 **数据与质量**：三个批次被拦截为「需修复」——预埋的 8 个质量异常场景（见 `sample_data/quality_anomalies.csv` 清单）被逐一命中：缺失员工 ID、非法枚举（需人工确认映射）、未来入职日期、标签泄漏列隔离、唯一键重复、敬业度缺失降级警告等。点开批次查看明细，**应用修复**（隔离异常行/列 + 确认映射）。
3. 对 current_scoring 批次点击 **「生成风险预测」** → 自动跳转 **组织总览**：风险分布、部门对比、两期趋势、AI 管理摘要（每个数字附证据位置）。
4. **风险洞察**：部门 → 团队下钻、Top 3 驱动因素（附研究依据）、小样本部门自动抑制显示「人数不足」。
5. **风险工作台**：打开高风险案例 → 查看个体驱动因素与历史变化 → **人工复核**（先填独立判断再看结论，用于人机比对）→ 确认后创建 **留任行动**（行动库按驱动因素自动匹配，附研究证据）。
6. **报告中心**：生成报告草稿 → 人工编辑确认 AI 摘要 → 发布 → **下载 PDF**。
7. 换 `manager` 登录验证权限隔离；换 `admin` 查看 **审计日志**（登录/复核/行动/报告/导出全留痕）与小样本阈值配置。
8. **方案说明** 页：模型方法、11 条规则权重与研究依据、回溯验证、规则/ML 双轨对照、已知限制。

## 3. 设计原则

| 原则 | 落地方式 |
|---|---|
| 业务先于模型 | 页面围绕 HR 决策任务组织，而不是围绕算法过程 |
| 人始终在环 | AI 结论必须经人工复核确认才能进入个体行动；AI 草稿可编辑、可拒绝、留痕 |
| 证据可追溯 | 每项结论显示数据批次、预测期、数据截止日与模型版本；AI 摘要逐条附证据位置 |
| 风险不是标签 | 风险表述为"指定预测期内的估计"，永远配文字说明；不可评分单列，绝不归入低风险 |
| 隐私最小化 | 匿名 ID、小样本抑制（<N 人显示"人数不足"）、角色 × 组织范围双重隔离、服务端校验 |
| 决策支持而非决策 | 系统不自动做出解雇/降薪/晋升否决等决定；不使用摄像头、情绪识别或私人通信数据 |

## 4. 数据规范

- **四类数据模板**（`sample_data/`，另有单一 XLSX 五工作表版）：`training_data`（含离职标签）、`current_scoring`（当前在职，物理禁止标签字段防未来信息泄漏）、`history_snapshots`（趋势对比）、`quality_anomalies`（预埋异常清单，供验证质检能力）。
- **标签口径**：未来 90 天自愿离职。第 90 天计入 / 第 91 天不计入；窗口内非自愿离职等竞争事件排除为空；观察窗未成熟不得作为负样本（`tests/test_core.py` 覆盖全部边界）。
- **质量检查**：完整性/唯一性/枚举/日期逻辑/标签泄漏五类，block 与 warning 两级，五种处理动作（拒绝行/隔离列/需确认映射/冲突处理/降级放行），阻断未解决不得进入正式预测。
- 示例数据由 `scripts/generate_sample_data.py` 生成（固定 seed 可复现），特征分布规律参考公开研究结论设计。

## 5. 风险模型（双轨制）

**透明规则模型 `rules-v1.0`**：11 条规则，每条的方向与权重全部公开（系统「方案说明」页可查），均有公开研究依据；在自带训练集上回溯验证分层有效。阈值可配置且版本化，历史结果按当时版本解释。**方案已在系统内明确标识为演示用描述性方案**。

**监督对照模型 `lr-v1.0`**：纯 Python 逻辑回归（零外部依赖），4 折交叉验证 OOF AUC 当页展示，标准化系数方向可解读；与规则模型同数据对照，因子方向互相印证，分歧因子进入规则复核清单。

规则设计参考的公开研究：

- IBM 预测性离职实践（预测 + 给经理"处方"的产品思路）：[CNBC 报道](https://www.cnbc.com/2019/04/03/ibm-ai-can-predict-with-95-percent-accuracy-which-employees-will-quit.html)
- IBM HR Analytics 公开数据集及其系列研究（加班、晋升间隔等关键因子）：[Kaggle](https://www.kaggle.com/datasets/pavansubhasht/ibm-hr-analytics-attrition-dataset)
- 离职预测机器学习系统综述（58 项研究）：[Wiley Engineering Reports 2025](https://onlinelibrary.wiley.com/doi/full/10.1002/eng2.70298)
- SHAP 可解释性研究（满意度/加班/薪酬为首要因子）：[Nature Scientific Reports](https://www.nature.com/articles/s41598-026-36424-2)
- 留任面谈有效性：[SHRM Stay Interview 指南](https://www.shrm.org/topics-tools/news/employee-relations/how-to-conduct-stay-interviews-5-key-questions)、Gallup 2021（52% 主动离职可被阻止）
- 负责任使用边界（个体分数限授权访问、聚合优先、人工复核）：[SHRM 风险警示](https://www.shrm.org/topics-tools/news/technology/dangers-using-predictive-analytics-to-gauge-employee-flight-risk)

## 6. AI 能力与降级

- AI 管理摘要默认由**可追溯规则模板**生成：全部数字来自系统计算，逐条附「[证据：页面位置]」标注，用户可编辑、确认后才进入报告。
- 可选配置环境变量启用大模型润色（OpenAI 兼容接口，只润色语言、禁止改动数字）：
  ```bash
  export RETENTION_AI_API_URL="https://api.openai.com/v1/chat/completions"
  export RETENTION_AI_API_KEY="你的密钥"     # 本仓库不含任何真实密钥
  export RETENTION_AI_MODEL="gpt-4o-mini"
  ```
- 服务端做**数字序列硬校验**——LLM 新增/删除/修改/交换任何数字都会被拒绝并降级。未配置或调用失败时自动降级为规则模板并在界面显示降级说明；所有非 AI 功能不受影响。
- **AI Copilot**：多轮对话式分析（5 轮上下文、支持追问指代），答案附口径声明与证据页面链接，继承提问者权限与小样本抑制规则（小样本部门回答"人数不足"、个体身份问题明确拒答）；行动建议可一键采纳为组织级草稿，每次提问留审计痕迹。

## 7. 测试与验证

```bash
python3 -m pytest tests/ -v      # 52 个用例：业务规则 + Flask 集成 + ML 管线 + CSRF/权限
```

单测覆盖：标签公式全部边界（第90/91天、竞争事件、未成熟窗口、非active）、风险区阈值边界、不可评分口径、质量场景。
集成测试覆盖：登录与未认证跳转、六类角色最小权限隔离（页面/导出/审计留痕）、示例数据端到端闭环、小样本抑制不泄漏、上传失败恢复、复核理由必填、未确认案例禁止建行动、报告未确认禁止导出、分析问答可追溯与越权拒答、CSRF 拦截。依赖版本已在 requirements.txt 锁定。
运行日志见 `logs/app.log`，业务操作审计在系统管理页可查。

## 8. 目录结构

```
retention_radar/
├── app.py                    # 入口：导入 webapp 与各视图模块，python app.py 启动
├── webapp.py                 # Flask 实例与共享设施：权限/CSRF/阈值缓存/审计钩子
├── views/                    # 8 个视图模块：auth/data/insights/workbench/actions/reports/ai/governance
├── core/
│   ├── scoring.py            # 90天标签公式、规则评分引擎、阈值分层单一口径、回溯验证
│   ├── ml_model.py           # 纯Python逻辑回归 lr-v1.0：4折OOF AUC、双轨参照、系数解读
│   ├── quality.py            # 质量检查：两级严重度、五种处理动作、标签成熟度、标识字段隔离
│   ├── summary.py            # AI 摘要/复核草稿/润色数字校验/阈值校准草案、行动库(附研究依据)
│   ├── qa.py                 # 可追溯分析问答：意图规则、多轮指代承接、范围与小样本约束
│   ├── data_io.py            # CSV/XLSX 解析、字段别名映射
│   └── db.py                 # SQLite 存储层与审计
├── templates/ · static/      # 页面与本地化 Chart.js（无外网依赖）
├── scripts/generate_sample_data.py   # 示例数据生成器（可复现，seed=42）
├── sample_data/              # 四类模板CSV + 单一XLSX + 元数据 + 异常清单
├── tests/                    # 52 个测试用例
├── Dockerfile                # 容器化运行（含 /healthz 健康检查）
└── run.sh / run.bat          # 一键启动
```

### Docker 运行

```bash
docker build -t retention-radar .
docker run -p 5050:5050 retention-radar
```

## 9. 开源与引用声明

- 本项目以 [MIT License](LICENSE) 开源。示例数据全部为程序生成的虚构数据，不含任何真实个人信息。
- 前端图表使用 [Chart.js](https://www.chartjs.org/)（MIT License），已本地打包于 `static/chart.umd.js`。
- 后端使用 Flask / openpyxl / pytest（BSD/MIT 类许可）。
- 研究结论引用均已在文中与系统「方案说明」页标注来源。

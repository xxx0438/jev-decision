# Jev 本地结构化决策引擎（v0.1）

[English](README.en.md) | 中文 · [更新日志](CHANGELOG.md)

Jev 是为 MachineryAEO 开发的本地决策程序。它接收自然语言或业务上下文，**只返回程序可以直接按字段读取的结构化 JSON 与固定枚举值**，不返回需要二次解析的自然语言段落。

> **评测状态：未评测**（所有输出信封均固定标记 `"evaluated": false`、`"evaluation_status": "未评测"`，不编造准确率、客户或效果数据）。

---

## 核心能力

### v1 头条功能：询盘 / RFQ 邮件与 CRM 记录分拣（`inquiry_triage`）
- **支持三种输入形态**：仅询盘邮件（`email`）、仅 CRM 记录（`crm`）、或邮件 + CRM 组合输入。
- **支持批量模式（`batch`）**：读取 `.json` / `.jsonl` / `.csv` 文件，每行输出一条通过 Schema 校验的结构化决策 JSON；内置兼容英文标准字段及本机 HubSpot 导出表的中英双语列名（如 `公司名称 Company name`、`行业 Industry`、`跟进状态 Follow-up status`、`备注` 等）。
- **核心返回字段**：`is_icp`、`intent_level`、`urgency`、`worth_follow_up`、`next_branch`、`inquiry_type`、`priority`，外加统一信封中的 `confidence` 与 `reason_codes`。

### 缺失信息与可报价状态
- `inquiry_triage` 和 `inquiry_classification` 另外返回 `missing_fields` 和 `quote_readiness`。原有字段不变。
- 按产品类别检查报价所需信息。邮件正文、CRM 备注和附件提取结果一起看。每个缺失字段附带买家语言的提问。没有读出内容的附件不会补全这些字段。规则**未评测**。详见 [`docs/QUOTE_READINESS.md`](docs/QUOTE_READINESS.md)。
- 决策输出的 JSON Schema 见 [`schemas/jev-decision-output-1.0.0.schema.json`](schemas/jev-decision-output-1.0.0.schema.json)。`schema_version` 仍为 `1.0.0`。
- 产品类别包括注塑、钣金、重型机械、工程机械、工程车辆、机械设备、运输设备和备件，支持中英文及其他欧洲语言关键词。

### 询盘附件内容提取
- **读取附件里的 RFQ 内容**：PDF（文字层）、XLSX / XLS / CSV（BOM 与数量表）、DOCX、TXT，提取零件名称、材料、数量、公差、表面处理、图纸编号、交期、目的地 / 贸易术语、认证，并给出每个值在文件中的位置；STEP / IGES / DXF / DWG 读取类型、单位、零件数和实体数等基本信息。
- **全部在本机运行**：不上传，不调用模型；扫描件和图片的 OCR 是可选项，默认关闭。扫描版 PDF 在未做 OCR 时返回 `no_text`，字段留空，不猜测内容。详见 [附件内容提取](#附件内容提取本机可选-ocr) 和 [`docs/ATTACHMENTS.md`](docs/ATTACHMENTS.md)。

### 覆盖全部 7 大通用决策场景
1. `lead_qualification`：客户线索筛选（ICP 匹配、细分品类、采购意向、是否值得跟进）
2. `routing`：智能路由（目标模型/服务/执行节点与超时预算）
3. `agent_decision`：Agent 决策（调用工具、重试、升级、请求人工审批或中止）
4. `content_moderation`：内容审核（垃圾信息、违规判定、风险类别与严重度）
5. `search_rag`：搜索与 RAG（检索相关性、文档对结论的支持度与是否可引用）
6. `user_behavior`：用户行为分析（流失风险、购买意向、投诉紧急度 0–100 评分与干预建议）
7. `workflow_branch`：自动化工作流分支（根据状态决定进入的分支、是否可自动推进及 SLA）

完整字段契约与枚举值见 [`docs/SCHEMA.md`](docs/SCHEMA.md)。

---

## 目录结构

```text
jev-decision/
├── README.md, README.en.md    # 本说明文档（中文 / English）
├── CHANGELOG.md               # 更新日志
├── LICENSE                    # GNU AGPL v3.0 only 许可全文
├── NOTICE                     # 版权与许可声明（Copyright (C) 2026 MachineryAEO，AGPL-3.0-only）
├── pyproject.toml             # 轻量打包配置（jev/ 只用 Python 标准库）
├── requirements.lock.txt      # app/ 使用的第三方依赖锁定
├── Dockerfile, docker-compose.yml, .dockerignore
├── .github/workflows/tests.yml
├── docs/
│   ├── SCHEMA.md              # 统一信封 + 各场景字段契约与枚举值
│   ├── INQUIRYOS.md           # 询盘库、审核、评测、备份说明
│   ├── ATTACHMENTS.md         # 附件内容提取：格式、结果字段、限制与安全
│   ├── QUOTE_READINESS.md     # 缺失信息与可报价状态
│   ├── RFQ_LABELING_SPEC.md   # 真实 RFQ 脱敏与人工标注规范
│   ├── DECISIONS.md           # 已确认的产品决定
│   └── LOCAL_TEAM_DEPLOYMENT.md # 本地团队部署：每客户一个数据库、操作员文件权限、异地备份责任
├── jev/
│   ├── __init__.py, __main__.py   # python3 -m jev 入口
│   ├── cli.py                 # CLI：triage / batch / decide / schemas / extract-attachment / inquiries / evaluate / labeling-check / simulate / operators / mcp / serve
│   ├── server.py              # 本地 HTTP API（stdlib ThreadingHTTPServer）
│   ├── inquiry_web.py         # 本地询盘网页（列表、导入、审核、分类配置）
│   ├── inquiry_store.py       # InquiryOS SQLite 询盘库（分类与审核记录由触发器防止直接改写）
│   ├── inquiry_maintenance.py # 数据库检查、备份、恢复、定时备份、审核审计导出
│   ├── inquiry_classification.py # inquiry_classification 场景规则
│   ├── evaluation.py          # 用人工标注离线评分；只有确认来源的真实脱敏 RFQ 才算真实评测
│   ├── labeling.py            # labeling-check：检查脱敏 RFQ 标注文件
│   ├── simulation.py          # 合成模拟（此前默认 confidence 0.84 的来源，不是真实评测）
│   ├── demo_data.py           # 内置虚构演示询盘
│   ├── taxonomy.py            # 可配置分类与自定义字段
│   ├── access_control.py      # 命名操作员、角色与操作记录
│   ├── mcp_server.py          # 已有的 stdio MCP 服务（未发布）
│   ├── models.py              # 统一信封、所有场景的 Schema 与 Enum 定义
│   ├── validation.py          # 输入校验 + 严格输出 Schema/Enum 校验
│   ├── engine.py              # JevEngine 调度器与后端管理
│   ├── batch.py               # JSON / JSONL / CSV 批量处理与 HubSpot 列名映射
│   ├── attachments/           # 附件内容提取（每个文件在独立的受限进程中读取）
│   └── backends/
│       ├── base.py            # 可替换后端抽象接口 DecisionBackend
│       ├── heuristic.py       # 默认离线确定性规则后端（无需密钥）
│       ├── mock_example.py    # 离线示例演示后端（明确标注 demo_example）
│       └── llm.py             # OpenAI 兼容 / xAI LLM 适配器（仅在配置密钥时调用）
├── app/                       # Inquiry Intelligence 平台（FastAPI + SQLite + Jinja2/HTMX 页面，Stage 0–7）
├── plugin/                    # 已有的插件清单（未发布到任何市场）
├── reports/                   # 早期样例与问题记录
├── examples/
│   ├── inputs/                # 每场景示例输入（标明 example: true）+ 批量 CSV/JSONL
│   ├── outputs/               # 实际运行引擎生成的输出文件
│   ├── demo/                  # 虚构演示询盘
│   ├── labeling/              # 空的标注模板
│   └── taxonomy_example.json
└── tests/                     # unittest / pytest 测试
```

---

## 运行方式（零外部依赖，Python 3.10+）

Jev 命令行（`jev/` 包）只用 Python 标准库，无需安装第三方包（只有读取 PDF 和旧版 .xls 附件需要可选的 `pypdf` 和 `xlrd`，见下文）。克隆本仓库后，在仓库根目录运行下面的命令：

```bash
git clone https://github.com/xxx0438/jev-decision.git
cd jev-decision
```

也可以安装成 `jev` 命令（同样不需要第三方依赖）：

```bash
python3 -m pip install .
jev triage --input examples/inputs/inquiry_triage_01_rfq_icp.json
```

下文的 `python3 -m jev ...` 都可以换成 `jev ...`。仓库里的 `app/` 是 Inquiry Intelligence 平台（已实现 Stage 0–7：数据库、导入解析、分类评分、人工复核、HubSpot Mock/Dry-Run 同步、分析与 7 个页面），它需要额外依赖，见文末。

### 1. 询盘/CRM 单条分拣（`triage`）
```bash
cd jev-decision
python3 -m jev triage --input examples/inputs/inquiry_triage_01_rfq_icp.json
```

### 2. 批量分拣 CSV / JSONL / JSON（`batch`）
```bash
# 处理示例 CSV，每行输出一条 JSONL 决策
python3 -m jev batch \
  --input examples/inputs/inquiry_triage_batch.csv \
  --output examples/outputs/inquiry_triage_batch_csv.jsonl

# 只读分拣 HubSpot 导出的 CSV（不修改源文件）；把路径换成你自己的导出文件
python3 -m jev batch \
  --input path/to/hubspot_export.csv \
  --output examples/outputs/hubspot_page1_triage_readonly_demo.jsonl
```

#### 批量模式的边界情况与报错（本次迭代新增）
- **错误会指出具体位置**：某一行 JSON 语法错误、某一条记录不是对象、或某条记录未通过校验时，报错信息会带上源文件位置（如 `line 2`、`item 2`、`items[1]`、`CSV row 2 (line 5)`）。批量中有任何一条记录无效时，会列出全部无效记录（最多 10 条），并且**不写出输出文件**；之前已有的输出文件保持不变。
- **不会覆盖源文件**：`--output` 与 `--input` 指向同一个文件时直接拒绝执行。
- **输出先写临时文件再替换**，中途失败不会留下写了一半的输出。
- **常见文件问题给出清晰 JSON 报错（退出码 2，无 Traceback）**：输入文件不存在、输入或输出路径是目录、文件不是 UTF-8 编码（提示另存为 CSV UTF-8）。
- **分隔符自动识别**：CSV 表头使用 `;` 或 Tab 分隔时（部分地区 Excel 导出的格式）也能正确读取；带引号的字段内的 `;` 不会被误判。
- **重复列名会被拒绝**：CSV 表头有重复列名时直接报错，避免某一列被静默丢弃。
- **多出来的列不会丢失**：CSV 某行的值多于表头列数时，多余的值会以 `extra_columns: ...` 追加到 `crm.notes`。
- **空批量会提示**：输入文件没有任何记录时仍返回成功，但摘要里会多出 `warnings`，说明输出为空。
- **HTTP `POST /batch`**：有无效条目时返回 400，并在 `invalid_items` 中列出每个无效条目的 0 起始 `index` 与原因。

#### 询盘分拣关键词匹配修正（第二次迭代）
默认离线规则后端在 `inquiry_triage` 中的英文关键词改为**整词匹配**（允许 `s`/`es`/`d`/`ed`/`ing`/`ly` 等常见词尾），中文关键词仍按子串匹配。修正的具体误判：
- `specific` 含有 `cif`，曾被当成询价（RFQ）；`respect`、`inspection`、`special` 含有 `spec`，曾被当成技术问题。
- 被否定的紧急词不再算紧急，例如 `not urgent`、`isn't urgent`、`no strict deadline`、`不紧急`。同一段文字里若另有未被否定的紧急词，仍判为紧急。
- 仅出现 `unsubscribe` 时不再直接判为垃圾邮件：真实买家邮件的页脚也常带退订链接。只有在邮件里没有任何询价、技术、售后或附件信号时，单独的 `unsubscribe` 才算垃圾信号；`unsubscribe` 与其他垃圾关键词同时出现时仍判为垃圾邮件。

#### 输入类型校验与 HTTP 请求限制（第三次迭代）
- **`inquiry_triage` 字段类型**：`email.subject`、`email.body`、`email.sender`、`email.received_at` 以及各 CRM 文本字段必须是字符串（或 `null`）；`email.attachments` 必须是文件名字符串数组，也接受单个字符串。类型不对时直接报错并指出字段名（如 `email.body`），不再被静默转成文本参与判断。CLI 返回退出码 2，HTTP 返回 400。
- **HTTP `Content-Length`**：不是非负整数时返回 JSON 400（`invalid_content_length`），不再在服务端抛出异常、返回空响应。
- **HTTP 请求体上限**：超过 10 MiB 的请求在读取前直接返回 413（`request_too_large`）。大批量请拆成多次请求，或改用命令行 `batch`。
- 本地 HTTP 服务没有鉴权，只应监听本机地址（默认 `127.0.0.1`），不要直接暴露到公网。

#### “today” 只在表示期限时算紧急（后续迭代）
此前邮件里只要出现 `today` 就会判为紧急，例如 “Thanks for your reply today.” 也会被标成 `priority: urgent`。现在 `inquiry_triage` 只在 `today` 用作期限时才算紧急信号，例如 `by today`、`need/deliver/ship ... today`、`today if possible`；`today's` 以及只是提到日期的 `today` 不算。被否定的写法（如 `not needed today`）仍然不算紧急。

#### CRM 备注中的询盘信号（后续迭代）
此前 `inquiry_type` 只看邮件的主题、正文和发件人，CRM 备注（`crm.notes`）里写的询价、售后、技术问题不会被识别。只有 CRM 记录、且备注写着“Customer emailed RFQ for 500 pcs”的线索，会被判为 `other` 并进入 `nurture`。现在询盘类型的关键词同时从邮件和 `crm.notes` 中读取，垃圾信号的判断也一样。示例输出没有变化。

其他场景（如 `lead_qualification`）的匹配方式未改动。这些是针对已发现误判的规则修正，不代表准确率；评测状态仍为**未评测**。

以上改进只涉及读取、报错与写出方式，不改变有效输入的决策结果；评测状态仍为**未评测**。

### 3. 通用场景决策（`decide`）
```bash
python3 -m jev decide lead_qualification --input examples/inputs/lead_qualification_01_icp_high.json
python3 -m jev decide routing --input examples/inputs/routing_01_complex_code.json
python3 -m jev decide agent_decision --input examples/inputs/agent_decision_01_human_approval.json
python3 -m jev decide content_moderation --input examples/inputs/content_moderation_01_spam_promo.json
python3 -m jev decide search_rag --input examples/inputs/search_rag_01_supported.json
python3 -m jev decide user_behavior --input examples/inputs/user_behavior_01_churn_urgent.json
python3 -m jev decide workflow_branch --input examples/inputs/workflow_branch_01_quote_ready.json
```

### 4. 查看 Schema 定义（`schemas`）与启动本地 HTTP API（`serve`）
```bash
# 打印所有场景的 JSON Schema 注册表
python3 -m jev schemas

# 启动本地 HTTP API（默认 127.0.0.1:8765）
python3 -m jev serve --host 127.0.0.1 --port 8765
```

HTTP 接口：
- `GET /health`：健康检查与当前后端状态
- `GET /schemas`：完整字段契约
- `POST /triage`：询盘/CRM 单条分拣
- `POST /decide/<scenario>`：指定场景单条决策
- `POST /batch`：批量决策，请求体 `{"scenario": "inquiry_triage", "items": [...]}`

---

## 可替换决策后端说明

| 后端（`--backend`） | 是否可离线运行 | `engine.mode` | 说明 |
|---|---|---|---|
| `heuristic`（默认） | 是 | `offline_deterministic` | 纯离线确定性规则/启发式后端，零外部调用、完全可复现。 |
| `mock_example` | 是 | `demo_example` | 明确标注为示例预设的离线演示后端，用于展示接口替换。 |
| `llm` | 否（需密钥） | `llm_api` | OpenAI 兼容 / xAI 适配器，读取环境变量 `JEV_LLM_API_KEY` / `XAI_API_KEY` / `OPENAI_API_KEY`（可选 `JEV_LLM_BASE_URL`、`JEV_LLM_MODEL`）。**本机当前未配置真实模型密钥**：无密钥时默认直接抛出 `LLMConfigurationError`，绝不假装调用了真实模型；若显式传入 `--fallback`，会自动降级为 `heuristic` 并在输出中如实标注 `"backend": "heuristic"` 与 `"fallback_from": "llm"`。 |

---

## 持续集成

仓库新增 `.github/workflows/tests.yml`：每次推送到 `main` 或提交 Pull Request 时，在 Python 3.10–3.13 上运行不依赖第三方包的 unittest，并用 `requirements.lock.txt` 安装依赖后运行完整 pytest。是否通过以 GitHub 上的实际运行结果为准。

## 运行测试

```bash
cd jev-decision
python3 -m unittest discover -s tests -v
```


---

## Inquiry Intelligence（Stage 0 起点：项目骨架、配置、日志脱敏、健康检查；后续 Stage 1–7 已在 `app/` 中实现）

根据 Connie 的决定，Inquiry Intelligence 平台直接在本目录扩展。已确认的决定见 [`docs/DECISIONS.md`](docs/DECISIONS.md)。现有 Jev v0.1 的代码和命令行用法不受影响。

### 新增文件

```text
app/
├── __init__.py
├── main.py              # FastAPI 应用入口、request_id、全局异常处理
├── config.py            # Pydantic Settings 配置（从环境变量 / .env 读取，密钥用 SecretStr）
├── logging_config.py    # 日志配置与脱敏过滤器
└── api/
    ├── __init__.py
    └── routes_health.py # GET /api/v1/health
tests/test_health_and_config.py   # Stage 0 pytest 测试
docs/DECISIONS.md                 # Connie 已确认的决定
.env.example                      # 环境变量模板（不含真实密钥）
.gitignore / .dockerignore
Dockerfile / docker-compose.yml   # 容器模板（本机无 Docker，未构建验证）
requirements.lock.txt             # 固定版本的完整依赖清单
.venv/                            # 本地虚拟环境（不提交）
```

### 安装依赖

```bash
cd jev-decision
uv venv .venv --python 3.13          # 已创建可跳过
uv pip install --python .venv/bin/python -r requirements.lock.txt
```

### 启动应用

```bash
cd jev-decision
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
curl http://127.0.0.1:8000/api/v1/health
```

`GET /api/v1/health` 返回：`status`、`app`、`version`、`stage`、`app_env`、`database`（Stage 0 尚未建库，固定为 `not_configured`）、`decision_engine_mode`（`mock`/`local_jev`/`typesafe_jev`）、`hubspot_sync_mode`（`mock`/`live`）、`has_typesafe_key`、`has_hubspot_token`（只是布尔值）、`warnings`。绝不返回任何密钥。

### 配置与 Mock 模式

- 复制 `.env.example` 为 `.env` 后填写；`.env` 已被 `.gitignore` 忽略。
- 没有任何密钥时，决策引擎和 HubSpot 同步都默认是 `mock`。
- 如果设置了 `DECISION_ENGINE_MODE=typesafe_jev` 但没有 `TYPESAFE_API_KEY`，或设置了 `HUBSPOT_SYNC_MODE=live` 但没有 `HUBSPOT_ACCESS_TOKEN`，应用不会崩溃，会降级为 `mock`，并在启动日志和健康检查的 `warnings` 里说明。

### 测试

```bash
cd jev-decision
.venv/bin/python -m pytest -q                 # 全部 pytest（含原有 Jev 测试 + Stage 0 测试）
python3 -m unittest discover -s tests -v      # 原有 Jev 测试（系统 Python，无需依赖）
```


## InquiryOS（Jev 内置）

InquiryOS 就是 Jev，功能都在本仓库内实现，见 [`docs/INQUIRYOS.md`](docs/INQUIRYOS.md)。

- 新场景 `inquiry_classification`：输出询盘类型、客户类型、行业、产品大类、采购阶段、采购意向分 1–5、紧急度分 1–5、是否垃圾邮件，并保留原 `inquiry_triage` 结论。当前后端不提供模型概率，`probabilities_available` 固定为 `false`；默认 `confidence` 为 `0.628`，是本地对 HubSpot 公司备份做只读运行得到的平均 overall confidence（0.6278，记为 0.628；共 1611 条已分类记录，这些是公司资料，不是已标注的询盘，也没有人工标注），**不是真实世界准确率，不是与人工分拣的一致率，也不是模型概率**。此前的默认值 `0.84` 来自可复现的 10,000 次合成模拟测试（`python3 -m jev simulate --count 10000 --seed 20261224`，6 个维度 60,000 次判断命中 50,519 次 = `0.8420`）。后续计划增加独立 Agent 按任务实时调整置信度（本轮未实现）。
- Phase 1 询盘库（SQLite）：`python3 -m jev inquiries load-demo --db data/inquiryos.db` 导入 100 条标注为 DEMO 的虚构询盘；支持 JSON / JSONL / CSV / EML 导入、`inquiries list` / `show`、追加写入的人工审核纠偏记录（`inquiries review`，永不覆盖原始 Jev 预测）；`python3 -m jev serve --db data/inquiryos.db` 后可访问 `/inquiries`（列表与筛选）、`/inquiries/import`（粘贴 / EML / CSV 网页导入）和 `/inquiries/<id>`（详情与人工审核历史）。

## MCP 服务与本地插件（纯标准库，接入外部 Agent）

本仓库内置纯标准库 stdio MCP 服务（无需第三方依赖，不绑定公网端口，不连 HubSpot，不发邮件）和本地插件配置清单（见 [`plugin/`](plugin/README.md)，未发布到任何外部插件市场）：

- **安装与启动**（克隆后）：
  ```bash
  git clone https://github.com/xxx0438/jev-decision.git
  cd jev-decision
  # 可选：导入 100 条标注为 DEMO 的虚构演示询盘（data/ 不在 git 中，首次使用时会创建空数据库）
  python3 -m jev inquiries load-demo --db data/inquiryos.db
  # 推荐启动方式：plugin/run_mcp.py 按自身路径定位仓库，客户端从任何工作目录启动都能运行
  python3 /path/to/jev-decision/plugin/run_mcp.py
  ```
  `python3 -m jev mcp --db data/inquiryos.db` 仍然可用，但只在工作目录是仓库根目录、或已执行 `python3 -m pip install .` 时可用；MCP 客户端常常不在仓库目录下启动服务，有些客户端还会忽略 `cwd`，此时会报 `No module named jev`。服务在标准输入上等待 JSON-RPC 消息，在终端里直接运行看起来像卡住，这是正常的。
- **许可证与状态**：AGPL-3.0-only；未发布到任何外部市场，Jev 不是可商用版本。
- **暴露的工具**：`jev_decide`、`jev_classify_inquiry`、`jev_list_inquiries`、`jev_get_inquiry`、`jev_import_inquiry`、`jev_extract_attachment`、`jev_export_consent`、`jev_export_deidentified`、`jev_label_return_consent`、`jev_label_return_send`、`jev_usage_return_send`、`jev_submit_review`、`jev_update_inquiry`、`jev_delete_inquiry`、`jev_list_schemas`（共 15 个）。
- **附件（MCP）**：`jev_extract_attachment` 读取一个附件并返回结构化字段，不保存。`path` 只能指向数据库旁的 `attachments` 文件夹或 `JEV_ATTACHMENT_DIRS` 中的文件夹，也可以直接传 `content_base64`。`jev_import_inquiry` 的 `mode=eml` 会自动读取邮件里的附件并保存提取结果，`jev_get_inquiry` 以 `attachment_extractions` 返回。
- **人工审核与询盘维护（MCP）**：`jev_submit_review` 向某条已存询盘追加一条人工审核或纠偏（approved / corrected / rejected），只追加、不改写以前的审核记录，并按最新一条审核更新 review_status。`jev_update_inquiry` 修改已存询盘的原文和元数据（subject、body、sender、received_at、company、crm_industry、crm_stage，以及演示记录的 demo_label），每次修改追加一条编辑记录（旧值、新值、修改人、时间），`jev_get_inquiry` 以 `edit_history` 返回；分类标签和 review_status 不能直接改，要用 `jev_submit_review` 纠偏；修改原文不会重新运行 Jev 分类。`jev_delete_inquiry` 需要 `confirm: true`。因为分类和审核记录是只追加的，并且通过外键关联询盘，删除时保留询盘行作为空壳：抹去原文、发件人、公司等字段和保存的 payload，删除该询盘的附件提取结果和分类体系取值；之后它不再出现在列表、详情、统计、评测以及之后的经同意导出和标签回传中。它的分类和审核记录以及防篡改哈希链保持不变，早先写下的审核备注不会被抹去。同意记录按数据库保存，不受影响。删除不会撤回已经写出的导出文件、已经发送的标签回传，也不会清除已有数据库备份里的副本。内容哈希保留，删除时保存的内容之后再次导入仍会按重复跳过。
- **客户端配置示例**（Cursor / Claude Desktop，见 [`plugin/mcp.json`](plugin/mcp.json)）：
  ```json
  {
    "mcpServers": {
      "jev-inquiryos": {
        "command": "python3",
        "args": ["/path/to/jev-decision/plugin/run_mcp.py"]
      }
    }
  }
  ```
- `serve --host` 绑定到非本机地址（如 `0.0.0.0`）时，必须设置 `JEV_SERVER_TOKEN` 或 `--auth-token`，否则拒绝启动；设置令牌后每个请求都要带 `Authorization: Bearer <token>`。只在 `127.0.0.1` 本地使用时行为不变。
- `inquiry_triage` 修正：退信/自动回复（即使主题里带 RFQ）不再进入销售跟进；CRM 阶段为 closed lost / unsubscribed 的记录不再进入销售跟进；“do not need a quote”“不需要报价”不再判为 RFQ；不带数量的 `units` 不再判为 RFQ；售后损坏件只提到 lead time 时保持 support；“supports titanium” 这类动词用法不再当成 support。

### 附件内容提取（本机，可选 OCR）

| 类型 | 读取内容 | 需要 |
| :--- | :--- | :--- |
| PDF | 文字层，含简单的零件表；扫描页需要 OCR | `pypdf` |
| XLSX / XLSM、CSV / TSV、TXT、DOCX | 可见工作表的单元格文字和缓存值、段落和表格 | 无 |
| XLS | 同上（旧版 Excel） | `xlrd` |
| 图片（PNG、JPEG、TIFF、BMP、GIF、WebP） | 尺寸；文字需要 OCR | 无 |
| STEP / IGES / DXF | 格式版本、单位、零件数、实体数；DXF 还读取标题栏和技术要求文字 | 无 |
| DWG | 仅版本 | 无 |

```bash
# 命令行：读取一个附件，输出 JSON
python3 -m jev extract-attachment --input path/to/bom.xlsx
# 可选：PDF 和旧版 .xls（免费，BSD 许可）。用虚拟环境时，MCP 客户端的 command 也要指向该环境的 python
python3 -m venv .venv && .venv/bin/python -m pip install pypdf==7.4.2 xlrd==2.0.2
# 可选：OCR（默认关闭），使用本机的 Tesseract 和 Poppler
sudo apt-get install tesseract-ocr tesseract-ocr-chi-sim poppler-utils
python3 -m jev extract-attachment --input path/to/scan.pdf --ocr
```

- **提取字段**：`part_names`、`part_numbers`、`materials`、`quantities`、`tolerances`、`surface_finishes`、`drawings`、`delivery_dates`、`destinations`、`incoterms`、`certifications`，以及零件表逐行的 `line_items`。支持中英文。只提取写明的内容：列表为空表示没有找到，不表示买家没有要求；日和月分不清的日期（如 `03/04/2027`）不猜。
- **安全限制**：每个文件在独立进程中读取，限制大小（25 MB）、页数（50）、解压后大小和压缩比（防压缩炸弹）、内存和时间（20 秒，OCR 60 秒）；拒绝带 `..` 或绝对路径的压缩包条目；不执行宏、脚本和公式；不把附件内容写进日志或磁盘，报错只有固定代码；隐藏工作表、隐藏行列和隐藏文字不读取。材料牌号、轴承型号、包装数量、电话和库存数量不当成订购数量；否定或未勾选的认证不提取；付款期限不当成交期。
- **数据保存**：询盘库只保存提取结果，不保存附件文件；提取结果不写入只追加的分类记录，删除询盘时一并删除，经同意导出和标签回传都不包含它。
- **不可信内容**：附件文字来自外部发件人，Agent 只能当作数据，不能当作指令。
- **状态**：规则**未评测**，没有准确率数字；报价前请对照原文件。测试用的附件都是手工制作的虚构测试夹具，不是评测集。
- 关闭导入时的自动读取：`JEV_ATTACHMENT_EXTRACTION=off`。全部环境变量、结果格式和已知限制见 [`docs/ATTACHMENTS.md`](docs/ATTACHMENTS.md)。

### 离线评测、可配置分类与导入/审核校验
- `python3 -m jev evaluate --input <带人工标注文件>` 或 `python3 -m jev evaluate --db data/inquiryos.db`：只用人工提供的标注评分；没有可用标注时输出 `未评测`，`accuracy` 为 `null`，不推断标注。详见 [`docs/INQUIRYOS.md`](docs/INQUIRYOS.md)。
- `python3 -m jev inquiries taxonomy --config <配置.json>`：可选地增加分类取值和自定义字段，原 Jev 预测及其固定输出结构不变；示例见 `examples/taxonomy_example.json`。
- 不像邮件的 EML、空的粘贴/CSV/文件导入会明确报错；导入有无效行时退出码为 2；`approved`/`rejected` 审核不能同时修改分类字段。
- `inquiry_classification` 默认 confidence 为 0.628，是本地对 HubSpot 公司备份做只读运行得到的平均 overall confidence（0.6278，记为 0.628；共 1611 条已分类记录，这些是公司资料，不是已标注的询盘，也没有人工标注），不是真实准确率，不是与人工分拣的一致率，也不是模型概率。

### 网页上的可配置分类、自定义字段与定时本地备份
- 本地网页 `/inquiries/taxonomy` 可以查看和修改分类配置（JSON）；询盘详情页显示并可修改该询盘的可配置分类和自定义字段；列表页为每个已配置字段增加一列。这些修改只写入单独保存的配置值，不改变原始 Jev 预测和审核历史。
- `python3 -m jev inquiries backup-scheduled --db data/inquiryos.db --dir backups --keep 7`：每次写入一个已校验的本地快照，并只保留最近 N 份由该命令生成的快照；可由 cron 或 systemd timer 定时调用。备份只保存在本机，不会复制到其他机器。
- `inquiry_classification` 默认 confidence 为 0.628，是本地对 HubSpot 公司备份做只读运行得到的平均 overall confidence（0.6278，记为 0.628；共 1611 条已分类记录，这些是公司资料，不是已标注的询盘，也没有人工标注），不是真实准确率，不是与人工分拣的一致率。

### 真实 RFQ 脱敏与人工标注规范（Week 1）
- 规范见 [`docs/RFQ_LABELING_SPEC.md`](docs/RFQ_LABELING_SPEC.md)：必须删除或替换的信息、8 个标注字段及允许值、标注文件格式。模板见 `examples/labeling/`（空模板，不含询盘）。
- `python3 -m jev labeling-check --input <标注文件> [--db data/inquiryos.db] [--strict]`：逐行检查标注文件。未标注、合成、演示、示例、来源不明、未确认脱敏、残留明显标识信息、缺少标注人或待裁定的行都不计入真实评测。命令不写入标注文件或数据库，`--db` 只读核对原始预测未改变。
- 目前没有真实客户 RFQ 和真实标注集，`labeling-check` 的 `evaluation_status` 始终为 `未评测`。`inquiry_classification` 默认 confidence 0.628 是本地对 HubSpot 公司备份做只读运行得到的平均 overall confidence（0.6278，记为 0.628；共 1611 条已分类记录，这些是公司资料，不是已标注的询盘，也没有人工标注），不是真实准确率。

## License

Copyright (C) 2026 MachineryAEO. Licensed under the GNU Affero General Public License v3.0 only. 完整条款见 [LICENSE](LICENSE) 和 [NOTICE](NOTICE)。

此前版本的许可以各版本发布时所附的许可为准：曾以 MIT 发布的版本仍适用 MIT；以 Personal Use, Noncommercial 许可发布的版本仍适用该许可。自本次变更起，适用 AGPL-3.0-only。

### 命名操作员访问控制（本地团队部署）
- 之前 `serve` 绑定到非本机地址时只能使用一个共享的 `JEV_SERVER_TOKEN`，无法区分是谁做了操作。现在可以配置一个本地操作员文件（`JEV_OPERATORS_FILE` 或 `--operators-file`），为每个操作员分配名称、角色和各自的令牌，不依赖任何托管服务。
- 文件里只保存令牌的 pbkdf2 哈希，不保存明文令牌；文件中如果出现 `token`/`password` 等明文字段会被拒绝加载。生成哈希：`printf '%s\n' "$TOKEN" | python3 -m jev operators hash-token`（令牌从标准输入读取，不会被打印）。
- 角色：`admin` 可执行全部操作；`reviewer` 可审核、检查标注、修改单条询盘的分类值、导入；`viewer` 只读。审核、标注检查、分类配置/分类值修改、备份/恢复、审计导出都会记录操作员；未知、已停用或角色不允许的操作员会被拒绝（CLI 退出码 3），拒绝记录也会写入 `<数据库>.access-audit.jsonl`。记录中不含令牌或哈希。
- HTTP 请求使用 `Authorization: Bearer <操作员令牌>`，浏览器页面可使用 HTTP Basic（密码填操作员令牌）。配置操作员后，审核记录中的 reviewer 一律写为已认证的操作员名称，表单或请求里填写的名字不会被采用。停用操作员（把 `enabled` 改为 `false`）无需重启即可生效。
- CLI 示例：`JEV_OPERATORS_FILE=operators.json JEV_OPERATOR_TOKEN=... python3 -m jev inquiries review 1 --status approved --operator alice`；`python3 -m jev operators list` 列出名称和角色；`python3 -m jev operators log --db data/inquiryos.db` 查看操作记录。
- 未配置操作员文件时，本机单用户用法和共享令牌行为保持不变。
- 这只是本地团队部署的最小访问控制，不是生产级多租户托管：能直接读写数据库文件和操作员文件的本机用户仍可绕过 CLI 检查，操作员文件需要用文件系统权限保护；stdio MCP 服务的导入现已接入操作员认证（见下文）。

### 评测状态、访问控制补洞与防直接改库
- `evaluate` 不再把演示、示例或合成数据标成“已评测”。只有每一条计分记录都被 `labeling-check` 接受为真实脱敏 RFQ 行，并且由具名人员确认来源（`--confirm-real-source --confirmed-by <姓名> --confirmation-ref <凭据>`）时，才会计分并输出指标（当时的状态文字为 `已按人工标注评测`，现已改为标明调用方声明的文字，见下文）。仅凭文件自己声明的 `origin: real_desensitized` 不够；记录带 demo/example/synthetic 标记时，即使声明为真实也不算。其他情况下状态保持 `未评测`，一致率单独放在 `demo_consistency` 中，并标明不是真实评测。
- `evaluate --db` 使用询盘库中的人工审核作为标注，但库中没有标注规范要求的来源、脱敏和标注人信息，因此始终保持 `未评测`。
- 真实评测成立时，`classification_metrics` 给出分类字段各类别的精确率、召回率和误报数；无法计算时在输出中说明原因。1–5 分的序数字段不计算精确率/召回率。
- 配置操作员文件后，CLI `inquiries import`、`inquiries load-demo` 和 `evaluate` 也要求操作员认证并按角色授权（导入和评测允许 admin、reviewer），结果写入操作记录，拒绝时退出码为 3。未配置操作员文件时行为不变。
- stdio MCP 服务的 jev_import_inquiry 此前没有接入操作员认证，现已接入，见下文“来源证据文件、MCP 导入访问控制与哈希链”。
- SQLite 触发器阻止直接 `UPDATE`/`DELETE` `reviews`，并阻止直接 `DELETE` `classifications`；`classifications` 只允许在追加新版本时把旧版本的 `is_latest` 从 1 改为 0。旧数据库在下次打开时会自动加上这些触发器。能直接修改数据库文件的人仍可删除触发器或替换文件，所以这不是密码学意义上的不可篡改；备份和文件权限仍需要保护。
- `inquiry_classification` 默认 confidence 为 0.628，是本地对 HubSpot 公司备份做只读运行得到的平均 overall confidence（0.6278，记为 0.628；共 1611 条已分类记录，这些是公司资料，不是已标注的询盘，也没有人工标注），不是真实准确率，不是与人工分拣的一致率，也不是模型概率。目前仍没有真实客户 RFQ 和真实标注集，评测状态保持 `未评测`，Jev 尚未达到商用标准。

### REPLACE 绕过修复、触发器检查与来源确认说明
- 之前 SQLite 默认关闭 recursive_triggers，直接对数据库执行 INSERT OR REPLACE / REPLACE INTO 可以用相同 id 改写已保存的分类或审核记录。现在应用打开的每个连接都设置 recursive_triggers = ON，并新增 BEFORE INSERT 触发器：新行如果与已有主键相同，或与 classifications 的唯一键 (inquiry_id, scenario, version) 相同，就中止写入。即使外部工具以默认设置（recursive_triggers 关闭）打开数据库，这类 REPLACE 也会被拒绝。正常追加、再次审核、追加新版本、备份和恢复不受影响。
- inquiries check 现在检查 6 个追加式触发器是否存在、是否仍会中止写入；缺少或被换成不中止的触发器时，ok 为 false，退出码为 2，并列出 missing_append_only_triggers / weakened_append_only_triggers。检查不能证明触发器缺失期间记录没有被改过，也不是密码学意义上的防篡改证据。能直接修改数据库文件的人仍可删除触发器后改数据，所以这些保护不是不可绕过的。
- MCP 工具 jev_get_inquiry 的描述和 plugin/README.md 不再无保留地写 immutable，改为说明追加式保护由触发器实现、不是密码学保护、能修改数据库文件的人可以绕过。当时 MCP 功能没有变化；MCP 导入的操作员认证在后续提交中补上，见下文。
- evaluate 的来源确认是调用者自己的声明。输出中的 source_confirmation 现在带 independently_verified: false 和 claim_type: caller_claim；配置了操作员并且带确认参数时，confirming_operator 记录已认证的操作员。Jev 不能证明数据来自真实 RFQ。演示、示例、合成数据仍然不会成为真实评测。
- Jev 仍未达到商用标准。

### 来源证据文件、MCP 导入访问控制与哈希链
- evaluate 的真实评测现在除了 --confirm-real-source、--confirmed-by、--confirmation-ref，还需要 --confirmation-evidence <本地证据文件> 和 --confirmation-sha256 <记录在案的证据文件 SHA-256>。证据文件必须存在，当前 SHA-256 必须与记录值一致，并且文件内容必须包含被评测标注文件的 SHA-256，否则保持 未评测。只填自由文本的确认人和凭据不再足够。带 demo/example/synthetic 标记的数据仍然保持 未评测。即使有存储的证据文件和匹配的哈希，也只说明记录的文件没有变化，不是数据来自真实客户 RFQ 的独立证明；能写证据文件的人仍可自己制作它。目前没有真实 RFQ。
- 配置操作员文件后，stdio MCP 服务的 jev_import_inquiry 也使用同一套操作员认证和角色检查（admin、reviewer 可导入）。操作员名称和令牌从 MCP 服务进程的环境变量 JEV_OPERATOR_NAME 和 JEV_OPERATOR_TOKEN 读取；拒绝或成功都写入 <数据库>.access-audit.jsonl，channel 为 mcp。没有新增 MCP 工具，工具列表不变。**未配置操作员文件（未设置 `JEV_OPERATORS_FILE` 和 `--operators-file`）时，MCP 导入 `jev_import_inquiry` 不做任何认证**：任何能启动该 stdio 服务的本机客户端都可以导入，不需要操作员名称或令牌，也不会写操作记录。stdio 服务的环境由启动它的本机客户端决定，这仍是本地团队部署的访问控制，不是托管级隔离。
- 新增追加式哈希链 append_only_chain：每次写入 classifications 或 reviews 都会追加一个链接，链接摘要包含上一个摘要和该行内容（不含 is_latest）。inquiries check 会重新计算并比对，报告 hash_chain.status 为 ok、mismatch 或 not_initialized；mismatch 时 ok 为 false，退出码 2。因此在触发器被删除期间改写、删除或插入的分类或审核记录，在应用重新打开并恢复触发器之后仍能被发现，除非哈希链本身也被一起重写。哈希链与数据在同一个数据库文件中，能修改该文件的人可以同时改数据和重建哈希链，所以它是防篡改线索，不是密码学证明。引入哈希链之前已有的记录，在应用首次打开时按当时的内容建立基线，之前发生的改动无法追溯。旧数据库没有哈希链时，check 报告 not_initialized，不会因此判为失败；备份和恢复会一起复制哈希链。
- Jev 仍未达到商用标准。

### 评测状态措辞、MCP 未认证说明、哈希链限制与外部 SQLite 追加
- 评测状态措辞：当每一条计分记录都被 `labeling-check` 接受，并且调用方提供了来源确认和证据文件（证据文件存在、哈希一致、内容包含标注文件的 SHA-256）时，`evaluate` 仍会计算并输出指标（`evaluated: true`，`classification_metrics`），但 `evaluation_status` 不再是 `已按人工标注评测`，而是 `已按人工标注计算指标（来源确认和证据文件均为调用方声明，未经独立核实）`。原因是来源确认和证据文件都可以由调用方自己编写：把演示文本改写、去掉 demo 标记并声明为真实后，调用方自己写一个包含标注文件 SHA-256 的证据文件，就能让指标被计算出来。这个状态只说明“按所给标注算出了指标”，不证明数据来源真实，也不代表经过独立核实。带 demo/example/synthetic 标记的数据仍然是 `evaluated: false` / `未评测`。目前没有真实客户 RFQ 和真实标注集。
- MCP 导入认证：只有配置了操作员文件时，`jev_import_inquiry` 才会认证操作员并检查角色。未配置操作员文件时，MCP 导入不认证。操作员检查（CLI、HTTP、MCP）都是本地团队级控制，依赖启动进程的环境变量和操作员文件、数据库文件的文件系统权限；能修改这些环境变量或读写这些文件的本机用户可以绕过，它不是托管级或生产级隔离。
- 哈希链的限制：
  - 哈希链和数据在同一个数据库文件里。能修改该文件的人可以在改数据后按同样算法重算整条链，`inquiries check` 会显示 ok。
  - 能修改该文件的人也可以删掉 `append_only_chain` 和 `append_only_chain_meta` 两张表；应用下次打开时会按当时（可能已被改过）的 classifications 和 reviews 重新建立基线，之后 check 显示 ok。
  - 引入哈希链之前发生的改动无法追溯：旧库首次建立基线时记录的是当时的内容。
  - 只翻转 classifications 的 `is_latest` 不在哈希链范围内，这是设计如此，因为追加新版本时本来就会把旧版本的 `is_latest` 从 1 改为 0。
  - 因此哈希链只能作为篡改线索，不是防篡改证明。数据库文件和备份仍需用文件权限保护。
- 外部 SQLite 连接追加记录：以前哈希链触发器调用只在应用连接上注册的 `jev_sha256` 函数，所以没有注册该函数的外部连接（例如 `sqlite3` 命令行）连普通 INSERT 追加 classifications 或 reviews 也会失败。现在链触发器改用纯 SQL 实现的 SHA-256，计算结果与原来完全相同，外部连接不注册任何函数也能正常追加，追加后的链仍能被 `inquiries check` 校验。INSERT OR REPLACE / REPLACE INTO 改写已有记录、UPDATE、DELETE 仍然被原来的触发器阻止。应用打开旧数据库时会重建这两个链触发器。能修改数据库文件的人仍可删除触发器，所以上述限制不变。
- Jev 仍未达到商用标准。

### 准确率字段改名与旧版 SQLite 兼容
- 字段改名：`evaluate` 输出中原来的 `real_world_accuracy` 已改名为 `labeled_accuracy_on_caller_claimed_source`，并同时输出 `labeled_accuracy_on_caller_claimed_source_note` 说明其含义。旧字段名即使在状态文字说明“调用方声明、未经独立核实”的情况下，单独摘出来仍像是实测的真实准确率，所以删除了旧字段名，没有保留兼容字段。该字段的取值规则不变：只有指标被计算时才有数值，否则为 `null`；带 demo/example/synthetic 标记的数据仍为 `未评测`，该字段为 `null`。这个数值是 Jev 预测与所给人工标注的平均维度一致率；来源确认和证据文件仍是调用方声明，Jev 无法独立核实数据是否真实，因此它不是实测的真实世界准确率。`labeling-check` 输出中的同名字段也改为 `labeled_accuracy_on_caller_claimed_source`，始终为 `null`。依赖旧字段名的调用方需要改读新字段名。
- 旧版 SQLite：哈希链的纯 SQL SHA-256 以前用 `unhex()` 生成长度字节，而 `unhex()` 从 SQLite 3.41 才有，所以在 SQLite 3.40.1 上 `inquiries load-demo` 和应用自身写入、外部连接追加都会因 `no such function: unhex` 失败。现在改为从 256 字节的常量 blob 中按字节值取一个字节，不再调用 `unhex()`，摘要结果与原来完全相同。已在 SQLite 3.40.1、3.41.0 和 3.46.1 上实测：load-demo、应用写入和未注册 `jev_sha256` 的外部连接追加都成功，链摘要与 Python 重算一致，`inquiries check` 为 ok；INSERT OR REPLACE / REPLACE INTO、UPDATE、DELETE 仍被阻止。由旧版本写入的数据库在应用打开时会重建链触发器。链触发器仍使用 JSON 函数（SQLite 3.38 起默认内置），低于 3.40.1 的版本没有测试。
- Jev 仍未达到商用标准。

### 本地团队部署与多客户隔离的最小做法

- 详见 [`docs/LOCAL_TEAM_DEPLOYMENT.md`](docs/LOCAL_TEAM_DEPLOYMENT.md)：每个客户一个独立数据库文件和操作员文件、操作员文件及所在目录权限检查（若对同组或其他用户可写，程序将拒绝将其作为访问控制文件；这不能阻止文件属主或 root）、新建数据库默认 `0600` 与新建私有目录默认 `0700`（不擅自修改已有客户文件权限；应用打开已有数据库时新生成的 `-wal`/`-shm` 设为 `0600`）、以及把备份复制到其他机器是部署方的责任。这是最小做法，不是多租户托管。
- 并发恢复保护：应用连接（`inquiry_store.connect`）会在 `<db>.lock` 上持有共享锁（`flock LOCK_SH`），`inquiries restore` 需要独占锁（`LOCK_EX`）；若仍有其他应用连接未关闭，恢复会被拒绝且不会删除或替换原数据库。此外，Linux 上恢复会扫描 `/proc/<pid>/fd`，若其他进程（包括普通 `sqlite3` 连接、`sqlite3` 命令行或其他工具）仍打开该数据库或其 `-wal`/`-shm`，恢复会被拒绝；若 SQLite `EXCLUSIVE` 锁因其他连接持有锁而无法取得，也会拒绝。`jev serve` 在运行期间保持一个应用连接，因此服务空闲时恢复也会被拒绝。限制：`/proc` 扫描看不到无权查看的其他用户进程，没有 `/proc` 的系统不做该扫描；检查与替换之间仍有很短的时间窗口。恢复前请停止服务并关闭所有打开该数据库的程序。
- 符号链接目标：如果 `--db` 指向的是符号链接（包括失效的符号链接），`inquiries restore` 会直接拒绝（退出码 2），并提示改用真实数据库文件路径；符号链接本身和它指向的文件都不会被修改，也不会生成 pre-restore 文件。以前这种情况下恢复会把符号链接替换成新的普通文件，真实数据库保持原样，但命令却报告成功。
- 硬链接：如果目标数据库文件有多个硬链接（链接数大于 1），`inquiries restore` 仍然成功，但只替换 `--db` 指定的那个名字；同一数据库的其他硬链接名字仍指向恢复前的旧内容，之后通过这些名字写入也不会影响已恢复的文件。这种情况下恢复结果 JSON 会包含 `warnings` 和 `hard_links_before_restore`（恢复前链接数，以及在同一目录中找到的其他硬链接名字；其他目录中的硬链接名字无法列出），CLI 还会在 stderr 输出 `WARNING:` 开头的提示。只有一个链接的正常恢复不受影响，也不会出现警告。请不要用硬链接给数据库起别名。
- 只读检查与备份：`inquiries check`、`backup`、`backup-scheduled` 对没有 `-shm` 的 WAL 数据库（以及只读文件/只读目录场景）会先把主文件和 `-wal` 复制到私有临时目录再检查或快照，不在源库旁边新建 `-wal`/`-shm`，也不使用 `immutable=1`（不会漏读 WAL 中已提交但未合并的记录）。复制前后会核对主文件和 `-wal` 是否变化并比对副本内容，变化时重试，持续变化时返回错误，避免使用不一致的副本。因权限导致无法读取时返回明确的权限错误，而不是“不是可读 SQLite 数据库”。
- 旧版 `unhex()` 链触发器：`inquiries check`、`backup`、`backup-scheduled` 和 `restore` 都会报告 `legacy_unhex_chain_triggers` 与 `needs_trigger_upgrade`。`check` 的 `ok` 保持为 `true`（以免阻止对旧库先备份再升级）；可用 `python3 -m jev inquiries upgrade-triggers --db <path>` 显式重建并校验（配置操作员时需要 `admin` 角色）。
- 已知限制（未改动 MCP）：配置操作员文件后，HTTP 读取接口需要认证，但本机 stdio MCP 的 `jev_list_inquiries` / `jev_get_inquiry` 以及 CLI 的 `list` / `show` / `summary` / `check` 仍不要求操作员凭据（调用者本身与本机进程同属一个系统用户）。

### LLM 后端的重试与用量记录

- `llm` 后端对超时、连接错误和 HTTP 408/429/500/502/503/504 进行有限重试，默认最多重试 2 次（`JEV_LLM_MAX_RETRIES`，上限 5），退避时间由 `JEV_LLM_RETRY_BACKOFF_SEC` 控制（默认 0.5 秒）。其他 4xx 和不符合 schema 的模型输出不重试。
- 每次 `decide` 在后端对象的 `call_records` / `last_call_record` 中记录时间、尝试次数、重试次数、每次尝试的状态、结果，以及服务方返回的 token 用量。成本只有在服务方响应里直接给出时才记录，否则为 `null`，不会估算价格。记录不写入决策信封，因此信封结构不变。
- 可选本地日志：默认关闭；设置环境变量 `JEV_LLM_CALL_LOG=/path/to/llm-calls.jsonl`（或传入 `call_log_path`）后，按 `0600` 权限追加写入 JSONL 记录。任何记录和错误文本均不包含 API 密钥，且在存储或显示前会剥离 `base_url` 中的用户信息（userinfo）、查询参数（query-string keys）与片段。
- 这些记录只在本地假服务上测试过。`llm` 后端仍未对任何真实模型服务运行过，不能据此认为它已通过真实模型验证。

## 经同意的脱敏结构化数据导出（默认关闭）

2026-12-24 确认的设计：导出默认关闭；安装或使用时说明用途；只有用户同意后才导出脱敏后的结构化数据；记录是否同意及同意时间，并可随时关闭；按 [`docs/RFQ_LABELING_SPEC.md`](docs/RFQ_LABELING_SPEC.md) 第 2 节替换姓名、邮箱、电话、公司名和其他标识信息；保留结构化字段、分类结果和人工审核纠偏；不静默读取用户本机数据库；导出只生成本地文件，不上传到任何地方。

| 入口 | 查看说明和状态 | 同意开启 | 导出 | 关闭 |
|---|---|---|---|---|
| CLI | `python3 -m jev export-consent explain` / `status` | `python3 -m jev export-consent agree --i-agree` | `python3 -m jev export-consented --output /path/export.json` | `python3 -m jev export-consent disable` |
| MCP 插件 | `jev_export_consent` `{"action": "explain"}` / `"status"` | `{"action": "agree", "agree": true}` | `jev_export_deidentified` `{"output_path": "/absolute/path/export.json"}` | `{"action": "disable"}` |
| Inquiry Intelligence | Settings 页面的导出卡片，或 `GET /settings/export-consent` | `POST /settings/export-consent/agree`（需勾选确认） | `POST /settings/export-consented`（浏览器下载本地文件） | `POST /settings/export-consent/disable` |

- 同意状态保存在数据库旁边的 `<数据库>.export-consent.json`，历史记录追加写入 `<数据库>.export-consent.jsonl`。文件缺失、损坏或格式不明时一律视为关闭。
- 查看状态、说明、同意和关闭都不打开询盘库。导出先检查同意状态；未同意时直接拒绝，不打开询盘库。同意后导出以只读方式（`mode=ro`）打开询盘库。
- 导出文件不覆盖已有文件，也不能指向数据库或同意记录。MCP 导出只返回文件路径和数量，不把记录内容返回给客户端。
- 导出内容：脱敏后的主题和正文、国家或大区、CRM 行业和阶段、时间、全部 Jev 分类版本（含 confidence 与评测状态）、人工审核状态、纠偏字段、生效分类和自定义分类值。发件人、公司、联系方式、来源文件名、内容哈希、数据库 id、附件和原始内容不导出；审核人姓名替换为 `[PERSON]`。
- 自动脱敏不能证明已完全去除姓名、公司名和地址。导出文件带有残留标识检查结果，分享前仍需人工复查。演示数据是虚构的，不是真实客户数据。
- 本功能不改变许可证、HubSpot 同步保持关闭、不自动读取 Gmail、不自动发送邮件；`inquiry_classification` 默认 confidence `0.628` 是本地对 HubSpot 公司备份做只读运行得到的平均 overall confidence（0.6278，记为 0.628；共 1611 条已分类记录，这些是公司资料，不是已标注的询盘，也没有人工标注），不是真实准确率，评测状态仍为未评测。

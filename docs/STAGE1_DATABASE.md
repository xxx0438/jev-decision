# Inquiry Intelligence Stage 1：数据库与类目种子

完成时间：2026-12-24（UTC+8）。

## 与现有 InquiryOS 库的关系

Stage 0 之后，`/workspace/jev-decision/` 里已经有一套 InquiryOS 实现（`jev/inquiry_store.py` 等），
数据在 `data/inquiryos.db`。它已有 `inquiries`、`classifications`、`reviews`、`taxonomy_config`、
`taxonomy_assignments`、`append_only_chain`、`append_only_chain_meta`，并且 `classifications` 与 `reviews`
有追加保护触发器和哈希链。

方案中的 `inquiries`、`classifications` 与 InquiryOS 的同名表**字段不同**：

| 表 | InquiryOS 现有字段（节选） | 方案 Stage 1 字段（节选） |
|---|---|---|
| `inquiries` | `source_name`、`sender`、`body`、`payload_json`，没有 `message_id` | `message_id`、`raw_content`、`body_text`、`contact_id`、`company_id`、`review_status`、`sync_status` |
| `classifications` | `scenario`、`backend`、`decision_json`、`envelope_json`，唯一键 `(inquiry_id, scenario, version)` | `engine_name`、`model_version`、`inquiry_intent`、`ai_lead_score` 等，唯一键 `(inquiry_id, version)` |
| 人工复核 | `reviews` | `review_history` |
| 类目 | `taxonomy_config`（单行 JSON） | `taxonomy_categories`（每行一个类目） |

因此不能把方案表直接建进 `data/inquiryos.db`，也不能把 InquiryOS 表改成方案结构而不破坏现有行为和数据。

**选择：分开存放，互不改动。** Stage 1 的 8 张表建在 Stage 0 已配置的 `DATABASE_URL`
（默认 `sqlite:///./data/inquiry_intelligence.db`）指向的文件里。`data/inquiryos.db` 的代码、表、数据和测试都不改。
两套库之间的数据映射或合并留给后续阶段决定，本阶段不做。

保护措施：

- `app/db/session.py` 拒绝把 `data/inquiryos.db` 作为 Inquiry Intelligence 数据库（包括符号链接和硬链接指向它的路径）。
- 建表前先用只读连接检查已有同名表；如果同名表缺少方案字段，直接报错停止，不切换 WAL，也不新建任何表。
- 建表只用 `CREATE TABLE IF NOT EXISTS`，不删除、不重建已有表。

## 文件

- `app/db/base.py`：声明式基类、约束命名、UTC ISO-8601 时间类型。
- `app/db/models.py`：8 张表模型与追加保护触发器。
- `app/db/session.py`：引擎、SQLite PRAGMA（`foreign_keys=ON`、`recursive_triggers=ON`、`journal_mode=WAL`）、`init_database()`。
- `app/db/seed.py`：种子类目与默认配置，命令 `python -m app.db.seed`。
- `tests/test_database.py`：Stage 1 测试。

## 表

核心表：`companies`、`contacts`、`inquiries`、`classifications`、`review_history`、`hubspot_sync_logs`。
配置表：`taxonomy_categories`、`app_settings`。

- 去重：`inquiries.message_id` 唯一（允许多个 NULL），`inquiries.content_hash` 唯一；另有 `contacts.email`、
  `companies.domain`、`hubspot_sync_logs.idempotency_key` 唯一。
- 外键：删除询盘时级联删除其 `classifications`、`review_history`、`hubspot_sync_logs`；删除公司时联系人和询盘的
  `company_id` 置空；删除联系人时询盘的 `contact_id` 置空；删除分类时复核记录的 `classification_id` 置空。
- `classifications` 追加：同一询盘 `(inquiry_id, version)` 唯一；触发器只允许把旧版本 `is_latest` 从 1 改为 0，
  其他列不能改；`INSERT OR REPLACE` 覆盖已有行会被拒绝。删除询盘时的级联删除仍然允许。
- `review_history` 独立：人工复核写入此表，不改 `classifications`；复核记录本身不能被 UPDATE 或 REPLACE 改写。

## 种子类目（之后可编辑）

行业 16 个：automotive、heavy_equipment、industrial_machinery、aerospace、medical_devices、electronics、
robotics_automation、energy、hydraulics_pneumatics、pumps_valves、rail_transport、construction、agriculture、
consumer_products、other、unknown。

产品大类 14 个：precision_cnc_machining、sheet_metal_fabrication、metal_stamping、injection_molding、mold_tooling、
die_casting、casting_forging、metal_fabrication_welding、surface_treatment、industrial_machinery、
industrial_automation、spare_parts、other、unknown。

种子是幂等的：只补缺失的 `(category_type, code)`，已改名、已停用或新增的类目不会被覆盖。

`app_settings` 写入默认打分权重 `scoring_weights_json`（意图 35、采购阶段 25、紧急度 15、ICP 与企业邮箱 15、
信息完整度 10）和 `default_reviewer_name=founder`。只保存配置，打分逻辑属于 Stage 3，本阶段未实现。

## 用法

```bash
cd /workspace/jev-decision
.venv/bin/python -m app.db.seed          # 建表并写入种子（幂等）
.venv/bin/python -m app.db.seed --list   # 查看当前类目
.venv/bin/python -m pytest -q tests/test_database.py
```

本阶段没有接入 FastAPI 启动流程，也没有实现导入、决策、复核、HubSpot 同步或前端。分类准确率未评测。

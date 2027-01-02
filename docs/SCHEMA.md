# Jev 返回字段契约与枚举值规范（Schema v1.0.0）

下游程序可以按 [`schemas/jev-decision-output-1.0.0.schema.json`](../schemas/jev-decision-output-1.0.0.schema.json) 校验决策输出。
`schema_version` 仍为 `"1.0.0"`。`inquiry_triage` 和 `inquiry_classification` 的 `missing_fields` 与 `quote_readiness`
在 schema 中是可选字段，这样旧版本存下的决策仍然有效。当前引擎给出的这两类决策都会带上这两个字段。
契约测试见 `tests/test_output_schema.py`。

所有 Jev 决策输出均经过 `jev/validation.py` 严格校验：
- 不允许缺失字段，不允许出现未声明的多余字段；
- 所有分类字段均为固定枚举值（小写下划线字符串）；
- 评分与置信度均有明确数值范围。

---

## 一、统一决策信封（Common Envelope）

| 字段 | 类型 | 说明 / 允许值 |
|---|---|---|
| `schema_version` | `string` | 固定为 `"1.0.0"` |
| `scenario` | `enum` | `inquiry_classification` | `inquiry_triage` | `lead_qualification` | `routing` | `agent_decision` | `content_moderation` | `search_rag` | `user_behavior` | `workflow_branch` |
| `decision_id` | `string` | 确定性决策 ID（格式 `jev-<12位hex>`） |
| `decision` | `object` | 场景专属固定字段对象（见下文各场景契约） |
| `confidence` | `float` | 范围 `[0.0, 1.0]`。这是规则给出的固定分值，**不是真实准确率，也不是模型概率**。`inquiry_classification` 的默认值 `0.628` 是本地对 HubSpot 公司备份做只读运行得到的平均 overall confidence（0.6278，记为 0.628；共 1611 条已分类记录，这些是公司资料，不是已标注的询盘，也没有人工标注），不是真实准确率，也不是与人工分拣的一致率；此前的默认值 0.84 来自 10,000 次合成模拟（seed 20261224，结果 0.8420），现已不是默认值；`inquiry_triage` 等其他场景按分支写死常数（约 0.65–0.92）。所有输出仍为 `evaluated: false` / `未评测`。 |
| `reason_codes` | `list[enum]` | 非空原因码枚举列表（见文末完整清单） |
| `engine` | `object` | `{ "backend": "heuristic"|"mock_example"|"llm", "mode": "offline_deterministic"|"demo_example"|"llm_api", "model": string|null, "fallback_from": string|null }` |
| `evaluated` | `bool` | 固定为 `false`（除非经过真实评测集评测） |
| `evaluation_status` | `string` | 默认 `"未评测"` |

---

## 二、各场景字段契约

### `inquiry_classification`（工业询盘分类）
- 对一条询盘输出 `inquiry_type`、`customer_type`、`industry`、`product_category`、`buying_stage`、`purchase_intent_score`（1–5）、`urgency_score`（1–5）、`is_spam` 等固定字段；字段与允许值见 `jev/inquiry_classification.py` 和 [`RFQ_LABELING_SPEC.md`](RFQ_LABELING_SPEC.md) 第 3 节。
- `inquiry_triage` 和 `inquiry_classification` 另外返回 `missing_fields` 和 `quote_readiness`。原有字段不变。规则、状态和原因代码见 [`QUOTE_READINESS.md`](QUOTE_READINESS.md)。
- 默认 `confidence` 为 `0.628`，是本地对 HubSpot 公司备份做只读运行得到的平均 overall confidence（0.6278，记为 0.628；共 1611 条已分类记录，这些是公司资料，不是已标注的询盘，也没有人工标注），不是真实准确率，不是与人工分拣的一致率，也不是模型概率。评测状态保持 `未评测`，直到有经确认来源的真实脱敏 RFQ 标注。

### 0. `inquiry_triage`（v1 头条功能：询盘/RFQ 邮件与 CRM 分拣）
- **输入**：`email`（可选：`subject`, `body`, `sender`, `received_at`, `attachments`）和/或 `crm`（可选：`company`, `industry`, `country`, `stage`, `notes`, `last_contact`, `website`, `source`, `contact_name`, `match_status`），至少提供其一。
- **`decision` 返回字段**：

| 字段 | 类型 | 允许值 |
|---|---|---|
| `is_icp` | `enum` | `yes` | `no` | `unknown` |
| `intent_level` | `enum` | `high` | `medium` | `low` | `none` |
| `urgency` | `enum` | `high` | `medium` | `low` |
| `worth_follow_up` | `bool` | `true` | `false` |
| `next_branch` | `enum` | `sales_follow_up` | `nurture` | `request_more_info` | `human_review` | `discard_spam` |
| `inquiry_type` | `enum` | `rfq_quote` | `technical_question` | `partnership_or_vendor_pitch` | `support` | `spam` | `other` |
| `priority` | `enum` | `urgent` | `high` | `medium` | `low` |

---

### 1. `lead_qualification`（客户线索筛选）
MachineryAEO ICP 覆盖：重型设备、工业机械、CNC 机加工、精密零件、注塑模具、钣金加工的制造商及出口供应商。

| 字段 | 类型 | 允许值 |
|---|---|---|
| `is_icp` | `enum` | `yes` | `no` | `unknown` |
| `icp_segment` | `enum` | `heavy_equipment` | `industrial_machinery` | `cnc_machining` | `precision_parts` | `injection_molding` | `sheet_metal` | `non_icp` | `unknown` |
| `purchase_intent` | `enum` | `high` | `medium` | `low` | `none` |
| `worth_follow_up` | `bool` | `true` | `false` |
| `recommended_action` | `enum` | `immediate_outreach` | `qualify_more` | `nurture` | `disqualify` |
| `priority` | `enum` | `urgent` | `high` | `medium` | `low` |

---

### 2. `routing`（智能路由）

| 字段 | 类型 | 允许值 |
|---|---|---|
| `target_type` | `enum` | `llm_fast` | `llm_reasoning` | `rule_service` | `human_queue` | `tool_worker` |
| `target_node` | `enum` | `fast_local_rules` | `standard_llm_node` | `reasoning_llm_node` | `specialist_service` | `human_review_desk` |
| `execution_tier` | `enum` | `tier_0_rule` | `tier_1_fast` | `tier_2_standard` | `tier_3_heavy` | `tier_human` |
| `requires_fallback` | `bool` | `true` | `false` |
| `timeout_ms` | `int` | `500` – `120000` |

---

### 3. `agent_decision`（Agent 决策）

| 字段 | 类型 | 允许值 |
|---|---|---|
| `next_action` | `enum` | `call_tool` | `retry` | `escalate` | `request_human_approval` | `respond_directly` | `abort` |
| `requires_human_approval` | `bool` | `true` | `false` |
| `risk_level` | `enum` | `low` | `medium` | `high` | `critical` |
| `retry_strategy` | `enum` | `none` | `immediate` | `exponential_backoff` |
| `recommended_tool_category` | `enum` | `none` | `read_only` | `write_internal` | `external_action` |

---

### 4. `content_moderation`（内容审核）

| 字段 | 类型 | 允许值 |
|---|---|---|
| `verdict` | `enum` | `allow` | `flag_for_review` | `block` |
| `is_spam` | `bool` | `true` | `false` |
| `is_violation` | `bool` | `true` | `false` |
| `risk_category` | `enum` | `none` | `spam` | `phishing_scam` | `harassment_abuse` | `illegal_or_regulated` | `pii_leak` | `prompt_injection` |
| `severity` | `enum` | `none` | `low` | `medium` | `high` |

---

### 5. `search_rag`（搜索与 RAG）

| 字段 | 类型 | 允许值 |
|---|---|---|
| `relevance` | `enum` | `relevant` | `partially_relevant` | `irrelevant` |
| `claim_support` | `enum` | `supported` | `partially_supported` | `contradicted` | `not_enough_info` |
| `should_cite` | `bool` | `true` | `false` |
| `sufficiency` | `enum` | `sufficient` | `needs_more_retrieval` | `discard` |

---

### 6. `user_behavior`（用户行为分析）

| 字段 | 类型 | 允许值 |
|---|---|---|
| `churn_risk_score` | `int` | `0` – `100` |
| `churn_risk_level` | `enum` | `low` | `medium` | `high` | `critical` |
| `purchase_intent_score` | `int` | `0` – `100` |
| `purchase_intent_level` | `enum` | `none` | `low` | `medium` | `high` |
| `complaint_urgency_score` | `int` | `0` – `100` |
| `complaint_urgency_level` | `enum` | `none` | `low` | `medium` | `high` | `critical` |
| `recommended_intervention` | `enum` | `none` | `sales_assist` | `retention_outreach` | `urgent_support_escalation` |

---

### 7. `workflow_branch`（自动化工作流分支）

| 字段 | 类型 | 允许值 |
|---|---|---|
| `branch` | `enum` | `auto_approve` | `send_quote_prep` | `request_missing_info` | `human_review` | `nurture_sequence` | `escalate_ops` | `close_archive` |
| `can_auto_proceed` | `bool` | `true` | `false` |
| `blocking_state` | `enum` | `none` | `missing_data` | `approval_required` | `risk_hold` | `terminal` |
| `next_sla_hours` | `int` | `1` – `720` |

---

## 三、原因码枚举（`reason_codes`）

可通过 `python3 -m jev schemas` 获取完整且实时同步的 `reason_codes` 枚举清单，涵盖：
- 询盘与线索：`ICP_INDUSTRY_MATCH`、`ICP_EXPORT_SUPPLIER_SIGNAL`、`NON_ICP_INDUSTRY`、`INSUFFICIENT_ICP_DATA`、`RFQ_KEYWORDS_PRESENT`、`TECH_SPECS_OR_DRAWING_ATTACHED`、`TECHNICAL_QUESTION_DETECTED`、`SUPPORT_ISSUE_DETECTED`、`VENDOR_PITCH_OR_PARTNERSHIP`、`SPAM_SIGNAL_DETECTED`、`URGENT_DEADLINE_SIGNAL`、`CRM_STAGE_ACTIVE`、`CRM_MISSING_CONTACT_OR_MATCH_UNCERTAIN`、`HIGH_BUYING_INTENT`、`MEDIUM_BUYING_INTENT`、`LOW_BUYING_INTENT`、`NO_BUYING_INTENT`
- 路由：`SIMPLE_DETERMINISTIC_REQUEST`、`HIGH_COMPLEXITY_REASONING`、`TOOL_EXECUTION_REQUIRED`、`SENSITIVE_OR_COMPLIANCE_ROUTE`、`LOW_LATENCY_BUDGET`、`STANDARD_LLM_TASK`
- Agent：`EXTERNAL_SIDE_EFFECT_APPROVAL`、`TRANSIENT_ERROR_RETRYABLE`、`MAX_RETRIES_EXCEEDED`、`FATAL_OR_POLICY_ERROR`、`MISSING_TOOL_DATA`、`CONTEXT_SUFFICIENT_FOR_DIRECT_ANSWER`
- 审核：`CLEAN_BUSINESS_CONTENT`、`UNSOLICITED_PROMO_OR_SPAM`、`PHISHING_OR_SCAM_PATTERN`、`ABUSE_OR_HARASSMENT_PATTERN`、`PII_EXPOSURE_DETECTED`、`PROMPT_INJECTION_DETECTED`、`ILLEGAL_OR_REGULATED_CONTENT`
- 搜索与 RAG：`HIGH_LEXICAL_OVERLAP`、`LOW_LEXICAL_OVERLAP`、`CLAIM_DIRECTLY_SUPPORTED`、`CLAIM_PARTIALLY_SUPPORTED`、`CLAIM_CONTRADICTED`、`EVIDENCE_INSUFFICIENT`
- 用户行为：`CHURN_CANCELLATION_SIGNAL`、`INACTIVE_ACCOUNT_SIGNAL`、`PRICING_OR_QUOTE_ACTIVITY`、`COMPLAINT_ESCALATION_SIGNAL`、`HEALTHY_ENGAGEMENT_SIGNAL`
- 工作流：`ALL_PREREQUISITES_MET`、`MISSING_REQUIRED_FIELDS`、`MANUAL_APPROVAL_REQUIRED`、`RISK_OR_COMPLIANCE_HOLD`、`QUOTE_READY_FOR_PREP`、`OPS_ESCALATION_TRIGGERED`、`TERMINAL_STATE_ARCHIVE`、`NURTURE_ELIGIBLE`
- 演示预设：`DEMO_EXAMPLE_PRESET`

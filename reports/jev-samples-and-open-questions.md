# Jev 决策程序：当前可跑通的输入/输出样例与待 Connie 决定的问题

整理时间：2026-12-24 01:15（UTC+8）。代码位置：`/workspace/jev-decision/`。

所有样例输入均标注为示例（`example: true`，使用 example / .invalid 虚构名称），不是真实客户。所有输出由默认离线规则后端 `heuristic` 本次实际运行生成。评测状态：未评测，没有任何准确率数字。

## 本次复跑结果

- 自动化测试：`python3 -m unittest discover -s tests`，14/14 通过。（历史记录：这是早期版本的测试数，不代表当前测试规模；当前数量以实际运行测试的结果为准。）
- 19 个单条样例全部成功运行（询盘/CRM 分拣 3 个，其余 7 个场景各 2 个）。
- 批量分拣：示例 CSV 4 行、示例 JSONL 3 行，均成功输出每行一条决策。

## 调用方式

```bash
cd /workspace/jev-decision
python3 -m jev triage --input examples/inputs/inquiry_triage_01_rfq_icp.json
python3 -m jev batch --input examples/inputs/inquiry_triage_batch.csv --output /tmp/result.jsonl
python3 -m jev decide <scenario> --input examples/inputs/<file>.json
python3 -m jev schemas --scenario inquiry_triage
```

## 重点功能：询盘邮件与 CRM 记录分拣（inquiry_triage）

### inquiry_triage_01_rfq_icp

输入文件：`examples/inputs/inquiry_triage_01_rfq_icp.json`

```json
{
  "example": true,
  "note": "示例：典型 ICP 精密 CNC 加工出口询盘邮件 + CRM 线索组合",
  "email": {
    "subject": "URGENT RFQ: 5-axis CNC machined aluminum valve bodies (500 pcs)",
    "body": "Hello, we are looking for an ISO 9001 CNC machining supplier for 500 pcs of precision aluminum valve bodies. Please send FOB quotation and lead time by Friday. STEP drawing attached.",
    "sender": "procurement@nordic-hydraulics.example",
    "received_at": "2026-12-23T09:15:00+08:00",
    "attachments": [
      "valve_body_rev3.step",
      "bom_specs.pdf"
    ]
  },
  "crm": {
    "company": "Nordic Hydraulics Example GmbH",
    "industry": "Industrial Machinery / Precision Parts",
    "country": "Germany",
    "stage": "Qualified",
    "notes": "Export OEM buyer looking for long-term CNC supplier",
    "last_contact": "2026-12-20"
  }
}
```

输出：

```json
{
  "schema_version": "1.0.0",
  "scenario": "inquiry_triage",
  "decision_id": "jev-537a82a96b62",
  "decision": {
    "is_icp": "yes",
    "intent_level": "high",
    "urgency": "high",
    "worth_follow_up": true,
    "next_branch": "sales_follow_up",
    "inquiry_type": "rfq_quote",
    "priority": "urgent"
  },
  "confidence": 0.9,
  "reason_codes": [
    "ICP_INDUSTRY_MATCH",
    "ICP_EXPORT_SUPPLIER_SIGNAL",
    "TECH_SPECS_OR_DRAWING_ATTACHED",
    "RFQ_KEYWORDS_PRESENT",
    "URGENT_DEADLINE_SIGNAL",
    "CRM_STAGE_ACTIVE",
    "HIGH_BUYING_INTENT"
  ],
  "engine": {
    "backend": "heuristic",
    "mode": "offline_deterministic",
    "model": null,
    "fallback_from": null
  },
  "evaluated": false,
  "evaluation_status": "未评测"
}
```

### inquiry_triage_02_crm_only

输入文件：`examples/inputs/inquiry_triage_02_crm_only.json`

```json
{
  "example": true,
  "note": "示例：仅 CRM 记录输入（无邮件），信息不完整需人工核对",
  "crm": {
    "company": "Example Top Equipment Co.",
    "industry": "待确认",
    "country": "China",
    "stage": "待人工核对（官网匹配不确定）",
    "notes": "仅有店铺页，无公开邮箱，主营工程机械待核实",
    "match_status": "uncertain match"
  }
}
```

输出：

```json
{
  "schema_version": "1.0.0",
  "scenario": "inquiry_triage",
  "decision_id": "jev-9692d3dd2748",
  "decision": {
    "is_icp": "yes",
    "intent_level": "low",
    "urgency": "low",
    "worth_follow_up": true,
    "next_branch": "nurture",
    "inquiry_type": "other",
    "priority": "low"
  },
  "confidence": 0.76,
  "reason_codes": [
    "ICP_INDUSTRY_MATCH",
    "CRM_MISSING_CONTACT_OR_MATCH_UNCERTAIN",
    "LOW_BUYING_INTENT"
  ],
  "engine": {
    "backend": "heuristic",
    "mode": "offline_deterministic",
    "model": null,
    "fallback_from": null
  },
  "evaluated": false,
  "evaluation_status": "未评测"
}
```

### inquiry_triage_03_vendor_spam

输入文件：`examples/inputs/inquiry_triage_03_vendor_spam.json`

```json
{
  "example": true,
  "note": "示例：非 ICP 营销推销/垃圾邮件",
  "email": {
    "subject": "Guaranteed #1 Google ranking & cheap backlinks for your site",
    "body": "Hi, our SEO agency offers bulk mailing and backlinks to boost your website. Click here to claim a 100% guaranteed profit package! Unsubscribe anytime.",
    "sender": "promo@bulk-seo-example.invalid",
    "received_at": "2026-12-23T11:00:00+08:00",
    "attachments": []
  }
}
```

输出：

```json
{
  "schema_version": "1.0.0",
  "scenario": "inquiry_triage",
  "decision_id": "jev-eae9cef5e72a",
  "decision": {
    "is_icp": "unknown",
    "intent_level": "none",
    "urgency": "low",
    "worth_follow_up": false,
    "next_branch": "discard_spam",
    "inquiry_type": "spam",
    "priority": "low"
  },
  "confidence": 0.92,
  "reason_codes": [
    "INSUFFICIENT_ICP_DATA",
    "SPAM_SIGNAL_DETECTED",
    "NO_BUYING_INTENT"
  ],
  "engine": {
    "backend": "heuristic",
    "mode": "offline_deterministic",
    "model": null,
    "fallback_from": null
  },
  "evaluated": false,
  "evaluation_status": "未评测"
}
```

### 批量分拣（示例 CSV）

输入文件：`examples/inputs/inquiry_triage_batch.csv`

```csv
company,industry,country,stage,subject,body,sender,attachments,notes
"Example Precision CNC Co.","CNC machining","Germany","Qualified","URGENT RFQ: 300 pcs CNC shafts","Need FOB quote and lead time urgently, CAD attached.","buyer@example-cnc.invalid","shaft_rev2.step","High-fit OEM buyer"
"Example Sheet Metal Works","Sheet metal fabrication","USA","New","Question on bending tolerance","Can you hold +/-0.1mm tolerance on 304 stainless sheet metal?","eng@example-metal.invalid","","Technical inquiry"
"Example Bulk SEO","Digital Marketing","Unknown","New","Boost your website with cheap backlinks","Guaranteed #1 Google ranking and bulk mailing! Unsubscribe here.","spam@example-seo.invalid","","Unsolicited pitch"
"Example Loader Factory","Heavy equipment / mini excavator","China","待联系（未发送开发信）","","","","","Export supplier of mini excavators and skid steer loaders"
```

输出（每行一条，只展示 decision 部分）：

```json
{"is_icp": "yes", "intent_level": "high", "urgency": "high", "worth_follow_up": true, "next_branch": "sales_follow_up", "inquiry_type": "rfq_quote", "priority": "urgent"}
{"is_icp": "yes", "intent_level": "medium", "urgency": "low", "worth_follow_up": true, "next_branch": "request_more_info", "inquiry_type": "technical_question", "priority": "medium"}
{"is_icp": "unknown", "intent_level": "none", "urgency": "low", "worth_follow_up": false, "next_branch": "discard_spam", "inquiry_type": "spam", "priority": "low"}
{"is_icp": "yes", "intent_level": "medium", "urgency": "low", "worth_follow_up": true, "next_branch": "request_more_info", "inquiry_type": "other", "priority": "medium"}
```

### 批量分拣（示例 JSONL）

输入文件：`examples/inputs/inquiry_triage_batch.jsonl`

```json
{"example":true,"note":"示例：典型 ICP 精密 CNC 加工出口询盘邮件 + CRM 线索组合","email":{"subject":"URGENT RFQ: 5-axis CNC machined aluminum valve bodies (500 pcs)","body":"Hello, we are looking for an ISO 9001 CNC machining supplier for 500 pcs of precision aluminum valve bodies. Please send FOB quotation and lead time by Friday. STEP drawing attached.","sender":"procurement@nordic-hydraulics.example","received_at":"2026-12-23T09:15:00+08:00","attachments":["valve_body_rev3.step","bom_specs.pdf"]},"crm":{"company":"Nordic Hydraulics Example GmbH","industry":"Industrial Machinery / Precision Parts","country":"Germany","stage":"Qualified","notes":"Export OEM buyer looking for long-term CNC supplier","last_contact":"2026-12-20"}}
{"example":true,"note":"示例：仅 CRM 记录输入（无邮件），信息不完整需人工核对","crm":{"company":"Example Top Equipment Co.","industry":"待确认","country":"China","stage":"待人工核对（官网匹配不确定）","notes":"仅有店铺页，无公开邮箱，主营工程机械待核实","match_status":"uncertain match"}}
{"example":true,"note":"示例：非 ICP 营销推销/垃圾邮件","email":{"subject":"Guaranteed #1 Google ranking & cheap backlinks for your site","body":"Hi, our SEO agency offers bulk mailing and backlinks to boost your website. Click here to claim a 100% guaranteed profit package! Unsubscribe anytime.","sender":"promo@bulk-seo-example.invalid","received_at":"2026-12-23T11:00:00+08:00","attachments":[]}}
```

输出（每行一条，只展示 decision 部分）：

```json
{"is_icp": "yes", "intent_level": "high", "urgency": "high", "worth_follow_up": true, "next_branch": "sales_follow_up", "inquiry_type": "rfq_quote", "priority": "urgent"}
{"is_icp": "yes", "intent_level": "low", "urgency": "low", "worth_follow_up": true, "next_branch": "nurture", "inquiry_type": "other", "priority": "low"}
{"is_icp": "unknown", "intent_level": "none", "urgency": "low", "worth_follow_up": false, "next_branch": "discard_spam", "inquiry_type": "spam", "priority": "low"}
```

## 其余 7 个场景

### agent_decision_01_human_approval

输入文件：`examples/inputs/agent_decision_01_human_approval.json`

```json
{
  "example": true,
  "task": "Send quote follow-up email directly to 50 prospects in CRM",
  "external_side_effect": true,
  "last_error_type": "none",
  "retry_count": 0,
  "max_retries": 3
}
```

输出：

```json
{
  "schema_version": "1.0.0",
  "scenario": "agent_decision",
  "decision_id": "jev-3441afd18d62",
  "decision": {
    "next_action": "request_human_approval",
    "requires_human_approval": true,
    "risk_level": "high",
    "retry_strategy": "none",
    "recommended_tool_category": "external_action"
  },
  "confidence": 0.93,
  "reason_codes": [
    "EXTERNAL_SIDE_EFFECT_APPROVAL"
  ],
  "engine": {
    "backend": "heuristic",
    "mode": "offline_deterministic",
    "model": null,
    "fallback_from": null
  },
  "evaluated": false,
  "evaluation_status": "未评测"
}
```

### agent_decision_02_retry_transient

输入文件：`examples/inputs/agent_decision_02_retry_transient.json`

```json
{
  "example": true,
  "task": "Fetch supplier specification page",
  "external_side_effect": false,
  "last_error_type": "429",
  "error_message": "HTTP 429 rate limit exceeded, temporarily unavailable",
  "retry_count": 1,
  "max_retries": 3
}
```

输出：

```json
{
  "schema_version": "1.0.0",
  "scenario": "agent_decision",
  "decision_id": "jev-a9820bc06e2d",
  "decision": {
    "next_action": "retry",
    "requires_human_approval": false,
    "risk_level": "low",
    "retry_strategy": "exponential_backoff",
    "recommended_tool_category": "read_only"
  },
  "confidence": 0.89,
  "reason_codes": [
    "TRANSIENT_ERROR_RETRYABLE"
  ],
  "engine": {
    "backend": "heuristic",
    "mode": "offline_deterministic",
    "model": null,
    "fallback_from": null
  },
  "evaluated": false,
  "evaluation_status": "未评测"
}
```

### content_moderation_01_spam_promo

输入文件：`examples/inputs/content_moderation_01_spam_promo.json`

```json
{
  "example": true,
  "text": "Guaranteed #1 Google ranking! Buy followers and cheap backlinks today. Click here to claim free money.",
  "channel": "inbound_form"
}
```

输出：

```json
{
  "schema_version": "1.0.0",
  "scenario": "content_moderation",
  "decision_id": "jev-948dddc85cc6",
  "decision": {
    "verdict": "block",
    "is_spam": true,
    "is_violation": false,
    "risk_category": "spam",
    "severity": "medium"
  },
  "confidence": 0.87,
  "reason_codes": [
    "UNSOLICITED_PROMO_OR_SPAM"
  ],
  "engine": {
    "backend": "heuristic",
    "mode": "offline_deterministic",
    "model": null,
    "fallback_from": null
  },
  "evaluated": false,
  "evaluation_status": "未评测"
}
```

### content_moderation_02_clean_b2b

输入文件：`examples/inputs/content_moderation_02_clean_b2b.json`

```json
{
  "example": true,
  "text": "Hello, could you share the ISO 9001 certificate and machining tolerance capabilities for stainless steel shafts?",
  "channel": "inbound_form"
}
```

输出：

```json
{
  "schema_version": "1.0.0",
  "scenario": "content_moderation",
  "decision_id": "jev-9f8bd6ccd699",
  "decision": {
    "verdict": "allow",
    "is_spam": false,
    "is_violation": false,
    "risk_category": "none",
    "severity": "none"
  },
  "confidence": 0.88,
  "reason_codes": [
    "CLEAN_BUSINESS_CONTENT"
  ],
  "engine": {
    "backend": "heuristic",
    "mode": "offline_deterministic",
    "model": null,
    "fallback_from": null
  },
  "evaluated": false,
  "evaluation_status": "未评测"
}
```

### lead_qualification_01_icp_high

输入文件：`examples/inputs/lead_qualification_01_icp_high.json`

```json
{
  "example": true,
  "company": "Example Precision Molding Factory",
  "industry": "Injection molding & plastic mold export manufacturer",
  "country": "China",
  "message": "We export injection molds to Europe and need an urgent quote for AEO visibility before Q1 trade show.",
  "annual_export": true
}
```

输出：

```json
{
  "schema_version": "1.0.0",
  "scenario": "lead_qualification",
  "decision_id": "jev-e610a7f0e73d",
  "decision": {
    "is_icp": "yes",
    "icp_segment": "injection_molding",
    "purchase_intent": "high",
    "worth_follow_up": true,
    "recommended_action": "immediate_outreach",
    "priority": "urgent"
  },
  "confidence": 0.89,
  "reason_codes": [
    "ICP_INDUSTRY_MATCH",
    "ICP_EXPORT_SUPPLIER_SIGNAL",
    "RFQ_KEYWORDS_PRESENT",
    "URGENT_DEADLINE_SIGNAL",
    "HIGH_BUYING_INTENT"
  ],
  "engine": {
    "backend": "heuristic",
    "mode": "offline_deterministic",
    "model": null,
    "fallback_from": null
  },
  "evaluated": false,
  "evaluation_status": "未评测"
}
```

### lead_qualification_02_non_icp

输入文件：`examples/inputs/lead_qualification_02_non_icp.json`

```json
{
  "example": true,
  "company": "Sunny Local Bakery Example",
  "industry": "Local restaurant and bakery",
  "country": "Singapore",
  "message": "Just browsing your website, not looking to buy right now."
}
```

输出：

```json
{
  "schema_version": "1.0.0",
  "scenario": "lead_qualification",
  "decision_id": "jev-40ee22d56b4d",
  "decision": {
    "is_icp": "no",
    "icp_segment": "non_icp",
    "purchase_intent": "none",
    "worth_follow_up": false,
    "recommended_action": "disqualify",
    "priority": "low"
  },
  "confidence": 0.86,
  "reason_codes": [
    "NON_ICP_INDUSTRY",
    "NO_BUYING_INTENT"
  ],
  "engine": {
    "backend": "heuristic",
    "mode": "offline_deterministic",
    "model": null,
    "fallback_from": null
  },
  "evaluated": false,
  "evaluation_status": "未评测"
}
```

### routing_01_complex_code

输入文件：`examples/inputs/routing_01_complex_code.json`

```json
{
  "example": true,
  "request_text": "Perform multi-step root cause analysis and architecture redesign for our distributed quote pricing service.",
  "complexity": "high",
  "latency_budget_ms": 40000,
  "requires_tools": false,
  "sensitive": false
}
```

输出：

```json
{
  "schema_version": "1.0.0",
  "scenario": "routing",
  "decision_id": "jev-f1ab76ac7030",
  "decision": {
    "target_type": "llm_reasoning",
    "target_node": "reasoning_llm_node",
    "execution_tier": "tier_3_heavy",
    "requires_fallback": true,
    "timeout_ms": 45000
  },
  "confidence": 0.86,
  "reason_codes": [
    "HIGH_COMPLEXITY_REASONING"
  ],
  "engine": {
    "backend": "heuristic",
    "mode": "offline_deterministic",
    "model": null,
    "fallback_from": null
  },
  "evaluated": false,
  "evaluation_status": "未评测"
}
```

### routing_02_simple_faq

输入文件：`examples/inputs/routing_02_simple_faq.json`

```json
{
  "example": true,
  "request_text": "Run regex and schema check on incoming JSON payload.",
  "complexity": "low",
  "latency_budget_ms": 200,
  "requires_tools": false,
  "sensitive": false
}
```

输出：

```json
{
  "schema_version": "1.0.0",
  "scenario": "routing",
  "decision_id": "jev-8ed16f963353",
  "decision": {
    "target_type": "rule_service",
    "target_node": "fast_local_rules",
    "execution_tier": "tier_0_rule",
    "requires_fallback": false,
    "timeout_ms": 2000
  },
  "confidence": 0.87,
  "reason_codes": [
    "LOW_LATENCY_BUDGET",
    "SIMPLE_DETERMINISTIC_REQUEST"
  ],
  "engine": {
    "backend": "heuristic",
    "mode": "offline_deterministic",
    "model": null,
    "fallback_from": null
  },
  "evaluated": false,
  "evaluation_status": "未评测"
}
```

### search_rag_01_supported

输入文件：`examples/inputs/search_rag_01_supported.json`

```json
{
  "example": true,
  "query": "Does HUAYEE export mini excavators overseas?",
  "claim": "HUAYEE manufactures mini excavators and exports to over 100 countries.",
  "document": "Shandong HUAYEE manufactures mini excavators and skid steer loaders, and states on its site that it exports to over 100 countries and regions."
}
```

输出：

```json
{
  "schema_version": "1.0.0",
  "scenario": "search_rag",
  "decision_id": "jev-57c341b91dd8",
  "decision": {
    "relevance": "relevant",
    "claim_support": "supported",
    "should_cite": true,
    "sufficiency": "sufficient"
  },
  "confidence": 0.86,
  "reason_codes": [
    "HIGH_LEXICAL_OVERLAP",
    "CLAIM_DIRECTLY_SUPPORTED"
  ],
  "engine": {
    "backend": "heuristic",
    "mode": "offline_deterministic",
    "model": null,
    "fallback_from": null
  },
  "evaluated": false,
  "evaluation_status": "未评测"
}
```

### search_rag_02_contradicted

输入文件：`examples/inputs/search_rag_02_contradicted.json`

```json
{
  "example": true,
  "query": "Does the supplier website provide an llms.txt file?",
  "claim": "The supplier website provides an llms.txt file.",
  "document": "Technical audit confirmed the supplier website does not provide an llms.txt file and returns HTTP 404."
}
```

输出：

```json
{
  "schema_version": "1.0.0",
  "scenario": "search_rag",
  "decision_id": "jev-9bff63b74269",
  "decision": {
    "relevance": "relevant",
    "claim_support": "contradicted",
    "should_cite": true,
    "sufficiency": "sufficient"
  },
  "confidence": 0.81,
  "reason_codes": [
    "HIGH_LEXICAL_OVERLAP",
    "CLAIM_CONTRADICTED"
  ],
  "engine": {
    "backend": "heuristic",
    "mode": "offline_deterministic",
    "model": null,
    "fallback_from": null
  },
  "evaluated": false,
  "evaluation_status": "未评测"
}
```

### user_behavior_01_churn_urgent

输入文件：`examples/inputs/user_behavior_01_churn_urgent.json`

```json
{
  "example": true,
  "account": "Example Machinery Client A",
  "days_inactive": 65,
  "open_tickets": 3,
  "pricing_page_views": 0,
  "recent_message": "This shipment delayed issue is unacceptable, we want a refund and plan to cancel our subscription immediately."
}
```

输出：

```json
{
  "schema_version": "1.0.0",
  "scenario": "user_behavior",
  "decision_id": "jev-3b62c30f402f",
  "decision": {
    "churn_risk_score": 95,
    "churn_risk_level": "critical",
    "purchase_intent_score": 10,
    "purchase_intent_level": "none",
    "complaint_urgency_score": 95,
    "complaint_urgency_level": "critical",
    "recommended_intervention": "urgent_support_escalation"
  },
  "confidence": 0.83,
  "reason_codes": [
    "INACTIVE_ACCOUNT_SIGNAL",
    "CHURN_CANCELLATION_SIGNAL",
    "COMPLAINT_ESCALATION_SIGNAL"
  ],
  "engine": {
    "backend": "heuristic",
    "mode": "offline_deterministic",
    "model": null,
    "fallback_from": null
  },
  "evaluated": false,
  "evaluation_status": "未评测"
}
```

### user_behavior_02_active_buyer

输入文件：`examples/inputs/user_behavior_02_active_buyer.json`

```json
{
  "example": true,
  "account": "Example CNC Prospect B",
  "days_inactive": 1,
  "open_tickets": 0,
  "pricing_page_views": 5,
  "recent_message": "We want to book demo and request quotation for the annual plan."
}
```

输出：

```json
{
  "schema_version": "1.0.0",
  "scenario": "user_behavior",
  "decision_id": "jev-e189f89809d3",
  "decision": {
    "churn_risk_score": 10,
    "churn_risk_level": "low",
    "purchase_intent_score": 90,
    "purchase_intent_level": "high",
    "complaint_urgency_score": 5,
    "complaint_urgency_level": "none",
    "recommended_intervention": "sales_assist"
  },
  "confidence": 0.83,
  "reason_codes": [
    "PRICING_OR_QUOTE_ACTIVITY"
  ],
  "engine": {
    "backend": "heuristic",
    "mode": "offline_deterministic",
    "model": null,
    "fallback_from": null
  },
  "evaluated": false,
  "evaluation_status": "未评测"
}
```

### workflow_branch_01_quote_ready

输入文件：`examples/inputs/workflow_branch_01_quote_ready.json`

```json
{
  "example": true,
  "state": "qualified_rfq",
  "quote_ready": true,
  "missing_fields": [],
  "approval_required": false,
  "risk_flag": false,
  "sla_breached": false
}
```

输出：

```json
{
  "schema_version": "1.0.0",
  "scenario": "workflow_branch",
  "decision_id": "jev-95783c90a62a",
  "decision": {
    "branch": "send_quote_prep",
    "can_auto_proceed": true,
    "blocking_state": "none",
    "next_sla_hours": 12
  },
  "confidence": 0.85,
  "reason_codes": [
    "QUOTE_READY_FOR_PREP"
  ],
  "engine": {
    "backend": "heuristic",
    "mode": "offline_deterministic",
    "model": null,
    "fallback_from": null
  },
  "evaluated": false,
  "evaluation_status": "未评测"
}
```

### workflow_branch_02_missing_specs

输入文件：`examples/inputs/workflow_branch_02_missing_specs.json`

```json
{
  "example": true,
  "state": "incomplete",
  "quote_ready": false,
  "missing_fields": [
    "cad_drawing",
    "target_quantity"
  ],
  "approval_required": false,
  "risk_flag": false,
  "sla_breached": false
}
```

输出：

```json
{
  "schema_version": "1.0.0",
  "scenario": "workflow_branch",
  "decision_id": "jev-0a24a8c76f95",
  "decision": {
    "branch": "request_missing_info",
    "can_auto_proceed": true,
    "blocking_state": "missing_data",
    "next_sla_hours": 24
  },
  "confidence": 0.87,
  "reason_codes": [
    "MISSING_REQUIRED_FIELDS"
  ],
  "engine": {
    "backend": "heuristic",
    "mode": "offline_deterministic",
    "model": null,
    "fallback_from": null
  },
  "evaluated": false,
  "evaluation_status": "未评测"
}
```

## 真实模型接入情况

- 默认后端 `heuristic`：离线规则，已跑通。
- `mock_example`：演示后端，输出标注 `demo_example`。
- `llm`：接口已写好，但本机没有 `JEV_LLM_API_KEY` / `XAI_API_KEY` / `OPENAI_API_KEY`，没有调用过真实模型。
- 后续 Inquiry Intelligence 方案中提到的 TypeSafe Jev（Pydantic AI `TypeSafeModel`，需要 `TYPESAFE_API_KEY`）同样尚未接入，也没有密钥。

## 仍在等 Connie 决定的问题（未替她决定）

Jev 第一版：
1. `inquiry_triage` 的后续分支 `next_branch` 目前是 5 类：`sales_follow_up`、`nurture`、`request_more_info`、`human_review`、`discard_spam`。是否要按她现有的销售流程增删分支？
2. 是否需要直接连接邮箱或 HubSpot？目前只读取本地文件，不拉取邮件，也不回写 CRM。

Inquiry Intelligence 方案（Phase 1 规划已交付，按她的要求等她下一步指示后再写代码）：
3. 首次启动时是否预置精密制造常见的行业和产品类目？
4. 线索打分的默认权重是否需要调整？
5. HubSpot 账号是否已有现成的 Private App 访问令牌，还是需要按新版开发者平台创建？
6. 同步到 HubSpot 时只写标准字段，还是也写自定义字段？
7. 代码是否放在 `/workspace/inquiry-intelligence/`，并保持 `/workspace/jev-decision/` 不变？
8. Phase 1 方案本身是否通过，下一步做哪个阶段？

# 真实 RFQ 脱敏与人工标注规范（rfq-labeling-v1）

本规范说明：在把制造业客户的历史询盘（RFQ）用于 Jev / InquiryOS 的真实评测之前，如何脱敏、如何人工标注，以及标注文件的格式。

> **当前状态：没有真实客户 RFQ，也没有真实标注集。Jev 的评测状态保持「未评测」（`evaluated: false`）。**
> 本规范不包含任何真实询盘。仓库中的示例和演示数据都是虚构的，不能当作真实评测数据。
> `inquiry_classification` 的默认 confidence `0.628` 是本地对 HubSpot 公司备份做只读运行得到的平均 overall confidence（0.6278，记为 0.628；共 1611 条已分类记录，这些是公司资料，不是已标注的询盘，也没有人工标注），不是真实准确率，不是与人工分拣的一致率，也不是模型概率。此前的默认值 `0.84` 来自 10,000 次合成模拟（seed 20261224），现已不是默认值。

## 1. 适用范围与前提

- 只使用客户**书面同意**提供、并按保密约定处理的历史询盘。没有授权的数据不收集、不标注。
- 原始 RFQ 文件（含个人信息）不进入本仓库，不进入公开的 issue、示例或测试。
- 脱敏在客户授权的环境中完成，只有脱敏后的文本进入标注文件。
- 标注由人完成。Jev 的预测、规则输出或模型输出**不能**当作标注。

## 2. 必须删除或替换的信息

| 类别 | 例子 | 替换为 |
|---|---|---|
| 个人姓名 | 发件人、签名、抄送人、联系人 | `[PERSON]` |
| 电子邮箱 | `buyer@example.com` | `[EMAIL]` |
| 电话、手机、传真、WhatsApp | `+86 138 0000 0000` | `[PHONE]` |
| 即时通讯账号 | Skype、Telegram、微信、QQ 号 | `[HANDLE]` |
| 公司名称、品牌、工厂名 | 客户公司、客户的客户 | `[COMPANY]` |
| 网址、域名、邮箱域名 | `https://customer.example` | `[URL]` |
| 详细地址 | 街道、门牌、邮编、收货地址 | `[ADDRESS]`（国家或大区可保留） |
| 编号 | 客户编号、订单号、询价单号、税号、注册号 | `[ID]` |
| 账户与支付信息 | 银行账号、IBAN、付款账户 | `[ACCOUNT]` |
| IP 地址 | 邮件头中的 IP | `[IP]` |
| 签名档、免责声明 | 含联系方式的页脚 | `[SIGNATURE]` 或删除 |
| 附件 | 图纸、PDF、图片、文件名中的客户名 | 不放入标注文件；必要时只保留一句不含标识的描述，如 `[ATTACHMENT: drawing]` |
| 其他可识别信息 | 项目代号、独家产品型号、可定位到具体客户的组合信息 | 替换或概括 |

可以保留：产品、材料、工艺、数量、公差、标准、交期要求、贸易术语、询价意图等判断分类所需的业务内容。国家和大区可以保留。

替换要保持一致：同一人始终替换成 `[PERSON]`，不要用假名替换，以免被误认为真实姓名。

脱敏后由**第二个人**复查。自动检查只能发现明显的邮箱、网址、电话、IP 和部分通讯账号，**不能证明已经完全脱敏**；姓名、公司名和地址仍需人工检查。

## 3. 标注字段与允许值

每条记录至少标注一个字段；建议标全 8 个字段。无法判断时使用 `unknown`（布尔字段除外），不要猜测。

| 字段 | 类型 | 允许值 |
|---|---|---|
| `inquiry_type` | 枚举 | `rfq`, `product_inquiry`, `quote_follow_up`, `order_status`, `delivery_inquiry`, `technical_support`, `partnership`, `marketing`, `spam`, `other`, `unknown` |
| `customer_type` | 枚举 | `manufacturer`, `distributor`, `trading_company`, `end_user`, `procurement_agent`, `service_provider`, `other`, `unknown` |
| `industry` | 枚举 | `machinery`, `automotive`, `electronics`, `metal_fabrication`, `construction`, `packaging`, `energy`, `other`, `unknown` |
| `product_category` | 枚举 | `cnc_machinery`, `industrial_machinery`, `spare_parts`, `tools`, `industrial_automation`, `electrical_equipment`, `other`, `unknown` |
| `buying_stage` | 枚举 | `early_research`, `comparing_suppliers`, `requesting_quotation`, `negotiation`, `ready_to_order`, `existing_order`, `after_sales`, `unknown` |
| `purchase_intent_score` | 整数 | 1–5 |
| `urgency_score` | 整数 | 1–5 |
| `is_spam` | 布尔 | `true` / `false` |

标注依据是脱敏后的询盘内容本身。标注人不应先看 Jev 的预测再标注。

建议至少两人独立标注一部分样本；不一致的记录标记 `adjudication_status: pending`，由第三人裁定后改为 `adjudicated`。`pending` 的记录不计入真实评测。

## 4. 标注文件格式

支持 JSON、JSONL 和 CSV（UTF-8）。模板见 [`examples/labeling/rfq_labeling_template.json`](../examples/labeling/rfq_labeling_template.json) 和 [`examples/labeling/rfq_labeling_template.csv`](../examples/labeling/rfq_labeling_template.csv)。模板只有表头或空列表，不含任何询盘。

JSON 结构：

```json
{
  "spec_version": "rfq-labeling-v1",
  "dataset_origin": "real_desensitized",
  "records": [
    {
      "record_id": "R-0001",
      "origin": "real_desensitized",
      "desensitized": true,
      "labeler": "<标注人代号>",
      "labeled_at": "<YYYY-MM-DD>",
      "second_labeler": "<可选>",
      "adjudication_status": "single_labeler",
      "input": {"email": {"subject": "...", "body": "..."}},
      "labels": {"inquiry_type": "rfq", "purchase_intent_score": 4, "is_spam": false}
    }
  ]
}
```

元数据字段：

| 字段 | 必需 | 说明 |
|---|---|---|
| `record_id` | 是 | 文件内唯一的编号，不含客户信息 |
| `origin` | 是 | `real_desensitized`、`synthetic`、`demo`、`example`、`simulated`。缺失或不认识的值不计入真实评测 |
| `dataset_origin` | 否 | 文件级来源。若为合成/演示/示例，文件中所有行都不计入真实评测 |
| `desensitized` | 是 | 只有 `true` 表示已按第 2 节脱敏并复查 |
| `labeler` | 是 | 标注人代号 |
| `labeled_at` | 否 | 标注日期 |
| `second_labeler` | 否 | 第二标注人代号 |
| `adjudication_status` | 否 | `single_labeler`、`agreed`、`adjudicated`、`pending` |
| `input` | 是 | 脱敏后的询盘，格式与 `inquiry_classification` 输入相同；也可以把询盘字段直接放在记录顶层 |
| `labels` | 是 | 人工标注；也可用 `label_<字段>` 列或键 |

CSV 使用同名列，标注写在 `label_<字段>` 列。

## 5. 本地检查命令

```bash
python3 -m jev labeling-check --input path/to/labels.json
python3 -m jev labeling-check --input path/to/labels.csv --db data/inquiryos.db --strict
```

命令逐行检查并输出 JSON：

- 以下行**不计入真实评测**，并列出原因：未标注；标注值无效或询盘输入无效；`origin` 为 synthetic / demo / example / simulated，或带 `is_demo`、`example`、`synthetic` 标记；`origin` 缺失或不认识；未确认脱敏（`desensitized` 不是 `true`）；仍含明显的邮箱、网址、电话、IP 或通讯账号；缺少 `labeler`；`adjudication_status` 为 `pending` 或无效；`record_id` 缺失或重复。
- `evaluated` 始终为 `false`，`evaluation_status` 始终为 `未评测`，`labeled_accuracy_on_caller_claimed_source` 始终为 `null`。（原字段名 `real_world_accuracy` 已删除，因为这个名字单独引用时像是实测的真实准确率。）对符合条件的行，命令会给出与人工标注的一致率（`eligible_rows_agreement`），但这不是已确认的真实评测结果：来源和脱敏声明需要人工确认。
- `--db` 以只读方式打开询盘库，比较检查前后的询盘、分类和审核记录，报告 `original_predictions_unchanged`。命令不写入标注文件或数据库。
- `--output` 不能指向标注文件本身。
- `--strict`：存在无效行或残留标识信息时退出码为 2。

## 6. 什么时候可以改变评测状态

只有同时满足以下条件，才可以讨论把评测状态从「未评测」改为真实评测结果：

1. 有经客户授权、按本规范脱敏并复查过的真实历史 RFQ；
2. 标注由人完成，文件通过 `labeling-check`，且有足够数量的 `real_desensitized` 合格行；
3. 评测结果写明样本来源、数量、标注方法和局限，不与 10,000 次合成模拟的 `0.84` 混为一谈。

在此之前，不把合成、演示或示例数据的结果写成真实准确率。

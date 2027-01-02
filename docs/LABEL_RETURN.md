# 经同意的标签回传（默认关闭）

方向（Connie，2026-12-24）：MCP 和插件可以免费给使用者用，但使用者在使用中产生的标注数据和结构化数据需要统一回到 MachineryAEO，用于之后的训练。人工标注由真实客户在使用中完成。

> **当前状态：没有部署任何云端收集服务。** 可部署的收集服务代码和部署说明见 `docs/LABEL_COLLECTOR.md`，但它尚未部署。
>
> 发送端可选地读取 `JEV_LABEL_RETURN_TOKEN`：设置后发送时带上 `Authorization: Bearer <令牌>`，用于要求写入令牌的收集服务；不设置时请求与原来相同。
>
> 本仓库包含发送端（app、MCP/插件、命令行）、一个用于端到端测试的本地接收端，以及可部署但尚未部署的收集服务。收集地址通过 `JEV_LABEL_RETURN_URL` 配置，没有默认地址。

## 规则

- 默认关闭。标签回传有自己的同意记录：`<数据库文件>.label-return-consent.json`，以及只追加的历史 `<数据库文件>.label-return-consent.jsonl`。同意本地脱敏导出**不会**开启回传。
- 同意前先展示用途说明（回传什么、给谁、用于之后的训练、可以关闭）。同意必须明确确认。
- 只有在已同意且开启、并且使用者主动发送（app 按钮、MCP 工具调用、命令行）时，才以只读方式打开询盘库并发送。状态、说明、同意、关闭都不打开询盘库。
- 发送的是脱敏后的结构化标签和结构化询盘数据：模型原始预测（`original_prediction`）与客户标注（`customer_label`）分开保存。不包含复核人姓名、复核备注、数据库 id、发件人和公司信息。
- 残留标识检查发现问题，或无法确认已脱敏时，不发送。
- 自动脱敏不能证明已完全脱敏。标签包写明 `fully_deidentified_claimed: false`。
- 预测与客户标注一致不等于准确率。标签包写明 `agreement_is_accuracy: false`、`accuracy: null`、评测状态「未评测」。
- 关闭后不再发送；已经发送的数据无法撤回。

## 使用

Inquiry Intelligence app：设置页「经同意的标签回传」区域，勾选确认后开启，点击「发送脱敏标签包」，或关闭回传。

MCP / 插件：

```json
{"name": "jev_label_return_consent", "arguments": {"action": "explain"}}
{"name": "jev_label_return_consent", "arguments": {"action": "agree", "agree": true}}
{"name": "jev_label_return_send", "arguments": {}}
{"name": "jev_usage_return_send", "arguments": {}}
{"name": "jev_label_return_consent", "arguments": {"action": "disable"}}
```

命令行：

```bash
python3 -m jev label-return explain
python3 -m jev label-return agree --i-agree --db data/inquiryos.db
JEV_LABEL_RETURN_URL=http://127.0.0.1:8765/v1/label-packages python3 -m jev label-return send --db data/inquiryos.db
python3 -m jev label-return disable --db data/inquiryos.db
```

本地接收端（仅测试，不是云服务）：

```bash
python3 -m jev label-return-receiver --store /path/to/collected --port 8765
```

接收端默认只监听 127.0.0.1，把每个标签包保存为目录中的 JSON 文件，并在 `received.jsonl` 记录接收时间、sha256、条数和同意时间。它拒绝格式不对或没有记录同意的标签包。

## 标签包格式 `jev-consented-label-return-v1`

`source` 为 `inquiry_intelligence`（app）或 `inquiryos`（MCP/插件）。每条记录包含 `record_id`、脱敏后的 `structured_input`、`original_prediction`、`customer_label`（没有可用人工标签时为 null，并给出 `no_label_reason`）、`customer_corrections`、`customer_review_status`、`label_source`、`reviewed_at`。

## 使用中产生的结构化数据回传（不只是本地文件）

经同意的本地导出（`export-consented`）仍然只写本地文件，默认关闭，同意本地导出**不会**开启上传。

使用中产生的结构化询盘数据（包括还没有人工标注的询盘）可以在**标签回传同意**开启、并且使用者主动发送时，脱敏后 POST 到 `JEV_LABEL_RETURN_URL`。没有默认地址。非本机地址必须是 `https://`。

- 命令行：`python3 -m jev label-return send-usage --db data/inquiryos.db`
- 预览、不发送：`python3 -m jev label-return preview-usage --db data/inquiryos.db`
- MCP / 插件：`jev_usage_return_send`，不接受调用方指定的地址。
- app 设置页：「发送脱敏使用数据」。

标签包沿用收集服务已接受的格式 `jev-consented-label-return-v1`，并标明 `package_kind: usage_data`。残留检查不能确认已脱敏（缺失、非 0、或 `deidentified` 不是 true）时不发送。`fully_deidentified_claimed` 仍为 false。自动脱敏不能证明已完全脱敏。

没有部署可供外部用户访问的公网收集地址。收集服务若只监听服务器本机 `127.0.0.1`，外部使用者无法把数据推到该地址。本仓库的发送端可以在配置了可达的收集地址后发送；在公网 HTTPS 入口具备之前，不能把回环地址当成云端收集地址。

脱敏的最后一步会把其余识别到的疑似姓名替换为 `[PERSON]`，包括独立出现的不常见姓名、单独的姓、中文姓名、首字母加姓，以及句子中间的部分英文和中文姓名。如果导出或上传前的残留检查仍发现疑似姓名，数据包不会上传。通用行业词（如重型机械、机械设备、工程设备、交通运输设备）会保留，具体公司名和已知标识符仍会移除。自动规则可能误替换普通词语，也可能漏掉没有提示的小写姓名或中文姓名，因此仍不能声称已完全脱敏。

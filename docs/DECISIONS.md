# Inquiry Intelligence 决策记录（DECISIONS）

记录时间：2026-12-24（UTC+8）。以下为 Connie 对 Phase 1 方案待审批问题的决定，后续阶段按此执行。

| # | 问题 | Connie 的决定 | 影响阶段 |
|---|---|---|---|
| 1 | Phase 1 技术方案是否通过 | 通过，开始 Stage 0 | Stage 0 |
| 2 | 代码放在哪里 | 直接在 `/workspace/jev-decision/` 里扩展（不另建 `/workspace/inquiry-intelligence/` 项目） | 全部 |
| 3 | 询盘分拣 `next_branch` 是否调整 | 保持现有 5 类：`sales_follow_up`、`nurture`、`request_more_info`、`human_review`、`discard_spam` | Stage 3 |
| 4 | 是否预置行业/产品类目 | 预置精密制造常见行业和产品类目，之后可在 Settings 里修改 | Stage 1 |
| 5 | 线索打分默认权重 | 先用默认权重：意图 35、采购阶段 25、紧急度 15、ICP 与企业邮箱 15、信息完整度 10 | Stage 3 |
| 6 | HubSpot 写入哪些字段 | 标准字段 + 自定义字段（询盘意图、线索分、采购阶段） | Stage 5 |
| 7 | 是否需要直连邮箱拉取询盘 | 需要直连邮箱，安排在后续阶段（Stage 0 不做） | 后续阶段 |

## 其他已确认的事实

- 开发助手这边有可用的 HubSpot 连接器，但那是助手的连接；Inquiry Intelligence 应用要直接调用 HubSpot，需要**应用自己的访问令牌**，通过 `.env` 中的 `HUBSPOT_ACCESS_TOKEN` 提供。目前尚未配置，应用默认运行在 HubSpot Mock 模式。
- 本机未安装 Docker，`Dockerfile` 与 `docker-compose.yml` 只是模板，尚未构建验证。

## 与原方案文档的差异

- 原方案（`/workspace/inquiry-intelligence/docs/`）假设新项目放在 `/workspace/inquiry-intelligence/`，并“不修改 `/workspace/jev-decision/`”。Connie 后来决定直接在 `/workspace/jev-decision/` 中扩展，因此以 Connie 的决定为准。原方案文档本身未改动。
- 现有 Jev v0.1 代码（`jev/` 包、`python3 -m jev` 命令行、`tests/` 中原有 14 项 unittest）保持不变；Inquiry Intelligence 新增在 `app/` 包中。

# 可部署的标签回传收集服务（label collector）

> **当前状态：没有部署任何云端收集服务。** 本目录提供的是可以部署到公网主机的收集服务代码和部署说明。
> 它已在本机验证，但还没有部署到任何云端，也没有经过公网 HTTPS 地址的接收验证。

收集服务接收使用者在同意后主动发送的脱敏标签包（格式 `jev-consented-label-return-v1`，见 `docs/LABEL_RETURN.md`）。
标签包由发送端脱敏，但**不能证明已完全脱敏**（`fully_deidentified_claimed: false`）。存储的标签包应按可能含敏感信息的数据管理。

只用 Python 标准库（Python 3.10 及以上），不需要 Docker，也不需要安装第三方依赖。

## 启动

```bash
JEV_COLLECTOR_STORE=/var/lib/jev-label-collector \
JEV_COLLECTOR_HOST=0.0.0.0 \
PORT=8765 \
python3 -m jev label-collector
```

或者：`JEV_COLLECTOR_STORE=/var/lib/jev-label-collector sh deploy/label-collector/start.sh`

## 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `JEV_COLLECTOR_STORE` | 无，必填（或 `--store`） | 持久化存储目录。必须挂载持久卷；没有持久卷的平台重启或重新部署后数据会丢失。 |
| `JEV_COLLECTOR_HOST` | `127.0.0.1` | 监听地址。放在平台路由或反向代理后面时设为 `0.0.0.0`。 |
| `JEV_COLLECTOR_PORT` / `PORT` | `8765` | 监听端口。`JEV_COLLECTOR_PORT` 优先于平台提供的 `PORT`。 |
| `JEV_COLLECTOR_MAX_BYTES` | `20971520`（20 MiB） | 请求体上限，超过返回 413，且不读取请求体。 |
| `JEV_COLLECTOR_ADMIN_TOKEN` | 未设置 | 至少 16 个字符，不能是占位符（去掉首尾空白和引号后，以 `replace-with`、`replace_with`、`replace with` 或 `changeme` 开头）。设置后才能用管理令牌列出和下载已存标签包；未设置时管理接口一律返回 404。 |
| `JEV_COLLECTOR_INGEST_TOKEN` | 未设置 | 共享写入令牌，至少 16 个字符。**启动时必须设置**，否则拒绝启动（退出码 2）。占位符也会被拒绝：去掉首尾空白和引号后，以 `replace-with`、`replace_with`、`replace with` 或 `changeme` 开头（不分大小写）的值。带引号的占位符同样被拒绝。 |
| `JEV_COLLECTOR_ALLOW_OPEN_INGEST` | 未设置 | 只用于本机回环测试：设为 `true` 且没有写入令牌时允许不带令牌写入。监听地址不是回环地址时拒绝启动。服务器上不要设置。 |
| `JEV_COLLECTOR_READ_TIMEOUT_SEC` | `30` | 单个连接的读取超时。 |
| `JEV_COLLECTOR_DEPLOYED` | 未设置 | 只有在运维确认部署并验证后才设为 `true`，健康检查才会报告 `deployed_cloud_service: true`。 |

命令行参数 `--store`、`--host`、`--port` 会覆盖环境变量。

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/health`、`/healthz` | 健康检查，返回 `{"status": "ok", ...}`。 |
| POST | `/v1/label-packages` | 接收标签包。存储成功返回 201 `{"stored": true, ...}`；完全相同的重复包返回 200，不重复保存。 |
| GET | `/v1/admin/label-packages` 或 `/v1/label-packages` | 列出已存标签包的索引（`received.jsonl`）。需要 `Authorization: Bearer <管理令牌>`。支持 `limit`、`offset`。 |
| GET | `/v1/admin/label-packages/<文件名>` | 下载一个已存标签包。需要管理令牌。 |

拒绝规则：

- 413：请求体超过上限。
- 411：没有 `Content-Length`，或使用分块传输。
- 415：`Content-Type` 不是 `application/json`。
- 400：空请求体、JSON 无法解析或请求体不完整。
- 403 `package_without_recorded_consent`：`consent.agreed` 或 `consent.enabled` 不是 `true`，或 `consent.agreed_at` 缺失、不是有效时间。
- 422：`package_format` 不对、`package_id` 不是 32 位十六进制、`source` 未知、`records` 为空或格式不对、`record_count` 与 `records` 数量不一致。
- 422 `package_not_marked_deidentified`：`deidentified` 不是 `true`（包括缺失）。
- 422 `residual_identifier_check_missing`：没有 `residual_identifier_check` 对象。
- 422 `residual_identifiers_reported`：`residual_count` 不是整数 0，或 `residuals` 非空。

注意：发送端的残留检查可能在仍有人名、公司名残留时报告 `residual_count: 0`。收集服务只能读取发送端的报告，不能自己发现这类残留。通过这项检查**不代表**已完全脱敏。
- 401：配置了写入令牌但请求没有带正确的 `Authorization: Bearer`。
- 409：同一个 `package_id` 但内容不同。

存储：每个标签包保存为 `<UTC 时间>-<package_id>.json`，并在 `received.jsonl` 追加一行索引。目录权限 0700，文件权限 0600。启动时，如果存储目录事先已存在、属于运行收集服务的用户、并且组或其他用户有权限，会收紧为 0700（不跟随符号链接；不属于该用户的目录不会改动）。响应不返回服务器上的文件名。
收到 SIGTERM 或 SIGINT 时正常退出。日志不记录请求头、请求体或令牌（默认不输出访问日志）。

## 写入令牌与现有发送端

`626e727` 的发送端只发送 `Content-Type` 和 `X-Jev-Package-Id`，原本不能发送令牌。本分支给发送端加了可选项：
设置 `JEV_LABEL_RETURN_TOKEN` 后，发送端会带上 `Authorization: Bearer <JEV_LABEL_RETURN_TOKEN>`；不设置时请求与原来完全一样。

因此：

- 收集服务启动时必须设置 `JEV_COLLECTOR_INGEST_TOKEN`。每个发送端（app、MCP/插件、命令行）都必须设置相同的 `JEV_LABEL_RETURN_TOKEN`，否则发送返回 401。
- 写入令牌是所有发送端共享的，只能挡住不知道令牌的人。同意记录仍在包里，收集服务无法核实发送者是否真的同意。建议在反向代理上加速率限制。
- 阿里云 ECS 部署步骤见 `docs/ALIYUN_ECS_LABEL_COLLECTOR.md`（尚未部署）。

## 部署方式（不需要 Docker）

1. **Linux 虚拟机 + systemd + Caddy/nginx（推荐，持久磁盘）**
   - 把仓库放到 `/opt/jev-label-collector`。
   - 安装 `deploy/label-collector/jev-label-collector.service`，按文件内注释创建用户和目录。
   - 管理令牌放在 `/etc/jev-label-collector.env`（权限 0600）。
   - 用 `deploy/label-collector/Caddyfile.example` 做 HTTPS 终止。收集服务本身只提供 HTTP，必须放在 HTTPS 后面。
   - 发送端地址设为 `https://<收集服务域名>/v1/label-packages`。
2. **支持 Procfile 的 Python 平台**：使用 `deploy/label-collector/Procfile`。平台必须提供持久卷并把它挂到 `JEV_COLLECTOR_STORE`，否则数据不持久。
3. **Docker（可选）**：`deploy/label-collector/Dockerfile`。开发电脑没有安装 Docker，这个文件没有执行过 `docker build`。

部署后检查：

```bash
curl -fsS https://<收集服务域名>/health
# 用虚构数据、已同意的测试库发送一个标签包：
JEV_LABEL_RETURN_URL=https://<收集服务域名>/v1/label-packages python3 -m jev label-return send --db <虚构测试库>
# 用管理令牌确认已存储：
curl -fsS -H "Authorization: Bearer <管理令牌>" https://<收集服务域名>/v1/admin/label-packages
```

不要用真实客户数据做部署验证。

## 尚未具备的条件

- 没有可用的免费托管账号或托管命令行工具。本机只有 GitHub 登录（xxx0438）；GitHub Pages 只能托管静态文件，不能接收 POST。
- 没有可用于部署的持久存储和域名。

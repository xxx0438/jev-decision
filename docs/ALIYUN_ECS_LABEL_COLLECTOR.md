# 阿里云 ECS 部署手册：Jev 已同意标注回传收集服务

> **状态：尚未部署。** 本手册和 `deploy/label-collector/aliyun/` 下的文件只是准备材料。
> 没有在任何阿里云实例上执行过，也没有任何公网 HTTPS 地址接收过标签包。
> 在下面“接入真实标注前必须解决的问题”处理完之前，**不要把真实客户标注发到收集服务**。部署验证只用虚构数据。

## 能否在一台阿里云 ECS 上部署（不用 Docker）

可以。收集服务只用 Python 标准库（Python 3.10 及以上），不需要 Docker，也不需要安装第三方依赖。
一台 ECS 需要：

- Linux（Alibaba Cloud Linux、Ubuntu 或 Debian 均可）和 systemd。
- Python 3.10 或更高版本。
- 持久磁盘：系统盘即可；如果另挂数据盘，挂到 `/var/lib/jev-label-collector`。没有持久磁盘时，释放实例或重装系统会丢失已收的标签包。
- 一个收集服务专用的域名（或子域名），解析到 ECS 公网 IP，用来申请 HTTPS 证书。不要使用 machineryaeo.com。
- 安全组只对外开放 80 和 443。收集服务本身只监听 127.0.0.1:8765，不对外开放。

## 文件

| 文件 | 用途 |
| --- | --- |
| `deploy/label-collector/jev-label-collector.service` | systemd 单元。监听 127.0.0.1:8765，存储 `/var/lib/jev-label-collector`，从 `/etc/jev-label-collector.env` 读取令牌。环境文件不存在时不启动。 |
| `deploy/label-collector/aliyun/jev-label-collector.env.example` | 环境文件模板，只有占位符。放到 `/etc/jev-label-collector.env`，权限 0600。 |
| `deploy/label-collector/aliyun/install.sh` | 创建系统用户和目录，复制代码，安装 systemd 单元。不开放端口，不申请证书。只有加 `--start` 且令牌已替换时才启动。 |
| `deploy/label-collector/Caddyfile.example` | 用 Caddy 做 HTTPS 终止（自动证书）。 |
| `deploy/label-collector/aliyun/nginx.conf.example` | 用 nginx 做 HTTPS 终止，并对提交接口限速。 |
| `deploy/label-collector/start.sh` | 不用 systemd 时手动启动。 |

## 步骤（由有 ECS 登录权限的人执行）

1. **登录 ECS**：由 Connie 本人登录阿里云控制台并连接实例。不要把阿里云账号密码交给分发的应用。
2. **（可选）挂载数据盘**：
   ```bash
   lsblk                      # 找到数据盘，例如 /dev/vdb
   # 仅在新盘、确认无数据时格式化：
   sudo mkfs.ext4 /dev/vdb
   sudo mkdir -p /var/lib/jev-label-collector
   sudo mount /dev/vdb /var/lib/jev-label-collector
   echo '/dev/vdb /var/lib/jev-label-collector ext4 defaults 0 0' | sudo tee -a /etc/fstab
   ```
3. **放代码**：把本分支的代码放到实例上（例如 `git clone` 后 `git checkout <审核通过的提交>`）。本分支尚未推送，推送需要另行决定。
4. **安装**：
   ```bash
   sudo sh deploy/label-collector/aliyun/install.sh
   ```
5. **写入令牌**：
   ```bash
   python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # 生成两次，分别作为写入令牌和管理令牌
   sudoedit /etc/jev-label-collector.env
   sudo chmod 0600 /etc/jev-label-collector.env
   ```
   两个令牌必须不同，且都至少 16 个字符。不要设置 `JEV_COLLECTOR_ALLOW_OPEN_INGEST`。
6. **启动**：`sudo systemctl enable --now jev-label-collector`，然后 `curl -fsS http://127.0.0.1:8765/health`。
7. **HTTPS**：安装 Caddy 或 nginx，使用对应示例配置，把 `labels.example.org` 换成收集服务域名。安全组开放 80、443。
8. **域名**：在域名服务商处添加 A 记录指向 ECS 公网 IP。如果域名在中国内地提供服务，可能需要 ICP 备案；这一点需要 Connie 确认。
9. **用虚构数据验证**：
   ```bash
   curl -fsS https://<收集服务域名>/health
   # 不带写入令牌应返回 401：
   curl -s -o /dev/null -w '%{http_code}\n' -X POST -H 'Content-Type: application/json' \
     --data '{}' https://<收集服务域名>/v1/label-packages
   # 在一台测试电脑上，用虚构测试库、已同意的状态发送：
   JEV_LABEL_RETURN_URL=https://<收集服务域名>/v1/label-packages \
   JEV_LABEL_RETURN_TOKEN=<写入令牌> python3 -m jev label-return send --db <虚构测试库>
   # 用管理令牌确认已存储：
   curl -fsS -H "Authorization: Bearer <管理令牌>" https://<收集服务域名>/v1/admin/label-packages
   ```
   重启实例后再次列出，确认标签包仍在（持久磁盘）。验证通过后，才在环境文件中设置 `JEV_COLLECTOR_DEPLOYED=true` 并重启服务。
10. **备份**：定期给数据盘做快照，或把 `/var/lib/jev-label-collector` 加密备份。存储的标签包按可能含敏感信息的数据管理。

## 发送端配置

- `JEV_LABEL_RETURN_URL=https://<收集服务域名>/v1/label-packages`
- `JEV_LABEL_RETURN_TOKEN=<与收集服务相同的写入令牌>`
- 回传同意默认关闭，只有使用者明确同意后才会发送。

## 接入真实标注前必须解决的问题

见 `/workspace/machineryaeo-plans/jev-label-return-cloud-prep-2026-12-24.md`。

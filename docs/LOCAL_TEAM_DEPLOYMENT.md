# 本地团队部署说明（多客户隔离的最小做法）

本文说明在一台自己控制的机器上，为多个客户分别部署 Jev / InquiryOS 的最小做法。它**不是**多租户托管方案：Jev 没有租户字段、没有客户间的服务端隔离，也没有托管服务。隔离完全依赖“每个客户一个独立数据库文件”加上文件系统权限，由部署方负责。

## 1. 每个客户一个独立数据库文件

询盘库表里没有客户或租户字段。不要把多个客户的询盘放进同一个数据库。做法是每个客户一个目录和一个数据库文件：

```text
/srv/jev/
  customer-a/
    inquiryos.db          # 客户 A 的询盘库
    operators.json        # 客户 A 团队的操作员文件
    backups/              # 客户 A 的本地备份
  customer-b/
    inquiryos.db
    operators.json
    backups/
```

每次调用都显式指定该客户的数据库和操作员文件，不要依赖默认值（默认数据库是 `data/inquiryos.db`，或者环境变量 `JEV_DB_PATH`）：

```bash
export JEV_DB_PATH=/srv/jev/customer-a/inquiryos.db
export JEV_OPERATORS_FILE=/srv/jev/customer-a/operators.json
python3 -m jev inquiries list --db /srv/jev/customer-a/inquiryos.db
```

建议在命令行里也写出 `--db`，避免环境变量残留指向上一个客户的库。启动 HTTP 服务或 stdio MCP 服务时，同样为每个客户使用各自的数据库路径和操作员文件；不要让一个服务进程在运行中切换客户。

为每个客户使用不同的操作系统用户（例如 `jev-customer-a`）运行，并把该客户目录设为只允许该用户访问：

```bash
chown -R jev-customer-a:jev-customer-a /srv/jev/customer-a
chmod 700 /srv/jev/customer-a /srv/jev/customer-a/backups
chmod 600 /srv/jev/customer-a/inquiryos.db
```

## 2. 操作员文件的权限

- 操作员文件只保存令牌的 pbkdf2 哈希，但仍能用来枚举操作员和角色，也可能被替换成别人的哈希，从而绕过角色限制。把它当作敏感文件。
- 建议权限：`chmod 600 operators.json`，所在目录 `chmod 700`，属主为运行该客户服务的系统用户。
- 程序加载（以及热重载）操作员文件时会检查文件及其所在目录的权限：如果操作员文件或所在目录对同组或其他用户可写（`g+w` 或 `o+w`），程序会**拒绝**将其作为访问控制文件并说明原因。注意：文件权限不能阻止文件属主本人或 `root`。
- 程序新建数据库文件及其 `-wal`/`-shm`、锁文件 `<db>.lock` 默认使用 `0600`，新建的私有目录默认使用 `0700`；对已经存在的客户数据库文件，程序不会擅自修改其原有权限（定时备份目标目录按既有约定设为 `0700`）。
- 操作记录 `<数据库>.access-audit.jsonl` 由程序以 0600 创建；本地备份目录由程序设为 0700，快照设为 0600（文件系统支持时）。
- 数据库文件本身、WAL/SHM 文件（`-wal`、`-shm`）和审计记录都应只对该客户的运行用户可读。
- 这些访问控制只在本机有效：能直接读写文件的本机用户或 root 可以绕过操作员检查。它不是托管级或生产级隔离。

## 3. 备份与异地复制的责任

- `python3 -m jev inquiries backup` 和 `backup-scheduled` 只在**同一台机器**上写快照，程序不会把备份复制到其他机器。
- **把备份复制到另一台机器或异地存储，是部署方（运营者）的责任**，程序不负责、也不会提醒。建议：
  1. 用 `inquiries backup` 生成已校验的快照；
  2. 由部署方安排复制（例如加密后传到另一台机器或对象存储），并按客户分开存放；
  3. 定期在另一台机器上对复制过去的快照运行 `inquiries check`，确认可用；
  4. 记录每个客户的备份位置、频率和负责人。
- 复制时保持文件权限（0600），传输和存放时加密；不要把不同客户的备份混在同一个可共享目录里。
- 同一台机器上的本地快照不能防止磁盘损坏、误删或机器丢失。

## 4. 恢复锁、只读检查与旧数据库触发器升级

- **恢复锁**：所有应用连接（`inquiry_store.connect`）在 `<db>.lock` 上持有共享锁；`inquiries restore` 需要获取独占锁。如果有其他服务进程或连接仍打开该数据库，恢复会被直接拒绝，不会删除或替换原数据库，请先停止服务再恢复。
- **只读检查与只读介质备份**：`inquiries check`、`backup` 和 `backup-scheduled` 对无 `-shm` 的 WAL 库或只读目录场景，会先把主文件与 `-wal` 复制到私有临时目录再运行，不会在源目录留下 `-wal`/`-shm`，也不会使用 `immutable=1`（因此不会漏读 WAL 中已提交的记录）。
- **旧版 `unhex()` 链触发器**：由旧版本（例如 `daf7dda`）写出的数据库可能仍保留调用 `unhex()` 的哈希链触发器，在 SQLite 3.41 之前会导致外部追加失败。`inquiries check`、`backup`、`backup-scheduled` 和 `restore` 都会输出 `legacy_unhex_chain_triggers` 和 `needs_trigger_upgrade`。`check` 的 `ok` 保持 `true` 以便先备份再升级；随后运行 `python3 -m jev inquiries upgrade-triggers --db <path>` 显式重建触发器并重新校验（配置操作员时需要 `admin` 角色），追加式保护与哈希链保持不变。
- **已知限制**：配置操作员文件后，HTTP 读取接口需要认证，但本机 stdio MCP 读取（`jev_list_inquiries` / `jev_get_inquiry`）和 CLI 只读命令（`list` / `show` / `summary` / `check`）仍不要求操作员凭据。

## 5. 边界

- 本说明是多客户隔离的最小做法，不是多租户托管，也不是生产级隔离保证。
- 默认 confidence 0.84 是合成模拟的默认值，不是真实准确率。评测状态在有经确认的真实脱敏 RFQ 之前保持“未评测”。

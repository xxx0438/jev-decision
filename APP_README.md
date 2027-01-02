# InquiryOS app（独立本地应用）

InquiryOS app 是 Jev 仓库里的 Inquiry Intelligence 网页应用，打包成可以单独安装和运行的本地应用。不需要 Docker。
它复用本仓库已有的代码：Jev 决策引擎、询盘导入与分类、人工复核、人工反馈、经同意的本地脱敏导出、经同意的标签回传。

许可：Copyright (C) 2026 MachineryAEO. Licensed under the GNU Affero General Public License v3.0 only. 完整条款见 LICENSE 和 NOTICE。
分类准确率未评测。

## 安装

需要 Python 3.10 或更高版本。首次安装需要联网下载 Python 依赖；安装后页面样式和脚本都从本机加载，不再访问外部 CDN。

Linux / macOS：

    unzip inquiryos-app-0.1.0.zip
    cd inquiryos-app-0.1.0
    ./install.sh

Windows（PowerShell，手动安装）：

    py -m venv .venv
    .venv\Scripts\python -m pip install -r requirements.lock.txt

## 启动、查看状态、停止

    ./start.sh                 # 后台启动，默认 http://127.0.0.1:8000
    ./start.sh --port 8080     # 换端口
    ./status.sh                # 是否在运行
    ./stop.sh                  # 停止；本地数据保留在 data/ 中

前台运行（Ctrl+C 停止）：

    .venv/bin/python -m app.launcher start --foreground

Windows：

    .venv\Scripts\python -m app.launcher start --foreground

默认只监听 127.0.0.1，只有本机可以打开。默认使用随包附带的本地 Jev 规则引擎（local_jev），不需要任何密钥，也不调用外部模型。
数据保存在 data/inquiry_intelligence.db 及旁边的同意记录文件中。

## 操作流程

1. 打开 http://127.0.0.1:8000 。
2. 导入询盘：页面上的「三通道导入」支持粘贴邮件文本、上传 .eml、上传 .csv。CSV 需要发件人邮箱列（sender_email、email、sender、from 等）和正文列（body_text、body 等）。导入后自动分类。可以先用 examples/ 里的虚构示例。
   导入 .eml 时，应用会在本机读取附件（PDF、XLSX / XLS / CSV、DOCX、STEP / IGES / DXF / DWG）并在详情页显示零件、材料、数量、交期等内容。规则未评测，报价前请对照原文件。扫描件和图片的文字识别（OCR）默认关闭，需要另外安装 Tesseract 和 Poppler，并设置 JEV_ATTACHMENT_OCR=true。详见 docs/ATTACHMENTS.md。
3. 查看与复核：All Inquiries 列表，点进详情查看分类和审计时间线；在详情页批准、修正或拒绝，或在 Review Queue 快速复核。原始预测单独保存，不会被复核改写。
4. 人工反馈：Feedback 页面汇总人工复核与原始预测的一致情况。这里的一致率不是准确率。可以下载人工复核标签 JSON。
5. 本地脱敏导出（默认关闭）：Settings 页「经同意的导出」勾选同意后，下载到本机文件，不上传。
6. 标签回传（默认关闭，与本地导出是两项独立的同意）：Settings 页「经同意的标签回传」勾选同意后才能发送。
   - 没有设置收集地址 JEV_LABEL_RETURN_URL 时，页面显示「回传未配置」，发送按钮不可用；即使直接请求发送，也不会读取或发送任何数据。
   - 目前没有已部署的云端收集服务。
   - 自动脱敏不能证明已完全脱敏；分享或回传前应由人工检查。
   - 随时可以关闭回传；已发送的数据无法撤回。
7. 停止：./stop.sh 。

## 可选配置

复制 .env.example 为 .env 后修改，或在启动前设置环境变量：

- DECISION_ENGINE_MODE：local_jev（启动脚本默认）、mock、typesafe_jev（需要密钥）。
- DATABASE_URL：SQLite 数据库位置。
- JEV_LABEL_RETURN_URL：标签回传的收集地址。未设置即「回传未配置」。
- JEV_ATTACHMENT_EXTRACTION / JEV_ATTACHMENT_OCR：是否读取附件内容（默认开启）/ 是否使用 OCR（默认关闭）。

## 第三方组件

页面使用的 Tailwind CSS（Play CDN 构建 3.4.17，MIT）、htmx 2.0.4（0BSD）和 Inter 字体（SIL OFL 1.1）已随包附带，许可见 third_party/licenses/ 和 THIRD_PARTY_NOTICES.md。

## 连接与授权

左侧「Connections 连接与授权」页面可以连接：

- Gmail、Outlook / Microsoft 365：使用 OAuth 只读授权。本机没有配置 OAuth 客户端（JEV_GMAIL_CLIENT_ID / JEV_OUTLOOK_CLIENT_ID）时，状态显示「需要授权」，页面写明「授权尚未配置」，不会假装已连接。
- 其他邮箱（IMAP：QQ、163、腾讯/阿里企业邮箱或其他 IMAP 服务器）：填写邮箱地址和授权码，勾选同意后，应用做一次只读登录检查。
- HubSpot：填写 Private App 访问令牌，勾选同意后，用一次只读请求检查。不会写入或修改已有 HubSpot 记录。
- 模型 API 密钥（可选）：勾选同意后加密保存在本机，保存时不调用模型。

凭据只加密保存在本机数据库旁边的 .connections.enc（密钥在 .connections.key，权限 0600），不在安装包、仓库、日志或回传标签包中。应用不会发送邮件。

注意：IMAP 邮箱连接并授权成功后，可以在下方「自动收取询盘（只读）」中点「立即收取」，或打开定时自动收取（默认关闭），把邮箱里的新邮件导入为询盘。只连接邮箱、不点收取也不开定时，不会导入。Gmail 和 Outlook 尚未完成授权，不能从它们收取。人工导入（粘贴文本、.eml 或 .csv）仍然可用。

## 自动收取询盘（只读）

「Connections 连接与授权」页面下方有「自动收取询盘（只读）」：

- IMAP 邮箱连接并授权成功后，「立即收取」可用。应用以只读方式打开收件箱（EXAMINE），用 BODY.PEEK[] 读取邮件，不会把邮件标为已读，也不会移动、删除、回复或发送邮件。
- 读取到的邮件经现有解析和 Jev 分类流程导入为询盘。第一次收取导入最近 30 天的邮件，之后只读取新邮件。同一封邮件不会重复导入（按邮箱 UID 记录，并按 Message-ID 和内容查重）。
- 页面显示上次收取时间、读取/新增导入/重复跳过/失败的数量和失败原因。
- 如果某封邮件读取、解析或导入失败，它会记入待重试列表（页面显示），下次收取时自动重新读取，不会因为后面的邮件已导入而漏掉。有失败时，页面提示「本次收取部分完成」而不是「收取完成」。已成功导入的邮件不会重复导入。如果这封邮件已被你从收件箱移走或删除，就不再重试。
- 「定时自动收取」默认关闭，只有你打开并选择间隔后才会运行；断开 IMAP 连接后会关闭。
- Gmail 和 Outlook / Microsoft 365 尚未完成授权，收取按钮不可用，并显示「邮箱未授权」。
- 收取记录保存在本机数据库旁边的 .mailbox-fetch.json，不含凭据。
- 人工导入（粘贴文本、.eml、.csv）仍然可用。

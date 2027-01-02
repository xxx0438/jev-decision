# Changelog

Notable changes to Jev / InquiryOS. Changes before this file was added are in the git history.

本文件记录 Jev / InquiryOS 的重要变更；此前的变更见 git 历史。

## Unreleased

### Added

- **Attachment RFQ content extraction** (`jev/attachments/`, [docs/ATTACHMENTS.md](docs/ATTACHMENTS.md)). Jev reads PDF (text layer),
  XLSX, XLS, CSV, TXT, and DOCX attachments and returns part names, part numbers, materials, quantities, tolerances, surface finish,
  drawings, delivery date, destination, Incoterms, and certifications, each with its location, plus the rows of parts lists. STEP,
  IGES, DXF, and DWG give basic metadata. Until now only the file name, and in the app the type and size, was recorded.
  - New MCP tool `jev_extract_attachment`. The server now has 14 tools.
  - New command `python3 -m jev extract-attachment --input FILE [--ocr]`.
  - Importing an `.eml` reads its attachments. `jev_get_inquiry` returns the result as `attachment_extractions`, and the web page and the
    Inquiry Intelligence app show it. `JEV_ATTACHMENT_EXTRACTION=off` turns this off.
  - Optional local OCR with Tesseract, off by default.
  - Every file is parsed in a separate process with size, page, unpacking, memory, and time limits. Macros never run, and content is never logged.
    The worker cannot write the file to disk, and a path is opened without following a link that appears after the check.
  - Hidden rows and columns, a negated or unticked value, packing counts, pack notation (`3 x 500 pcs`, `5 boxes x 100 pcs`), material grades,
    bearing numbers, and payment periods are not taken as RFQ quantities, certifications, or delivery dates.
  - The rules are not evaluated (未评测).
- Optional packages `pypdf` 7.4.2 (BSD-3-Clause) for PDF and `xlrd` 2.0.2 (BSD) for `.xls`. Without them the other formats still work, and
  `jev/` still needs only the standard library.
- English README (`README.en.md`) and this changelog.

### Changed

- `jev_delete_inquiry` also deletes the extracted attachment fields.
- `POST /api/v1/inquiries/ingest/eml` in the app runs in a worker thread, so reading attachments does not block other requests.

### 中文摘要

- 新增**询盘附件内容提取**：读取 PDF（文字层）、XLSX / XLS / CSV、TXT、DOCX 中的零件名称、材料、数量、公差、表面处理、图纸、交期、目的地 / 贸易术语和认证，
  以及 STEP / IGES / DXF / DWG 的基本信息；新增 MCP 工具 `jev_extract_attachment`（共 14 个工具）和命令 `extract-attachment`；导入 `.eml` 时自动读取附件；OCR 可选，默认关闭。
- 每个文件在独立的受限进程中读取，不执行宏，不记录附件内容，也不把附件写到磁盘。隐藏行列、否定或未勾选的值、包装数量、材料牌号、轴承型号和付款期限不会当成订购数量、认证或交期。规则未评测。
- 删除询盘时，附件提取结果一并删除。新增英文 README 和本更新日志。

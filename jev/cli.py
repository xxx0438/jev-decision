"""CLI entrypoint for Jev: decide, triage, batch, schemas, serve."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .backends.llm import LLMConfigurationError, LLMInvocationError
from .batch import run_batch_file
from .engine import JevEngine
from .models import VALID_SCENARIOS, get_schema_registry
from .server import create_server
from .validation import JevValidationError


def _load_json_input(input_path: Optional[str], inline_json: Optional[str]) -> Dict[str, Any]:
    if inline_json:
        return json.loads(inline_json)
    if input_path:
        with Path(input_path).open("r", encoding="utf-8-sig") as f:
            return json.load(f)
    if not sys.stdin.isatty():
        return json.load(sys.stdin)
    raise JevValidationError("Provide --input <file.json>, --json '<json>', or pipe JSON via stdin.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m jev",
        description="Jev 本地结构化决策引擎（返回程序可直接读取的固定字段 JSON 与枚举值）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # decide
    p_decide = sub.add_parser("decide", help="对单个场景输入执行结构化决策")
    p_decide.add_argument("scenario", choices=sorted(VALID_SCENARIOS), help="决策场景名称")
    p_decide.add_argument("--input", "-i", help="输入 JSON 文件路径")
    p_decide.add_argument("--json", dest="inline_json", help="内联 JSON 字符串")
    p_decide.add_argument(
        "--backend",
        choices=["heuristic", "mock_example", "llm"],
        default="heuristic",
        help="决策后端（默认 heuristic 离线确定性规则）",
    )
    p_decide.add_argument(
        "--fallback",
        action="store_true",
        help="当选择 llm 后端且无密钥或调用失败时，自动降级为 heuristic 并标注 fallback_from=llm",
    )
    p_decide.add_argument("--output", "-o", help="可选：将输出 JSON 写入文件")

    # triage (headline shortcut)
    p_triage = sub.add_parser("triage", help="询盘/RFQ 邮件与 CRM 记录分拣（inquiry_triage 快捷入口）")
    p_triage.add_argument("--input", "-i", help="输入 JSON 文件路径")
    p_triage.add_argument("--json", dest="inline_json", help="内联 JSON 字符串")
    p_triage.add_argument(
        "--backend",
        choices=["heuristic", "mock_example", "llm"],
        default="heuristic",
    )
    p_triage.add_argument("--fallback", action="store_true")
    p_triage.add_argument("--output", "-o", help="可选：将输出 JSON 写入文件")

    # batch
    p_batch = sub.add_parser("batch", help="批量读取 JSON/JSONL/CSV 并逐行输出结构化决策")
    p_batch.add_argument("--input", "-i", required=True, help="批量输入文件路径（.json/.jsonl/.csv）")
    p_batch.add_argument("--output", "-o", required=True, help="输出文件路径")
    p_batch.add_argument(
        "--scenario",
        choices=sorted(VALID_SCENARIOS),
        default="inquiry_triage",
        help="决策场景（默认 inquiry_triage）",
    )
    p_batch.add_argument(
        "--format",
        dest="output_format",
        choices=["jsonl", "json"],
        default="jsonl",
        help="输出格式（默认 jsonl，每行一条决策 JSON）",
    )
    p_batch.add_argument(
        "--backend",
        choices=["heuristic", "mock_example", "llm"],
        default="heuristic",
    )
    p_batch.add_argument("--fallback", action="store_true")

    # schemas
    p_schemas = sub.add_parser("schemas", help="查看信封与各场景的返回字段约定和枚举值")
    p_schemas.add_argument("--scenario", choices=sorted(VALID_SCENARIOS), help="只看指定场景")

    # extract-attachment
    p_att = sub.add_parser(
        "extract-attachment",
        help="在本机读取一个询盘附件（PDF/XLSX/XLS/CSV/DOCX/TXT/图片/STEP/IGES/DXF/DWG）并输出结构化字段；不保存、不上传",
    )
    p_att.add_argument("--input", "-i", required=True, help="附件文件路径")
    p_att.add_argument("--ocr", action="store_true", help="用本机 Tesseract 识别图片和扫描版 PDF（默认关闭）")
    p_att.add_argument("--output", "-o", help="可选：将结果 JSON 写入文件")

    # inquiries (InquiryOS store)
    p_inq = sub.add_parser("inquiries", help="InquiryOS 询盘库：导入、列表、搜索、筛选、详情（本地 SQLite）")
    inq_sub = p_inq.add_subparsers(dest="inquiries_command", required=True)

    def _db_arg(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--db", default=None, help="SQLite 数据库路径（默认 $JEV_DB_PATH 或 data/inquiryos.db）")

    def _operator_args(sp: argparse.ArgumentParser) -> None:
        sp.add_argument(
            "--operator",
            default=None,
            help="操作员名称（配置了 JEV_OPERATORS_FILE 时必填；令牌从 JEV_OPERATOR_TOKEN 读取）",
        )
        sp.add_argument(
            "--operators-file",
            default=None,
            help="命名操作员配置文件（只保存令牌哈希），或设置 JEV_OPERATORS_FILE",
        )

    p_imp = inq_sub.add_parser("import", help="从 JSON/JSONL/CSV/EML 导入询盘并运行 Jev 分类")
    p_imp.add_argument("--input", "-i", required=True)
    p_imp.add_argument("--demo", action="store_true", help="将导入记录标记为演示数据")
    _db_arg(p_imp)
    _operator_args(p_imp)

    p_demo = inq_sub.add_parser("load-demo", help="导入内置的 100 条虚构演示询盘（明确标注 DEMO）")
    p_demo.add_argument("--count", type=int, default=100)
    _db_arg(p_demo)
    _operator_args(p_demo)

    p_list = inq_sub.add_parser("list", help="列出/搜索/筛选询盘")
    p_list.add_argument("--q", help="搜索主题、正文、公司、发件人或原始记录")
    for f in ("inquiry-type", "customer-type", "industry", "product-category", "buying-stage"):
        p_list.add_argument(f"--{f}")
    p_list.add_argument("--spam", choices=["yes", "no"])
    p_list.add_argument("--demo", choices=["yes", "no"])
    p_list.add_argument("--review-status", choices=["unreviewed", "approved", "corrected", "rejected"])
    p_list.add_argument("--min-intent", type=int, choices=[1, 2, 3, 4, 5])
    p_list.add_argument("--min-urgency", type=int, choices=[1, 2, 3, 4, 5])
    p_list.add_argument("--sort", choices=["id", "newest", "intent", "urgency"], default="id")
    p_list.add_argument("--limit", type=int, default=50)
    p_list.add_argument("--offset", type=int, default=0)
    _db_arg(p_list)

    p_show = inq_sub.add_parser("show", help="查看单条询盘及保存的原始 Jev 输出")
    p_show.add_argument("id", type=int)
    _db_arg(p_show)

    p_rev = inq_sub.add_parser("review", help="记录人工审核与纠偏（追加写入，永不覆盖原始 Jev 预测）")
    p_rev.add_argument("id", type=int)
    p_rev.add_argument("--status", choices=["approved", "corrected", "rejected"], required=True)
    p_rev.add_argument("--reviewer", default=None)
    p_rev.add_argument("--note", default=None)
    _operator_args(p_rev)
    for f in ("inquiry-type", "customer-type", "industry", "product-category", "buying-stage"):
        p_rev.add_argument(f"--{f}")
    p_rev.add_argument("--purchase-intent-score", type=int, choices=[1, 2, 3, 4, 5])
    p_rev.add_argument("--urgency-score", type=int, choices=[1, 2, 3, 4, 5])
    p_rev.add_argument("--is-spam", choices=["yes", "no"])
    _db_arg(p_rev)

    p_sum = inq_sub.add_parser("summary", help="询盘库统计")
    _db_arg(p_sum)

    p_tax = inq_sub.add_parser("taxonomy", help="加载可配置分类/自定义字段配置，或查看当前配置")
    p_tax.add_argument("--config", help="分类配置 JSON 文件（extra_categories / custom_fields）")
    _operator_args(p_tax)
    _db_arg(p_tax)

    p_settax = inq_sub.add_parser("set-taxonomy", help="人工设置某条询盘的可配置分类或自定义字段值")
    p_settax.add_argument("id", type=int)
    p_settax.add_argument("--set", dest="assignments", action="append", required=True, metavar="FIELD=VALUE")
    _operator_args(p_settax)
    _db_arg(p_settax)

    p_check = inq_sub.add_parser("check", help="检查询盘库完整性（integrity_check、外键、各表记录数）")
    _db_arg(p_check)
    p_backup = inq_sub.add_parser("backup", help="用 SQLite 在线备份生成一致快照并校验")
    p_backup.add_argument("--output", "-o", required=True)
    p_backup.add_argument("--overwrite", action="store_true")
    _operator_args(p_backup)
    _db_arg(p_backup)
    p_sched = inq_sub.add_parser(
        "backup-scheduled",
        help="写入一个已校验的本地快照到指定目录，并只保留最近 N 份（供 cron / systemd timer 调用）",
    )
    p_sched.add_argument("--dir", dest="backup_dir", required=True, help="本地备份目录")
    p_sched.add_argument("--keep", type=int, default=7, help="保留的快照份数，至少 1（默认 7）")
    _operator_args(p_sched)
    _db_arg(p_sched)
    p_restore = inq_sub.add_parser("restore", help="从备份恢复询盘库；已存在的库需 --force，且会先另存")
    p_restore.add_argument("--input", "-i", required=True)
    p_restore.add_argument("--force", action="store_true")
    _operator_args(p_restore)
    _db_arg(p_restore)
    p_upgrade = inq_sub.add_parser(
        "upgrade-triggers",
        help="显式重建旧版包含 unhex() 的哈希链触发器（以写入方式打开并重新校验）",
    )
    _operator_args(p_upgrade)
    _db_arg(p_upgrade)
    p_audit = inq_sub.add_parser("audit", help="导出人工审核历史（审计记录，按时间顺序）")
    p_audit.add_argument("--id", type=int, help="只导出某条询盘")
    p_audit.add_argument("--format", dest="audit_format", choices=["json", "jsonl"], default="json")
    p_audit.add_argument("--output", "-o")
    _operator_args(p_audit)
    _db_arg(p_audit)

    # simulate (reproducible synthetic benchmark for default confidence)
    p_sim = sub.add_parser("simulate", help="运行合成询盘分类模拟测试（用于复现默认 confidence 基线，非真实世界评测）")
    p_sim.add_argument("--count", type=int, default=10000)
    p_sim.add_argument("--seed", type=int, default=20261224)

    # evaluate (offline scoring against human labels)
    p_eval = sub.add_parser("evaluate", help="用人工标注离线评测 inquiry_classification；没有标注时报告 未评测")
    src = p_eval.add_mutually_exclusive_group(required=True)
    src.add_argument("--input", "-i", help="带人工标注的 JSON/JSONL/CSV 文件")
    src.add_argument("--db", help="使用询盘库中每条询盘最新的人工审核作为标注")
    p_eval.add_argument("--backend", choices=["heuristic", "mock_example", "llm"], default="heuristic")
    p_eval.add_argument("--output", "-o", help="可选：将评测结果写入文件")
    p_eval.add_argument(
        "--confirm-real-source",
        action="store_true",
        help="由具名人员确认该标注文件是经授权、已脱敏的真实 RFQ（需要 --confirmed-by 和 --confirmation-ref）",
    )
    p_eval.add_argument("--confirmed-by", default=None, help="确认数据来源的人员姓名或代号")
    p_eval.add_argument("--confirmation-ref", default=None, help="书面授权或来源复核的凭据编号/说明")
    p_eval.add_argument(
        "--confirmation-evidence",
        default=None,
        help="本地来源确认证据文件；文件内容须包含被评测标注文件的 SHA-256",
    )
    p_eval.add_argument(
        "--confirmation-sha256",
        default=None,
        help="记录在案的证据文件 SHA-256；与当前文件不一致时保持 未评测",
    )
    _operator_args(p_eval)

    # labeling-check (desensitized RFQ labeling file check)
    p_lab = sub.add_parser(
        "labeling-check",
        help="检查脱敏 RFQ 标注文件；未标注、合成、演示或未确认脱敏的行不计入真实评测（状态保持 未评测）",
    )
    p_lab.add_argument("--input", "-i", required=True, help="标注文件 JSON/JSONL/CSV")
    p_lab.add_argument("--backend", choices=["heuristic", "mock_example", "llm"], default="heuristic")
    p_lab.add_argument("--db", help="可选：只读核对询盘库在检查前后未改变")
    _operator_args(p_lab)
    p_lab.add_argument("--output", "-o", help="可选：将检查结果写入文件")
    p_lab.add_argument(
        "--strict",
        action="store_true",
        help="存在无效行或残留标识信息时退出码为 2",
    )

    # mcp (stdlib stdio MCP server)
    p_mcp = sub.add_parser("mcp", help="启动纯标准库 stdio MCP 服务，供外部 Agent/客户端调用 Jev 与 InquiryOS")
    p_mcp.add_argument("--db", default=None, help="SQLite 数据库路径（默认 $JEV_DB_PATH 或 data/inquiryos.db）")
    p_mcp.add_argument("--backend", choices=["heuristic", "mock_example", "llm"], default="heuristic")
    p_mcp.add_argument("--fallback", action="store_true")

    # serve
    p_serve = sub.add_parser("serve", help="启动本地 HTTP API 服务（纯标准库）")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8765)
    p_serve.add_argument(
        "--backend",
        choices=["heuristic", "mock_example", "llm"],
        default="heuristic",
    )
    p_serve.add_argument("--fallback", action="store_true")
    p_serve.add_argument(
        "--auth-token",
        default=None,
        help=(
            "Bearer token required on every request (or set JEV_SERVER_TOKEN). "
            "Required when --host is not a loopback address such as 127.0.0.1."
        ),
    )
    p_serve.add_argument(
        "--db",
        default=None,
        help="SQLite 数据库路径（默认 $JEV_DB_PATH 或 data/inquiryos.db）",
    )
    p_serve.add_argument(
        "--operators-file",
        default=None,
        help="Named operators file (token hashes only), or set JEV_OPERATORS_FILE. Replaces the shared token.",
    )

    # operators (named operator access control for a local team deployment)
    p_ops = sub.add_parser("operators", help="命名操作员访问控制：生成令牌哈希、列出操作员、查看操作记录")
    ops_sub = p_ops.add_subparsers(dest="operators_command", required=True)
    ops_sub.add_parser(
        "hash-token",
        help="从标准输入（或终端隐藏输入）读取令牌，输出 pbkdf2 哈希；不输出令牌本身",
    )
    p_ops_list = ops_sub.add_parser("list", help="列出操作员名称、角色和是否启用（不显示哈希）")
    p_ops_list.add_argument("--operators-file", default=None)
    p_ops_log = ops_sub.add_parser("log", help="查看受控操作的操作员记录（<db>.access-audit.jsonl）")
    p_ops_log.add_argument("--db", default=None)

    # consented de-identified export (off by default)
    p_ec = sub.add_parser(
        "export-consent",
        help="经同意的脱敏导出：查看用途说明和同意状态、同意开启、关闭（默认关闭；不打开询盘库）",
    )
    ec_sub = p_ec.add_subparsers(dest="export_consent_command", required=True)
    for name, h in (
        ("explain", "显示脱敏导出的用途说明（默认关闭）"),
        ("status", "显示是否同意、何时同意、是否已关闭，以及历史记录"),
        ("agree", "同意开启脱敏导出（必须同时加 --i-agree）"),
        ("disable", "关闭脱敏导出，并记录关闭时间"),
    ):
        sp = ec_sub.add_parser(name, help=h)
        sp.add_argument("--db", default=None, help="SQLite 数据库路径（默认 $JEV_DB_PATH 或 data/inquiryos.db）")
        if name == "agree":
            sp.add_argument("--i-agree", action="store_true", help="明确确认已阅读用途说明并同意")
    p_exp = sub.add_parser(
        "export-consented",
        help="把脱敏后的结构化询盘数据写入本地文件（仅在已同意且开启时；只读打开询盘库；不上传）",
    )
    p_exp.add_argument("--output", "-o", required=True, help="本地输出文件（必须不存在）")
    p_exp.add_argument("--db", default=None, help="SQLite 数据库路径（默认 $JEV_DB_PATH 或 data/inquiryos.db）")

    # consented label return (off by default, separate consent from local export)
    p_lr = sub.add_parser(
        "label-return",
        help="经同意的标签回传：查看用途说明和同意状态、同意开启、关闭、发送（默认关闭；状态/同意/关闭不打开询盘库）",
    )
    lr_sub = p_lr.add_subparsers(dest="label_return_command", required=True)
    for name, h in (
        ("explain", "显示标签回传的用途说明（默认关闭）"),
        ("status", "显示是否同意回传、何时同意、是否已关闭、收集地址是否已配置，以及历史记录"),
        ("agree", "同意开启标签回传（必须同时加 --i-agree）"),
        ("disable", "关闭标签回传，并记录关闭时间"),
        ("send", "把脱敏后的客户标注和结构化询盘数据发送到收集地址（仅在已同意且开启时）"),
        ("preview", "在本地查看将要发送的脱敏标签包，不发送（仅在已同意且开启时）"),
        ("send-usage", "把使用中产生的脱敏结构化数据（含未标注询盘）发送到收集地址，而不只写本地文件（仅在已同意且开启时）"),
        ("preview-usage", "在本地查看将要发送的脱敏使用数据，不发送（仅在已同意且开启时）"),
    ):
        sp = lr_sub.add_parser(name, help=h)
        sp.add_argument("--db", default=None, help="SQLite 数据库路径（默认 $JEV_DB_PATH 或 data/inquiryos.db）")
        if name == "agree":
            sp.add_argument("--i-agree", action="store_true", help="明确确认已阅读用途说明并同意")
        if name in ("send", "send-usage", "status"):
            sp.add_argument("--destination", default=None, help="收集地址（默认 $JEV_LABEL_RETURN_URL）")
    p_recv = sub.add_parser(
        "label-return-receiver",
        help="本地收集接收端：保存收到的脱敏标签包，用于端到端测试；不是已部署的云服务",
    )
    p_recv.add_argument("--store", required=True, help="保存收到的标签包的本地目录")
    p_recv.add_argument("--host", default="127.0.0.1")
    p_recv.add_argument("--port", type=int, default=8765)
    p_col = sub.add_parser(
        "label-collector",
        help="可部署的标签回传收集服务：从环境变量读取监听地址、端口和持久化目录；不是已部署的云服务",
    )
    p_col.add_argument("--store", default=None, help="持久化存储目录（默认 $JEV_COLLECTOR_STORE）")
    p_col.add_argument("--host", default=None, help="监听地址（默认 $JEV_COLLECTOR_HOST 或 127.0.0.1）")
    p_col.add_argument("--port", type=int, default=None, help="监听端口（默认 $JEV_COLLECTOR_PORT、$PORT 或 8765）")

    return parser


def _yn(value: Optional[str]) -> Optional[bool]:
    return None if value is None else value == "yes"


class _CliAccess:
    """Authorize one controlled CLI action when named operators are configured.

    When no operators file is configured, every action is allowed and nothing is logged,
    so single-user local use is unchanged.
    """

    def __init__(self, args: argparse.Namespace, db: str, action: str):
        from .access_control import OPERATOR_TOKEN_ENV, AccessControlError, AccessDenied, authorize, load_registry

        self.db = db
        self.action = action
        self.operator = None
        self.enabled = False
        self._denial = None
        registry = load_registry(getattr(args, "operators_file", None))
        if registry is None:
            return
        self.enabled = True
        name = getattr(args, "operator", None)
        try:
            op = registry.authenticate_named(name, os.environ.get(OPERATOR_TOKEN_ENV))
            authorize(op, action)
            self.operator = op
        except AccessDenied as exc:
            self._denial = exc
            self._claimed = name

    def allowed(self) -> bool:
        if self._denial is None:
            return True
        from .access_control import Operator, record_action

        claimed = getattr(self, "_claimed", None)
        record_action(
            self.db,
            action=self.action,
            operator=None,
            outcome="denied",
            channel="cli",
            reason=self._denial.reason,
            detail={"claimed_operator": claimed} if claimed else None,
        )
        print(
            json.dumps(
                {"error": "access_denied", "action": self.action, "message": str(self._denial)},
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return False

    def record(self, outcome: str, target: Optional[str] = None) -> None:
        if not self.enabled or self.operator is None:
            return
        from .access_control import record_action

        record_action(
            self.db, action=self.action, operator=self.operator, outcome=outcome, channel="cli", target=target
        )


def _run_operators_command(args: argparse.Namespace) -> int:
    import getpass

    from . import inquiry_store as store
    from .access_control import OperatorRegistry, hash_token, read_action_log, resolve_operators_file

    if args.operators_command == "hash-token":
        if sys.stdin.isatty():
            token = getpass.getpass("Operator token (hidden): ")
        else:
            token = sys.stdin.readline().rstrip("\r\n")
        print(hash_token(token))
        return 0
    if args.operators_command == "list":
        path = resolve_operators_file(args.operators_file)
        if not path:
            raise ValueError("No operators file configured. Pass --operators-file or set JEV_OPERATORS_FILE.")
        ops = OperatorRegistry(path).operators()
        print(
            json.dumps(
                {
                    "operators": [{"name": o.name, "role": o.role, "enabled": o.enabled} for o in ops],
                    "scope": "local team deployment access control; not production multi-tenant hosting",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if args.operators_command == "log":
        events = read_action_log(args.db or store.DEFAULT_DB_PATH)
        print(json.dumps({"count": len(events), "events": events}, ensure_ascii=False, indent=2))
        return 0
    return 1


def _run_inquiries_command(args: argparse.Namespace) -> int:
    from . import inquiry_store as store

    if args.inquiries_command in ("check", "backup", "backup-scheduled", "restore", "upgrade-triggers"):
        # These read or maintain the file directly: check/backup/restore never auto-create.
        from . import inquiry_maintenance as maint

        db = args.db or store.DEFAULT_DB_PATH
        if args.inquiries_command == "check":
            result = maint.check_database(db)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["ok"] else 2
        if args.inquiries_command == "restore":
            action = "restore"
        elif args.inquiries_command == "upgrade-triggers":
            action = "upgrade_triggers"
        else:
            action = "backup"
        guard = _CliAccess(args, db, action)
        if not guard.allowed():
            return 3
        try:
            if args.inquiries_command == "backup":
                result = maint.backup_database(db, args.output, overwrite=args.overwrite)
            elif args.inquiries_command == "backup-scheduled":
                result = maint.scheduled_backup(db, args.backup_dir, keep=args.keep)
            elif args.inquiries_command == "upgrade-triggers":
                result = maint.upgrade_triggers(db)
            else:
                result = maint.restore_database(args.input, db, force=args.force)
        except Exception:
            guard.record("failed")
            raise
        guard.record("ok")
        if guard.operator is not None:
            result["operator"] = guard.operator.name
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.inquiries_command == "restore":
            for warning in result.get("warnings") or []:
                print(f"WARNING: {warning}", file=sys.stderr)
        return 0
    import_guard = None
    if args.inquiries_command in ("import", "load-demo"):
        # Authorize before opening (and possibly creating) the database.
        import_guard = _CliAccess(args, args.db or store.DEFAULT_DB_PATH, "import")
        if not import_guard.allowed():
            return 3
    conn = store.connect(args.db or store.DEFAULT_DB_PATH)
    try:
        if args.inquiries_command == "import":
            try:
                result = store.import_file(conn, args.input, is_demo=args.demo)
            except Exception:
                import_guard.record("failed", target=Path(args.input).name)
                raise
            import_guard.record("ok", target=Path(args.input).name)
            if import_guard.operator is not None:
                result["operator"] = import_guard.operator.name
            result.pop("ids", None)
            print(json.dumps(result, ensure_ascii=False))
            # Invalid rows are reported above; a non-zero exit makes sure they are not missed.
            return 2 if result.get("invalid") else 0
        if args.inquiries_command == "load-demo":
            from .demo_data import DEMO_LABEL, demo_inquiries

            if args.count < 1:
                raise ValueError("--count must be at least 1")
            items = demo_inquiries(args.count)
            result = store.import_records(
                conn,
                [(item, f"demo {i + 1}") for i, item in enumerate(items)],
                source_type="demo",
                source_name="builtin_demo",
                is_demo=True,
                demo_label=DEMO_LABEL,
            )
            import_guard.record("ok", target="builtin_demo")
            if import_guard.operator is not None:
                result["operator"] = import_guard.operator.name
            result.pop("ids", None)
            result["label"] = DEMO_LABEL
            print(json.dumps(result, ensure_ascii=False))
            return 0
        if args.inquiries_command == "list":
            filters = {
                "inquiry_type": args.inquiry_type,
                "customer_type": args.customer_type,
                "industry": args.industry,
                "product_category": args.product_category,
                "buying_stage": args.buying_stage,
            }
            result = store.list_inquiries(
                conn,
                q=args.q,
                filters={k: v for k, v in filters.items() if v},
                is_spam=_yn(args.spam),
                is_demo=_yn(args.demo),
                review_status=args.review_status,
                min_intent=args.min_intent,
                min_urgency=args.min_urgency,
                sort=args.sort,
                limit=args.limit,
                offset=args.offset,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.inquiries_command == "show":
            item = store.get_inquiry(conn, args.id)
            if item is None:
                print(json.dumps({"error": "not_found", "id": args.id}), file=sys.stderr)
                return 2
            print(json.dumps(item, ensure_ascii=False, indent=2))
            return 0
        if args.inquiries_command == "review":
            guard = _CliAccess(args, args.db or store.DEFAULT_DB_PATH, "review")
            if not guard.allowed():
                return 3
            corrections: Dict[str, Any] = {}
            for arg_name, field in (
                ("inquiry_type", "inquiry_type"),
                ("customer_type", "customer_type"),
                ("industry", "industry"),
                ("product_category", "product_category"),
                ("buying_stage", "buying_stage"),
                ("purchase_intent_score", "purchase_intent_score"),
                ("urgency_score", "urgency_score"),
            ):
                val = getattr(args, arg_name)
                if val is not None:
                    corrections[field] = val
            if args.is_spam is not None:
                corrections["is_spam"] = _yn(args.is_spam)
            try:
                review = store.add_review(
                    conn,
                    args.id,
                    status=args.status,
                    corrections=corrections,
                    reviewer=guard.operator.name if guard.operator is not None else args.reviewer,
                    note=args.note,
                )
            except KeyError:
                guard.record("failed", target=f"inquiry:{args.id}")
                print(json.dumps({"error": "not_found", "id": args.id}), file=sys.stderr)
                return 2
            except ValueError:
                guard.record("failed", target=f"inquiry:{args.id}")
                raise
            guard.record("ok", target=f"inquiry:{args.id}")
            print(json.dumps(review, ensure_ascii=False, indent=2))
            return 0
        if args.inquiries_command == "audit":
            from .inquiry_maintenance import export_audit

            guard = _CliAccess(args, args.db or store.DEFAULT_DB_PATH, "audit_export")
            if not guard.allowed():
                return 3

            events = export_audit(conn, args.id)
            if args.audit_format == "jsonl":
                rendered = "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events)
            else:
                rendered = json.dumps({"count": len(events), "events": events}, ensure_ascii=False, indent=2) + "\n"
            if args.output:
                out_path = Path(args.output)
                if out_path.resolve() == Path(args.db or store.DEFAULT_DB_PATH).resolve():
                    raise ValueError("Audit output must not overwrite the database file.")
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(rendered, encoding="utf-8")
                status = {"status": "ok", "events": len(events), "output": str(out_path)}
                if guard.operator is not None:
                    status["operator"] = guard.operator.name
                print(json.dumps(status, ensure_ascii=False))
            else:
                sys.stdout.write(rendered)
            guard.record("ok", target=str(args.output) if args.output else "stdout")
            return 0
        if args.inquiries_command == "summary":
            print(json.dumps(store.summary(conn), ensure_ascii=False, indent=2))
            return 0
        if args.inquiries_command == "taxonomy":
            guard = None
            if args.config:
                guard = _CliAccess(args, args.db or store.DEFAULT_DB_PATH, "taxonomy_edit")
                if not guard.allowed():
                    return 3
                from .taxonomy import load_taxonomy_config

                config = load_taxonomy_config(args.config)
                applied = store.apply_taxonomy(conn, config)
                guard.record("ok", target="taxonomy_config")
                out = {"status": "loaded", "applied_to_inquiries": applied, "config": config}
                if guard.operator is not None:
                    out["operator"] = guard.operator.name
                print(json.dumps(out, ensure_ascii=False, indent=2))
            else:
                config = store.get_taxonomy_config(conn)
                print(json.dumps({"configured": config is not None, "config": config}, ensure_ascii=False, indent=2))
            return 0
        if args.inquiries_command == "set-taxonomy":
            guard = _CliAccess(args, args.db or store.DEFAULT_DB_PATH, "taxonomy_values")
            if not guard.allowed():
                return 3
            values: Dict[str, Any] = {}
            for item in args.assignments:
                if "=" not in item:
                    raise ValueError(f"--set expects FIELD=VALUE, got {item!r}")
                k, v = item.split("=", 1)
                values[k.strip()] = v
            try:
                result = store.set_taxonomy_values(conn, args.id, values)
            except KeyError:
                print(json.dumps({"error": "not_found", "id": args.id}), file=sys.stderr)
                return 2
            guard.record("ok", target=f"inquiry:{args.id}")
            out = {"id": args.id, "taxonomy": result}
            if guard.operator is not None:
                out["operator"] = guard.operator.name
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0
    finally:
        conn.close()
    return 1


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command in ("decide", "triage"):
            scenario = "inquiry_triage" if args.command == "triage" else args.scenario
            payload = _load_json_input(args.input, args.inline_json)
            engine = JevEngine(backend=args.backend, fallback_to_heuristic=args.fallback)
            result = engine.decide(scenario, payload)
            rendered = json.dumps(result, ensure_ascii=False, indent=2)
            if args.output:
                out_path = Path(args.output)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(rendered + "\n", encoding="utf-8")
            else:
                print(rendered)
            return 0

        if args.command == "batch":
            count, _ = run_batch_file(
                Path(args.input),
                Path(args.output),
                scenario=args.scenario,
                backend=args.backend,
                fallback_to_heuristic=args.fallback,
                output_format=args.output_format,
            )
            summary = {
                "status": "ok",
                "scenario": args.scenario,
                "processed_rows": count,
                "output": str(args.output),
                "format": args.output_format,
            }
            if count == 0:
                summary["warnings"] = [
                    "No records were found in the input file; the output file is empty. "
                    "Check that the file has data rows and a supported format."
                ]
            print(json.dumps(summary, ensure_ascii=False))
            return 0

        if args.command == "schemas":
            registry = get_schema_registry()
            if args.scenario:
                out = {
                    "schema_version": registry["schema_version"],
                    "envelope": registry["envelope"],
                    "scenario": args.scenario,
                    "schema": registry["scenarios"][args.scenario],
                }
            else:
                out = registry
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0

        if args.command == "extract-attachment":
            from .attachments import extract_local_file, ocr_enabled

            result = extract_local_file(args.input, ocr=args.ocr or ocr_enabled())
            rendered = json.dumps(result, ensure_ascii=False, indent=2)
            if args.output:
                out_path = Path(args.output)
                if out_path.resolve() == Path(args.input).resolve():
                    raise ValueError("--output must not overwrite the attachment.")
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(rendered + "\n", encoding="utf-8")
            else:
                print(rendered)
            return 0 if result["status"] in ("ok", "partial", "no_text") else 2

        if args.command == "inquiries":
            return _run_inquiries_command(args)

        if args.command == "operators":
            return _run_operators_command(args)

        if args.command == "labeling-check":
            from .labeling import LabelingInputError, check_labeling_file

            for candidate in (args.output,):
                if candidate and Path(candidate).resolve() == Path(args.input).resolve():
                    raise ValueError("--output must not overwrite the labeling file.")
            from . import inquiry_store as store

            guard = _CliAccess(args, args.db or store.DEFAULT_DB_PATH, "labeling")
            if not guard.allowed():
                return 3
            try:
                result = check_labeling_file(args.input, backend=args.backend, db_path=args.db)
            except LabelingInputError as exc:
                guard.record("failed", target=Path(args.input).name)
                raise ValueError(str(exc)) from exc
            guard.record("ok", target=Path(args.input).name)
            if guard.operator is not None:
                result["checked_by_operator"] = guard.operator.name
            rendered = json.dumps(result, ensure_ascii=False, indent=2)
            if args.output:
                out_path = Path(args.output)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(rendered + "\n", encoding="utf-8")
            print(rendered)
            if args.strict and (
                result["records_excluded_by_reason"]["invalid_labels_or_input"]
                or result["records_excluded_by_reason"]["residual_identifiers"]
            ):
                return 2
            return 0

        if args.command == "evaluate":
            from . import evaluation
            from . import inquiry_store as store

            log_db = (args.db if args.db else None) or store.DEFAULT_DB_PATH
            guard = _CliAccess(args, log_db, "evaluate")
            if not guard.allowed():
                return 3
            confirmation = {
                "confirmed": bool(args.confirm_real_source),
                "confirmed_by": args.confirmed_by,
                "confirmation_ref": args.confirmation_ref,
                "evidence_file": args.confirmation_evidence,
                "evidence_sha256": args.confirmation_sha256,
                "dataset_path": args.input,
                "confirming_operator": (
                    guard.operator.name if (args.confirm_real_source and guard.operator is not None) else None
                ),
            }
            if (args.confirmed_by or args.confirmation_ref) and not args.confirm_real_source:
                guard.record("failed")
                raise ValueError("--confirmed-by/--confirmation-ref require --confirm-real-source.")
            if args.confirm_real_source and (not (args.confirmed_by or "").strip() or not (args.confirmation_ref or "").strip()):
                guard.record("failed")
                raise ValueError("--confirm-real-source requires --confirmed-by <name> and --confirmation-ref <reference>.")
            try:
                if args.input:
                    result = evaluation.evaluate_file(
                        args.input, backend=args.backend, source_confirmation=confirmation
                    )
                else:
                    db = Path(args.db)
                    if not db.is_file():
                        raise ValueError(f"Inquiry database not found: {db}")
                    conn = store.connect(db)
                    try:
                        result = evaluation.evaluate_store(conn, source_confirmation=confirmation)
                    finally:
                        conn.close()
                    result["source"]["path"] = str(db)
            except evaluation.EvaluationInputError as exc:
                guard.record("failed", target=Path(args.input).name if args.input else None)
                raise ValueError(str(exc)) from exc
            except Exception:
                guard.record("failed")
                raise
            guard.record("ok", target=Path(args.input).name if args.input else Path(args.db).name)
            if guard.operator is not None:
                result["evaluated_by_operator"] = guard.operator.name
            rendered = json.dumps(result, ensure_ascii=False, indent=2)
            if args.output:
                out_path = Path(args.output)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(rendered + "\n", encoding="utf-8")
            print(rendered)
            return 0

        if args.command == "simulate":
            from .simulation import run_simulation

            result = run_simulation(count=args.count, seed=args.seed)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "export-consent":
            from . import consented_export as ce
            from . import inquiry_store as store

            db = args.db or store.DEFAULT_DB_PATH
            cmd = args.export_consent_command
            if cmd == "explain":
                print(json.dumps({"purpose": ce.PURPOSE, "default": "off"}, ensure_ascii=False, indent=2))
                return 0
            if cmd == "agree":
                ce.agree(db, confirmed=bool(args.i_agree), channel="cli")
            elif cmd == "disable":
                ce.disable(db, channel="cli")
            print(json.dumps(ce.status(db), ensure_ascii=False, indent=2))
            return 0

        if args.command == "label-return":
            from . import label_return as lr
            from . import inquiry_store as store

            db = args.db or store.DEFAULT_DB_PATH
            cmd = args.label_return_command
            if cmd == "explain":
                print(json.dumps({"purpose": lr.PURPOSE, "default": "off"}, ensure_ascii=False, indent=2))
                return 0
            try:
                if cmd == "agree":
                    lr.agree(db, confirmed=bool(args.i_agree), channel="cli")
                elif cmd == "disable":
                    lr.disable(db, channel="cli")
                elif cmd == "send":
                    result = lr.send_labels(db, destination=args.destination, channel="cli")
                    print(json.dumps(result, ensure_ascii=False, indent=2))
                    return 0 if result.get("status") in ("sent", "nothing_to_send") else 4
                elif cmd == "preview":
                    package = lr.build_package_if_consented(db)
                    print(json.dumps(package, ensure_ascii=False, indent=2))
                    return 0
                elif cmd == "send-usage":
                    result = lr.send_usage(db, destination=args.destination, channel="cli")
                    print(json.dumps(result, ensure_ascii=False, indent=2))
                    return 0 if result.get("status") in ("sent", "nothing_to_send") else 4
                elif cmd == "preview-usage":
                    package = lr.build_usage_package_if_consented(db)
                    print(json.dumps(package, ensure_ascii=False, indent=2))
                    return 0
            except lr.ReturnConsentRequired as exc:
                print(json.dumps({"error": "label_return_consent_required", "message": str(exc), "sent": False}, ensure_ascii=False), file=sys.stderr)
                return 3
            except lr.LabelReturnError as exc:
                print(json.dumps({"error": "label_return_error", "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
                return 2
            dest = getattr(args, "destination", None)
            print(json.dumps(lr.status(db, dest), ensure_ascii=False, indent=2))
            return 0

        if args.command == "label-return-receiver":
            from . import label_return as lr

            lr.serve_receiver(args.store, args.host, args.port)
            return 0

        if args.command == "label-collector":
            from . import label_collector as lc

            try:
                config = lc.CollectorConfig.from_env(store=args.store, host=args.host, port=args.port)
                lc.serve_collector(config)
            except lc.CollectorConfigError as exc:
                print(json.dumps({"error": "collector_config_error", "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
                return 2
            return 0

        if args.command == "export-consented":
            from . import consented_export as ce
            from . import inquiry_store as store

            db = args.db or store.DEFAULT_DB_PATH
            try:
                result = ce.export_inquiryos(db, args.output)
            except ce.ConsentRequired as exc:
                print(json.dumps({"error": "consent_required", "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
                return 3
            print(json.dumps(result, ensure_ascii=False))
            return 0

        if args.command == "mcp":
            from .mcp_server import JevMCPServer

            mcp = JevMCPServer(
                db_path=args.db,
                backend=args.backend,
                fallback_to_heuristic=args.fallback,
            )
            return mcp.serve_stdio()

        if args.command == "serve":
            server = create_server(
                host=args.host,
                port=args.port,
                backend=args.backend,
                fallback_to_heuristic=args.fallback,
                auth_token=args.auth_token,
                db_path=args.db,
                operators_file=args.operators_file,
            )
            bound_host, bound_port = server.server_address[0], server.server_address[1]
            print(
                json.dumps(
                    {
                        "status": "listening",
                        "url": f"http://{bound_host}:{bound_port}",
                        "backend": args.backend,
                        "auth_required": server.jev_auth_required,
                        "operators_enabled": server.jev_operators_enabled,
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                server.shutdown()
            return 0

    except (
        JevValidationError,
        LLMConfigurationError,
        LLMInvocationError,
        ValueError,
        json.JSONDecodeError,
        OSError,
    ) as exc:
        print(
            json.dumps({"error": type(exc).__name__, "message": str(exc)}, ensure_ascii=False),
            file=sys.stderr,
        )
        return 2

    return 1

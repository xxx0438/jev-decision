"""CLI entrypoint for Jev: decide, triage, batch, schemas, serve."""

from __future__ import annotations

import argparse
import json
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

    return parser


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

        if args.command == "serve":
            server = create_server(
                host=args.host,
                port=args.port,
                backend=args.backend,
                fallback_to_heuristic=args.fallback,
            )
            print(
                json.dumps(
                    {
                        "status": "listening",
                        "url": f"http://{args.host}:{args.port}",
                        "backend": args.backend,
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

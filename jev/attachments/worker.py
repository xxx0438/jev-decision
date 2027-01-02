"""Extraction worker. Runs in its own process, started by ``runner``.

Reads one JSON header line and the attachment bytes from standard input, and writes one JSON
result to standard output. It limits its own memory, CPU time, and file size first, so a
hostile file can at worst end this process.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import sys
import threading
import time
import warnings
from typing import Any, Dict, List, Optional

from . import cad, detect, ocr, office, pdf, textfile
from .fields import FieldCollector, extract_from_lines, extract_from_tables
from .limits import AttachmentLimits
from .model import Deadline, Document, error_object, new_result
from .safety import ExtractionStop

_UNSUPPORTED_DETAIL = {"encrypted": ("encrypted", "encrypted_document"), None: ("unsupported", "unrecognized_content")}


def limit_resources(limits: AttachmentLimits, seconds: float) -> None:
    try:
        import resource
    except ImportError:  # Windows: the time limit in the parent process still applies
        return
    for name, value in (
        ("RLIMIT_AS", limits.max_memory_bytes),
        ("RLIMIT_CPU", int(seconds) + 2),
        ("RLIMIT_FSIZE", 0),  # attachment content is never written to disk
        ("RLIMIT_CORE", 0),
    ):
        kind = getattr(resource, name, None)
        if kind is None:
            continue
        try:
            _soft, hard = resource.getrlimit(kind)
            if hard != resource.RLIM_INFINITY:
                value = min(value, hard)
            resource.setrlimit(kind, (value, value))
        except (OSError, ValueError):  # not enforced on every platform
            continue


def stop_with_parent() -> None:
    """End this process and its OCR program if the process that started it is gone."""
    parent = os.getppid()

    def watch() -> None:
        while os.getppid() == parent:
            time.sleep(1)
        if os.name == "posix" and os.getpgrp() == os.getpid():
            os.killpg(os.getpid(), signal.SIGKILL)
        os._exit(1)

    threading.Thread(target=watch, daemon=True).start()


def read_document(
    data: bytes, kind: str, detail: Optional[str], limits: AttachmentLimits, deadline: Deadline,
    use_ocr: bool, ocr_langs: Optional[str],
) -> Document:
    if kind == detect.KIND_UNKNOWN:
        status, code = _UNSUPPORTED_DETAIL.get(detail, ("unsupported", "unsupported_type"))
        raise ExtractionStop(status, code)
    if kind == detect.KIND_PDF:
        options = ocr.find_ocr(ocr_langs) if use_ocr else None
        doc = pdf.read_pdf(data, limits, deadline, options)
        if use_ocr and options is None and doc.metadata.get("pages_without_text"):
            doc.warn("ocr_unavailable")
        return doc
    if kind == detect.KIND_IMAGE:
        options = ocr.find_ocr(ocr_langs) if use_ocr else None
        return ocr.read_image(data, str(detail), limits, deadline, use_ocr, options)
    if kind in detect.CAD_KINDS:
        return cad.read_cad(kind, data, limits, deadline)
    reader = {
        detect.KIND_XLSX: office.read_xlsx,
        detect.KIND_XLS: office.read_xls,
        detect.KIND_DOCX: office.read_docx,
        detect.KIND_CSV: textfile.read_csv,
        detect.KIND_TEXT: textfile.read_text,
    }[kind]
    return reader(data, limits, deadline)


def extract(data: bytes, header: Dict[str, Any]) -> Dict[str, Any]:
    limits = AttachmentLimits.from_dict(header["limits"])
    filename = header["filename"]
    use_ocr = bool(header["ocr"])
    kind, detail = detect.detect_kind(data, filename)
    result = new_result(
        filename=filename, size_bytes=len(data), sha256=header["sha256"], status="ok", kind=kind,
        ocr_requested=use_ocr,
    )
    deadline = Deadline(header["seconds"] * 0.8)
    try:
        doc = read_document(data, kind, detail, limits, deadline, use_ocr, header.get("ocr_langs"))
        collector = FieldCollector(limits.max_values_per_field)
        line_items: List[Dict[str, Any]] = []
        # A scan or a photo with no extracted text must not produce guessed fields.
        if doc.status != "no_text":
            cut = extract_from_tables(doc.tables, collector, line_items, limits.max_line_items)
            extract_from_lines(doc.lines, collector)
            for name in doc.part_names:
                collector.add("part_names", name, "file metadata")
        else:
            cut = False
    except ExtractionStop as stop:
        result["status"] = stop.status
        result["error"] = error_object(stop.code)
        return result
    except (MemoryError, RecursionError):
        result["status"] = "rejected"
        result["error"] = error_object("memory_limit")
        return result
    for code in sorted(collector.notes):
        doc.warn(code)
    if cut or collector.truncated:
        doc.warn("values_truncated", partial=True)
    result.update(
        status=doc.status,
        error=error_object(doc.error_code),
        warnings=doc.warnings,
        metadata=doc.metadata,
        fields=collector.values,
        line_items=line_items,
    )
    result["ocr"]["used"] = doc.ocr_used
    if doc.status in ("ok", "partial"):
        from ..quote_readiness import hints_from_text

        text = "\n".join(line for _location, line in doc.lines)
        for table in doc.tables:
            text += "\n" + "\n".join(" ".join(cells) for _number, cells in table.rows)
        result["quote_hints"] = hints_from_text(text)
    return result


def main() -> int:
    header = json.loads(sys.stdin.buffer.readline(64 * 1024))
    limit_resources(AttachmentLimits.from_dict(header["limits"]), header["seconds"])
    stop_with_parent()
    logging.disable(logging.CRITICAL)
    warnings.simplefilter("ignore")
    try:
        data = sys.stdin.buffer.read()
        result = extract(data, header)
    except MemoryError:  # not even the file itself fits
        result = new_result(
            filename=header["filename"], size_bytes=header["size_bytes"], sha256=header["sha256"],
            status="rejected", error_code="memory_limit", ocr_requested=bool(header["ocr"]),
        )
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode("utf-8", errors="replace"))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Basic metadata from CAD exchange files, read as plain text. No geometry kernel is used.

STEP, IGES, and ASCII DXF: format version, length unit, and entity counts. Notes in a DXF title
block are read as text. DWG is a binary format, so only its version is reported.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Dict, Iterator, List, Optional, Tuple

from .detect import DXF_BINARY_MAGIC, KIND_DWG, KIND_DXF, KIND_IGES, KIND_STEP
from .limits import AttachmentLimits
from .model import Deadline, Document
from .safety import ExtractionStop

_MAX_NAMES = 50
# Names written by exporters when the designer gave none.
_GENERIC_NAME_RE = re.compile(
    r"^(?:open cascade .*|unnamed.*|untitled.*|(?:part|solid|compound|body|product|assembly|shape)[\s_\-]?\d*|"
    r"\S+\.(?:igs|iges|stp|step))$", re.IGNORECASE
)


def read_cad(kind: str, data: bytes, limits: AttachmentLimits, deadline: Deadline) -> Document:
    return {KIND_STEP: read_step, KIND_IGES: read_iges, KIND_DXF: read_dxf, KIND_DWG: read_dwg}[kind](
        data, limits, deadline
    )


def _metadata(fmt: str) -> Dict[str, object]:
    return {"format": fmt, "version": None, "units": None, "part_count": None, "entity_count": None}


# ---------------------------------------------------------------------------
# STEP (ISO 10303-21)
# ---------------------------------------------------------------------------

_STEP_ENTITY_RE = re.compile(rb"(?:^|;)\s*#\d+\s*=", re.M)
_STEP_PRODUCT_RE = re.compile(rb"=\s*PRODUCT\s*\(\s*'((?:[^']|''){0,400})'\s*,\s*'((?:[^']|''){0,400})'")
_STEP_SCHEMA_RE = re.compile(rb"FILE_SCHEMA\s*\(\s*\(\s*'([^']{1,200})'")
_STEP_PROTOCOLS = (
    ("AP242", "AP242"), ("AUTOMOTIVE_DESIGN", "AP214"), ("CONFIG_CONTROL_DESIGN", "AP203"), ("AP203", "AP203"),
)
_STEP_PREFIX = {b"MILLI": "mm", b"CENTI": "cm", b"DECI": "dm", b"KILO": "km", b"MICRO": "um"}


def _step_string(raw: bytes) -> str:
    """Decode a STEP string, including its \\X2\\ (UTF-16) and \\X\\ (Latin-1) escapes."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:  # several Chinese CAD systems write GBK bytes
        text = raw.decode("gb18030", errors="replace")
    text = text.replace("''", "'")

    def wide(m: "re.Match[str]") -> str:
        try:
            return bytes.fromhex(m.group(1)).decode("utf-16-be", errors="replace")
        except ValueError:
            return ""

    text = re.sub(r"\\X2\\([0-9A-Fa-f]{4,800})\\X0\\", wide, text)
    return re.sub(r"\\X\\([0-9A-Fa-f]{2})", lambda m: bytes.fromhex(m.group(1)).decode("latin-1"), text).strip()


def _step_units(data: bytes) -> Optional[str]:
    # An inch file also declares a metric SI unit as the base of the conversion, so check this first.
    for m in re.finditer(rb"CONVERSION_BASED_UNIT\s*\(\s*'([^']{1,40})'", data):
        name = m.group(1).strip().upper()
        if name in (b"INCH", b"IN"):
            return "inch"
        if name in (b"FOOT", b"FEET", b"FT"):
            return "foot"
    m = re.search(rb"SI_UNIT\s*\(\s*(?:\.([A-Z]+)\.|\$)\s*,\s*\.METRE\.", data)
    if not m:
        return None
    return _STEP_PREFIX.get(m.group(1), None) if m.group(1) else "m"


def read_step(data: bytes, _limits: AttachmentLimits, _deadline: Deadline) -> Document:
    meta = _metadata("STEP")
    doc = Document(metadata=meta)
    schema = _STEP_SCHEMA_RE.search(data[: 256 * 1024])
    if schema:
        name = _step_string(schema.group(1)).upper()
        meta["version"] = next((label for key, label in _STEP_PROTOCOLS if key in name), None)
    meta["units"] = _step_units(data)
    meta["entity_count"] = sum(1 for _ in _STEP_ENTITY_RE.finditer(data))
    count = 0
    for m in _STEP_PRODUCT_RE.finditer(data):
        count += 1
        label = _step_string(m.group(2)) or _step_string(m.group(1))
        if label and not _GENERIC_NAME_RE.match(label) and len(doc.part_names) < _MAX_NAMES:
            doc.part_names.append(label)
    meta["part_count"] = count
    meta["solid_count"] = len(re.findall(rb"=\s*(?:MANIFOLD_SOLID_BREP|BREP_WITH_VOIDS|FACETED_BREP)\s*\(", data))
    if not data.rstrip().endswith(b"END-ISO-10303-21;"):
        doc.warn("file_may_be_truncated", partial=True)
    return doc


# ---------------------------------------------------------------------------
# IGES
# ---------------------------------------------------------------------------

_IGES_UNITS = {
    1: "inch", 2: "mm", 4: "foot", 5: "mile", 6: "m", 7: "km", 8: "mil", 9: "um", 10: "cm", 11: "microinch",
}


_IGES_VERSIONS = {"3": "2.0", "4": "3.0", "6": "4.0", "8": "5.0", "9": "5.1", "10": "5.2", "11": "5.3"}


def _iges_parameters(text: str) -> List[str]:
    """Split the global section. Strings are written as ``<length>H<text>`` and may hold delimiters."""
    delimiter, terminator = ",", ";"
    values: List[str] = []
    i = 0
    while i < len(text) and len(values) < 30:
        m = re.match(r"\s*(\d{1,5})H", text[i:i + 12])
        if m:
            begin = i + m.end()
            end = begin + int(m.group(1))
            values.append(text[begin:end])
            i = end
        else:
            stops = [p for p in (text.find(delimiter, i), text.find(terminator, i)) if p >= 0]
            end = min(stops) if stops else len(text)
            values.append(text[i:end].strip())
            i = end
        if len(values) == 1 and values[0]:
            delimiter = values[0][0]
        elif len(values) == 2 and values[1]:
            terminator = values[1][0]
        while i < len(text) and text[i] == " ":
            i += 1
        if i < len(text) and text[i] == terminator:
            break
        i += 1
    return values


def read_iges(data: bytes, _limits: AttachmentLimits, _deadline: Deadline) -> Document:
    meta = _metadata("IGES")
    doc = Document(metadata=meta)
    sections: Counter = Counter()
    types: Counter = Counter()
    global_lines: List[str] = []
    for raw in data.splitlines():
        line = raw.decode("latin-1")
        section = line[72:73]
        if section not in "SGDPT" or not section:
            continue
        sections[section] += 1
        if section == "G" and len(global_lines) < 100:
            global_lines.append(line[:72])
        elif section == "D" and sections["D"] % 2 == 1:
            types[line[:8].strip()] += 1
    if not sections["G"]:
        raise ExtractionStop("failed", "corrupt_document")
    params = _iges_parameters("".join(global_lines))

    def param(number: int) -> str:
        return params[number - 1].strip() if len(params) >= number else ""

    unit_flag = param(14)
    meta["units"] = _IGES_UNITS.get(int(unit_flag)) if unit_flag.isdigit() else None
    if meta["units"] is None and param(15):
        meta["units"] = {"MM": "mm", "IN": "inch", "INCH": "inch", "CM": "cm", "M": "m"}.get(param(15).upper())
    meta["entity_count"] = sections["D"] // 2
    meta["solid_count"] = types["186"]
    meta["part_count"] = types["408"] or None  # placed subfigures: only assemblies have them
    if param(3) and not _GENERIC_NAME_RE.match(param(3)):
        doc.part_names = [param(3)]
    meta["version"] = _IGES_VERSIONS.get(param(23))
    if not sections["T"]:
        doc.warn("file_may_be_truncated", partial=True)
    return doc


# ---------------------------------------------------------------------------
# DXF
# ---------------------------------------------------------------------------

_ACAD_VERSIONS = {
    "AC1009": "R12", "AC1012": "R13", "AC1014": "R14", "AC1015": "2000", "AC1018": "2004",
    "AC1021": "2007", "AC1024": "2010", "AC1027": "2013", "AC1032": "2018",
}
_DXF_UNITS = {1: "inch", 2: "foot", 3: "mile", 4: "mm", 5: "cm", 6: "m", 7: "km", 8: "microinch", 9: "mil", 13: "um"}
_DXF_CODEPAGES = {"ANSI_936": "gbk", "ANSI_950": "big5", "ANSI_932": "cp932", "ANSI_949": "cp949",
                  "ANSI_1251": "cp1251", "ANSI_1250": "cp1250"}
_DXF_TEXT_ENTITIES = {"TEXT", "MTEXT", "ATTRIB", "ATTDEF", "DIMENSION"}


def _acad_version(code: str) -> Optional[str]:
    if code in _ACAD_VERSIONS:
        return f"AutoCAD {_ACAD_VERSIONS[code]}"
    return code if re.fullmatch(r"[A-Z0-9.]{3,8}", code) else None


def _dxf_encoding(data: bytes) -> str:
    head = data[: 64 * 1024]
    version = re.search(rb"\$ACADVER\s+1\s+(AC\d{4})", head)
    if version and version.group(1) >= b"AC1021":
        return "utf-8"
    page = re.search(rb"\$DWGCODEPAGE\s+3\s+(\w{1,20})", head)
    return _DXF_CODEPAGES.get(page.group(1).decode("ascii", "replace").upper(), "cp1252") if page else "cp1252"


def _dxf_pairs(data: bytes, encoding: str) -> Iterator[Tuple[int, str]]:
    """Yield (group code, value) pairs."""
    position = 3 if data.startswith(b"\xef\xbb\xbf") else 0
    lines: List[bytes] = []
    while position < len(data):
        end = data.find(b"\n", position)
        end = len(data) if end < 0 else end
        lines.append(data[position:min(end, position + 4_000)])
        position = end + 1
        if len(lines) == 2:
            try:
                code = int(lines[0])
            except ValueError:
                raise ExtractionStop("failed", "corrupt_document") from None
            yield code, lines[1].decode(encoding, errors="replace").strip("\r")
            lines = []


def _dxf_text(raw: str) -> List[str]:
    """Plain lines from TEXT or MTEXT content."""
    text = re.sub(r"\\U\+([0-9A-Fa-f]{4})", lambda m: chr(int(m.group(1), 16)), raw)
    for code, char in (("%%c", "Ø"), ("%%p", "±"), ("%%d", "°"), ("%%u", ""), ("%%o", "")):
        text = text.replace(code, char).replace(code.upper(), char)
    text = re.sub(r"\\[ACcFfHhQTWp][^;\\{}]{0,80};", "", text)  # alignment, color, font, height, ...
    text = re.sub(r"\\S([^;^/#]{0,40})[\^/#]([^;]{0,40});", r"\1/\2", text)  # stacked tolerance or fraction
    text = text.replace("\\P", "\n").replace("\\~", " ")
    text = re.sub(r"\\[LlOoKk]", "", text).replace("{", "").replace("}", "")
    return [line.strip() for line in text.split("\n") if line.strip()]


def read_dxf(data: bytes, limits: AttachmentLimits, deadline: Deadline) -> Document:
    meta = _metadata("DXF")
    doc = Document(metadata=meta)
    if data.startswith(DXF_BINARY_MAGIC):
        meta["format"] = "DXF (binary)"
        doc.warn("binary_dxf_not_read", partial=True)
        return doc
    section = variable = entity = system = ""
    entities: Counter = Counter()
    blocks = 0
    chars = 0
    ended = False
    pending: List[str] = []  # MTEXT stores long text in chunks (group 3) before the last one (group 1)
    for index, (code, value) in enumerate(_dxf_pairs(data, _dxf_encoding(data))):
        if index % 50_000 == 0 and deadline.passed():
            doc.warn("time_limit_reached", partial=True)
            break
        if code == 0:
            entity = value.strip().upper()
            pending = []
            if entity == "ENDSEC":
                section = ""
            elif entity == "EOF":
                ended = True
                break
            elif section == "ENTITIES":
                entities[entity if re.fullmatch(r"[A-Z0-9_]{1,32}", entity) else "OTHER"] += 1
        elif code == 2 and entity == "SECTION" and not section:
            section = value.strip().upper()
        elif section == "HEADER":
            if code == 9:
                variable = value.strip()
            elif variable == "$ACADVER" and code == 1:
                meta["version"] = _acad_version(value.strip())
            elif variable == "$INSUNITS" and code == 70 and value.strip().isdigit():
                meta["units"] = _DXF_UNITS.get(int(value))
            elif variable == "$MEASUREMENT" and code == 70:
                system = "metric" if value.strip() == "1" else "imperial"
        elif section == "BLOCKS" and code == 2 and entity == "BLOCK" and not value.startswith("*"):
            blocks += 1
        is_text = entity in _DXF_TEXT_ENTITIES and section in ("ENTITIES", "BLOCKS")
        if is_text and (code == 1 or (code == 3 and entity == "MTEXT")):
            pending.append(value)
            if code == 1:
                for line in _dxf_text("".join(pending)):
                    if chars + len(line) > limits.max_text_chars:
                        doc.warn("text_truncated", partial=True)
                        break
                    chars += len(line)
                    doc.lines.append(("drawing text", line))
                pending = []
    meta["entity_count"] = sum(n for name, n in entities.items() if name not in ("VERTEX", "SEQEND", "ATTRIB"))
    meta["block_count"] = blocks
    if meta["units"] is None and system:
        meta["unit_system"] = system  # older files only say metric or imperial
    meta["entity_types"] = dict(entities.most_common(12))
    if not ended and doc.status == "ok":
        doc.warn("file_may_be_truncated", partial=True)
    return doc


# ---------------------------------------------------------------------------
# DWG
# ---------------------------------------------------------------------------


def read_dwg(data: bytes, _limits: AttachmentLimits, _deadline: Deadline) -> Document:
    meta = _metadata("DWG")
    meta["version"] = _acad_version(data[:6].decode("ascii", errors="replace").strip("\x00"))
    doc = Document(metadata=meta)
    doc.warn("dwg_version_only", partial=True)
    return doc

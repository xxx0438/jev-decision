"""决策引擎抽象接口与公共工具（Stage 3）。"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from app.schemas.classification import ClassificationResult, MAX_TAXONOMY_OPTIONS

DEFAULT_MAX_DECISION_CHARS = 24000


class DecisionEngineError(RuntimeError):
    """决策引擎执行失败。"""


class DecisionEngineConfigError(DecisionEngineError):
    """决策引擎配置错误（例如超过 255 选项上限或缺少密钥）。"""


@dataclass(frozen=True)
class TaxonomyOption:
    code: str
    label: str
    description: str = ""


@dataclass
class DecisionContext:
    subject: str
    body_text: str
    sender_email: str
    sender_domain: str
    is_free_email: bool
    sender_name: str | None = None
    company_name: str | None = None
    phone: str | None = None
    attachments_meta: list[dict] = field(default_factory=list)
    industry_options: list[TaxonomyOption] = field(default_factory=list)
    product_category_options: list[TaxonomyOption] = field(default_factory=list)


def validate_taxonomy_options(options: list[TaxonomyOption], *, kind: str) -> list[TaxonomyOption]:
    """校验动态类目数量不超过 TypeSafe Jev 单题 255 选项上限。"""
    if len(options) > MAX_TAXONOMY_OPTIONS:
        raise DecisionEngineConfigError(
            f"{kind} active categories ({len(options)}) exceed maximum limit ({MAX_TAXONOMY_OPTIONS})."
        )
    return options


def truncate_for_decision(
    subject: str,
    body_text: str,
    *,
    max_chars: int = DEFAULT_MAX_DECISION_CHARS,
) -> tuple[str, str, bool]:
    """超长正文截断：保留主题 + 正文前段 + 尾部签名区，避免触发 32k token 限制。"""
    clean_subject = (subject or "").strip()[:500]
    clean_body = (body_text or "").strip()
    if len(clean_body) <= max_chars:
        return clean_subject, clean_body, False
    marker = "\n\n...[truncated for decision engine context limit]...\n\n"
    budget = max(200, max_chars - len(marker))
    head_len = int(budget * 0.75)
    tail_len = max(50, budget - head_len)
    truncated_body = clean_body[:head_len].rstrip() + marker + clean_body[-tail_len:].lstrip()
    return clean_subject, truncated_body, True


def match_taxonomy_option(
    text: str,
    options: list[TaxonomyOption],
    default_code: str = "unknown",
) -> tuple[str, float]:
    """按类目 code、label 和 description 关键词在文本中匹配最佳动态类目。"""
    if not options:
        return default_code, 0.5
    lower_text = (text or "").lower()
    allowed_codes = {opt.code for opt in options}
    best_code = default_code if default_code in allowed_codes else options[-1].code
    best_score = 0

    for opt in options:
        if opt.code in {"other", "unknown"}:
            continue
        score = 0
        raw_terms: list[str] = [
            opt.code.replace("_", " "),
            opt.code,
            opt.label,
        ]
        if opt.description:
            raw_terms.extend(re.split(r"[,，;；/、\n]+", opt.description))
        seen: set[str] = set()
        for term in raw_terms:
            t = term.strip().lower()
            if len(t) < 2 or t in seen:
                continue
            seen.add(t)
            if t.isascii() and len(t) <= 4 and re.fullmatch(r"[a-z0-9]+", t):
                if re.search(rf"\b{re.escape(t)}\b", lower_text):
                    score += 3
            elif t in lower_text:
                score += 4 if len(t) >= 5 else 2
        if score > best_score:
            best_score = score
            best_code = opt.code

    if best_score > 0:
        conf = min(0.92, 0.68 + min(best_score, 12) * 0.02)
        return best_code, round(conf, 4)
    return best_code, 0.55


def ensure_allowed_code(code: str, options: list[TaxonomyOption]) -> str:
    allowed = {opt.code for opt in options}
    if code in allowed or code in {"other", "unknown"}:
        return code
    if "other" in allowed:
        return "other"
    return "unknown"


class DecisionEngine(ABC):
    """可替换决策引擎抽象基类。"""

    engine_name: str

    @abstractmethod
    def classify(self, ctx: DecisionContext) -> ClassificationResult:
        raise NotImplementedError

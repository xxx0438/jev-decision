"""Abstract backend interface for Jev decision engines."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class BackendResult:
    decision: Dict[str, Any]
    confidence: float
    reason_codes: List[str]
    model: Optional[str] = None
    fallback_from: Optional[str] = None


class DecisionBackend(ABC):
    """Replaceable decision backend contract."""

    backend_name: str
    mode: str

    @abstractmethod
    def decide(self, scenario: str, payload: Dict[str, Any]) -> BackendResult:
        """Return a structured BackendResult for the given scenario and validated payload."""
        raise NotImplementedError

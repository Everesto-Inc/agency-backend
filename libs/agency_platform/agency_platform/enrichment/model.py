"""What flows through the pipeline."""
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from agency_platform.catalog.facts import SourceKind


@dataclass(frozen=True)
class LookupRequest:
    domain: str
    entity: str
    field: str
    hints: dict[str, str] = field(default_factory=dict)   # e.g. {"make": "Kia", "model": "EV3"}

    def label(self) -> str:
        return " ".join(self.hints.values()) or self.entity.replace("|", " ")


@dataclass(frozen=True)
class Candidate:
    """A value a source proposes, with its proof. page_text = the page it was read from (web), if any."""
    value: Any
    quote: str
    source_kind: SourceKind
    source_name: str
    source_url: str
    retrieved_at: datetime
    unit: str | None = None
    page_text: str | None = None

    def with_value(self, value: Any) -> "Candidate":
        return replace(self, value=value)


@dataclass(frozen=True)
class Verdict:
    ok: bool
    candidate: Candidate
    reason: str = ""

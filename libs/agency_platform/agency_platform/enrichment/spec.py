"""Field specs: per field, how to find, check and approve a value. Loaded from a domain's config (Registry)."""
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from agency_platform.catalog.facts import SourceKind

ValueType = Literal["choice", "int", "number", "money", "text"]
Approval = Literal["auto", "two_sources_agree", "official_or_maker", "never"]


class WebLookup(BaseModel):
    """Search only these sites, read up to max_pages pages, extract value + exact quote."""
    sites: dict[str, SourceKind] = Field(..., min_length=1, description="domain → what kind of source it is")
    search_hint: str = Field("", description="words added to the search, e.g. 'prix' or 'body style'")
    max_pages: int = Field(3, ge=1, le=10)


class FieldSpec(BaseModel):
    description: str = Field(..., description="what the value means — shown to the extracting model")
    type: ValueType
    choices: dict[str, list[str]] = Field(default_factory=dict,
                                          description="choice: canonical value → words that mean it (in quotes)")
    unit: str | None = None
    min: float | None = None
    max: float | None = None
    sources: list[str] = Field(default_factory=list, description="source ids, tried in this order")
    web: WebLookup | None = None
    approval: Approval = "never"
    valid_days: int = Field(..., ge=1, le=3650)

    @model_validator(mode="after")
    def _consistent(self) -> "FieldSpec":
        if self.type == "choice" and not self.choices:
            raise ValueError("a choice field needs choices")
        if self.type == "money" and not self.unit:
            raise ValueError("a money field needs a unit (currency)")
        if not self.sources and self.web is None:
            raise ValueError("a field needs at least one source or a web lookup")
        return self

    def source_order(self) -> list[str]:
        return [*self.sources, *(["web"] if self.web else [])]


class EnrichmentConfig(BaseModel):
    """A domain's enrichment settings (e.g. config/agents/ev_research.yaml → enrichment)."""
    fields: dict[str, FieldSpec] = Field(default_factory=dict)
    batch: int = Field(20, ge=1, le=500, description="queue items per run")
    nightly_entities: int = Field(50, ge=0, le=5000, description="entities queued per night, most asked first")

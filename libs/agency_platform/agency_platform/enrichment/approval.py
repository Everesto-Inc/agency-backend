"""Approval rules (Strategy): is a verified candidate used right away, or does it wait for review?"""
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from agency_platform.catalog.facts import Fact, FactStatus, SourceKind
from agency_platform.enrichment.model import Candidate
from agency_platform.enrichment.spec import Approval


@dataclass(frozen=True)
class Decision:
    status: FactStatus
    promote: list[int] = field(default_factory=list)   # stored facts that this candidate confirms
    why: str = ""


class ApprovalRule(Protocol):
    def decide(self, c: Candidate, stored: Sequence[Fact]) -> Decision: ...


class AutoApprove:
    def decide(self, _c: Candidate, _stored: Sequence[Fact]) -> Decision:
        return Decision(FactStatus.VERIFIED, why="auto")


class NeverAuto:
    def decide(self, _c: Candidate, _stored: Sequence[Fact]) -> Decision:
        return Decision(FactStatus.NEEDS_REVIEW, why="always reviewed")


class OfficialOrMaker:
    def decide(self, c: Candidate, _stored: Sequence[Fact]) -> Decision:
        if c.source_kind in (SourceKind.OFFICIAL, SourceKind.MAKER):
            return Decision(FactStatus.VERIFIED, why=f"{c.source_kind.value} source")
        return Decision(FactStatus.NEEDS_REVIEW, why="not an official or maker source")


class TwoSourcesAgree:
    def decide(self, c: Candidate, stored: Sequence[Fact]) -> Decision:
        same = [f for f in stored if f.value == c.value and f.source_url != c.source_url
                and f.status is not FactStatus.REJECTED]
        if same:
            return Decision(FactStatus.VERIFIED, [f.id for f in same if f.id and f.status is FactStatus.NEEDS_REVIEW],
                            "two sources agree")
        return Decision(FactStatus.NEEDS_REVIEW, why="waiting for a second source")


RULES: dict[Approval, ApprovalRule] = {"auto": AutoApprove(), "never": NeverAuto(),
                                       "official_or_maker": OfficialOrMaker(), "two_sources_agree": TwoSourcesAgree()}

"""The verifier chain (Chain of Responsibility): each check passes a candidate on, or stops it with a reason.

    NormalizeValue      the value has the field's type → canonical form (choice key, int, float…)
    WithinRange         numbers inside the field's min / max
    QuoteSupportsValue  the quote really says that value (a number written in it, a choice's word in it)
    QuoteOnPage         the quote is really on the page it came from (web) — an invented quote fails here

A value no check can tie to its source never reaches the database.
"""
import re
import unicodedata
from collections.abc import Sequence
from typing import Any, Protocol

from agency_platform.enrichment.model import Candidate, Verdict
from agency_platform.enrichment.spec import FieldSpec
from agency_platform.security.grounding import money_appears, number_appears


def fold(text: str) -> str:
    """Pure: lowercase, no accents, single spaces — for comparing words."""
    t = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return " ".join(t.split())


def _has_word(text: str, word: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(fold(word))}(?![a-z0-9])", fold(text)) is not None


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        s = re.sub(r"\s", "", value).replace("€", "").replace("$", "")
        if re.fullmatch(r"\d{1,3}([.,]\d{3})+", s):            # thousands separators, e.g. 32.990 or 32,990
            s = re.sub(r"[.,]", "", s)
        s = s.replace(",", ".")
        try:
            return float(s)
        except ValueError:
            return None
    return None


class Verifier(Protocol):
    def check(self, c: Candidate, spec: FieldSpec) -> Verdict: ...


class NormalizeValue:
    def check(self, c: Candidate, spec: FieldSpec) -> Verdict:
        v = c.value
        if spec.type == "choice":
            key = next((k for k, words in spec.choices.items()
                        if fold(str(v)) in {fold(k), *(fold(w) for w in words)}), None)
            return Verdict(key is not None, c.with_value(key), "" if key else f"'{v}' is not one of the choices")
        if spec.type in ("int", "number", "money"):
            n = _number(v)
            if n is None or (spec.type == "int" and n != int(n)):
                return Verdict(False, c, f"'{v}' is not a {spec.type}")
            return Verdict(True, c.with_value(int(n) if spec.type == "int" else n))
        text = " ".join(str(v or "").split())
        return Verdict(bool(text), c.with_value(text[:300]), "" if text else "empty value")


class WithinRange:
    def check(self, c: Candidate, spec: FieldSpec) -> Verdict:
        if spec.type not in ("int", "number", "money"):
            return Verdict(True, c)
        if (spec.min is not None and c.value < spec.min) or (spec.max is not None and c.value > spec.max):
            return Verdict(False, c, f"{c.value} is outside {spec.min}–{spec.max}")
        return Verdict(True, c)


class QuoteSupportsValue:
    def check(self, c: Candidate, spec: FieldSpec) -> Verdict:
        q = c.quote or ""
        if not q.strip():
            return Verdict(False, c, "no quote")
        if spec.type == "money":
            ok = money_appears(c.value, spec.unit, q) or number_appears(c.value, q)
        elif spec.type in ("int", "number"):
            ok = number_appears(c.value, q)
        elif spec.type == "choice":
            ok = any(_has_word(q, w) for w in [c.value, *spec.choices.get(c.value, [])])
        else:
            ok = _has_word(q, str(c.value))       # a whole word/phrase, never a fragment of another word
        return Verdict(ok, c, "" if ok else "the quote doesn't contain the value")


class QuoteOnPage:
    def check(self, c: Candidate, _spec: FieldSpec) -> Verdict:
        if c.page_text is None:            # structured open data: the quote is built from the record itself
            return Verdict(True, c)
        ok = fold(c.quote) in fold(c.page_text)
        return Verdict(ok, c, "" if ok else "the quote is not on the page")


DEFAULT_CHAIN: tuple[Verifier, ...] = (NormalizeValue(), WithinRange(), QuoteSupportsValue(), QuoteOnPage())


def verify(c: Candidate, spec: FieldSpec, chain: Sequence[Verifier] = DEFAULT_CHAIN) -> Verdict:
    """Run the chain; the first failure stops it. Returns the (normalised) candidate."""
    verdict = Verdict(True, c)
    for v in chain:
        verdict = v.check(verdict.candidate, spec)
        if not verdict.ok:
            return verdict
    return verdict

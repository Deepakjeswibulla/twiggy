"""Dish identity resolution.

The agent must add the dish the user actually asked for - never "whatever came
first in a search". This module scores candidate dishes against the requested
phrase by name and returns one of:

    exact      - the normalised names are identical
    variant    - same dish family (e.g. "Egg Fried Rice" vs "Egg Fried Rice (Combo)")
    ambiguous  - two or more different dishes match about equally well
    none       - nothing is close enough; the caller must ask, not guess

Only an `exact` or `variant` result may be added to a cart.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field

PAREN_RE = re.compile(r"\s*\([^)]*\)\s*")
NOISE_WORDS = {"the", "a", "an", "and", "of", "with", "special", "regular", "large", "combo"}


def normalize_name(name: str) -> str:
    """Lowercase, drop parenthetical variants and punctuation, collapse spaces."""
    text = (name or "").lower()
    text = PAREN_RE.sub(" ", text)
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def tokens(name: str) -> set[str]:
    return {t for t in normalize_name(name).split() if t and t not in NOISE_WORDS}


def similarity(requested: str, candidate: str) -> float:
    """0..1 similarity between a requested phrase and a dish name."""
    a, b = normalize_name(requested), normalize_name(candidate)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    ratio = difflib.SequenceMatcher(None, a, b).ratio()
    ta, tb = tokens(requested), tokens(candidate)
    jaccard = len(ta & tb) / len(ta | tb) if (ta and tb) else 0.0
    contained = 1.0 if (ta and tb and (ta <= tb or tb <= ta)) else 0.0
    return max(ratio, jaccard, contained * 0.9)


@dataclass
class Resolution:
    kind: str                       # exact | variant | ambiguous | none
    best: dict | None = None
    candidates: list[dict] = field(default_factory=list)
    score: float = 0.0

    @property
    def ok(self) -> bool:
        return self.kind in ("exact", "variant") and self.best is not None


def resolve(requested: str, candidates: list[dict], *, threshold: float = 0.72) -> Resolution:
    """Pick the candidate that matches `requested`, or report ambiguity / no match."""
    scored: list[tuple[float, dict]] = []
    for candidate in candidates:
        score = similarity(requested, candidate.get("name", ""))
        scored.append((score, candidate))
    scored.sort(key=lambda pair: -pair[0])

    if not scored or scored[0][0] < threshold:
        return Resolution(kind="none", candidates=[c for _, c in scored[:4]])

    best_score, best = scored[0]
    best_base = normalize_name(best["name"])
    kind = "exact" if normalize_name(requested) == best_base else "variant"

    # a generic word ("paneer", "fried rice") is a family, not a single dish: the
    # best-rated match of that family is a valid answer, not an ambiguity
    requested_tokens, best_tokens = tokens(requested), tokens(best["name"])
    generic = bool(requested_tokens) and requested_tokens < best_tokens
    if generic:
        return Resolution(kind="variant", best=best, candidates=[c for _, c in scored[:4]], score=best_score)

    # two different dish families that match about equally well -> ask
    rivals = [
        c for s, c in scored[1:4]
        if normalize_name(c["name"]) != best_base and s >= threshold and (best_score - s) < 0.08
    ]
    if rivals and kind == "variant":
        return Resolution(kind="ambiguous", best=best, candidates=[best] + rivals, score=best_score)
    return Resolution(kind=kind, best=best, candidates=[c for _, c in scored[:4]], score=best_score)

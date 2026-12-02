"""
d4_domain.py -- D4 domain tagging at runtime, over the compiled D4 vocabulary.

Stage 7 (domain expansion) used a hard-coded list of 8 domains. This module
lets the runtime use the D4 domain data instead: the per-domain vocabulary
compiled in mg8-model-builder (`nych_domain/vocabulary.py`, written to
`icm/MG8PK/lexicons/d4-domain-vocabulary.v1.tsv.gz`, format
"nych-d4-vocabulary/1": 3,141 domains, 141,114 rows).

The vocabulary path is always caller-supplied. This package bundles no
vocabulary and probes no sibling repository paths (same rule as
nych.tote_lookup).

Matching rules are the approved D4 rules (catalog v3.29 / v3.30), ported from
mg8-model-builder `nych_domain/d4.py` at commit bc73b5b so that the two
taggers agree word for word:

- no LLM calls; ranked multi-label evidence;
- a letter-for-letter match is 1.0; a match that differs only by a listed
  suffix ("ing", "ion", "ed", "er"), 1 to 3 letters, is 0.80; 0.75 or lower
  is no match;
- longest phrase first at each position, exact before suffix;
- domains rank by summed confidence, then match count; every tied domain is
  kept; no match at all writes "unresolved domain".

Interpretations made here, flagged in every result (not owner-stated):

- J1 The vocabulary file stands in for the D4 title lexicon. The approved
  seed lexicon (NAICS and O*NET titles, subject TLDs) is not shipped with
  this package; the vocabulary was compiled from the same seed files.
- J2 A parent domain holds the union of its children's terms, so parents and
  children cannot be ranked against each other. Ranking is done per level:
  NAICS sectors first, then, inside the top sector(s), one level down at a
  time, keeping every tie, until no child matched.
- J3 O*NET occupations are ranked separately from NAICS and reported as
  `occupations`; they do not change the NAICS result.
- J4 The tier counts (expert / intermediate / novice) of the matched terms
  are reported, not turned into a competency level.
- J5 No minimum number of matches is required. One everyday word can
  resolve a domain. This has not been measured on real text.
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import io
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

VOCABULARY_FORMAT = "nych-d4-vocabulary/1"
TAGGER_VERSION = "nych-d4-runtime/1"
SUFFIXES = ("ing", "ion", "ed", "er")
EXACT, SUFFIX = 1.0, 0.80
THRESHOLD = 0.75
UNRESOLVED = "unresolved domain"
INTERPRETATIONS = [
    "J1 vocabulary file stands in for the D4 title lexicon",
    "J2 ranked per level: sectors, then down one level at a time, ties kept",
    "J3 O*NET occupations ranked separately",
    "J4 tier counts reported, not turned into competency",
    "J5 no minimum match count; not measured on real text",
]
_COLUMNS = ("domain", "domain_title", "tier", "term")
_WORD = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")
_SECTOR = re.compile(r"^(\d\d)(?:-(\d\d))?$")


def words(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def suffix_match(a: str, b: str) -> bool:
    """True when a and b differ only by a listed suffix, 1-3 letters."""
    if a == b:
        return False
    p = 0
    while p < min(len(a), len(b)) and a[p] == b[p]:
        p += 1
    ok = ("",) + SUFFIXES
    for stem in range(p, 2, -1):
        ra, rb = a[stem:], b[stem:]
        if ra in ok and rb in ok and 1 <= max(len(ra), len(rb)) <= 3:
            return True
    return False


def confidence(text_word: str, term_word: str) -> float:
    if text_word == term_word:
        return EXACT
    return SUFFIX if suffix_match(text_word, term_word) else 0.0


class D4Vocabulary:
    """The compiled D4 vocabulary: term -> [(domain, tier)], domain titles."""

    def __init__(self, entries: dict[str, list[tuple[str, str]]],
                 titles: dict[str, str], sha256: str) -> None:
        self.entries = entries
        self.titles = titles
        self.sha256 = sha256

    @classmethod
    def load(cls, path: str | Path) -> "D4Vocabulary":
        """Read a "nych-d4-vocabulary/1" TSV, gzipped or plain.

        Raises FileNotFoundError when the path is missing and ValueError when
        the header is not the expected one; an unusable vocabulary is never
        silently replaced by the built-in placeholder list."""
        path = Path(path)
        raw = path.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        data = gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw
        reader = csv.DictReader(io.StringIO(data.decode("utf-8")), delimiter="\t")
        if reader.fieldnames is None or any(c not in reader.fieldnames for c in _COLUMNS):
            raise ValueError(
                f"{path} is not a {VOCABULARY_FORMAT} table: "
                f"need columns {', '.join(_COLUMNS)}"
            )
        entries: dict[str, list[tuple[str, str]]] = defaultdict(list)
        titles: dict[str, str] = {}
        for row in reader:
            domain, term = row["domain"].strip(), " ".join(words(row["term"]))
            if not domain or not term:
                continue
            titles.setdefault(domain, row["domain_title"].strip())
            pair = (domain, row["tier"].strip())
            if pair not in entries[term]:
                entries[term].append(pair)
        if not entries:
            raise ValueError(f"{path} has no vocabulary rows")
        return cls(dict(entries), titles, sha)


def _sector_of(code: str, sectors: dict[str, str]) -> str | None:
    """The sector id ("23", "31-33") a NAICS code belongs to, if present."""
    return sectors.get(code[:2])


class D4Tagger:
    def __init__(self, vocabulary: D4Vocabulary) -> None:
        self.vocabulary = vocabulary
        self.by_len: dict[int, dict[tuple, str]] = defaultdict(dict)
        self.by_prefix: dict[tuple, list[str]] = defaultdict(list)
        for term in vocabulary.entries:
            t = tuple(term.split(" "))
            self.by_len[len(t)][t] = term
            self.by_prefix[(t[:-1], len(t), t[-1][:3])].append(term)
        self.max_len = max(self.by_len) if self.by_len else 0
        # NAICS hierarchy from the codes themselves: a sector is "NN" or
        # "NN-MM"; any other code's parent is its longest shorter prefix
        # present in the vocabulary, else its sector.
        self._naics = sorted(d.split(":", 1)[1] for d in vocabulary.titles if d.startswith("naics:"))
        self._two_digit: dict[str, str] = {}
        for code in self._naics:
            m = _SECTOR.match(code)
            if m:
                lo, hi = int(m.group(1)), int(m.group(2) or m.group(1))
                for n in range(lo, hi + 1):
                    self._two_digit[f"{n:02d}"] = code
        known = set(self._naics)
        self.parent: dict[str, str | None] = {}
        for code in self._naics:
            if _SECTOR.match(code):
                self.parent[code] = None
                continue
            parent = None
            for n in range(len(code) - 1, 2, -1):
                if code[:n] in known:
                    parent = code[:n]
                    break
            self.parent[code] = parent or _sector_of(code, self._two_digit)
        self.children: dict[str, list[str]] = defaultdict(list)
        for code, parent in self.parent.items():
            if parent is not None:
                self.children[parent].append(code)

    def matches(self, text: str) -> list[dict[str, Any]]:
        """Longest match first at each position; exact before suffix."""
        ws, out, i = words(text), [], 0
        while i < len(ws):
            hit = None
            for n in range(min(self.max_len, len(ws) - i), 0, -1):
                span = tuple(ws[i:i + n])
                if span in self.by_len[n]:
                    hit = (self.by_len[n][span], EXACT, n)
                    break
                for term in self.by_prefix.get((span[:-1], n, span[-1][:3]), ()):
                    if confidence(span[-1], term.split(" ")[-1]) > THRESHOLD:
                        hit = (term, SUFFIX, n)
                        break
                if hit:
                    break
            if hit:
                term, conf, n = hit
                out.append({"term": term, "text": " ".join(ws[i:i + n]), "confidence": conf,
                            "domains": [d for d, _ in self.vocabulary.entries[term]]})
                i += n
            else:
                i += 1
        return out

    @staticmethod
    def _top(candidates: list[str], score: dict, count: dict) -> list[str]:
        scored = [c for c in candidates if c in score]
        if not scored:
            return []
        ranked = sorted(scored, key=lambda d: (-round(score[d], 6), -count[d], d))
        best = (round(score[ranked[0]], 6), count[ranked[0]])
        return [d for d in ranked if (round(score[d], 6), count[d]) == best]

    def tag(self, text: str) -> dict[str, Any]:
        """Rank D4 domains for a text. Deterministic; see the module docstring."""
        found = self.matches(text)
        score: dict[str, float] = defaultdict(float)
        count: dict[str, int] = defaultdict(int)
        tiers: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        for m in found:
            for domain, tier in self.vocabulary.entries[m["term"]]:
                score[domain] += m["confidence"]
                count[domain] += 1
                tiers[domain][tier] += 1

        def row(d: str) -> dict[str, Any]:
            return {"domain": d, "title": self.vocabulary.titles.get(d, ""),
                    "score": round(score[d], 6), "matches": count[d]}

        base = {"tagger": TAGGER_VERSION, "vocabulary_sha256": self.vocabulary.sha256,
                "interpretations": INTERPRETATIONS, "llm_calls": 0, "matches": found}
        sectors = [f"naics:{c}" for c in self._naics if self.parent[c] is None]
        top = self._top(sectors, score, count)
        occupations = self._top([d for d in score if d.startswith("onet:")], score, count)
        if not top:
            return {**base, "domains": [UNRESOLVED], "resolved": False, "path": [],
                    "ranked_sectors": [], "occupations": [row(d) for d in occupations],
                    "tiers": {}}
        path, level = [], top
        while level:
            path.append([row(d) for d in level])
            below = [f"naics:{c}" for d in level for c in self.children.get(d.split(":", 1)[1], [])]
            level = self._top(below, score, count)
        ranked = sorted((d for d in sectors if d in score),
                        key=lambda d: (-round(score[d], 6), -count[d], d))
        return {**base, "domains": top, "resolved": True,
                "path": path,
                "ranked_sectors": [row(d) for d in ranked],
                "occupations": [row(d) for d in occupations],
                "tiers": {d: dict(sorted(tiers[d].items())) for d in top}}


def load_tagger(path: str | Path) -> D4Tagger:
    return D4Tagger(D4Vocabulary.load(path))

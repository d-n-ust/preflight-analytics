"""The `meta.terms` convention: which business words a metric answers, and when.

A fork is two governed metrics that a bare word can reach. preflight finds forks from the definitions
alone; it cannot know which reading a business wants. That decision belongs with the metrics, so it is
written on them, in the free-form `meta` every semantic layer already carries (MetricFlow and dbt
`config.meta`, older dbt `meta`, Cube `meta`). The definitions stay valid in their own tool, which
ignores `meta`. One shape, in every dialect:

    config:
      meta:
        owner: Finance
        terms:
          - term: marketing spend
            synonyms: [total marketing spend]
            reading: every channel, including partnerships
            when: always                  # always | {for: [Growth, Finance]} | on_request

This module is the only reader of that shape, so the dialect adapters cannot disagree about it.
"""

from __future__ import annotations

from .model import TermClaim

WHENS = ("always", "for", "on_request")


def _words(value) -> tuple[str, ...]:
    if isinstance(value, str):
        value = [value]
    return tuple(w for w in (" ".join(str(v).split()).lower() for v in value or ()) if w)


def meta_of(node: dict) -> dict:
    """The element's `meta`: `config.meta` (MetricFlow, dbt >= 1.10) merged over a top-level `meta`
    (older dbt, Cube). Both forms appear in the wild, sometimes on the same project."""
    top = node.get("meta")
    config = node.get("config")
    cfg = config.get("meta") if isinstance(config, dict) else None
    return {**(top if isinstance(top, dict) else {}), **(cfg if isinstance(cfg, dict) else {})}


def _claim(entry) -> TermClaim | None:
    if isinstance(entry, str):                  # `terms: [revenue]`: a word with no decision yet
        words = _words(entry)
        return TermClaim(term=words[0]) if words else None
    if not isinstance(entry, dict):
        return None
    words = _words(entry.get("term"))
    if not words:
        return None
    when = entry.get("when")
    teams: tuple[str, ...] = ()
    if isinstance(when, dict) and "for" in when:
        teams = tuple(str(t).strip() for t in (when.get("for") or ()) if str(t).strip())
        when = "for"
    elif when is not None:
        when = str(when).strip().lower()
    return TermClaim(term=words[0], synonyms=_words(entry.get("synonyms")),
                     reading=" ".join(str(entry.get("reading") or "").split()), when=when, teams=teams)


def claims_from_meta(meta: dict) -> tuple[TermClaim, ...]:
    """Every term a `meta` block declares. An entry with no term is skipped; an entry with an invalid
    `when` is kept as written, so the resolver can report it rather than guess."""
    entries = meta.get("terms") or ()
    if isinstance(entries, (str, dict)):
        entries = [entries]
    return tuple(c for c in (_claim(e) for e in entries) if c is not None)


def owner_from_meta(meta: dict) -> str | None:
    owner = meta.get("owner")
    if isinstance(owner, dict):                 # dbt's `owner: {name: ..., email: ...}`
        owner = owner.get("name")
    text = str(owner).strip() if owner else ""
    return text or None

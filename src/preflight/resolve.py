"""Whether a fork is settled by its members' `meta.terms`, and what a bare word resolves to.

A finding says two governed metrics can be confused. It cannot say which one a business means; that
decision is declared on the metrics themselves (terms.py). This module reads the declarations back:

  resolve_findings   each metric fork becomes resolved (by rule, or by vocabulary) or unresolved, and
                     two finding types are added: DECLARED_FORK (a word claimed by metrics the
                     structural rules did not pair) and INVALID_TERM (a declaration that cannot be
                     applied: an unknown team, an invalid `when`).
  readings           what a bare question using a word resolves to for one team: one metric, all of
                     them, or ask. The same function an agent calls at question time, so CI and the
                     agent cannot disagree about a decision.

The decision itself is never written down. For a word and a team, the metrics that answer it are those
whose claim says `always`, or `for` a list naming the team; `on_request` never answers a bare word.
One answers: use it. Several: show them all. None: ask. "Both say always" therefore means "show both",
so two declarations cannot contradict each other.

Nothing changes for a project that declares no terms: findings come back exactly as before.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import replace

from .model import Action, Finding, GroundingFact, Item, Outcome, Resolution, TermClaim
from .terms import WHENS

_NOT_EQUAL = re.compile(r"^(\w+)\s*<>\s*'(.*)'$")


def teams_of(facts: Iterable[GroundingFact]) -> tuple[str, ...]:
    """The closed list of teams: every `meta.owner` in the layer, as first written."""
    seen: dict[str, str] = {}
    for f in facts:
        if f.owner:
            seen.setdefault(f.owner.lower(), f.owner)
    return tuple(sorted(seen.values(), key=str.lower))


def _answers(claim: TermClaim, team: str | None) -> bool:
    if claim.when == "always":
        return True
    return claim.when == "for" and team is not None and team.lower() in {t.lower() for t in claim.teams}


def _outcome(team: str | None, members: list[tuple[GroundingFact, TermClaim]]) -> Outcome:
    hits = [(f, c) for f, c in members if _answers(c, team)]
    action: Action = "one" if len(hits) == 1 else "show_all" if hits else "ask"
    shown = hits or members                    # asking offers every reading
    return Outcome(team, action, tuple(f.label for f, _ in shown), tuple(c.reading for _, c in shown))


def suggested_reading(fact: GroundingFact) -> str:
    """A draft `reading` from the metric's filter, for a person to edit: "leaves out channel =
    partnerships", "only status = active". preflight drafts the words; it does not decide them."""
    phrases = []
    for col, kind, payload in fact.scope:
        if kind == "set" and isinstance(payload, frozenset):
            values = sorted(payload)
            phrases.append(f"only {col} = {values[0]}" if len(values) == 1
                           else f"only {col} in ({', '.join(values)})")
        elif (m := _NOT_EQUAL.match(str(payload))) is not None:
            phrases.append(f"leaves out {m.group(1)} = {m.group(2)}")
        else:
            phrases.append(f"only where {payload}")
    return "; ".join(phrases) or "every row the measure counts, no filter"


def _problems(label: str, claim: TermClaim, teams: tuple[str, ...]) -> list[str]:
    if claim.when is None:
        return [f"{label} claims '{claim.term}' but does not say when it answers it"]
    if claim.when not in WHENS:
        return [f"{label} answers '{claim.term}' with when '{claim.when}'; expected always, "
                f"{{for: [teams]}} or on_request"]
    if claim.when == "for":
        if not claim.teams:
            return [f"{label} answers '{claim.term}' for no team"]
        known = {t.lower() for t in teams}
        unknown = [t for t in claim.teams if t.lower() not in known]
        if unknown:
            return [f"{label} answers '{claim.term}' for unknown team {', '.join(map(repr, unknown))} "
                    f"(teams that own a metric: {', '.join(teams) or 'none'})"]
    return []


def _shared_terms(members: list[GroundingFact]) -> list[tuple[str, list[tuple[GroundingFact, TermClaim]]]]:
    """The words two or more members claim, each with the claims that reach it. A term and its
    synonyms reach the same claims, so they are reported once, under the first claim's term."""
    groups: dict[frozenset, tuple[str, list[tuple[GroundingFact, TermClaim]]]] = {}
    words = {w for f in members for c in f.claims for w in c.words}
    for word in sorted(words):
        reach = [(f, c) for f in members for c in f.claims if word in c.words]
        if len({f.id for f, _ in reach}) < 2:
            continue
        key = frozenset((f.id, c.term) for f, c in reach)
        groups.setdefault(key, (reach[0][1].term, reach))
    return sorted(groups.values(), key=lambda g: g[0])


def resolve_members(members: list[GroundingFact], teams: tuple[str, ...]) -> Resolution:
    """The resolution of a fork between these metrics, from their declarations alone."""
    silent = [f.label for f in members if not f.claims]
    shared = _shared_terms(members)
    problems = [f"{label} declares no terms, so nothing says whether it answers the same words"
                for label in silent]
    for _term, reach in shared:
        for f, c in reach:
            problems += _problems(f.label, c, teams)
    lacking = {f.id: f for _, reach in shared for f, c in reach if not c.reading}
    if silent:
        lacking.update({f.id: f for f in members if not f.claims})
    suggestions = tuple((f.label, suggested_reading(f)) for f in lacking.values())
    if problems:
        return Resolution("unresolved", problems=tuple(problems), suggestions=suggestions)
    if not shared:
        return Resolution("resolved", how="vocabulary",
                          terms=tuple(sorted({c.term for f in members for c in f.claims})))
    outcomes = []
    for term, reach in shared:
        named = sorted({t for _, c in reach if c.when == "for" for t in c.teams}, key=str.lower)
        outcomes.append((term, tuple(_outcome(t, reach) for t in [*named, None])))
    return Resolution("resolved", how="rule", terms=tuple(t for t, _ in shared),
                      outcomes=tuple(outcomes), suggestions=suggestions)


def _is_metric(f: GroundingFact) -> bool:
    return f.layer == "semantic" and f.kind == "metric"


def resolve_findings(findings: list[Finding], facts: list[GroundingFact]) -> list[Finding]:
    """Attach a resolution to every metric fork, and add the forks and errors only declarations show.

    A no-op when no fact declares terms, so a project that has not adopted `meta.terms` sees exactly
    the findings it saw before."""
    if not any(f.claims for f in facts):
        return findings
    by_id = {f.id: f for f in facts}
    teams = teams_of(facts)
    out: list[Finding] = []
    paired: set[frozenset[str]] = set()
    examined: set[str] = set()
    for finding in findings:
        members = [by_id[it.id] for it in finding.items if it.id in by_id]
        if not members or len(members) != len(finding.items) or not all(map(_is_metric, members)):
            out.append(finding)                 # not a fork between metrics: judged by danger, as before
            continue
        out.append(replace(finding, resolution=resolve_members(members, teams)))
        paired.add(frozenset(it.id for it in finding.items))
        examined |= {it.id for it in finding.items}

    metrics = [f for f in facts if _is_metric(f) and f.claims]
    for term, reach in _shared_terms(metrics):
        ids = frozenset(f.id for f, _ in reach)
        if any(ids <= group for group in paired):
            continue                            # already one finding: its resolution covers this word
        members = sorted({f.id: f for f, _ in reach}.values(), key=lambda f: f.label)
        examined |= ids
        out.append(Finding(
            "DECLARED_FORK", "medium",
            f"'{term}' is claimed by {', '.join(f.label for f in members)}, which the definitions "
            f"alone do not pair — the declarations are the only evidence of this fork",
            tuple(Item(f.id, f.label, f.layer, f.source) for f in members),
            resolve_members(members, teams)))

    for f in metrics:
        if f.id in examined:
            continue
        problems = [p for c in f.claims for p in _problems(f.label, c, teams)]
        if problems:
            out.append(Finding("INVALID_TERM", "high", problems[0],
                               (Item(f.id, f.label, f.layer, f.source),),
                               Resolution("unresolved", problems=tuple(problems))))
    return out


def readings(facts: Iterable[GroundingFact], word: str, team: str | None = None) -> Outcome | None:
    """What a bare question using `word` resolves to for `team`: one metric, all of them, or ask, with
    each metric's reading for the disclosure or the clarifying question. None when no metric claims
    the word. This is the function an agent calls at question time."""
    w = " ".join(word.split()).lower()
    reach = [(f, c) for f in facts if _is_metric(f) for c in f.claims
             if w in c.words and c.when in WHENS]
    return _outcome(team, reach) if reach else None

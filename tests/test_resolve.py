"""`meta.terms`: parsing the declarations, resolving forks from them, and answering a bare word."""

from preflight import (
    claims_from_meta,
    detect_collisions,
    facts_from_cube_yaml,
    facts_from_metricflow,
    load_metricflow,
    meta_of,
    readings,
)
from preflight.cli import exit_code, format_text
from preflight.model import DetectConfig
from preflight.resolve import suggested_reading

_SPEND = {"name": "spend", "model": "ref('fct_marketing_spend')",
          "entities": [{"name": "spend_row", "type": "primary"}],
          "measures": [{"name": "spend_amount", "agg": "sum", "expr": "spend"}]}


def _spend_metrics(marketing_terms=None, acquisition_terms=None):
    def metric(name, owner, terms, flt=None):
        meta = {"owner": owner, **({"terms": terms} if terms is not None else {})}
        return {"name": name, "type": "simple", "type_params": {"measure": "spend_amount"},
                **({"filter": flt} if flt else {}), "config": {"meta": meta}}
    return [metric("marketing_spend", "Finance", marketing_terms),
            metric("acquisition_spend", "Growth", acquisition_terms,
                   "{{ Dimension('spend_row__channel') }} != 'partnerships'")]


def _findings(metrics, semantic_models=(_SPEND,)):
    return detect_collisions(facts_from_metricflow(list(semantic_models), metrics), gate="lexical",
                             config=DetectConfig(gate=0.0))


def _fork(findings):
    (f,) = [f for f in findings if f.type == "SCOPE_TRAP"]
    return f


# ── the convention ──────────────────────────────────────────────────────────────────────────────
def test_meta_is_read_from_config_meta_and_top_level_meta():
    """MetricFlow and new dbt write `config.meta`; older dbt and Cube write `meta`. Both are read,
    and `config.meta` wins where they overlap."""
    node = {"meta": {"owner": "Old", "x": 1}, "config": {"meta": {"owner": "Finance"}}}
    assert meta_of(node) == {"owner": "Finance", "x": 1}


def test_claims_are_parsed_and_normalised_and_invalid_whens_kept_as_written():
    claims = claims_from_meta({"terms": [
        {"term": "Marketing  Spend", "synonyms": ["Total spend"], "reading": "every channel",
         "when": "always"},
        {"term": "spend", "when": {"for": ["Growth"]}},
        {"term": "budget", "when": "sometimes"},
        "revenue",
        {"synonyms": ["no term"]},
    ]})
    assert [(c.term, c.when, c.teams) for c in claims] == [
        ("marketing spend", "always", ()), ("spend", "for", ("Growth",)),
        ("budget", "sometimes", ()), ("revenue", None, ())]
    assert claims[0].words == ("marketing spend", "total spend")


# ── unchanged without declarations ──────────────────────────────────────────────────────────────
def test_without_any_declaration_findings_are_unchanged():
    f = _fork(_findings(_spend_metrics()))
    assert f.resolution is None and f.fails


# ── resolution ──────────────────────────────────────────────────────────────────────────────────
def test_a_member_that_declares_nothing_leaves_the_fork_unresolved_with_a_drafted_reading():
    f = _fork(_findings(_spend_metrics(marketing_terms=[{"term": "marketing spend", "when": "always"}])))
    assert f.resolution.status == "unresolved" and f.fails
    assert "acquisition_spend declares no terms" in f.resolution.problems[0]
    assert dict(f.resolution.suggestions)["acquisition_spend"] == "leaves out channel = partnerships"


def test_both_answering_always_means_show_both():
    """h_018: "total marketing spend" has two governed readings. Declaring both `always` is not a
    contradiction; it is the decision to show both figures."""
    f = _fork(_findings(_spend_metrics(
        [{"term": "marketing spend", "reading": "every channel", "when": "always"}],
        [{"term": "marketing spend", "reading": "acquisition channels only", "when": "always"}])))
    r = f.resolution
    assert (r.status, r.how, r.terms) == ("resolved", "rule", ("marketing spend",))
    ((term, outcomes),) = r.outcomes
    assert [(o.team, o.action, set(o.metrics)) for o in outcomes] == \
        [(None, "show_all", {"marketing_spend", "acquisition_spend"})]
    assert not f.fails


def test_routing_by_team_and_asking_when_no_team_matches():
    """Each team gets its own team's reading, and anyone else is asked: the shape of a governance
    rule such as "users means Product's definition for Product, Platform's for Platform"."""
    f = _fork(_findings(_spend_metrics(
        [{"term": "marketing spend", "when": {"for": ["Finance"]}}],
        [{"term": "marketing spend", "when": {"for": ["Growth"]}}])))
    ((_, outcomes),) = f.resolution.outcomes
    assert [(o.team, o.action, o.metrics) for o in outcomes] == [
        ("Finance", "one", ("marketing_spend",)), ("Growth", "one", ("acquisition_spend",)),
        (None, "ask", ("acquisition_spend", "marketing_spend"))]     # in the finding's (sorted) order


def test_different_words_resolve_the_fork_by_vocabulary():
    f = _fork(_findings(_spend_metrics([{"term": "marketing spend", "when": "always"}],
                                       [{"term": "acquisition spend", "when": "always"}])))
    assert (f.resolution.status, f.resolution.how) == ("resolved", "vocabulary")


def test_a_synonym_reaches_the_same_claim_as_its_term():
    f = _fork(_findings(_spend_metrics(
        [{"term": "marketing spend", "when": "always"}],
        [{"term": "acquisition spend", "synonyms": ["marketing spend"], "when": "on_request"}])))
    r = f.resolution
    assert r.how == "rule"
    ((_, (anyone,)),) = r.outcomes
    assert (anyone.action, anyone.metrics) == ("one", ("marketing_spend",))


def test_an_unknown_team_or_an_invalid_when_is_unresolved():
    unknown = _fork(_findings(_spend_metrics([{"term": "marketing spend", "when": {"for": ["Finanse"]}}],
                                             [{"term": "marketing spend", "when": "always"}])))
    assert "unknown team 'Finanse'" in unknown.resolution.problems[0]
    invalid = _fork(_findings(_spend_metrics([{"term": "marketing spend", "when": "usually"}],
                                             [{"term": "marketing spend", "when": "always"}])))
    assert "when 'usually'" in invalid.resolution.problems[0]


# ── what only declarations reveal ───────────────────────────────────────────────────────────────
_SUBS = {"name": "subs", "model": "ref('fct_subscriptions')",
         "entities": [{"name": "subscription", "type": "primary"}],
         "measures": [{"name": "mrr_amount", "agg": "sum", "expr": "mrr"},
                      {"name": "booking_amount", "agg": "sum", "expr": "booked"}]}


def test_a_word_claimed_by_metrics_the_definitions_do_not_pair_is_a_declared_fork():
    """"Revenue" meaning MRR or bookings: different measures, so no structural rule pairs them. The
    shared word is the only evidence, and it is enough."""
    metrics = [{"name": "mrr", "type": "simple", "type_params": {"measure": "mrr_amount"},
                "config": {"meta": {"owner": "Finance", "terms": [{"term": "revenue"}]}}},
               {"name": "bookings", "type": "simple", "type_params": {"measure": "booking_amount"},
                "config": {"meta": {"owner": "Sales", "terms": [{"term": "revenue", "when": "always"}]}}}]
    facts = facts_from_metricflow([_SUBS], metrics)
    (declared,) = [f for f in detect_collisions(facts, gate="lexical") if f.type == "DECLARED_FORK"]
    assert {it.label for it in declared.items} == {"mrr", "bookings"}
    assert declared.resolution.status == "unresolved"     # mrr claims revenue without saying when


def test_an_invalid_declaration_outside_any_fork_is_still_reported():
    metrics = [{"name": "mrr", "type": "simple", "type_params": {"measure": "mrr_amount"},
                "config": {"meta": {"owner": "Finance", "terms": [{"term": "mrr", "when": {"for": ["Sales"]}}]}}}]
    (bad,) = detect_collisions(facts_from_metricflow([_SUBS], metrics), gate="lexical")
    assert (bad.type, bad.resolution.status) == ("INVALID_TERM", "unresolved")


# ── the bare word at question time ──────────────────────────────────────────────────────────────
def test_readings_answers_a_bare_word_for_a_team():
    facts = facts_from_metricflow([_SPEND], _spend_metrics(
        [{"term": "marketing spend", "reading": "every channel", "when": "always"}],
        [{"term": "marketing spend", "reading": "acquisition channels only", "when": {"for": ["Growth"]}}]))
    product = readings(facts, "Marketing  spend", team="Product")
    growth = readings(facts, "marketing spend", team="growth")
    assert (product.action, product.metrics, product.readings) == ("one", ("marketing_spend",), ("every channel",))
    assert growth.action == "show_all"
    assert readings(facts, "churn") is None


def test_suggested_reading_describes_the_filter():
    (fact,) = [f for f in facts_from_metricflow([_SPEND], _spend_metrics()) if f.label == "acquisition_spend"]
    assert suggested_reading(fact) == "leaves out channel = partnerships"


# ── failure and report ──────────────────────────────────────────────────────────────────────────
def test_resolved_forks_pass_and_unresolved_ones_fail_whatever_their_danger():
    resolved = _findings(_spend_metrics([{"term": "marketing spend", "when": "always"}],
                                        [{"term": "marketing spend", "when": "always"}]))
    unresolved = _findings(_spend_metrics([{"term": "marketing spend", "when": "always"}]))
    assert exit_code(resolved, "high") == 0
    assert exit_code(unresolved, "high") == 1
    assert exit_code(unresolved, "none") == 0


def test_the_report_groups_by_resolution_and_states_the_decision():
    text = format_text(_findings(_spend_metrics([{"term": "marketing spend", "when": "always"}],
                                                [{"term": "marketing spend", "when": {"for": ["Growth"]}}])))
    assert "(unresolved 0, resolved 1, other 0)" in text
    assert "resolved by rule — 'marketing spend': Growth → show acquisition_spend and marketing_spend; " \
           "anyone else → marketing_spend" in text


# ── the dialects ────────────────────────────────────────────────────────────────────────────────
def test_metricflow_files_are_cited_to_the_metric_line_and_carry_its_terms(tmp_path):
    (tmp_path / "spend.yml").write_text("""\
semantic_models:
  - name: spend
    model: ref('fct_marketing_spend')
    entities: [{name: spend_row, type: primary}]
    measures: [{name: spend_amount, agg: sum, expr: spend}]
metrics:
  - name: marketing_spend
    type: simple
    type_params: {measure: spend_amount}
    config:
      meta:
        owner: Finance
        terms: [{term: marketing spend, when: always}]
""")
    (fact,) = [f for f in load_metricflow(tmp_path) if f.label == "marketing_spend"]
    assert fact.source is not None and fact.source.line == 7
    assert (fact.owner, [c.term for c in fact.claims]) == ("Finance", ["marketing spend"])


def test_cube_measures_carry_their_meta_terms():
    doc = {"cubes": [{"name": "spend", "sql_table": "fct_marketing_spend", "measures": [
        {"name": "marketing_spend", "type": "sum", "sql": "spend",
         "meta": {"owner": "Finance", "terms": [{"term": "marketing spend", "when": "always"}]}}]}]}
    (fact,) = facts_from_cube_yaml(doc)
    assert (fact.owner, fact.claims[0].when) == ("Finance", "always")


# ── an unreadable file fails the scan instead of disappearing from it ──────────────────────────────
def test_an_unparseable_metricflow_file_fails_loudly_instead_of_reporting_zero_findings(tmp_path, capsys):
    """A `reading` containing ": " broke the YAML once, and the scan reported 0 findings."""
    import pytest

    from preflight import UnreadableArtifact
    from preflight.cli import main
    (tmp_path / "metrics.yml").write_text("metrics:\n  - name: x\n    reading: real customers: staff excluded\n")
    with pytest.raises(UnreadableArtifact):
        load_metricflow(tmp_path)
    assert main(["scan", str(tmp_path), "--dialect", "metricflow"]) == 2
    assert "cannot read" in capsys.readouterr().err

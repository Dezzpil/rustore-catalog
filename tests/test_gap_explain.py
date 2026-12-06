"""Чистые тесты объяснения: без БД, HTTP, runner и ручных решений по умолчанию."""

from copy import deepcopy
from inspect import signature

import pytest

from rustore_catalog.gap.explain import explain


def claim(value, status="confirmed", evidence=None):
    return {"value": value, "status": status,
            "evidence": [{"observation_id": 11, "quote": "проверено", "source": "manual"}]
            if evidence is None else evidence}


def profile():
    return {"taxonomy_version": "mechanics-1", "primary_mechanic": claim("tile_match"),
            "core_loop": claim("собирать комбинации и решать уровни"),
            "progression": claim("уровни"), "session_goal": claim("решить уровень"),
            "offline": claim(True), "multiplayer": claim(False), "languages": claim(["ru"]),
            "controls": claim("mouse"), "theme": claim("камни"),
            "availability_issue": claim(None, "unknown", [])}


def link(package="rs.one", relation="direct_analog", state="confirmed", *, verified=True,
         aggregator=None, source_known=True):
    return {"rustore_package": package, "relation": relation, "effective_state": state,
            "needs_recheck": state == "needs_recheck",
            "human_verdict": state if state in {"confirmed", "rejected", "unsure"} else None,
            "decision_id": 21 if state in {"confirmed", "rejected", "unsure"} else None,
            "observation_id": 31, "evidence": {
                "comparison": {"shared_mechanic": True, "shared_loop": True, "shared_theme": True,
                               "differences": [], "unknowns": []},
                "profile": profile(), "card_verified": verified,
                "aggregator_source": aggregator, "source_known": source_known, "rs_name": "Одинаковое имя",
                "provenance": {"url": "https://example.invalid/card", "fetched_at": "2026-12-01"}}}


def search():
    return {"complete": True, "state": "found",
            "queries": [{"query": "собирать комбинации", "pages_viewed": 2, "total_pages": 2,
                         "observation_ids": [41, 42], "error": None}],
            "limits": {"query_budget": 20, "search_pages": 2, "card_budget": 40},
            "unknowns": [], "reviewed_candidates": 3}


def exact():
    return {"absence_state": "not_found_by_search", "queries": [
        {"query": "Original game", "pages_viewed": 1, "total_pages": 1, "error": None}],
        "limits": {"search_pages": 1, "queries_per_candidate": 3, "rs_cards": 20},
        "accepted": [], "unknowns": []}


def run(links=(), **kwargs):
    inputs = {"profile": profile(), "links": list(links), "search": search(), "exact": exact(),
              "rules": {"few_analogs_max": 2}}
    inputs.update(kwargs)
    return explain(**inputs)


def difference(field="offline", left=True, right=False):
    row = link()
    row["evidence"]["profile"][field] = claim(right)
    row["evidence"]["comparison"]["differences"] = [
        {"field": field, "left": left, "right": right,
         "evidence": [{"observation_id": 31, "quote": "функция проверена"}]}]
    return row


def test_public_signature_and_result_contract():
    sig = signature(explain)
    assert list(sig.parameters) == ["profile", "links", "search", "exact", "rules", "identities"]
    assert sig.parameters["identities"].default == ()
    assert all(sig.parameters[name].kind.name == "KEYWORD_ONLY" for name in list(sig.parameters)[1:])
    result = run()
    assert set(result) == {"gap_flags", "reasons", "unknowns", "supply", "findings",
                           "why_player_chooses", "acquisition_hypothesis", "search"}
    assert set(result["supply"]) == {"confirmed_products", "confirmed_cards", "pending_candidates",
                                     "aggregator_cards", "non_aggregator_cards", "unknown_source_cards"}
    assert result["why_player_chooses"] is None
    assert result["acquisition_hypothesis"] is None
    assert result["gap_flags"] == ["no_exact_match", "few_direct_analogs"]
    for item in result["findings"]:
        assert set(item) == {"kind", "observation", "basis", "possible_difference", "risk", "next_experiment"}
        assert item["basis"] and all(isinstance(b, dict) for b in item["basis"])
        assert all(isinstance(item[k], str) and item[k] for k in set(item) - {"basis"})
    assert "score" not in result
    assert "temporal_lag" not in result["gap_flags"]


@pytest.mark.parametrize("field", ["primary_mechanic", "core_loop"])
@pytest.mark.parametrize("status", ["unknown", "inferred"])
def test_low_supply_requires_both_profile_claims_confirmed(field, status):
    candidate = profile()
    candidate[field]["status"] = status
    result = run(profile=candidate)
    assert "few_direct_analogs" not in result["gap_flags"]
    assert any("механика и игровой цикл" in item for item in result["unknowns"])


@pytest.mark.parametrize("field", ["primary_mechanic", "core_loop"])
@pytest.mark.parametrize("value", [None, "", "   ", [], {}])
def test_confirmed_but_empty_profile_claim_is_not_ready(field, value):
    candidate = profile()
    candidate[field]["value"] = value
    assert "few_direct_analogs" not in run(profile=candidate)["gap_flags"]


def test_missing_profile_is_insufficient_not_an_invented_niche():
    result = run(profile={}, exact=None, search={"complete": False})
    assert result["gap_flags"] == []
    assert result["reasons"] == ["недостаточно данных"]
    assert result["unknowns"]


@pytest.mark.parametrize("patch", [
    {"complete": False}, {"state": "check_limited"}, {"state": "not_found_in_local"},
    {"queries": []}, {"error": "429"}, {"unknowns": ["не просмотрен жанр"]},
    {"limits": {"rs_cards_exhausted": True}}, {"limits": {"truncated": True}},
    {"limits": {"query_budget_exhausted": True}}, {"local": {"complete": False}},
    {"unresolved": [{"package_name": "rs.not_checked"}]},
    {"queries": [{"query": "loop", "pages_viewed": 1, "total_pages": 2}]},
    {"queries": [{"query": "loop", "pages_viewed": 1, "total_pages": None}]},
    {"queries": [{"query": "loop", "pages_viewed": 0, "total_pages": 0}]},
    {"queries": [{"query": "loop", "pages_viewed": 1, "total_pages": 1, "error": "429"}]},
    {"queries": [{"query": "loop", "complete": False}]},
])
def test_low_supply_requires_complete_search_even_with_high_review_count(patch):
    journal = search()
    journal.update(patch, reviewed_candidates=1000)
    result = run(search=journal)
    assert "few_direct_analogs" not in result["gap_flags"]
    assert result["unknowns"]
    assert result["search"] == journal


def test_declared_budgets_and_complete_string_query_log_are_not_exhaustion():
    journal = search()
    journal["queries"] = ["механика ru", "mechanic en"]
    journal["limits"]["rs_cards_exhausted"] = False
    assert "few_direct_analogs" in run(search=journal)["gap_flags"]


@pytest.mark.parametrize("relation", ["direct_analog", "related", "same_package", "other_build", "possible_match"])
@pytest.mark.parametrize("state", ["proposed", "unsure", "needs_recheck"])
def test_all_unsettled_candidates_block_low_supply(relation, state):
    result = run([link(relation=relation, state=state)])
    assert result["supply"]["pending_candidates"] == 1
    assert result["supply"]["confirmed_products"] == 0
    assert "few_direct_analogs" not in result["gap_flags"]
    if relation in {"same_package", "other_build", "possible_match"}:
        assert "no_exact_match" not in result["gap_flags"]


@pytest.mark.parametrize("state", ["confirmed", "rejected"])
def test_needs_recheck_invalidates_previous_decision(state):
    row = link(state=state)
    row["needs_recheck"] = True
    result = run([row])
    assert result["supply"]["confirmed_cards"] == 0
    assert result["supply"]["pending_candidates"] == 1
    assert "few_direct_analogs" not in result["gap_flags"]


@pytest.mark.parametrize("patch", [{"human_verdict": None}, {"decision_id": None},
                                  {"effective_state": "proposed"}])
def test_no_auto_confirmation_from_comparison_or_effective_state_alone(patch):
    row = link()
    row.update(patch, confidence="high")
    result = run([row])
    assert result["supply"]["confirmed_products"] == 0
    assert result["supply"]["pending_candidates"] == 1
    assert "few_direct_analogs" not in result["gap_flags"]


@pytest.mark.parametrize("verified", [False, None])
def test_unverified_card_never_counts_as_confirmed_product(verified):
    result = run([link(verified=verified)])
    assert result["supply"]["confirmed_products"] == 0
    assert result["supply"]["confirmed_cards"] == 0
    assert result["supply"]["pending_candidates"] == 1
    assert "few_direct_analogs" not in result["gap_flags"]


def test_local_analog_without_card_verification_is_pending():
    row = link()
    del row["evidence"]["card_verified"]
    row["evidence"]["local"] = True
    assert run([row])["supply"]["pending_candidates"] == 1


def test_supply_counts_direct_analogs_separately_from_exact_and_related():
    rows = [link("rs.direct"), link("rs.exact", "same_package", aggregator="Google Play"),
            link("rs.build", "other_build"), link("rs.match", "possible_match"), link("rs.related", "related")]
    rows[-1]["evidence"]["comparison"].update(shared_mechanic=False, shared_loop=False)
    result = run(rows)
    assert result["supply"] == {"confirmed_products": 1, "confirmed_cards": 1, "pending_candidates": 0,
                                 "aggregator_cards": 0, "non_aggregator_cards": 1, "unknown_source_cards": 0}


def test_direct_card_source_counts_do_not_assume_unknown_is_native():
    rows = [link("rs.a", aggregator="Google Play"), link("rs.b"),
            link("rs.c", source_known=False), link("rs.d", aggregator="Google Play", source_known=False)]
    result = run(rows)
    assert result["supply"] == {"confirmed_products": 4, "confirmed_cards": 4, "pending_candidates": 0,
                                 "aggregator_cards": 1, "non_aggregator_cards": 1, "unknown_source_cards": 2}
    assert "only_aggregator" not in result["gap_flags"]
    assert result["unknowns"]


def test_cards_with_equal_names_remain_distinct_products_and_duplicate_rows_do_not_count_twice():
    rows = [link("rs.a"), link("rs.b"), link("rs.c")]
    result = run(rows + [deepcopy(rows[0])])
    assert result["supply"]["confirmed_products"] == 3
    assert result["supply"]["confirmed_cards"] == 3
    assert "few_direct_analogs" not in result["gap_flags"]


def test_manual_identity_is_transitive_and_basis_preserves_decisions():
    identities = [{"left": "rs.a", "right": "rs.bridge", "verdict": "confirmed", "decision_id": 101},
                  {"left": "rs.bridge", "right": "rs.b", "verdict": "confirmed", "decision_id": 102},
                  {"left": "rs.b", "right": "rs.c", "verdict": "confirmed", "decision_id": 103}]
    result = run([link("rs.a"), link("rs.b"), link("rs.c")], identities=identities)
    assert result["supply"]["confirmed_cards"] == 3
    assert result["supply"]["confirmed_products"] == 1
    finding = next(item for item in result["findings"] if item["kind"] == "few_direct_analogs")
    assert finding["basis"][0]["identities"] == identities


@pytest.mark.parametrize("verdict", ["proposed", "rejected", "unsure", "needs_recheck"])
def test_identity_is_never_guessed_or_merged_from_unconfirmed_verdict(verdict):
    result = run([link("rs.a"), link("rs.b")], identities=[
        {"left": "rs.a", "right": "rs.b", "verdict": verdict, "decision_id": 101}])
    assert result["supply"]["confirmed_products"] == 2


def test_changed_identity_decision_removes_old_union_and_orientation_does_not_matter():
    identities = [{"left": "rs.a", "right": "rs.b", "verdict": "confirmed", "decision_id": 101},
                  {"left": "rs.b", "right": "rs.a", "verdict": "rejected", "decision_id": 102}]
    for entries in (identities, list(reversed(identities))):
        assert run([link("rs.a"), link("rs.b")], identities=entries)["supply"]["confirmed_products"] == 2


def test_identity_without_manual_decision_id_is_not_confirmed():
    result = run([link("rs.a"), link("rs.b")], identities=[
        {"left": "rs.a", "right": "rs.b", "verdict": "confirmed"}])
    assert result["supply"]["confirmed_products"] == 2


@pytest.mark.parametrize("limit", [None, -1, True, 2.5, "2"])
def test_invalid_low_supply_rule_does_not_create_flag(limit):
    result = run(rules={"few_analogs_max": limit})
    assert "few_direct_analogs" not in result["gap_flags"]
    assert any("few_analogs_max" in item for item in result["unknowns"])


def test_low_supply_rule_uses_inclusive_threshold_and_respects_zero():
    assert "few_direct_analogs" in run([link("rs.a"), link("rs.b")])["gap_flags"]
    assert "few_direct_analogs" not in run([link("rs.a"), link("rs.b"), link("rs.c")])["gap_flags"]
    assert "few_direct_analogs" in run(rules={"few_analogs_max": 0})["gap_flags"]
    assert "few_direct_analogs" not in run([link()], rules={"few_analogs_max": 0})["gap_flags"]


@pytest.mark.parametrize("relation", ["same_package", "other_build", "possible_match", "direct_analog", "related"])
def test_rejected_links_do_not_count_or_block_search_conclusions(relation):
    row = difference()
    row.update(relation=relation, effective_state="rejected", human_verdict="rejected")
    row["evidence"]["profile"]["availability_issue"] = claim("воспроизводимый сбой запуска")
    result = run([row])
    assert result["supply"]["confirmed_products"] == 0
    assert result["supply"]["pending_candidates"] == 0
    assert result["gap_flags"] == ["no_exact_match", "few_direct_analogs"]


def test_changed_link_decision_is_used_on_every_call_without_cached_confirmation():
    row = link()
    assert run([row])["supply"]["confirmed_products"] == 1
    row.update(human_verdict="rejected", effective_state="rejected", decision_id=22)
    assert run([row])["supply"]["confirmed_products"] == 0
    row.update(human_verdict="unsure", effective_state="unsure", decision_id=23)
    assert run([row])["supply"]["pending_candidates"] == 1


@pytest.mark.parametrize("patch", [
    {"absence_state": "check_limited"}, {"absence_state": "not_found_in_local"},
    {"absence_state": "unknown"}, {"queries": []}, {"queries": ["название"]},
    {"limits": {"rs_cards_exhausted": True}}, {"limits": {"search_truncated": True}},
    {"error": "429"}, {"unknowns": ["карточка по пакету не проверена"]},
    {"queries": [{"query": "title", "pages_viewed": 1, "total_pages": 2}]},
    {"queries": [{"query": "title", "pages_viewed": 1, "total_pages": None}]},
    {"queries": [{"query": "title", "pages_viewed": 0, "total_pages": 0}]},
    {"queries": [{"query": "title", "pages_viewed": 1, "total_pages": 1, "error": "429"}]},
    {"queries": [{"query": "title", "pages_viewed": 1, "total_pages": 1, "complete": False}]},
    {"steps": [{"step": "package", "result": {"found": False, "error": "429"}}]},
    {"steps": [{"step": "local", "found": True}]},
    {"steps": [{"step": "package", "result": {"found": True}}]},
    {"accepted": [{"relation": "possible_match"}]},
    {"absence_state": "found"},
])
def test_no_exact_requires_a_real_finished_search_not_only_absence_state(patch):
    journal = exact()
    journal.update(patch)
    result = run(exact=journal)
    assert "no_exact_match" not in result["gap_flags"]
    assert result["unknowns"]


def test_successful_zero_result_page_is_a_completed_search():
    journal = exact()
    journal["queries"][0]["total_pages"] = 0
    assert "no_exact_match" in run(exact=journal)["gap_flags"]


def test_installation_unknown_does_not_invalidate_completed_card_search():
    journal = exact()
    journal["unknowns"] = ["установка и запуск не проверялись"]
    result = run(exact=journal)
    assert "no_exact_match" in result["gap_flags"]
    assert journal["unknowns"][0] in result["unknowns"]


def test_missing_exact_journal_is_not_absence():
    assert "no_exact_match" not in run(exact=None)["gap_flags"]


def test_exact_and_analog_search_completion_are_independent():
    journal = exact()
    journal["absence_state"] = "check_limited"
    result = run(exact=journal)
    assert "few_direct_analogs" in result["gap_flags"]
    assert "no_exact_match" not in result["gap_flags"]
    journal = search()
    journal["complete"] = False
    result = run(search=journal)
    assert "no_exact_match" in result["gap_flags"]
    assert "few_direct_analogs" not in result["gap_flags"]


def test_accepted_exact_without_current_link_still_blocks_both_absence_and_low_supply():
    journal = exact()
    journal["accepted"] = [{"package_name": "rs.possible", "relation": "possible_match",
                            "card_verified": True, "aggregator_source": "Google Play"}]
    result = run(exact=journal)
    assert "no_exact_match" not in result["gap_flags"]
    assert "few_direct_analogs" not in result["gap_flags"]
    assert "only_aggregator" not in result["gap_flags"]
    assert result["supply"]["pending_candidates"] == 1


def test_current_rejection_overrides_old_accepted_exact_and_found_state():
    journal = exact()
    journal.update(absence_state="found", gp_app_id="rs.one",
                   accepted=[{"package_name": "rs.one", "relation": "same_package", "check": "package"}],
                   steps=[{"step": "package", "result": {"found": True, "package_name": "rs.one"}}],
                   unknowns=["совпадение по названию требует подтверждения человеком"])
    row = link(relation="same_package", state="rejected")
    result = run([row], exact=journal)
    assert "no_exact_match" in result["gap_flags"]
    assert result["supply"]["pending_candidates"] == 0
    assert "совпадение по названию требует подтверждения человеком" not in result["unknowns"]
    row["needs_recheck"] = True
    result = run([row], exact=journal)
    assert "no_exact_match" not in result["gap_flags"]
    assert "few_direct_analogs" not in result["gap_flags"]


def test_exact_candidate_reclassified_as_analog_is_not_counted_twice():
    journal = exact()
    journal["accepted"] = [{"package_name": "rs.one", "relation": "possible_match"}]
    result = run([link()], exact=journal)
    assert result["supply"]["confirmed_cards"] == 1
    assert result["supply"]["pending_candidates"] == 0
    assert "no_exact_match" in result["gap_flags"]


@pytest.mark.parametrize("state", ["proposed", "unsure", "needs_recheck"])
def test_automatic_reclassification_does_not_dismiss_previous_exact_candidate(state):
    journal = exact()
    journal["accepted"] = [{"package_name": "rs.one", "relation": "possible_match"}]
    result = run([link(state=state)], exact=journal)
    assert "no_exact_match" not in result["gap_flags"]
    assert "few_direct_analogs" not in result["gap_flags"]
    rows = [link(state=state), link("rs.aggregator", "same_package", aggregator="Google Play")]
    assert "only_aggregator" not in run(rows, exact=journal)["gap_flags"]


def test_manual_reclassification_resolves_found_package_step():
    journal = exact()
    journal.update(absence_state="found", gp_app_id="rs.one",
                   accepted=[{"package_name": "rs.one", "relation": "same_package"}],
                   steps=[{"step": "package", "result": {"found": True, "package_name": "rs.one"}}])
    assert "no_exact_match" in run([link()], exact=journal)["gap_flags"]


@pytest.mark.parametrize("patch", [
    {"accepted": [{"relation": "possible_match"}]},
    {"unknowns": ["совпадение по названию требует подтверждения человеком"]},
])
def test_unidentified_exact_candidates_cannot_create_any_shortage(patch):
    journal = exact()
    journal.update(patch)
    result = run(exact=journal)
    assert "no_exact_match" not in result["gap_flags"]
    assert "few_direct_analogs" not in result["gap_flags"]
    assert result["unknowns"]


def test_unknown_exact_source_is_reported_instead_of_assuming_native_publication():
    result = run([link(relation="same_package", source_known=False)])
    assert "only_aggregator" not in result["gap_flags"]
    assert "источник части найденных точных карточек неизвестен" in result["unknowns"]


def test_legacy_package_check_is_a_real_card_but_not_a_manual_identity_decision():
    row = link(relation="same_package", state="proposed", aggregator="Google Play")
    row["evidence"] = {"check": "package", "local": True, "aggregator_source": "Google Play"}
    result = run([row])
    assert "only_aggregator" in result["gap_flags"]
    assert "no_exact_match" not in result["gap_flags"]
    assert result["supply"]["confirmed_products"] == 0
    assert result["supply"]["pending_candidates"] == 1
    assert row["effective_state"] == "proposed" and row["decision_id"] is None


def test_only_aggregator_can_use_observed_package_in_saved_journal():
    journal = exact()
    journal.update(absence_state="found", accepted=[
        {"package_name": "rs.one", "relation": "same_package", "check": "package",
         "aggregator_source": "Google Play", "local": False}])
    result = run(exact=journal)
    assert "only_aggregator" in result["gap_flags"]
    assert "no_exact_match" not in result["gap_flags"]


@pytest.mark.parametrize("relation", ["same_package", "other_build", "possible_match"])
def test_only_aggregator_for_confirmed_verified_exact_cards(relation):
    row = link(relation=relation, aggregator="Google Play")
    result = run([row])
    assert "only_aggregator" in result["gap_flags"]
    item = next(item for item in result["findings"] if item["kind"] == "only_aggregator")
    assert item["basis"] == [row]
    assert "не означает отсутствие работающей игры" in item["risk"]


@pytest.mark.parametrize("patch", [
    {"aggregator_source": None}, {"aggregator_source": ""}, {"aggregator_source": "   "},
    {"source_known": False}, {"card_verified": False}, {"card_verified": None},
])
def test_only_aggregator_is_not_inferred_from_missing_source_or_unverified_card(patch):
    row = link(relation="same_package", aggregator="Google Play")
    row["evidence"].update(patch, check="package")
    assert "only_aggregator" not in run([row])["gap_flags"]


@pytest.mark.parametrize("other", [
    link("rs.native", "same_package"),
    link("rs.unknown", "same_package", source_known=False),
    link("rs.possible", "possible_match", "proposed", aggregator="Google Play"),
    link("rs.unverified", "same_package", verified=False, aggregator="Google Play"),
    link("rs.stale", "same_package", "needs_recheck", aggregator="Google Play"),
])
def test_only_aggregator_requires_all_nonrejected_exact_candidates_resolved_and_aggregator(other):
    rows = [link("rs.aggregator", "same_package", aggregator="Google Play"), deepcopy(other)]
    assert "only_aggregator" not in run(rows)["gap_flags"]


def test_rejected_native_exact_does_not_hide_observed_aggregator_card():
    rows = [link("rs.aggregator", "same_package", aggregator="Google Play"),
            link("rs.native", "same_package", "rejected")]
    assert "only_aggregator" in run(rows)["gap_flags"]
    assert "only_aggregator" not in run([link(relation="same_package", state="rejected", aggregator="Google Play")])["gap_flags"]


def test_functional_difference_uses_actual_confirmed_claims_including_false_and_keeps_evidence():
    row = difference()
    result = run([row])
    assert "functional_difference" in result["gap_flags"]
    item = next(item for item in result["findings"] if item["kind"] == "functional_difference")
    basis = item["basis"][0]
    assert basis["left"] == profile()["offline"]
    assert basis["right"] == row["evidence"]["profile"]["offline"]
    assert basis["right"]["value"] is False
    assert basis["link"] == row
    assert basis["difference"] == row["evidence"]["comparison"]["differences"][0]


@pytest.mark.parametrize("side", ["left", "right"])
@pytest.mark.parametrize("patch", [
    {"status": "unknown"}, {"status": "inferred"}, {"value": None}, {"value": ""},
    {"evidence": []}, {"evidence": [{}]}, {"evidence": ["не доказательство"]},
])
def test_functional_difference_cannot_trust_ready_comparison_when_claims_are_unknown(side, patch):
    candidate, row = profile(), difference()
    target = candidate if side == "left" else row["evidence"]["profile"]
    target["offline"].update(patch)
    result = run([row], profile=candidate)
    assert "functional_difference" not in result["gap_flags"]
    assert any("различие" in item for item in result["unknowns"])


@pytest.mark.parametrize("field", ["theme", "rating", "updated_at", "availability_issue", "unapproved_field"])
def test_theme_rating_age_and_unknown_fields_are_not_functional_differences(field):
    candidate, row = profile(), difference(field, "old", "new")
    candidate[field] = claim("old")
    result = run([row], profile=candidate)
    assert "functional_difference" not in result["gap_flags"]
    assert "temporal_lag" not in result["gap_flags"]


def test_functional_difference_is_never_synthesized_without_explicit_comparison():
    row = link()
    row["evidence"]["profile"]["offline"] = claim(False)
    assert "functional_difference" not in run([row])["gap_flags"]


@pytest.mark.parametrize("patch", [{"left": False}, {"right": True}, {"left": None}])
def test_stale_comparison_values_do_not_override_current_claims(patch):
    row = difference()
    row["evidence"]["comparison"]["differences"][0].update(patch)
    assert "functional_difference" not in run([row])["gap_flags"]


@pytest.mark.parametrize("field", ["offline", "languages"])
def test_equal_claims_cannot_be_presented_as_functional_difference(field):
    value = profile()[field]["value"]
    assert "functional_difference" not in run([difference(field, value, value)])["gap_flags"]


@pytest.mark.parametrize("state", ["rejected", "needs_recheck"])
def test_invalidated_links_do_not_produce_functional_difference(state):
    row = difference()
    row.update(effective_state=state, human_verdict=state)
    assert "functional_difference" not in run([row])["gap_flags"]


def test_unverified_card_cannot_supply_functional_difference():
    row = difference()
    row["evidence"]["card_verified"] = False
    assert "functional_difference" not in run([row])["gap_flags"]


@pytest.mark.parametrize("where", ["candidate", "rustore"])
def test_availability_issue_requires_specific_confirmed_claim_and_preserves_provenance(where):
    candidate, row = profile(), link()
    target = candidate if where == "candidate" else row["evidence"]["profile"]
    target["availability_issue"] = claim("сбой запуска версии 2 в зафиксированном регионе", evidence=[
        {"observation_id": 91, "steps": ["запустить версию 2"], "actual": "сбой", "region": "RU"}])
    result = run([row], profile=candidate)
    assert "availability_issue" in result["gap_flags"]
    item = next(item for item in result["findings"] if item["kind"] == "availability_issue")
    assert item["basis"][0]["claim"] == target["availability_issue"]


@pytest.mark.parametrize("patch", [{"status": "inferred"}, {"status": "unknown"}, {"evidence": []},
                                  {"value": None}, {"value": False}, {"value": ""}])
def test_unsubstantiated_or_negative_availability_claim_is_not_a_gap(patch):
    candidate = profile()
    candidate["availability_issue"] = claim("проблема")
    candidate["availability_issue"].update(patch)
    assert "availability_issue" not in run(profile=candidate)["gap_flags"]


def test_rating_age_aggregator_and_unavailable_location_do_not_confirm_availability():
    row = link(relation="same_package", aggregator="Google Play")
    row["evidence"].update(rating=1.1, updated_at="2010-01-01", unavailable_location=True)
    result = run([row])
    assert "availability_issue" not in result["gap_flags"]
    assert "temporal_lag" not in result["gap_flags"]


def test_no_convincing_gap_default_when_everything_needed_is_known():
    rows = [link("rs.a"), link("rs.b"), link("rs.c"), link("rs.exact", "same_package")]
    journal = exact()
    journal.update(absence_state="found", accepted=[{"package_name": "rs.exact", "relation": "same_package"}])
    result = run(rows, exact=journal)
    assert result["gap_flags"] == [] and result["findings"] == [] and result["unknowns"] == []
    assert result["reasons"] == ["убедительного гэпа не найдено"]


def test_explanation_is_deterministic_does_not_mutate_inputs_or_leak_mutable_output():
    candidate, rows, journal, exact_journal, rules = profile(), [difference()], search(), exact(), {"few_analogs_max": 2}
    identities = [{"left": "rs.one", "right": "rs.other", "verdict": "confirmed", "decision_id": 51}]
    inputs = {"profile": candidate, "links": rows, "search": journal, "exact": exact_journal,
              "rules": rules, "identities": identities}
    before = deepcopy(inputs)
    first = explain(**inputs)
    assert first == explain(**inputs)
    assert inputs == before
    first["search"]["queries"].clear()
    for item in first["findings"]:
        item["basis"][0].clear()
    assert inputs == before


def test_independent_flags_do_not_create_player_choice_or_acquisition_hypotheses():
    row = difference()
    candidate = profile()
    candidate["availability_issue"] = claim("подтверждённый сбой", evidence=[{"observation_id": 88}])
    result = run([row], profile=candidate)
    assert set(result["gap_flags"]) == {"no_exact_match", "few_direct_analogs", "functional_difference", "availability_issue"}
    assert result["why_player_chooses"] is None and result["acquisition_hypothesis"] is None

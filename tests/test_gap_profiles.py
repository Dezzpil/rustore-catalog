"""Чистые тесты этапа 3: без БД, сети и runner побочных эффектов."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from rustore_catalog.gap.profiles import (
    Claim,
    Profile,
    compare_profiles,
    from_analysis,
    infer_profile,
    validate_profile,
)

NOW = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)


@pytest.fixture
def taxonomy():
    return {"version": "mechanics-1", "tags": [
        {"id": slug, "name": name, "definition": "Описание не является синонимом", "aliases": []}
        for slug, name in (
            ("match3", "Три в ряд"), ("merge", "Merge"), ("idle", "Idle"),
            ("deckbuilder", "Deckbuilder"), ("tower_defense", "Tower defense"),
            ("hidden_object", "Hidden object"), ("solitaire", "Solitaire"),
        )
    ]}


def manual(value):
    return {"status": "confirmed", "value": value, "evidence": [
        {"source": "manual", "note": "Проверено в игре", "version": "1.2", "checked_at": NOW.isoformat()}
    ]}


def store(value):
    return {"status": "inferred", "value": value, "evidence": [
        {"source": "store", "observation_id": 17, "quote": "Точный отрывок карточки"}
    ]}


def profile(**claims):
    return Profile(taxonomy_version="mechanics-1", **claims).model_dump()


@pytest.mark.parametrize(("text", "slug"), [
    ("ТРИ В РЯД", "match3"), ("Match-3", "match3"),
    ("Объединение предметов", "merge"), ("Merge", "merge"),
    ("Инкрементальная игра", "idle"), ("Idle", "idle"),
    ("Построение колоды", "deckbuilder"), ("Deck-building", "deckbuilder"),
    ("Защита башен", "tower_defense"), ("Tower defence", "tower_defense"),
    ("Поиск предметов", "hidden_object"), ("Hidden objects", "hidden_object"),
    ("Пасьянс", "solitaire"), ("Solitaire", "solitaire"),
])
def test_existing_slugs_and_exact_quotes(taxonomy, text, slug):
    card = {"title": f"Новая игра: {text}!"}
    result = infer_profile(card, observation_id=17, taxonomy=taxonomy)
    claim = result["primary_mechanic"]
    assert claim["value"] == slug
    assert claim["status"] == "inferred"
    assert all(e["quote"] in card["title"] and e["observation_id"] == 17 for e in claim["evidence"])
    assert result["core_loop"]["value"] is None


def test_snapshot_names_aliases_not_definition(taxonomy):
    taxonomy["tags"].append({"id": "approved_new", "name": "Новая механика", "definition": "Секретное слово", "aliases": ["Crystal weaving"]})
    for title in ("Новая механика", "Crystal weaving"):
        assert infer_profile({"title": title}, observation_id=1, taxonomy=taxonomy)["primary_mechanic"]["value"] == "approved_new"
    assert infer_profile({"title": "Секретное слово"}, observation_id=1, taxonomy=taxonomy)["primary_mechanic"]["value"] is None


def test_unreleased_and_ambiguous_mechanics(taxonomy):
    result = infer_profile({"title": "Merge and match-3"}, observation_id=1, taxonomy=taxonomy)
    assert result["primary_mechanic"] == Claim().model_dump()
    assert "proposed_mechanics" not in result  # контракт не расширен
    taxonomy["tags"] = [t for t in taxonomy["tags"] if t["id"] != "merge"]
    assert infer_profile({"title": "Merge"}, observation_id=1, taxonomy=taxonomy)["primary_mechanic"]["value"] is None
    with pytest.raises(ValueError):
        validate_profile(profile(primary_mechanic=store("proposed_slug")), taxonomy)


@pytest.mark.parametrize("text", [
    "Emergency supplies, bridal stories, idlewild and merger news.",
    "solitairesque deckbuilderish match30 hidden objectivity tower defenses",
    "Не три в ряд и не поиск предметов.",
    "Not a match-3 game; no merge mechanics.",
    "We don't offer multiplayer or offline play.",
    "Offline and multiplayer are not supported.",
    "Офлайн и мультиплеер недоступны.",
    "Мультиплеер отсутствует. Офлайн нельзя использовать.",
])
def test_negations_and_short_false_positives(taxonomy, text):
    result = infer_profile({"description": text}, observation_id=1, taxonomy=taxonomy)
    assert result["primary_mechanic"]["value"] is None
    assert result["offline"]["value"] is not True
    assert result["multiplayer"]["value"] is not True


def test_short_alias_uses_token_boundaries(taxonomy):
    taxonomy["tags"][0]["aliases"] = ["TD"]
    assert infer_profile({"title": "OUTDOORS"}, observation_id=1, taxonomy=taxonomy)["primary_mechanic"]["value"] is None
    assert infer_profile({"title": "TD"}, observation_id=1, taxonomy=taxonomy)["primary_mechanic"]["value"] == "match3"


def test_loop_only_explicit_description_actions(taxonomy):
    result = infer_profile({"title": "Idle: Collect resources", "summary": "Upgrade buildings", "description": "Инкрементальная игра"}, observation_id=1, taxonomy=taxonomy)
    assert result["core_loop"]["value"] is None
    description = "Собирайте РЕСУРСЫ, улучшайте здания. Не разыгрывайте карты."
    result = infer_profile({"description": description}, observation_id=1, taxonomy=taxonomy)
    assert result["core_loop"]["value"] == ["собирать ресурсы", "улучшать здания"]
    assert result["core_loop"]["status"] == "inferred"
    assert all(e["quote"] in description for e in result["core_loop"]["evidence"])
    assert "Собирайте РЕСУРСЫ" in [e["quote"] for e in result["core_loop"]["evidence"]]


@pytest.mark.parametrize(("description", "offline"), [
    ("Play offline.", True), ("Игра без интернета.", True),
    ("No internet connection required.", True), ("Требуется интернет.", False),
    ("Online only.", False), ("No offline mode.", False),
    ("Offline. Requires internet.", None), ("Interesting adventure.", None),
])
def test_explicit_constraints_only(taxonomy, description, offline):
    result = infer_profile({"description": description}, observation_id=1, taxonomy=taxonomy)
    assert result["offline"]["value"] is offline
    assert result["languages"]["value"] is None
    assert result["multiplayer"]["value"] is None
    assert result["availability_issue"]["value"] is None


def test_theme_is_related_not_analog(taxonomy):
    a = infer_profile({"title": "Space match-3", "themes": ["Космос"]}, observation_id=1, taxonomy=taxonomy)
    b = infer_profile({"title": "Space solitaire", "themes": ["КОСМОС!"]}, observation_id=2, taxonomy=taxonomy)
    result = compare_profiles(a, b)
    assert result["relation"] == "related"
    assert result["shared_mechanic"] is None
    assert result["shared_theme"] == ["космос"]


def test_same_mechanic_without_loop_is_only_related():
    a = profile(primary_mechanic=store("match3"))
    result = compare_profiles(a, a)
    assert result["relation"] == "related"
    assert result["shared_loop"] == []
    assert "core_loop" in result["unknowns"]


def test_normalized_loop_phrases_not_shared_words():
    a = profile(primary_mechanic=manual("idle"), core_loop=manual(["  COLLECT—resources! "]))
    b = profile(primary_mechanic=manual("idle"), core_loop=manual(["Собирайте ресурсы"]))
    assert compare_profiles(a, b)["relation"] == "direct_analog"
    assert compare_profiles(a, b)["shared_loop"] == ["собирать ресурсы"]
    assert compare_profiles(a, b)["differences"] == []
    b["core_loop"] = manual(["Расходовать ресурсы"])
    assert compare_profiles(a, b)["shared_loop"] == []
    assert compare_profiles(a, b)["relation"] == "related"


def test_dictionary_direct_analog_is_still_inferred(taxonomy):
    card = {"title": "Idle", "description": "Collect resources. Upgrade buildings."}
    a = infer_profile(card, observation_id=1, taxonomy=taxonomy)
    b = infer_profile(card, observation_id=2, taxonomy=taxonomy)
    saved = deepcopy((a, b))
    assert compare_profiles(a, b)["relation"] == "direct_analog"
    assert a["core_loop"]["status"] == b["primary_mechanic"]["status"] == "inferred"
    assert (a, b) == saved
    b["primary_mechanic"] = store("merge")
    assert compare_profiles(a, b)["relation"] is None  # общий цикл сам по себе не аналог


def test_taxonomy_versions(taxonomy):
    a = profile(primary_mechanic=manual("idle"), core_loop=manual(["collect resources"]))
    b = {**a, "taxonomy_version": "mechanics-2"}
    with pytest.raises(ValueError):
        validate_profile(b, taxonomy)
    result = compare_profiles(a, b)
    assert result["relation"] is None
    assert result["shared_mechanic"] is None
    assert "taxonomy_version" in result["unknowns"]


def test_unknown_constraints_do_not_become_false_or_differences():
    a, b = profile(offline=manual(False)), profile()
    result = compare_profiles(a, b)
    assert result["differences"] == []
    assert "offline" in result["unknowns"]
    b["offline"] = store(True)
    assert compare_profiles(a, b)["differences"] == []
    b["offline"] = manual(True)
    diff = compare_profiles(a, b)["differences"]
    assert diff == [{"field": "offline", "left": False, "right": True,
                     "evidence": {"left": a["offline"]["evidence"], "right": b["offline"]["evidence"]}}]


@pytest.mark.parametrize(("field", "left", "right"), [
    ("multiplayer", False, True), ("languages", ["ru"], ["en"]),
    ("controls", "Клавиатура", "Мышь"), ("core_loop", ["collect resources"], ["play cards"]),
])
def test_differences_only_both_confirmed(field, left, right):
    a, b = profile(**{field: manual(left)}), profile(**{field: manual(right)})
    assert [d["field"] for d in compare_profiles(a, b)["differences"]] == [field]
    a[field]["status"] = "inferred"
    assert compare_profiles(a, b)["differences"] == []


def test_lists_are_sets_when_comparing():
    a = profile(languages=manual(["RU", "en", "ru"]))
    b = profile(languages=manual(["en", "ru"]))
    assert compare_profiles(a, b)["differences"] == []


@pytest.mark.parametrize(("field", "value"), [
    ("primary_mechanic", 1), ("controls", []), ("progression", " "),
    ("session_goal", False), ("availability_issue", {}),
    ("offline", 0), ("offline", "false"), ("multiplayer", 1),
    ("languages", "ru"), ("theme", [False]), ("core_loop", []),
    ("core_loop", [""]), ("core_loop", ["  "]), ("core_loop", ["!!!"]),
    ("core_loop", "collect resources"), ("core_loop", [17]),
])
def test_field_value_types_are_strict(taxonomy, field, value):
    with pytest.raises(ValidationError):
        validate_profile({"taxonomy_version": taxonomy["version"], field: manual(value)}, taxonomy)


@pytest.mark.parametrize("patch", [
    {"note": None}, {"note": " "}, {"checked_at": None},
    {"checked_at": "2026-12-06T12:00:00"}, {"checked_at": "yesterday"},
    {"checked_at": NOW}, {"version": None}, {"version": ""}, {"version": 12},
])
def test_malformed_manual_facts(patch):
    claim = manual(False)
    claim["evidence"][0].update(patch)
    with pytest.raises(ValidationError):
        Profile(taxonomy_version="mechanics-1", offline=claim)


@pytest.mark.parametrize("claim", [
    {"status": "unknown", "value": False},
    {"status": "unknown", "value": []},
    {"status": "inferred", "value": False},
    {"status": "confirmed", "value": None},
    {**store(False), "status": "confirmed"},
    {"status": "observed", "value": True},
    {**store(False), "extra": "forbidden"},
    {"status": "inferred", "value": False, "evidence": [{"source": "untrusted"}]},
    {"status": "inferred", "value": False, "evidence": [{"source": "store", "observation_id": True, "quote": "quote"}]},
    {"status": "inferred", "value": False, "evidence": [{"source": "store", "observation_id": 1, "quote": " "}]},
])
def test_claim_invariants(claim):
    with pytest.raises(ValidationError):
        Claim.model_validate(claim)


def test_extra_fields_forbidden_and_defaults_independent():
    with pytest.raises(ValidationError):
        Profile(taxonomy_version="mechanics-1", proposed_mechanics=["idle"])
    a, b = Profile(taxonomy_version="mechanics-1"), Profile(taxonomy_version="mechanics-1")
    a.offline.evidence.append({"source": "store"})
    assert b.offline.evidence == a.multiplayer.evidence == []


@pytest.fixture
def analysis():
    result = {
        "id": 91, "attempt": 2, "status": "ok", "taxonomy_version": "mechanics-1",
        "app_version_name": "1.2", "created_at": NOW - timedelta(days=2),
        "primary_mechanic": "match3", "core_loop": "Match three tiles → Collect resources",
        "raw": {
            "run": {"status": "ok", "game_version": "1.2"},
            "mechanics": {
                "primary_mechanic": "match3", "core_loop": "Match three tiles → Collect resources",
                "rules": [{"status": "observed", "value": "Three matched tiles disappear", "evidence_id": "F-001"}],
                "controls": {"status": "observed", "value": "Мышь", "evidence_id": "F-001"},
                "visible_meta": {"status": "inferred", "value": "Улучшение зданий", "basis": "меню", "evidence_id": "F-001"},
                "win_condition": {"status": "unknown", "value": "Все очки"},
            },
            "offline_playable": False, "is_multiplayer_observed": False,
        },
    }
    evidence = [{"result_id": 91, "evidence_id": "F-001", "kind": "frame", "path": "F-001.png", "suppressed": False}]
    return result, evidence


def import_analysis(analysis, taxonomy, **kwargs):
    return from_analysis(*analysis, taxonomy=taxonomy, **{
        "observation_id": 17, "version": "1.2", "as_of": NOW, "max_age_days": 7, **kwargs,
    })


def test_analysis_import_pins_grounded_facts(analysis, taxonomy):
    before = deepcopy(analysis)
    p = import_analysis(analysis, taxonomy)
    assert p["primary_mechanic"]["value"] == "match3"
    assert p["core_loop"]["value"] == ["Match three tiles", "Collect resources"]
    assert p["primary_mechanic"]["status"] == p["core_loop"]["status"] == "inferred"
    assert p["controls"]["status"] == "confirmed"
    assert p["progression"]["status"] == "inferred"
    assert p["session_goal"]["status"] == "unknown"
    assert p["offline"]["value"] is p["multiplayer"]["value"] is None
    assert p["controls"]["evidence"] == [{
        "source": "analysis", "result_id": 91, "attempt": 2, "evidence_id": "F-001",
        "version": "1.2", "checked_at": (NOW - timedelta(days=2)).isoformat(), "observation_id": 17,
    }]
    assert analysis == before
    assert import_analysis(analysis, taxonomy) == p


@pytest.mark.parametrize("patch", [
    {"created_at": NOW - timedelta(days=8)}, {"created_at": NOW + timedelta(seconds=1)},
    {"created_at": NOW.replace(tzinfo=None)}, {"created_at": "broken"}, {"created_at": None},
    {"app_version_name": "1.1"}, {"app_version_name": None},
    {"taxonomy_version": "mechanics-2"}, {"status": "partial"}, {"status": "failed"},
    {"id": None, "latest_result_id": 91}, {"attempt": None}, {"attempt": True}, {"id": "91"},
])
def test_reject_unpinned_stale_or_wrong_version_analysis(analysis, taxonomy, patch):
    analysis[0].update(patch)
    assert import_analysis(analysis, taxonomy) is None


def test_analysis_recency_boundary_and_timezone(analysis, taxonomy):
    analysis[0]["created_at"] = (NOW - timedelta(days=7)).astimezone(timezone(timedelta(hours=3))).isoformat()
    assert import_analysis(analysis, taxonomy) is not None
    assert import_analysis(analysis, taxonomy, version=None) is None
    with pytest.raises(ValueError):
        import_analysis(analysis, taxonomy, as_of=NOW.replace(tzinfo=None))
    with pytest.raises(ValueError):
        import_analysis(analysis, taxonomy, max_age_days=-1)


@pytest.mark.parametrize("patch", [{"status": "partial"}, {"game_version": "old"}, {"game_version": None}])
def test_raw_run_conflicts_rejected(analysis, taxonomy, patch):
    analysis[0]["raw"]["run"].update(patch)
    assert import_analysis(analysis, taxonomy) is None


@pytest.mark.parametrize("patch", [
    {"result_id": 92}, {"result_id": "91"}, {"attempt": 1}, {"attempt": "2"},
    {"suppressed": True}, {"evidence_id": "F-missing"}, {"result_id": None},
])
def test_unrelated_or_suppressed_evidence_never_confirms(analysis, taxonomy, patch):
    analysis[1][0].update(patch)
    p = import_analysis(analysis, taxonomy)
    assert p["primary_mechanic"]["status"] == "unknown"
    assert p["controls"]["status"] == "unknown"


def test_arbitrary_evidence_and_summary_are_not_enough(analysis, taxonomy):
    analysis[0]["raw"]["mechanics"] = {}
    p = import_analysis(analysis, taxonomy)
    assert p["primary_mechanic"]["status"] == p["core_loop"]["status"] == "unknown"
    analysis[0]["raw"]["mechanics"]["primary_mechanic_evidence_id"] = "F-001"
    assert import_analysis(analysis, taxonomy)["primary_mechanic"]["status"] == "inferred"


def test_proposed_analysis_slug_never_becomes_primary(analysis, taxonomy):
    analysis[0]["primary_mechanic"] = "unapproved"
    analysis[0]["raw"]["mechanics"]["primary_mechanic"] = "unapproved"
    analysis[0]["raw"]["mechanics"]["proposed_tags"] = [{"slug": "unapproved", "name": "New"}]
    assert import_analysis(analysis, taxonomy)["primary_mechanic"]["status"] == "unknown"


def test_raw_claim_requires_all_its_evidence(analysis, taxonomy):
    mechanics = analysis[0]["raw"]["mechanics"]
    mechanics["primary_mechanic"] = {"status": "observed", "value": "match3", "evidence_ids": ["F-001"]}
    assert import_analysis(analysis, taxonomy)["primary_mechanic"]["status"] == "confirmed"
    mechanics["primary_mechanic"]["evidence_ids"].append("F-missing")
    assert import_analysis(analysis, taxonomy)["primary_mechanic"]["status"] == "unknown"
    mechanics["controls"]["evidence_id"] = None
    assert import_analysis(analysis, taxonomy)["controls"]["status"] == "unknown"


def test_offline_and_positive_multiplayer_need_specific_evidence(analysis, taxonomy):
    raw = analysis[0]["raw"]
    raw["offline_evidence_id"] = "F-001"
    assert import_analysis(analysis, taxonomy)["offline"]["status"] == "inferred"
    assert import_analysis(analysis, taxonomy)["offline"]["value"] is False
    raw["offline_playable"] = {"status": "observed", "value": False, "evidence_id": "F-001"}
    assert import_analysis(analysis, taxonomy)["offline"]["status"] == "confirmed"
    raw["is_multiplayer_observed"] = True
    assert import_analysis(analysis, taxonomy)["multiplayer"]["status"] == "unknown"
    raw["multiplayer_evidence_id"] = "F-001"
    assert import_analysis(analysis, taxonomy)["multiplayer"]["status"] == "confirmed"


@pytest.mark.parametrize("patch", [
    {"result_id": "91"}, {"attempt": True}, {"evidence_id": ""},
    {"checked_at": "2026-12-06T12:00:00"}, {"version": None},
])
def test_profile_revalidates_analysis_provenance(analysis, taxonomy, patch):
    p = import_analysis(analysis, taxonomy)
    p["controls"]["evidence"][0].update(patch)
    with pytest.raises(ValidationError):
        validate_profile(p, taxonomy)


def test_inputs_not_mutated(taxonomy):
    card = {"title": "Merge", "description": "Merge identical objects.", "themes": ["Fantasy", "Fantasy"]}
    before = deepcopy((card, taxonomy))
    p = infer_profile(card, observation_id=17, taxonomy=taxonomy)
    saved = deepcopy(p)
    assert validate_profile(p, taxonomy) == p
    compare_profiles(p, p)
    assert p == saved
    assert (card, taxonomy) == before

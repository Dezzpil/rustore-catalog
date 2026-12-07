import copy

import pytest

from rustore_catalog.analysis.schema import (
    AnalysisPayload,
    check_evidence,
    declared_evidence_ids,
    observed_evidence_ids,
    parse_payload,
    split_tags,
    summary_fields,
)

SCAN = {
    "run": {
        "status": "ok",
        "game_version": "1.4.2",
        "ver_code": 142,
        "locale": "ru-RU",
        "network": "wifi",
        "duration_sec": 274,
        "actions_used": 41,
    },
    "catalog_ref": {"package_name": "com.example.tetris", "snapshot_at": "2026-12-05T10:00:00+00:00"},
    "mechanics": {
        "core_loop": "Перекладывает фигуры в стакан, пока не соберёт полные ряды",
        "primary_mechanic": "falling_blocks",
        "modifiers": ["speed_ramp"],
        "rules": [{"status": "observed", "value": "ряд исчезает", "evidence_id": "F-001"}],
        "controls": {"status": "observed", "value": "свайп и тап", "evidence_id": "F-001"},
        "win_condition": {"status": "unknown", "todo": "проверить режим на выживание"},
        "ad_points": [{"status": "inferred", "value": "после проигрыша", "basis": "кнопка на экране результата"}],
        "main_unknown": "объём уровней",
    },
    "coverage": {"checked": ["обучение", "один цикл"], "not_checked": ["магазин"], "coverage_percent": 60},
    "evidence": [{"evidence_id": "F-001", "kind": "frame", "caption": "основное действие"}],
}

DEEP_DIVE = dict(
    SCAN,
    reference_pack={
        "rules": ["фигуры падают сверху"],
        "screen_transitions": ["старт → игра → результат → дальше"],
        "progression_examples": ["уровень 1: поле 10×20"],
        "economy": ["монеты за ряды"],
        "ad_points": ["rewarded за продолжение"],
        "mvp_boundaries": ["обязательно: поле, фигуры, счёт"],
    },
)


def test_scan_golden_passes_without_warnings():
    payload, warnings = parse_payload(SCAN, "scan")
    assert warnings == []
    assert payload.mode == "scan"
    assert payload.reference_pack is None
    assert payload.mechanics.core_loop.startswith("Перекладывает")


def test_deep_dive_golden_passes():
    payload, warnings = parse_payload(DEEP_DIVE, "deep_dive")
    assert warnings == []
    assert payload.reference_pack is not None


def test_deep_dive_without_reference_pack_rejected():
    with pytest.raises(Exception):
        parse_payload(SCAN, "deep_dive")


def test_scan_with_reference_pack_rejected():
    with pytest.raises(Exception):
        parse_payload(DEEP_DIVE, "scan")


def test_observed_without_evidence_id_rejected():
    bad = dict(SCAN, mechanics=dict(SCAN["mechanics"], controls={"status": "observed", "value": "тап"}))
    with pytest.raises(Exception):
        parse_payload(bad, "scan")


def test_inferred_without_basis_rejected():
    bad = dict(SCAN, mechanics=dict(SCAN["mechanics"], ad_points=[{"status": "inferred", "value": "x"}]))
    with pytest.raises(Exception):
        parse_payload(bad, "scan")


def test_empty_core_loop_rejected():
    bad = dict(SCAN, mechanics=dict(SCAN["mechanics"], core_loop=""))
    with pytest.raises(Exception):
        parse_payload(bad, "scan")


def test_non_object_payload_rejected():
    with pytest.raises(ValueError):
        parse_payload(["не", "объект"], "scan")


def test_dangling_observed_downgraded_to_unknown():
    payload, _ = parse_payload(SCAN, "scan")
    warnings = check_evidence(payload, known_evidence_ids=set())
    assert payload.mechanics.rules[0].status == "unknown"
    assert payload.mechanics.rules[0].evidence_id is None
    assert payload.mechanics.rules[0].todo == "нужен кадр: F-001"
    assert payload.mechanics.controls.status == "unknown"
    assert len(warnings) == 2


def test_known_evidence_keeps_observed():
    payload, _ = parse_payload(SCAN, "scan")
    warnings = check_evidence(payload, known_evidence_ids={"F-001"})
    assert payload.mechanics.rules[0].status == "observed"
    assert payload.mechanics.controls.evidence_id == "F-001"
    assert warnings == []


def test_inferred_and_unknown_are_untouched_by_evidence_check():
    payload, _ = parse_payload(SCAN, "scan")
    check_evidence(payload, known_evidence_ids=set())
    assert payload.mechanics.ad_points[0].status == "inferred"
    assert payload.mechanics.win_condition.status == "unknown"


def test_extra_field_claims_are_counted_and_kept():
    """`ads.banner` не объявлено в схеме — pydantic кладёт его в extra, и обход обязан видеть both.

    Иначе кадр остаётся непосчитанным, `prune_evidence` удаляет файл, а разбор
    теряет наблюдаемую рекламу.
    """
    raw = copy.deepcopy(SCAN)
    raw["ads"] = {
        "banner": {"status": "observed", "value": "нижний баннер", "evidence_id": "F-002"},
        "incident": {"status": "observed", "value": "тап увёл в магазин"},
    }
    payload, _ = parse_payload(raw, "scan")

    assert observed_evidence_ids(payload) == {"F-001": 2, "F-002": 1}
    warnings = check_evidence(payload, known_evidence_ids={"F-001", "F-002"})
    assert payload.ads.banner["status"] == "observed"
    assert payload.ads.incident["status"] == "unknown"
    assert payload.ads.incident["todo"] == "нужен кадр"
    assert any("extra-поле" in w for w in warnings)


def test_multiplayer_observation_dropped_without_frame():
    raw = dict(SCAN, is_multiplayer_observed=True, multiplayer_evidence_id="F-777")
    payload, _ = parse_payload(raw, "scan")
    warnings = check_evidence(payload, known_evidence_ids={"F-001"})
    assert payload.is_multiplayer_observed is None
    assert payload.multiplayer_evidence_id is None
    assert any("мультиплеера" in w for w in warnings)


def test_multiplayer_observation_requires_frame_at_parse_time():
    raw = dict(SCAN, is_multiplayer_observed=True)
    with pytest.raises(Exception):
        parse_payload(raw, "scan")


def test_plural_frame_list_becomes_a_reference_not_a_rejection():
    """`evidence_ids` — вариант формы имени ключа, а не нарушение контракта.

    Без подстановки объявленное утверждение упало бы в валидаторе («observed
    требует evidence_id») и весь разбор ушёл бы в ретрай, а утверждение в extra
    просто не дало бы ни одной улики.
    """
    raw = copy.deepcopy(SCAN)
    raw["mechanics"]["controls"] = {
        "status": "observed",
        "value": "свайп по полю",
        "evidence_ids": ["F-005", "F-006"],
    }
    raw["ads"] = {"banner": {"status": "observed", "text": "нижний баннер", "evidence_ids": ["F-007"]}}
    payload, _ = parse_payload(raw, "scan")  # не поднялось: первый кадр стал основным

    assert payload.mechanics.controls.evidence_id == "F-005"
    assert observed_evidence_ids(payload) == {"F-001": 1, "F-005": 1, "F-006": 1, "F-007": 1}
    assert check_evidence(payload, known_evidence_ids={"F-001", "F-005", "F-006", "F-007"}) == []


def test_declared_evidence_list_is_readable_separately():
    payload, _ = parse_payload(SCAN, "scan")
    assert declared_evidence_ids(payload) == ["F-001"]


def test_extra_keys_become_warnings_not_errors():
    raw = dict(SCAN, run=dict(SCAN["run"], unexpected_field=1))
    payload, warnings = parse_payload(raw, "scan")
    assert payload.run.status == "ok"
    assert any("unexpected_field" in w for w in warnings)


def test_split_tags_separates_unknown_slugs():
    payload, _ = parse_payload(SCAN, "scan")
    known, unmapped = split_tags(payload, approved_slugs={"falling_blocks"})
    assert known == ["falling_blocks"]
    assert unmapped == ["speed_ramp"]


def test_payload_is_json_serialisable():
    payload, _ = parse_payload(SCAN, "scan")
    dumped = payload.model_dump(mode="json")
    assert dumped["mechanics"]["rules"][0]["evidence_id"] == "F-001"
    assert AnalysisPayload.model_validate(dumped).mode == "scan"


def test_summary_fields_map_payload_to_result_columns():
    raw = dict(
        SCAN,
        monetization="ads",
        offline_playable=True,
        ads={"placements": [{"format": "rewarded"}, {"format": "interstitial"}, {"format": "rewarded"}]},
        portability={"mvp_size_class": "s", "mvp_person_days": 12, "mvp_confidence": "medium"},
    )
    payload, _ = parse_payload(raw, "scan")
    fields = summary_fields(payload)
    assert fields["core_loop"] == payload.mechanics.core_loop
    assert fields["ad_formats"] == ["interstitial", "rewarded"]
    assert fields["monetization"] == "ads"
    assert fields["offline_playable"] is True
    assert fields["mvp_person_days"] == 12
    assert fields["coverage_percent"] == 60
    assert fields["duration_sec"] == 274
    assert fields["app_ver_code"] == 142


def test_summary_fields_keep_missing_data_as_none():
    payload, _ = parse_payload(SCAN, "scan")
    fields = summary_fields(payload)
    assert fields["monetization"] is None
    assert fields["offline_playable"] is None
    assert fields["mvp_person_days"] is None
    assert fields["is_multiplayer_observed"] is None
    assert fields["ad_formats"] == []


# ---------- имена, которыми живые прогоны называли канонические поля ----------


def _mechanics(**extra):
    return dict(SCAN["mechanics"], **extra)


@pytest.mark.parametrize(
    "primary_tag, expected",
    [
        ("block_placement_grid", "block_placement_grid"),
        ({"id": "word_guess_feedback", "status": "observed"}, "word_guess_feedback"),
        ({"value": "idle_management", "status": "inferred"}, "idle_management"),
        ({"value": {"id": "falling_block_puzzle"}, "status": "observed"}, "falling_block_puzzle"),
        ({"proposed_tag": "spot_the_difference"}, "spot_the_difference"),
        ("mahjong_pair_matching (proposed): remove pairs of tiles", "mahjong_pair_matching"),
        ("unknown", None),
        ({"value": None, "status": "unknown"}, None),
    ],
)
def test_primary_tag_fills_the_mechanic_column(primary_tag, expected):
    raw = dict(SCAN, mechanics=_mechanics(primary_mechanic=None, primary_tag=primary_tag))
    payload, _ = parse_payload(raw, "scan")

    assert summary_fields(payload)["primary_mechanic"] == expected
    assert split_tags(payload, {expected} if expected else set())[0] == ([expected] if expected else [])


def test_canonical_mechanic_wins_over_the_alias():
    raw = dict(SCAN, mechanics=_mechanics(primary_tag="other_slug"))
    payload, _ = parse_payload(raw, "scan")

    assert summary_fields(payload)["primary_mechanic"] == "falling_blocks"


def test_modifiers_keep_only_the_slug():
    raw = dict(
        SCAN,
        mechanics=_mechanics(
            modifiers=[
                "daily_seeded_word — одно общее слово на день",
                "hint_system (5 стартовых подсказок)",
                "timed_rush_event: Час пик",
                "unknown: модификаторы не наблюдались",
                "bubble shooter",
            ]
        ),
    )
    payload, _ = parse_payload(raw, "scan")

    _, unmapped = split_tags(payload, set())
    assert unmapped == ["falling_blocks", "daily_seeded_word", "hint_system", "timed_rush_event", "bubble shooter"]


def test_ad_formats_from_observed_formats_alias():
    raw = dict(
        SCAN,
        ads={"observed_formats": [{"format": "баннер", "status": "observed", "evidence_id": "F-001"}]},
    )
    payload, _ = parse_payload(raw, "scan")

    assert summary_fields(payload)["ad_formats"] == ["banner"]


def test_ad_formats_ignore_absence_written_as_text():
    raw = dict(
        SCAN,
        ads={
            "note": "за сессию реклама не встретилась (ни interstitial, ни rewarded)",
            "rewarded": {"status": "unknown", "value": None},
            "formats": [
                {"status": "observed", "value": "banner: persistent bottom banner"},
                {"status": "unknown", "value": "interstitial: not confirmed"},
            ],
        },
    )
    payload, _ = parse_payload(raw, "scan")

    assert summary_fields(payload)["ad_formats"] == ["banner"]


def test_ad_formats_from_named_block_and_confirmed_text():
    raw = dict(
        SCAN,
        ads={
            "launch_interstitial": {"status": "observed", "value": "Full-screen ad on launch"},
            "format": {"status": "observed", "value": "Нативное/баннерное объявление внизу меню"},
            "trigger": {"status": "inferred", "value": "межстраничная реклама после раунда"},
        },
    )
    payload, _ = parse_payload(raw, "scan")

    assert summary_fields(payload)["ad_formats"] == ["banner", "interstitial", "native"]


def test_run_columns_from_names_the_runner_actually_used():
    """Четыре глубоких разбора принесли жесты и версию под другими именами — колонки пустели."""
    raw = copy.deepcopy(SCAN)
    raw["run"] = {
        "status": "partial",
        "actions_count": "42",
        "duration_sec_approx": "~10 мин",
        "version_name_catalog": "1.5",
        "ver_code_catalog": 6,
    }
    payload, warnings = parse_payload(raw, "scan")
    fields = summary_fields(payload)

    assert fields["actions_used"] == 42
    assert fields["duration_sec"] == 600
    assert fields["app_version_name"] == "1.5"
    assert fields["app_ver_code"] == 6
    assert not [w for w in warnings if w.startswith("run:")]


def test_version_with_code_in_one_field_splits_into_two_columns():
    raw = copy.deepcopy(SCAN)
    raw["run"] = {"status": "ok", "game_version": "RuStore 2.5.9 (174)"}
    payload, _ = parse_payload(raw, "scan")
    fields = summary_fields(payload)

    assert fields["app_version_name"] == "2.5.9"
    assert fields["app_ver_code"] == 174


def test_version_read_from_nested_catalog_snapshot():
    raw = copy.deepcopy(SCAN)
    raw["run"] = {"status": "ok"}
    raw["catalog_ref"] = {
        "package_name": "com.example.tetris",
        "snapshot_fields": {"ver_code": 60, "app_version_name": "2.8.0"},
    }
    payload, _ = parse_payload(raw, "scan")
    fields = summary_fields(payload)

    assert fields["app_version_name"] == "2.8.0"
    assert fields["app_ver_code"] == 60


def test_junk_in_run_scalars_does_not_drop_the_whole_block():
    """Строгое `int` роняло блок `run` вместе со статусом — теперь мусор остаётся `null`."""
    raw = copy.deepcopy(SCAN)
    raw["run"] = {"status": "partial", "ver_code": "не проверяли", "duration_sec": "около получаса",
                  "actions_used": None, "actions_executed": 61}
    payload, _ = parse_payload(raw, "scan")
    fields = summary_fields(payload)

    assert fields["status"] == "partial"
    assert fields["app_ver_code"] is None
    assert fields["duration_sec"] is None
    assert fields["actions_used"] == 61


def test_portability_words_and_ranges_stay_out_of_the_days_column():
    raw = copy.deepcopy(SCAN)
    raw["portability"] = {"mvp_size_class": "M", "mvp_effort": "3–4 недели", "confidence": "средняя"}
    payload, _ = parse_payload(raw, "scan")
    fields = summary_fields(payload)

    assert fields["mvp_size_class"] == "m"
    assert fields["mvp_confidence"] == "medium"
    assert fields["mvp_person_days"] is None


def test_offline_playable_from_offline_network_run():
    raw = copy.deepcopy(SCAN)
    raw["run"] = {"status": "ok", "network": "offline"}
    payload, _ = parse_payload(raw, "scan")

    assert summary_fields(payload)["offline_playable"] is True


def test_deep_dive_offline_claim_without_a_measurement_leaves_the_column_empty():
    """На телефоне офлайн — это замер, а не мнение: без `playctl net off` колонка пуста."""
    raw = copy.deepcopy(DEEP_DIVE)
    raw["offline_playable"] = True
    payload, warnings = parse_payload(raw, "deep_dive")

    assert summary_fields(payload)["offline_playable"] is None
    assert any("в колонку утверждение не пошло" in w for w in warnings)


def test_deep_dive_offline_claim_survives_an_effective_measurement():
    raw = copy.deepcopy(DEEP_DIVE)
    raw["offline_playable"] = True
    raw["network_check"] = {"job_id": "1", "checks": [{"off": True, "effective": True,
                                                       "after": {"active_network": None}}]}
    payload, warnings = parse_payload(raw, "deep_dive")

    assert summary_fields(payload)["offline_playable"] is True
    assert not any("офлайн" in w for w in warnings)


def test_ad_format_flag_as_text_counts_but_absence_does_not():
    raw = copy.deepcopy(SCAN)
    raw["ads"] = {"rewarded": "observed", "banner": False, "interstitial": "не встретилась"}
    payload, _ = parse_payload(raw, "scan")

    assert summary_fields(payload)["ad_formats"] == ["rewarded"]


def test_prose_version_leaves_only_the_number():
    raw = copy.deepcopy(SCAN)
    raw["run"] = {"status": "partial",
                  "game_version": "2.5.9 ver_code 174 по карточке каталога, внутри игры не проверено"}
    payload, _ = parse_payload(raw, "scan")
    fields = summary_fields(payload)

    assert fields["app_version_name"] == "2.5.9"
    assert fields["app_ver_code"] == 174


def test_columnless_blocks_stop_spamming_warnings():
    """Ключи без колонок живут в `raw` и не теряются: 155 из 406 предупреждений были о них."""
    raw = copy.deepcopy(SCAN)
    raw["visuals"] = dict(raw.get("visuals") or {}, style="мультяшный", palette=["#123456"])
    raw["evidence"] = list(raw.get("evidence") or []) + [
        {"evidence_id": "F-001", "event": "start", "ts": "20:31:02"}
    ]
    payload, warnings = parse_payload(raw, "scan")

    assert [w for w in warnings if "неизвестные ключи" in w] == []


def test_column_block_warnings_stay_and_get_capped():
    raw = copy.deepcopy(SCAN)
    raw["run"].update({f"notes_{i}": f"заметка {i}" for i in range(9)})

    payload, warnings = parse_payload(raw, "scan")

    listed = [w for w in warnings if w.startswith("run:")]
    assert len(listed) == 1
    assert "и ещё 3" in listed[0]


def test_unread_key_stays_in_warnings():
    raw = copy.deepcopy(SCAN)
    raw["run"]["cohort_notes"] = "играл пять минут"
    payload, warnings = parse_payload(raw, "scan")

    assert any("cohort_notes" in w for w in warnings)



def test_claim_accepts_plain_text_without_losing_the_description():
    """Агент описал поле строкой: описание сохраняется как утверждение с основой."""
    raw = copy.deepcopy(SCAN)
    raw["mechanics"]["controls"] = "свайп по полю и тап по стрелкам"

    payload, warnings = parse_payload(raw, "scan")

    controls = payload.mechanics.controls
    assert controls.status == "inferred"
    assert controls.value == "свайп по полю и тап по стрелкам"
    assert controls.basis
    assert not [w for w in warnings if "controls" in w]


def test_empty_claim_string_becomes_unknown():
    raw = copy.deepcopy(SCAN)
    raw["mechanics"]["controls"] = "   "

    payload, _ = parse_payload(raw, "scan")

    assert payload.mechanics.controls.status == "unknown"


def test_screen_accepts_plain_text_and_title_alias():
    raw = copy.deepcopy(SCAN)
    raw["visuals"] = {"screens": ["главное меню", {"title": "экран результата"}]}

    payload, _ = parse_payload(raw, "scan")

    assert [screen.name for screen in payload.visuals.screens] == [
        "главное меню",
        "экран результата",
    ]


def test_level_accepts_plain_text_and_name_alias():
    raw = copy.deepcopy(SCAN)
    raw["progression"] = {"levels": ["уровень 1", {"name": "уровень 2"}]}

    payload, _ = parse_payload(raw, "scan")

    assert [level.label for level in payload.progression.levels] == ["уровень 1", "уровень 2"]

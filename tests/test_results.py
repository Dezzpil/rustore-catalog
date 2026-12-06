"""Запись результата: база не должна хранить утверждений, которые нечем показать."""

import copy

import pytest

from rustore_catalog.analysis import results
from rustore_catalog.analysis.schema import parse_payload
from tests import sandbox

SCHEMA = "results_probe"

SCAN = {
    "run": {"status": "ok", "game_version": "1.4.2", "ver_code": 142, "duration_sec": 274, "actions_used": 41},
    "catalog_ref": {"package_name": sandbox.PACKAGE},
    "mechanics": {
        "core_loop": "Перекладывает фигуры в стакан, пока не соберёт полные ряды",
        "primary_mechanic": "falling_blocks",
        "modifiers": ["speed_ramp"],
        "rules": [{"status": "observed", "value": "ряд исчезает", "evidence_id": "F-001"}],
        "controls": {"status": "observed", "value": "свайп", "evidence_id": "F-404"},
        "proposed_tags": [{"slug": "line_clear", "name": "Очистка линий", "definition": "Ряд исчезает"}],
    },
    "ads": {"placements": [{"format": "rewarded"}, {"format": "interstitial"}]},
    "portability": {"mvp_size_class": "s", "mvp_person_days": 12, "mvp_confidence": "medium"},
    "coverage": {"coverage_percent": 60},
    "evidence": [{"evidence_id": "F-001"}, {"evidence_id": "F-404"}],
}


@pytest.fixture
def conn():
    if not sandbox.db_available():
        pytest.skip("no database reachable")
    with sandbox.sandbox_conn(SCHEMA) as c:
        yield c


def _job(conn, **extra):
    job = sandbox.new_job(conn, **extra)
    results.ensure_release(conn, "2026.12")
    return job


def _captured(**overrides):
    base = {"F-001": results.CapturedEvidence(path="job-1/F-001.png", caption="основное действие")}
    base.update(overrides)
    return base


def test_result_row_maps_payload_columns(conn):
    job = _job(conn, taxonomy_version="2026.12")
    payload, _ = parse_payload(SCAN, "scan")
    result_id = results.save_result(conn, job, payload, _captured())
    row = conn.execute("SELECT * FROM analysis_results WHERE id=%s", (result_id,)).fetchone()
    assert row["core_loop"].startswith("Перекладывает")
    assert row["ad_formats"] == ["interstitial", "rewarded"]
    assert row["mvp_person_days"] == 12
    assert row["coverage_percent"] == 60
    assert row["app_ver_code"] == 142
    assert row["status"] == "ok"
    assert row["raw"]["mechanics"]["core_loop"] == row["core_loop"]


def test_unmapped_tag_goes_to_separate_column_with_warning(conn):
    job = _job(conn, taxonomy_version="2026.12")
    payload, _ = parse_payload(SCAN, "scan")
    result_id = results.save_result(conn, job, payload, _captured())
    row = conn.execute("SELECT mechanic_tags, unmapped_tags, warnings FROM analysis_results WHERE id=%s", (result_id,)).fetchone()
    assert row["mechanic_tags"] == []
    assert row["unmapped_tags"] == ["falling_blocks", "speed_ramp"]
    assert any("неизвестный тег" in w for w in row["warnings"])


def test_approved_tag_moves_into_mechanic_tags(conn):
    conn.execute("INSERT INTO mechanic_tags(id, name, status) VALUES ('falling_blocks','Падающие блоки','approved')")
    conn.commit()
    job = _job(conn, taxonomy_version="2026.12")
    payload, _ = parse_payload(SCAN, "scan")
    result_id = results.save_result(conn, job, payload, _captured())
    row = conn.execute("SELECT mechanic_tags, unmapped_tags FROM analysis_results WHERE id=%s", (result_id,)).fetchone()
    assert row["mechanic_tags"] == ["falling_blocks"]
    assert row["unmapped_tags"] == ["speed_ramp"]


def test_dangling_observed_is_downgraded_and_not_stored(conn):
    job = _job(conn, taxonomy_version="2026.12")
    payload, _ = parse_payload(SCAN, "scan")
    result_id = results.save_result(conn, job, payload, _captured())
    assert payload.mechanics.controls.status == "unknown"
    row = conn.execute("SELECT warnings, raw FROM analysis_results WHERE id=%s", (result_id,)).fetchone()
    assert any("F-404" in w for w in row["warnings"])
    assert row["raw"]["mechanics"]["controls"]["status"] == "unknown"


def test_only_captured_and_referenced_evidence_is_stored(conn):
    job = _job(conn, taxonomy_version="2026.12")
    payload, _ = parse_payload(SCAN, "scan")
    result_id = results.save_result(conn, job, payload, _captured())
    rows = conn.execute(
        "SELECT evidence_id, claim_count, path FROM analysis_evidence WHERE result_id=%s ORDER BY evidence_id",
        (result_id,),
    ).fetchall()
    assert [r["evidence_id"] for r in rows] == ["F-001"]
    assert rows[0]["claim_count"] == 1
    assert rows[0]["path"] == "job-1/F-001.png"


def test_evidence_count_column_matches_stored_evidence(conn):
    job = _job(conn, taxonomy_version="2026.12")
    payload, _ = parse_payload(SCAN, "scan")
    result_id = results.save_result(conn, job, payload, _captured())
    row = conn.execute("SELECT evidence_count FROM analysis_results WHERE id=%s", (result_id,)).fetchone()
    stored = conn.execute("SELECT count(*) AS n FROM analysis_evidence WHERE result_id=%s", (result_id,)).fetchone()
    assert row["evidence_count"] == stored["n"] == 1


def test_suppressed_evidence_is_recorded_without_file(conn):
    job = _job(conn, taxonomy_version="2026.12")
    payload, _ = parse_payload(SCAN, "scan")
    captured = _captured(**{"F-001": results.CapturedEvidence(
        path=None, suppressed=True, suppress_reason="на экране телефон владельца")})
    result_id = results.save_result(conn, job, payload, captured)
    row = conn.execute("SELECT path, suppressed, suppress_reason FROM analysis_evidence WHERE result_id=%s", (result_id,)).fetchone()
    assert row["path"] is None
    assert row["suppressed"] is True
    assert "телефон" in row["suppress_reason"]


def test_proposed_tag_is_stored_as_proposed_only(conn):
    job = _job(conn, taxonomy_version="2026.12")
    payload, _ = parse_payload(SCAN, "scan")
    result_id = results.save_result(conn, job, payload, _captured())
    row = conn.execute("SELECT status, proposed_by_result_id FROM mechanic_tags WHERE id='line_clear'").fetchone()
    assert row["status"] == "proposed"
    assert row["proposed_by_result_id"] == result_id


def test_unknown_taxonomy_release_is_refused(conn):
    job = sandbox.new_job(conn, taxonomy_version="9999.99")
    payload, _ = parse_payload(SCAN, "scan")
    with pytest.raises(results.UnknownTaxonomyRelease):
        results.save_result(conn, job, payload, _captured())


def test_ensure_release_captures_approved_tags(conn):
    conn.execute("INSERT INTO mechanic_tags(id, name, status) VALUES ('match3','Три в ряд','approved')")
    conn.commit()
    results.ensure_release(conn, "2027.01", note="первый релиз")
    row = conn.execute("SELECT tag_ids, tag_count, note FROM taxonomy_releases WHERE version='2027.01'").fetchone()
    assert row["tag_ids"] == ["match3"]
    assert row["tag_count"] == 1
    assert row["note"] == "первый релиз"


def test_multiplayer_observation_survives_only_with_frame(conn):
    raw = dict(SCAN, is_multiplayer_observed=True, multiplayer_evidence_id="F-001")
    job = _job(conn, taxonomy_version="2026.12")
    payload, _ = parse_payload(raw, "scan")
    result_id = results.save_result(conn, job, payload, _captured())
    row = conn.execute("SELECT is_multiplayer_observed FROM analysis_results WHERE id=%s", (result_id,)).fetchone()
    assert row["is_multiplayer_observed"] is True


def test_unchecked_multiplayer_stays_null_instead_of_a_made_up_false(conn):
    """Агент не смотрел на мультиплеер: в БД NULL, а не выдуманное «не наблюдался»."""
    job = _job(conn, taxonomy_version="2026.12")
    payload, _ = parse_payload(SCAN, "scan")
    result_id = results.save_result(conn, job, payload, _captured())

    row = conn.execute(
        "SELECT is_multiplayer_observed FROM analysis_results WHERE id=%s", (result_id,)
    ).fetchone()
    assert row["is_multiplayer_observed"] is None


def test_declared_frame_survives_without_a_claim_reference(conn):
    """Утверждений нет, а кадр назван уликой — он обязан остаться в базе и на диске.

    Обрезка удаляет из каталога сессии всё, чего нет в `analysis_evidence`.
    Частичный разбор с оборванным устройством честен: он помечает механику
    `unknown`, и без этого кадра нечем показать даже то, что игра запускалась.
    """
    raw = copy.deepcopy(SCAN)
    raw["evidence"] = [{"evidence_id": "F-001"}, {"evidence_id": "F-002", "kind": "frame"}]
    job = _job(conn, taxonomy_version="2026.12")
    payload, _ = parse_payload(raw, "scan")
    captured = _captured(**{"F-002": results.CapturedEvidence(path="job-1/F-002.png", caption="после запуска")})
    result_id = results.save_result(conn, job, payload, captured)

    rows = conn.execute(
        "SELECT evidence_id, claim_count FROM analysis_evidence WHERE result_id=%s ORDER BY evidence_id",
        (result_id,),
    ).fetchall()
    assert [(r["evidence_id"], r["claim_count"]) for r in rows] == [("F-001", 1), ("F-002", 0)]
    assert conn.execute("SELECT evidence_count FROM analysis_results WHERE id=%s", (result_id,)).fetchone()[
        "evidence_count"
    ] == 2


def test_claim_in_an_extra_field_keeps_its_frame(conn):
    """Названное моделью поле не объявлено в схеме — улика всё равно обязана сохраниться.

    Pydantic складывает неизвестные ключи в `model_extra`, и обход только
    объявленных полей их не видит. Первый живой разбор потерял так интерстициал,
    его CTA и рекламный баннер: кадры остались не посчитанными, и `prune_evidence`
    удалил файлы как не-evidence.
    """
    raw = copy.deepcopy(SCAN)
    raw["ads"]["banner"] = {"status": "observed", "value": "нижний баннер", "evidence_id": "F-007"}
    job = _job(conn, taxonomy_version="2026.12")
    payload, _ = parse_payload(raw, "scan")
    captured = _captured(**{"F-007": results.CapturedEvidence(path="job-1/F-007.png", caption="баннер")})
    result_id = results.save_result(conn, job, payload, captured)

    stored = conn.execute(
        "SELECT evidence_id, claim_count FROM analysis_evidence WHERE result_id=%s ORDER BY evidence_id",
        (result_id,),
    ).fetchall()
    assert [r["evidence_id"] for r in stored] == ["F-001", "F-007"]
    row = conn.execute("SELECT evidence_count, warnings FROM analysis_results WHERE id=%s", (result_id,)).fetchone()
    assert row["evidence_count"] == 2
    assert not any("F-007" in w for w in row["warnings"])


def test_claim_in_an_extra_field_without_a_frame_is_downgraded(conn):
    """Понижение распространяется и на extra: `raw` читает человек, и неподтверждённое
    «observed» в нём выглядит находкой."""
    raw = copy.deepcopy(SCAN)
    raw["ads"]["launch_interstitial"] = {
        "status": "observed",
        "value": "полноэкранная реклама после старта",
        "evidence_id": "F-099",
    }
    job = _job(conn, taxonomy_version="2026.12")
    payload, _ = parse_payload(raw, "scan")
    result_id = results.save_result(conn, job, payload, _captured())

    row = conn.execute("SELECT warnings, raw FROM analysis_results WHERE id=%s", (result_id,)).fetchone()
    claim = row["raw"]["ads"]["launch_interstitial"]
    assert claim["status"] == "unknown"
    assert claim["evidence_id"] is None
    assert "F-099" in claim["todo"]
    assert any("extra-поле" in w and "F-099" in w for w in row["warnings"])
    stored = conn.execute("SELECT evidence_id FROM analysis_evidence WHERE result_id=%s", (result_id,)).fetchall()
    assert [r["evidence_id"] for r in stored] == ["F-001"]

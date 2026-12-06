"""Этап 3: валидируемые ручные решения, устаревшие основания и CLI dry-run."""

import json
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from psycopg.types.json import Jsonb

from rustore_catalog.gap import analogs, cli, review, store
from test_gap_analogs import (
    CORE_LOOP,
    DESCRIPTION,
    FakeRS,
    add_candidate,
    add_local,
    conn,  # noqa: F401 — общая rollback-safe схема с собственной test-1
    manual_profile_payload,
    no_real_rustore,  # noqa: F401 — запрет настоящего клиента
    rs_card,
    run,  # noqa: F401
)


def link_payload(link, verdict="confirmed"):
    return {"kind": "link", "author": "QA", "basis": "Проверены механика и цикл",
            "gp_app_id": link["gp_app_id"], "rustore_package": link["rustore_package"],
            "verdict": verdict, "evidence_hash": link["evidence_hash"]}


def product_payload(left="com.rs.first", right="com.rs.second"):
    return {"kind": "same_product", "author": "QA", "basis": "Вручную проверены две сборки продукта",
            "left": left, "right": right, "verdict": "confirmed"}


@pytest.fixture
def studied(conn, run):
    candidate = add_candidate(conn, run)
    cards = {pkg: rs_card(pkg, name="Identical Garden") for pkg in ("com.rs.first", "com.rs.second")}
    rs = FakeRS(cards=cards, apps=list(cards.values()))
    matcher = analogs.AnalogMatcher(conn, run["id"], rs_client=rs)
    report = matcher.match(candidate["gp_app_id"])
    return candidate, matcher, rs, report


def test_manual_profile_is_validated_recorded_and_used_by_runner(conn, run):
    candidate = add_candidate(conn, run)
    payload = manual_profile_payload(candidate["observation_id"])

    validated = review.validate_review(conn, run["id"], payload)
    assert conn.execute("SELECT * FROM gap_decisions").fetchall() == []
    decision = review.apply_review(conn, run["id"], payload)
    report = analogs.AnalogMatcher(conn, run["id"], rs_client=FakeRS()).match(candidate["gp_app_id"])

    assert validated["profile"] == report["profile"]
    assert report["profile"]["core_loop"]["value"] == CORE_LOOP
    assert report["profile"]["primary_mechanic"]["status"] == "confirmed"
    assert report["profile"]["multiplayer"]["status"] == "unknown"
    assert report["profile"]["multiplayer"]["value"] is None
    assert decision["claim"] == "mechanic_profile"
    assert decision["subject_key"] == f"google_play:{candidate['gp_app_id']}"
    assert decision["applies_to"] == {"observation_id": candidate["observation_id"], "taxonomy_version": "test-1"}
    assert decision["author"] == "QA"


def test_store_quotes_remain_inferred_after_human_profile_review(conn, run):
    candidate = add_candidate(conn, run)
    payload = manual_profile_payload(candidate["observation_id"])
    for claim in payload["profile"].values():
        if isinstance(claim, dict):
            claim.update(status="inferred", evidence=[{
                "source": "store", "observation_id": candidate["observation_id"], "quote": DESCRIPTION,
            }])

    review.apply_review(conn, run["id"], payload)
    report = analogs.AnalogMatcher(conn, run["id"], rs_client=FakeRS()).match(candidate["gp_app_id"])

    assert report["profile"]["primary_mechanic"]["status"] == "inferred"
    assert report["profile"]["core_loop"]["status"] == "inferred"
    assert "few_direct_analogs" not in report["gap_flags"]


@pytest.mark.parametrize("invalid", [
    "foreign_observation", "quote_observation", "quote_missing", "version", "taxonomy", "old", "future",
])
def test_profile_review_rejects_invalid_observation_version_or_quote(conn, run, invalid):
    candidate = add_candidate(conn, run)
    other_run = store.create_run(conn, taxonomy_version="test-1")
    other = add_candidate(conn, other_run, "com.gp.other")
    payload = manual_profile_payload(candidate["observation_id"])
    primary = payload["profile"]["primary_mechanic"]
    if invalid == "foreign_observation":
        payload["observation_id"] = other["observation_id"]
    elif invalid in {"quote_observation", "quote_missing"}:
        primary.update(status="inferred", evidence=[{
            "source": "store",
            "observation_id": other["observation_id"] if invalid == "quote_observation" else candidate["observation_id"],
            "quote": "Этой цитаты нет в карточке" if invalid == "quote_missing" else DESCRIPTION,
        }])
    elif invalid == "version":
        primary["evidence"][0]["version"] = "0.9"
    elif invalid == "taxonomy":
        payload["profile"]["taxonomy_version"] = "not-test-1"
    else:
        days = -91 if invalid == "old" else 1
        primary["evidence"][0]["checked_at"] = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()

    with pytest.raises(ValueError):
        review.apply_review(conn, run["id"], payload)

    assert conn.execute("SELECT * FROM gap_decisions").fetchall() == []
    assert conn.execute("SELECT * FROM gap_tasks").fetchall() == []


def test_manual_profile_does_not_apply_to_another_observation(conn, run):
    candidate = add_candidate(conn, run)
    review.apply_review(conn, run["id"], manual_profile_payload(candidate["observation_id"]))
    new_observation = store.add_observation(
        conn, store="google_play", fetch_key="gp:new-version", external_id=candidate["gp_app_id"],
        normalized={"title": "Garden Puzzle", "description": "Новая игра", "version": "2.0"},
    )
    store.set_candidate_observation(conn, run["id"], candidate["gp_app_id"], new_observation["id"])
    rs = FakeRS()

    report = analogs.AnalogMatcher(conn, run["id"], rs_client=rs).match(candidate["gp_app_id"])

    assert report["profile"]["primary_mechanic"]["status"] == "unknown"
    assert report["profile"]["primary_mechanic"]["value"] is None
    assert rs.search_calls == rs.card_calls == []
    assert conn.execute("SELECT claim FROM gap_decisions").fetchone()["claim"] == "mechanic_profile"


def test_link_review_rejects_stale_evidence_hash_without_decision(conn, run, studied):
    link = conn.execute("SELECT * FROM gap_links ORDER BY id LIMIT 1").fetchone()
    payload = link_payload(link)
    changed = store.upsert_link(
        conn, run["id"], link["gp_app_id"], link["rustore_package"], link["relation"],
        confidence=link["confidence"], evidence={**link["evidence"], "new_observation": True},
        observation_id=link["observation_id"],
    )
    assert changed["evidence_hash"] != payload["evidence_hash"]

    with pytest.raises(ValueError, match="основания связи изменились"):
        review.apply_review(conn, run["id"], payload)

    assert conn.execute("SELECT * FROM gap_decisions").fetchall() == []
    assert conn.execute("SELECT status FROM gap_tasks WHERE key = %s", (f"analogs:{link['gp_app_id']}",)).fetchone()["status"] == "done"


def test_human_rejection_survives_forced_analog_recompute(conn, run, studied):
    candidate, matcher, rs, _ = studied
    link = conn.execute("SELECT * FROM gap_links ORDER BY id LIMIT 1").fetchone()
    decision = review.apply_review(conn, run["id"], link_payload(link, "rejected"))
    calls = (list(rs.search_calls), list(rs.card_calls))

    report = matcher.match(candidate["gp_app_id"], force=True)

    current = next(row for row in report["links"] if row["id"] == link["id"])
    assert current["human_verdict"] == current["effective_state"] == "rejected"
    assert current["needs_recheck"] is False
    assert current["decision_id"] == decision["id"]
    assert (rs.search_calls, rs.card_calls) == calls
    assert conn.execute("SELECT * FROM gap_decisions").fetchall() == [decision]


def test_confirmation_on_current_evidence_clears_needs_recheck(conn, run, studied):
    link = conn.execute("SELECT * FROM gap_links ORDER BY id LIMIT 1").fetchone()
    first = review.apply_review(conn, run["id"], link_payload(link, "rejected"))
    changed = store.upsert_link(
        conn, run["id"], link["gp_app_id"], link["rustore_package"], link["relation"],
        confidence=link["confidence"], evidence={**link["evidence"], "new_observation": True},
        observation_id=link["observation_id"],
    )
    assert changed["needs_recheck"] is True

    decision = review.apply_review(conn, run["id"], link_payload(changed))

    current = conn.execute("SELECT * FROM v_gap_links WHERE id = %s", (link["id"],)).fetchone()
    assert current["effective_state"] == current["human_verdict"] == "confirmed"
    assert current["needs_recheck"] is False
    assert decision["applies_to"]["evidence_hash"] == changed["evidence_hash"]
    assert conn.execute("SELECT * FROM gap_decisions ORDER BY id").fetchall() == [first, decision]


def test_same_product_requires_manual_decision_not_matching_names(conn, run, studied):
    candidate, matcher, rs, initial = studied
    assert initial["supply"]["confirmed_cards"] == initial["supply"]["confirmed_products"] == 0
    assert initial["supply"]["pending_candidates"] == 2
    assert conn.execute("SELECT * FROM gap_decisions").fetchall() == []
    for link in conn.execute("SELECT * FROM gap_links ORDER BY id").fetchall():
        review.apply_review(conn, run["id"], link_payload(link))
    separate = matcher.match(candidate["gp_app_id"])
    assert separate["supply"]["confirmed_cards"] == separate["supply"]["confirmed_products"] == 2
    calls = (list(rs.search_calls), list(rs.card_calls))

    decision = review.apply_review(conn, run["id"], product_payload("com.rs.second", "com.rs.first"))
    merged = matcher.match(candidate["gp_app_id"])

    assert decision["claim"] == "same_product" and decision["verdict"] == "confirmed"
    assert decision["subject_key"] == "rustore:com.rs.first|rustore:com.rs.second"
    assert merged["supply"]["confirmed_cards"] == 2
    assert merged["supply"]["confirmed_products"] == 1
    assert merged["supply"]["pending_candidates"] == 0
    assert (rs.search_calls, rs.card_calls) == calls


@pytest.mark.parametrize("invalid", ["no_observation", "google_play", "wrong_package", "search_page"])
def test_same_product_requires_real_matching_rustore_observations(conn, run, invalid):
    candidate = add_candidate(conn, run)
    left, right = "com.rs.first", "com.rs.second"
    good = store.add_observation(conn, store="rustore", fetch_key="rs:left", external_id=left, raw=rs_card(left))
    store.upsert_link(conn, run["id"], candidate["gp_app_id"], left, "direct_analog", observation_id=good["id"])
    bad_id = None
    if invalid == "google_play":
        bad_id = candidate["observation_id"]
    elif invalid in {"wrong_package", "search_page"}:
        bad = store.add_observation(
            conn, store="rustore", fetch_key="rs:not-right",
            external_id="com.rs.unrelated" if invalid == "wrong_package" else None,
            raw=rs_card("com.rs.unrelated") if invalid == "wrong_package" else {"page": 0, "total_pages": 1, "apps": []},
        )
        bad_id = bad["id"]
    store.upsert_link(conn, run["id"], candidate["gp_app_id"], right, "direct_analog", observation_id=bad_id)

    with pytest.raises(ValueError):
        review.apply_review(conn, run["id"], product_payload(left, right))

    assert conn.execute("SELECT * FROM gap_decisions").fetchall() == []


@pytest.mark.parametrize("kind", ["profile", "link", "same_product"])
def test_decision_invalidates_analog_reports_but_not_source_tasks(conn, run, studied, kind):
    candidate, _, _, _ = studied
    second = store.enqueue_task(conn, run["id"], "compute", "analogs:com.gp.second")
    store.finish_task(conn, second["id"], {"old": True})
    exact = store.enqueue_task(conn, run["id"], "compute", f"match:{candidate['gp_app_id']}")
    store.finish_task(conn, exact["id"], {"absence_state": "not_found_by_search"})
    sources_before = conn.execute("SELECT * FROM gap_tasks WHERE key NOT LIKE 'analogs:%' ORDER BY id").fetchall()
    if kind == "profile":
        payload = manual_profile_payload(candidate["observation_id"])
    elif kind == "link":
        payload = link_payload(conn.execute("SELECT * FROM gap_links ORDER BY id LIMIT 1").fetchone())
    else:
        payload = product_payload()

    review.apply_review(conn, run["id"], payload)

    reports = conn.execute("SELECT key, status FROM gap_tasks WHERE key LIKE 'analogs:%'").fetchall()
    assert {r["key"] for r in reports} == {f"analogs:{candidate['gp_app_id']}", "analogs:com.gp.second"}
    assert {r["status"] for r in reports} == {"pending"}
    assert conn.execute("SELECT * FROM gap_tasks WHERE key NOT LIKE 'analogs:%' ORDER BY id").fetchall() == sources_before


class ReadOnlyConnection:
    """Запрещает даже попытку записи; закрытие CLI не закрывает conn фикстуры."""

    def __init__(self, conn):
        self.conn = conn
        self.closed = False

    def execute(self, query, params=None):
        assert query.lstrip().upper().startswith("SELECT "), f"dry-run attempted write: {query}"
        return self.conn.execute(query, params)

    def commit(self):
        pytest.fail("dry-run attempted commit")

    def rollback(self):
        self.conn.rollback()

    def close(self):
        self.closed = True


@pytest.mark.parametrize("command", ["analogs", "review"])
def test_cli_dry_run_does_not_write_or_create_clients(conn, run, monkeypatch, capsys, command):
    candidate = add_candidate(conn, run)
    readonly = ReadOnlyConnection(conn)
    monkeypatch.setattr(cli.db, "connect", lambda: readonly)
    clients = Mock(side_effect=AssertionError("dry-run created network client"))
    monkeypatch.setattr(cli, "RuStoreClient", clients)
    monkeypatch.setattr(analogs, "RuStoreClient", clients)
    before = {table: conn.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
              for table in ("gap_runs", "gap_tasks", "gap_candidates", "gap_observations", "gap_links", "gap_decisions")}
    games_before = conn.execute("SELECT * FROM games ORDER BY package_name").fetchall()
    args = SimpleNamespace(
        gap_cmd=command, run_id=run["id"], app_id=candidate["gp_app_id"], apply=False, limit=None,
        force=False, taxonomy_version="test-1", file="/qa/manual-profile.json",
        **{name: None for name in analogs.ResearchRules.model_fields},
    )
    if command == "review":
        payload = json.dumps(manual_profile_payload(candidate["observation_id"]))
        # Файл входа виртуальный: задача разрешает создавать только два тестовых файла.
        real_stat, real_read = Path.stat, Path.read_text
        monkeypatch.setattr(Path, "stat", lambda path, **kwargs: (
            SimpleNamespace(st_size=len(payload)) if str(path) == args.file else real_stat(path, **kwargs)
        ))
        monkeypatch.setattr(Path, "read_text", lambda path, **kwargs: (
            payload if str(path) == args.file else real_read(path, **kwargs)
        ))

    assert cli.main(args) == 0

    clients.assert_not_called()
    assert readonly.closed is True
    assert "без --apply" in capsys.readouterr().out
    for table, rows in before.items():
        assert conn.execute(f"SELECT * FROM {table} ORDER BY id").fetchall() == rows
    assert conn.execute("SELECT * FROM games ORDER BY package_name").fetchall() == games_before


def test_newer_reviews_for_other_observation_or_taxonomy_do_not_hide_profile(conn, run):
    candidate = add_candidate(conn, run, description="Красивый сад и приключения.")
    original = manual_profile_payload(candidate["observation_id"])
    first = review.apply_review(conn, run["id"], original)
    newer = store.add_observation(
        conn, store="google_play", fetch_key="gp:newer-review", external_id=candidate["gp_app_id"],
        normalized={"title": "New Garden", "description": "Новая карточка", "version": "1.0"},
    )
    store.set_candidate_observation(conn, run["id"], candidate["gp_app_id"], newer["id"])
    second = review.apply_review(conn, run["id"], manual_profile_payload(newer["id"]))
    store.set_candidate_observation(conn, run["id"], candidate["gp_app_id"], candidate["observation_id"])
    conn.execute(
        "INSERT INTO taxonomy_releases (version, tag_ids, tag_count) VALUES ('test-2', ARRAY['match3'], 1)"
    )
    other_run = store.create_run(conn, taxonomy_version="test-2")
    store.upsert_candidate(conn, other_run["id"], candidate["gp_app_id"], observation_id=candidate["observation_id"])
    other_taxonomy = deepcopy(original)
    other_taxonomy["profile"]["taxonomy_version"] = "test-2"
    third = review.apply_review(conn, other_run["id"], other_taxonomy)
    assert first["id"] < second["id"] < third["id"]

    report = analogs.AnalogMatcher(conn, run["id"], rs_client=FakeRS()).match(candidate["gp_app_id"])

    assert report["profile"] == first["evidence"]["profile"]
    assert report["profile"]["primary_mechanic"]["status"] == "confirmed"
    assert "few_direct_analogs" in report["gap_flags"]


def test_rejected_possible_match_found_by_analog_search_stays_unresolved(conn, run):
    candidate = add_candidate(conn, run)
    review.apply_review(conn, run["id"], manual_profile_payload(candidate["observation_id"]))
    package = "com.rs.possible"
    card = rs_card(package)
    obs = store.add_observation(conn, store="rustore", fetch_key="exact:possible", external_id=package, raw=card)
    link = store.upsert_link(
        conn, run["id"], candidate["gp_app_id"], package, "possible_match",
        evidence={"exact": True}, algorithm_version="exact-test", observation_id=obs["id"],
    )
    decision = review.apply_review(conn, run["id"], link_payload(link, "rejected"))
    before = conn.execute("SELECT * FROM gap_links WHERE id = %s", (link["id"],)).fetchone()
    rs = FakeRS(cards={package: card}, apps=[card])

    report = analogs.AnalogMatcher(conn, run["id"], rs_client=rs).match(candidate["gp_app_id"])

    assert conn.execute("SELECT * FROM gap_links WHERE id = %s", (link["id"],)).fetchone() == before
    current = conn.execute("SELECT * FROM v_gap_links WHERE id = %s", (link["id"],)).fetchone()
    assert current["effective_state"] == "rejected"
    assert current["decision_id"] == decision["id"]
    assert report["accepted"] == report["rejected"] == []
    assert [item["package_name"] for item in report["search"]["unresolved"]] == [package]
    assert report["search"]["complete"] is False
    assert report["search"]["state"] == "check_limited"
    assert "few_direct_analogs" not in report["gap_flags"]


def test_analysis_review_rejects_forged_metadata_value_and_unrelated_frame(conn, run):
    package = add_local(conn)
    job = conn.execute(
        "INSERT INTO analysis_jobs (package_name, mode) VALUES (%s, 'scan') RETURNING id", (package,),
    ).fetchone()
    raw = {"run": {"status": "ok", "game_version": "1.0"}, "mechanics": {
        "controls": {"status": "observed", "value": "свайп", "evidence_id": "F-001"},
    }}
    result = conn.execute(
        """INSERT INTO analysis_results
               (job_id, package_name, mode, status, taxonomy_version, app_version_name, raw, created_at)
           VALUES (%s, %s, 'scan', 'ok', 'test-1', '1.0', %s, %s) RETURNING *""",
        (job["id"], package, Jsonb(raw), datetime.now(timezone.utc) - timedelta(days=1)),
    ).fetchone()
    conn.execute(
        """INSERT INTO analysis_evidence (result_id, evidence_id, kind, caption)
           VALUES (%s, 'F-001', 'frame', 'Управление свайпом'), (%s, 'F-ad', 'frame', 'Рекламный экран')""",
        (result["id"], result["id"]),
    )
    task = store.enqueue_task(conn, run["id"], "card", f"analog-card:{package}")
    obs = store.add_observation(
        conn, store="rustore", fetch_key="rs:analysis-review", external_id=package,
        raw=rs_card(package), task_id=task["id"],
    )
    evidence = {"source": "analysis", "result_id": result["id"], "attempt": result["attempt"],
                "evidence_id": "F-001", "version": "1.0", "checked_at": result["created_at"].isoformat(),
                "observation_id": obs["id"]}
    payload = {"kind": "profile", "author": "QA", "basis": "Управление из закреплённого разбора",
               "observation_id": obs["id"], "profile": {"taxonomy_version": "test-1", "controls": {
                   "status": "confirmed", "value": "свайп", "evidence": [evidence],
               }}}
    assert review.validate_review(conn, run["id"], payload)["profile"]["controls"]["value"] == "свайп"
    accepted_forgeries = []
    for invalid in ("version", "checked_at", "value", "unrelated_frame"):
        forged = deepcopy(payload)
        claim = forged["profile"]["controls"]
        if invalid == "version":
            claim["evidence"][0]["version"] = "2.0"
        elif invalid == "checked_at":
            claim["evidence"][0]["checked_at"] = (result["created_at"] + timedelta(hours=1)).isoformat()
        elif invalid == "value":
            claim["value"] = "наклон устройства"
        else:
            claim["value"] = "наклон устройства"
            claim["evidence"][0]["evidence_id"] = "F-ad"
        try:
            review.validate_review(conn, run["id"], forged)
        except ValueError:
            continue
        accepted_forgeries.append(invalid)

    assert conn.execute("SELECT * FROM gap_decisions").fetchall() == []
    assert accepted_forgeries == [], f"Приняты поддельные основания: {accepted_forgeries}"


def test_cli_review_recompute_and_saved_report(conn, run, studied, monkeypatch, tmp_path, capsys):
    candidate, _, _, _ = studied
    connection = Mock(wraps=conn)
    connection.close = Mock()
    monkeypatch.setattr(cli.db, "connect", lambda: connection)
    link = conn.execute("SELECT * FROM gap_links ORDER BY id LIMIT 1").fetchone()
    path = tmp_path / "review.json"
    path.write_text(json.dumps(link_payload(link, "rejected")), encoding="utf-8")

    assert cli.main(SimpleNamespace(gap_cmd="review", run_id=run["id"], file=str(path), apply=True)) == 0
    assert json.loads(capsys.readouterr().out)["decision_id"] > 0
    report_args = SimpleNamespace(gap_cmd="report", run_id=run["id"], app_id=candidate["gp_app_id"])
    assert cli.main(report_args) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "pending"
    args = SimpleNamespace(
        gap_cmd="analogs", run_id=run["id"], app_id=candidate["gp_app_id"], apply=True, limit=None,
        force=False, taxonomy_version=None, **{name: None for name in analogs.ResearchRules.model_fields},
    )
    assert cli.main(args) == 0
    assert json.loads(capsys.readouterr().out)["supply"]["pending_candidates"] == 1
    assert cli.main(report_args) == 0
    saved = json.loads(capsys.readouterr().out)
    assert saved["status"] == "done"
    rejected = next(row for row in saved["report"]["links"] if row["id"] == link["id"])
    assert rejected["effective_state"] == "rejected"

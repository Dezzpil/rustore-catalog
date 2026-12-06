"""UI orchestration: only port 5439 + the transaction/rollback conn fixture.

Store I/O is always mocked; secondary connections are advisory-lock-only and
never commit schemas/data. Tests do not call migrate or touch a live catalogue.
"""

from copy import deepcopy
from types import SimpleNamespace

import psycopg
import pytest
from psycopg.types.json import Jsonb

from rustore_catalog.gap import analogs, cli, exact, gp, jobs, rustore, store

DSN = "postgresql://gap:gap@localhost:5439/gap"


@pytest.fixture
def conn(conn):
    assert conn.info.host == "localhost" and conn.info.port == 5439 and conn.info.dbname == "gap"
    assert conn.execute("SELECT current_schema() AS name").fetchone()["name"].startswith("analysis_test_")
    yield conn


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("real store network/client is forbidden")

    monkeypatch.setattr(gp, "card", forbidden)
    monkeypatch.setattr(gp, "discover", forbidden)
    monkeypatch.setattr(jobs, "RuStoreClient", forbidden)
    monkeypatch.setattr(rustore, "RuStoreClient", forbidden)
    monkeypatch.setattr(analogs, "RuStoreClient", forbidden)


def imported(conn, text="com.gp.one", **context):
    preview = jobs.preview_import(text, "independent list", **context)
    return jobs.create_import(conn, text=text, source="independent list", fingerprint=preview["fingerprint"], **context)


def task(conn, task_id):
    return conn.execute("SELECT * FROM gap_tasks WHERE id = %s", (task_id,)).fetchone()


def run_state(conn, run):
    return conn.execute("SELECT * FROM gap_runs WHERE id = %s", (run["id"],)).fetchone()


def collect_task(conn, run):
    return conn.execute("SELECT * FROM gap_tasks WHERE run_id = %s AND key = 'ui:collect'", (run["id"],)).fetchone()


def gp_card(app_id, **kwargs):
    return {"appId": app_id, "genreId": "GAME_PUZZLE", "title": "Garden Puzzle", "developer": "Garden Studio",
            "description": "Три в ряд. Собирайте три в ряд. Собирайте ресурсы.", "version": "1.0"}


class FakeRS:
    def __init__(self, cards=None, apps=(), error=None):
        self.cards = cards or {}
        self.apps = list(apps)
        self.error = error
        self.calls = []
        self.closed = False

    def card(self, package):
        self.calls.append(("card", package))
        if self.error:
            raise self.error
        return deepcopy(self.cards.get(package))

    def search_page(self, query, page=1):
        self.calls.append(("search", query, page))
        if self.error:
            raise self.error
        return {"apps": deepcopy(self.apps), "page": page - 1, "total_pages": 1}

    def category_page(self, category, page=1):
        return self.search_page(category, page)

    def close(self):
        self.closed = True


def rs_card(package):
    return {"packageName": package, "appType": "GAMES", "appName": "Other Puzzle", "versionName": "1.0",
            "fullDescription": "Три в ряд. Собирайте три в ряд. Собирайте ресурсы."}


def taxonomy(conn, *, empty=False):
    if not empty:
        conn.execute("""INSERT INTO mechanic_tags(id, name, definition, aliases, status)
                        VALUES ('match3', 'Три в ряд', 'Составление рядов фишек', ARRAY['match-3'], 'approved')""")
    conn.execute("INSERT INTO taxonomy_releases(version, tag_ids, tag_count) VALUES ('ui-test', %s, %s)",
                 ([] if empty else ["match3"], 0 if empty else 1))


def test_preview_plain_links_csv_duplicates_and_fingerprint():
    preview = jobs.preview_import("com.one\nhttps://play.google.com/store/apps/details?id=com.two&hl=en\ncom.one\n", " List ", "US", "EN")
    assert preview["items"] == [{"app_id": "com.one", "source": "List"}, {"app_id": "com.two", "source": "List"}]
    assert preview["errors"] == [] and preview["duplicates"] == ["com.one"]
    assert preview["requests"] == preview["count"] == 2
    csv_preview = jobs.preview_import('app_id,source\ncom.one,List\ncom.two,List\n', "", "us", "en")
    assert csv_preview["fingerprint"] == preview["fingerprint"]
    for context in ({"source": "other"}, {"country": "ru"}, {"lang": "ru"}):
        args = {"text": "com.one\ncom.two", "source": "List", "country": "us", "lang": "en", **context}
        assert jobs.preview_import(**args)["fingerprint"] != preview["fingerprint"]


@pytest.mark.parametrize("value", [
    "com", "com..game", "com.123", "com.game-name", "_com.game", "com.game/", "com.game;DROP",
    "https://evil.test/store/apps/details?id=com.game",
    "https://play.google.com.evil.test/store/apps/details?id=com.game",
    "https://evil@play.google.com/store/apps/details?id=com.game",
    "https://play.google.com:443/store/apps/details?id=com.game",
    "https://play.google.com/store/apps/details?id=com.game#",
    "https://play.google.com/store/apps/details?id=com.game#fragment",
    "https://play.google.com/store/apps/details/?id=com.game",
    "https://play.google.com/store/apps/category/GAME",
    "https://play.google.com/store/apps/details?id=com.game&id=com.other",
    "https://play.google.com/store/apps/details?id=com.game&url=https://evil.test",
    "https://play.google.com/store/apps/details?id=com.game&hl=eng",
    "https://play.google.com/store/apps/details?id=com.game%2Fbad",
    "https://play.google.com/store/apps/details?id=com.game\t",
    "https://play.google.com/\tstore/apps/details?id=com.game",
    "ftp://play.google.com/store/apps/details?id=com.game",
])
def test_preview_rejects_invalid_packages_and_links(value):
    # A trailing tab is surrounding input whitespace, not part of a URL.
    if value.endswith("\t"):
        assert not jobs.preview_import(value, "source")["errors"]
    else:
        assert jobs.preview_import(value, "source")["errors"]


@pytest.mark.parametrize("text,source,country,lang", [
    ("com.a", "", "ru", "ru"), ("com.a", "x", "rus", "ru"), ("com.a", "x", "ru", "рu"),
    ("app_id,source\ncom.a,\n", "", "ru", "ru"), ("app_id,source\ncom.a,a,extra", "", "ru", "ru"),
    ('app_id,source\ncom.a,"unclosed', "", "ru", "ru"),
    ("app_id,source\ncom.a,one\ncom.a,two", "", "ru", "ru"),
    ("\n".join(f"com.game{i}" for i in range(201)), "x", "ru", "ru"),
    ("x" * (jobs.MAX_BYTES + 1), "x", "ru", "ru"),
])
def test_invalid_import_never_partially_creates(conn, text, source, country, lang):
    preview = jobs.preview_import(text, source, country, lang)
    assert preview["errors"]
    with pytest.raises(ValueError):
        jobs.create_import(conn, text=text, source=source, country=country, lang=lang, fingerprint=preview["fingerprint"])
    assert conn.execute("SELECT * FROM gap_runs").fetchall() == []


def test_mixed_rows_block_create_and_stale_preview_is_rejected(conn):
    text = "com.valid\ninvalid\ncom.other"
    preview = jobs.preview_import(text, "list")
    assert preview["count"] == 2 and preview["errors"][0]["line"] == 2
    with pytest.raises(ValueError):
        jobs.create_import(conn, text=text, source="list", fingerprint=preview["fingerprint"])
    with pytest.raises(ValueError, match="устарел"):
        jobs.create_import(conn, text="com.valid", source="list", fingerprint=preview["fingerprint"])
    assert conn.execute("SELECT * FROM gap_runs").fetchall() == []


def test_create_deduplicates_and_only_records_import_provenance(conn):
    run = imported(conn, "com.a\ncom.b", country="us", lang="en")
    assert imported(conn, "com.a\ncom.b", country="us", lang="en")["id"] == run["id"]
    assert run["scope"]["genres"] == [] and run["scope"]["hubs"] is False
    assert run["scope"]["imports"][0] == {"app_id": "com.a", "source": "independent list"}
    assert run["budget"] == {"cards": 2, "search_pages": 1, "queries_per_candidate": 3, "rs_cards": 20}
    assert run["country"] == "us" and run["lang"] == "en"
    assert collect_task(conn, run)["input"] == {"operation": "collect"}
    assert conn.execute("SELECT * FROM gap_observations").fetchall() == []
    assert conn.execute("SELECT * FROM games").fetchall() == []
    assert len(conn.execute("SELECT * FROM gap_candidates WHERE observation_id IS NULL").fetchall()) == 2


def test_queue_active_idempotency_generations_and_selection_validation(conn):
    run = imported(conn, "com.a\ncom.b")
    first = jobs.enqueue(conn, run["id"], operation="check", app_ids=["com.b", "com.a", "com.a"])
    assert jobs.enqueue(conn, run["id"], operation="check")["id"] == first["id"]
    store.start_task(conn, first["id"])
    assert jobs.enqueue(conn, run["id"], operation="check")["id"] == first["id"]
    store.finish_task(conn, first["id"])
    second = jobs.enqueue(conn, run["id"], operation="check")
    assert second["id"] != first["id"] and second["input"]["generation"] == 2
    assert run_state(conn, run)["status"] == "planned"
    for ids in (["com.foreign"], [], ["com.a"] * 201):
        with pytest.raises(ValueError):
            jobs.enqueue(conn, run["id"], operation="check", app_ids=ids)
    with pytest.raises(ValueError):
        jobs.enqueue(conn, run["id"], operation="collect")
    with pytest.raises(ValueError):
        jobs.enqueue(conn, run["id"], operation="check", package="com.rs")


def test_cancel_resume_only_wrappers_and_reject_new_jobs(conn):
    run = imported(conn)
    check = jobs.enqueue(conn, run["id"], operation="check")
    underlying = store.enqueue_task(conn, run["id"], "card", "rs-card:com.gp.one")
    store.finish_task(conn, underlying["id"], {"found": False})
    assert jobs.control(conn, run["id"], "cancel")["status"] == "cancelled"
    assert task(conn, check["id"])["status"] == "cancelled"
    with pytest.raises(ValueError, match="resume"):
        jobs.enqueue(conn, run["id"], operation="recompute")
    assert jobs.work(conn, run["id"])["done"] == 0
    assert jobs.control(conn, run["id"], "resume")["status"] == "planned"
    assert task(conn, check["id"])["status"] == "pending"
    assert task(conn, underlying["id"])["status"] == "done"
    assert jobs.enqueue(conn, run["id"], operation="check")["id"] == check["id"]


def test_collect_context_normalized_observation_no_games_write(conn, monkeypatch):
    run = imported(conn, country="us", lang="en")
    calls = []

    def card(app_id, **kwargs):
        calls.append((app_id, kwargs))
        return gp_card(app_id)

    monkeypatch.setattr(gp, "card", card)
    assert jobs.work(conn, run["id"])["done"] == 1
    obs = conn.execute("SELECT * FROM gap_observations").fetchone()
    assert calls == [("com.gp.one", {"lang": "en", "country": "us"})]
    assert obs["context"] == {"lang": "en", "country": "us", "source": "independent list"}
    assert obs["normalized"]["genre_id"] == "GAME_PUZZLE"
    assert obs["source_event_at"] is None and obs["fetched_at"] is not None
    assert obs["provenance"]["import_source"] == "independent list"
    assert run_state(conn, run)["status"] == "finished"
    assert jobs.work(conn, run["id"])["done"] == 0 and len(calls) == 1
    assert conn.execute("SELECT * FROM games").fetchall() == []


@pytest.mark.parametrize("response", [None, {"appId": "com.gp.one", "genreId": "TOOLS"},
                                      {"appId": "com.wrong", "genreId": "GAME_PUZZLE"}])
def test_collect_rejects_non_game_missing_or_wrong_package(conn, monkeypatch, response):
    run = imported(conn)
    monkeypatch.setattr(gp, "card", lambda *a, **kw: response)
    assert jobs.work(conn, run["id"])["failed"] == 1
    assert collect_task(conn, run)["status"] == "failed"
    candidate = conn.execute("SELECT * FROM gap_candidates").fetchone()
    assert candidate["observation_id"] is None and candidate["absence_state"] == "not_checked"
    assert candidate["unknowns"] and conn.execute("SELECT * FROM gap_observations").fetchall() == []


def test_failed_collect_explicit_resume_keeps_previous_results_and_errors(conn, monkeypatch):
    run = imported(conn, "com.a\ncom.b")
    calls = []

    def card(app_id, **kwargs):
        calls.append(app_id)
        if app_id == "com.b" and calls.count(app_id) == 1:
            raise RuntimeError("429")
        return gp_card(app_id)

    monkeypatch.setattr(gp, "card", card)
    assert jobs.work(conn, run["id"])["failed"] == 1
    first = collect_task(conn, run)
    assert first["result"]["items"]["com.a"]["found"]
    assert "429" in first["error"]
    assert jobs.work(conn, run["id"])["failed"] == 0  # no hidden retry
    jobs.control(conn, run["id"], "resume")
    assert jobs.work(conn, run["id"])["done"] == 1
    last = collect_task(conn, run)
    assert last["result"]["errors"] == first["result"]["errors"]
    assert last["result"]["failed"] == {} and calls == ["com.a", "com.b", "com.b"]
    assert conn.execute("SELECT count(*) AS n FROM gap_observations").fetchone()["n"] == 2


def test_cooperative_cancel_stops_before_next_candidate_and_resume_skips_done(conn, monkeypatch):
    run = imported(conn, "com.a\ncom.b")
    calls = []

    def card(app_id, **kwargs):
        calls.append(app_id)
        if app_id == "com.a":
            jobs.control(conn, run["id"], "cancel")
        return gp_card(app_id)

    monkeypatch.setattr(gp, "card", card)
    assert jobs.work(conn, run["id"])["cancelled"] == 1
    assert calls == ["com.a"]
    assert collect_task(conn, run)["status"] == "cancelled"
    assert run_state(conn, run)["status"] == "cancelled"
    jobs.control(conn, run["id"], "resume")
    assert jobs.work(conn, run["id"])["done"] == 1
    assert calls == ["com.a", "com.b"]


def test_abandoned_wrapper_recovers_without_age_threshold_but_cancelled_stays_stopped(conn, monkeypatch):
    run = imported(conn)
    store.start_task(conn, collect_task(conn, run)["id"])
    monkeypatch.setattr(gp, "card", gp_card)
    summary = jobs.work(conn, run["id"])
    assert summary["recovered"] == 1 and summary["done"] == 1
    assert collect_task(conn, run)["attempts"] == 2
    check = jobs.enqueue(conn, run["id"], operation="check")
    store.start_task(conn, check["id"])
    jobs.control(conn, run["id"], "cancel")
    assert jobs.work(conn, run["id"])["recovered"] == 0
    assert task(conn, check["id"])["status"] == "cancelled"


def test_worker_lock_blocks_recovery_and_resume_without_touching_another_schema(conn):
    run = imported(conn)
    schema = conn.execute("SELECT current_schema() AS name").fetchone()["name"]
    key = f"{schema}:{jobs._worker_key(run['id'])}"
    with psycopg.connect(DSN) as other:
        other.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (key,))
        try:
            assert jobs.work(conn, run["id"])["busy"] == [run["id"]]
            assert collect_task(conn, run)["status"] == "pending"
            with pytest.raises(ValueError, match="worker"):
                jobs.control(conn, run["id"], "resume")
        finally:
            other.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (key,))
    assert jobs.control(conn, run["id"], "resume")["status"] == "planned"


def test_mutations_hold_schema_scoped_transaction_locks(conn):
    run = imported(conn)
    jobs.enqueue(conn, run["id"], operation="check")
    schema = conn.execute("SELECT current_schema() AS name").fetchone()["name"]
    keys = [f"gap-ui:import:{run['sources']['ui_import_fingerprint']}", f"gap-ui:mutation:{run['id']}"]
    with psycopg.connect(DSN) as other:
        for key in keys:
            assert other.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))", (f"{schema}:{key}",)).fetchone()[0] is False
            assert other.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))", (f"different_schema:{key}",)).fetchone()[0] is True


@pytest.mark.parametrize("empty", [False, True])
def test_check_exact_then_honest_partial_when_taxonomy_missing_or_empty(conn, monkeypatch, empty):
    if empty:
        taxonomy(conn, empty=True)
    run = imported(conn)
    monkeypatch.setattr(gp, "card", gp_card)
    fake = FakeRS()
    monkeypatch.setattr(jobs, "RuStoreClient", lambda: fake)
    queued = jobs.enqueue(conn, run["id"], operation="check")
    summary = jobs.work(conn, run["id"])
    assert summary["done"] == 2 and fake.closed
    result = task(conn, queued["id"])["result"]["items"]["com.gp.one"]
    assert "exact" in result and "analogs" not in result and result["partial"] is True
    assert run_state(conn, run)["status"] == "partial"
    assert any(call[0] == "search" for call in fake.calls)
    assert conn.execute("SELECT * FROM games").fetchall() == []


def test_real_matchers_mocked_store_flow_and_recompute_only(conn, monkeypatch):
    taxonomy(conn)
    run = imported(conn)
    monkeypatch.setattr(gp, "card", gp_card)
    package = "com.rs.analog"
    raw = rs_card(package)
    fake = FakeRS(cards={package: raw}, apps=[raw])
    monkeypatch.setattr(jobs, "RuStoreClient", lambda: fake)
    check = jobs.enqueue(conn, run["id"], operation="check")
    assert jobs.work(conn, run["id"])["done"] == 2
    result = task(conn, check["id"])["result"]["items"]["com.gp.one"]
    assert "exact" in result and "analogs" in result
    links = conn.execute("SELECT * FROM v_gap_links").fetchall()
    assert len(links) == 1 and links[0]["relation"] == "direct_analog" and links[0]["effective_state"] == "proposed"
    assert conn.execute("SELECT * FROM games").fetchall() == []
    before = list(fake.calls)

    def forbidden(*a, **kw):
        pytest.fail("recompute must not run exact")

    monkeypatch.setattr(exact.ExactMatcher, "match", forbidden)
    queued = jobs.enqueue(conn, run["id"], operation="recompute")
    assert jobs.work(conn, run["id"])["done"] == 1
    assert task(conn, queued["id"])["status"] == "done" and fake.calls == before


def test_matcher_run_status_cannot_undo_cancel_and_pending_work_is_not_finished(conn, monkeypatch):
    taxonomy(conn)
    run = imported(conn, "com.a\ncom.b")
    monkeypatch.setattr(gp, "card", gp_card)
    jobs.work(conn, run["id"])
    queued = jobs.enqueue(conn, run["id"], operation="recompute")
    seen = []

    def match(self, app_id, *, force=False):
        seen.append(app_id)
        jobs.control(conn, run["id"], "cancel")
        store.set_run_status(self.conn, run["id"], "finished")
        self.conn.commit()
        assert run_state(conn, run)["status"] == "cancelled"
        return {"search": {"complete": True}}

    monkeypatch.setattr(analogs.AnalogMatcher, "match", match)
    jobs.work(conn, run["id"])
    assert seen == ["com.a"] and task(conn, queued["id"])["status"] == "cancelled"
    assert run_state(conn, run)["status"] == "cancelled"


def test_manual_link_verified_proposal_and_no_auto_confirmation(conn, monkeypatch):
    run = imported(conn)
    monkeypatch.setattr(gp, "card", gp_card)
    fake = FakeRS(cards={"com.rs.game": rs_card("com.rs.game")})
    monkeypatch.setattr(jobs, "RuStoreClient", lambda: fake)
    queued = jobs.enqueue(conn, run["id"], operation="manual_link", app_ids=["com.gp.one"],
                          package="com.rs.game", relation="direct_analog", author=" QA ", basis=" played ")
    jobs.work(conn, run["id"])
    assert task(conn, queued["id"])["status"] == "done"
    link = conn.execute("SELECT * FROM v_gap_links").fetchone()
    assert link["effective_state"] == "proposed" and link["evidence"]["manual"] == {"author": "QA", "basis": "played"}
    assert link["evidence"]["card_verified"] is True
    assert conn.execute("SELECT * FROM gap_decisions").fetchall() == []
    assert conn.execute("SELECT * FROM games").fetchall() == []


@pytest.mark.parametrize("relation,decided", [("same_package", False), ("other_build", False),
                                              ("possible_match", False), ("related", True)])
def test_manual_link_keeps_protected_or_decided_pair(conn, monkeypatch, relation, decided):
    run = imported(conn)
    monkeypatch.setattr(gp, "card", gp_card)
    fake = FakeRS(cards={"com.rs.game": rs_card("com.rs.game")})
    monkeypatch.setattr(jobs, "RuStoreClient", lambda: fake)
    old = store.upsert_link(conn, run["id"], "com.gp.one", "com.rs.game", relation, evidence={"old": True})
    if decided:
        store.decide_link(conn, "com.gp.one", "com.rs.game", "confirmed", run_id=run["id"])
    queued = jobs.enqueue(conn, run["id"], operation="manual_link", app_ids=["com.gp.one"],
                          package="com.rs.game", relation="direct_analog", author="QA", basis="manual")
    assert jobs.work(conn, run["id"])["failed"] == 1
    assert "конфликт" in task(conn, queued["id"])["error"]
    assert conn.execute("SELECT * FROM gap_links WHERE id = %s", (old["id"],)).fetchone() == old


@pytest.mark.parametrize("raw", [None, {"packageName": "com.rs.other", "appType": "GAMES"},
                                 {"packageName": "com.rs.game", "appType": "APPLICATION"}])
def test_manual_link_rejects_unverified_card(conn, monkeypatch, raw):
    run = imported(conn)
    monkeypatch.setattr(gp, "card", gp_card)
    monkeypatch.setattr(jobs, "RuStoreClient", lambda: FakeRS(cards={"com.rs.game": raw}))
    queued = jobs.enqueue(conn, run["id"], operation="manual_link", app_ids=["com.gp.one"],
                          package="com.rs.game", relation="related", author="QA", basis="manual")
    assert jobs.work(conn, run["id"])["failed"] == 1
    assert task(conn, queued["id"])["error"]
    assert conn.execute("SELECT * FROM gap_links").fetchall() == []


@pytest.mark.parametrize("overrides", [{"app_ids": None}, {"app_ids": []}, {"app_ids": ["com.a", "com.b"]},
                                       {"package": "https://evil.test"}, {"relation": "same_package"},
                                       {"author": ""}, {"basis": ""}])
def test_manual_validation_is_offline(conn, overrides):
    run = imported(conn, "com.a\ncom.b")
    args = {"operation": "manual_link", "app_ids": ["com.a"], "package": "com.rs", "relation": "related",
            "author": "QA", "basis": "manual", **overrides}
    with pytest.raises(ValueError):
        jobs.enqueue(conn, run["id"], **args)
    assert conn.execute("SELECT count(*) AS n FROM gap_tasks").fetchone()["n"] == 1


def test_card_and_request_budgets_bound_failures_without_automatic_retry(conn, monkeypatch):
    run = imported(conn, "com.a\ncom.b\ncom.c")
    conn.execute("UPDATE gap_runs SET budget = budget || %s WHERE id = %s", (Jsonb({"cards": 1, "rs_cards": 1}), run["id"]))
    gp_calls = []
    monkeypatch.setattr(gp, "card", lambda app, **kw: gp_calls.append(app) or gp_card(app))
    fake = FakeRS(error=RuntimeError("blocked"))
    monkeypatch.setattr(jobs, "RuStoreClient", lambda: fake)
    queued = jobs.enqueue(conn, run["id"], operation="check")
    jobs.work(conn, run["id"])
    assert gp_calls == ["com.a"]
    assert len([c for c in fake.calls if c[0] == "card"]) == 1
    assert all(c[2] == 1 for c in fake.calls if c[0] == "search")
    assert task(conn, queued["id"])["result"]["partial"] is True
    before = list(fake.calls)
    jobs.work(conn, run["id"])
    assert fake.calls == before
    assert conn.execute("SELECT * FROM games").fetchall() == []


def test_work_all_and_dry_run_cli_without_database_or_clients(conn, monkeypatch, capsys):
    first, second = imported(conn, "com.a"), imported(conn, "com.b")
    monkeypatch.setattr(gp, "card", gp_card)
    summary = jobs.work(conn)
    assert summary["run_ids"] == [first["id"], second["id"]] and summary["done"] == 2

    def forbidden(*a, **kw):
        pytest.fail("dry run connected to DB")

    monkeypatch.setattr(cli.db, "connect", forbidden)
    assert cli.main(SimpleNamespace(gap_cmd="work", run_id=first["id"], apply=False)) == 0
    assert "--apply" in capsys.readouterr().out


def test_cli_parser_has_work_and_apply_gate(monkeypatch, capsys):
    from rustore_catalog import __main__

    monkeypatch.setattr(cli.db, "connect", lambda: pytest.fail("dry-run DB connection"))
    monkeypatch.setattr("sys.argv", ["rustore_catalog", "gap", "work", "--run-id", "2"])
    with pytest.raises(SystemExit) as exc:
        __main__.main()
    assert exc.value.code == 0
    assert '"run_id": 2' in capsys.readouterr().out

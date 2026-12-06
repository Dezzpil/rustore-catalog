"""HTTP-раздел разбора: роутер подключён до catch-all SPA, гейт отдаёт 409 структурированно.

Все проверки идут в песочнице: `tests/sandbox.py` создаёт отдельную схему, а
`settings.database_url` переключается на неё через `options=-csearch_path`.
Живая схема `public` не затрагивается ни одним запросом.
"""

from __future__ import annotations

import sys

import pytest
from fastapi.testclient import TestClient

from rustore_catalog import __main__ as cli
from rustore_catalog import api, db, live
from rustore_catalog.analysis import live as analysis_live
from rustore_catalog.analysis import results
from rustore_catalog.config import settings
from tests import sandbox

SCHEMA = "analysis_api_probe"

CANDIDATE = sandbox.PACKAGE
MULTIPLAYER = "com.example.mmo"
UNTAGGED = "com.example.untagged"
MISSING = "com.example.missing"

TAG_LABELS = {1: "Головоломки", 39: "Многопользовательская игра", 73: "Соревновательная"}

# Заглушка `games` из песочницы держит только имя пакета: маршрутам разбора и
# фильтру каталога нужны колонки карточки, поэтому достраиваем их в своей схеме.
_EXTEND_SQL = """
ALTER TABLE games
    ADD COLUMN name TEXT,
    ADD COLUMN url TEXT,
    ADD COLUMN short_description TEXT,
    ADD COLUMN company_name TEXT,
    ADD COLUMN main_category TEXT,
    ADD COLUMN price NUMERIC,
    ADD COLUMN age_rating TEXT,
    ADD COLUMN rating_avg NUMERIC,
    ADD COLUMN rating_votes INTEGER,
    ADD COLUMN downloads_text TEXT,
    ADD COLUMN downloads_bucket BIGINT,
    ADD COLUMN weekly_downloads INTEGER,
    ADD COLUMN monthly_downloads INTEGER,
    ADD COLUMN version_name TEXT,
    ADD COLUMN app_updated_at TIMESTAMPTZ,
    ADD COLUMN icon_url TEXT,
    ADD COLUMN file_size BIGINT,
    ADD COLUMN raw JSONB;
CREATE TABLE tags (id INTEGER PRIMARY KEY, label TEXT NOT NULL);
CREATE TABLE game_categories (package_name TEXT, category_id TEXT);
"""


def _sandbox_url(schema: str) -> str:
    """Строка подключения, привязанная к схеме песочницы через libpq `options`."""
    base = settings.database_url
    sep = "&" if "?" in base else "?"
    return f"{base}{sep}options=-csearch_path%3D{schema}"


def _add_game(conn, package_name: str, *, tags=(), category="puzzle", monthly=5000, bucket=100_000,
              votes=500, file_size=6 * 1024 * 1024, company="Издатель"):
    conn.execute(
        """INSERT INTO games (package_name, name, url, short_description, company_name, main_category,
               price, age_rating, rating_avg, rating_votes, downloads_text, downloads_bucket,
               weekly_downloads, monthly_downloads, version_name, icon_url, file_size, raw)
           VALUES (%(pkg)s, %(name)s, %(url)s, %(short)s, %(company)s, %(category)s,
               0, '6+', 4.5, %(votes)s, '100 тыс.', %(bucket)s,
               1200, %(monthly)s, '1.4.2', %(icon)s, %(size)s, %(raw)s)""",
        {
            "pkg": package_name,
            "name": f"Игра {package_name}",
            "url": f"https://www.rustore.ru/catalog/app/{package_name}",
            "short": "короткое описание",
            "company": company,
            "category": category,
            "votes": votes,
            "bucket": bucket,
            "monthly": monthly,
            "icon": None,
            "size": file_size,
            "raw": '{"verCode": 142}',
        },
    )
    conn.execute(
        "INSERT INTO game_categories(package_name, category_id) VALUES (%s, %s)", (package_name, category)
    )
    for tag_id in tags:
        conn.execute(
            "INSERT INTO tags(id, label) VALUES (%s, %s) ON CONFLICT (id) DO NOTHING",
            (tag_id, TAG_LABELS[tag_id]),
        )
        conn.execute(
            "INSERT INTO game_tags(package_name, tag_id) VALUES (%s, %s)", (package_name, tag_id)
        )


def _seed(conn):
    conn.execute(_EXTEND_SQL)
    # Песочница кладёт одну игру-заглушку под внешние ключи: заменяем её своими
    conn.execute("DELETE FROM games")
    _add_game(conn, CANDIDATE, tags=(1,), company="Одиночка")
    _add_game(conn, MULTIPLAYER, tags=(39,), company="Студия")
    _add_game(conn, UNTAGGED, tags=(), company="Студия")
    conn.commit()


def _new_job(conn, package_name: str, status: str = "done", **extra) -> dict:
    cols = ["package_name", "mode", "status"] + list(extra)
    vals = [package_name, "scan", status] + list(extra.values())
    placeholders = ", ".join(["%s"] * len(cols))
    return conn.execute(
        f"INSERT INTO analysis_jobs({', '.join(cols)}) VALUES ({placeholders}) RETURNING *", vals
    ).fetchone()


def _add_result(conn, package_name: str, **over) -> tuple[dict, int]:
    job = _new_job(conn, package_name)
    fields = {
        "job_id": job["id"],
        "package_name": package_name,
        "mode": "scan",
        "status": "ok",
        "taxonomy_version": None,
        "core_loop": "Перекладывает фигуры в стакан",
        "primary_mechanic": "falling_blocks",
        "mechanic_tags": ["falling_blocks"],
        "ad_formats": ["rewarded"],
        "mvp_person_days": 12,
        "coverage_percent": 60,
        "duration_sec": 274,
        "actions_used": 41,
    }
    fields.update(over)
    cols = ", ".join(fields)
    placeholders = ", ".join(["%s"] * len(fields))
    row = conn.execute(
        f"INSERT INTO analysis_results({cols}) VALUES ({placeholders}) RETURNING id", list(fields.values())
    ).fetchone()
    conn.commit()
    return job, row["id"]


def _add_evidence(conn, result_id: int, evidence_id: str, path, **over) -> None:
    fields = {
        "result_id": result_id,
        "evidence_id": evidence_id,
        "kind": "frame",
        "ordinal": 0,
        "path": path,
        "caption": "основное действие",
        "claim_count": 1,
        "suppressed": False,
        "suppress_reason": None,
    }
    fields.update(over)
    cols = ", ".join(fields)
    placeholders = ", ".join(["%s"] * len(fields))
    conn.execute(f"INSERT INTO analysis_evidence({cols}) VALUES ({placeholders})", list(fields.values()))
    conn.commit()


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Схема песочницы + переключённые на неё настройки. Всё удаляется в teardown."""
    if not sandbox.db_available():
        pytest.skip("no database reachable")
    with sandbox.sandbox_conn(SCHEMA) as conn:
        _seed(conn)
        monkeypatch.setattr(settings, "database_url", _sandbox_url(SCHEMA))
        monkeypatch.setattr(settings, "analysis_session_dir", str(tmp_path))
        yield conn


@pytest.fixture
def client(env):
    with TestClient(api.app) as test_client:
        yield test_client


def test_analysis_routes_are_not_swallowed_by_spa_catch_all(client):
    """Регрессия: `app.include_router` обязан стоять до `/{full_path:path}`."""
    paths = [route.path for route in api.app.routes if hasattr(route, "path")]
    spa_at = paths.index("/{full_path:path}")
    analysis_paths = [p for p in paths if p.startswith("/api/analysis")]
    # 15 строк таблицы плана — это 18 маршрутов: у jobs, devices и control по два метода;
    # девятнадцатый — список тегов механик, без которого релиз таксономии не собрать
    assert len(analysis_paths) == 19
    assert all(paths.index(p) < spa_at for p in analysis_paths)

    response = client.get("/api/analysis/drafts")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert "items" in response.json()

    # Catch-all никуда не делся: неизвестный путь раздела отдаёт 404, а не HTML
    assert client.get("/api/analysis/nope").status_code == 404


def test_missing_analysis_schema_answers_503_instead_of_500(monkeypatch):
    """Миграция разбора не применена: подсказка про `migrate`, а не сырой 500."""
    schema = "analysis_api_noschema"
    conn = db.connect()
    try:
        conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        conn.execute(f"CREATE SCHEMA {schema}")
        conn.execute(f"SET search_path = {schema}")
        conn.execute("CREATE TABLE games (package_name TEXT PRIMARY KEY)")
        conn.commit()
        monkeypatch.setattr(settings, "database_url", _sandbox_url(schema))
        with TestClient(api.app) as test_client:
            response = test_client.get("/api/analysis/drafts")
        assert response.status_code == 503
        assert response.json()["detail"]["code"] == "schema_missing"
    finally:
        conn.execute("RESET search_path")
        conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        conn.commit()
        conn.close()


def test_jobs_cli_explains_an_unapplied_schema(monkeypatch):
    """`jobs` схему не применяет: на неприменённой БД он объясняет, что делать, а не падает трейсбеком."""
    schema = "analysis_cli_noschema"
    conn = db.connect()
    try:
        conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        conn.execute(f"CREATE SCHEMA {schema}")
        conn.execute(f"SET search_path = {schema}")
        conn.execute("CREATE TABLE games (package_name TEXT PRIMARY KEY)")
        conn.commit()
        monkeypatch.setattr(settings, "database_url", _sandbox_url(schema))
        monkeypatch.setattr(sys, "argv", ["rustore_catalog", "jobs"])
        with pytest.raises(SystemExit) as excinfo:
            cli.main()
        message = str(excinfo.value)
        assert "python -m rustore_catalog migrate" in message
        assert "analysis_jobs" in message
    finally:
        conn.execute("RESET search_path")
        conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        conn.commit()
        conn.close()


def test_draft_rebuild_list_and_approve(client):
    rebuilt = client.post("/api/analysis/drafts:rebuild")
    assert rebuilt.status_code == 200
    assert rebuilt.json()["rebuilt"] == 2  # мультиплеер отсечён гейтом

    listing = client.get("/api/analysis/drafts").json()
    assert listing["total"] == 2
    by_package = {item["package_name"]: item for item in listing["items"]}
    assert MULTIPLAYER not in by_package
    candidate = by_package[CANDIDATE]
    assert candidate["state"] == "suggested"
    assert candidate["reasons"]
    assert set(candidate["score_parts"]) >= {"demand", "fit", "proof", "studio"}
    assert candidate["titles_by_publisher"] == 1
    assert by_package[UNTAGGED]["score_parts"]["monthly_downloads"] == 5000

    filtered = client.get("/api/analysis/drafts", params={"category": "puzzle"}).json()
    assert filtered["total"] == 2
    assert client.get("/api/analysis/drafts", params={"category": "casual"}).json()["total"] == 0

    approved = client.post("/api/analysis/approve", json={"packages": [CANDIDATE], "mode": "scan"})
    assert approved.status_code == 200
    assert approved.json()["created"] == 1

    jobs = client.get("/api/analysis/jobs").json()
    assert jobs["total"] == 1
    assert jobs["items"][0]["package_name"] == CANDIDATE
    assert jobs["items"][0]["status"] == "pending"
    assert jobs["items"][0]["name"]
    assert jobs["items"][0]["time_budget_sec"] > 0

    states = {i["package_name"]: i["state"] for i in client.get("/api/analysis/drafts").json()["items"]}
    assert states[CANDIDATE] == "approved"


def test_dismiss_moves_candidate_out_of_suggested(client):
    client.post("/api/analysis/drafts:rebuild")
    response = client.post("/api/analysis/dismiss", json={"package": CANDIDATE, "reason": "owner_dismissed"})
    assert response.status_code == 200
    assert response.json()["dismissed"] == 1
    assert response.json()["draft"]["state"] == "dismissed"
    assert any("owner_dismissed" in reason for reason in response.json()["draft"]["reasons"])
    # повторно отклонять нечего: строка уже не suggested
    assert client.post("/api/analysis/dismiss", json={"package": CANDIDATE}).json()["dismissed"] == 0


def test_multiplayer_enqueue_returns_structured_409(client):
    response = client.post("/api/analysis/jobs", json={"package_name": MULTIPLAYER, "mode": "scan"})
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "multiplayer_game"
    assert detail["tags"] == [{"id": 39, "label": "Многопользовательская игра"}]
    assert client.get("/api/analysis/jobs").json()["total"] == 0


def test_duplicate_open_job_returns_409(client):
    first = client.post("/api/analysis/jobs", json={"package_name": CANDIDATE, "mode": "scan"})
    assert first.status_code == 201
    assert first.json()["origin"] == "manual"

    second = client.post("/api/analysis/jobs", json={"package_name": CANDIDATE, "mode": "scan"})
    assert second.status_code == 409
    detail = second.json()["detail"]
    assert detail["code"] == "duplicate_job"
    assert detail["job_id"] == first.json()["id"]


def test_unknown_package_is_404(client):
    response = client.post("/api/analysis/jobs", json={"package_name": MISSING, "mode": "scan"})
    assert response.status_code == 404
    assert MISSING in response.json()["detail"]


def test_cancel_and_retry(client):
    job_id = client.post("/api/analysis/jobs", json={"package_name": CANDIDATE, "mode": "scan"}).json()["id"]

    cancelled = client.post(f"/api/analysis/jobs/{job_id}:cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"

    retried = client.post(f"/api/analysis/jobs/{job_id}:retry")
    assert retried.status_code == 200
    assert retried.json()["status"] == "pending"

    # повторный ретрай из открытого статуса запрещён, отмена несуществующей задачи — 404
    assert client.post(f"/api/analysis/jobs/{job_id}:retry").status_code == 409
    assert client.post("/api/analysis/jobs/99999:cancel").status_code == 404
    assert client.post("/api/analysis/jobs/99999:retry").status_code == 404

    queue = client.get("/api/analysis/jobs", params={"status": "pending"}).json()
    assert queue["total"] == 1


def test_job_rows_point_at_their_result(client, env):
    """У задачи есть результат, и частичный разбор открывается прямо из очереди."""
    _, result_id = _add_result(env, CANDIDATE, status="partial")
    _new_job(env, UNTAGGED, status="pending")
    env.commit()

    rows = {item["package_name"]: item for item in client.get("/api/analysis/jobs").json()["items"]}
    assert rows[CANDIDATE]["result_id"] == result_id
    assert rows[UNTAGGED]["result_id"] is None

    # и сам частичный результат по этому id открывается вместе с причиной
    detail = client.get(f"/api/analysis/results/{result_id}").json()
    assert detail["status"] == "partial"


def test_portfolio_keeps_the_latest_result_even_when_it_is_partial(client, env):
    """Портфель показывает последний разбор игры, а не последний успешный.

    Частичный разбор — тоже работа: он помечен своим `status`, но обязан быть
    виден, иначе разобранная игра молча исчезает из портфеля.
    """
    results.ensure_release(env, "2026.12")
    _, ok_id = _add_result(env, CANDIDATE, taxonomy_version="2026.12", core_loop="первый разбор")
    _, partial_id = _add_result(
        env, CANDIDATE, taxonomy_version="2026.12", status="partial", core_loop="повторный разбор"
    )

    items = client.get("/api/analysis/results").json()["items"]

    assert [item["id"] for item in items] == [partial_id]
    assert items[0]["status"] == "partial"
    assert items[0]["core_loop"] == "повторный разбор"
    assert ok_id != partial_id


def test_results_since_id_feeds_the_notifications(client, env):
    """Лента новых разборов: `since_id` отдаёт то, что появилось после увиденного."""
    results.ensure_release(env, "2026.12")
    _, first = _add_result(env, CANDIDATE, taxonomy_version="2026.12")
    _, second = _add_result(env, UNTAGGED, taxonomy_version="2026.12")

    fresh = client.get("/api/analysis/results", params={"since_id": first}).json()
    assert [item["id"] for item in fresh["items"]] == [second]
    assert fresh["total"] == 1

    assert client.get("/api/analysis/results", params={"since_id": second}).json()["items"] == []


def test_portfolio_filters_and_sort(client, env):
    results.ensure_release(env, "2026.12")
    _add_result(
        env, CANDIDATE, taxonomy_version="2026.12", mechanic_tags=["falling_blocks"],
        mvp_person_days=12, coverage_percent=60, ad_formats=["rewarded"],
    )
    _add_result(
        env, UNTAGGED, taxonomy_version="2026.12", mechanic_tags=["deckbuilder"],
        mvp_person_days=30, coverage_percent=40, ad_formats=["interstitial"], evidence_count=None,
    )

    everything = client.get("/api/analysis/results").json()
    assert everything["total"] == 2
    assert {item["package_name"] for item in everything["items"]} == {CANDIDATE, UNTAGGED}

    assert client.get("/api/analysis/results", params={"mechanic": "deckbuilder"}).json()["total"] == 1
    assert client.get("/api/analysis/results", params={"max_mvp_days": 20}).json()["total"] == 1
    assert client.get("/api/analysis/results", params={"min_coverage": 50}).json()["total"] == 1
    assert client.get("/api/analysis/results", params={"ad_format": "interstitial"}).json()["total"] == 1

    by_days = client.get("/api/analysis/results", params={"sort": "mvp_days"}).json()["items"]
    assert [item["mvp_person_days"] for item in by_days] == [12, 30]
    by_coverage = client.get("/api/analysis/results", params={"sort": "coverage"}).json()["items"]
    assert [item["coverage_percent"] for item in by_coverage] == [60, 40]


def test_result_detail_and_evidence_file(client, env, tmp_path):
    results.ensure_release(env, "2026.12")
    job, result_id = _add_result(env, CANDIDATE, taxonomy_version="2026.12")
    # Писатель (`playctl`) кладёт путь относительно корня разбора вместе с каталогом задачи
    _add_evidence(env, result_id, "F-001", f"{job['id']}/evidence/F-001.png")
    # ...а путь относительно каталога задачи тоже принимается
    _add_evidence(env, result_id, "U-001", "evidence/U-001.xml", kind="uiautomator", ordinal=1)

    detail = client.get(f"/api/analysis/results/{result_id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["core_loop"]
    assert [e["evidence_id"] for e in body["evidence"]] == ["F-001", "U-001"]
    assert body["evidence_count"] == 2  # строка добавлена в обход писателя: считаем по уликам

    session_dir = tmp_path / str(job["id"]) / "evidence"
    session_dir.mkdir(parents=True)
    (session_dir / "F-001.png").write_bytes(b"frame-bytes")
    (session_dir / "U-001.xml").write_text("<hierarchy/>", encoding="utf-8")

    frame = client.get(f"/api/analysis/results/{result_id}/evidence/F-001")
    assert frame.status_code == 200
    assert frame.content == b"frame-bytes"
    assert client.get(f"/api/analysis/results/{result_id}/evidence/U-001").status_code == 200
    assert client.get(f"/api/analysis/results/{result_id}/evidence/F-404").status_code == 404
    assert client.get("/api/analysis/results/99999").status_code == 404


def test_suppressed_evidence_is_410(client, env):
    job, result_id = _add_result(env, CANDIDATE)
    _add_evidence(
        env, result_id, "F-002", None, suppressed=True, suppress_reason="на экране телефон владельца"
    )
    response = client.get(f"/api/analysis/results/{result_id}/evidence/F-002")
    assert response.status_code == 410
    assert "телефон" in response.json()["detail"]


def test_evidence_path_outside_session_dir_is_refused(client, env, tmp_path):
    job, result_id = _add_result(env, CANDIDATE)
    outside = tmp_path.parent / "outside.txt"
    outside.write_text("секрет")
    _add_evidence(env, result_id, "F-003", "../../outside.txt")
    _add_evidence(env, result_id, "F-004", str(outside))

    for evidence_id in ("F-003", "F-004"):
        response = client.get(f"/api/analysis/results/{result_id}/evidence/{evidence_id}")
        assert response.status_code == 403, evidence_id
        assert "секрет" not in response.text


def test_devices_and_control(client, env):
    assert client.get("/api/analysis/devices").json() == []
    assert client.post("/api/analysis/devices/R58M12:reset").status_code == 404

    env.execute(
        """INSERT INTO analysis_devices(serial, kind, status, job_id, android_release, screen, battery_pct)
           VALUES ('R58M12', 'phone', 'quarantine', NULL, '14', '1080x2400', 55)"""
    )
    env.commit()
    devices = client.get("/api/analysis/devices").json()
    assert [d["serial"] for d in devices] == ["R58M12"]
    assert devices[0]["status"] == "quarantine"

    reset = client.post("/api/analysis/devices/R58M12:reset")
    assert reset.status_code == 200
    assert reset.json()["status"] == "free"

    control = client.get("/api/analysis/control").json()
    assert control["paused"] is False
    assert control["halt_file"] is False

    paused = client.post("/api/analysis/control", json={"paused": True, "note": "руки владельца"})
    assert paused.status_code == 200
    assert paused.json()["paused"] is True
    assert paused.json()["note"] == "руки владельца"
    assert client.get("/api/analysis/control").json()["paused"] is True


def test_taxonomy_release_approves_proposed_tags(client, env):
    assert client.get("/api/analysis/taxonomy").json() == []
    env.execute(
        """INSERT INTO mechanic_tags(id, name, status) VALUES ('line_clear', 'Очистка линий', 'proposed')"""
    )
    env.commit()

    released = client.post("/api/analysis/taxonomy:release", json={"include": ["line_clear"], "note": "первый"})
    assert released.status_code == 200
    body = released.json()
    assert body["version"] == settings.analysis_taxonomy_version
    assert body["tag_ids"] == ["line_clear"]
    assert body["tag_count"] == 1

    assert client.get("/api/analysis/taxonomy").json()[0]["version"] == body["version"]
    assert client.post("/api/analysis/taxonomy:release", json={"include": ["nope"]}).status_code == 400
    # тот же релиз повторно не выпускается
    assert client.post("/api/analysis/taxonomy:release", json={"version": body["version"]}).status_code == 409


def test_taxonomy_tags_expose_proposed_slugs_for_release(client, env):
    """Без списка тегов `taxonomy:release {include[]}` нечем собрать."""
    env.execute(
        """INSERT INTO mechanic_tags(id, name, status) VALUES
               ('line_clear', 'Очистка линий', 'proposed'),
               ('deckbuilder', 'Сборка колоды', 'approved')"""
    )
    env.commit()

    tags = client.get("/api/analysis/taxonomy/tags").json()
    assert [t["id"] for t in tags] == ["line_clear", "deckbuilder"]  # proposed первым
    assert client.get("/api/analysis/taxonomy/tags", params={"status": "proposed"}).json()[0]["name"] == "Очистка линий"
    assert client.get("/api/analysis/taxonomy/tags", params={"status": "retired"}).json() == []


def test_stream_emits_analysis_event(client):
    response = client.get("/api/analysis/stream", params={"frames": 1})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.text.startswith("event: analysis\ndata: ")


def test_analysis_badge_answers_header_question(env):
    """Компактный блок для шапки: живая работа есть — счётчики не нулевые."""
    empty = analysis_live.badge(env)
    assert empty == {
        "running": 0,
        "pending": 0,
        "blocked": 0,
        "last_done_at": None,
        "latest_result_id": None,
    }

    _new_job(env, CANDIDATE, status="pending")
    _new_job(env, UNTAGGED, status="blocked")
    _, result_id = _add_result(env, CANDIDATE)
    env.commit()
    badge = analysis_live.badge(env)
    assert badge["pending"] == 1
    assert badge["blocked"] == 1
    assert badge["running"] == 0
    assert badge["last_done_at"] is None
    # Шапка узнаёт про новый разбор по id, не запрашивая портфель целиком.
    assert badge["latest_result_id"] == result_id

    snapshot = analysis_live.build_snapshot()
    assert set(snapshot) >= {"queue", "devices", "drafts", "results", "control", "running_jobs", "tick_sec"}
    assert snapshot["queue"]["pending"] == 1
    assert snapshot["tick_sec"] == settings.analysis_tick_sec


def test_live_snapshot_carries_analysis_badge():
    """Монитор обхода не падает, даже если схема разбора ещё не применена."""
    if not sandbox.db_available():
        pytest.skip("no database reachable")
    snapshot = live.build_snapshot()
    assert set(snapshot["analysis"]) == {
        "running",
        "pending",
        "blocked",
        "last_done_at",
        "latest_result_id",
    }


def test_catalog_filters_use_gate(env, client):
    """Фильтр каталога: single_player, mp_signal и untagged решаются гейтом."""
    everything = client.get("/api/games").json()
    assert everything["total"] == 3

    single = client.get("/api/games", params={"single_player": True}).json()
    assert {i["package_name"] for i in single["items"]} == {CANDIDATE, UNTAGGED}

    hard = client.get("/api/games", params={"mp_signal": "hard"}).json()
    assert [i["package_name"] for i in hard["items"]] == [MULTIPLAYER]

    assert client.get("/api/games", params={"mp_signal": "soft"}).json()["total"] == 0
    assert client.get("/api/games", params={"mp_signal": "observed"}).json()["total"] == 0

    untagged = client.get("/api/games", params={"untagged": True}).json()
    assert [i["package_name"] for i in untagged["items"]] == [UNTAGGED]
    assert client.get("/api/games", params={"untagged": False}).json()["total"] == 2


def test_portfolio_can_be_pinned_to_one_taxonomy_release(env, client):
    """Разборы разных релизов таксономии не сравнить: набор slug'ов между релизами меняется."""
    results.ensure_release(env, "2026.11")
    results.ensure_release(env, "2026.12")
    _add_result(env, CANDIDATE, taxonomy_version="2026.11")
    _add_result(env, UNTAGGED, taxonomy_version="2026.12")

    everything = client.get("/api/analysis/results").json()
    assert {i["package_name"] for i in everything["items"]} == {CANDIDATE, UNTAGGED}
    assert {i["taxonomy_version"] for i in everything["items"]} == {"2026.11", "2026.12"}

    pinned = client.get("/api/analysis/results", params={"taxonomy": "2026.12"}).json()
    assert [i["package_name"] for i in pinned["items"]] == [UNTAGGED]
    assert pinned["total"] == 1

    assert client.get("/api/analysis/results", params={"taxonomy": "2027.01"}).json()["items"] == []

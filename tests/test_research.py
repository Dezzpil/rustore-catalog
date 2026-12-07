import base64
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rustore_catalog import db, parser, research
from rustore_catalog.analysis import queue
from rustore_catalog.api import app

PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAACklEQVR4nGNgAAIAAAUAAen63NgAAAAASUVORK5CYII="


@pytest.fixture
def client(conn, monkeypatch):
    @contextmanager
    def connection():
        yield conn

    monkeypatch.setattr(db, "connection", connection)
    return TestClient(app)


def test_recommendations_from_rustore_fixture():
    html = (Path(__file__).parent / "fixtures" / "app_page.html").read_text()
    matches = parser.parse_recommendations(html)
    assert len(matches) == 24
    assert matches[0] == {"package": "ru.car.jamp", "name": "Автомобильная пробка"}
    assert parser.parse_recommendations("<html></html>") is None


@pytest.mark.parametrize(
    ("overrides", "status"),
    [
        ({}, "eligible"), ({"monthly_downloads": 100000}, "eligible"),
        ({"monthly_downloads": 999}, "excluded"), ({"monthly_downloads": 100001}, "excluded"),
        ({"file_size": 200000001}, "excluded"), ({"file_size": None}, "unknown"),
        ({"age_rating": "12+"}, "excluded"), ({"age_rating": "16+"}, "excluded"),
        ({"age_rating": "18+"}, "excluded"), ({"aggregator": {"source": "test"}}, "excluded"),
        ({"app_type": "APPS"}, "excluded"), ({"monthly_downloads": None}, "unknown"),
    ],
)
def test_filters(overrides, status):
    card = {"monthly_downloads": 1000, "file_size": 200000000, "age_rating": "6+",
            "aggregator": None, "app_type": "GAMES", **overrides}
    assert research.eligibility(card)[0] == status


def test_research_flow_waits_for_choice_and_preserves_agent_outputs(client, conn, add_game):
    root, other, clone, analog, stray = "test.root", "test.other", "test.clone", "test.analog", "test.stray"
    for package, monthly in [(root, 4000), (other, 5000), (clone, 8000), (analog, 11000), (stray, 12000)]:
        add_game(package, monthly=monthly)
    conn.execute("UPDATE games SET age_rating='6+'")
    conn.execute("INSERT INTO categories(id,source_id,name) VALUES ('puzzle','puzzle','Головоломки'),('casual','casual','Казуальные')")
    for package in (root, other):
        conn.execute("INSERT INTO game_categories VALUES (%s,'puzzle'),(%s,'casual')", (package, package))
    conn.execute("INSERT INTO game_categories VALUES (%s,'puzzle')", (stray,))
    response = client.post("/api/researches", json={"genres": ["puzzle", "casual"]})
    assert response.status_code == 201
    research_id = response.json()["id"]
    url = f"/api/researches/{research_id}"
    assert {g["package"] for g in client.get(url).json()["games"]} == {root, other}

    def post(path, body, expected=200):
        response = client.post(url + path, json=body)
        assert response.status_code == expected, response.text
        return response.json()

    post("/shortlist", {"candidates": [{"package": p, "note": "Свой тип головоломки"} for p in (root, other)]})
    assert client.get(url + "/prompts/deep").status_code == 409
    post("/select", {"package": root}, 409)
    post("/finish-collection", {}, 409)

    def card(package, *matches, status=None):
        body = {"package": package, "source": "web", "status": status or ("found" if matches else "empty"),
                "note": "Карточка просмотрена", "recommendations": [{"package": p, "name": p} for p in matches]}
        post("/cards", body)
        return body

    def relation(package, label):
        post("/relations", {"candidate": root, "package": package, "relation": label, "note": "Описание сходства"})

    duplicate = card(root, clone, analog, clone)
    post("/cards", duplicate)
    card(other)
    relation(clone, "clone")
    relation(analog, "analog")
    card(clone, root, analog)
    card(analog, status="unavailable")
    post("/finish-collection", {})
    run = client.get(url).json()
    assert run["stage"] == "choose"
    assert [c["package"] for c in run["candidates"]] == [other, root]
    assert run["candidates"][1]["counts"] == {"clone": 1, "analog": 1}
    assert run["candidates"][1]["gaps"] == [analog]
    assert len([e for e in run["events"] if e["kind"] == "card"]) == 4
    assert run["targets"] == []
    assert client.get(url + "/prompts/deep").status_code == 409

    post("/select", {"package": root})
    run = client.get(url).json()
    assert run["selected_package"] == root
    assert not run["analysis_scope_confirmed"]
    assert client.get(url + "/prompts/deep").status_code == 409
    post("/finish-deep", {"gaps": "Проверка этапа"}, 409)
    legacy = queue.enqueue_research(conn, research_id, clone, 3)
    conn.execute(
        "INSERT INTO research_targets(research_id,package,position,job_id) VALUES (%s,%s,3,%s)",
        (research_id, clone, legacy["id"]),
    )
    scan = conn.execute(
        """INSERT INTO analysis_jobs(package_name,mode,research_id) VALUES (%s,'scan',%s)
           RETURNING id""", (analog, research_id),
    ).fetchone()
    conn.execute(
        "INSERT INTO research_targets(research_id,package,position,job_id) VALUES (%s,%s,4,%s)",
        (research_id, analog, scan["id"]),
    )
    assert queue.claim(conn, research_id=research_id) is None
    post("/analysis-scope", {"analogs": [clone, analog]}, 422)
    post("/analysis-scope", {"analogs": [analog]})
    post("/analysis-scope", {"analogs": [analog]})
    run = client.get(url).json()
    assert run["analysis_scope_confirmed"]
    assert [t["package"] for t in run["targets"]] == [root, analog]
    assert len([e for e in run["events"] if e["kind"] == "analysis_scope_confirmed"]) == 1
    closed = conn.execute(
        "SELECT status FROM analysis_jobs WHERE id=ANY(%s) ORDER BY id", ([legacy["id"], scan["id"]],),
    ).fetchall()
    assert [row["status"] for row in closed] == ["cancelled", "cancelled"]
    assert all(t["job_id"] is None for t in run["targets"])
    with pytest.raises(queue.JobNotRetryableError):
        queue.retry(conn, legacy["id"])
    prompt = client.get(url + "/prompts/deep?download=true")
    assert prompt.headers["content-disposition"].startswith("attachment")
    assert "разрешает самостоятельно устанавливать" in prompt.text
    assert "игры из этого списка прямо из приложения RuStore" in prompt.text
    assert prompt.text == client.get(url + "/prompts/deep").text
    assert clone not in prompt.text
    assert client.get(url + "/prompts/idea").status_code == 409

    job = queue.enqueue_research(conn, research_id, root, 0)
    conn.execute("UPDATE research_targets SET job_id=%s WHERE research_id=%s AND package=%s", (job["id"], research_id, root))
    assert queue.claim(conn) is None
    assert queue.claim(conn, research_id=research_id)["id"] == job["id"]
    result_id = conn.execute(
        """INSERT INTO analysis_results(job_id,package_name,mode,status)
           VALUES (%s,%s,'deep_dive','ok') RETURNING id""", (job["id"], root),
    ).fetchone()["id"]
    queue.finish(conn, job["id"], "done")
    assert client.get("/api/researches").json()[0]["counts"]["done"] == 1
    post("/finish-deep", {}, 409)
    post("/finish-deep", {"gaps": "Один аналог временно недоступен на устройстве"})
    assert client.get(url + "/prompts/idea").status_code == 200
    image = {"mime": "image/png", "tool": "model", "caption": "Зарисовка", "base64_data": PNG}
    asset_id = post("/assets", image, 201)["id"]
    assert post("/assets", image, 201)["id"] == asset_id
    assert client.get(url + f"/assets/{asset_id}").content == base64.b64decode(PNG)
    fields = ("overview", "mechanics", "mechanic_variations", "common_mechanics", "visuals", "screens",
              "ads", "weaknesses", "missing", "differentiators", "keep", "improve")
    report = {name: "Наблюдения и выводы" for name in fields}
    report["concepts"] = [
        {"title": name, "description": "Собственная механика", "asset_ids": [asset_id]}
        for name in ("Сад", "Чертёж")
    ]
    report["result_ids"] = [result_id]
    version = post("/reports", report, 201)["id"]
    assert post("/reports", report, 201)["id"] == version
    run = client.get(url).json()
    assert run["stage"] == "complete"
    assert run["reports"][0]["content"] == report


def test_single_game_still_requires_explicit_choice(client, add_game):
    add_game("test.game")
    row = client.post("/api/researches", json={"package": "test.game"}).json()
    url = f"/api/researches/{row['id']}"
    run = client.get(url).json()
    assert run["stage"] == "collect"
    assert run["candidates"][0]["pending"] == ["test.game"]
    assert client.post(url + "/cards", json={
        "package": "test.game", "status": "no_section", "source": "android", "note": "Блок отсутствует",
    }).status_code == 200
    unresolved = [{"position": 2, "name": "Пазлы", "note": "Одноимённые карточки в каталоге"}]
    assert client.post(url + "/cards", json={
        "package": "test.game", "status": "found", "source": "android", "note": "Карусель проверена",
        "unresolved": unresolved,
    }).status_code == 200
    run = client.get(url).json()
    assert run["cards"][0]["unresolved"] == unresolved
    assert run["candidates"][0]["gaps"] == ["test.game"]
    assert client.post(url + "/finish-collection", json={}).status_code == 200
    assert client.get(url).json()["stage"] == "choose"
    assert client.get(url + "/prompts/deep").status_code == 409


def test_owner_reviews_similarity_and_reopens_new_branch(client, add_game):
    seed, other = "test.root", "test.branch"
    add_game(seed)
    research_id = client.post("/api/researches", json={"package": seed}).json()["id"]
    url = f"/api/researches/{research_id}"
    image = "https://static.rustore.ru/icon.webp"
    recommendation = {"package": other, "name": "Другая игра", "preview": {"icon_url": image}}
    assert client.post(url + "/cards", json={
        "package": seed, "status": "found", "source": "web", "note": "Список", "recommendations": [recommendation],
    }).status_code == 200
    assert client.post(url + "/relations", json={
        "candidate": seed, "package": other, "relation": "unrelated", "note": "Оценка агента",
    }).status_code == 200
    assert client.post(url + "/finish-collection", json={}).status_code == 200
    assert client.get(url + "/prompts/deep").status_code == 409
    change = {"candidate": seed, "package": other, "relation": "analog", "note": "Проверено владельцем",
              "previous_relation": "unrelated", "previous_note": "Оценка агента"}
    assert client.post(url + "/review-relation", json=change).json() == {"stage": "collect"}
    assert client.post(url + "/review-relation", json=change).status_code == 409
    response = client.post(url + "/relations", json={
        "candidate": seed, "package": other, "relation": "unrelated", "note": "Старая оценка агента",
    })
    assert response.json()["preserved_review"]
    run = client.get(url).json()
    assert run["candidates"][0]["pending"] == [other]
    assert run["candidates"][0]["counts"] == {"analog": 1}
    assert next(g["card"] for g in run["games"] if g["package"] == other)["icon_url"] == image
    assert run["events"][-1]["detail"]["previous_note"] == "Оценка агента"

    assert client.post(url + "/cards", json={
        "package": other, "status": "empty", "source": "web", "note": "Список пуст",
    }).status_code == 200
    assert client.post(url + "/finish-collection", json={}).status_code == 200
    assert client.post(url + "/select", json={"package": seed}).status_code == 200
    assert client.post(url + "/analysis-scope", json={"analogs": [other]}).status_code == 200
    assert [t["package"] for t in client.get(url).json()["targets"]] == [seed, other]
    change.update(relation="uncertain", note="Нужна дополнительная проверка",
                  previous_relation="analog", previous_note="Проверено владельцем")
    assert client.post(url + "/review-relation", json=change).json() == {"stage": "deep"}
    assert [t["package"] for t in client.get(url).json()["targets"]] == [seed]
    assert client.get(url + "/prompts/deep").status_code == 409
    assert client.post(url + "/analysis-scope", json={"analogs": []}).status_code == 200
    assert other not in client.get(url + "/prompts/deep").text


def test_cli_stops_before_touching_device_without_confirmed_scope(client, add_game, monkeypatch):
    from rustore_catalog import research_cli
    from rustore_catalog.config import settings

    seed = "test.scope"
    add_game(seed)
    research_id = client.post("/api/researches", json={"package": seed}).json()["id"]
    url = f"/api/researches/{research_id}"
    assert client.post(url + "/cards", json={
        "package": seed, "status": "empty", "source": "web", "note": "Список пуст",
    }).status_code == 200
    assert client.post(url + "/finish-collection", json={}).status_code == 200
    assert client.post(url + "/select", json={"package": seed}).status_code == 200
    monkeypatch.setattr(settings, "analysis_enabled", True)
    monkeypatch.setattr(research_cli, "_import_missing_cards", lambda *_: pytest.fail("Запущена подготовка задач"))
    monkeypatch.setattr(research_cli.worker, "run", lambda **_: pytest.fail("Запущен воркер"))
    assert research_cli.deep(research_id) == 2


def test_analysis_scope_ranks_analogs_and_enforces_limit(client, add_game):
    seed = "test.root"
    add_game(seed)
    research_id = client.post("/api/researches", json={"package": seed}).json()["id"]
    url = f"/api/researches/{research_id}"
    a, b, c, d, e, f = analogs = [f"test.analog{i}" for i in range(6)]
    stats = {
        a: {"rating_avg": 4.9, "rating_votes": 12, "monthly_downloads": 800},
        b: {"rating_avg": 4.9, "rating_votes": 20, "monthly_downloads": 400},
        c: {"rating_avg": 4.9, "rating_votes": 20, "monthly_downloads": 700},
        d: {"rating_avg": 4.2, "rating_votes": 600},
        e: {"rating_avg": 4.3, "rating_votes": 100},
        f: {"rating_votes": 1000},
    }

    def post(path, body):
        return client.post(url + path, json=body)

    assert post("/cards", {
        "package": seed, "source": "web", "status": "found", "note": "Список",
        "recommendations": [{"package": pkg, "name": pkg, "preview": stats[pkg]} for pkg in analogs],
    }).status_code == 200
    for pkg in analogs:
        assert post("/relations", {
            "candidate": seed, "package": pkg, "relation": "analog", "note": "Отличие механики",
        }).status_code == 200
        assert post("/cards", {
            "package": pkg, "source": "web", "status": "empty", "note": "Список пуст",
        }).status_code == 200
    assert post("/finish-collection", {}).status_code == 200
    assert post("/select", {"package": seed}).status_code == 200
    assert client.get(url).json()["candidates"][0]["ranked_analogs"] == [c, b, a, e, d, f]
    assert post("/analysis-scope", {"analogs": analogs}).status_code == 422
    assert post("/analysis-scope", {"analogs": analogs, "limit": 10}).status_code == 200
    assert [t["package"] for t in client.get(url).json()["targets"]] == [seed, c, b, a, e, d, f]


def _research_with_clone(client, add_game):
    """Исследование с одной игрой один в один и одним аналогом."""
    root, clone, analog = "test.root", "test.clone", "test.analog"
    for package in (root, clone, analog):
        add_game(package)
    research_id = client.post("/api/researches", json={"package": root}).json()["id"]
    url = f"/api/researches/{research_id}"
    client.post(url + "/cards", json={
        "package": root, "source": "web", "status": "found", "note": "Список",
        "recommendations": [{"package": clone, "name": clone}, {"package": analog, "name": analog}],
    })
    for package, relation in ((clone, "clone"), (analog, "analog")):
        client.post(url + "/relations", json={
            "candidate": root, "package": package, "relation": relation, "note": "Сходство",
        })
        client.post(url + "/cards", json={
            "package": package, "source": "web", "status": "empty", "note": "Список пуст",
        })
    client.post(url + "/finish-collection", json={})
    client.post(url + "/select", json={"package": root})
    return research_id, url, root, clone, analog


def test_analysis_scope_accepts_explicit_list_with_clones(client, add_game):
    """Владелец может задать список сам: клоны в нём разбираются сканом."""
    research_id, url, root, clone, analog = _research_with_clone(client, add_game)
    response = client.post(url + "/analysis-scope", json={"packages": [root, clone, analog]})
    assert response.status_code == 200, response.text
    assert [t["package"] for t in client.get(url).json()["targets"]] == [root, clone, analog]


def test_analysis_scope_rejects_games_outside_the_research(client, add_game):
    research_id, url, root, clone, analog = _research_with_clone(client, add_game)
    response = client.post(url + "/analysis-scope", json={"packages": [root, "test.stray"]})
    assert response.status_code == 422


def test_deep_cli_runs_clones_as_scan(client, conn, add_game, monkeypatch):
    """Один в один — скан, остальные — глубокий разбор."""
    from rustore_catalog import research_cli
    from rustore_catalog.config import settings

    research_id, url, root, clone, analog = _research_with_clone(client, add_game)
    assert client.post(url + "/analysis-scope", json={"packages": [root, clone, analog]}).status_code == 200
    monkeypatch.setattr(settings, "analysis_enabled", True)
    monkeypatch.setattr(research_cli, "_import_missing_cards", lambda *_: None)
    monkeypatch.setattr(research_cli.worker, "run", lambda **_: 0)

    assert research_cli.deep(research_id) == 1
    jobs = conn.execute(
        "SELECT package_name, mode FROM analysis_jobs WHERE research_id=%s ORDER BY id", (research_id,),
    ).fetchall()
    assert {row["package_name"]: row["mode"] for row in jobs} == {
        root: "deep_dive", clone: "scan", analog: "deep_dive",
    }


def test_deep_cli_waits_for_a_deferred_task_and_resumes(client, conn, add_game, monkeypatch):
    """Отложенная задача не роняет прогон: ждём её срока и берём следующий круг."""
    from rustore_catalog import research_cli
    from rustore_catalog.config import settings

    research_id, url, root, clone, analog = _research_with_clone(client, add_game)
    assert client.post(url + "/analysis-scope", json={"packages": [root, clone, analog]}).status_code == 200
    monkeypatch.setattr(settings, "analysis_enabled", True)
    monkeypatch.setattr(research_cli, "_import_missing_cards", lambda *_: None)
    rounds = []

    def fake_run(**_):
        rounds.append(len(rounds))
        if len(rounds) == 1:
            conn.execute(
                "UPDATE analysis_jobs SET earliest_at=now() + make_interval(secs => 60) WHERE research_id=%s",
                (research_id,),
            )
        else:
            conn.execute(
                "UPDATE analysis_jobs SET earliest_at=NULL WHERE research_id=%s", (research_id,)
            )
        conn.commit()
        return 0

    monkeypatch.setattr(research_cli.worker, "run", fake_run)
    slept = []
    monkeypatch.setattr(research_cli.time, "sleep", slept.append)

    assert research_cli.deep(research_id) == 1
    assert len(rounds) == 2, "после отложенной задачи прогон должен взять ещё круг"
    assert slept and 0 < slept[0] <= 66

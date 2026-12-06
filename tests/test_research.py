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
    assert [t["package"] for t in run["targets"]] == [root, analog, clone]
    assert client.get(url + "/prompts/deep?download=true").headers["content-disposition"].startswith("attachment")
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
    post("/finish-deep", {"gaps": "Две игры временно недоступны на устройстве"})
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

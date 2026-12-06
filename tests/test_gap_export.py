"""Экспорт гэпа: чистые функции без БД, сети, часов и файловой системы.

Снимок повторяет форму ответа `/api/gap/candidates/{id}`: поля, которых нет в
публичной проекции, в вывод попадать не должны.
"""

import base64
import csv
import hashlib
import html
import io
import re
from copy import deepcopy

import pytest

from rustore_catalog.gap import export

RUN = {
    "id": 7, "status": "finished", "country": "us", "lang": "en",
    "started_at": "2026-12-05T10:00:00+00:00", "finished_at": "2026-12-05T11:00:00+00:00",
    "taxonomy_version": "tax-1", "note": None, "last_success": "2026-12-05T10:59:00+00:00",
    "active": False, "candidates": 1,
    "scope": {
        "kind": "import", "source": "independent list", "country": "us", "lang": "en",
        "imported_at": "2026-12-05T09:59:00+00:00", "fingerprint": "f" * 64,
        "genres": [], "app_ids": ["com.gp.one"], "hubs": False, "count": 1,
        "analog_study": {
            "taxonomy": {"version": "tax-1", "tags": [{"id": "match3", "name": "Три в ряд"}]},
            "rules": {"max_age_days": 90, "few_analogs_max": 2, "categories": ["GAME_PUZZLE"]},
            "algorithm_version": "analogs-1",
        },
    },
    "sources": {"import": "independent list"},
    "budget": {"cards": 1, "search_pages": 1, "queries_per_candidate": 3, "rs_cards": 20},
    "rule_versions": {"discover": "1", "card": "1", "exact": "1", "analogs": "analogs-1",
                      "profiles": "1", "profile": "1", "explain": "1", "import": "1",
                      "review": "1", "export": "1"},
    "tasks": {"pending": 0, "running": 0, "done": 3, "failed": 1, "cancelled": 0, "skipped": 0, "blocked": 0},
}

CANDIDATE = {
    "id": 11, "run_id": 7, "observation_id": 21, "gp_app_id": "com.gp.one",
    "title": "Garden Puzzle", "developer": "Garden Studio",
    "ratings": 1200, "score": 4.5, "installs_text": "100 000+",
    "country": "us", "lang": "en",
    "fetched_at": "2026-12-05T10:10:00+00:00", "rs_fetched_at": "2026-12-05T10:20:00+00:00",
    "absence_state": "not_found_by_search", "exact_state": "not_found_by_search",
    "gap_flags": ["no_exact_match", "few_direct_analogs"],
    "reasons": ["Точная игра не найдена выполненным поиском"],
    "unknowns": ["Языки игры"],
    "profile": {"primary_mechanic": {"status": "inferred", "value": "match3",
                                     "evidence": [{"source": "gp_card", "quote": "Три в ряд"}]}},
    "pick_verdict": "confirmed", "decision_id": 31, "updated_at": "2026-12-05T10:45:00+00:00",
    "revision": "a" * 64, "confirmed_analogs": 1, "possible_analogs": 0, "confirmed_products": 1,
    "report_status": "done", "checked_at": "2026-12-05T10:40:00+00:00",
    "stale": False, "research_complete": True,
}

LINKS = [{
    "id": 41, "observation_id": 22, "decision_id": None,
    "rustore_package": "com.rs.other", "relation": "direct_analog", "effective_state": "confirmed",
    "evidence_hash": "b" * 64, "title": "Other Puzzle", "aggregator_source": None,
    "fetched_at": "2026-12-05T10:20:00+00:00", "in_catalog": False, "card_verified": True,
    "evidence": {
        "shared_mechanic": "match3", "shared_loop": ["Собирайте ресурсы"], "card_verified": True,
        "url": "https://www.rustore.ru/catalog/app/com.rs.other",
        "note": "Прочитано /home/dezzpil/projects/secret, device_serial: 1234, password=hunter2",
    },
    "profile": {
        "core_loop": {"status": "confirmed", "value": "Собирайте ресурсы", "evidence": []},
        "languages": {"status": "unknown", "value": None, "evidence": []},
    },
    "url": "https://www.rustore.ru/catalog/app/com.rs.other",
}]

OBSERVATIONS = [
    {"id": 21, "store": "google_play", "external_id": "com.gp.one", "query": None,
     "fetched_at": "2026-12-05T10:10:00+00:00", "source_event_at": None, "content_hash": "c" * 64,
     "context": {"country": "us", "lang": "en", "kind": "card"},
     "normalized": {"app_id": "com.gp.one", "title": "Garden Puzzle", "developer": "Garden Studio",
                    "genre": "Головоломки", "ratings": 1200, "score": 4.5, "installs_text": "100 000+",
                    "description": "Три в ряд. Собирайте ресурсы.",
                    "url": "https://play.google.com/store/apps/details?id=com.gp.one",
                    "raw": {"dsn": "postgresql://user:pass@localhost:5432/catalog"}},
     "provenance": {"adapter": "gp.card", "source": "google_play", "purpose": "card",
                    "content_hash": "c" * 64,
                    "url": "https://play.google.com/store/apps/details?id=com.gp.one"}},
    {"id": 22, "store": "rustore", "external_id": "com.rs.other", "query": "Garden Puzzle",
     "fetched_at": "2026-12-05T10:20:00+00:00", "source_event_at": None, "content_hash": "d" * 64,
     "context": {"country": "ru", "lang": "ru", "kind": "search"},
     "normalized": {"app_id": "com.rs.other", "title": "Other Puzzle", "app_type": "GAMES"},
     "provenance": {"adapter": "rs.card", "source": "rustore", "purpose": "card",
                    "content_hash": "d" * 64,
                    "url": "https://www.rustore.ru/catalog/app/com.rs.other"}},
]

HISTORY = [{"id": 31, "kind": "candidate", "verdict": "confirmed", "subject_key": "com.gp.one",
            "author": "Владелец", "basis": "Проверено вручную по карточке",
            "decided_at": "2026-12-05T10:45:00+00:00", "claim": None}]

TASKS = [{"id": 51, "kind": "compute", "key": "analogs:com.gp.one", "status": "done", "attempts": 1,
          "error": None, "started_at": "2026-12-05T10:30:00+00:00",
          "finished_at": "2026-12-05T10:40:00+00:00", "heartbeat_at": "2026-12-05T10:40:00+00:00",
          "input": {"gp_app_id": "com.gp.one", "operation": "check"},
          "result": {"supply": {"confirmed_products": 1}}}]

REPORT = {
    "computed_at": "2026-12-05T10:40:00+00:00",
    "search": {"complete": True, "state": "done", "absence_state": "not_found_by_search",
               "queries": [{"kind": "query", "query": "Garden Puzzle", "pages_viewed": 1, "total_pages": 1}],
               "limits": {"limited": False, "rs_cards_exhausted": False}},
    "supply": {"confirmed_products": 1, "confirmed_cards": 1, "pending_candidates": 0,
               "aggregator_cards": 0, "non_aggregator_cards": 1, "unknown_source_cards": 0},
    "findings": [{"observation": "Точная игра не найдена", "possible_difference": "Нет три-в-ряд аналогов",
                  "risk": "Поиск ограничен одной страницей", "next_experiment": "Проверить чарты",
                  "basis": []}],
    "why_player_chooses": None, "acquisition_hypothesis": None,
    "unknowns": ["Языки игры"],
}

TAXONOMY = {"version": "tax-1", "tags": [{"id": "match3", "name": "Три в ряд"}]}


def dossier(**candidate_patch):
    candidate = {**CANDIDATE, **candidate_patch}
    return {"candidate": candidate, "run": RUN, "links": LINKS, "observations": OBSERVATIONS,
            "history": HISTORY, "tasks": TASKS, "report": REPORT, "taxonomy": TAXONOMY}


def snapshot(items=None, **overrides):
    base = {"generated_at": "2026-12-06T09:00:00+00:00", "run": RUN,
            "filters": {"run_id": 7, "q": "", "mechanic": "", "flag": "", "state": "",
                        "pick": "", "sort": "id", "order": "asc"},
            "total": 1, "limitations": ["Тестовое ограничение"],
            "items": [dossier()] if items is None else items}
    base.update(overrides)
    return base


def rows(text):
    return list(csv.reader(io.StringIO(text.lstrip("\ufeff"), newline="")))


def test_html_is_self_contained_and_offline():
    page = export.render_html(snapshot())
    assert page.startswith("<!doctype html>") and 'lang="ru"' in page
    assert "<script src" not in page and "<link" not in page and "<img" not in page
    assert "@import" not in page and "url(" not in page
    policy = html.unescape(re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', page).group(1))
    assert "default-src 'none'" in policy and "connect-src 'none'" in policy
    hosts = set(re.findall(r'href="https?://([^/"]+)', page))
    assert hosts <= {"play.google.com", "www.rustore.ru", "rustore.ru"}


def test_inline_script_matches_declared_hash():
    page = export.render_html(snapshot())
    body = re.search(r"<script>(.*?)</script>", page, re.S).group(1)
    digest = base64.b64encode(hashlib.sha256(body.encode()).digest()).decode("ascii")
    policy = html.unescape(re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', page).group(1))
    assert f"script-src 'sha256-{digest}'" in policy


def test_html_escapes_source_text_and_rejects_foreign_urls():
    item = dossier(title='<script>alert("x")</script>', developer="A & B")
    item["links"] = [{**LINKS[0], "url": "https://evil.test/catalog/app/com.rs.other",
                      "evidence": {**LINKS[0]["evidence"], "url": "https://evil.test/x"}}]
    html = export.render_html(snapshot([item]))
    assert "<script>alert" not in html and "&lt;script&gt;" in html
    assert "evil.test" not in html


def test_export_hides_paths_credentials_and_devices():
    html = export.render_html(snapshot())
    csv_text = export.render_csv(snapshot())
    for secret in ("/home/dezzpil", "hunter2", "device_serial", "postgresql://", "user:pass", "localhost:5432"):
        assert secret not in html, secret
        assert secret not in csv_text, secret
    assert export._HIDDEN in html


def test_unknown_fields_are_dropped_not_serialized():
    html = export.render_html(snapshot())
    assert "dsn" not in html and "aggregatorInfo" not in html
    assert "Три в ряд. Собирайте ресурсы." in html


def test_html_translates_state_codes_but_csv_keeps_them():
    page = export.render_html(snapshot())
    assert "Не найдено выполненным поиском" in page
    assert "Подтверждено" in page
    assert "<td>not_found_by_search</td>" not in page
    unchecked = export.render_html(snapshot([dossier(exact_state="unchecked", absence_state="unchecked")]))
    assert "Проверка не завершена" in unchecked
    assert "<td>unchecked</td>" not in unchecked
    csv_text = export.render_csv(snapshot())
    header, *body = rows(csv_text)
    assert body[0][header.index("Точная игра в RuStore")] == "not_found_by_search"
    assert body[0][header.index("Решение об отборе")] == "confirmed"


def test_report_ready_state_keeps_conclusions():
    data = export._snapshot(snapshot())
    candidate = data["items"][0]["candidate"]
    assert candidate["gap_flags"] == ["no_exact_match", "few_direct_analogs"]
    assert candidate["confirmed_products"] == 1
    assert data["items"][0]["report"]["findings"]


@pytest.mark.parametrize("patch", [
    {"report_status": "outdated"}, {"report_status": "pending"}, {"report_status": None},
    {"stale": True}, {"report_status": "failed"},
])
def test_invalid_or_stale_report_withholds_conclusions(patch):
    data = export._snapshot(snapshot([dossier(**patch)]))
    candidate = data["items"][0]["candidate"]
    assert candidate["gap_flags"] == [] and candidate["confirmed_products"] is None
    assert candidate["reasons"] == [export._WITHHELD]
    assert set(data["items"][0]["report"]) == {"computed_at"}


def test_incomplete_research_hides_product_count():
    data = export._snapshot(snapshot([dossier(research_complete=False)]))
    candidate = data["items"][0]["candidate"]
    assert candidate["confirmed_products"] is None
    assert candidate["gap_flags"] == ["no_exact_match", "few_direct_analogs"]


def test_missing_report_withholds_even_when_status_is_ready():
    item = dossier()
    item["report"] = None
    data = export._snapshot(snapshot([item]))
    assert data["items"][0]["candidate"]["gap_flags"] == []
    assert data["items"][0]["report"] is None


def test_observations_and_links_get_canonical_store_urls():
    data = export._snapshot(snapshot())
    item = data["items"][0]
    assert item["candidate"]["url"] == "https://play.google.com/store/apps/details?id=com.gp.one"
    assert [o["url"] for o in item["observations"]] == [
        "https://play.google.com/store/apps/details?id=com.gp.one",
        "https://www.rustore.ru/catalog/app/com.rs.other",
    ]
    assert item["links"][0]["url"] == "https://www.rustore.ru/catalog/app/com.rs.other"


def test_csv_has_bom_crlf_and_one_row_per_candidate():
    text = export.render_csv(snapshot([dossier(), dossier(id=12, gp_app_id="com.gp.two", title="Second")]))
    assert text.startswith("\ufeff") and "\r\n" in text
    table = rows(text)
    assert len(table) == 3
    header = table[0]
    assert header[0] == "Дата экспорта" and "Название" in header and "Ограничения" in header
    assert table[1][header.index("Название")] == "Garden Puzzle"
    assert table[2][header.index("Название")] == "Second"


def test_csv_neutralizes_formula_injection():
    item = dossier(title="=cmd|'/c calc'!A0", reasons=["\t=1+1"], developer="@SUM(A1:A2)")
    text = export.render_csv(snapshot([item]))
    table = rows(text)
    header = table[0]
    assert table[1][header.index("Название")].startswith("'=")
    assert table[1][header.index("Разработчик")].startswith("'@")
    assert table[1][header.index("Почему это кандидат")].startswith("'\t")
    assert not any(cell.lstrip().startswith(("=", "+", "-", "@")) for cell in table[1])


def test_csv_keeps_numbers_as_numbers():
    item = dossier(score=-1.5, ratings=0)
    table = rows(export.render_csv(snapshot([item])))
    header = table[0]
    assert table[1][header.index("Средняя оценка Google Play, баллы из 5")] == "-1.5"
    assert table[1][header.index("Оценки Google Play, шт.")] == "0"


def test_csv_empty_snapshot_keeps_metadata_row():
    table = rows(export.render_csv(snapshot([], total=0)))
    assert len(table) == 2
    header = table[0]
    assert table[1][header.index("Дата экспорта")] == "2026-12-06T09:00:00+00:00"
    assert "Тестовое ограничение" in table[1][header.index("Ограничения")]
    assert table[1][header.index("Всего в срезе")] == "0"


def test_limitations_merge_module_and_caller():
    data = export._snapshot(snapshot())
    assert data["limitations"][:len(export._LIMITATIONS)] == export._LIMITATIONS
    assert "Тестовое ограничение" in data["limitations"]
    assert len(data["limitations"]) == len(set(data["limitations"]))


def test_render_does_not_mutate_caller_snapshot():
    original = snapshot()
    frozen = deepcopy(original)
    export.render_html(original)
    export.render_csv(original)
    assert original == frozen


@pytest.mark.parametrize("url", [
    "https://play.google.com/store/apps/details?id=com.gp.one",
    "https://play.google.com/store/apps/details?id=com.gp.one&hl=ru&gl=ru",
    "https://www.rustore.ru/catalog/app/com.rs.other",
    "https://rustore.ru/catalog/app/com.rs.other",
])
def test_safe_url_accepts_canonical_cards(url):
    assert export._safe_url(url)


@pytest.mark.parametrize("url", [
    "http://play.google.com/store/apps/details?id=com.gp.one",
    "https://play.google.com.evil.test/store/apps/details?id=com.gp.one",
    "https://evil@play.google.com/store/apps/details?id=com.gp.one",
    "https://play.google.com:443/store/apps/details?id=com.gp.one",
    "https://play.google.com/store/apps/details?id=com.gp.one#f",
    "https://play.google.com/store/apps/details?id=com.gp.one&url=https://evil.test",
    "https://play.google.com/store/apps/details?id=not-a-package",
    "https://www.rustore.ru/catalog/app/com.rs.other?x=1",
    "https://www.rustore.ru/catalog/app/../../etc/passwd",
    "file:///etc/passwd",
    "https://192.168.0.1/catalog/app/com.rs.other",
    None, 42, " https://www.rustore.ru/catalog/app/com.rs.other",
])
def test_safe_url_rejects_everything_else(url):
    assert export._safe_url(url) is None


def test_text_never_stringifies_objects_and_keeps_safe_urls():
    assert export._text({"a": 1}) is None
    assert export._text("см. https://www.rustore.ru/catalog/app/com.rs.other") == (
        "см. https://www.rustore.ru/catalog/app/com.rs.other")
    assert export._text("см. https://evil.test/x") == f"см. {export._HIDDEN}"


def test_error_fields_never_leak_technical_text():
    item = dossier()
    item["tasks"] = [{**TASKS[0], "error": "psycopg: connection to 10.0.0.5:5432 failed"}]
    item["observations"] = [{**OBSERVATIONS[0], "provenance": {**OBSERVATIONS[0]["provenance"],
                                                             "error": "HTTP 429 from 10.0.0.5"}}]
    html = export.render_html(snapshot([item]))
    assert "10.0.0.5" not in html and "psycopg" not in html
    assert export._ERROR in html

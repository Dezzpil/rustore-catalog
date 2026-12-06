"""Точная игра в RuStore: порядок проверки, доказательства и честный статус отсутствия."""

import pytest

from rustore_catalog.gap import exact, store


# ---------- чистые функции ----------

def test_normalize_name_drops_case_punctuation_and_yo():
    assert exact.normalize_name("Блок Бласт (Block Blast)!") == "блок бласт block blast"
    assert exact.normalize_name("Ёлки") == "елки"
    assert exact.normalize_name(None) == ""


def test_name_similarity_handles_subtitle_and_unrelated():
    assert exact.name_similarity("Clash of Kings", "Clash of Kings") == 1.0
    # у одного пакета название часто дополнено подзаголовком
    assert exact.name_similarity("Clash of Kings", "Clash of Kings: Правитель мира") == 1.0
    assert exact.name_similarity("Royal Match", "Magic Sort!") < 0.6
    assert exact.name_similarity(None, "Royal Match") == 0.0


def test_one_word_title_does_not_match_by_containment():
    # однословное название совпадает с десятком чужих игр, поэтому вхождение не учитывается
    assert exact.name_similarity("Рубеж: Снайпер", "Рубеж") < 0.8
    assert exact.name_similarity("Last Asylum: Выживание в чуме", "Asylum") < 0.8
    # а подзаголовок при двух значимых словах по-прежнему считается совпадением
    assert exact.name_similarity("Royal Match", "Royal Match 3") == 1.0


def test_name_tokens_ignore_service_words():
    assert exact.name_tokens("Block Blast игра RuStore") == {"block", "blast"}


def test_developer_similarity():
    assert exact.developer_similarity("Dream Games", "Dream Games") == 1.0
    assert exact.developer_similarity("Dream Games", "Dream Games Ltd") == 1.0
    assert exact.developer_similarity("Dream Games", "CASUAL AZUR GAMES") < 0.6


def test_search_queries_are_bounded_and_unique():
    queries = exact.search_queries({"title": "Clash of Kings: Правитель мира", "developer": "Elex"}, max_queries=3)

    assert queries == ["Clash of Kings: Правитель мира", "Clash of Kings", "Elex"]
    assert exact.search_queries({"title": "Игра", "developer": "X"}, max_queries=3) == []


# ---------- проверка кандидата ----------

class FakeRuStore:
    """Подмена RuStore: карточки и страницы поиска задаются тестом."""

    def __init__(self, cards=None, pages=None, card_error=None, search_error=None):
        self.cards = cards or {}
        self.pages = pages or {}
        self.card_error = card_error
        self.search_error = search_error
        self.card_calls = []
        self.search_calls = []

    def card(self, package_name):
        self.card_calls.append(package_name)
        if self.card_error:
            raise self.card_error
        return self.cards.get(package_name)

    def search_page(self, query, page=1):
        self.search_calls.append((query, page))
        if self.search_error:
            raise self.search_error
        data = self.pages.get((query, page))
        if data is None:
            raise AssertionError(f"незаданная страница поиска: {query} стр. {page}")
        return data


def search_data(apps, *, total=None, total_pages=1):
    return {
        "query": None,
        "page": 0,
        "page_size": 36,
        "total": total if total is not None else len(apps),
        "total_pages": total_pages,
        "search_query_id": "sq-1",
        "apps": apps,
    }


def game(pkg, name, company="Elex", app_type="GAMES"):
    return {
        "packageName": pkg,
        "appName": name,
        "companyName": company,
        "appType": app_type,
        "downloads": 10000,
        "averageUserRating": 4.1,
        "totalRatings": 120,
    }


def rs_card(pkg, name, company="Elex", aggregator=None, unavailable=False):
    card = {
        "packageName": pkg,
        "appName": name,
        "companyName": company,
        "appType": "GAMES",
        "appStatus": "PUBLISHED",
        "categories": ["strategy"],
        "roundedDownloadsText": "100 тыс +",
        "rating": {"average": 4.1, "votes": 120},
        "monthlyDownloads": 5000,
        "versionName": "1.2.3",
        "unavailableLocation": unavailable,
    }
    if aggregator:
        card["aggregatorInfo"] = {"source": aggregator, "companyName": company}
    return card


@pytest.fixture
def run(conn):
    return store.create_run(
        conn,
        scope={"genres": ["GAME_STRATEGY"], "hubs": False},
        budget={"cards": 10, "search_pages": 1, "queries_per_candidate": 2, "rs_cards": 5},
        rule_versions={"exact": exact.ALGORITHM_VERSION},
    )


def add_candidate(conn, run, gp_app_id, *, title="Clash of Kings", developer="Elex", with_card=True):
    candidate = store.upsert_candidate(conn, run["id"], gp_app_id, reasons=["источник genre_page GAME_STRATEGY, позиция 1"])
    if not with_card:
        return candidate
    obs = store.add_observation(
        conn,
        store="google_play",
        fetch_key=f"card:{gp_app_id}",
        external_id=gp_app_id,
        normalized={"app_id": gp_app_id, "title": title, "developer": developer},
        raw={"appId": gp_app_id, "title": title, "developer": developer},
    )
    return store.set_candidate_observation(conn, run["id"], gp_app_id, obs["id"])


def test_same_package_found_locally_and_publicly(conn, run, add_game):
    add_game("com.igg.castleclash", name="Castle Clash", company="Elex")
    add_candidate(conn, run, "com.igg.castleclash", title="Castle Clash")
    rs = FakeRuStore(cards={"com.igg.castleclash": rs_card("com.igg.castleclash", "Castle Clash")})

    journal = exact.ExactMatcher(conn, run["id"], rs_client=rs).match("com.igg.castleclash")

    assert journal["absence_state"] == "found"
    assert journal["steps"][0] == {"step": "local", "found": True}
    assert journal["accepted"][0]["relation"] == "same_package"
    link = conn.execute("SELECT * FROM v_gap_links WHERE run_id = %(id)s", {"id": run["id"]}).fetchone()
    assert link["relation"] == "same_package" and link["confidence"] == "high"
    assert link["effective_state"] == "proposed"
    assert journal["unknowns"] == ["установка и запуск не проверялись"]
    assert conn.execute(
        "SELECT count(*) AS n FROM gap_observations WHERE store = 'rustore'"
    ).fetchone()["n"] == 1


def test_missing_package_falls_back_to_name_search(conn, run):
    add_candidate(conn, run, "com.igg.castleclash", title="Castle Clash")
    rs = FakeRuStore(
        cards={"com.castleclash.rustore": rs_card("com.castleclash.rustore", "Castle Clash: Правитель мира")},
        pages={
            ("Castle Clash", 1): search_data([
                game("com.castleclash.rustore", "Castle Clash: Правитель мира"),
                game("com.other.game", "Clash Royale", company="Supercell"),
                game("com.app.notgame", "Castle Clash Guide", app_type="MAIN"),
            ]),
        },
    )

    journal = exact.ExactMatcher(conn, run["id"], rs_client=rs).match("com.igg.castleclash")

    assert journal["absence_state"] == "found"
    # автоматика не утверждает идентичность: другая сборка остаётся предложением человеку
    link = conn.execute("SELECT * FROM v_gap_links WHERE run_id = %(id)s", {"id": run["id"]}).fetchone()
    assert link["relation"] == "possible_match"
    assert link["rustore_package"] == "com.castleclash.rustore"
    assert link["evidence"]["name_similarity"] == 1.0
    assert link["evidence"]["card_verified"] is True
    reasons = {r["package_name"]: r["reason"] for r in journal["rejected"]}
    assert "com.other.game" in reasons and "название не совпадает" in reasons["com.other.game"]
    assert "не игра" in reasons["com.app.notgame"]
    assert "совпадение по названию требует подтверждения человеком" in journal["unknowns"]
    assert rs.card_calls == ["com.igg.castleclash", "com.castleclash.rustore"]


def test_search_error_is_check_limited_not_absence(conn, run):
    add_candidate(conn, run, "com.a", title="Royal Match")
    rs = FakeRuStore(search_error=RuntimeError("429 от RuStore"))

    journal = exact.ExactMatcher(conn, run["id"], rs_client=rs).match("com.a")

    assert journal["absence_state"] == "check_limited"
    assert conn.execute("SELECT count(*) AS n FROM gap_links").fetchone()["n"] == 0
    task = conn.execute("SELECT * FROM gap_tasks WHERE kind = 'search'").fetchone()
    assert task["status"] == "failed" and "429" in task["error"]


def test_no_hits_after_completed_search(conn, run):
    add_candidate(conn, run, "com.a", title="Royal Match")
    rs = FakeRuStore(
        pages={
            ("Royal Match", 1): search_data([game("com.b", "Magic Sort!", company="Azur")]),
            ("Elex", 1): search_data([game("com.c", "Elex II", company="Elex")]),
        }
    )

    journal = exact.ExactMatcher(conn, run["id"], rs_client=rs).match("com.a")

    assert journal["absence_state"] == "not_found_by_search"
    assert journal["queries"][0]["pages_viewed"] == 1
    assert journal["queries"][0]["total_elements"] == 1
    assert [r["package_name"] for r in journal["rejected"]] == ["com.b", "com.c"]


def test_package_checked_without_name_search_is_limited(conn, run):
    add_candidate(conn, run, "com.a", with_card=False)
    rs = FakeRuStore()

    journal = exact.ExactMatcher(conn, run["id"], rs_client=rs).match("com.a")

    assert journal["absence_state"] == "check_limited"
    assert "поиск по названию не выполнялся: карточка Google Play не загружена" in journal["unknowns"]
    assert rs.search_calls == []


def test_repeat_match_does_not_refetch(conn, run):
    add_candidate(conn, run, "com.a", title="Royal Match")
    rs = FakeRuStore(
        cards={"com.royal": rs_card("com.royal", "Royal Match")},
        pages={("Royal Match", 1): search_data([game("com.royal", "Royal Match", company="Dream Games")])},
    )
    matcher = exact.ExactMatcher(conn, run["id"], rs_client=rs)

    first = matcher.match("com.a")
    calls = (list(rs.card_calls), list(rs.search_calls))
    second = matcher.match("com.a")

    assert second == first
    assert (rs.card_calls, rs.search_calls) == calls
    assert conn.execute("SELECT count(*) AS n FROM gap_observations").fetchone()["n"] == 3


def test_human_rejection_survives_recompute(conn, run):
    add_candidate(conn, run, "com.a", title="Royal Match")
    rs = FakeRuStore(
        cards={"com.royal": rs_card("com.royal", "Royal Match")},
        pages={("Royal Match", 1): search_data([game("com.royal", "Royal Match", company="Dream Games")])},
    )
    matcher = exact.ExactMatcher(conn, run["id"], rs_client=rs)
    matcher.match("com.a")
    store.decide_link(conn, "com.a", "com.royal", "rejected", run_id=run["id"], basis="другая игра")

    matcher.match("com.a", force=True)

    link = conn.execute("SELECT * FROM v_gap_links WHERE run_id = %(id)s", {"id": run["id"]}).fetchone()
    assert link["effective_state"] == "rejected"
    assert link["needs_recheck"] is False


def test_same_hit_from_two_queries_is_recorded_once(conn, run):
    add_candidate(conn, run, "com.a", title="Royal Match")
    page = search_data([game("com.royal", "Royal Match", company="Dream Games")])
    rs = FakeRuStore(
        cards={"com.royal": rs_card("com.royal", "Royal Match")},
        pages={("Royal Match", 1): page, ("Elex", 1): page},
    )

    journal = exact.ExactMatcher(conn, run["id"], rs_client=rs).match("com.a")

    assert [a["package_name"] for a in journal["accepted"]] == ["com.royal"]
    assert journal["rejected"] == []
    assert conn.execute("SELECT count(*) AS n FROM gap_links").fetchone()["n"] == 1


def test_recompute_drops_link_that_is_no_longer_proposed(conn, run):
    add_candidate(conn, run, "com.a", title="Royal Match")
    rs = FakeRuStore(
        cards={"com.royal": rs_card("com.royal", "Royal Clash", company="Dream Games")},
        pages={
            ("Royal Match", 1): search_data([game("com.royal", "Royal Clash", company="Dream Games")]),
            ("Elex", 1): search_data([]),
        },
    )
    exact.ExactMatcher(conn, run["id"], rs_client=rs, min_similarity=0.7).match("com.a")

    journal = exact.ExactMatcher(conn, run["id"], rs_client=rs).match("com.a", force=True)

    assert journal["reconciled"] == {"removed": ["com.royal"], "flagged": []}
    assert journal["absence_state"] == "not_found_by_search"
    assert conn.execute("SELECT count(*) AS n FROM gap_links").fetchone()["n"] == 0


def test_recompute_flags_link_with_human_decision(conn, run):
    add_candidate(conn, run, "com.a", title="Royal Match")
    rs = FakeRuStore(
        cards={"com.royal": rs_card("com.royal", "Royal Clash", company="Dream Games")},
        pages={
            ("Royal Match", 1): search_data([game("com.royal", "Royal Clash", company="Dream Games")]),
            ("Elex", 1): search_data([]),
        },
    )
    exact.ExactMatcher(conn, run["id"], rs_client=rs, min_similarity=0.7).match("com.a")
    store.decide_link(conn, "com.a", "com.royal", "confirmed", run_id=run["id"], basis="проверено вручную")

    journal = exact.ExactMatcher(conn, run["id"], rs_client=rs).match("com.a", force=True)

    assert journal["reconciled"] == {"removed": [], "flagged": ["com.royal"]}
    row = conn.execute("SELECT * FROM v_gap_links WHERE run_id = %(id)s", {"id": run["id"]}).fetchone()
    assert row["effective_state"] == "needs_recheck"
    assert row["human_verdict"] == "confirmed"


def test_aggregator_card_is_recorded_separately_from_identity(conn, run):
    add_candidate(conn, run, "com.a", title="Мой Говорящий Том")
    rs = FakeRuStore(cards={"com.a": rs_card("com.a", "Мой Говорящий Том", company="Outfit7",
                                             aggregator="внешнего источника")})

    journal = exact.ExactMatcher(conn, run["id"], rs_client=rs).match("com.a")

    assert journal["accepted"][0]["relation"] == "same_package"
    assert journal["accepted"][0]["aggregator_source"] == "внешнего источника"
    link = conn.execute("SELECT * FROM gap_links WHERE run_id = %(id)s", {"id": run["id"]}).fetchone()
    assert link["evidence"]["aggregator_source"] == "внешнего источника"


def test_card_budget_stops_verification_but_keeps_evidence(conn):
    run = store.create_run(
        conn,
        scope={"genres": ["GAME_STRATEGY"], "hubs": False},
        budget={"cards": 10, "search_pages": 1, "queries_per_candidate": 1, "rs_cards": 1},
    )
    add_candidate(conn, run, "com.a", title="Royal Match")
    rs = FakeRuStore(
        cards={"com.royal": rs_card("com.royal", "Royal Match")},
        pages={("Royal Match", 1): search_data([game("com.royal", "Royal Match", company="Dream Games")])},
    )

    journal = exact.ExactMatcher(conn, run["id"], rs_client=rs).match("com.a")

    assert journal["absence_state"] == "found"
    assert journal["limits"]["rs_cards_exhausted"] is True
    assert journal["accepted"][0]["card_verified"] is False
    assert rs.card_calls == ["com.a"]  # бюджет ушёл на проверку пакета кандидата


def test_match_does_not_write_to_games(conn, run, add_game):
    add_game("com.local")
    before = conn.execute("SELECT count(*) AS n FROM games").fetchone()["n"]
    add_candidate(conn, run, "com.a", title="Royal Match")
    rs = FakeRuStore(
        cards={"com.royal": rs_card("com.royal", "Royal Match")},
        pages={("Royal Match", 1): search_data([game("com.royal", "Royal Match", company="Dream Games")])},
    )

    exact.ExactMatcher(conn, run["id"], rs_client=rs).match("com.a")

    assert conn.execute("SELECT count(*) AS n FROM games").fetchone()["n"] == before
    assert conn.execute("SELECT count(*) AS n FROM games WHERE package_name = 'com.royal'").fetchone()["n"] == 0


def test_record_check_keeps_previous_reasons(conn, run):
    add_candidate(conn, run, "com.a")
    store.record_check(conn, run["id"], "com.a", absence_state="found", reasons=["найден пакет"],
                       unknowns=["установка не проверялась"])
    candidate = store.record_check(conn, run["id"], "com.a", absence_state="found", reasons=["найден пакет"],
                                   unknowns=["установка не проверялась"])

    assert candidate["reasons"] == ["источник genre_page GAME_STRATEGY, позиция 1", "найден пакет"]
    assert candidate["unknowns"] == ["установка не проверялась"]

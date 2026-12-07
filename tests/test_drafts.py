"""Черновик очереди: предикат кандидатов, скоринг и решение владельца.

Все числа задаются вставками во временную схему: тесты не зависят от того,
что сейчас лежит в живом каталоге. Исключение — последний тест: он читает
`public` и копирует каталог во временную схему, чтобы предикат плана был
проверен на настоящих данных, а не только на синтетике.
"""

import pytest

from rustore_catalog.analysis import drafts, queue

MB = 1024 * 1024


def _packages(conn, mode="scan"):
    return {d["package_name"] for d in drafts.list_drafts(conn, mode=mode, limit=1000)}


def _draft(conn, package_name, mode="scan"):
    return conn.execute(
        "SELECT * FROM analysis_drafts WHERE package_name = %(pkg)s AND mode = %(mode)s",
        {"pkg": package_name, "mode": mode},
    ).fetchone()


def test_predicate_keeps_only_the_middle_of_the_catalog(conn, add_game):
    add_game("ok.plain")
    add_game("ok.soft", tags=(27,))  # мягкий тег не отсеивает
    add_game("ok.untagged")
    add_game("no.too_popular", bucket=5_000_000)
    add_game("no.below_corridor", monthly=999)
    add_game("no.above_corridor", monthly=10001)
    add_game("no.few_votes", votes=49)
    add_game("no.no_votes", votes=None)
    add_game("no.hard_mp", tags=(39,))
    add_game("no.mmoga", tags=(95, 1))

    drafts.rebuild(conn)

    assert _packages(conn) == {"ok.plain", "ok.soft", "ok.untagged"}


def test_corridor_edges_are_inclusive(conn, add_game):
    add_game("edge.low", monthly=1000, votes=50, bucket=4_999_999)
    add_game("edge.high", monthly=10000, votes=50, bucket=0)

    drafts.rebuild(conn)

    assert _packages(conn) == {"edge.low", "edge.high"}


def test_score_is_the_weighted_sum_of_stored_parts(conn, add_game):
    add_game("g.small", monthly=10000, file_size=1 * MB, votes=1000, company="Издатель А")
    add_game("g.mid", monthly=3162, file_size=50 * MB, votes=300, company="Издатель Б")
    add_game("g.big", monthly=1000, file_size=400 * MB, votes=50, company="Издатель В")

    drafts.rebuild(conn)

    weights = drafts.CANDIDATE_WEIGHTS
    assert weights == {"demand": 0.45, "fit": 0.30, "proof": 0.10, "studio": -0.15}

    for name in ("g.small", "g.mid", "g.big"):
        row = _draft(conn, name)
        parts = row["score_parts"]
        assert set(parts) >= {"demand", "fit", "proof", "studio"}
        expected = sum(weights[part] * parts[part] for part in weights)
        assert float(row["score"]) == pytest.approx(expected, abs=1e-3)

    small, mid, big = (_draft(conn, n)["score_parts"] for n in ("g.small", "g.mid", "g.big"))
    # спрос: логарифмическая нормировка внутри коридора
    assert small["demand"] == pytest.approx(1.0, abs=1e-6)
    assert mid["demand"] == pytest.approx(0.5, abs=1e-3)
    assert big["demand"] == pytest.approx(0.0, abs=1e-6)
    # размер: обратный персентиль, маленький пакет получает максимум
    assert small["fit"] == pytest.approx(1.0, abs=1e-6)
    assert big["fit"] == pytest.approx(0.0, abs=1e-6)
    # издатель: один тайтл — минимальный штраф
    assert small["studio"] == pytest.approx(0.1, abs=1e-6)
    # ранжирование по сумме
    assert float(_draft(conn, "g.small")["score"]) > float(_draft(conn, "g.mid")["score"]) > float(
        _draft(conn, "g.big")["score"]
    )


def test_fit_and_studio_rank_but_do_not_filter(conn, add_game):
    add_game("heavy.package", file_size=500 * MB)
    for i in range(20):
        add_game(f"studio.title{i}", company="Большая студия")

    drafts.rebuild(conn)

    packages = _packages(conn)
    assert "heavy.package" in packages
    assert len([p for p in packages if p.startswith("studio.title")]) == 20
    assert _draft(conn, "heavy.package")["score_parts"]["fit"] == pytest.approx(0.0, abs=1e-6)
    assert _draft(conn, "studio.title0")["score_parts"]["studio"] == pytest.approx(1.0, abs=1e-6)


def test_reasons_are_human_readable_russian(conn, add_game):
    add_game("plain.game", monthly=9500, file_size=6 * MB, votes=994, company="Одиночка", tags=(1,))
    add_game("soft.game", tags=(27,))
    add_game("bare.game", tags=())

    drafts.rebuild(conn)

    plain = _draft(conn, "plain.game")["reasons"]
    assert any("9 500 скачиваний в месяц" in r.replace("\u00a0", " ") for r in plain)
    assert any("6 МБ" in r for r in plain)
    assert any("994 голоса" in r.replace("\u00a0", " ") for r in plain)
    assert any("один тайтл" in r for r in plain)
    assert not any("тегов нет" in r for r in plain)

    soft = _draft(conn, "soft.game")["reasons"]
    assert any("Карточные битвы" in r for r in soft)

    bare = _draft(conn, "bare.game")["reasons"]
    assert any("тегов нет" in r for r in bare)
    for reasons in (plain, soft, bare):
        assert reasons and all(isinstance(r, str) and r.strip() for r in reasons)


def test_observed_multiplayer_drops_the_game_from_the_draft(conn, add_game):
    add_game("platform.game")
    add_game("clean.game")
    job = queue.enqueue(conn, "platform.game", "scan")
    conn.execute(
        """INSERT INTO analysis_results (job_id, attempt, package_name, mode, status, is_multiplayer_observed)
           VALUES (%(job)s, 1, 'platform.game', 'scan', 'ok', true)""",
        {"job": job["id"]},
    )

    drafts.rebuild(conn)

    assert _packages(conn) == {"clean.game"}


def test_already_analyzed_and_queued_games_are_not_suggested(conn, add_game):
    """Черновик предлагает новую работу: разобранную игру и ту, что уже в очереди, он не повторяет.

    Пересчёт идёт сам, без кнопки владельца, поэтому иначе черновик снова
    предложит игры, на которые уже потрачено время телефона.
    """
    add_game("fresh.game")
    add_game("analyzed.game")
    add_game("queued.game")

    analyzed = queue.enqueue(conn, "analyzed.game", "scan")
    queue.finish(conn, analyzed["id"], "done")
    conn.execute(
        """INSERT INTO analysis_results (job_id, attempt, package_name, mode, status)
           VALUES (%(job)s, 1, 'analyzed.game', 'scan', 'partial')""",
        {"job": analyzed["id"]},
    )
    queue.enqueue(conn, "queued.game", "scan")

    drafts.rebuild(conn)

    assert _packages(conn) == {"fresh.game"}


def test_rebuild_does_not_touch_owner_decisions(conn, add_game):
    add_game("keep.suggested", monthly=2000)
    add_game("keep.dismissed", monthly=2000)
    add_game("keep.approved", monthly=2000)

    drafts.rebuild(conn)
    drafts.dismiss(conn, "keep.dismissed", reason="не та схема")
    drafts.approve(conn, ["keep.approved"], "scan")
    conn.execute("UPDATE analysis_drafts SET score = 0 WHERE package_name = 'keep.suggested'")

    written = drafts.rebuild(conn)

    assert written == 1  # пересчитана только строка в состоянии suggested
    assert _draft(conn, "keep.suggested")["score"] > 0
    assert _draft(conn, "keep.dismissed")["state"] == "dismissed"
    assert _draft(conn, "keep.approved")["state"] == "approved"


def test_approve_creates_pending_job_and_marks_draft(conn, add_game):
    add_game("ready.game")

    drafts.rebuild(conn)
    result = drafts.approve(conn, ["ready.game"], "scan")

    assert result[0]["package_name"] == "ready.game"
    assert result[0]["result"] == "approved"
    job = conn.execute("SELECT * FROM analysis_jobs WHERE package_name = 'ready.game'").fetchone()
    assert job["status"] == "pending"
    assert job["origin"] == "draft"
    assert _draft(conn, "ready.game")["state"] == "approved"
    assert _draft(conn, "ready.game")["decided_at"] is not None


def test_deep_dive_waits_for_scan_of_the_same_game(conn, add_game):
    add_game("deep.game")

    drafts.rebuild(conn, mode="deep_dive")
    result = drafts.approve(conn, ["deep.game"], "deep_dive")

    assert result[0]["result"] == "approved"
    jobs = {j["mode"]: j for j in queue.list_jobs(conn)}
    assert set(jobs) == {"scan", "deep_dive"}
    assert jobs["deep_dive"]["depends_on_job_id"] == jobs["scan"]["id"]


def test_dismiss_records_the_reason(conn, add_game):
    add_game("rejected.game")

    drafts.rebuild(conn)
    row = drafts.dismiss(conn, "rejected.game", reason="слишком похоже на уже разобранное")

    assert row["state"] == "dismissed"
    assert row["reasons"][-1] == "отклонено владельцем: слишком похоже на уже разобранное"
    assert drafts.dismiss(conn, "rejected.game") is None  # повторно отклонять нечего


def test_approve_reports_multiplayer_without_creating_a_job(conn, add_game):
    add_game("late.mp")

    drafts.rebuild(conn)
    conn.execute("INSERT INTO tags(id, label) VALUES (39, 'Многопользовательская игра') ON CONFLICT DO NOTHING")
    conn.execute("INSERT INTO game_tags(package_name, tag_id) VALUES ('late.mp', 39)")

    result = drafts.approve(conn, ["late.mp"], "scan")

    assert result[0]["result"] == "multiplayer"
    assert result[0]["tags"] == [{"id": 39, "label": "Многопользовательская игра"}]
    assert queue.list_jobs(conn) == []
    assert _draft(conn, "late.mp")["state"] == "suggested"


def test_predicate_matches_the_plan_on_the_real_catalog(conn):
    """Предикат плана на настоящем каталоге: `public` читается, пишется только временная схема.

    Синтетика не воспроизводит форму живых данных (NULL в голосах, издатели с одним
    тайтлом, игры без тегов), поэтому предикат сверяется с SQL из плана дословно.
    """
    if conn.execute("SELECT count(*) AS n FROM public.games").fetchone()["n"] == 0:
        pytest.skip("живой каталог пуст")
    # Живой каталог пишется прямо сейчас (краул), поэтому копия обязана быть
    # внутренне согласованной: теги берём только для уже скопированных игр,
    # иначе `game_tags_package_name_fkey` ловит строку, вставшую между копями.
    conn.execute("INSERT INTO categories SELECT * FROM public.categories")
    conn.execute("INSERT INTO games SELECT * FROM public.games")
    conn.execute("INSERT INTO tags SELECT * FROM public.tags")
    conn.execute(
        """INSERT INTO game_tags
           SELECT t.* FROM public.game_tags t
            WHERE EXISTS (SELECT 1 FROM games g WHERE g.package_name = t.package_name)"""
    )

    expected = {
        row["package_name"]
        for row in conn.execute(
            """SELECT g.package_name FROM games g
               WHERE g.downloads_bucket < 5000000
                 AND g.monthly_downloads BETWEEN 1000 AND 10000
                 AND coalesce(g.rating_votes, 0) >= 50
                 AND NOT EXISTS (SELECT 1 FROM game_tags t
                                 WHERE t.package_name = g.package_name
                                   AND t.tag_id IN (30, 39, 174, 38, 95))"""
        ).fetchall()
    }

    assert expected, "предикат плана не нашёл ни одного кандидата в живом каталоге"

    written = drafts.rebuild(conn)

    stored = conn.execute(
        "SELECT package_name, score, state FROM analysis_drafts WHERE mode = 'scan' ORDER BY score DESC"
    ).fetchall()
    assert written == len(expected) == len(stored)
    assert {row["package_name"] for row in stored} == expected
    assert all(row["state"] == "suggested" for row in stored)
    scores = [float(row["score"]) for row in stored]
    assert scores == sorted(scores, reverse=True)

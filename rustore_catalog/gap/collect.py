"""Сбор данных гэпа: независимая выборка Google Play → карточки → наблюдения.

Работа идёт по задачам в `gap_tasks`, поэтому сбор можно прервать и продолжить: сделанное
уже записано. Бюджет карточек фиксируется на старте запуска — превышение останавливает сбор,
а не молча урезает выводы. Ошибка источника записывается как ошибка задачи и никогда
не становится «игры нет».
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

from . import gp, store

log = logging.getLogger(__name__)

DEFAULT_CARD_BUDGET = 200


def plan(*, genres: list[str] | None = None, hubs: bool = True,
         card_budget: int = DEFAULT_CARD_BUDGET) -> dict:
    """Что будет сделано: список источников и бюджет. Без сети и без записи в БД."""
    genre_list = list(gp.GAME_GENRES if genres is None else genres)
    sources = [{"kind": "genre_page", "ref": g, "path": f"/store/apps/category/{g}"} for g in genre_list]
    if hubs:
        sources += [{"kind": "hub", "ref": name, "path": path} for name, path in gp.HUB_PATHS.items()]
    return {
        "sources": sources,
        "requests": len(sources),
        "card_budget": card_budget,
        "note": (
            "сколько appId отдаст страница источника, заранее неизвестно, поэтому карточки "
            "берём не больше бюджета; кандидаты без карточки остаются с пометкой в unknowns"
        ),
    }


class Collector:
    def __init__(self, conn, run_id: int, *, card_budget: int = DEFAULT_CARD_BUDGET,
                 gp_client=None):
        self.conn = conn
        self.run_id = run_id
        self.card_budget = card_budget
        self.gp_client = gp_client

    # ---------- состояние ----------
    def _run(self) -> dict:
        run = self.conn.execute("SELECT * FROM gap_runs WHERE id = %(id)s", {"id": self.run_id}).fetchone()
        if run is None:
            raise ValueError(f"запуск гэпа {self.run_id} не найден")
        return run

    def _add_unknown(self, gp_app_id: str, text: str) -> None:
        self.conn.execute(
            """UPDATE gap_candidates
               SET unknowns = array_append(unknowns, %(text)s), updated_at = now()
               WHERE run_id = %(run)s AND gp_app_id = %(app)s AND NOT (%(text)s = ANY(unknowns))""",
            {"text": text, "run": self.run_id, "app": gp_app_id},
        )

    def _add_reason(self, gp_app_id: str, text: str) -> None:
        self.conn.execute(
            """UPDATE gap_candidates
               SET reasons = array_append(reasons, %(text)s), updated_at = now()
               WHERE run_id = %(run)s AND gp_app_id = %(app)s AND NOT (%(text)s = ANY(reasons))""",
            {"text": text, "run": self.run_id, "app": gp_app_id},
        )

    # ---------- шаги ----------
    def _discover(self, genres: list[str] | None, hubs: bool) -> None:
        sources = [("genre_page", g) for g in (gp.GAME_GENRES if genres is None else genres)]
        if hubs:
            sources += [("hub", name) for name in gp.HUB_PATHS]
        for kind, ref in sources:
            task = store.enqueue_task(self.conn, self.run_id, "discover", f"{kind}:{ref}", {"kind": kind, "ref": ref})
            if task["status"] == "done":
                continue
            store.start_task(self.conn, task["id"])
            try:
                found = gp.discover(
                    genres=[ref] if kind == "genre_page" else [],
                    hubs=kind == "hub",
                    client=self.gp_client,
                )
            except Exception as e:  # источник недоступен — это не «ноль игр»
                log.warning("не удалось получить %s %s: %s", kind, ref, e)
                store.fail_task(self.conn, task["id"], f"{type(e).__name__}: {e}")
                self.conn.commit()
                continue
            for item in found:
                exists = self.conn.execute(
                    "SELECT 1 FROM gap_candidates WHERE run_id = %(run)s AND gp_app_id = %(app)s",
                    {"run": self.run_id, "app": item["app_id"]},
                ).fetchone()
                if exists:
                    continue
                store.add_observation(
                    self.conn,
                    store="google_play",
                    fetch_key=uuid.uuid4().hex,
                    external_id=item["app_id"],
                    context={
                        "source_kind": item["source_kind"],
                        "source_ref": item["source_ref"],
                        "position": item["position"],
                    },
                    normalized=item,
                    provenance={"adapter": "rustore_catalog.gap.gp.discover"},
                    task_id=task["id"],
                )
                store.upsert_candidate(
                    self.conn,
                    self.run_id,
                    item["app_id"],
                    reasons=[f"источник {item['source_kind']} {item['source_ref']}, позиция {item['position']}"],
                )
            store.finish_task(self.conn, task["id"], {"found": len(found)})
            self.conn.commit()

    def _cards(self, budget: int) -> None:
        planned = self.conn.execute(
            "SELECT count(*) AS n FROM gap_tasks WHERE run_id = %(run)s AND kind = 'card' AND key LIKE 'card:%%'",
            {"run": self.run_id},
        ).fetchone()["n"]
        rows = self.conn.execute(
            """SELECT c.gp_app_id, t.id AS task_id, t.status
               FROM gap_candidates c
               LEFT JOIN gap_tasks t
                      ON t.run_id = c.run_id AND t.kind = 'card' AND t.key = 'card:' || c.gp_app_id
               WHERE c.run_id = %(run)s
               ORDER BY c.id""",
            {"run": self.run_id},
        ).fetchall()
        for row in rows:
            if row["status"] == "done":
                continue
            if row["task_id"] is None and planned >= budget:
                self._add_unknown(row["gp_app_id"], "карточка Google Play не загружена: исчерпан бюджет")
                continue
            task = store.enqueue_task(self.conn, self.run_id, "card", f"card:{row['gp_app_id']}",
                                      {"app_id": row["gp_app_id"]})
            if task["id"] is not None and row["task_id"] is None:
                planned += 1
            store.start_task(self.conn, task["id"])
            try:
                card = gp.card(row["gp_app_id"])
            except Exception as e:
                log.warning("не удалось получить карточку %s: %s", row["gp_app_id"], e)
                store.fail_task(self.conn, task["id"], f"{type(e).__name__}: {e}")
                self._add_unknown(row["gp_app_id"], f"карточка Google Play не получена: {type(e).__name__}")
                self.conn.commit()
                continue
            if card is None:
                store.finish_task(self.conn, task["id"], {"found": False})
                self._add_unknown(row["gp_app_id"], "страница Google Play недоступна (404)")
                self.conn.commit()
                continue
            updated = card.get("updated")
            obs = store.add_observation(
                self.conn,
                store="google_play",
                fetch_key=uuid.uuid4().hex,
                external_id=row["gp_app_id"],
                context={"lang": "ru", "country": "ru"},
                normalized=gp.normalize_card(card),
                raw=card,
                source_event_at=(
                    datetime.fromtimestamp(updated, tz=timezone.utc) if isinstance(updated, (int, float)) else None
                ),
                provenance={"adapter": "rustore_catalog.gap.gp.card"},
                task_id=task["id"],
            )
            store.set_candidate_observation(self.conn, self.run_id, row["gp_app_id"], obs["id"])
            store.finish_task(self.conn, task["id"], {"found": True, "observation_id": obs["id"]})
            self.conn.commit()

    # ---------- запуск ----------
    def collect(self, *, release_stale_sec: int | None = None) -> dict:
        run = self._run()
        if release_stale_sec is not None:
            store.release_stale_tasks(self.conn, release_stale_sec)
            self.conn.commit()
        scope = run["scope"] or {}
        budget = (run["budget"] or {}).get("cards", self.card_budget)
        store.set_run_status(self.conn, self.run_id, "running")
        self.conn.commit()
        try:
            self._discover(scope.get("genres"), scope.get("hubs", True))
            self._cards(budget)
        except BaseException:
            store.set_run_status(self.conn, self.run_id, "partial")
            self.conn.commit()
            raise
        summary = self.summary()
        complete = summary["unfinished_tasks"] == 0 and summary["failed_tasks"] == 0
        store.set_run_status(self.conn, self.run_id, "finished" if complete else "partial")
        self.conn.commit()
        return summary

    def summary(self) -> dict:
        tasks = {
            r["status"]: r["n"]
            for r in self.conn.execute(
                "SELECT status, count(*) AS n FROM gap_tasks WHERE run_id = %(run)s GROUP BY status",
                {"run": self.run_id},
            ).fetchall()
        }
        candidates = self.conn.execute(
            """SELECT count(*) AS total,
                      count(observation_id) AS with_card,
                      count(*) FILTER (WHERE absence_state = 'not_checked') AS unchecked
               FROM gap_candidates WHERE run_id = %(run)s""",
            {"run": self.run_id},
        ).fetchone()
        return {
            "run_id": self.run_id,
            "tasks": tasks,
            "unfinished_tasks": tasks.get("pending", 0) + tasks.get("running", 0),
            "failed_tasks": tasks.get("failed", 0),
            "candidates": candidates["total"],
            "candidates_with_card": candidates["with_card"],
            "candidates_unchecked": candidates["unchecked"],
        }

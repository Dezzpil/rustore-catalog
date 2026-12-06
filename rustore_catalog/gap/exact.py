"""Точная игра в RuStore: локальная БД → публичная карточка по пакету → поиск по названию и разработчику.

Порядок проверки задан планом и не меняется. Каждая проверка оставляет журнал: запросы,
просмотренная глубина, ограничения, найденные и отклонённые кандидаты. Ошибка шага не
превращается в «игры нет» — статус отсутствия остаётся «проверка ограничена».

Автоматика не утверждает идентичность. Совпадение пакета — сильный сигнал, но не доказательство
официальности публикации; совпадение по названию — только предложение пары человеку. Свойства
«источник карточки» и «практическая доступность» пишутся отдельно от идентичности.
"""

from __future__ import annotations

import difflib
import logging
import re
import uuid
from datetime import datetime, timezone

from . import store
from .rustore import GAMES_APP_TYPE

log = logging.getLogger(__name__)

ALGORITHM_VERSION = "exact-1"

# Виды связей, которыми владеет эта проверка: только их она и пересчитывает при сверке.
OWNED_RELATIONS = ("same_package", "possible_match")

# Слова, которые ничего не говорят об идентичности игры: служебные хвосты названий и оболочек.
_STOPWORDS = {
    "игра", "игры", "игру", "game", "games", "the", "of", "vk", "rustore", "ru", "lite",
    "free", "бесплатно", "мобильная", "версия", "про", "плюс",
}

_TOKEN_RE = re.compile(r"[^\w\s]", re.UNICODE)
_SUBTITLE_RE = re.compile(r"\s*[-—–:|]\s+|\s*\(")


def normalize_name(name: str | None) -> str:
    if not name:
        return ""
    s = name.lower().replace("ё", "е")
    s = _TOKEN_RE.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


def name_tokens(name: str | None) -> set[str]:
    return {t for t in normalize_name(name).split() if t not in _STOPWORDS and len(t) > 1}


def name_similarity(a: str | None, b: str | None) -> float:
    """Насколько похожи названия, 0..1.

    Берём максимум из трёх метрик: посимвольной (перестановки и опечатки), Жаккара по токенам
    (разный порядок слов) и вхождения меньшего набора в больший (у одного пакета название
    часто дополнено подзаголовком: «Clash of Kings» против «Clash of Kings: Правитель мира»).

    Вхождение учитывается только когда в меньшем названии есть хотя бы два значимых слова:
    иначе любое однословное название совпадает с десятком чужих игр («Рубеж: Снайпер» и
    «Рубеж», «Last Asylum: Выживание в чуме» и «Asylum»).
    """
    na, nb = normalize_name(a), normalize_name(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    sequence = difflib.SequenceMatcher(None, na, nb).ratio()
    ta, tb = name_tokens(a), name_tokens(b)
    if not ta or not tb:
        return round(sequence, 4)
    jaccard = len(ta & tb) / len(ta | tb)
    containment = len(ta & tb) / min(len(ta), len(tb)) if min(len(ta), len(tb)) >= 2 else 0.0
    return round(max(sequence, jaccard, containment), 4)


def developer_similarity(a: str | None, b: str | None) -> float:
    na, nb = normalize_name(a), normalize_name(b)
    if not na or not nb:
        return 0.0
    if na == nb or na in nb or nb in na:
        return 1.0
    return round(difflib.SequenceMatcher(None, na, nb).ratio(), 4)


def search_queries(gp_card: dict, max_queries: int = 3) -> list[str]:
    """Запросы для поиска: полное название, название без подзаголовка, разработчик."""
    title = (gp_card.get("title") or "").strip()
    developer = (gp_card.get("developer") or "").strip()
    queries: list[str] = []
    if len(title) >= 3:
        queries.append(title)
        base = _SUBTITLE_RE.split(title)[0].strip()
        if len(base) >= 3 and normalize_name(base) != normalize_name(title):
            queries.append(base)
    if len(developer) >= 4:
        queries.append(developer)
    seen: set[str] = set()
    unique = []
    for q in queries:
        key = normalize_name(q)
        # Запрос из одних служебных слов («Игра», «Game») даёт шум, а не совпадения.
        if not key or key in seen or not name_tokens(q):
            continue
        seen.add(key)
        unique.append(q)
    return unique[:max_queries]


def light_card(card: dict) -> dict:
    """Поля карточки RuStore для сравнения: без описаний и ссылок на файлы."""
    aggregator = card.get("aggregatorInfo")
    return {
        "package_name": card.get("packageName"),
        "app_name": card.get("appName"),
        "company_name": card.get("companyName"),
        "public_company_id": card.get("publicCompanyId"),
        "app_type": card.get("appType"),
        "app_status": card.get("appStatus"),
        "categories": card.get("categories"),
        "downloads_text": card.get("roundedDownloadsText"),
        "rating": card.get("rating"),
        "monthly_downloads": card.get("monthlyDownloads"),
        "weekly_downloads": card.get("weeklyDownloads"),
        "version_name": card.get("versionName"),
        "app_ver_updated_at": card.get("appVerUpdatedAt"),
        "unavailable_location": card.get("unavailableLocation"),
        "aggregator_source": aggregator.get("source") if isinstance(aggregator, dict) else None,
    }


class ExactMatcher:
    """Проверяет одного кандидата Google Play и оставляет доказательства каждого шага."""

    def __init__(self, conn, run_id: int, *, rs_client=None, max_pages: int = 1,
                 max_queries: int = 3, min_similarity: float = 0.8,
                 rs_card_budget: int | None = None, limits: dict | None = None):
        self.conn = conn
        self.run_id = run_id
        self._rs = rs_client
        self.max_pages = max_pages
        self.max_queries = max_queries
        self.min_similarity = min_similarity
        self.rs_card_budget = rs_card_budget
        # Лимиты запуска сопоставления. Карточки RuStore в этом режиме ограничивает
        # журнал запросов обработчика, поэтому собственный счётчик карточек не нужен.
        self.limits = limits

    @property
    def rs(self):
        if self._rs is None:
            from .rustore import RuStoreClient

            self._rs = RuStoreClient()
        return self._rs

    # ---------- чтение ----------
    def _run(self) -> dict:
        run = self.conn.execute("SELECT * FROM gap_runs WHERE id = %(id)s", {"id": self.run_id}).fetchone()
        if run is None:
            raise ValueError(f"запуск гэпа {self.run_id} не найден")
        return run

    def _candidate(self, gp_app_id: str) -> dict | None:
        return self.conn.execute(
            """SELECT c.*, o.normalized AS gp_card
               FROM gap_candidates c
               LEFT JOIN gap_observations o ON o.id = c.observation_id
               WHERE c.run_id = %(run)s AND c.gp_app_id = %(app)s""",
            {"run": self.run_id, "app": gp_app_id},
        ).fetchone()

    def _local(self, package_name: str) -> dict | None:
        """Карточка в локальном каталоге. Только чтение: каталог этот модуль не меняет."""
        return self.conn.execute(
            """SELECT package_name, name, company_name, main_category, downloads_text,
                      downloads_bucket, monthly_downloads, rating_avg, rating_votes, app_updated_at,
                      COALESCE(jsonb_typeof(raw->'aggregatorInfo') = 'object', false) AS is_aggregator,
                      raw->'aggregatorInfo'->>'source' AS aggregator_source
               FROM games WHERE package_name = %(pkg)s""",
            {"pkg": package_name},
        ).fetchone()

    def _rs_cards_used(self, package_name: str) -> int:
        """Сколько карточек RuStore уже проверено, не считая текущую: повтор не тратит бюджет."""
        return self.conn.execute(
            """SELECT count(*) AS n FROM gap_tasks
               WHERE run_id = %(run)s AND kind = 'card' AND key LIKE 'rs-card:%%' AND key <> %(key)s""",
            {"run": self.run_id, "key": f"rs-card:{package_name}"},
        ).fetchone()["n"]

    def _budget(self) -> dict:
        if self.limits is not None:
            return {
                "search_pages": self.limits["search_pages"],
                "queries_per_candidate": self.limits["queries_per_candidate"],
                "rs_cards": None,
            }
        run = self._run()
        budget = run["budget"] or {}
        return {
            "search_pages": budget.get("search_pages", self.max_pages),
            "queries_per_candidate": budget.get("queries_per_candidate", self.max_queries),
            "rs_cards": budget.get("rs_cards", self.rs_card_budget),
        }

    # ---------- шаги ----------
    def _card(self, package_name: str, journal: dict) -> dict | None:
        """Публичная карточка RuStore по пакету. None — страницы нет либо бюджет исчерпан."""
        task = store.enqueue_task(self.conn, self.run_id, "card", f"rs-card:{package_name}",
                                  {"package_name": package_name})
        if task["status"] == "done":
            return task["result"]
        budget = journal["limits"].get("rs_cards")
        if budget is not None and self._rs_cards_used(package_name) >= budget:
            journal["limits"]["rs_cards_exhausted"] = True
            return None
        store.start_task(self.conn, task["id"])
        try:
            card = self.rs.card(package_name)
        except Exception as e:  # источник недоступен — это не «игры нет»
            log.warning("карточка RuStore %s не получена: %s", package_name, e)
            store.fail_task(self.conn, task["id"], f"{type(e).__name__}: {e}")
            self.conn.commit()
            return {"found": False, "error": f"{type(e).__name__}: {e}"}
        if card is None:
            result = {"found": False}
            store.finish_task(self.conn, task["id"], result)
            self.conn.commit()
            return result
        obs = store.add_observation(
            self.conn,
            store="rustore",
            fetch_key=uuid.uuid4().hex,
            external_id=package_name,
            normalized=light_card(card),
            raw=card,
            provenance={"adapter": "rustore_catalog.gap.rustore.card"},
            task_id=task["id"],
        )
        result = {"found": True, "observation_id": obs["id"], **light_card(card)}
        store.finish_task(self.conn, task["id"], result)
        self.conn.commit()
        return result

    def _search(self, gp_app_id: str, query: str, index: int, journal: dict) -> dict:
        """Один поисковый запрос: страницы, найденные и отклонённые кандидаты."""
        max_pages = journal["limits"]["search_pages"]
        task = store.enqueue_task(
            self.conn,
            self.run_id,
            "search",
            f"search:{gp_app_id}:{index}",
            {"query": query, "max_pages": max_pages},
        )
        if task["status"] == "done":
            cached = task["result"] or {}
            # Углубление бюджета должно догружать страницы, а не возвращать мелкий результат.
            needed = min(max_pages, cached.get("total_pages") or 1)
            if not cached.get("error") and (cached.get("pages_viewed") or 0) >= max(1, needed):
                return cached
        store.start_task(self.conn, task["id"])
        hits: dict[str, dict] = {}
        rejected: list[dict] = []
        pages_viewed = 0
        total = None
        total_pages = None
        try:
            for page in range(1, max_pages + 1):
                if total_pages is not None and page > total_pages:
                    break
                data = self.rs.search_page(query, page)
                pages_viewed += 1
                total = data.get("total")
                total_pages = data.get("total_pages")
                store.add_observation(
                    self.conn,
                    store="rustore",
                    fetch_key=uuid.uuid4().hex,
                    query=query,
                    context={
                        "page": page,
                        "page_size": data.get("page_size"),
                        "total": total,
                        "total_pages": total_pages,
                        "search_query_id": data.get("search_query_id"),
                    },
                    normalized={"apps": data["apps"]},
                    raw=data["apps"],
                    provenance={"adapter": "rustore_catalog.gap.rustore.search"},
                    task_id=task["id"],
                )
                for position, app in enumerate(data["apps"], start=1):
                    pkg = app.get("packageName")
                    if not pkg:
                        continue
                    entry = {
                        "package_name": pkg,
                        "app_name": app.get("appName"),
                        "company_name": app.get("companyName"),
                        "app_type": app.get("appType"),
                        "downloads": app.get("downloads"),
                        "rating_avg": app.get("averageUserRating"),
                        "rating_votes": app.get("totalRatings"),
                        "search_page": page,
                        "search_position": position,
                    }
                    if app.get("appType") != GAMES_APP_TYPE:
                        rejected.append({**entry, "reason": f"не игра: appType={app.get('appType')}"})
                        continue
                    hits.setdefault(pkg, entry)
        except Exception as e:
            log.warning("поиск RuStore «%s» не выполнен: %s", query, e)
            store.fail_task(self.conn, task["id"], f"{type(e).__name__}: {e}")
            self.conn.commit()
            return {"query": query, "error": f"{type(e).__name__}: {e}", "pages_viewed": pages_viewed,
                    "accepted": [], "rejected": rejected}
        result = {
            "query": query,
            "pages_viewed": pages_viewed,
            "total_elements": total,
            "total_pages": total_pages,
            "accepted": list(hits.values()),
            "rejected": rejected,
        }
        store.finish_task(self.conn, task["id"], result)
        self.conn.commit()
        return result

    def _link(self, gp_app_id: str, gp_card: dict | None, package_name: str, relation: str,
              evidence: dict, confidence: str, observation_id: int | None) -> None:
        store.upsert_link(
            self.conn,
            self.run_id,
            gp_app_id,
            package_name,
            relation,
            confidence=confidence,
            evidence=evidence,
            algorithm_version=ALGORITHM_VERSION,
            observation_id=observation_id,
        )
        self.conn.commit()

    # ---------- запуск ----------
    def match(self, gp_app_id: str, *, force: bool = False) -> dict:
        """Проверяет кандидата и возвращает журнал проверки.

        Повторный вызов без `force` возвращает сохранённый журнал и ничего не запрашивает.
        С `force` пересчитываются связи и статус отсутствия, но уже выполненные запросы
        не повторяются: новые наблюдения появляются только при новом получении.
        """
        candidate = self._candidate(gp_app_id)
        if candidate is None:
            raise ValueError(f"кандидата {gp_app_id} нет в запуске {self.run_id}")
        compute = store.enqueue_task(self.conn, self.run_id, "compute", f"match:{gp_app_id}",
                                     {"gp_app_id": gp_app_id})
        if compute["status"] == "done" and not force:
            return compute["result"]

        journal: dict = {
            "gp_app_id": gp_app_id,
            "limits": self._budget(),
            "steps": [],
            "queries": [],
            "accepted": [],
            "rejected": [],
            "unknowns": [],
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }
        gp_card = candidate["gp_card"] or {}
        store.start_task(self.conn, compute["id"])

        # 1. Тот же пакет в локальном каталоге.
        local = self._local(gp_app_id)
        journal["steps"].append({"step": "local", "found": local is not None})

        # 2. Публичная карточка RuStore по этому пакету.
        card_result = self._card(gp_app_id, journal)
        journal["steps"].append({"step": "package", "result": card_result})
        errors = 1 if card_result and card_result.get("error") else 0
        found_links = 0
        seen_hits: set[str] = set()
        seen_rejected: set[str] = set()
        linked: set[str] = set()

        if card_result and card_result.get("found"):
            evidence = {
                "check": "package",
                "gp_title": gp_card.get("title"),
                "gp_developer": gp_card.get("developer"),
                "rs_name": card_result.get("app_name"),
                "rs_company": card_result.get("company_name"),
                "local": bool(local),
                "local_name": local["name"] if local else None,
                "local_aggregator_source": local["aggregator_source"] if local else None,
                "name_similarity": name_similarity(gp_card.get("title"), card_result.get("app_name")),
                "developer_similarity": developer_similarity(
                    gp_card.get("developer"), card_result.get("company_name")
                ),
                "aggregator_source": card_result.get("aggregator_source"),
                "unavailable_location": card_result.get("unavailable_location"),
            }
            self._link(gp_app_id, gp_card, gp_app_id, "same_package", evidence, "high",
                       card_result.get("observation_id"))
            found_links += 1
            linked.add(gp_app_id)
            journal["accepted"].append({"package_name": gp_app_id, "relation": "same_package", **evidence})
        elif card_result is None:
            journal["unknowns"].append("карточка RuStore по пакету не проверена: исчерпан бюджет")

        # 3. Поиск по названию и разработчику.
        queries = search_queries(gp_card, journal["limits"]["queries_per_candidate"]) if gp_card else []
        if not gp_card:
            journal["unknowns"].append("поиск по названию не выполнялся: карточка Google Play не загружена")
        for index, query in enumerate(queries, start=1):
            result = self._search(gp_app_id, query, index, journal)
            journal["queries"].append(result)
            if result.get("error"):
                errors += 1
                continue
            for item in result.get("rejected", []):
                # один и тот же пакет приходит из разных запросов: в журнале он нужен один раз
                if item["package_name"] not in seen_rejected:
                    seen_rejected.add(item["package_name"])
                    journal["rejected"].append(item)
            for hit in result.get("accepted", []):
                if hit["package_name"] in seen_hits:
                    continue
                seen_hits.add(hit["package_name"])
                sim_name = name_similarity(gp_card.get("title"), hit.get("app_name"))
                sim_dev = developer_similarity(gp_card.get("developer"), hit.get("company_name"))
                if sim_name < self.min_similarity:
                    journal["rejected"].append({
                        **hit,
                        "reason": f"название не совпадает: {sim_name} < {self.min_similarity}",
                        "name_similarity": sim_name,
                        "developer_similarity": sim_dev,
                    })
                    continue
                relation = "possible_match"
                if hit["package_name"] == gp_app_id and card_result and card_result.get("found"):
                    # Поиск подтверждает пакет только вместе с живой карточкой: индекс выдачи
                    # может отставать, и «404 на карточке» противоречит «есть в выдаче».
                    relation = "same_package"
                verified = self._card(hit["package_name"], journal)
                if verified and verified.get("error"):
                    journal["unknowns"].append(
                        f"карточка RuStore {hit['package_name']} не проверена: {verified['error']}"
                    )
                evidence = {
                    "check": "search",
                    "query": query,
                    "page": hit.get("search_page"),
                    "position": hit.get("search_position"),
                    "gp_title": gp_card.get("title"),
                    "gp_developer": gp_card.get("developer"),
                    "rs_name": hit.get("app_name"),
                    "rs_company": hit.get("company_name"),
                    "name_similarity": sim_name,
                    "developer_similarity": sim_dev,
                    "local": self._local(hit["package_name"]) is not None,
                    "card_verified": bool(verified and verified.get("found")),
                    "aggregator_source": (verified or {}).get("aggregator_source"),
                    "unavailable_location": (verified or {}).get("unavailable_location"),
                }
                confidence = "medium" if sim_name >= 0.8 and sim_dev >= 0.6 else "low"
                if relation == "same_package":
                    confidence = "high"
                self._link(gp_app_id, gp_card, hit["package_name"], relation, evidence, confidence,
                           (verified or {}).get("observation_id"))
                found_links += 1
                linked.add(hit["package_name"])
                journal["accepted"].append({"package_name": hit["package_name"], "relation": relation, **evidence})

        # Пакет, отклонённый одним запросом и принятый другим, в отклонённых не остаётся.
        journal["rejected"] = [r for r in journal["rejected"] if r["package_name"] not in linked]

        # 4. Статус отсутствия: «не найдено» только после выполненной проверки.
        if found_links:
            absence = "found"
        elif errors or journal["limits"].get("rs_cards_exhausted"):
            absence = "check_limited"
        elif journal["queries"]:
            absence = "not_found_by_search"
        elif card_result is not None:
            # Пакет проверен, а поиск по названию не выполнялся — проверка неполная.
            absence = "check_limited"
        else:
            absence = "not_found_in_local"

        journal["unknowns"].append("установка и запуск не проверялись")
        if any(a["relation"] == "possible_match" for a in journal["accepted"]):
            journal["unknowns"].append("совпадение по названию требует подтверждения человеком")

        # Пересчёт не должен оставлять связи, которые текущая проверка больше не предлагает.
        journal["reconciled"] = store.reconcile_links(
            self.conn, self.run_id, gp_app_id, {a["package_name"] for a in journal["accepted"]},
            relations=OWNED_RELATIONS,
        )
        self.conn.commit()

        store.record_check(
            self.conn,
            self.run_id,
            gp_app_id,
            absence_state=absence,
            reasons=[f"проверка точной игры: {absence}"],
            unknowns=journal["unknowns"],
        )
        journal["absence_state"] = absence
        store.finish_task(self.conn, compute["id"], journal)
        self.conn.commit()
        return journal

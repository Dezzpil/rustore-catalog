"""Bounded UI jobs. Request handlers only validate/queue; ``gap work --apply`` executes.

Mutations use short schema-scoped transaction locks; a worker owns a separate
session lock across matcher commits. Only acquiring that lock proves a running
wrapper abandoned. Callers commit create/enqueue/control; work commits progress.
No catalogue writes, daemon, threads, automatic failed-job retry, or migrations.
"""

from __future__ import annotations

import csv
import io
import os
import re
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from psycopg.types.json import Jsonb

from . import analogs, exact, gp, store
from .rustore import RuStoreClient

MAX_ITEMS = 200
MAX_BYTES = 256_000
# Один запуск сопоставления может охватить больше одного чанка обёрток, но не безгранично.
MAX_LAUNCH_ITEMS = 1000
_PACKAGE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+")
_LOCALE = re.compile(r"[A-Za-z]{2}")
_LAUNCH_ID = re.compile(r"[a-f0-9]{32}")
_WRAPPERS = "kind = 'compute' AND key LIKE 'ui:%%'"
_RELATIONS = ("direct_analog", "related", "possible_match")

# Бюджет запуска сопоставления: значения по умолчанию и допустимые границы.
BUDGET_DEFAULTS = {"rs_cards": 20, "search_pages": 1, "queries_per_candidate": 3}
BUDGET_LIMITS = {"rs_cards": (0, 300), "search_pages": (1, 3), "queries_per_candidate": (1, 3)}

# Реестр поднятых процессов-обработчиков: теряется при перезапуске API, поэтому
# живость в интерфейсе определяется пульсом задач, а не этим словарём.
_WORKERS: dict[int, subprocess.Popen] = {}


def _package(value: str) -> str:
    if not isinstance(value, str) or len(value) > 255 or not _PACKAGE.fullmatch(value):
        raise ValueError("недопустимый package/app_id")
    return value


def _app_id(value: str) -> str:
    value = value.strip()
    if "://" not in value:
        return _package(value)
    if any(ord(c) <= 32 for c in value) or "#" in value:
        raise ValueError("ссылка содержит пробел, управляющий символ или fragment")
    url = urlsplit(value)
    if (url.scheme not in ("http", "https") or url.netloc.lower() != "play.google.com"
            or url.path != "/store/apps/details"):
        raise ValueError("нужна ссылка play.google.com/store/apps/details без credentials/port")
    query = parse_qs(url.query, keep_blank_values=True, strict_parsing=True)
    if set(query) - {"id", "hl", "gl"} or len(query.get("id", [])) != 1:
        raise ValueError("ссылка должна содержать один id; допустимы только id, hl, gl")
    for key in ("hl", "gl"):
        if key in query and (len(query[key]) != 1 or not _LOCALE.fullmatch(query[key][0])):
            raise ValueError("hl/gl должны состоять из двух букв")
    return _package(query["id"][0])


def preview_import(text: str, source: str, country='ru', lang='ru') -> dict:
    """Offline preview. Any error blocks creation, including errors on duplicate rows."""
    errors, duplicates, items = [], [], []
    locales = {}
    for key, value in (("country", country), ("lang", lang)):
        value = value.strip().lower() if isinstance(value, str) else ""
        locales[key] = value
        if not _LOCALE.fullmatch(value):
            errors.append({"line": 0, "message": f"{key}: нужны две латинские буквы"})
    source = source.strip() if isinstance(source, str) else ""
    if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_BYTES:
        errors.append({"line": 0, "message": "импорт должен быть текстом не больше 256 КБ"})
    else:
        reader = csv.reader(io.StringIO(text.lstrip("\ufeff")), strict=True)
        header = None
        first = True
        seen = {}
        try:
            for row in reader:
                if not row or all(not cell.strip() for cell in row):
                    continue
                row = [cell.strip() for cell in row]
                if first:
                    first = False
                    if "app_id" in row:
                        if len(row) != len(set(row)) or set(row) not in ({"app_id"}, {"app_id", "source"}):
                            errors.append({"line": reader.line_num, "message": "CSV: нужны колонки app_id, source"})
                            break
                        header = row
                        continue
                try:
                    if header is None:
                        if len(row) != 1:
                            raise ValueError("CSV должен начинаться с заголовка app_id,source")
                        value, row_source = row[0], source
                    else:
                        if len(row) != len(header):
                            raise ValueError("число полей не совпадает с заголовком CSV")
                        data = dict(zip(header, row))
                        value, row_source = data["app_id"], data.get("source") or source
                    app_id = _app_id(value)
                    if not row_source:
                        raise ValueError("источник обязателен: общий source или колонка source")
                    if app_id in seen:
                        if app_id not in duplicates:
                            duplicates.append(app_id)
                        if seen[app_id] != row_source:
                            raise ValueError("у дубликата другой источник; объедините происхождение явно")
                        continue
                    seen[app_id] = row_source
                    items.append({"app_id": app_id, "source": row_source})
                except ValueError as exc:
                    errors.append({"line": reader.line_num, "message": str(exc)})
        except csv.Error as exc:
            errors.append({"line": reader.line_num, "message": f"CSV: {exc}"})
    if not items:
        errors.append({"line": 0, "message": "нет допустимых кандидатов"})
    if len(items) > MAX_ITEMS:
        errors.append({"line": 0, "message": "не больше 200 уникальных кандидатов"})
    fingerprint = store.content_hash({"version": 1, "items": items, **locales})
    return {"items": items, "errors": errors, "duplicates": duplicates,
            "count": len(items), "requests": len(items), "fingerprint": fingerprint}


def _lock(conn, name: str) -> None:
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || ':' || %s, 0))", (name,))


def _mutation(conn, run_id: int) -> None:
    _lock(conn, f"gap-ui:mutation:{run_id}")


def _run(conn, run_id: int) -> dict:
    if not isinstance(run_id, int) or isinstance(run_id, bool) or run_id < 1:
        raise ValueError("run_id должен быть положительным целым")
    run = conn.execute("SELECT * FROM gap_runs WHERE id = %s", (run_id,)).fetchone()
    if run is None:
        raise ValueError(f"запуск гэпа {run_id} не найден")
    return run


def _cancelled(run: dict) -> bool:
    return run["status"] == "cancelled" or bool(run["sources"].get("ui_cancelled"))


def create_import(conn, *, text, source, country='ru', lang='ru', fingerprint: str) -> dict:
    preview = preview_import(text, source, country, lang)
    if preview["errors"]:
        raise ValueError("импорт содержит ошибки: " + "; ".join(e["message"] for e in preview["errors"]))
    if fingerprint != preview["fingerprint"]:
        raise ValueError("предпросмотр устарел: проверьте изменённый импорт")
    _lock(conn, f"gap-ui:import:{fingerprint}")
    existing = conn.execute(
        "SELECT * FROM gap_runs WHERE sources->>'ui_import_fingerprint' = %s ORDER BY id LIMIT 1",
        (fingerprint,),
    ).fetchone()
    if existing:
        return existing
    country, lang = country.strip().lower(), lang.strip().lower()
    run = store.create_run(
        conn, scope={"genres": [], "hubs": False, "imports": preview["items"]},
        country=country, lang=lang,
        sources={"ui_import_fingerprint": fingerprint, "ui_cancelled": False,
                 "ui_import": {"items": preview["items"], "country": country, "lang": lang}},
        budget={"cards": preview["count"], "search_pages": 1, "queries_per_candidate": 3, "rs_cards": 20},
        rule_versions={"ui_jobs": "1", "exact": exact.ALGORITHM_VERSION},
    )
    for item in preview["items"]:
        # An import is provenance, not a store fetch: no fabricated observation/date.
        store.upsert_candidate(conn, run["id"], item["app_id"], reasons=[f"импорт: {item['source']}"])
    store.enqueue_task(conn, run["id"], "compute", "ui:collect", {"operation": "collect"})
    return run


def _ids(conn, run_id: int, app_ids: list[str] | None) -> list[str]:
    if app_ids is None:
        rows = conn.execute("SELECT gp_app_id FROM gap_candidates WHERE run_id = %s ORDER BY gp_app_id LIMIT 201",
                            (run_id,)).fetchall()
        ids = [r["gp_app_id"] for r in rows]
    else:
        if not isinstance(app_ids, list) or len(app_ids) > MAX_ITEMS:
            raise ValueError("app_ids: список не больше 200 кандидатов")
        ids = sorted({_package(app_id) for app_id in app_ids})
    if not ids or len(ids) > MAX_ITEMS:
        raise ValueError("нужно от 1 до 200 кандидатов")
    found = conn.execute("SELECT gp_app_id FROM gap_candidates WHERE run_id = %s AND gp_app_id = ANY(%s)",
                         (run_id, ids)).fetchall()
    if {r["gp_app_id"] for r in found} != set(ids):
        raise ValueError("не все app_ids принадлежат запуску")
    return ids


def _budget(value) -> dict:
    """Бюджет запуска сопоставления: границы проверяются здесь, а не в обработчике."""
    limits = dict(BUDGET_DEFAULTS)
    if value is None:
        return limits
    if not isinstance(value, dict):
        raise ValueError("budget: объект с полями rs_cards, search_pages, queries_per_candidate")
    unknown = set(value) - set(BUDGET_DEFAULTS)
    if unknown:
        raise ValueError("budget: неизвестные поля " + ", ".join(sorted(unknown)))
    for key, (low, high) in BUDGET_LIMITS.items():
        if key not in value:
            continue
        number = value[key]
        if not isinstance(number, int) or isinstance(number, bool) or not low <= number <= high:
            raise ValueError(f"budget.{key}: целое от {low} до {high}")
        limits[key] = number
    return limits


def enqueue(conn, run_id: int, *, operation: str, app_ids: list[str] | None = None,
            package: str | None = None, relation: str | None = None,
            author: str | None = None, basis: str | None = None,
            budget: dict | None = None, launch_id: str | None = None) -> dict:
    if operation not in ("check", "recompute", "manual_link"):
        raise ValueError("operation: check, recompute или manual_link")
    _mutation(conn, run_id)
    run = _run(conn, run_id)
    if _cancelled(run):
        raise ValueError("запуск отменён; сначала resume")
    ids = _ids(conn, run_id, app_ids)
    payload = {"operation": operation, "app_ids": ids}
    if operation == "manual_link":
        if app_ids is None or len(ids) != 1:
            raise ValueError("manual_link: выберите одного кандидата")
        if budget is not None or launch_id is not None:
            raise ValueError("budget и launch_id допустимы только для check/recompute")
        _package(package)
        if relation not in _RELATIONS:
            raise ValueError("relation: direct_analog, related или possible_match")
        if not isinstance(author, str) or not author.strip() or not isinstance(basis, str) or not basis.strip():
            raise ValueError("manual_link: author и basis обязательны")
        if len(author) > 200 or len(basis) > 8000:
            raise ValueError("author/basis слишком длинные")
        payload.update(package=package, relation=relation, author=author.strip(), basis=basis.strip())
    elif any(value is not None for value in (package, relation, author, basis)):
        raise ValueError("package/relation/author/basis допустимы только для manual_link")
    if budget is not None:
        payload["budget"] = _budget(budget)
    if launch_id is not None and (not isinstance(launch_id, str) or not _LAUNCH_ID.fullmatch(launch_id)):
        raise ValueError("launch_id: 32 шестнадцатеричных символа")
    fingerprint = store.content_hash(payload)
    previous = conn.execute(
        f"""SELECT * FROM gap_tasks WHERE run_id = %s AND {_WRAPPERS}
            AND input->>'request_fingerprint' = %s ORDER BY id DESC""", (run_id, fingerprint),
    ).fetchall()
    active = next((t for t in previous if t["status"] in ("pending", "running")), None)
    if active:
        return active
    generation = max((t["input"].get("generation", 0) for t in previous), default=0) + 1
    # launch_id не входит в fingerprint: он различает запуски с одинаковым составом и бюджетом.
    task_input = {**payload, "request_fingerprint": fingerprint, "generation": generation}
    if launch_id is not None:
        task_input["launch_id"] = launch_id
    task = store.enqueue_task(conn, run_id, "compute", f"ui:request:{fingerprint}:{generation}", task_input)
    _sync_status(conn, run_id)
    return task


def _select(conn, run_id: int, app_ids, limit, sort: str, order: str) -> list[str]:
    """Кандидаты запуска сопоставления: явный список либо первые N по выбранной сортировке."""
    if app_ids is not None:
        if not isinstance(app_ids, list) or not 1 <= len(app_ids) <= MAX_LAUNCH_ITEMS:
            raise ValueError(f"app_ids: список от 1 до {MAX_LAUNCH_ITEMS} кандидатов")
        ids = sorted({_package(app_id) for app_id in app_ids})
    else:
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_LAUNCH_ITEMS:
            raise ValueError(f"limit: от 1 до {MAX_LAUNCH_ITEMS} кандидатов")
        if sort not in ("ratings", "id") or order not in ("asc", "desc"):
            raise ValueError("sort: ratings или id; order: asc или desc")
        direction = "ASC" if order == "asc" else "DESC"
        key = "NULLIF(o.normalized->>'ratings', '')::numeric" if sort == "ratings" else "c.gp_app_id"
        rows = conn.execute(
            f"""SELECT c.gp_app_id FROM gap_candidates c
                LEFT JOIN gap_observations o ON o.id = c.observation_id
                WHERE c.run_id = %(run)s
                ORDER BY {key} {direction} NULLS LAST, c.gp_app_id LIMIT %(limit)s""",
            {"run": run_id, "limit": limit},
        ).fetchall()
        ids = [r["gp_app_id"] for r in rows]
    if not ids:
        raise ValueError("в выборке нет кандидатов")
    found = {r["gp_app_id"] for r in conn.execute(
        "SELECT gp_app_id FROM gap_candidates WHERE run_id = %s AND gp_app_id = ANY(%s)", (run_id, ids)).fetchall()}
    if found != set(ids):
        raise ValueError("не все app_ids принадлежат запуску")
    return ids


def launch(conn, run_id: int, *, operation: str = "check", app_ids=None, limit: int | None = None,
           sort: str = "ratings", order: str = "desc", budget: dict | None = None) -> dict:
    """Запуск сопоставления из интерфейса: состав, бюджет и общий launch_id для чанков."""
    if operation not in ("check", "recompute"):
        raise ValueError("operation: check или recompute")
    _mutation(conn, run_id)
    _run(conn, run_id)
    active = conn.execute(
        f"""SELECT count(*) AS n FROM gap_tasks WHERE run_id = %s AND {_WRAPPERS}
            AND key LIKE 'ui:request:%%' AND status IN ('pending', 'running')""", (run_id,),
    ).fetchone()["n"]
    if active:
        raise ValueError("сопоставление уже выполняется: дождитесь завершения или остановите запуск")
    limits = _budget(budget)
    ids = _select(conn, run_id, app_ids, limit, sort, order)
    launch_id = uuid.uuid4().hex
    tasks = [enqueue(conn, run_id, operation=operation, app_ids=ids[i:i + MAX_ITEMS],
                     budget=limits, launch_id=launch_id) for i in range(0, len(ids), MAX_ITEMS)]
    return {"launch_id": launch_id, "operation": operation, "candidates": len(ids),
            "budget": limits, "tasks": [t["id"] for t in tasks]}


def worker_state(conn, run_id: int) -> dict:
    """Живость обработчика по пульсу задач: реестр процессов теряется при перезапуске API."""
    row = conn.execute(
        """SELECT count(*) FILTER (WHERE status = 'running' AND heartbeat_at > now() - interval '2 minutes') AS alive,
                  count(*) FILTER (WHERE status IN ('pending', 'running')) AS queued
           FROM gap_tasks WHERE run_id = %(run)s AND key LIKE 'ui:%%'""",
        {"run": run_id},
    ).fetchone()
    return {"alive": bool(row["alive"]), "queued": row["queued"]}


def worker_registry(run_id: int) -> dict:
    process = _WORKERS.get(run_id)
    if process is None:
        return {"pid": None, "exit_code": None}
    return {"pid": process.pid, "exit_code": process.poll()}


def spawn_worker(run_id: int, state: dict) -> dict:
    """Поднимает отдельный процесс-обработчик. Вызывать после фиксации очереди."""
    if state.get("alive"):
        return {"state": "running", **worker_registry(run_id), "log": None}
    if not state.get("queued"):
        return {"state": "idle", "pid": None, "exit_code": None, "log": None}
    process = _WORKERS.get(run_id)
    if process is not None and process.poll() is None:
        return {"state": "running", **worker_registry(run_id), "log": _log_path(run_id)}
    log_path = _log_path(run_id)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "ab") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "rustore_catalog", "gap", "work", "--apply", "--run-id", str(run_id)],
            stdout=log, stderr=log, start_new_session=True,
            cwd=str(Path(__file__).resolve().parents[2]),
        )
    _WORKERS[run_id] = process
    return {"state": "started", **worker_registry(run_id), "log": str(log_path)}


def _log_path(run_id: int) -> Path:
    return Path(os.environ.get("GAP_WORKER_LOG_DIR", "/tmp/rustore-gap")) / f"worker-{run_id}.log"



def _worker_key(run_id: int) -> str:
    return f"gap-ui:worker:{run_id}"


def control(conn, run_id: int, action: str) -> dict:
    """Cancel is cooperative. Resume requires the previous worker to have stopped."""
    if action not in ("cancel", "resume"):
        raise ValueError("action: cancel или resume")
    if action == "resume":
        locked = conn.execute(
            "SELECT pg_try_advisory_xact_lock(hashtextextended(current_schema() || ':' || %s, 0)) AS locked",
            (_worker_key(run_id),),
        ).fetchone()["locked"]
        if not locked:
            raise ValueError("worker ещё работает: он остановится между кандидатами; повторите resume после остановки")
    _mutation(conn, run_id)
    _run(conn, run_id)
    conn.execute("UPDATE gap_runs SET sources = sources || %s WHERE id = %s",
                 (Jsonb({"ui_cancelled": action == "cancel"}), run_id))
    if action == "cancel":
        conn.execute(f"""UPDATE gap_tasks SET status = 'cancelled', finished_at = now()
                         WHERE run_id = %s AND {_WRAPPERS} AND status = 'pending'""", (run_id,))
        return store.set_run_status(conn, run_id, "cancelled")
    # The worker lock also proves any running wrapper is abandoned, not merely slow.
    conn.execute(f"""UPDATE gap_tasks SET status = 'pending', finished_at = NULL
                     WHERE run_id = %s AND {_WRAPPERS} AND status IN ('cancelled', 'failed', 'running')""", (run_id,))
    return conn.execute("UPDATE gap_runs SET status = 'planned', finished_at = NULL WHERE id = %s RETURNING *",
                        (run_id,)).fetchone()


def _sync_status(conn, run_id: int) -> dict:
    run = _run(conn, run_id)
    if _cancelled(run):
        return store.set_run_status(conn, run_id, "cancelled")
    tasks = conn.execute(f"SELECT status, result FROM gap_tasks WHERE run_id = %s AND {_WRAPPERS}",
                         (run_id,)).fetchall()
    statuses = {t["status"] for t in tasks}
    if "running" in statuses:
        status = "running"
    elif "pending" in statuses:
        status = "planned"
    elif statuses & {"failed", "cancelled"} or any((t["result"] or {}).get("partial") for t in tasks):
        status = "partial"
    else:
        status = "finished"
    conn.execute("UPDATE gap_runs SET finished_at = NULL WHERE id = %s AND %s IN ('planned', 'running')",
                 (run_id, status))
    return store.set_run_status(conn, run_id, status)


class _MatcherConnection:
    """Core matchers commit their own tasks, but UI wrappers own run lifecycle.

    Intercept only store.set_run_status's SQL; other queries/transactions remain
    untouched. Heartbeats follow the core's existing progress commits. In
    particular an AnalogMatcher cannot undo a concurrently committed cancel.
    """

    def __init__(self, conn, task_id):
        self.conn, self.task_id = conn, task_id

    def execute(self, query, params=None):
        if isinstance(query, str) and re.match(r"\s*UPDATE\s+gap_runs\s+SET\s+status\s*=", query, re.I):
            return self.conn.execute("SELECT * FROM gap_runs WHERE id = %s", (params["id"],))
        return self.conn.execute(query, params)

    def commit(self):
        self.conn.execute("UPDATE gap_tasks SET heartbeat_at = clock_timestamp() WHERE id = %s", (self.task_id,))
        self.conn.commit()

    def rollback(self):
        self.conn.rollback()


class _BoundedRS:
    """Durable request-attempt ledger shared by exact, analog and manual work.

    Core caches still apply. Failures spend the budget too, including after a
    crash/resume. Adapter-internal bounded transport retries remain its concern.
    The client is lazy and only ever constructed by work().

    Without a launch budget the limits stay pinned to the run: one search page and
    the run's own ``rs_cards``. A launch carries its own budget and is accounted
    separately, so several launches of one run never spend each other's requests.
    """

    def __init__(self, conn, run, *, budget: dict | None = None, launch_id: str | None = None,
                 candidates: int | None = None):
        self.conn, self.run = conn, run
        self.client = None
        self.launch_id = launch_id
        if budget is None:
            count = self.conn.execute(
                "SELECT count(*) AS n FROM gap_candidates WHERE run_id = %s", (run["id"],)
            ).fetchone()["n"]
            self.limits = {
                "rs_cards": min(20, max(0, int((run["budget"] or {}).get("rs_cards", 20) or 0))),
                "search_pages": 1,
                "queries_per_candidate": 3,
                "candidates": min(count, MAX_ITEMS),
            }
        else:
            self.limits = {**budget, "candidates": candidates or 0}

    def _request(self, kind, identity, call):
        run_id = self.run["id"]
        limits = self.limits
        if kind == "card":
            limit = limits["rs_cards"]
        else:
            limit = limits["queries_per_candidate"] * limits["candidates"] * limits["search_pages"] + 20
        used = self.conn.execute(
            """SELECT COALESCE(sum(attempts), 0) AS n FROM gap_tasks
               WHERE run_id = %(run)s AND kind = %(kind)s AND key LIKE 'ui-network:%%'
                 AND (%(launch)s::text IS NULL OR input->>'launch_id' = %(launch)s)""",
            {"run": run_id, "kind": kind, "launch": self.launch_id},
        ).fetchone()["n"]
        if used >= limit:
            what = "карточек RuStore" if kind == "card" else "страниц поиска RuStore"
            raise ValueError(f"исчерпан бюджет {what}: {limit}")
        if self.launch_id:
            identity = {**identity, "launch_id": self.launch_id}
        task = store.enqueue_task(self.conn, run_id, kind, "ui-network:" + store.content_hash(identity), identity)
        store.start_task(self.conn, task["id"])
        self.conn.commit()  # charge before I/O, even if the process dies during the request
        try:
            if self.client is None:
                self.client = RuStoreClient()
            result = call(self.client)
        except Exception as exc:
            store.fail_task(self.conn, task["id"], f"{type(exc).__name__}: {exc}")
            self.conn.commit()
            raise
        store.finish_task(self.conn, task["id"], {"received": result is not None})
        self.conn.commit()
        return result

    def card(self, package):
        _package(package)

        def fetch(client):
            card = client.card(package)
            if card is not None and (card.get("packageName") != package or card.get("appType") != "GAMES"):
                raise ValueError("карточка RuStore не соответствует пакету игры/appType=GAMES")
            return card

        return self._request("card", {"package": package}, fetch)

    def _page(self, page):
        pages = self.limits["search_pages"]
        if not isinstance(page, int) or isinstance(page, bool) or not 1 <= page <= pages:
            raise ValueError(f"UI: бюджет поиска — не больше {pages} страниц")

    def search_page(self, query, page=1):
        self._page(page)
        return self._request("search", {"query": query, "page": page}, lambda c: c.search_page(query, page))

    def category_page(self, category, page=1):
        self._page(page)
        return self._request("search", {"category": category, "page": page}, lambda c: c.category_page(category, page))

    def close(self):
        if self.client is not None:
            self.client.close()


def _unknown(conn, run_id, app_id, message):
    conn.execute("""UPDATE gap_candidates SET unknowns = array_append(unknowns, %s), updated_at = now()
                    WHERE run_id = %s AND gp_app_id = %s AND NOT (%s = ANY(unknowns))""",
                 (message, run_id, app_id, message))


def _collect_card(conn, run, app_id):
    task = store.enqueue_task(conn, run["id"], "card", f"card:{app_id}", {"app_id": app_id})
    if task["status"] == "done":
        if not (task["result"] or {}).get("found"):
            raise ValueError("карточка Google Play ранее не найдена")
        return task["result"]
    planned = conn.execute("SELECT count(*) AS n FROM gap_tasks WHERE run_id = %s AND kind = 'card' AND key LIKE 'card:%%'",
                           (run["id"],)).fetchone()["n"]
    budget = min(MAX_ITEMS, max(0, int(run["budget"].get("cards", 0))))
    if planned > budget:
        store.fail_task(conn, task["id"], "исчерпан бюджет карточек Google Play")
        raise ValueError("исчерпан бюджет карточек Google Play")
    store.start_task(conn, task["id"])
    conn.commit()
    try:
        raw = gp.card(app_id, lang=run["lang"], country=run["country"])
        if raw is None:
            raise ValueError("карточка Google Play недоступна (404)")
        normalized = gp.normalize_card(raw)
        if normalized.get("app_id") != app_id or not str(normalized.get("genre_id") or "").startswith("GAME"):
            raise ValueError("карточка Google Play не соответствует пакету игры/genre_id=GAME*")
        updated = raw.get("updated")
        event = datetime.fromtimestamp(updated, tz=timezone.utc) if isinstance(updated, (int, float)) else None
        sources = {i["app_id"]: i["source"] for i in run["scope"].get("imports", [])}
        observation = store.add_observation(
            conn, store="google_play", fetch_key=f"ui-card:{task['id']}:{task['attempts'] + 1}",
            external_id=app_id, normalized=normalized, raw=raw, source_event_at=event,
            context={"lang": run["lang"], "country": run["country"], "source": sources.get(app_id)},
            provenance={"adapter": "rustore_catalog.gap.gp.card", "import_source": sources.get(app_id),
                        "ui_import_fingerprint": run["sources"].get("ui_import_fingerprint")}, task_id=task["id"],
        )
        store.set_candidate_observation(conn, run["id"], app_id, observation["id"])
        result = {"found": True, "observation_id": observation["id"]}
        store.finish_task(conn, task["id"], result)
        conn.commit()
        return result
    except Exception as exc:
        store.fail_task(conn, task["id"], f"{type(exc).__name__}: {exc}")
        conn.commit()
        raise


def _manual(conn, run, app_id, payload, rs):
    package = payload["package"]
    raw = rs.card(package)
    if raw is None or raw.get("packageName") != package or raw.get("appType") != "GAMES":
        raise ValueError("карточка RuStore не найдена или не является выбранной игрой")
    observation = store.add_observation(
        conn, store="rustore", fetch_key=f"ui-manual:{conn.task_id}:{store.content_hash(raw)}",
        external_id=package, raw=raw, normalized=exact.light_card(raw), task_id=conn.task_id,
        context={"lang": run["lang"], "country": run["country"]},
        provenance={"adapter": "rustore_catalog.gap.rustore.card", "purpose": "manual_link"},
    )
    existing = conn.execute("SELECT * FROM gap_links WHERE run_id = %s AND gp_app_id = %s AND rustore_package = %s FOR UPDATE",
                            (run["id"], app_id, package)).fetchone()
    decided = store.latest_decision(conn, "pair", store.pair_key(app_id, package), "link")
    if decided or (existing and (existing["relation"] in ("same_package", "other_build")
                                or (existing["relation"] == "possible_match" and payload["relation"] != "possible_match"))):
        conn.commit()  # keep the fetched evidence, but never rewrite the protected proposal
        raise ValueError("конфликт: у пары уже есть решение или защищённая точная связь; нужна отдельная перепроверка")
    link = store.upsert_link(
        conn, run["id"], app_id, package, payload["relation"], confidence="low",
        observation_id=observation["id"], algorithm_version="ui-manual-1",
        evidence={"manual": {"author": payload["author"], "basis": payload["basis"]},
                  "card_verified": True, "rs_observation_id": observation["id"], "rs_name": raw.get("appName")},
        replace_relations=_RELATIONS,
    )
    if link is None:
        raise ValueError("конфликт: вид связи изменился во время проверки")
    return {"link_id": link["id"], "relation": link["relation"], "partial": False}


def _execute(conn, run, app_id, payload, rs):
    operation = payload["operation"]
    if operation == "collect":
        return {**_collect_card(conn, run, app_id), "partial": False}
    if operation == "manual_link":
        return _manual(conn, run, app_id, payload, rs)
    result = {}
    if operation == "check":
        # Лимиты запуска передаются явно: карточки RuStore ограничивает журнал запросов,
        # а не счётчик задач, поэтому rs_card_budget здесь не используется.
        result["exact"] = exact.ExactMatcher(conn, run["id"], rs_client=rs, max_pages=1,
                                             max_queries=3, rs_card_budget=20,
                                             limits=payload.get("budget")).match(app_id, force=True)
    elif operation != "recompute":
        raise ValueError("неизвестная операция wrapper")
    try:
        plan = analogs.study_plan(conn, run["id"])
    except ValueError as exc:
        message = str(exc)
    else:
        if not plan["taxonomy"]["tags"]:
            message = "в релизе таксономии нет утверждённых механик; аналоги не проверены"
        else:
            rules = plan["rules"]
            bounds = (rules.get("query_budget"), rules.get("card_budget"), rules.get("search_pages"))
            if any(bound is None for bound in bounds):
                # Закреплённые правила старой формы: точный результат сохраняем, аналоги не считаем.
                message = "закреплённые правила исследования не содержат границ; аналоги не проверены"
            elif bounds[0] > 20 or bounds[1] > 40 or bounds[2] > 1:
                raise ValueError("закреплённые границы исследования превышают бюджет UI")
            else:
                matcher = analogs.AnalogMatcher(conn, run["id"], rs_client=rs)
                try:
                    result["analogs"] = matcher.match(app_id, force=True)
                finally:
                    matcher.close()
                result["partial"] = not result["analogs"].get("search", {}).get("complete", False)
                if result.get("exact", {}).get("absence_state") == "check_limited":
                    result["partial"] = True
                return result
    _unknown(conn, run["id"], app_id, message)
    return {**result, "partial": True, "unknowns": [message]}


def _drain(conn, run_id, summary):
    _mutation(conn, run_id)
    run = _run(conn, run_id)
    if _cancelled(run):
        conn.execute(f"UPDATE gap_tasks SET status = 'cancelled', finished_at = now() WHERE run_id = %s AND {_WRAPPERS} AND status IN ('pending', 'running')", (run_id,))
        _sync_status(conn, run_id)
        conn.commit()
        summary["cancelled"] += 1
        return
    tasks = conn.execute(f"SELECT * FROM gap_tasks WHERE run_id = %s AND {_WRAPPERS} AND status IN ('pending', 'running') ORDER BY id", (run_id,)).fetchall()
    # Snapshot the queue: submissions during execution wait for the next one-shot.
    conn.commit()
    for task in tasks:
        _mutation(conn, run_id)
        run = _run(conn, run_id)
        if _cancelled(run):
            conn.execute(f"UPDATE gap_tasks SET status = 'cancelled', finished_at = now() WHERE run_id = %s AND {_WRAPPERS} AND status IN ('pending', 'running')", (run_id,))
            _sync_status(conn, run_id)
            conn.commit()
            summary["cancelled"] += 1
            break
        progress = task["result"] or {"items": {}, "errors": [], "failed": {}}
        if task["status"] == "running":
            summary["recovered"] += 1
            progress["errors"].append({"message": "восстановлен wrapper после потери worker", "attempt": task["attempts"]})
        store.start_task(conn, task["id"])
        _sync_status(conn, run_id)
        conn.commit()
        worker_conn = _MatcherConnection(conn, task["id"])
        rs = None
        try:
            ids = _ids(conn, run_id, task["input"].get("app_ids"))
            progress["total"] = len(ids)
            budget = task["input"].get("budget")
            rs = _BoundedRS(worker_conn, run, budget=budget, launch_id=task["input"].get("launch_id"),
                            candidates=len(ids) if budget is not None else None)
            for app_id in ids:
                if _cancelled(_run(conn, run_id)):
                    break
                if app_id in progress["items"]:
                    continue
                try:
                    result = _execute(worker_conn, run, app_id, task["input"], rs)
                    progress["items"][app_id] = result
                    progress["failed"].pop(app_id, None)
                except Exception as exc:
                    conn.rollback()
                    error = f"{type(exc).__name__}: {exc}"
                    progress["failed"][app_id] = error
                    progress["errors"].append({"app_id": app_id, "message": error, "attempt": task["attempts"] + 1})
                    _unknown(conn, run_id, app_id, error)
                progress["partial"] = bool(progress["failed"]) or any(r.get("partial") for r in progress["items"].values())
                conn.execute("UPDATE gap_tasks SET result = %s, heartbeat_at = clock_timestamp() WHERE id = %s",
                             (Jsonb(progress), task["id"]))
                worker_conn.commit()
            _mutation(conn, run_id)
            if _cancelled(_run(conn, run_id)):
                conn.execute("UPDATE gap_tasks SET status = 'cancelled', result = %s, finished_at = now() WHERE id = %s",
                             (Jsonb(progress), task["id"]))
                summary["cancelled"] += 1
            elif progress["failed"]:
                store.fail_task(conn, task["id"], "; ".join(progress["failed"].values())[:8000])
                summary["failed"] += 1
            else:
                store.finish_task(conn, task["id"], progress)
                summary["done"] += 1
            _sync_status(conn, run_id)
            conn.commit()
        except Exception as exc:
            conn.rollback()
            _mutation(conn, run_id)
            progress["partial"] = True
            progress["errors"].append({"message": f"{type(exc).__name__}: {exc}", "attempt": task["attempts"] + 1})
            conn.execute("UPDATE gap_tasks SET result = %s WHERE id = %s", (Jsonb(progress), task["id"]))
            store.fail_task(conn, task["id"], f"{type(exc).__name__}: {exc}")
            _sync_status(conn, run_id)
            conn.commit()
            summary["failed"] += 1
        finally:
            if rs is not None:
                rs.close()
    _mutation(conn, run_id)
    _sync_status(conn, run_id)
    conn.commit()


def work(conn, run_id: int | None = None) -> dict:
    """One-shot snapshot drain. Only explicit caller/CLI --apply may invoke this."""
    if run_id is not None:
        _run(conn, run_id)
        ids = [run_id]
    else:
        ids = [r["run_id"] for r in conn.execute(
            f"SELECT DISTINCT run_id FROM gap_tasks WHERE {_WRAPPERS} AND status IN ('pending', 'running') ORDER BY run_id"
        ).fetchall()]
    summary = {"run_ids": ids, "done": 0, "failed": 0, "cancelled": 0, "recovered": 0, "busy": []}
    conn.commit()
    for current in ids:
        key = _worker_key(current)
        owned = conn.execute("SELECT pg_try_advisory_lock(hashtextextended(current_schema() || ':' || %s, 0)) AS locked",
                             (key,)).fetchone()["locked"]
        conn.commit()
        if not owned:
            summary["busy"].append(current)
            continue
        try:
            _drain(conn, current, summary)
        finally:
            conn.rollback()
            conn.execute("SELECT pg_advisory_unlock(hashtextextended(current_schema() || ':' || %s, 0))", (key,))
            conn.commit()
    return summary

"""Pure, offline exports of a caller-frozen GapDossier snapshot.

Only the public projection below crosses the export boundary. No database, clock,
filesystem or network access: the caller owns snapshot isolation and freshness.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import html
import io
import math
import re
from urllib.parse import parse_qsl, urlencode, urlsplit

__all__ = ["render_html", "render_csv"]

_UNKNOWN = "неизвестно"
_HIDDEN = "[служебные данные скрыты]"
_ERROR = "Ошибка источника; технический текст исключён из экспорта"
_PACKAGE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)+\Z")


def _safe_url(value):
    """Accept canonical public store cards only; never preserve arbitrary queries."""
    if not isinstance(value, str) or re.search(r"[\s\\\x00-\x1f\x7f]", value):
        return None
    try:
        url = urlsplit(value)
        if url.scheme != "https" or url.fragment or url.netloc not in {
            "play.google.com", "www.rustore.ru", "rustore.ru",
        }:
            return None  # exact netloc also rejects userinfo, ports and hostile suffixes
        if url.netloc == "play.google.com":
            if url.path != "/store/apps/details":
                return None
            pairs = parse_qsl(url.query, keep_blank_values=True, strict_parsing=True)
            params = dict(pairs)
            if len(params) != len(pairs) or set(params) - {"id", "hl", "gl"}:
                return None
            if not _PACKAGE.fullmatch(params.get("id", "")):
                return None
            if any(not re.fullmatch(r"[A-Za-z]{2,3}(?:[-_][A-Za-z]{2,4})?", params[k])
                   for k in ("hl", "gl") if k in params):
                return None
            return "https://play.google.com/store/apps/details?" + urlencode(
                [(k, params[k]) for k in ("id", "hl", "gl") if k in params]
            )
        prefix = "/catalog/app/"
        if url.query or not url.path.startswith(prefix):
            return None
        package = url.path[len(prefix):]
        if _PACKAGE.fullmatch(package):
            return "https://www.rustore.ru/catalog/app/" + package
    except ValueError:
        pass
    return None


_URL_TEXT = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s<>\"']+")
_PATH_TEXT = re.compile(
    r"(?i)(?:\b[A-Z]:[\\/]|\\\\)[^\s<>\"']+"
    r"|(?<![\w:])(?:~?/|\.{1,2}/)(?:[\w.~-]+/)+[^\s<>\"']*"
    r"|(?<!\w)/(?:home|tmp|var|etc|root|opt|srv|private|Users)(?:/[^\s<>\"']*)?"
)
_CREDENTIAL_TEXT = re.compile(
    r"(?i)\b(?:password|passwd|pwd|secret|token|api[_-]?key|authorization|"
    r"dsn|database_url|proxy(?:_url)?|device(?:_serial|_id)?|serial(?:_number)?)"
    r"\s*[:=]\s*(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)


def _text(value):
    if not isinstance(value, str):
        return None  # never stringify a source dictionary, even in a declared text field
    # Process URL-free fragments separately so path redaction cannot damage a
    # safe store URL, and credentials in other URLs never reach the output.
    parts, start = [], 0
    for match in _URL_TEXT.finditer(value):
        parts.append(_CREDENTIAL_TEXT.sub(_HIDDEN, _PATH_TEXT.sub(_HIDDEN, value[start:match.start()])))
        parts.append(_safe_url(match[0]) or _HIDDEN)
        start = match.end()
    parts.append(_CREDENTIAL_TEXT.sub(_HIDDEN, _PATH_TEXT.sub(_HIDDEN, value[start:])))
    return "".join(parts)


def _number(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def _boolean(value):
    return value if type(value) is bool else None


def _scalar(value):
    if isinstance(value, str):
        return _text(value)
    if type(value) is bool:
        return value
    return _number(value)


def _error(value):
    return _ERROR if value else None


def _fields(names, parser=_text):
    return dict.fromkeys(names.split(), parser)


# Every nested object has its own allowlist. Unknown extensions are omitted, not
# recursively serialized. "basis" is a union of public evidence, lists and text.
_CLAIMS = "primary_mechanic core_loop progression session_goal controls offline multiplayer languages theme availability_issue".split()
_RULES = {
    **_fields("query_budget search_pages card_budget local_limit few_analogs_max max_age_days queries_per_candidate rs_cards", _number),
    "categories": [_text],
}
_VERSIONS = _fields("discover card exact analogs profiles profile explain import review export")
_SUPPLY = _fields("confirmed_products confirmed_cards pending_candidates aggregator_cards non_aggregator_cards unknown_source_cards", _number)
_CARD = {
    **_fields("app_id package_name title developer developer_id genre genre_id summary description installs_text version updated app_name company_name public_company_id app_type app_status downloads_text version_name app_ver_updated_at aggregator_source"),
    **_fields("score ratings reviews min_installs price rating_avg rating_votes downloads_bucket monthly_downloads weekly_downloads", _number),
    **_fields("free contains_ads offers_iap unavailable_location", _boolean),
    "currency": _text, "url": _safe_url, "themes": [_text],
}
_SCHEMAS = {
    "claim": {"status": _text, "value": "value", "evidence": ["evidence"]},
    "profile": {"taxonomy_version": _text, **dict.fromkeys(_CLAIMS, "claim")},
    "taxonomy": {"version": _text, "tags": [{"id": _text, "name": _text}]},
    "context": {
        **_fields("country lang source_kind source_ref kind category genre collection"),
        **_fields("position page page_size total total_pages search_query_id", _number),
    },
    "provenance": {
        **_fields("adapter source source_kind source_ref source_times source_fetched_at imported_at purpose content_hash"),
        **_fields("snapshot_observation_id observation_id task_id", _number),
        "url": _safe_url,
    },
    "limits": {
        **_RULES,
        **_fields("limited truncated exhausted incomplete unresolved query_budget_exhausted card_budget_exhausted rs_cards_exhausted search_pages_exhausted", _boolean),
    },
    "search": {
        **_fields("state absence_state gp_app_id checked_at computed_at"),
        **_fields("complete limited truncated incomplete", _boolean),
        **_fields("pages_viewed total_pages total_elements matched viewed games", _number),
        "queries": ["basis"], "steps": ["evidence"], "local": "evidence",
        "limits": "limits", "rules": _RULES, "unknowns": [_text],
        "observation_ids": [_number], "candidates": ["evidence"],
        "accepted": ["evidence"], "rejected": ["evidence"], "unresolved": ["evidence"],
        "error": _error, "errors": _error,
    },
    "evidence": {
        **_fields("source quote note version checked_at fetched_at source_event_at content_hash evidence_hash evidence_id algorithm_version taxonomy_version relation effective_state human_verdict verdict field check reason query kind state absence_state package_name rustore_package gp_app_id app_name company_name aggregator_source source_known_at title developer confidence"),
        **_fields("id observation_id result_id attempt decision_id task_id snapshot_observation_id pages_viewed total_pages total_elements page search_page search_position matched viewed games name_similarity developer_similarity", _number),
        **_fields("found card_verified source_known complete limited truncated exhausted incomplete needs_recheck in_catalog", _boolean),
        "url": _safe_url, "unknowns": [_text], "shared_loop": [_text],
        "shared_theme": [_text], "shared_mechanic": _text,
        "observation_ids": [_number], "evidence_ids": [_text],
        "value": "value", "left": "claim_or_value", "right": "claim_or_value",
        "profile": "profile", "claim": "claim", "comparison": "evidence",
        "differences": ["evidence"], "difference": "evidence",
        "evidence": "basis", "link": "evidence", "links": ["evidence"],
        "identities": ["evidence"], "exact": "search", "search": "search",
        "rules": _RULES, "limits": "limits", "supply": _SUPPLY,
        "context": "context", "provenance": "provenance", "result": "evidence",
        "queries": ["basis"], "steps": ["evidence"], "local": "evidence",
        "candidates": ["evidence"], "accepted": ["evidence"], "rejected": ["evidence"],
        "unresolved": ["evidence"], "error": _error, "errors": _error,
    },
    "run": {
        **_fields("id candidates", _number),
        **_fields("status country lang started_at finished_at taxonomy_version note last_success"),
        "active": _boolean,
        "scope": {
            **_fields("kind source country lang imported_at fingerprint"),
            "genres": [_text], "app_ids": [_text], "hubs": _boolean,
            "count": _number, "parent_run_id": _number, "selected_only": _boolean,
            "analog_study": {"taxonomy": "taxonomy", "rules": _RULES, "algorithm_version": _text},
        },
        "sources": _fields("google_play rustore source kind import"),
        "budget": {**_RULES, **_fields("gp_cards candidates requests discoveries max_candidates", _number)},
        "rule_versions": _VERSIONS,
        "tasks": _fields("pending running done failed cancelled skipped blocked", _number),
    },
    "candidate": {
        **_fields("id run_id observation_id ratings score decision_id confirmed_analogs possible_analogs confirmed_products", _number),
        **_fields("gp_app_id title developer installs_text country lang fetched_at rs_fetched_at absence_state exact_state pick_verdict updated_at revision report_status checked_at"),
        **_fields("stale research_complete", _boolean),
        "gap_flags": [_text], "reasons": [_text], "unknowns": [_text], "profile": "profile",
    },
    "link": {
        **_fields("id observation_id decision_id", _number),
        **_fields("rustore_package relation effective_state evidence_hash title aggregator_source fetched_at"),
        **_fields("in_catalog card_verified", _boolean),
        "evidence": "evidence", "profile": "profile", "url": _safe_url,
    },
    "observation": {
        **_fields("id", _number),
        **_fields("store external_id query fetched_at source_event_at content_hash"),
        "context": "context", "normalized": _CARD, "provenance": "provenance",
    },
    "decision": {
        "id": _number,
        **_fields("kind verdict subject_key author basis decided_at claim"),
    },
    "task": {
        **_fields("id attempts", _number),
        **_fields("kind key status started_at finished_at heartbeat_at"),
        "error": _error,
        "input": {
            **_fields("app_id gp_app_id package_name query kind operation country lang relation author basis"),
            "app_ids": [_text], "max_pages": _number, "observation_id": _number,
        },
        "result": "evidence",
    },
    "report": {
        "computed_at": _text, "why_player_chooses": _text, "acquisition_hypothesis": _text,
        "findings": [{**_fields("observation possible_difference risk next_experiment kind"), "basis": "basis"}],
        "search": "search", "supply": _SUPPLY, "unknowns": [_text],
    },
    "filters": _fields("run_id q mechanic flag state pick sort order limit offset", _scalar),
}


def _project(value, schema, depth=0):
    if depth > 24:
        return None
    if isinstance(schema, str):
        if schema == "basis":
            if isinstance(value, list):
                return [_project(v, "basis", depth + 1) for v in value]
            schema = "evidence" if isinstance(value, dict) else _scalar
        elif schema == "claim_or_value":
            schema = "claim" if isinstance(value, dict) else "value"
        if schema == "value":
            return [_scalar(v) for v in value if not isinstance(v, (dict, list))] if isinstance(value, list) else _scalar(value)
        if isinstance(schema, str):
            schema = _SCHEMAS[schema]
    if callable(schema):
        return schema(value)
    if isinstance(schema, list):
        return [_project(v, schema[0], depth + 1) for v in value] if isinstance(value, list) else []
    if not isinstance(value, dict):
        return {}
    result = {key: _project(value[key], child, depth + 1) for key, child in schema.items() if key in value}
    if schema is _SCHEMAS["claim"] and result.get("status") == "unknown":
        result["value"] = None
    return result


_LIMITATIONS = [
    "Снимок описывает только выбранное исследование, не весь рынок и не гарантированную нишу.",
    "Не найдено выполненным поиском не означает отсутствия игры или альтернатив в RuStore.",
    "Установки Google Play — накопленный диапазон; это не месячные скачивания RuStore и не прогноз спроса.",
    "Подтверждение связи не подтверждает сегодняшнюю доступность, установку или запуск игры.",
    "Неизвестное не заменяется нулём. Число подтверждённых связей не является полнотой поиска.",
    "Экспорт содержит только публичные поля; исходные ответы, технические ошибки, пути, устройства и секреты исключены.",
]
_WITHHELD = "Выводы отчёта неактуальны или не рассчитаны: требуется пересчёт; признаки гэпа и число продуктов не показаны."
# API отдаёт состояние задачи расчёта: актуальный отчёт — "done". "current" принимается
# для вызывающих, которые нормализуют состояние сами.
_CURRENT_REPORT = {"done", "current"}


def _store_url(store, package):
    if not isinstance(package, str) or not _PACKAGE.fullmatch(package):
        return None
    if store == "google_play":
        return "https://play.google.com/store/apps/details?id=" + package
    if store == "rustore":
        return "https://www.rustore.ru/catalog/app/" + package
    return None


def _snapshot(snapshot):
    """Build new containers only; never mutate or render the caller's raw object."""
    run = _project(snapshot.get("run"), "run")
    items = []
    for raw in snapshot.get("items") or []:
        if not isinstance(raw, dict):
            continue
        candidate = _project(raw.get("candidate"), "candidate")
        # Unknown report states fail closed.
        current = candidate.get("report_status") in _CURRENT_REPORT and candidate.get("stale") is False
        report = _project(raw.get("report"), "report") if isinstance(raw.get("report"), dict) else None
        current = current and report is not None
        if not current:
            candidate.update(gap_flags=[], reasons=[_WITHHELD], confirmed_products=None)
            report = {"computed_at": report.get("computed_at")} if report else None
        if candidate.get("research_complete") is not True:
            candidate["confirmed_products"] = None
        candidate["url"] = _store_url("google_play", candidate.get("gp_app_id"))
        item = {
            "candidate": candidate, "run": _project(raw.get("run"), "run") or run,
            "links": _project(raw.get("links"), ["link"]),
            "observations": _project(raw.get("observations"), ["observation"]),
            "history": _project(raw.get("history"), ["decision"]),
            "tasks": _project(raw.get("tasks"), ["task"]),
            "report": report, "taxonomy": _project(raw.get("taxonomy"), "taxonomy"),
        }
        for observation in item["observations"]:
            observation["url"] = _store_url(observation.get("store"), observation.get("external_id"))
        items.append(item)
    return {
        "generated_at": _text(snapshot.get("generated_at")), "run": run,
        "filters": _project(snapshot.get("filters"), "filters"),
        "total": _number(snapshot.get("total")), "exported": len(items), "items": items,
        "limitations": list(dict.fromkeys(_LIMITATIONS + [
            text for value in snapshot.get("limitations") or [] if (text := _text(value))
        ])),
    }


# Labels are presentation only, never keys collected from an untrusted mapping.
_LABELS = {
    "generated_at": "Дата экспорта", "total": "Всего в срезе", "exported": "Экспортировано кандидатов",
    "run": "Запуск исследования", "filters": "Фильтры среза", "limitations": "Ограничения",
    "id": "ID", "run_id": "ID запуска", "candidate_id": "ID кандидата", "gp_app_id": "Пакет Google Play",
    "title": "Название", "developer": "Разработчик", "ratings": "Оценки Google Play, шт.",
    "score": "Средняя оценка Google Play, баллы из 5", "installs_text": "Установки Google Play за всё время, диапазон",
    "country": "Регион", "lang": "Язык", "fetched_at": "Получено из источника", "rs_fetched_at": "Наблюдение RuStore",
    "observation_id": "ID наблюдения", "observation_ids": "ID наблюдений", "source_event_at": "Дата события источника",
    "content_hash": "Хеш содержимого", "evidence_hash": "Хеш оснований", "decision_id": "ID решения",
    "revision": "Ревизия оценки и решений", "updated_at": "Дата изменения оценки", "checked_at": "Дата проверки",
    "computed_at": "Дата расчёта", "started_at": "Начало", "finished_at": "Завершение", "last_success": "Последний успешный ответ",
    "exact_state": "Точная игра в RuStore", "absence_state": "Состояние поиска точной игры",
    "confirmed_analogs": "Подтверждённые прямые связи, шт.", "possible_analogs": "Возможные аналоги, шт.",
    "confirmed_products": "Подтверждённые продукты-аналоги в проверке, шт.", "confirmed_cards": "Подтверждённые карточки, шт.",
    "pending_candidates": "Непроверенные кандидаты, шт.", "aggregator_cards": "Агрегаторные карточки, шт.",
    "non_aggregator_cards": "Неагрегаторные карточки, шт.", "unknown_source_cards": "Карточки с неизвестным источником, шт.",
    "report_status": "Состояние отчёта", "stale": "Снимок устарел", "research_complete": "Исследование завершено",
    "gap_flags": "Признаки гэпа", "reasons": "Почему это кандидат", "unknowns": "Неизвестные сведения",
    "pick_verdict": "Решение об отборе", "profile": "Профиль игрового опыта", "status": "Состояние",
    "value": "Значение", "evidence": "Основания", "source": "Источник", "quote": "Цитата", "note": "Примечание",
    "version": "Версия", "taxonomy_version": "Версия таксономии", "taxonomy": "Закреплённая таксономия",
    "rule_versions": "Версии правил", "algorithm_version": "Версия алгоритма", "scope": "Границы выборки",
    "sources": "Источники выборки", "budget": "Бюджет исследования", "active": "Выполняется", "candidates": "Кандидаты",
    "primary_mechanic": "Основная механика", "core_loop": "Игровой цикл", "progression": "Развитие",
    "session_goal": "Цель сессии", "controls": "Управление", "offline": "Офлайн", "multiplayer": "Мультиплеер",
    "languages": "Языки игры", "theme": "Тематика", "availability_issue": "Проблема доступности",
    "rustore_package": "Пакет RuStore", "relation": "Вид связи", "effective_state": "Подтверждение связи",
    "in_catalog": "Есть в локальном каталоге", "aggregator_source": "Агрегаторный источник",
    "card_verified": "Карточка проверена", "url": "Ссылка магазина", "store": "Магазин",
    "external_id": "Идентификатор источника", "query": "Поисковый запрос", "context": "Контекст наблюдения",
    "normalized": "Публичные поля карточки", "provenance": "Происхождение", "adapter": "Адаптер",
    "history": "История решений", "kind": "Вид", "verdict": "Решение", "subject_key": "Стабильный ключ субъекта",
    "author": "Автор", "basis": "Основания", "decided_at": "Дата решения", "claim": "Утверждение",
    "tasks": "Проверки", "key": "Ключ задачи", "attempts": "Попытки", "error": "Ошибка", "errors": "Ошибки",
    "heartbeat_at": "Последняя активность", "input": "Параметры проверки", "result": "Результат проверки",
    "report": "Объяснение кандидата", "findings": "Выводы", "observation": "Наблюдение",
    "possible_difference": "Возможное продуктовое отличие", "risk": "Риск", "next_experiment": "Следующий эксперимент",
    "why_player_chooses": "Почему игрок выберет нашу игру?", "acquisition_hypothesis": "Как до него дойти? Гипотеза привлечения",
    "search": "Границы и журнал поиска", "supply": "Найденное предложение в границах проверки",
    "links": "Связи карточек", "observations": "Наблюдения источников", "tags": "Теги", "name": "Название тега",
    "summary": "Краткое описание", "description": "Описание", "reviews": "Отзывы Google Play, шт.",
    "min_installs": "Нижняя граница установок Google Play, шт.", "monthly_downloads": "Скачивания RuStore за месяц, шт.",
    "weekly_downloads": "Скачивания RuStore за неделю, шт.", "downloads_text": "Скачивания RuStore, диапазон",
    "rating_avg": "Средняя оценка RuStore, баллы из 5", "rating_votes": "Оценки RuStore, шт.",
    "complete": "Проверка полна", "state": "Состояние", "queries": "Выполненные запросы", "steps": "Шаги поиска",
    "pages_viewed": "Просмотрено страниц", "total_pages": "Всего страниц", "limits": "Лимиты",
    "rules": "Правила исследования", "local": "Локальный срез", "unresolved": "Не разрешено",
    "accepted": "Принятые кандидаты", "rejected": "Отклонённые кандидаты", "found": "Найдено",
    "result_id": "ID разбора", "attempt": "Попытка разбора", "evidence_id": "ID свидетельства",
    "evidence_ids": "ID свидетельств", "snapshot_observation_id": "ID исходного снимка", "task_id": "ID задачи",
    "source_fetched_at": "Исходная дата получения", "source_times": "Происхождение дат", "source_ref": "Контекст источника",
    "source_kind": "Вид источника", "imported_at": "Дата импорта", "purpose": "Назначение",
    "q": "Поиск", "mechanic": "Механика", "flag": "Вид гэпа", "pick": "Отбор", "sort": "Сортировка",
    "order": "Порядок", "limit": "Лимит среза", "offset": "Смещение среза", "genres": "Жанры", "hubs": "Хабы",
    "app_ids": "Пакеты", "analog_study": "План проверки аналогов", "count": "Количество", "parent_run_id": "Исходный запуск",
    "selected_only": "Только отобранные", "fingerprint": "Отпечаток выборки", "comparison": "Сравнение",
    "differences": "Различия", "difference": "Различие", "field": "Свойство", "left": "Google Play / левая сторона",
    "right": "RuStore / правая сторона", "shared_loop": "Общий игровой цикл", "shared_theme": "Общая тематика",
    "shared_mechanic": "Общая механика", "identities": "Решения об идентичности продуктов", "exact": "Поиск точной игры",
    "human_verdict": "Решение человека", "needs_recheck": "Требуется перепроверка", "source_known": "Источник известен",
    "limited": "Проверка ограничена", "truncated": "Выдача усечена", "exhausted": "Лимит исчерпан", "incomplete": "Проверка неполна",
}


def _label(key):
    return _LABELS.get(key, key)


# Пересылаемый отчёт читает человек: внутренние коды состояний переводятся в подписи.
# CSV остаётся машинным — там значения не переводятся.
_VALUE_LABELS = {
    "found": "Соответствие найдено",
    "not_found_by_search": "Не найдено выполненным поиском",
    "unchecked": "Проверка не завершена",
    "not_checked": "Поиск не выполнялся",
    "confirmed": "Подтверждено",
    "rejected": "Отклонено",
    "unsure": "Не уверен",
    "unreviewed": "Без решения",
    "proposed": "Предложено, не подтверждено",
    "suggested": "Предложено, не подтверждено",
    "needs_recheck": "Нужна перепроверка",
    "inferred": "Предположение",
    "unknown": "Неизвестно",
    "same_package": "Тот же пакет",
    "other_build": "Другая сборка",
    "possible_match": "Возможное соответствие",
    "direct_analog": "Прямой аналог",
    "related": "Смежная игра",
    "pending": "Ожидает",
    "running": "Выполняется",
    "done": "Готово",
    "current": "Актуален",
    "failed": "Ошибка",
    "cancelled": "Отменено",
    "outdated": "Сохранённый отчёт устарел",
    "candidate": "Кандидат",
    "link": "Связь карточек",
    "fact": "Факт",
    "card": "Карточка",
    "search": "Поиск",
    "compute": "Расчёт",
    "discover": "Обнаружение",
}


def _display(value):
    if value is None or value == "":
        return _UNKNOWN
    if type(value) is bool:
        return "да" if value else "нет"
    return str(value)


def _plain(value):
    if isinstance(value, dict):
        return "\n".join(f"{_label(k)}: {_plain(v)}" for k, v in value.items()) or "нет сведений"
    if isinstance(value, list):
        return "\n".join(_plain(v) for v in value) or "нет записей"
    return _display(value)


def _escape(value):
    text = _display(value)
    return html.escape(_VALUE_LABELS.get(text, text), quote=True)


def _html_value(value):
    if isinstance(value, dict):
        return "<dl>" + "".join(f"<dt>{_escape(_label(k))}</dt><dd>{_html_value(v)}</dd>" for k, v in value.items()) + "</dl>" if value else '<span class="muted">нет сведений</span>'
    if isinstance(value, list):
        return "<ul>" + "".join(f"<li>{_html_value(v)}</li>" for v in value) + "</ul>" if value else '<span class="muted">нет записей</span>'
    safe = _safe_url(value)
    if safe:
        return f'<a href="{_escape(safe)}" rel="noopener noreferrer" referrerpolicy="no-referrer">{_escape(safe)}</a>'
    return _escape(value)


_CSS = """
:root{color-scheme:dark;--bg:#15191d;--panel:#171a1f;--raised:#1d242c;--line:#232b33;--border:#313e47;--muted:#8c95a1;--text:#f0f5f6;--blue:#1e88fb;--queued:#2a333c;--space:16px}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.5 system-ui,sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1480px;margin:auto;padding:var(--space)}header{border-bottom:1px solid var(--border);padding-bottom:var(--space)}
h1{font-size:29px;line-height:1.1;letter-spacing:-.035em;margin:8px 0 16px}h2{font-size:18px}h3,summary{font-size:16px}
p{margin:8px 0}section,article{margin-top:15px;padding:10px 16px 14px;background:var(--panel);border:1px solid var(--line);border-radius:8px;min-width:0}
a{color:var(--blue)}.muted,dt{color:var(--muted)}.notice{border-left:3px solid var(--blue);padding-left:14px}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:15px}.table-wrap{overflow-x:auto}table{width:100%;border-collapse:collapse;text-align:left}caption{text-align:left;font-weight:600;padding:8px 0}
th,td{padding:8px;vertical-align:top;border-bottom:1px solid var(--line);overflow-wrap:anywhere}th{font-weight:600}thead{background:var(--raised)}
summary{cursor:pointer;padding:8px 0}details details{margin-top:8px;border-top:1px solid var(--line)}dl{display:grid;grid-template-columns:minmax(140px,1fr) minmax(0,3fr);gap:8px 14px;margin:8px 0}
dt,dd{margin:0;overflow-wrap:anywhere}dd{white-space:pre-wrap}dd dl{white-space:normal}ul{padding-left:20px;margin:8px 0}li{margin:4px 0}code,.foreign{font-family:ui-monospace,monospace;overflow-wrap:anywhere}
.controls{display:flex;flex-wrap:wrap;align-items:end;gap:14px;margin:14px 0}label{display:grid;gap:8px}input,select,button{font:inherit;color:var(--text);background:var(--raised);border:1px solid var(--border);border-radius:8px;padding:6px 11px;max-width:100%}
:focus-visible{outline:2px solid var(--blue);outline-offset:2px}svg{display:block;width:100%;height:30px}.found{fill:var(--blue)}.searched{fill:var(--border)}.unchecked{fill:var(--queued)}[hidden]{display:none!important}
@media(max-width:900px){.grid{grid-template-columns:minmax(0,1fr)}dl{grid-template-columns:minmax(0,1fr)}dd{padding-left:14px}main{padding:8px}h1{font-size:24px}}
@media print{.controls{display:none}body{color:#15191d;background:#f0f5f6}section,article,thead{background:transparent;color:inherit}a{color:inherit}.table-wrap{overflow:visible}}
"""
# Constant JS, no interpolation or JSON script blocks. Native details remain
# readable without it; only already-escaped DOM text is searched.
_JS = """
(() => {
  const search = document.getElementById('search');
  const state = document.getElementById('state');
  const rows = [...document.querySelectorAll('[data-candidate-row]')];
  const dossiers = [...document.querySelectorAll('[data-dossier]')];
  const texts = dossiers.map(d => d.textContent.toLocaleLowerCase());
  function filter() {
    const query = search.value.trim().toLocaleLowerCase();
    let visible = 0;
    rows.forEach((row, i) => {
      const show = (!state.value || row.dataset.state === state.value) && texts[i].includes(query);
      row.hidden = dossiers[i].hidden = !show;
      if (show) visible++;
    });
    document.getElementById('visible').textContent = 'Показано: ' + visible + ' из ' + rows.length;
  }
  search.addEventListener('input', filter);
  state.addEventListener('change', filter);
  document.querySelectorAll('[data-filter-state]').forEach(button => {
    button.addEventListener('click', () => { state.value = button.dataset.filterState; filter(); });
  });
  rows.forEach((row, i) => row.querySelector('a').addEventListener('click', () => {
    dossiers[i].querySelector('details').open = true;
  }));
  filter();
})();
"""
_STATES = (
    ("found", "Соответствие найдено", "found"),
    ("not_found_by_search", "Не найдено выполненным поиском", "searched"),
    ("unchecked", "Ещё не проверено / проверка ограничена", "unchecked"),
)


def _exact(candidate):
    value = candidate.get("exact_state")
    return value if value in {"found", "not_found_by_search"} else "unchecked"


def _composition(items):
    counts = {key: sum(_exact(item["candidate"]) == key for item in items) for key, _, _ in _STATES}
    rects, rows, offset = [], [], 0
    for key, label, css in _STATES:
        width = counts[key] / len(items) * 100 if items else 0
        rects.append(f'<rect class="{css}" x="{offset:.6f}" y="0" width="{width:.6f}" height="10"/>')
        offset += width
        rows.append(f'<tr><th scope="row"><button type="button" data-filter-state="{key}">{label}</button></th><td>{counts[key]}</td></tr>')
    return (
        '<section aria-labelledby="composition-heading"><h2 id="composition-heading">Состав экспортированной выборки</h2>'
        f'<p>Знаменатель: {len(items)} кандидатов. Это результаты проверки, не доли рынка.</p>'
        '<svg viewBox="0 0 100 10" preserveAspectRatio="none" role="img" aria-labelledby="chart-title chart-desc">'
        '<title id="chart-title">Состав выборки по поиску точной игры</title>'
        '<desc id="chart-desc">Числа и фильтры доступны в таблице ниже; неизвестные включены.</desc>'
        + "".join(rects) + '</svg><table><caption>Число кандидатов по состоянию поиска</caption>'
        '<thead><tr><th scope="col">Состояние</th><th scope="col">Кандидаты, шт.</th></tr></thead>'
        '<tbody>' + "".join(rows) + '</tbody></table></section>'
    )


def _dossier(item, index):
    candidate = item["candidate"]
    title = candidate.get("title") or candidate.get("gp_app_id")
    sections = []
    for key in ("links", "report", "observations", "history", "tasks", "taxonomy", "run"):
        sections.append(f'<details><summary>{_escape(_label(key))}</summary>{_html_value(item[key])}</details>')
    return (
        f'<article id="candidate-{index}" data-dossier><details><summary>{_escape(title)} · '
        f'Ревизия {_escape(candidate.get("revision"))}</summary>'
        '<h3>Игра Google Play и состояние исследования</h3>' + _html_value(candidate)
        + '<p class="muted">Подтверждение связи, проверка карточки и доступность — разные факты. '
        'Профили альтернатив и основания раскрыты в связях карточек.</p>'
        + "".join(sections) + '</details></article>'
    )


def render_html(snapshot: dict) -> str:
    """Render a self-contained Russian dossier report, usable via file:// offline."""
    data = _snapshot(snapshot)
    digest = base64.b64encode(hashlib.sha256(_JS.encode()).digest()).decode("ascii")
    csp = f"default-src 'none'; script-src 'sha256-{digest}'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; connect-src 'none'"
    output = [
        '<!doctype html><html lang="ru"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f'<meta http-equiv="Content-Security-Policy" content="{html.escape(csp, quote=True)}">',
        '<meta name="referrer" content="no-referrer"><title>Гэп Google Play — снимок исследования</title>',
        '<style>' + _CSS + '</style></head><body><main><header>',
        '<p class="muted">Google Play → RuStore · зафиксированный срез</p>',
        '<h1>Гэп Google Play</h1>',
        _html_value({k: data[k] for k in ("generated_at", "total", "exported", "filters")}),
        '</header><div class="grid"><section><h2>Контекст исследования</h2>',
        _html_value(data["run"]), '</section><section><h2>Ограничения вывода</h2>',
        _html_value(data["limitations"]), '</section></div>', _composition(data["items"]),
        '<section><h2>Кандидаты</h2><p class="notice">Неизвестное не равно нулю. '
        'Число подтверждённых связей — не доказательство дефицита аналогов.</p>',
        '<div class="controls"><label for="search">Поиск в досье<input id="search" type="search" placeholder="Название, пакет, механика, основания"></label>',
        '<label for="state">Точная игра в RuStore<select id="state"><option value="">Все состояния</option>',
        ''.join(f'<option value="{key}">{label}</option>' for key, label, _ in _STATES),
        '</select></label><p id="visible" role="status" aria-live="polite"></p></div>',
        '<noscript><p>Поиск отключён. Все строки и раскрываемые досье доступны без JavaScript.</p></noscript>',
        '<div class="table-wrap"><table><caption>Кандидаты и исходные сигналы Google Play</caption><thead><tr>',
    ]
    columns = ("title", "ratings", "score", "installs_text", "exact_state", "confirmed_analogs", "possible_analogs", "research_complete", "checked_at")
    output.append(''.join(f'<th scope="col">{_escape(_label(k))}</th>' for k in columns) + '</tr></thead><tbody>')
    for index, item in enumerate(data["items"]):
        candidate = item["candidate"]
        output.append(f'<tr data-candidate-row data-state="{_exact(candidate)}"><th scope="row"><a href="#candidate-{index}">{_escape(candidate.get("title") or candidate.get("gp_app_id"))}</a><br><span class="muted">{_escape(candidate.get("developer"))}</span></th>')
        output.extend(f'<td>{_escape(candidate.get(key))}</td>' for key in columns[1:])
        output.append('</tr>')
    output.append('</tbody></table></div>')
    if not data["items"]:
        output.append('<p>В этом срезе нет кандидатов. Проверьте фильтры исходного исследования.</p>')
    output.append('</section><h2>Исследовательские досье</h2>')
    output.extend(_dossier(item, index) for index, item in enumerate(data["items"]))
    output.append('</main><script>' + _JS + '</script></body></html>')
    return ''.join(output)


# A candidate is one CSV row; nested public sections are readable multiline cells.
# The metadata-only row for an empty snapshot preserves its date/filter/limitations.
_CSV_CANDIDATE = (
    "id", "run_id", "gp_app_id", "title", "developer", "url", "country", "lang",
    "observation_id", "fetched_at", "rs_fetched_at", "ratings", "score", "installs_text",
    "absence_state", "exact_state", "confirmed_analogs", "possible_analogs", "confirmed_products",
    "report_status", "checked_at", "stale", "research_complete", "pick_verdict", "decision_id",
    "revision", "updated_at", "gap_flags", "reasons", "unknowns", "profile",
)
_CSV_META = ("generated_at", "total", "exported", "filters", "limitations")
_CSV_SECTIONS = ("links", "observations", "history", "tasks", "report", "taxonomy", "run")


def _csv_cell(value):
    if type(value) in (int, float):
        return _plain(value)  # число не является формулой, а кавычка испортила бы тип ячейки
    text = _plain(value)
    # Spreadsheet parsers may trim Unicode spaces or controls before evaluating.
    # Prefix before *all* original whitespace, including tab/CR/LF payloads.
    leading = text[:len(text) - len(text.lstrip())]
    if text.lstrip().startswith(("=", "+", "-", "@")) or any(c in leading for c in "\t\r\n"):
        return "'" + text
    return text


def render_csv(snapshot: dict) -> str:
    """Render UTF-8 BOM CSV with explicit units, metadata and formula-safe cells."""
    data = _snapshot(snapshot)
    output = io.StringIO(newline="")
    output.write("\ufeff")
    writer = csv.writer(output, lineterminator="\r\n")
    extra = ("Версии правил", "Версия таксономии", "ID решений истории", "ID наблюдений источников", "Состояния связей RuStore", "Дата расчёта отчёта")
    writer.writerow([_label(k) if k != "id" else "ID кандидата" for k in (*_CSV_META, *_CSV_CANDIDATE)] + list(extra) + [_label(k) for k in _CSV_SECTIONS])
    for item in data["items"] or [None]:
        candidate = item["candidate"] if item else {}
        run = item["run"] if item else data["run"]
        report = (item["report"] or {}) if item else {}
        values = [data[k] for k in _CSV_META] + [candidate.get(k) for k in _CSV_CANDIDATE]
        values += [
            run.get("rule_versions"), (item["taxonomy"].get("version") if item else None) or run.get("taxonomy_version"),
            [d.get("id") for d in item["history"]] if item else [],
            [o.get("id") for o in item["observations"]] if item else [],
            [{k: link.get(k) for k in ("rustore_package", "relation", "effective_state", "decision_id", "evidence_hash", "card_verified")} for link in item["links"]] if item else [],
            report.get("computed_at"),
        ]
        values += [item[k] if item else run if k == "run" else None for k in _CSV_SECTIONS]
        writer.writerow([_csv_cell(value) for value in values])
    return output.getvalue()

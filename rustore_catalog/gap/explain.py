"""Чистое объяснение наблюдаемого гэпа; без I/O и автоматического подтверждения связей."""

from __future__ import annotations

from copy import deepcopy

__all__ = ["explain"]


_EXACT = {"same_package", "other_build", "possible_match"}
_FUNCTIONAL = {
    "primary_mechanic", "core_loop", "progression", "session_goal",
    "offline", "multiplayer", "languages", "controls",
}
_INCOMPLETE = {
    "check_limited", "not_found_in_local", "limited", "incomplete", "unknown",
    "pending", "running", "not_started", "failed", "error",
}


def _known(claim: dict) -> bool:
    value = claim.get("value")
    return (value is not None and value != [] and value != {}
            and (not isinstance(value, str) or bool(value.strip())))


def _evidenced(claim: dict) -> bool:
    evidence = claim.get("evidence")
    return (claim.get("status") == "confirmed" and _known(claim)
            and isinstance(evidence, list) and bool(evidence)
            and all(isinstance(item, dict) and bool(item) for item in evidence))


def _state(link: dict) -> str:
    if link.get("needs_recheck") or link.get("effective_state") == "needs_recheck":
        return "needs_recheck"
    if link.get("effective_state") == "rejected" or link.get("human_verdict") == "rejected":
        return "rejected"
    if (link.get("effective_state") == "confirmed"
            and link.get("human_verdict") == "confirmed" and link.get("decision_id") is not None):
        return "confirmed"
    return "pending"


def _verified(link: dict) -> bool:
    evidence = link.get("evidence") or {}
    if "card_verified" in evidence:
        return evidence["card_verified"] is True
    # В журнале этапа 2 check=package записывается только после получения живой карточки.
    return link.get("relation") in _EXACT and evidence.get("check") == "package"


def _source(link: dict) -> str:
    evidence = link.get("evidence") or {}
    source = evidence.get("aggregator_source")
    aggregator = isinstance(source, str) and bool(source.strip())
    known = evidence.get("source_known") is True
    if "source_known" not in evidence and link.get("relation") in _EXACT:
        known = aggregator and _verified(link)
    if not known:
        return "unknown_source_cards"
    return "aggregator_cards" if aggregator else "non_aggregator_cards"


def _limited(data: dict) -> bool:
    # Числовые бюджеты — границы исследования, не свидетельство их исчерпания.
    return any(bool(value) for key, value in data.items()
               if key in {"error", "errors", "limited", "truncated", "exhausted", "incomplete",
                          "unresolved", "unreviewed_candidates", "unviewed_pages"}
               or key.endswith(("_exhausted", "_truncated", "_limited")))


def _search_problems(journal: dict, *, exact: bool = False) -> list[str]:
    problems = []
    if exact:
        if journal.get("absence_state") not in {"not_found_by_search", "found"}:
            problems.append("поиск точной игры не завершён")
    elif journal.get("complete") is not True or journal.get("state") in _INCOMPLETE:
        problems.append("поиск аналогов не завершён")
    if _limited(journal) or _limited(journal.get("limits") or {}):
        problems.append("есть ошибки, ограничения или непросмотренные кандидаты")
    local = journal.get("local")
    if isinstance(local, dict) and local.get("complete") is False:
        problems.append("локальная выборка просмотрена не полностью")
    queries = journal.get("queries") or []
    if not queries:
        problems.append("нет журнала выполненных запросов")
    for query in queries:
        if not isinstance(query, dict):
            if exact or not isinstance(query, str) or not query.strip():
                problems.append("неизвестна глубина запроса")
            continue
        if (_limited(query) or query.get("complete") is False
                or query.get("unknowns") or _limited(query.get("limits") or {})):
            problems.append("запрос выполнен с ошибкой или не полностью")
        if exact or "pages_viewed" in query or "total_pages" in query:
            viewed, total = query.get("pages_viewed"), query.get("total_pages")
            if (type(viewed) is not int or type(total) is not int
                    or viewed < 1 or total < 0 or viewed < total):
                problems.append("выдача усечена либо её глубина неизвестна")
    for step in journal.get("steps") or []:
        result = step.get("result") or {}
        if _limited(step) or (isinstance(result, dict) and _limited(result)):
            problems.append("ошибка проверки карточки")
    # Это неизвестность запуска, а не поиска карточки. Старая просьба о ручном
    # решении проверяется по текущим links, а не по сохранённой фразе журнала.
    informational = {"установка и запуск не проверялись",
                     "совпадение по названию требует подтверждения человеком"}
    if any(not exact or item not in informational for item in journal.get("unknowns") or []):
        problems.append("в журнале остались неизвестные результаты проверки")
    return list(dict.fromkeys(problems))


def explain(profile: dict, *, links: list[dict], search: dict, exact: dict | None,
            rules: dict, identities: list[dict] = ()) -> dict:
    """Счётчики продуктов относятся к подтверждённым прямым аналогам в границах выполненного поиска."""
    unknowns = list(search.get("unknowns") or [])
    if exact:
        unknowns.extend(exact.get("unknowns") or [])
    # v_gap_links содержит одну текущую строку на пакет; повтор строки не удваивает карточку.
    current = {link["rustore_package"]: link for link in links}
    candidates = dict(current)
    unresolved_exact = False
    if exact:
        for item in exact.get("accepted") or []:
            package = item.get("package_name") or item.get("rustore_package")
            if not package:
                unresolved_exact = True
                unknowns.append("в журнале exact найден кандидат без идентификатора карточки")
                continue
            previous = current.get(package)
            if (previous and previous.get("relation") not in _EXACT
                    and _state(previous) not in {"confirmed", "rejected"}):
                # Новая автоматическая классификация не отклоняет старое exact-предложение.
                unresolved_exact = True
            if package not in candidates:
                candidates[package] = {
                    "rustore_package": package, "relation": item.get("relation", "possible_match"),
                    "effective_state": "proposed", "needs_recheck": False,
                    "human_verdict": None, "decision_id": None,
                    "observation_id": item.get("observation_id"),
                    "evidence": item.get("evidence", item),
                }
    active = [link for link in candidates.values() if _state(link) != "rejected"]
    direct = [link for link in active if link.get("relation") == "direct_analog"
              and _state(link) == "confirmed" and _verified(link)]
    pending = {link["rustore_package"] for link in active
               if _state(link) != "confirmed" or not _verified(link)}
    if pending:
        unknowns.append(f"не завершена ручная проверка или проверка карточек: {len(pending)}")
    for link in active:
        comparison = (link.get("evidence") or {}).get("comparison") or {}
        unknowns.extend(comparison.get("unknowns") or [])

    # Объединяем только ручные идентичности. Имена, механика и APK не являются ключом продукта.
    parents = {}

    def root(package):
        parents.setdefault(package, package)
        while parents[package] != package:
            parents[package] = parents[parents[package]]
            package = parents[package]
        return package

    latest_identities = {}
    for identity in identities:
        left, right = identity.get("left"), identity.get("right")
        if not left or not right or identity.get("decision_id") is None:
            continue
        pair = tuple(sorted((left, right)))
        previous = latest_identities.get(pair)
        if previous is None or identity["decision_id"] > previous["decision_id"]:
            latest_identities[pair] = identity
    confirmed_identities = [item for item in latest_identities.values() if item.get("verdict") == "confirmed"]
    for identity in confirmed_identities:
        left, right = root(identity["left"]), root(identity["right"])
        parents[right] = left
    supply = {
        "confirmed_products": len({root(link["rustore_package"]) for link in direct}),
        "confirmed_cards": len(direct), "pending_candidates": len(pending),
        "aggregator_cards": 0, "non_aggregator_cards": 0, "unknown_source_cards": 0,
    }
    for link in direct:
        supply[_source(link)] += 1
    if supply["unknown_source_cards"]:
        unknowns.append("источник части подтверждённых карточек аналогов неизвестен")

    findings = []

    def finding(kind, observation, basis, possible_difference, risk, next_experiment):
        findings.append({"kind": kind, "observation": observation, "basis": deepcopy(basis),
                         "possible_difference": possible_difference, "risk": risk,
                         "next_experiment": next_experiment})

    exact_links = [link for link in active if link.get("relation") in _EXACT]
    manual_warning = "совпадение по названию требует подтверждения человеком"
    if exact and manual_warning in (exact.get("unknowns") or []):
        has_candidates = bool(exact.get("accepted")) or any(link.get("relation") in _EXACT for link in current.values())
        if not has_candidates:
            unresolved_exact = True
        elif not unresolved_exact and all(_state(link) == "confirmed" for link in exact_links):
            unknowns = [item for item in unknowns if item != manual_warning]
    exact_problems = _search_problems(exact, exact=True) if exact else ["нет журнала поиска точной игры"]
    if unresolved_exact:
        exact_problems.append("не все предложения точного соответствия разрешены текущими решениями")
    if exact:
        for step in exact.get("steps") or []:
            result = step.get("result") or {}
            if step.get("found") or (isinstance(result, dict) and result.get("found")):
                package = result.get("package_name") or exact.get("gp_app_id")
                resolved = current.get(package)
                dismissed = resolved and (_state(resolved) == "rejected" or (
                    _state(resolved) == "confirmed" and resolved.get("relation") not in _EXACT))
                if not dismissed and not exact_links:
                    # Не выдаём отсутствие при противоречивом/неполном accepted.
                    exact_problems.append("журнал содержит найденную карточку без отклонения")
        if (exact.get("absence_state") == "found" and not exact.get("accepted")
                and not any(link.get("relation") in _EXACT for link in current.values())):
            exact_problems.append("журнал сообщает о находке без списка кандидатов")
    unknowns.extend(exact_problems)
    if not exact_problems and not exact_links:
        finding(
            "no_exact_match", "Точное соответствие не найдено выполненным поиском.",
            [{"exact": exact, "links": list(current.values())}],
            "Само отсутствие найденного соответствия не задаёт продуктового отличия.",
            "Это не утверждение об отсутствии игры во всём RuStore и не отсутствие альтернатив.",
            "Проверить другие названия и сборки; отдельно изучить прямые аналоги.",
        )

    found_exact = [link for link in exact_links if _verified(link)
                   and _state(link) != "needs_recheck"
                   and (link.get("relation") == "same_package" or _state(link) == "confirmed")]
    if any(_source(link) == "unknown_source_cards" for link in found_exact):
        unknowns.append("источник части найденных точных карточек неизвестен")
    if (found_exact and not unresolved_exact and len(found_exact) == len(exact_links)
            and all(_source(link) == "aggregator_cards" for link in found_exact)):
        finding(
            "only_aggregator", "Все найденные точные карточки имеют явно указанный агрегаторный источник.",
            found_exact, "Отличие способа публикации требует отдельной проверки пользы игроку.",
            "Агрегаторная карточка не означает отсутствие работающей игры; идентичность не подтверждается автоматически.",
            "Проверить установку и запуск найденных карточек и условия публикации.",
        )

    ready = all(profile.get(field, {}).get("status") == "confirmed"
                and _known(profile.get(field, {})) and bool(profile.get(field, {}).get("value"))
                for field in ("primary_mechanic", "core_loop"))
    if not ready:
        unknowns.append("недостаточно данных: механика и игровой цикл должны быть известны и подтверждены")
    search_problems = _search_problems(search)
    unknowns.extend(search_problems)
    limit = rules.get("few_analogs_max")
    valid_limit = type(limit) is int and limit >= 0
    if not valid_limit:
        unknowns.append("не задан корректный порог few_analogs_max")
    if (ready and not search_problems and not pending and not unresolved_exact
            and valid_limit and supply["confirmed_products"] <= limit):
        finding(
            "few_direct_analogs",
            f"В выполненной проверке найдено прямых аналогов-продуктов: {supply['confirmed_products']} (порог {limit}).",
            [{"profile": profile, "search": search, "rules": rules, "links": list(candidates.values()),
              "identities": confirmed_identities, "supply": supply}],
            "Малое число найденных аналогов — повод проверить потребность, не готовая ниша.",
            "Число относится только к заданным границам поиска, а не ко всему рынку.",
            "Расширить поиск по механике и проверить спрос на конкретное отличие прототипом.",
        )

    differences = []
    issues = []
    issue = profile.get("availability_issue") or {}
    if _evidenced(issue) and issue.get("value"):
        issues.append({"profile": profile, "claim": issue})
    for link in active:
        if _state(link) == "needs_recheck" or not _verified(link):
            continue
        evidence = link.get("evidence") or {}
        other = evidence.get("profile") or {}
        comparison = evidence.get("comparison") or {}
        for difference in comparison.get("differences") or []:
            field = difference.get("field")
            left, right = profile.get(field) or {}, other.get(field) or {}
            if field not in _FUNCTIONAL or not _evidenced(left) or not _evidenced(right):
                unknowns.append(f"не подтверждено функциональное различие поля {field}")
                continue
            # Готовое сравнение не заменяет актуальные claims, даже при наличии цитаты.
            if ("left" not in difference or "right" not in difference
                    or difference["left"] != left["value"] or difference["right"] != right["value"]
                    or left["value"] == right["value"]):
                unknowns.append(f"различие поля {field} не соответствует текущим профилям")
                continue
            differences.append({"link": link, "field": field, "left": left, "right": right,
                                "difference": difference, "taxonomy_version": profile.get("taxonomy_version")})
        issue = other.get("availability_issue") or {}
        if _evidenced(issue) and issue.get("value"):
            issues.append({"link": link, "claim": issue})
    if differences:
        finding(
            "functional_difference", "Есть явно сопоставленные функциональные различия подтверждённых профилей.",
            differences, "Проверить пользу подтверждённых различий: " + ", ".join(dict.fromkeys(d["field"] for d in differences)) + ".",
            "Различие не доказывает преимущества; отсутствие сведений не означает отсутствия функции.",
            "Повторить сравнение функций на актуальных версиях и проверить предпочтения игроков.",
        )
    if issues:
        finding(
            "availability_issue", "Есть конкретные подтверждённые свидетельства проблемы доступности/качества.",
            issues, "Проверить, решает ли устранение наблюдаемой проблемы задачу игрока.",
            "Проблема конкретного профиля не распространяется автоматически на другие версии и условия.",
            "Воспроизвести проблему в зафиксированных условиях и повторить проверку актуальной версии.",
        )

    unknowns = list(dict.fromkeys(unknowns))
    reasons = [item["observation"] for item in findings]
    if not reasons:
        reasons = ["недостаточно данных" if unknowns else "убедительного гэпа не найдено"]
    return {"gap_flags": [item["kind"] for item in findings], "reasons": reasons, "unknowns": unknowns,
            "supply": supply, "findings": findings, "why_player_chooses": None,
            "acquisition_hypothesis": None, "search": deepcopy(search)}

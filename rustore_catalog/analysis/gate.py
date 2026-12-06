"""Гейт мультиплеера: единственный источник правды.

Теги RuStore ловят не всё: игровые платформы помечены как однопользовательские,
поэтому у гейта два канала. Теги и наблюдения агента
(`analysis_results.is_multiplayer_observed`) читает `classify`, поэтому игра,
признанная многопользовательской по любому каналу, не попадает в очередь ни
вручную, ни при захвате. Тот же предикат `sql_not_multiplayer` отсекает её из
фильтра каталога и из черновика.

Списки тегов лежат здесь и больше нигде: ни во view, ни в API, ни в UI.
"""

from dataclasses import dataclass

# Жёсткий запрет: многопользовательские теги плюс MMORPG и MOBA как жанрообразующие
MP_HARD = (30, 39, 174, 38, 95)
# Только предупреждение: карточные битвы, соревновательная, сражения
MP_SOFT = (27, 73, 74)
# У игры может не быть ни одного тега: причину отказа всё равно надо показать человеку
OBSERVED_LABEL = "мультиплеер обнаружен при разборе"


@dataclass(frozen=True)
class Eligibility:
    """Что известно об игре на момент проверки."""

    allowed: bool
    hard_tags: list[dict]  # [{"id": 39, "label": "Многопользовательская игра"}]
    soft_tags: list[dict]
    untagged: bool  # тегов нет вообще: решение «без тега можно» должно быть аудируемо
    observed: bool = False  # агент видел мультиплеер своими глазами


class MultiplayerGameError(Exception):
    """Игру нельзя ставить в очередь: она многопользовательская."""

    def __init__(self, package_name: str, tags: list[dict]):
        self.package_name = package_name
        self.tags = tags  # структурированный список для ответа 409
        super().__init__(f"{package_name}: многопользовательская игра, теги {[t['label'] for t in tags]}")


def classify(conn, package_name: str) -> Eligibility:
    """Прочитать теги и наблюдения агента и решить, проходит ли игра в разбор."""
    rows = conn.execute(
        """SELECT t.id, t.label FROM game_tags gt JOIN tags t ON t.id = gt.tag_id
           WHERE gt.package_name = %(pkg)s AND t.id = ANY(%(ids)s) ORDER BY t.id""",
        {"pkg": package_name, "ids": list(MP_HARD + MP_SOFT)},
    ).fetchall()
    tag_count = conn.execute(
        "SELECT count(*) AS n FROM game_tags WHERE package_name = %(pkg)s", {"pkg": package_name}
    ).fetchone()["n"]
    observed = conn.execute(
        """SELECT EXISTS (SELECT 1 FROM analysis_results
           WHERE package_name = %(pkg)s AND is_multiplayer_observed) AS seen""",
        {"pkg": package_name},
    ).fetchone()["seen"]
    hard = [{"id": r["id"], "label": r["label"]} for r in rows if r["id"] in MP_HARD]
    soft = [{"id": r["id"], "label": r["label"]} for r in rows if r["id"] in MP_SOFT]
    if observed and not hard:
        hard = [{"id": None, "label": OBSERVED_LABEL}]
    return Eligibility(allowed=not hard, hard_tags=hard, soft_tags=soft, untagged=tag_count == 0,
                        observed=observed)


def assert_enqueueable(conn, package_name: str) -> Eligibility:
    """Бросить MultiplayerGameError, если игра многопользовательская."""
    eligibility = classify(conn, package_name)
    if not eligibility.allowed:
        raise MultiplayerGameError(package_name, eligibility.hard_tags)
    return eligibility


def sql_not_multiplayer(params: dict) -> str:
    """Фрагмент WHERE для запроса по `games` с псевдонимом `g`.

    Учитывает оба канала: теги и наблюдения агента. Дописывает параметр `mp`
    в словарь — его нельзя затирать снаружи.
    """
    params["mp"] = list(MP_HARD)
    return (
        "NOT EXISTS (SELECT 1 FROM game_tags gt WHERE gt.package_name = g.package_name"
        " AND gt.tag_id = ANY(%(mp)s))"
        " AND NOT EXISTS (SELECT 1 FROM analysis_results ar WHERE ar.package_name = g.package_name"
        " AND ar.is_multiplayer_observed)"
    )

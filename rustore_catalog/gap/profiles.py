"""Профили игрового опыта по закреплённой таксономии; даже direct_analog — предложение человеку."""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

__all__ = ["Claim", "Profile", "infer_profile", "validate_profile", "compare_profiles", "from_analysis"]

_STRING_FIELDS = ("primary_mechanic", "progression", "session_goal", "controls", "availability_issue")
_LIST_FIELDS = ("core_loop", "languages", "theme")
_BOOL_FIELDS = ("offline", "multiplayer")
_CLAIM_FIELDS = _STRING_FIELDS + _LIST_FIELDS + _BOOL_FIELDS


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _aware(value: Any) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("требуется timezone-aware ISO datetime")
    return value


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    status: Literal["unknown", "inferred", "confirmed"] = "unknown"
    value: Any = None
    evidence: list[dict] = Field(default_factory=list)

    @model_validator(mode="after")
    def _grounds(self):
        if self.status == "unknown":
            if self.value is not None:
                raise ValueError("unknown имеет value=null, а не false или пустой список")
        elif self.value is None or not self.evidence:
            raise ValueError("известное значение требует value и evidence")
        for item in self.evidence:
            source = item.get("source")
            if source == "store":
                if type(item.get("observation_id")) is not int or not _text(item.get("quote")):
                    raise ValueError("store требует observation_id:int и непустую quote")
                if self.status == "confirmed":
                    raise ValueError("карточка магазина не подтверждает факт")
            elif source in ("manual", "analysis"):
                if not _text(item.get("version")) or not isinstance(item.get("checked_at"), str):
                    raise ValueError("проверка требует version и checked_at ISO")
                _aware(item["checked_at"])
                if source == "manual" and not _text(item.get("note")):
                    raise ValueError("manual требует note")
                if source == "analysis" and (
                    type(item.get("result_id")) is not int
                    or type(item.get("attempt")) is not int
                    or not _text(item.get("evidence_id"))
                ):
                    raise ValueError("analysis требует result_id, attempt, evidence_id")
            else:
                raise ValueError("неизвестный source evidence")
        return self


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    taxonomy_version: str
    primary_mechanic: Claim = Field(default_factory=Claim)
    core_loop: Claim = Field(default_factory=Claim)
    progression: Claim = Field(default_factory=Claim)
    session_goal: Claim = Field(default_factory=Claim)
    controls: Claim = Field(default_factory=Claim)
    offline: Claim = Field(default_factory=Claim)
    multiplayer: Claim = Field(default_factory=Claim)
    languages: Claim = Field(default_factory=Claim)
    theme: Claim = Field(default_factory=Claim)
    availability_issue: Claim = Field(default_factory=Claim)

    @model_validator(mode="after")
    def _values(self):
        if not _text(self.taxonomy_version):
            raise ValueError("taxonomy_version не может быть пустой")
        for name in _CLAIM_FIELDS:
            value = getattr(self, name).value
            if value is None:
                continue
            if name in _STRING_FIELDS and not _text(value):
                raise ValueError(f"{name} требует непустую строку")
            if name in _BOOL_FIELDS and type(value) is not bool:
                raise ValueError(f"{name} требует bool, не 0/1 или строку")
            if name in _LIST_FIELDS and (
                type(value) is not list or not value or not all(_text(v) for v in value)
            ):
                raise ValueError(f"{name} требует список непустых строк")
            if name in _LIST_FIELDS and not all(_normalize(v) for v in value):
                raise ValueError(f"{name} требует содержательные строки")
        return self


_MECHANICS = {
    "match3": ("match3", "match-3", "three in a row", "три в ряд", "3 в ряд"),
    "merge": ("merge", "слияние", "объединение предметов", "соединение предметов"),
    "idle": ("idle", "инкрементальная игра", "идл"),
    "deckbuilder": ("deckbuilder", "deck builder", "deckbuilding", "deck-building", "колодостроение", "построение колоды"),
    "tower_defense": ("tower defense", "tower defence", "защита башен", "башенная защита"),
    "hidden_object": ("hidden object", "hidden objects", "поиск предметов", "поиск скрытых предметов"),
    "solitaire": ("solitaire", "пасьянс", "пасьянсы", "косынка"),
}

# Отдельно от жанров: только явные действия в description. Ключи стабильны;
# те же фразы нормализуют ручные элементы цикла, но не отдельные общие слова.
_LOOPS = {
    "составлять ряды из трех": ("составляйте ряды из трех", "собирайте три в ряд", "match three tiles", "match 3 tiles", "собирайте одинаковые фишки в ряд"),
    "объединять одинаковые предметы": ("объединяйте одинаковые предметы", "соединяйте одинаковые предметы", "merge identical objects", "merge identical items"),
    "собирать ресурсы": ("собирайте ресурсы", "collect resources", "collecting resources"),
    "улучшать здания": ("улучшайте здания", "upgrade buildings", "upgrading buildings"),
    "строить колоду": ("стройте колоду", "собирайте колоду", "build a deck", "build your deck"),
    "разыгрывать карты": ("разыгрывайте карты", "play cards", "playing cards"),
    "строить башни": ("стройте башни", "build towers", "place towers"),
    "отбивать волны врагов": ("отбивайте волны врагов", "defend against waves", "defend against enemy waves"),
    "искать скрытые предметы": ("ищите скрытые предметы", "находите спрятанные предметы", "find hidden objects"),
    "раскладывать карты": ("раскладывайте карты", "sort cards", "arrange cards"),
}


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")
    return " ".join(re.findall(r"[^\W_]+", text))


def _loop_key(text: str) -> str:
    key = _normalize(text)
    for canonical, aliases in _LOOPS.items():
        if key in {_normalize(v) for v in (canonical, *aliases)}:
            return canonical
    return key


def _quotes(text: str, phrases) -> list[str]:
    found = []
    for phrase in phrases:
        words = _normalize(phrase).split()
        if not words:
            continue
        pattern = r"(?<!\w)" + r"[\W_]+".join(re.escape(w).replace("е", "[её]") for w in words) + r"(?!\w)"
        for match in re.finditer(pattern, text, re.IGNORECASE):
            # Не переносим отрицание через границу предложения/явное противопоставление.
            boundary = r"[.!?;\n]|\bbut\b|,\s*а\s+"
            before = re.split(boundary, text[:match.start()], flags=re.I)[-1]
            after = re.split(boundary, text[match.end():], flags=re.I)[0]
            # Консервативно отбрасываем всю отрицательную клаузу, включая
            # «offline and multiplayer are not supported», а не только одно слово.
            negative = r"\b(?:не|нет|ни|без|нельзя|отсутств\w*|недоступ\w*|not|no|without|never|cannot|[a-z]+n['’]t|unavailable|unsupported|disabled|lacks?)\b"
            if re.search(negative, before, re.I) or re.search(negative, after, re.I):
                continue
            found.append(match.group())
    return list(dict.fromkeys(found))


def validate_profile(payload: dict, taxonomy: dict) -> dict:
    """Проверить схему и принадлежность primary закреплённому релизу; иначе ValueError."""
    profile = Profile.model_validate(payload)
    if profile.taxonomy_version != taxonomy["version"]:
        raise ValueError("версия профиля не совпадает со снимком таксономии")
    if profile.primary_mechanic.value is not None and profile.primary_mechanic.value not in {
        tag["id"] for tag in taxonomy["tags"]
    }:
        raise ValueError("primary_mechanic отсутствует в закреплённом релизе")
    return profile.model_dump(mode="json")


def infer_profile(card: dict, *, observation_id: int, taxonomy: dict) -> dict:
    """Словарные предложения с точными цитатами; отсутствие сведений остаётся unknown."""
    if type(observation_id) is not int:
        raise ValueError("observation_id должен быть int")
    profile = Profile(taxonomy_version=taxonomy["version"]).model_dump()
    texts = [card[k] for k in ("title", "summary", "description") if _text(card.get(k))]

    def claim(value, quotes):
        return {"status": "inferred", "value": value, "evidence": [
            {"source": "store", "observation_id": observation_id, "quote": quote}
            for quote in dict.fromkeys(quotes)
        ]}

    matches = {}
    for tag in taxonomy["tags"]:
        phrases = (*_MECHANICS.get(tag["id"], ()), tag["name"], *tag.get("aliases", []))
        quotes = [q for text in texts for q in _quotes(text, phrases)]
        if quotes:
            matches[tag["id"]] = quotes
    if len(matches) == 1:
        slug, quotes = next(iter(matches.items()))
        profile["primary_mechanic"] = claim(slug, quotes)

    loop, quotes = [], []
    description = card.get("description") or ""
    for canonical, aliases in _LOOPS.items():
        found = _quotes(description, (canonical, *aliases))
        if found:
            loop.append(canonical)
            quotes.extend(found)
    if loop:
        profile["core_loop"] = claim(loop, quotes)
    themes = list(dict.fromkeys(t for t in card.get("themes", []) if _text(t) and _normalize(t)))
    if themes:
        profile["theme"] = claim(themes, themes)

    for field, positive, negative in (
        ("offline", ("offline", "офлайн", "оффлайн", "без интернета", "без подключения к интернету", "no internet required", "no internet connection required", "play without internet"),
         ("requires internet", "internet connection required", "online only", "требуется интернет", "требуется подключение к интернету", "только онлайн", "no offline mode", "нет офлайн режима")),
        ("multiplayer", ("multiplayer", "мультиплеер", "многопользовательская игра", "играйте с друзьями"),
         ("single player only", "только одиночная игра", "no multiplayer", "без мультиплеера")),
    ):
        # Название само по себе не свидетельствует о поддержке режима.
        descriptions = [card[k] for k in ("summary", "description") if _text(card.get(k))]
        yes = [q for text in descriptions for q in _quotes(text, positive)]
        no = [q for text in descriptions for q in _quotes(text, negative)]
        if bool(yes) != bool(no):
            profile[field] = claim(bool(yes), yes or no)
    return validate_profile(profile, taxonomy)


def compare_profiles(left: dict, right: dict) -> dict:
    """Сравнение профилей не является человеческим подтверждением связи."""
    left, right = Profile.model_validate(left), Profile.model_validate(right)
    same_taxonomy = left.taxonomy_version == right.taxonomy_version
    unknowns = [name for name in _CLAIM_FIELDS if any(
        getattr(p, name).status == "unknown" for p in (left, right)
    )]
    if not same_taxonomy:
        unknowns.append("taxonomy_version")

    def values(profile, field):
        key = _loop_key if field == "core_loop" else _normalize
        return {key(v) for v in getattr(profile, field).value or []}

    shared_loop = sorted(values(left, "core_loop") & values(right, "core_loop"))
    shared_theme = sorted(values(left, "theme") & values(right, "theme"))
    mechanic = left.primary_mechanic.value
    shared_mechanic = mechanic if same_taxonomy and mechanic == right.primary_mechanic.value else None
    relation = "direct_analog" if shared_mechanic and shared_loop else (
        "related" if shared_mechanic or shared_theme else None
    )
    differences = []
    for name in ("offline", "multiplayer", "languages", "controls", "core_loop"):
        a, b = getattr(left, name), getattr(right, name)
        if a.status != "confirmed" or b.status != "confirmed":
            continue
        av, bv = a.value, b.value
        if name in ("languages", "core_loop"):
            av, bv = values(left, name), values(right, name)
        elif name == "controls":
            av, bv = _normalize(av), _normalize(bv)
        if av != bv:
            differences.append({"field": name, "left": a.value, "right": b.value,
                                "evidence": {"left": a.model_dump()["evidence"], "right": b.model_dump()["evidence"]}})
    return {"relation": relation, "shared_mechanic": shared_mechanic,
            "shared_loop": shared_loop, "shared_theme": shared_theme,
            "differences": differences, "unknowns": unknowns}


def from_analysis(
    result: dict, evidence: list[dict], *, taxonomy: dict, observation_id: int,
    version: str | None, as_of: datetime, max_age_days: int,
) -> dict | None:
    """Импорт закреплённого разбора: без актуальной версии и связанных свидетельств факт не подтверждается."""
    as_of = _aware(as_of)
    if type(max_age_days) is not int or max_age_days < 0 or type(observation_id) is not int:
        raise ValueError("неверные max_age_days или observation_id")
    if (result.get("status") != "ok" or result.get("taxonomy_version") != taxonomy["version"]
            or not _text(version) or result.get("app_version_name") != version
            or type(result.get("id")) is not int or result["id"] <= 0
            or type(result.get("attempt")) is not int or result["attempt"] <= 0):
        return None
    try:
        created_at = _aware(result.get("created_at"))
    except (TypeError, ValueError):
        return None
    if not timedelta(0) <= as_of - created_at <= timedelta(days=max_age_days):
        return None
    raw = result.get("raw") or {}
    if not isinstance(raw, dict):
        return None
    run = raw.get("run") or {}
    if not isinstance(run, dict) or run.get("status", "ok") != "ok" or run.get("game_version", version) != version:
        return None
    mechanics = raw.get("mechanics") or {}
    if not isinstance(mechanics, dict):
        return None
    pinned = {}
    for item in evidence:
        if (isinstance(item, dict) and type(item.get("result_id")) is int
                and item["result_id"] == result["id"] and not item.get("suppressed")
                and type(item.get("attempt", result["attempt"])) is int
                and item.get("attempt", result["attempt"]) == result["attempt"]
                and _text(item.get("evidence_id"))):
            pinned[item["evidence_id"]] = {
                "source": "analysis", "result_id": result["id"], "attempt": result["attempt"],
                "evidence_id": item["evidence_id"], "checked_at": created_at.isoformat(),
                "version": version, "observation_id": observation_id,
            }

    def refs(node):
        if not isinstance(node, dict) or node.get("status") not in ("observed", "inferred"):
            return []
        ids = node.get("evidence_ids", [])
        if not isinstance(ids, list):
            return []
        ids = [*ids, *([node["evidence_id"]] if node.get("evidence_id") else [])]
        if not ids or any(not isinstance(eid, str) or eid not in pinned for eid in ids):
            return []
        return [pinned[eid] for eid in dict.fromkeys(ids)]

    profile = Profile(taxonomy_version=taxonomy["version"]).model_dump()

    def put(field, value, grounds, status="inferred"):
        if not grounds or value is None:
            return
        if field == "core_loop" and isinstance(value, str):
            value = [v.strip() for v in re.split(r"→|->|;|\n", value) if v.strip()]
        candidate = {**profile, field: {"status": status, "value": value, "evidence": grounds}}
        try:
            validated = validate_profile(candidate, taxonomy)
        except ValueError:
            return
        profile[field] = validated[field]

    rules = mechanics.get("rules", [])
    rule_refs = {}
    if isinstance(rules, list):
        for rule in rules:
            if isinstance(rule, dict) and rule.get("status") == "observed" and rule.get("value") is not None:
                for ref in refs(rule):
                    rule_refs[ref["evidence_id"]] = ref
    for field in ("primary_mechanic", "core_loop"):
        node = mechanics.get(field)
        if isinstance(node, dict):
            put(field, node.get("value"), refs(node), "confirmed" if node.get("status") == "observed" else "inferred")
        else:
            value = result.get(field) if result.get(field) is not None else node
            if node is not None and node != value:
                continue  # конфликт summary/raw, не выбирать удобную версию
            linked = refs({"status": "inferred", "evidence_id": mechanics.get(f"{field}_evidence_id"),
                           "evidence_ids": mechanics.get(f"{field}_evidence_ids", [])})
            put(field, value, linked or list(rule_refs.values()))

    for target, source in (("controls", "controls"), ("progression", "visible_meta"), ("session_goal", "win_condition")):
        node = mechanics.get(source)
        if isinstance(node, dict):
            put(target, node.get("value"), refs(node), "confirmed" if node.get("status") == "observed" else "inferred")
    offline = raw.get("offline_playable")
    if isinstance(offline, dict):
        put("offline", offline.get("value"), refs(offline), "confirmed" if offline.get("status") == "observed" else "inferred")
    elif type(offline) is bool:
        put("offline", offline, refs({"status": "inferred", "evidence_id": raw.get("offline_evidence_id")}))
    if raw.get("is_multiplayer_observed") is True:
        put("multiplayer", True, refs({"status": "observed", "evidence_id": raw.get("multiplayer_evidence_id")}), "confirmed")
    return validate_profile(profile, taxonomy)

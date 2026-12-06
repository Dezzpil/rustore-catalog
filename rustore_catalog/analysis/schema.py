"""Контракт результата разбора.

Снисходительно к краям, строго к смыслу: лишние ключи не роняют разбор, а попадают
в `warnings`; неизвестный слаг механики — в `unmapped_tags`; но утверждение со
статусом `observed` без существующего кадра понижается до `unknown` до записи в БД.
«Не встретилось за сессию» не означает «этого нет в игре», поэтому отсутствие
данных — это `null` или `unknown`, а не `0` и не `false`.
"""

from __future__ import annotations

import copy
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Evidence = Literal["observed", "inferred", "unknown"]
MvpSize = Literal["xs", "s", "m", "l", "xl"]
AdFormat = Literal["banner", "interstitial", "rewarded", "native", "offerwall", "other"]

# Имена, которыми живые прогоны называли канонические поля. Семь разборов записали
# основную механику в `primary_tag`, а рекламные форматы — в `observed_formats`,
# `formats`, `observed` или отдельным блоком `ads.rewarded`, и колонки
# `primary_mechanic` и `ad_formats` остались пустыми. Поэтому имена читаются при
# выводе колонок, а не при валидации: `raw` и ссылки на кадры остаются как пришли.
MECHANIC_ALIASES = ("primary_tag", "primary_mechanic_tag", "main_mechanic")
TAG_KEYS = ("id", "slug", "tag", "proposed_tag", "name", "value")
UNKNOWN_WORDS = frozenset({"unknown", "неизвестно", "не определено", "none", "null", "n/a", "-"})
# Слаг идёт первым словом, дальше описание в скобках, через тире или двоеточие.
TAG_PREFIX_RE = re.compile(r"^([a-z0-9_]+)\s*(?:\(|—|–|:|$)")
AD_FORMAT_KEYS = ("format", "format_name", "ad_format", "type")
AD_LIST_ALIASES = ("observed_formats", "formats", "observed", "observed_format", "ad_formats")
AD_FORMAT_PATTERNS = (
    (r"баннер\w*", "banner"),
    (r"banner\w*", "banner"),
    (r"межстраничн\w*", "interstitial"),
    (r"interstitial\w*", "interstitial"),
    (r"вознаграждаем\w*", "rewarded"),
    (r"rewarded", "rewarded"),
    (r"видео с наградой", "rewarded"),
    (r"нативн\w*", "native"),
    (r"native", "native"),
    (r"offer\s*wall", "offerwall"),
    (r"офферволл\w*", "offerwall"),
)


class Claim(BaseModel):
    """Одно существенное утверждение с его доказательным статусом."""

    model_config = ConfigDict(extra="allow")

    status: Evidence = "unknown"
    value: Any = None
    evidence_id: str | None = None
    basis: str | None = None
    assumption: str | None = None
    todo: str | None = None

    @model_validator(mode="after")
    def _companion_field(self):
        if self.status == "observed" and not self.evidence_id:
            raise ValueError("observed требует evidence_id")
        if self.status == "inferred" and not self.basis:
            raise ValueError("inferred требует basis")
        return self


class ProposedTag(BaseModel):
    model_config = ConfigDict(extra="allow")

    slug: str
    name: str
    definition: str
    example: str | None = None


class RunBlock(BaseModel):
    model_config = ConfigDict(extra="allow")

    status: Literal["ok", "partial"]
    game_version: str | None = None
    ver_code: int | None = None
    locale: str | None = None
    network: Literal["wifi", "cellular", "offline", "unknown"] = "unknown"
    duration_sec: int | None = None
    actions_used: int | None = None
    blocked_reason: str | None = None


class CatalogRef(BaseModel):
    model_config = ConfigDict(extra="allow")

    package_name: str
    source_url: str | None = None
    snapshot_at: str | None = None


class MechanicsBlock(BaseModel):
    model_config = ConfigDict(extra="allow")

    core_loop: str = Field(min_length=1)
    primary_mechanic: str | None = None
    modifiers: list[str] = []
    tags: list[str] = []
    proposed_tags: list[ProposedTag] = []
    rules: list[Claim] = []
    controls: Claim = Claim()
    win_condition: Claim = Claim()
    lose_condition: Claim = Claim()
    session_structure: Claim = Claim()
    visible_meta: Claim = Claim()
    visual_presentation: Claim = Claim()
    ad_points: list[Claim] = []
    main_unknown: str | None = None


class LevelObservation(BaseModel):
    model_config = ConfigDict(extra="allow")

    label: str
    changes: list[str] = []
    claim: Claim = Claim()


class ProgressionBlock(BaseModel):
    model_config = ConfigDict(extra="allow")

    levels: list[LevelObservation] = []
    procedural: Claim = Claim()
    notes: str | None = None


class Resource(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str
    source: Claim = Claim()
    sink: Claim = Claim()
    effect: Claim = Claim()


class Upgrade(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str
    price: Claim = Claim()
    balance_before: Claim = Claim()
    balance_after: Claim = Claim()
    effect: Claim = Claim()
    cycles_to_afford: Claim = Claim()


class EconomyBlock(BaseModel):
    model_config = ConfigDict(extra="allow")

    resources: list[Resource] = []
    upgrades: list[Upgrade] = []
    achievements_meta: Claim = Claim()


class ScreenObservation(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str
    function: Claim = Claim()
    accent: Claim = Claim()
    feedback: Claim = Claim()


class VisualsBlock(BaseModel):
    model_config = ConfigDict(extra="allow")

    screens: list[ScreenObservation] = []
    transitions: list[str] = []
    expensive_elements: list[str] = []


class AdPlacement(BaseModel):
    model_config = ConfigDict(extra="allow")

    format: AdFormat
    trigger: Claim = Claim()
    first_seen: Claim = Claim()
    offer: Claim = Claim()
    skippable: Claim = Claim()
    shown: bool | None = None
    watch_button_seen: bool | None = None


class AdsBlock(BaseModel):
    model_config = ConfigDict(extra="allow")

    placements: list[AdPlacement] = []
    notes: str | None = None


class PortabilityBlock(BaseModel):
    model_config = ConfigDict(extra="allow")

    take_as_principle: list[str] = []
    implement_yourself: list[str] = []
    required: list[str] = []
    mvp_too_expensive: list[str] = []
    dependencies: list[str] = []
    risks: list[str] = []
    open_questions: list[str] = []
    mvp_size_class: MvpSize | None = None
    mvp_person_days: int | None = None
    mvp_confidence: Literal["low", "medium", "high"] | None = None


class CoverageBlock(BaseModel):
    model_config = ConfigDict(extra="allow")

    checked: list[str] = []
    not_checked: list[str] = []
    reasons: list[str] = []
    coverage_percent: int | None = Field(default=None, ge=0, le=100)


class EvidenceItem(BaseModel):
    model_config = ConfigDict(extra="allow")

    evidence_id: str
    kind: Literal["frame", "uiautomator", "transcript", "note"] = "frame"
    caption: str | None = None
    path: str | None = None


class ReferencePack(BaseModel):
    model_config = ConfigDict(extra="allow")

    rules: list[str] = []
    screen_transitions: list[str] = []
    progression_examples: list[str] = []
    economy: list[str] = []
    ad_points: list[str] = []
    mvp_boundaries: list[str] = []


class AnalysisPayload(BaseModel):
    """Дословный ответ агента, проверенный по схеме раннера."""

    model_config = ConfigDict(extra="allow")

    mode: Literal["scan", "deep_dive"]
    run: RunBlock
    catalog_ref: CatalogRef
    mechanics: MechanicsBlock
    progression: ProgressionBlock = ProgressionBlock()
    economy: EconomyBlock = EconomyBlock()
    visuals: VisualsBlock = VisualsBlock()
    ads: AdsBlock = AdsBlock()
    portability: PortabilityBlock = PortabilityBlock()
    coverage: CoverageBlock = CoverageBlock()
    evidence: list[EvidenceItem] = []
    reference_pack: ReferencePack | None = None
    monetization: Literal["ads", "iap", "ads_and_iap", "paid", "unknown"] | None = None
    offline_playable: bool | None = None
    is_multiplayer_observed: bool | None = None
    multiplayer_evidence_id: str | None = None

    @model_validator(mode="after")
    def _mode_rules(self):
        if self.mode == "deep_dive" and self.reference_pack is None:
            raise ValueError("deep_dive требует reference_pack")
        if self.mode == "scan" and self.reference_pack is not None:
            raise ValueError("scan не должен содержать reference_pack")
        if self.is_multiplayer_observed and not self.multiplayer_evidence_id:
            raise ValueError("наблюдение мультиплеера требует кадр")
        return self


def _walk_claims(node: Any):
    if isinstance(node, Claim):
        yield node
    elif isinstance(node, BaseModel):
        for value in node.__dict__.values():
            yield from _walk_claims(value)
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from _walk_claims(value)
    elif isinstance(node, dict):
        for value in node.values():
            yield from _walk_claims(value)


def _walk_claims_deep(node: Any):
    """Утверждения везде: `Claim`-объекты и сырые словари из extra-полей.

    Pydantic хранит extra в `__pydantic_extra__`, а не в `__dict__`, поэтому
    `_walk_claims` их не видит. Для разбора это не аргумент: модель пишет
    `ads.interstitial`, а не `ads.placements[1]`, и такое утверждение с
    `evidence_id` остаётся в `raw`. Если его не посчитать, кадр не попадает в
    `analysis_evidence`, а `prune_evidence` его удаляет — первый живой разбор
    потерял так интерстициал, его CTA и рекламный баннер.
    """
    if isinstance(node, Claim):
        yield node
    elif isinstance(node, BaseModel):
        for value in list(node.__dict__.values()) + list((node.model_extra or {}).values()):
            yield from _walk_claims_deep(value)
    elif isinstance(node, dict):
        if isinstance(node.get("status"), str) and "evidence_id" in node:
            yield node
        for value in node.values():
            yield from _walk_claims_deep(value)
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from _walk_claims_deep(value)


def _claim_ids(node: Any) -> list[str]:
    """Кадры, на которые ссылается утверждение: единственный и множественный варианты.

    Модель пишет `evidence_ids: ["F-002", "F-003"]`, когда утверждение опирается на
    серию кадров. Список живёт в extra, и если его не считать, второй и третий
    кадры останутся без ссылок — их удалит обрезка, а разбор потеряет доказательство.
    """
    if isinstance(node, Claim):
        if node.status != "observed":
            return []
        ids = [node.evidence_id] if node.evidence_id else []
        listed = (node.model_extra or {}).get("evidence_ids")
    elif isinstance(node, dict):
        if node.get("status") != "observed":
            return []
        evidence_id = node.get("evidence_id")
        ids = [evidence_id] if evidence_id else []
        listed = node.get("evidence_ids")
    else:
        return []
    if isinstance(listed, (list, tuple)):
        ids += [i for i in listed if isinstance(i, str) and i]
    return list(dict.fromkeys(ids))


def observed_evidence_ids(payload: AnalysisPayload) -> dict[str, int]:
    """Сколько раз какая улика называется подтверждением — по всем полям, включая extra."""
    counts: dict[str, int] = {}
    for node in _walk_claims_deep(payload):
        for eid in _claim_ids(node):
            counts[eid] = counts.get(eid, 0) + 1
    if payload.is_multiplayer_observed and payload.multiplayer_evidence_id:
        eid = payload.multiplayer_evidence_id
        counts[eid] = counts.get(eid, 0) + 1
    return counts


def declared_evidence_ids(payload: AnalysisPayload) -> list[str]:
    """Кадры, которые агент сам назвал уликами, даже без ссылки из утверждения.

    Частичный разбор с оборванным устройством честно помечает всё `unknown` — но
    перечисленные в `evidence[]` кадры и есть доказательство того, что игра
    запускалась. Ссылка утверждения ограничивает число хранимых кадров (их до
    250 на deep_dive), а не смысл списка улик.
    """
    return [item.evidence_id for item in payload.evidence if item.evidence_id]


def _normalize_claim_refs(node: Any) -> None:
    """Подставить первый кадр в `evidence_id` там, где модель написала только список.

    Делается до валидации: для объявленного `Claim` «observed» со списком, но без
    единичного поля означало бы отказ всего разбора из-за формы имени ключа.
    """
    if isinstance(node, dict):
        listed = node.get("evidence_ids")
        if "evidence_ids" in node and not node.get("evidence_id") and isinstance(listed, (list, tuple)):
            first = next((i for i in listed if isinstance(i, str) and i), None)
            if first:
                node["evidence_id"] = first
        for value in node.values():
            _normalize_claim_refs(value)
    elif isinstance(node, (list, tuple)):
        for value in node:
            _normalize_claim_refs(value)


def check_evidence(payload: AnalysisPayload, known_evidence_ids: set[str]) -> list[str]:
    """Понизить каждое observed-утверждение без существующего кадра до unknown.

    Возвращает предупреждения. Мутирует payload: база не должна хранить
    утверждения, которые нечем подтвердить. Понижается и то, что пришло в
    extra-полях: `raw` читает человек, и неподтверждённое «observed» в нём
    выглядит находкой.
    """
    warnings: list[str] = []
    for claim in _walk_claims(payload):
        if claim.status != "observed":
            continue
        if claim.evidence_id in known_evidence_ids:
            continue
        missing = claim.evidence_id
        claim.status = "unknown"
        claim.evidence_id = None
        claim.todo = f"нужен кадр: {missing}" if missing else "нужен кадр"
        warnings.append(f"observed без кадра {missing!r} понижен до unknown")
    for node in _walk_dict_claims(payload):
        evidence_id = node.get("evidence_id")
        if evidence_id in known_evidence_ids:
            continue
        node["status"] = "unknown"
        node["evidence_id"] = None
        node["todo"] = f"нужен кадр: {evidence_id}" if evidence_id else "нужен кадр"
        warnings.append(f"observed без кадра {evidence_id!r} понижен до unknown (extra-поле)")
    if payload.is_multiplayer_observed and payload.multiplayer_evidence_id not in known_evidence_ids:
        missing = payload.multiplayer_evidence_id
        payload.is_multiplayer_observed = None
        payload.multiplayer_evidence_id = None
        warnings.append(f"наблюдение мультиплеера без кадра {missing!r} отброшено")
    return warnings


def _walk_dict_claims(node: Any):
    """Только словарные утверждения с `observed`: мишени для понижения в extra-полях.

    Условие шире, чем у `Claim`: валидатор схемы не видит extra, поэтому здесь
    встречается и «observed» вовсе без ссылки на кадр.
    """
    if isinstance(node, BaseModel):
        for value in list(node.__dict__.values()) + list((node.model_extra or {}).values()):
            yield from _walk_dict_claims(value)
    elif isinstance(node, dict):
        if node.get("status") == "observed":
            yield node
        for value in node.values():
            yield from _walk_dict_claims(value)
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from _walk_dict_claims(value)


def collect_warnings(payload: AnalysisPayload) -> list[str]:
    """Лишние ключи не роняют разбор, но обязаны быть видны."""
    warnings: list[str] = []

    def visit(node: Any, path: str):
        extra = getattr(node, "model_extra", None)
        if extra:
            warnings.append(f"{path}: неизвестные ключи {sorted(extra)}")
        if isinstance(node, BaseModel):
            for name, value in node.__dict__.items():
                visit(value, f"{path}.{name}" if path else name)
        elif isinstance(node, (list, tuple)):
            for i, value in enumerate(node):
                visit(value, f"{path}[{i}]")

    visit(payload, "")
    return warnings


def tag_slug(value: Any) -> str | None:
    """Имя тега из строки или объекта, которым агент его записал.

    Агент пишет `primary_tag` строкой, объектом с `id`, утверждением с `value` или
    слагом с описанием в скобках. «unknown» и пустые значения тегом не считаются.
    """
    if isinstance(value, dict):
        if str(value.get("status") or "").strip().lower() == "unknown":
            return None
        for key in TAG_KEYS:
            slug = tag_slug(value.get(key))
            if slug:
                return slug
        return None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or text.lower() in UNKNOWN_WORDS:
        return None
    match = TAG_PREFIX_RE.match(text)
    slug = match.group(1) if match else text
    return None if slug.lower() in UNKNOWN_WORDS else slug


def primary_mechanic(payload: AnalysisPayload) -> str | None:
    """Основная механика: каноническое поле или имя, которым агент его назвал."""
    candidates = [payload.mechanics.primary_mechanic]
    extra = payload.mechanics.model_extra or {}
    candidates += [extra.get(alias) for alias in MECHANIC_ALIASES]
    for candidate in candidates:
        slug = tag_slug(candidate)
        if slug:
            return slug
    return None


def _claim_status(value: Any) -> str:
    if isinstance(value, dict):
        return str(value.get("status") or "").strip().lower()
    return ""


def _format_words(text: Any) -> list[str]:
    if not isinstance(text, str) or not text.strip():
        return []
    return [canonical for pattern, canonical in AD_FORMAT_PATTERNS if re.search(pattern, text, re.IGNORECASE)]


def observed_ad_formats(payload: AnalysisPayload) -> list[str]:
    """Форматы рекламы, записанные под любым из имён, которыми пользуются агенты.

    Учитывается только подтверждённое: утверждение со статусом `unknown` или
    `inferred` формат не добавляет — «не встретилось за сессию» не значит «есть в
    игре», а вывод агента не равен наблюдению. Свободный текст вне списка форматов
    не читается: в `ads.note` агент пишет «ни interstitial, ни rewarded не
    встретились», и такой текст форматом не считается.
    """
    found: set[str] = {placement.format for placement in payload.ads.placements}
    for key, value in (payload.ads.model_extra or {}).items():
        if key in AD_LIST_ALIASES:
            items = value if isinstance(value, (list, tuple)) else [value]
            for item in items:
                if _claim_status(item) not in ("", "observed"):
                    continue
                found.update(_formats_of(item))
            continue
        if _claim_status(value) != "observed":
            continue
        found.update(_formats_of(value))
        found.update(_format_words(key))
    return sorted(found)


def _formats_of(item: Any) -> list[str]:
    """Форматы одной записи: явное поле `format` или подтверждённый текст утверждения."""
    if not isinstance(item, dict):
        return _format_words(item)
    explicit = next((item.get(name) for name in AD_FORMAT_KEYS if item.get(name)), None)
    if isinstance(explicit, str) and explicit.strip():
        return _format_words(explicit) or ["other"]
    return _format_words(item.get("value"))


def split_tags(payload: AnalysisPayload, approved_slugs: set[str]) -> tuple[list[str], list[str]]:
    """Разложить теги на известные таксономии и требующие ревью."""
    chosen = [primary_mechanic(payload)]
    chosen += [tag_slug(value) for value in (*payload.mechanics.modifiers, *payload.mechanics.tags)]
    known, unmapped = [], []
    for slug in dict.fromkeys(s for s in chosen if s):
        (known if slug in approved_slugs else unmapped).append(slug)
    return known, unmapped


def summary_fields(payload: AnalysisPayload) -> dict[str, Any]:
    """Колонки `analysis_results`, выведенные из ответа агента.

    Единственное место сопоставления: писатель не придумывает, из какого поля
    берётся число. Отсутствие данных остаётся `None`, а не нулём.
    """
    return {
        "status": payload.run.status,
        "core_loop": payload.mechanics.core_loop,
        "primary_mechanic": primary_mechanic(payload),
        "ad_formats": observed_ad_formats(payload),
        "monetization": payload.monetization,
        "offline_playable": payload.offline_playable,
        "is_multiplayer_observed": payload.is_multiplayer_observed,
        "mvp_size_class": payload.portability.mvp_size_class,
        "mvp_person_days": payload.portability.mvp_person_days,
        "mvp_confidence": payload.portability.mvp_confidence,
        "coverage_percent": payload.coverage.coverage_percent,
        "duration_sec": payload.run.duration_sec,
        "actions_used": payload.run.actions_used,
        "app_version_name": payload.run.game_version,
        "app_ver_code": payload.run.ver_code,
    }


def parse_payload(raw: Any, mode: str) -> tuple[AnalysisPayload, list[str]]:
    """Принять ответ агента. Возвращает payload и предупреждения о краях."""
    if not isinstance(raw, dict):
        raise ValueError("ответ агента не является JSON-объектом")
    raw = copy.deepcopy(raw)  # нормализация и понижение правят копию: ответ агента остаётся как пришёл
    _normalize_claim_refs(raw)
    raw.setdefault("mode", mode)
    payload = AnalysisPayload.model_validate(raw)
    return payload, collect_warnings(payload)

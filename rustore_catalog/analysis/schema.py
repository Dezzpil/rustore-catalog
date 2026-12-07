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
# «Формата не видели» в разных написаниях: ключ названием формата не должен засчитывать
# и такой ответ.
AD_ABSENT_STATUSES = frozenset({"absent", "missing", "not_observed", "none", "refused"})
AD_ABSENT_WORDS = frozenset({"нет", "не было", "отсутствует", "не встретилось", "none", "no"})
AD_FLAG_AFFIRMED = frozenset({"observed", "seen", "shown", "yes", "true", "да", "есть", "встречалась"})
AD_ABSENT_RE = re.compile(r"^(нет|не\b|не\s|небыло|не было|не встрет|отсутств|absent|missing|no\b)", re.IGNORECASE)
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

# Так же читаются и остальные колонки: живые прогоны приносили число жестов в
# `run.actions_count`, `run.actions_executed`, а версию — в `run.version_name_catalog`
# или во вложенном `catalog_ref.ver_code`. Из-за типа `int | None` кривое значение
# («~612», «40 мин») роняло весь блок `run` в `None`, поэтому поля принимаю любой
# скаляр, а число вычитывается при выводе колонок.
DURATION_ALIASES = ("duration_sec_approx", "session_sec", "elapsed_sec", "duration", "elapsed")
ACTIONS_ALIASES = ("actions_count", "actions_executed", "actions_total", "gestures", "taps", "inputs")
VERSION_NAME_ALIASES = (
    "version", "app_version", "version_name", "version_name_catalog", "catalog_version_name", "app_version_name",
)
VER_CODE_ALIASES = ("version_code", "ver_code_catalog", "app_ver_code", "vercode", "version_number")
PERSON_DAYS_ALIASES = ("mvp_effort", "mvp_days", "person_days", "effort_days")
SIZE_CLASS_ALIASES = ("size_class", "mvp_size", "size")
CONFIDENCE_ALIASES = ("confidence", "mvp_confidence_level", "estimate_confidence")
COVERAGE_ALIASES = ("percent", "coverage", "filled_percent")
MULTIPLAYER_ALIASES = ("multiplayer", "multiplayer_observed", "is_multiplayer")
OFFLINE_ALIASES = ("offline", "works_offline", "needs_connection")
# Карточный снимок RuStore агент приносит вложенным словарём; версия игры есть и там.
SNAPSHOT_KEYS = ("snapshot_fields", "card_fields", "catalog_fields")
# Журнал замера связи пишет `playctl net`, не агент: на One UI `svc data disable`
# отдаёт 0 и не трогает `mobile_data`, поэтому «офлайн» без замера — вера, а не факт.
NETWORK_CHECK_KEYS = ("network_check", "network_journal")
# Журнал сеанса пишет `playctl done` из бюджетного счётчика задачи, не агент:
# пять глубоких разборов из девяти назвали действия сами (один — 62 при бюджете 60),
# а у сканов колонка и вовсе пустая, хотя счётчик в задаче заполнен.
RUN_JOURNAL_KEYS = ("run_journal",)
# Пути, из которых растут колонки `analysis_results`: потерю ключа здесь видно по
# пустой колонке. У остальных блоков значение остаётся в `raw` и не теряется.
_COLUMN_PATHS = frozenset({"", "run", "catalog_ref", "portability", "coverage", "ads", "mechanics"})
# `RuStore 2.5.9 (174)` — так карточка отдаёт версию одним полем.
VERSION_WITH_CODE_RE = re.compile(r"([0-9][0-9.]*)\s*\((\d+)\)")
VERSION_NUMBER_RE = re.compile(r"(?<![\d.])(\d+\.\d+(?:\.\d+)?)(?![\d.])")
VER_CODE_WORD_RE = re.compile(r"\b(?:ver[\s_-]*code|ver|build|код\s+версии)\s*[:=]?\s*(\d+)", re.IGNORECASE)
# Ключи, которые колоночный вывод действительно прочитал: называть их «неизвестными»
# в `warnings` значит врать — данные в колонку дошли.
CONSUMED_ALIASES: dict[str, tuple[str, ...]] = {
    "": NETWORK_CHECK_KEYS + RUN_JOURNAL_KEYS,
    "run": DURATION_ALIASES + ACTIONS_ALIASES + VERSION_NAME_ALIASES + VER_CODE_ALIASES
    + MULTIPLAYER_ALIASES + OFFLINE_ALIASES + SNAPSHOT_KEYS,
    "catalog_ref": VER_CODE_ALIASES + VERSION_NAME_ALIASES + SNAPSHOT_KEYS,
    "portability": PERSON_DAYS_ALIASES + SIZE_CLASS_ALIASES + CONFIDENCE_ALIASES,
    "coverage": COVERAGE_ALIASES,
    "ads": AD_LIST_ALIASES,
    "mechanics": MECHANIC_ALIASES,
}


class Claim(BaseModel):
    """Одно существенное утверждение с его доказательным статусом."""

    model_config = ConfigDict(extra="allow")

    status: Evidence = "unknown"
    value: Any = None
    evidence_id: str | None = None
    basis: str | None = None
    assumption: str | None = None
    todo: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _accept_plain_text(cls, value):
        """Строка вместо утверждения — описание без ссылки на кадр.

        Агент пишет `mechanics.controls` строкой, когда забыл про формат:
        терять такой ответ целиком нельзя, поэтому строка становится
        утверждением со статусом `inferred` и основанием вместо кадра.
        """
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return {}
            return {
                "status": "inferred",
                "value": text,
                "basis": "агент описал поле строкой, без ссылки на кадр",
            }
        return value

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
    # Скаляры принимаем любые: «2.5.9 (174)» и «~612» в строгом типе роняли весь блок,
    # а с ним и статус протокола. В колонки значения уходят после `to_int` / `to_text`.
    game_version: Any = None
    ver_code: Any = None
    locale: str | None = None
    network: Literal["wifi", "cellular", "offline", "unknown"] = "unknown"
    duration_sec: Any = None
    actions_used: Any = None
    blocked_reason: str | None = None


class CatalogRef(BaseModel):
    model_config = ConfigDict(extra="allow")

    package_name: str
    source_url: str | None = None
    snapshot_at: str | None = None
    # Карточный снимок RuStore агент приносит вложенно, а версия игры есть и там.
    snapshot_fields: Any = None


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

    @model_validator(mode="before")
    @classmethod
    def _accept_plain_text(cls, value):
        if isinstance(value, str):
            return {"label": value}
        if isinstance(value, dict) and "label" not in value:
            for alias in ("name", "title", "level", "stage"):
                if isinstance(value.get(alias), str):
                    return {**value, "label": value[alias]}
        return value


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

    @model_validator(mode="before")
    @classmethod
    def _accept_plain_text(cls, value):
        if isinstance(value, str):
            return {"name": value}
        if isinstance(value, dict) and "name" not in value:
            for alias in ("title", "screen", "label", "id"):
                if isinstance(value.get(alias), str):
                    return {**value, "name": value[alias]}
        return value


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
    mvp_size_class: Any = None
    mvp_person_days: Any = None
    mvp_confidence: Any = None


class CoverageBlock(BaseModel):
    model_config = ConfigDict(extra="allow")

    checked: list[str] = []
    not_checked: list[str] = []
    reasons: list[str] = []
    coverage_percent: Any = None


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


def _journal_number(journal: dict, key: str, caster, fallback: Any) -> Any:
    """Число журнала сеанса бьёт слово агента, даже когда оно нулевое.

    `journal.get(key) or fallback` обнулил бы пятисекундный скан в «нет данных» и
    отдал бы колонку выдуманному числу агента.
    """
    value = caster(journal.get(key))
    return fallback if value is None else value


def run_journal(payload: AnalysisPayload) -> dict[str, Any]:
    """Замеренные каналом числа сеанса: действия бюджета и его длительность.

    Пишет `playctl done` в `raw`, поэтому пересчёт `analysis/recompute.py` воспроизводит
    те же колонки из той же записи. `None` — журнала нет (старые прогоны, прямой вызов
    `save_result`), и тогда остаётся слово агента.
    """
    extra = payload.model_extra or {}
    for key in RUN_JOURNAL_KEYS:
        journal = extra.get(key)
        if isinstance(journal, dict):
            return journal
    return {}


def offline_measured(payload: AnalysisPayload) -> bool | None:
    """Подтверждён ли офлайн замером связи: `None` — замера в записи нет вовсе.

    Источник — журнал `playctl net off`, а не ответ агента: переключатель на
    Samsung дёргается, маршрут остаётся живым, и игра в этом сеансе играет с LTE.
    """
    extra = payload.model_extra or {}
    for key in NETWORK_CHECK_KEYS:
        journal = extra.get(key)
        if not isinstance(journal, dict):
            continue
        checks = [c for c in (journal.get("checks") or []) if isinstance(c, dict) and c.get("off")]
        if checks:
            return any(bool(check.get("effective")) for check in checks)
    return None


def collect_warnings(payload: AnalysisPayload) -> list[str]:
    """Лишние ключи не роняют разбор, но обязаны быть видны там, где есть колонка.

    Имя, из которого колоночный вывод прочитал значение, «неизвестным» не называется:
    иначе в предупреждениях живут данные, которые дошли до колонок. Ключ с пустым или
    нечитаемым значением остаётся в списке — его действительно потеряли.

    Поля без колонок (`visuals`, `economy`, `progression`) и элементы списков не
    перечисляются вовсе: ответ агента целиком лежит в `raw`, терять там нечего, а
    на живой выборке такие строки давали 155 из 406 предупреждений — под ними
    переставало быть видно настоящую потерю.
    """
    warnings: list[str] = []

    def visit(node: Any, path: str):
        extra = getattr(node, "model_extra", None)
        if extra and path in _COLUMN_PATHS:
            unknown = sorted(k for k in extra if not _key_consumed(path, k, extra[k]))
            if unknown:
                shown = ", ".join(unknown[:6]) + (f" и ещё {len(unknown) - 6}" if len(unknown) > 6 else "")
                warnings.append(f"{path or 'ответ'}: неизвестные ключи [{shown}]")
        if isinstance(node, BaseModel):
            for name, value in node.__dict__.items():
                visit(value, f"{path}.{name}" if path else name)
        elif isinstance(node, (list, tuple)):
            for i, value in enumerate(node):
                visit(value, f"{path}[{i}]")

    visit(payload, "")
    journal = run_journal(payload)
    claimed_actions = _pick(to_int, (_flat(payload.run), ("actions_used",) + ACTIONS_ALIASES))
    measured_actions = to_int(journal.get("actions_used"))
    if claimed_actions is not None and measured_actions is not None and claimed_actions != measured_actions:
        warnings.append(
            f"агент назвал {claimed_actions} действий, бюджетный счётчик — {measured_actions}: "
            "в колонку пошло число счётчика"
        )
    claim = bool(payload.offline_playable) or str(getattr(payload.run, "network", "") or "").lower() == "offline"
    if claim:
        measured = offline_measured(payload)
        if measured is None:
            if payload.mode == "deep_dive":
                warnings.append(
                    "офлайн заявлен без замера связи: `playctl net off` за сеанс не вызывался, "
                    "в колонку утверждение не пошло"
                )
            else:
                warnings.append("офлайн заявлен без замера связи: `playctl net off` за сеанс не вызывался")
        elif measured is False:
            warnings.append("офлайн заявлен, замер связи показал активную сеть: в колонку утверждение не пошло")
    return warnings


def _captured(value: Any) -> bool:
    """Под именем-синонимом лежит значение, из которого что-то получается."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return False
    if isinstance(value, (dict, list, tuple, bool, int, float)):
        return True
    return to_int(value) is not None or to_bool(value) is not None or to_text(value) is not None


def _key_consumed(path: str, key: str, value: Any) -> bool:
    """Прочитал ли колоночный вывод это ключевое имя.

    Отдельный случай — `ads.<формат>`: там ключем выступает само название формата, и
    оно считается прочитанным, если значение не говорит «не было».
    """
    if path == "ads" and key not in AD_LIST_ALIASES and _format_words(key) and not _negated(value):
        return True
    if key not in CONSUMED_ALIASES.get(path, ()):
        return False
    return _captured(value)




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
                if _claim_status(item) not in ("", "observed") or _negated(item):
                    continue
                found.update(_formats_of(item))
            continue
        if isinstance(value, dict):
            if _claim_status(value) != "observed" or _negated(value):
                continue
            found.update(_formats_of(value))
            found.update(_format_words(key))
            continue
        # Плоское значение — это флаг («ads.rewarded: observed», «ads.banner: true»),
        # а не описание: свободный текст читается только внутри списка форматов.
        if _flag_affirmed(value):
            found.update(_format_words(key))
    return sorted(found)


def _flag_affirmed(value: Any) -> bool:
    """Флаг формата подтверждён: `true`, «observed», «есть» — но не `false` и не «нет»."""
    if isinstance(value, (bool, int, float)):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        return lowered in AD_FLAG_AFFIRMED or to_bool(value) is True
    return value is not None


def _negated(value: Any) -> bool:
    """Запись говорит «этого не было»: `false`, «не встретилось», статус `absent`.

    Без этого ключ названием формата засчитывается и при `ads.banner: false` — а такой
    ответ в прогонах встречался.
    """
    if to_bool(value) is False:
        return True
    if isinstance(value, dict) and str(value.get("status") or "").strip().lower() in AD_ABSENT_STATUSES:
        return True
    text = to_text(value)
    if not text:
        return False
    lowered = text.strip().lower()
    if lowered in AD_ABSENT_WORDS:
        return True
    return bool(AD_ABSENT_RE.match(lowered))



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


def _flat(node: Any) -> dict:
    """Объявленные поля модели и её extra одним словарём.

    Имена-синонимы лежат в `model_extra`, канонические — в полях; колонке всё равно,
    где её написали, поэтому ищем в одном месте. `None` не участвует: пустое
    каноническое поле не должно перекрывать заполненный синоним.
    """
    if isinstance(node, BaseModel):
        out = {name: value for name, value in node.__dict__.items() if value is not None}
        out.update(node.model_extra or {})
        return out
    return {k: v for k, v in node.items() if v is not None} if isinstance(node, dict) else {}


def _nested(node: Any, key: str) -> dict:
    """Вложенный словарный блок ответа агента: `run.snapshot_fields` и т. похожее."""
    value = _flat(node).get(key)
    if isinstance(value, BaseModel):
        return _flat(value)
    return dict(value) if isinstance(value, dict) else {}


def _pick(caster, *sources: tuple[dict, tuple[str, ...]]) -> Any:
    """Первое значение под одним из имён, приведённое к типу колонки.

    Порядок источников важен: сначала каноническое поле, потом то, чем его называли.
    """
    for mapping, keys in sources:
        for key in keys:
            value = caster(mapping.get(key))
            if value is not None:
                return value
    return None


def to_bool(value: Any) -> bool | None:
    """Значение в три состояния: да, нет, неизвестно.

    Агент пишет то `false`, то `{"status": "unknown"}`, то `null`, а `null` в колонке
    обязан означать «не проверяли», а не «не было».
    """
    if isinstance(value, dict):
        status = str(value.get("status") or "").strip().lower()
        if status in ("observed", "inferred"):
            return to_bool(value.get("value"))
        if status and status != "unknown":
            return to_bool(status)
        return None
    if isinstance(value, str):
        text = value.strip().lower()
        if text in UNKNOWN_WORDS:
            return None
        if text in ("true", "yes", "да", "on", "offline", "без интернета"):
            return True
        if text in ("false", "no", "нет", "off", "online"):
            return False
        return None
    return None if value is None else bool(value)


def to_int(value: Any) -> int | None:
    """Целое из «~612», «40 мин», 12.5 или `{"value": 3}`.

    Строка без цифр — оценка словами, а не число: колонка остаётся `null`.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, dict):
        return to_int(value.get("value"))
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        match = re.search(r"\d+", value)
        return int(match.group()) if match else None
    return None


def plain_int(value: Any) -> int | None:
    """Только явное число: 12, «12», «12.5». Диапазон и текст с единицами — это `null`.

    «3–4 недели» в колонке человеко-дней стало бы «3» без основания, а «12 часов» —
    «12 днями». Такое значение честнее оставить непройденным.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, dict):
        return plain_int(value.get("value"))
    if isinstance(value, str):
        match = re.fullmatch(r"\s*[~≈]?\s*(\d+(?:[.,]\d+)?)\s*", value)
        if match:
            return int(float(match.group(1).replace(",", ".")))
    return None


def to_seconds(value: Any) -> int | None:
    """Секунды из числа, «612» или «~10 мин».

    Единицу учитывать обязательно: `duration_sec_approx: "~10 мин"` в живом прогоне
    иначе легло бы в колонку как 10 секунд.
    """
    if isinstance(value, dict):
        return to_seconds(value.get("value"))
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    if not isinstance(value, str):
        return None
    text = value.strip().lower().replace(",", ".")
    match = re.search(r"(\d+(?:\.\d+)?)", text)
    if not match:
        return None
    amount = float(match.group(1))
    for units, multiplier in (("час", 3600), ("hour", 3600), ("мин", 60), ("min", 60)):
        if units in text:
            return int(amount * multiplier)
    return int(amount)



def to_text(value: Any) -> str | None:
    """Текст колонки из скаляра или утверждения-словаря; пустое — это `null`."""
    if isinstance(value, dict):
        return to_text(value.get("value"))
    if value is None or isinstance(value, (list, tuple, bool)):
        return None
    text = str(value).strip()
    if not text or text.lower() in UNKNOWN_WORDS:
        return None
    return text


def _percent(value: Any) -> int | None:
    """Покрытие проверки в 0…100: «75%», 75, но не «высокое» и не 120.

    Верхняя граница была в типе поля; тип пришлось ослабить, чтобы кривое значение
    не роняло весь блок `coverage`, — значит границу держит вывод колонки.
    """
    number = plain_int(value)
    if number is None:
        match = re.search(r"(\d+(?:[.,]\d+)?)\s*%", str(value)) if isinstance(value, str) else None
        number = int(float(match.group(1).replace(",", "."))) if match else None
    if number is None:
        return None
    return max(0, min(100, number))


def _split_version(value: Any) -> tuple[str | None, int | None]:
    """`RuStore 2.5.9 (174)` → («2.5.9», 174), «2.5.9 ver_code 174 по карточке» → («2.5.9», 174).

    Колонка держит версию, а не рассказ о ней: агент охотно дописывает, где он её
    нашёл. Цифры вида `x.y[.z]` выделяются и из прозы; если их нет — значения нет.
    """
    text = to_text(value)
    if not text:
        return None, None
    code = None
    match = VERSION_WITH_CODE_RE.search(text)
    if match:
        code = to_int(match.group(2))
    else:
        plain = VER_CODE_WORD_RE.search(text)
        code = to_int(plain.group(1)) if plain else None
    named = VERSION_NUMBER_RE.search(text)
    name = named.group(1) if named else (text if re.fullmatch(r"[0-9][0-9a-zA-Z.+-]*", text) else None)
    return name, code



def _size_class(value: Any) -> str | None:
    """Класс размера MVP из любого написания: «M», «medium», «средний»."""
    text = to_text(value)
    if not text:
        return None
    lowered = text.strip().lower()
    if lowered in MvpSize.__args__:
        return lowered
    words = {"extra small": "xs", "very small": "xs", "small": "s", "medium": "m",
             "large": "l", "extra large": "xl", "крошечный": "xs", "маленький": "s",
             "средний": "m", "большой": "l", "огромный": "xl"}
    return words.get(lowered)


def _confidence(value: Any) -> str | None:
    text = to_text(value)
    if not text:
        return None
    lowered = text.strip().lower()
    if lowered in ("low", "medium", "high"):
        return lowered
    return {"низкая": "low", "средняя": "medium", "высокая": "high"}.get(lowered)


def summary_fields(payload: AnalysisPayload) -> dict[str, Any]:
    """Колонки `analysis_results`, выведенные из ответа агента.

    Единственное место сопоставления: писатель не придумывает, из какого поля
    берётся число. Отсутствие данных остаётся `None`, а не нулём. Имена-синонимы
    читаются здесь же: четыре глубоких разбора принесли жесты в `run.actions_count`,
    а версию — в `run.version_name_catalog` и `catalog_ref`, отчего колонки пустели
    при полных данных в `raw`.
    """
    run = _flat(payload.run)
    journal = run_journal(payload)
    catalog = _flat(payload.catalog_ref)
    catalog.update(_nested(payload.catalog_ref, "snapshot_fields"))
    catalog.update(_nested(payload, "catalog_ref"))
    run.update(_nested(payload.run, "snapshot_fields"))
    portability = _flat(payload.portability)
    coverage = _flat(payload.coverage)
    version_text = _pick(to_text, (run, ("game_version",) + VERSION_NAME_ALIASES),
                         (catalog, VERSION_NAME_ALIASES + ("app_version", "catalog_version")))
    version_name, version_code = _split_version(version_text)
    offline = _pick(to_bool, ({"offline_playable": payload.offline_playable}, ("offline_playable",)),
                   (run, OFFLINE_ALIASES))
    if offline is None and str(run.get("network") or "").lower() == "offline":
        offline = True  # офлайн-прогон игры — это и есть подтверждённая игра без сети
    # Замер связи старше утверждения агента: активный маршрут превращает «офлайн»
    # в наблюдение о том, как игра ведёт себя онлайн.
    measured = offline_measured(payload)
    if offline and measured is False:
        offline = None
    # Глубокий разбор живёт на телефоне: без замера там нечего ставить в колонку,
    # иначе на поток уходит вера агента, а не наблюдение. Карточка скана
    # («Mahjong: без интернета») остаётся утверждением из каталога — там играть не начинают.
    if offline and measured is None and payload.mode == "deep_dive":
        offline = None
    return {
        "status": payload.run.status,
        "core_loop": payload.mechanics.core_loop,
        "primary_mechanic": primary_mechanic(payload),
        "ad_formats": observed_ad_formats(payload),
        "monetization": payload.monetization,
        "offline_playable": offline,
        "is_multiplayer_observed": _pick(
            to_bool,
            ({"is_multiplayer_observed": payload.is_multiplayer_observed}, ("is_multiplayer_observed",)),
            (run, MULTIPLAYER_ALIASES),
            (portability, MULTIPLAYER_ALIASES),
        ),
        "mvp_size_class": _pick(_size_class, (portability, ("mvp_size_class",) + SIZE_CLASS_ALIASES)),
        "mvp_person_days": _pick(plain_int, (portability, ("mvp_person_days",) + PERSON_DAYS_ALIASES)),
        "mvp_confidence": _pick(_confidence, (portability, ("mvp_confidence",) + CONFIDENCE_ALIASES)),
        "coverage_percent": _pick(_percent, (coverage, ("coverage_percent",) + COVERAGE_ALIASES)),
        "duration_sec": _journal_number(journal, "duration_sec", to_seconds,
                                       _pick(to_seconds, (run, ("duration_sec",) + DURATION_ALIASES))),
        "actions_used": _journal_number(journal, "actions_used", to_int,
                                        _pick(to_int, (run, ("actions_used",) + ACTIONS_ALIASES))),
        "app_version_name": version_name or _pick(to_text, (catalog, VERSION_NAME_ALIASES)),
        "app_ver_code": _pick(to_int, (run, ("ver_code",) + VER_CODE_ALIASES),
                              (catalog, VER_CODE_ALIASES + ("ver_code",)),
                              ({"code": version_code}, ("code",))),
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

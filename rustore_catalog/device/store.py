"""Установка игры через клиент RuStore: шаги 1–9 плана разбора.

Шаги 1–8 выполняет `install()`, шаг 9 (удаление игры после разбора) — `cleanup()`:
удалять пакет прямо в `install()` нельзя, иначе игру нечем будет проходить.

Единственное место, где код тапает сам, — шаг 6: согласительные диалоги
снимаются только по точному allowlist кнопок и только на узле пакета стора.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from ..analysis.paths import network_intent_path
from ..config import settings
from . import ui
from .base import DeviceDriver, DeviceState, Node, PackageNotAllowed, Screen

log = logging.getLogger(__name__)

# Кнопка установки на странице игры. «Открыть» означает, что игра уже стоит.
INSTALL_BUTTONS = ("Скачать", "Установить", "Обновить", "Открыть")
ALREADY_INSTALLED_LABEL = "Открыть"

# Согласительные диалоги: точный allowlist, никаких «Да» и «Понятно».
CONSENT_BUTTONS = ("Принять", "Продолжить", "Разрешить", "ОК")

# Тексты отказа. СИНТЕТИЧЕСКИЕ: подобраны по смыслу, не сняты с устройства.
# Владелец сверяет их с живым клиентом RuStore и правит здесь.
REFUSALS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "region_locked",
        ("недоступно в вашем регионе", "недоступен в вашем регионе", "недоступно в вашей стране"),
    ),
    (
        "device_incompatible",
        ("несовместимо с вашим устройством", "устройство не поддерживается", "не поддерживается на вашем устройстве"),
    ),
    ("forced_login", ("войдите в аккаунт", "требуется авторизация", "необходима авторизация")),
    ("not_enough_storage", ("недостаточно свободного места", "недостаточно места")),
    ("install_interrupted", ("установка прервана", "ошибка установки", "не удалось установить")),
)

SIZE_HEADROOM = 1.15
PAGE_SETTLE_SEC = 3.0
BUTTON_LOOKUP_TRIES = 3
POLL_SEC = 5.0
LAUNCH_SETTLE_SEC = 3.0


@dataclass(frozen=True)
class InstallOutcome:
    """Итог установки: `installed`, `already_installed` или `blocked`.

    При `no_install_button` уликой идёт `text_inventory` — список текстов дампа,
    а не скриншот: кадр чужой страницы ничего не доказывает.
    """

    status: str
    blocked_reason: str | None = None
    ver_code: int | None = None
    evidence: str | None = None
    texts: tuple[str, ...] = ()
    detail: str = ""


def _blocked(reason: str | None, detail: str = "", texts: tuple[str, ...] = ()) -> InstallOutcome:
    log.info("установка заблокирована: %s (%s)", reason or "без машинной причины", detail)
    return InstallOutcome(status="blocked", blocked_reason=reason, texts=texts, detail=detail)


def _normalize(value: str) -> str:
    return " ".join(value.lower().split())


def _refusal(screen: Screen) -> str | None:
    for value in screen.texts:
        normalized = _normalize(value)
        for reason, phrases in REFUSALS:
            if any(phrase in normalized for phrase in phrases):
                return reason
    return None


def _install_button(screen: Screen, store_package: str, app_name: str | None = None) -> Node | None:
    """Кнопка установки самой игры.

    Прежний поиск брал первую кнопку «Скачать»/«Открыть» на странице, а блок
    «Специально для вас» содержит такие же кнопки чужих приложений — тап по ним
    ставил на телефон владельца то, что он не просил (`com.vg.rs.iloveftd`,
    2026-12-07; `ru.vilkataxi.app`, 2026-12-06). Отсутствующий результат — это
    блокировка, а не тап «по похожей кнопке в другом окне».
    """
    return ui.find_install_button(screen, INSTALL_BUTTONS, store_package, app_name)


def _verb_of(node: Node) -> str:
    """Подпись кнопки одним словом: «Открыть» приходит и в `text`, и в `content-desc`."""
    value = _normalize(node.text.strip() or node.desc.strip())
    for verb in INSTALL_BUTTONS:
        if value == _normalize(verb) or value.startswith(_normalize(verb) + " "):
            return verb
    return value


def _tap_node(driver: DeviceDriver, node: Node) -> None:
    left, top, right, bottom = node.bounds
    driver.tap((left + right) // 2, (top + bottom) // 2)


def _launch_with_priming(driver: DeviceDriver, package: str, state: DeviceState) -> None:
    """Шаг 8: запуск и один priming-тап.

    Первый тап после запуска съедает системный диалог immersive-режима
    (`mob-game-circulation/STATUS.md:159`), поэтому его делает код, а не агент.
    """
    driver.launch(package)
    time.sleep(LAUNCH_SETTLE_SEC)
    driver.tap(state.width // 2, state.height // 2)


def install(
    driver: DeviceDriver,
    package: str,
    target_ver_code: int | None,
    file_size_mb: float | None,
    *,
    installed_only: bool = False,
    app_name: str | None = None,
) -> InstallOutcome:
    """Ставит игру через клиент RuStore и возвращает итог."""
    try:
        return _install(driver, package, target_ver_code, file_size_mb,
                        installed_only=installed_only, app_name=app_name)
    except PackageNotAllowed as exc:
        return _blocked("package_out_of_allowlist", str(exc))


def _install(
    driver: DeviceDriver,
    package: str,
    target_ver_code: int | None,
    file_size_mb: float | None,
    *,
    installed_only: bool = False,
    app_name: str | None = None,
) -> InstallOutcome:
    # Шаг 1: охранки устройства — до любого обращения к стору.
    state = driver.state()
    if state.locked:
        return _blocked("device_locked", "экран заблокирован")
    if state.battery_pct < settings.analysis_min_battery:
        return _blocked(
            "battery_low",
            f"заряд {state.battery_pct}% ниже {settings.analysis_min_battery}%",
        )

    # Шаг 2: игра уже стоит — разбираем то, что на телефоне. Обновлением через
    # стор не занимаемся: каталог отстаёт, а страница стора на личном телефоне
    # это чужой интерфейс с реальными ценами.
    # Проверка идёт до сетевых охранок: сеть и место нужны только для скачивания,
    # а игра, которая уже на телефоне, разбирается и без Wi-Fi.
    have = driver.package_version_code(package)
    if have is not None:
        _launch_with_priming(driver, package, state)
        detail = ""
        if target_ver_code is not None and have < target_ver_code:
            detail = f"на телефоне {have} ниже каталожной {target_ver_code}: не обновляем"
            log.warning("%s: %s", package, detail)
        return InstallOutcome(status="already_installed", ver_code=have, detail=detail)

    # Шаг 2b: игры нет на устройстве. По умолчанию задача блокируется с просьбой
    # поставить её вручную — в RuStore мы не заходим ни при каких обстоятельствах,
    # пока владелец явно не включит `ANALYSIS_ALLOW_STORE_NAVIGATION`. Машинной
    # причины в CHECK-словаре нет, поэтому она едет в свободном `error`.
    if installed_only:
        return _blocked(None, "Установите игру на телефон и перезапустите исследование")
    if not settings.analysis_allow_store_navigation:
        return _blocked(
            None,
            f"{package} не установлен на телефоне: поставь игру сам, в стор мы не ходим "
            "(ANALYSIS_ALLOW_STORE_NAVIGATION=false)",
        )

    # Шаг 2c: сеть и свободное место нужны только для скачивания.
    if not state.wifi and not settings.analysis_allow_cellular:
        return _blocked("cellular_only", "Wi-Fi выключен, сотовую сеть не разрешили")
    need_mb = int(float(file_size_mb or 0) * SIZE_HEADROOM) + settings.analysis_min_free_mb
    if state.free_mb < need_mb:
        return _blocked(
            "not_enough_storage",
            f"свободно {state.free_mb} МБ, нужно {need_mb} МБ",
        )

    # Шаг 3: клиент стора на устройстве.
    store_package = settings.analysis_store_package
    if driver.package_version_code(store_package) is None:
        return _blocked("store_client_missing", f"{store_package} не установлен")

    # Шаг 4: страница игры внутри клиента; `-p` обязателен, иначе выбирается chooser.
    driver.open_store_page(package)
    time.sleep(PAGE_SETTLE_SEC)

    # Шаг 5: кнопка установки.
    screen = driver.dump()
    node = _install_button(screen, store_package, app_name)
    for _ in range(BUTTON_LOOKUP_TRIES - 1):
        if node is not None:
            break
        time.sleep(PAGE_SETTLE_SEC)
        screen = driver.dump()
        node = _install_button(screen, store_package, app_name)
    if node is None:
        reason = _refusal(screen)
        if reason:
            return _blocked(reason, "отказ на странице игры", texts=screen.texts)
        return InstallOutcome(
            status="blocked",
            blocked_reason="no_install_button",
            evidence="text_inventory",
            texts=screen.texts,
            detail="на странице нет кнопки установки самой игры: подошли бы только чужие карточки",
        )
    if _verb_of(node) == ALREADY_INSTALLED_LABEL:
        _launch_with_priming(driver, package, state)
        return InstallOutcome(status="already_installed", ver_code=have)

    _tap_node(driver, node)

    # Шаги 6–7: цикл до таймаута.
    deadline = time.monotonic() + settings.analysis_install_timeout
    ver_code: int | None = None
    while time.monotonic() < deadline:
        current = driver.package_version_code(package)
        if current is not None and (target_ver_code is None or current >= target_ver_code):
            ver_code = current
            break
        screen = driver.dump()
        reason = _refusal(screen)
        if reason:
            return _blocked(reason, "отказ во время установки", texts=screen.texts)
        if screen.foreground == ui.SYSTEM_INSTALLER_PACKAGE:
            # APK скачал клиент стора, а подтверждает установку система. Диалог
            # подтверждения — чужой пакет, но заголовок называет нашу игру.
            confirm = ui.find_system_install_button(screen, app_name=app_name)
            if confirm is not None:
                _tap_node(driver, confirm)
            time.sleep(POLL_SEC)
            continue
        if screen.foreground and screen.foreground != store_package:
            return _blocked(
                "store_client_crashed",
                f"окно стора исчезло, на экране {screen.foreground}",
                texts=screen.texts,
            )
        consent = ui.find_button(screen, CONSENT_BUTTONS, package=store_package)
        if consent is not None:
            _tap_node(driver, consent)
        time.sleep(POLL_SEC)

    detail = ""
    if ver_code is None:
        # Пакет может встать в версии ниже целевой (каталог отстал от стора):
        # игра пригодна для разбора, поэтому это не блокировка, а пометка.
        current = driver.package_version_code(package)
        if current is None:
            return _blocked("timeout", f"установка не завершилась за {settings.analysis_install_timeout} с")
        ver_code = current
        detail = f"установлена версия {current} ниже целевой {target_ver_code}"
        log.warning("%s: %s", package, detail)

    _launch_with_priming(driver, package, state)
    return InstallOutcome(status="installed", ver_code=ver_code, detail=detail)


def cleanup(driver: DeviceDriver, package: str, installed_by_job: bool = False) -> bool:
    """Шаг 9: удалить с телефона только то, что поставила эта задача.

    Игры, которые владелец принёс сам, не удаляются ни при каком настроечном
    флаге: прогон №9 показал цену — удалённая игра заставила воркер идти за ней
    в RuStore на личном телефоне с платёжным средством.
    """
    if not installed_by_job:
        return False
    if not settings.analysis_uninstall_after:
        return False
    driver.uninstall(package)
    return True


# ---------- журнал сети ----------


def network_journal(job_id) -> dict:
    """Замеры связи по задаче: `{}`, если файла нет или он не читается.

    Файл переживает возврат сети: офлайн-утверждение в результате разбора должно
    быть чем проверить после прогона, иначе «сеть выключена» остаётся словом
    агента, которое никто не измерил.
    """
    path = network_intent_path(job_id)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def append_network_check(job_id, measured: dict, *, off: bool) -> dict:
    """Дописать замер в журнал и вернуть его содержимое."""
    journal = network_journal(job_id)
    journal.setdefault("job_id", str(job_id))
    journal.setdefault("checks", []).append({"off": bool(off), **measured})
    journal["restored_at"] = (
        None if off else datetime.now(timezone.utc).isoformat(timespec="seconds")
    )
    path = network_intent_path(job_id)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(journal, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return journal


def offline_proven(job_id) -> bool | None:
    """`True` — связь рубилась и замер это подтвердил; `False` — рубилась впустую;
    `None` — офлайн не проверяли."""
    checks = [check for check in (network_journal(job_id).get("checks") or []) if check.get("off")]
    if not checks:
        return None
    return any(bool(check.get("effective")) for check in checks)


def restore_network(driver: DeviceDriver, job_id) -> dict | None:
    """Поднять сеть обратно, если задача её вырубала и не вернула.

    Телефон владельца: остаться без Wi-Fi после обрыва сеанса — не «мелочь», а
    испорченный вечер, поэтому возврат стоит в финале задачи и в стартовой
    зачистке осиротевших, а не только в команде `playctl net on`.
    """
    journal = network_journal(job_id)
    checks = journal.get("checks") or []
    if not checks or not checks[-1].get("off") or journal.get("restored_at"):
        return None
    measured = driver.set_network(True)
    append_network_check(job_id, measured, off=False)
    return measured

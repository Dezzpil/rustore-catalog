"""Каталоги разбора: корень сессий и кадры закрыты для остальных пользователей.

`mkdir(mode=0o700)` закрывает только сам каталог: родитель, который создаётся
вместе с ним, получает права по umask. Поэтому корень сессий закрывается явно —
в нём лежат кадры с экранов личного телефона.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from ..config import settings


def session_root() -> Path:
    return Path(settings.analysis_session_dir).expanduser()


# Файл-намерение «сеть вырубали и не вернули»: пишут его `playctl net off`,
# читает воркер — в финале задачи и при зачистке осиротевших.
NETWORK_INTENT_NAME = "network.json"


def job_token(job_id) -> str:
    """Имя каталога задачи: безопасный токен, а не то, что пришло из окружения."""
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(job_id).strip()) or "adhoc"


def job_dir(job_id) -> Path:
    """Каталог разбора одной задачи.

    Нужен не только `playctl`: воркер ставит игру до запуска агента, и журнал
    argv обязан лечь сюда же, иначе установки задачи видно только в `adhoc`.
    """
    return session_root() / job_token(job_id)


def network_intent_path(job_id) -> Path:
    """Файл-намерение «сеть вырубали и не вернули» для одной задачи.

    Живёт на диске рядом с описью улик: процесс воркера может умереть посреди
    офлайн-проверки, а телефон владельца остаться без Wi-Fi.
    """
    return job_dir(job_id) / NETWORK_INTENT_NAME


def ensure_private(path: Path) -> Path:
    """Создать каталог и выставить 0700 — включая корень сессий."""
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    for directory in (session_root(), path):
        try:
            os.chmod(directory, 0o700)
        except OSError:
            # Каталог мог быть создан раньше с другими правами: не падаем.
            pass
    return path

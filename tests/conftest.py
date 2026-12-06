"""Общие фикстуры тестов.

Живой каталог на 5433 — единственная копия, писать в него нельзя. Поэтому
фикстура `conn` создаёт временную схему внутри транзакции, применяет туда файлы
миграций напрямую и в teardown делает ROLLBACK: в public не остаётся ничего.

`commit` и `rollback` на этом соединении подменены заглушками: `analysis.queue.claim`
коммитит явно, как обход каталога, и без подмены временная схема уехала бы в живой
базе, а `SET LOCAL search_path` после коммита сбросился бы на public.
"""

import uuid
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from rustore_catalog.config import settings

MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "rustore_catalog" / "migrations"

# Известные теги RuStore: тесты не должны зависеть от содержимого живой таблицы tags
TAG_LABELS = {
    27: "Карточные битвы",
    30: "Кооперативная многопользовательская игра",
    38: "MMORPG",
    39: "Многопользовательская игра",
    73: "Соревновательная",
    74: "Сражения",
    95: "MOBA",
    174: "Соревновательная многопользовательская игра",
    1: "Головоломки",
}


def _db_available() -> bool:
    try:
        with psycopg.connect(settings.database_url, connect_timeout=3) as conn:
            conn.execute("SELECT 1")
        return True
    except Exception:
        return False


DB_AVAILABLE = _db_available()


@pytest.fixture
def conn():
    """Соединение с временной схемой: всё, что делает тест, откатывается."""
    if not DB_AVAILABLE:
        pytest.skip("no database reachable")
    connection = psycopg.connect(settings.database_url, row_factory=dict_row, autocommit=False)
    real_rollback = connection.rollback
    try:
        schema = f"analysis_test_{uuid.uuid4().hex[:8]}"
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        connection.execute(sql.SQL("SET LOCAL search_path = {}, public").format(sql.Identifier(schema)))
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            connection.execute(path.read_text(encoding="utf-8"))
        connection.commit = lambda: None  # noqa: E731 — подмена намеренная, см. докстринг
        connection.rollback = lambda: None  # noqa: E731
        yield connection
    finally:
        real_rollback()
        connection.close()


@pytest.fixture
def add_game(conn):
    """Вставить игру во временную схему. Числа задаются явно: тесты не смотрят на живой каталог."""

    def _add(package_name, *, monthly=5000, bucket=100_000, votes=500, file_size=10 * 1024 * 1024,
             company="Издатель", name=None, tags=(), ver_code=160):
        conn.execute(
            """INSERT INTO games (package_name, name, url, company_name, file_size, rating_votes,
                   downloads_bucket, monthly_downloads, raw)
               VALUES (%(pkg)s, %(name)s, %(url)s, %(company)s, %(size)s, %(votes)s,
                   %(bucket)s, %(monthly)s, %(raw)s)""",
            {
                "pkg": package_name,
                "name": name or package_name,
                "url": f"https://www.rustore.ru/catalog/app/{package_name}",
                "company": company,
                "size": file_size,
                "votes": votes,
                "bucket": bucket,
                "monthly": monthly,
                "raw": Jsonb({"verCode": ver_code}) if ver_code is not None else None,
            },
        )
        for tag_id in tags:
            conn.execute(
                "INSERT INTO tags(id, label) VALUES (%s, %s) ON CONFLICT (id) DO NOTHING",
                (tag_id, TAG_LABELS.get(tag_id, f"Тег {tag_id}")),
            )
            conn.execute(
                "INSERT INTO game_tags(package_name, tag_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (package_name, tag_id),
            )
        return package_name

    return _add

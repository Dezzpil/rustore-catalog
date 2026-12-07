"""Песочница для тестов разбора.

Код очереди, бюджета и записи результата коммитит, поэтому откат не подходит.
Схема создаётся со своими заглушками `games` и `game_tags`, так что живая схема
`public` не затрагивается вообще: `002_analysis.sql` разрешает внешние ключи и
индекс по тегам внутри песочницы.
"""

from contextlib import contextmanager

from rustore_catalog import db

PACKAGE = "com.example.tetris"


def db_available() -> bool:
    try:
        with db.connection() as conn:
            conn.execute("SELECT 1")
        return True
    except Exception:
        return False


@contextmanager
def sandbox_conn(schema: str):
    conn = db.connect()
    try:
        conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        conn.execute(f"CREATE SCHEMA {schema}")
        conn.execute(f"SET search_path = {schema}")
        conn.execute("CREATE TABLE games (package_name TEXT PRIMARY KEY)")
        conn.execute("CREATE TABLE game_tags (package_name TEXT, tag_id INTEGER)")
        conn.execute((db.MIGRATIONS_DIR / "002_analysis.sql").read_text(encoding="utf-8"))
        conn.execute((db.MIGRATIONS_DIR / "005_research.sql").read_text(encoding="utf-8"))
        conn.execute((db.MIGRATIONS_DIR / "007_research_analysis_scope.sql").read_text(encoding="utf-8"))
        conn.execute("INSERT INTO games(package_name) VALUES (%s)", (PACKAGE,))
        conn.commit()
        yield conn
    finally:
        try:
            conn.execute("RESET search_path")
            conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
            conn.commit()
        finally:
            conn.close()


def new_job(conn, status: str = "running", **extra) -> dict:
    cols = ["package_name", "mode", "status"] + list(extra)
    vals = [PACKAGE, "scan", status] + list(extra.values())
    placeholders = ", ".join(["%s"] * len(cols))
    return conn.execute(
        f"INSERT INTO analysis_jobs({', '.join(cols)}) VALUES ({placeholders}) RETURNING *", vals
    ).fetchone()


def connect_to(schema: str):
    """Фабрика соединений, смотрящих в схему-песочницу.

    Воркер и `playctl` открывают свои соединения, поэтому одного `sandbox_conn`
    мало: он отдаёт одно соединение и закрывает его. Схема общая, а `public`
    по-прежнему не затрагивается.

    Настоящий `db.connect` запоминается на момент вызова: тест подменяет им
    `db.connect`, и без этого фабрика вызывала бы саму себя.
    """
    real_connect = db.connect

    def _connect(**kwargs):
        conn = real_connect(**kwargs)
        conn.execute(f"SET search_path = {schema}")
        conn.commit()
        return conn

    return _connect


@contextmanager
def sandbox_full_schema(schema: str):
    """Песочница со всей схемой каталога.

    Нужна там, где работает очередь: гейт мультиплеера читает `tags`, а черновик
    и `enqueue` — колонки `games`. Живая схема `public` не затрагивается.
    """
    conn = db.connect()
    try:
        conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        conn.execute(f"CREATE SCHEMA {schema}")
        conn.execute(f"SET search_path = {schema}")
        for path in sorted(db.MIGRATIONS_DIR.glob("*.sql")):
            conn.execute(path.read_text(encoding="utf-8"))
        conn.commit()
        yield schema
    finally:
        try:
            conn.execute("RESET search_path")
            conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
            conn.commit()
        finally:
            conn.close()

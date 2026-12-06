"""Offline tests: no real database, credentials, or project snapshots required."""

from contextlib import contextmanager
import hashlib
import json
from types import SimpleNamespace

import pandas as pd
from pandas.testing import assert_frame_equal
import pytest

from analysis import data


@pytest.fixture(autouse=True)
def isolated_database_environment(monkeypatch):
    for name in ("ANALYSIS_DATABASE_URL", "DATABASE_URL", "PGHOST", "PGHOSTADDR", "PGPORT", "PGSERVICE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def frames():
    result = {
        name: pd.DataFrame({column: pd.Series(dtype=dtype) for column, dtype in schema.items()})
        for name, schema in data.SCHEMAS.items()
    }
    games = {}
    for column, dtype in data.SCHEMAS["games"].items():
        default = False if dtype == "bool" else None
        games[column] = [default] * 3
    games.update(
        package_name=["NA", "00123", "pkg.game"], name=["", "NA", "__RUSTORE_NULL__"],
        url=["", "https://example.org/game", None], public_company_id=["0007", "NA", ""],
        version_name=["001.02", "NA", ""], min_android=["08", "", None],
        main_category=["007", "NA", None], rating_avg=[4.5, 0.0, 3.0],
        rating_votes=[0, 100, 5], monthly_downloads=[30, 0, 90], weekly_downloads=[0, 0, 21],
        file_size=[2**20, 0, 9007199254740993], price=[0.0, 1.2345678901234567, None],
        app_updated_at=["2024-10-03T03:00:00+03:00", "2023-12-31T00:00:00Z", None],
        first_seen_at=["2024-12-31T00:00:00Z"] * 3,
        detail_fetched_at=["2025-01-01T03:00:00+03:00", None, "2024-12-30T00:00:00Z"],
        n_screenshots=[0, 2, 1], n_labels=[0, 0, 1], n_raw_tags=[0, 1, 0],
    )
    result["games"] = data._typed_frame(pd.DataFrame(games, dtype=object), "games")
    result["categories"] = data._typed_frame(pd.DataFrame({
        "id": ["007", "NA", ""], "source_id": ["007", "NA", ""],
        "name": ["Головоломки", "", None], "total_games": [None, 0, 3],
        "updated_at": ["2025-01-01T00:00:00Z"] * 3,
    }), "categories")
    result["tags"] = data._typed_frame(pd.DataFrame({"id": [1, 2], "label": ["NA", "Логическая игра"]}), "tags")
    result["game_tags"] = data._typed_frame(pd.DataFrame({"package_name": ["NA", "00123"], "tag_id": [1, 2]}), "game_tags")
    result["rankings"] = data._typed_frame(pd.DataFrame({
        "run_id": [1, 2], "category_id": ["007", "007"], "position": [3, 8], "package_name": ["NA", "NA"],
    }), "rankings")
    return result


@pytest.fixture
def metadata(frames):
    return {
        "database": "rustore", "host": "localhost", "port": 5433,
        "as_of": "2025-01-01T00:00:00+00:00", "extracted_at": "2025-01-02T00:00:00+00:00",
        "counts": {name: len(frame) for name, frame in frames.items()},
    }


def test_clean_preserves_raw_zeros_and_does_not_mutate(frames, metadata):
    original = frames["games"].copy(deep=True)
    cleaned = data.clean_games(frames["games"], metadata["as_of"])
    assert_frame_equal(frames["games"], original)
    assert cleaned["rating_avg"].tolist() == [4.5, 0, 3]
    assert cleaned["rating_votes"].tolist() == [0, 100, 5]
    assert cleaned["weekly_downloads"].tolist() == [0, 0, 21]
    assert cleaned["monthly_downloads"].tolist() == [30, 0, 90]
    assert cleaned["rating"].isna().tolist() == [True, True, False]
    assert cleaned.loc[2, "rating"] == 3
    assert cleaned.loc[0, "size_mb"] == 1
    assert cleaned.loc[0, "momentum"] == 0
    assert pd.isna(cleaned.loc[1, "momentum"])
    assert cleaned.loc[2, "momentum"] == pytest.approx(1)


@pytest.mark.parametrize("rating,votes", [(-1, 10), (4, -1), (None, 10), (4, None), (0, 0)])
def test_invalid_rating_is_masked_without_changing_inputs(frames, rating, votes):
    games = frames["games"].iloc[:1].copy()
    games.loc[0, "rating_avg"] = rating
    games.loc[0, "rating_votes"] = votes
    before = games.copy(deep=True)
    cleaned = data.clean_games(games, "2025-01-01T00:00:00Z")
    assert pd.isna(cleaned.loc[0, "rating"])
    assert_frame_equal(games, before)


def test_freshness_uses_utc_and_fixed_as_of(frames, metadata):
    cleaned = data.clean_games(frames["games"], metadata["as_of"])
    assert str(cleaned["app_updated_at"].dtype) == "datetime64[ns, UTC]"
    assert cleaned.loc[0, "days_since_update"] == 90
    assert cleaned["fresh_90"].tolist() == [True, False, False]
    assert cleaned["stale_365"].tolist() == [False, True, False]
    games = frames["games"].copy()
    games["app_updated_at"] = pd.to_datetime([
        "2025-01-02T00:00:00Z", "2024-01-02T00:00:00Z", "2024-10-02T23:59:59Z",
    ], utc=True)
    cleaned = data.clean_games(games, "2025-01-01T03:00:00+03:00")
    assert cleaned["fresh_90"].tolist() == [False, False, False]
    assert cleaned["stale_365"].tolist() == [False, False, False]
    with pytest.raises(ValueError, match="as_of"):
        data.clean_games(games, pd.NaT)


def test_tag_cooccurrence_binary_membership_no_overflow():
    # A: 200, B: 100, overlap: 50. Duplicate joins must not weight membership.
    memberships = [(f"p{i}", 1) for i in range(200)] + [(f"p{i}", 2) for i in range(150, 250)]
    memberships += [("p0", 1)] * 140 + [("p150", 2)] * 140
    game_tags = pd.DataFrame(memberships, columns=["package_name", "tag_id"])
    tags = pd.DataFrame({"id": [1, 2, 3], "label": ["A", "Б", "unused"]})
    counts, jaccard = data.tag_cooccurrence(game_tags, tags, min_games=1)
    assert counts.loc["A", "A"] == 200
    assert counts.loc["Б", "Б"] == 100
    assert counts.loc["A", "Б"] == 50
    assert jaccard.loc["A", "Б"] == pytest.approx(0.2)
    assert jaccard.loc["A", "A"] == jaccard.loc["Б", "Б"] == 1
    assert all(dtype == "int64" for dtype in counts.dtypes)
    assert counts.index.name == counts.columns.name == "label"
    assert jaccard.index.name == jaccard.columns.name == "label"
    assert_frame_equal(counts, counts.T)
    assert_frame_equal(jaccard, jaccard.T)
    filtered, _ = data.tag_cooccurrence(game_tags, tags, min_games=150)
    assert list(filtered.columns) == ["A"]
    assert data.tag_cooccurrence(game_tags, tags, min_games=300)[0].empty
    assert data.tag_cooccurrence(game_tags.iloc[:0], tags)[0].empty


def test_csv_roundtrip_exact_types_strings_nulls_and_empty_tables(tmp_path, frames, metadata):
    directory = tmp_path / "snapshot"
    data.save_snapshot(frames, metadata, directory)
    before = {path.name: path.read_bytes() for path in directory.iterdir()}
    data.save_snapshot(frames, metadata, directory)
    assert before == {path.name: path.read_bytes() for path in directory.iterdir()}
    restored, restored_metadata = data.load_snapshot(directory)
    assert restored_metadata == metadata
    for name in frames:
        assert_frame_equal(restored[name], frames[name], check_exact=True)
    assert restored["games"].loc[2, "file_size"] == 9007199254740993
    assert restored["games"]["public_company_id"].tolist() == ["0007", "NA", ""]
    assert restored["games"]["version_name"].tolist() == ["001.02", "NA", ""]
    assert str(restored["categories"]["total_games"].dtype) == "Int64"
    assert pd.isna(restored["categories"].loc[0, "total_games"])
    assert restored["snapshots"].empty
    assert str(restored["snapshots"]["captured_at"].dtype) == "datetime64[ns, UTC]"
    manifest = json.loads((directory / "manifest.json").read_text())
    assert manifest["tables"]["games"]["null_value"] != "__RUSTORE_NULL__"


@pytest.mark.parametrize("tamper", ["csv", "rows", "columns", "dtypes", "missing_table", "missing_file", "version", "header"])
def test_snapshot_tampering_raises(tmp_path, frames, metadata, tamper):
    data.save_snapshot(frames, metadata, tmp_path)
    manifest_path = tmp_path / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    if tamper == "csv":
        with (tmp_path / "games.csv").open("ab") as stream:
            stream.write(b"tampered\n")
    elif tamper == "rows":
        manifest["tables"]["games"]["rows"] += 1
    elif tamper == "columns":
        manifest["tables"]["games"]["columns"][0] = "raw"
    elif tamper == "dtypes":
        manifest["tables"]["categories"]["dtypes"]["id"] = "Int64"
    elif tamper == "missing_table":
        del manifest["tables"]["snapshots"]
    elif tamper == "missing_file":
        (tmp_path / "runs.csv").unlink()
    elif tamper == "version":
        manifest["format_version"] = 999
    elif tamper == "header":
        path = tmp_path / "games.csv"
        path.write_bytes(path.read_bytes().replace(b"package_name", b"changed_name", 1))
        manifest["tables"]["games"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        data.load_snapshot(tmp_path)


def test_snapshot_requires_manifest_and_never_connects(tmp_path, monkeypatch):
    monkeypatch.setattr(data.psycopg, "connect", lambda **kwargs: pytest.fail("Unexpected database access"))
    with pytest.raises(ValueError, match="manifest"):
        data.load_snapshot(tmp_path)


def test_exports_reject_excluded_columns_and_credentials(tmp_path, frames, metadata):
    with pytest.raises(ValueError, match="credentials"):
        data.save_snapshot(frames, metadata | {"password": "not-exportable"}, tmp_path)
    with pytest.raises(ValueError, match="connection strings"):
        data.save_snapshot(frames, metadata | {"source": "postgresql://secret"}, tmp_path)
    frames["games"]["raw"] = "excluded"
    with pytest.raises(ValueError, match="columns"):
        data.save_snapshot(frames, metadata, tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("dsn", [
    "postgresql://rustore:secret@localhost:5432/rustore",
    "host=127.0.0.1 port=5432 dbname=rustore",
    "host=::1 port=5432 dbname=rustore",
    "host=0.0.0.0 port=5432 dbname=rustore",
    "host=:: port=5432 dbname=rustore",
    "host=/var/run/postgresql port=5432 dbname=rustore",
    "dbname=rustore", "host=db.example hostaddr=127.0.0.1 port=5432 dbname=rustore",
])
def test_local_5432_is_rejected_before_connecting(monkeypatch, dsn):
    monkeypatch.setenv("ANALYSIS_DATABASE_URL", dsn)
    monkeypatch.setattr(data.psycopg, "connect", lambda **kwargs: pytest.fail("Unsafe connection attempted"))
    with pytest.raises(ValueError, match="5432"):
        data.load_database()


def test_dsn_precedence_and_safe_timeouts(monkeypatch):
    assert data._connection_parameters()["port"] == "5433"
    monkeypatch.setenv("DATABASE_URL", "host=localhost port=5434 dbname=rustore")
    assert data._connection_parameters()["port"] == "5434"
    monkeypatch.setenv("ANALYSIS_DATABASE_URL", "host=localhost port=5433 dbname=rustore connect_timeout=900 options='-c statement_timeout=0'")
    params = data._connection_parameters()
    assert params["port"] == "5433"
    assert params["connect_timeout"] == "5"
    assert "statement_timeout=15000" in params["options"]
    assert "default_transaction_read_only=on" in params["options"]


@pytest.fixture
def fake_database(monkeypatch, frames):
    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, query, params=None):
            connection.queries.append(query)
            if query.startswith("SET TRANSACTION"):
                self.rows = []
            elif "current_database()" in query:
                self.rows = [{"database": connection.database}]
            elif "information_schema.tables" in query:
                self.rows = [{"table_name": name} for name in connection.tables]
            else:
                name = next(name for name, sql in data._QUERIES.items() if sql == query)
                self.rows = frames[name].to_dict("records")
                self.description = [SimpleNamespace(name=column) for column in frames[name].columns]

        def fetchone(self):
            return self.rows[0]

        def fetchall(self):
            return self.rows

    class Connection:
        def __init__(self):
            self.info = SimpleNamespace(host="localhost", port=5433)
            self.database = "rustore"
            self.tables = list(data._TABLES.values())
            self.queries = []
            self.closed = False
            self.transactions = 0

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.closed = True

        @contextmanager
        def transaction(self):
            self.transactions += 1
            yield

        def cursor(self):
            return Cursor()

    connection = Connection()

    def connect(**kwargs):
        connection.options = kwargs
        return connection

    monkeypatch.setattr(data.psycopg, "connect", connect)
    return connection


def test_database_uses_one_read_only_transaction_and_closes(fake_database, frames):
    loaded, metadata = data.load_database()
    assert fake_database.closed
    assert fake_database.transactions == 1
    assert fake_database.queries[0] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
    assert fake_database.options["row_factory"] is data.dict_row
    assert metadata["as_of"] == "2025-01-01T00:00:00+00:00"
    assert pd.Timestamp(metadata["extracted_at"]).tzinfo is not None
    assert metadata["port"] == 5433
    assert "password" not in metadata and "dsn" not in metadata
    for name in frames:
        assert_frame_equal(loaded[name], frames[name], check_exact=True)
    assert loaded["rankings"]["run_id"].tolist() == [1, 2]


def test_database_as_of_falls_back_to_first_seen(fake_database, frames):
    frames["games"]["detail_fetched_at"] = pd.Series(pd.NaT, index=frames["games"].index, dtype="datetime64[ns, UTC]")
    _, metadata = data.load_database()
    assert metadata["as_of"] == "2024-12-31T00:00:00+00:00"


@pytest.mark.parametrize("problem", ["wrong_database", "missing_table", "empty_catalog"])
def test_database_guards_close_connection(fake_database, frames, problem):
    if problem == "wrong_database":
        fake_database.database = "unrelated"
    elif problem == "missing_table":
        fake_database.tables.remove("game_snapshots")
    else:
        frames["games"] = frames["games"].iloc[:0]
    with pytest.raises(ValueError):
        data.load_database()
    assert fake_database.closed


def test_database_errors_do_not_expose_secrets(monkeypatch):
    def fail(**kwargs):
        raise data.psycopg.OperationalError("password=should-not-appear")

    monkeypatch.setattr(data.psycopg, "connect", fail)
    with pytest.raises(RuntimeError) as error:
        data.load_database()
    assert "should-not-appear" not in str(error.value)
    assert error.value.__suppress_context__

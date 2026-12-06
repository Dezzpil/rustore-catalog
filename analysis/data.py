"""Извлечение согласованного среза только для чтения и типизированные CSV-снимки."""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

DATA_DIR = Path(__file__).parent / "data"
FORMAT_VERSION = 1
_DEFAULT_DSN = "postgresql://rustore:rustore@localhost:5433/rustore"
_UTC = "datetime64[ns, UTC]"

# Explicit export allowlist: no raw JSON, descriptions, contacts or run params.
SCHEMAS = {
    "games": {
        "package_name": "string", "name": "string", "url": "string",
        "company_name": "string", "public_company_id": "string",
        "main_category": "string", "price": "float64", "rating_avg": "float64",
        "rating_votes": "Int64", "monthly_downloads": "Int64",
        "weekly_downloads": "Int64", "downloads_text": "string",
        "downloads_min": "Int64", "downloads_max": "Int64", "downloads_bucket": "Int64",
        "file_size": "Int64", "size_mb": "float64", "age_rating": "string",
        "min_android": "string", "version_name": "string", "app_updated_at": _UTC,
        "first_seen_at": _UTC, "detail_fetched_at": _UTC,
        "has_full_description": "bool", "has_short_description": "bool", "has_video": "bool",
        "n_screenshots": "Int64", "n_labels": "Int64", "n_raw_tags": "Int64",
        "is_tv": "bool", "is_mirror": "bool", "aggregator_source": "string",
        "has_iap_marking": "bool",
    },
    "categories": {
        "id": "string", "source_id": "string", "name": "string",
        "total_games": "Int64", "updated_at": _UTC,
    },
    "tags": {"id": "Int64", "label": "string"},
    "game_tags": {"package_name": "string", "tag_id": "Int64"},
    "game_categories": {"package_name": "string", "category_id": "string"},
    "rankings": {
        "run_id": "Int64", "category_id": "string", "position": "Int64", "package_name": "string",
    },
    "runs": {
        "id": "Int64", "started_at": _UTC, "finished_at": _UTC,
        "status": "string", "max_pages": "Int64",
    },
    "snapshots": {
        "run_id": "Int64", "package_name": "string", "captured_at": _UTC,
        "rating_avg": "float64", "rating_votes": "Int64",
        "monthly_downloads": "Int64", "weekly_downloads": "Int64",
    },
}
_TABLES = {
    name: {"rankings": "category_rankings", "runs": "crawl_runs", "snapshots": "game_snapshots"}.get(name, name)
    for name in SCHEMAS
}
_QUERIES = {
    "games": """
        SELECT package_name, name, url, company_name, public_company_id, main_category,
               price::float8, rating_avg::float8, rating_votes, monthly_downloads,
               weekly_downloads, downloads_text, downloads_min, downloads_max,
               downloads_bucket, file_size, file_size::float8 / 1048576 AS size_mb,
               age_rating, min_android, version_name, app_updated_at, first_seen_at,
               detail_fetched_at,
               COALESCE(length(btrim(full_description)) > 0, false) AS has_full_description,
               COALESCE(length(btrim(short_description)) > 0, false) AS has_short_description,
               COALESCE(length(btrim(video_url)) > 0, false) AS has_video,
               CASE WHEN jsonb_typeof(screenshots) = 'array'
                    THEN jsonb_array_length(screenshots) ELSE 0 END AS n_screenshots,
               CASE WHEN jsonb_typeof(labels) = 'array'
                    THEN jsonb_array_length(labels) ELSE 0 END AS n_labels,
               CASE WHEN jsonb_typeof(raw->'seoTags') = 'array'
                    THEN jsonb_array_length(raw->'seoTags') ELSE 0 END AS n_raw_tags,
               COALESCE('TV' = ANY(device_types), false) AS is_tv,
               COALESCE(jsonb_typeof(raw->'aggregatorInfo') = 'object', false) AS is_mirror,
               raw->'aggregatorInfo'->>'source' AS aggregator_source,
               EXISTS (
                   SELECT 1 FROM jsonb_array_elements(
                       CASE WHEN jsonb_typeof(raw->'markings') = 'array'
                            THEN raw->'markings' ELSE '[]'::jsonb END
                   ) AS marking
                   WHERE marking->>'id' = '7'
                      OR lower(btrim(marking->>'name')) = 'внутриигровые транзакции'
               ) AS has_iap_marking
        FROM public.games ORDER BY package_name
    """,
    "categories": "SELECT id, source_id, name, total_games, updated_at FROM public.categories ORDER BY id",
    "tags": "SELECT id, label FROM public.tags ORDER BY id",
    "game_tags": "SELECT package_name, tag_id FROM public.game_tags ORDER BY package_name, tag_id",
    "game_categories": "SELECT package_name, category_id FROM public.game_categories ORDER BY package_name, category_id",
    "rankings": "SELECT run_id, category_id, position, package_name FROM public.category_rankings ORDER BY run_id, category_id, position",
    "runs": "SELECT id, started_at, finished_at, status, max_pages FROM public.crawl_runs ORDER BY id",
    "snapshots": """
        SELECT run_id, package_name, captured_at, rating_avg::float8, rating_votes,
               monthly_downloads, weekly_downloads
        FROM public.game_snapshots ORDER BY run_id, package_name
    """,
}


def _is_local(host: str) -> bool:
    host = host.lower().strip("[]").rstrip(".")
    if not host or host.startswith(("/", "@")) or host in {"localhost", "localhost.localdomain"} or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host)
        mapped = getattr(address, "ipv4_mapped", None)
        return address.is_loopback or address.is_unspecified or bool(mapped and (mapped.is_loopback or mapped.is_unspecified))
    except ValueError:
        return False


def _connection_parameters() -> dict:
    dsn = os.getenv("ANALYSIS_DATABASE_URL") or os.getenv("DATABASE_URL") or _DEFAULT_DSN
    try:
        params = conninfo_to_dict(dsn)
    except psycopg.Error:
        raise ValueError("Invalid analysis database connection settings.") from None
    # Opaque service files and multi-host failover cannot be safely checked here.
    if params.get("service") or os.getenv("PGSERVICE"):
        raise ValueError("Use an explicit single database endpoint, not a service file.")
    host = params.get("host", os.getenv("PGHOST", ""))
    hostaddr = params.get("hostaddr", os.getenv("PGHOSTADDR", ""))
    port = params.get("port") or os.getenv("PGPORT") or "5432"
    if any("," in value for value in (host, hostaddr, port)):
        raise ValueError("Use a single database endpoint for analysis.")
    try:
        port_number = int(port)
    except ValueError:
        raise ValueError("Invalid analysis database client port.") from None
    if not 1 <= port_number <= 65535:
        raise ValueError("Invalid analysis database client port.")
    if port_number == 5432 and (_is_local(host) or (hostaddr and _is_local(hostaddr))):
        raise ValueError("Local port 5432 belongs to another project; use the catalog on port 5433.")
    params.update(host=host, hostaddr=hostaddr, port=str(port_number), connect_timeout="5",
                  options="-c statement_timeout=15000 -c default_transaction_read_only=on")
    return params


def _typed_frame(frame: pd.DataFrame, table: str) -> pd.DataFrame:
    schema = SCHEMAS[table]
    if list(frame.columns) != list(schema):
        raise ValueError(f"Unexpected columns for {table}.")
    result = frame.copy()
    for column, dtype in schema.items():
        if dtype == _UTC:
            result[column] = pd.to_datetime(result[column], utc=True, format="mixed").astype(_UTC)
        else:
            result[column] = result[column].astype(dtype)
    return result


def load_database() -> tuple[dict[str, pd.DataFrame], dict]:
    """Extract the catalog once, with no migrations or writes, then close the DB."""
    params = _connection_parameters()
    frames = {}
    try:
        with psycopg.connect(**params, autocommit=True, row_factory=dict_row) as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                    cur.execute("SELECT current_database() AS database")
                    database = cur.fetchone()["database"]
                    if database != "rustore":
                        raise ValueError("Refusing a database other than the rustore catalog.")
                    cur.execute(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' "
                        "AND table_name = ANY(%s)", (list(_TABLES.values()),),
                    )
                    if {row["table_name"] for row in cur.fetchall()} != set(_TABLES.values()):
                        raise ValueError("Required catalog tables are missing.")
                    for name, query in _QUERIES.items():
                        cur.execute(query)
                        columns = [column.name for column in cur.description]
                        # object avoids lossy float inference for nullable BIGINTs.
                        frames[name] = pd.DataFrame(cur.fetchall(), columns=columns, dtype=object)
                    identity = {"database": database, "host": conn.info.host, "port": conn.info.port}
    except psycopg.Error:
        # libpq errors can contain connection details; never expose the DSN/password.
        raise RuntimeError("Read-only catalog extraction failed; check connection settings and catalog schema.") from None

    frames = {name: _typed_frame(frame, name) for name, frame in frames.items()}
    if frames["games"].empty:
        raise ValueError("The catalog contains no games.")
    as_of = frames["games"]["detail_fetched_at"].max()
    if pd.isna(as_of):
        as_of = frames["games"]["first_seen_at"].max()
    if pd.isna(as_of):
        raise ValueError("The catalog has no observation timestamp.")
    metadata = {
        **identity,
        "as_of": as_of.isoformat(),
        "extracted_at": datetime.now(timezone.utc).isoformat(),
        "counts": {name: len(frame) for name, frame in frames.items()},
        "consistency": "One REPEATABLE READ, READ ONLY transaction; connection closed after extraction.",
    }
    return frames, metadata


def clean_games(frame: pd.DataFrame, as_of) -> pd.DataFrame:
    """Исходные счётчики сохраняются; недельный темп не означает рост."""
    result = frame.copy()
    reference = pd.to_datetime(as_of, utc=True)
    if pd.isna(reference):
        raise ValueError("A valid as_of timestamp is required.")
    for column in ("app_updated_at", "first_seen_at", "detail_fetched_at"):
        if column in result:
            result[column] = pd.to_datetime(result[column], utc=True, format="mixed")
    valid_rating = (result["rating_avg"] > 0) & (result["rating_votes"] > 0)
    result["rating"] = result["rating_avg"].where(valid_rating.fillna(False))
    result["size_mb"] = result["file_size"].astype("float64") / 2**20
    days = (reference - result["app_updated_at"]).dt.total_seconds() / 86400
    result["days_since_update"] = days
    result["fresh_90"] = days.between(0, 90).fillna(False).astype(bool)
    result["stale_365"] = days.gt(365).fillna(False).astype(bool)
    monthly = result["monthly_downloads"].astype("float64")
    weekly = result["weekly_downloads"].astype("float64")
    result["momentum"] = weekly * 30 / 7 / monthly.where(monthly > 0)
    return result


def _validate_metadata(value) -> None:
    """Prevent accidentally persisting connection secrets or excluded raw data."""
    forbidden = {
        "dsn", "databaseurl", "analysisdatabaseurl", "password", "passwd", "pwd",
        "user", "username", "credentials", "developercontacts", "raw",
        "description", "fulldescription", "shortdescription",
    }
    if isinstance(value, dict):
        for key, item in value.items():
            if "".join(c for c in str(key).lower() if c.isalnum()) in forbidden:
                raise ValueError("Snapshot metadata must not contain credentials or raw content.")
            _validate_metadata(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _validate_metadata(item)
    elif isinstance(value, str) and any(token in value.lower() for token in ("postgresql://", "postgres://", "password=")):
        raise ValueError("Snapshot metadata must not contain connection strings.")


def save_snapshot(frames: dict[str, pd.DataFrame], metadata: dict, directory=DATA_DIR) -> None:
    """Отдельный маркер NULL отличает пропуски от пустых строк и буквального NA."""
    if set(frames) != set(SCHEMAS):
        raise ValueError("A snapshot must contain every catalog analysis table.")
    _validate_metadata(metadata)
    safe_metadata = json.loads(json.dumps(metadata, allow_nan=False))
    typed = {name: _typed_frame(frames[name], name) for name in SCHEMAS}
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    manifest = {"format_version": FORMAT_VERSION, "metadata": safe_metadata, "tables": {}}
    for name, frame in typed.items():
        null_value = "__RUSTORE_NULL__"
        strings = frame.select_dtypes(include="string")
        while strings.eq(null_value).any().any():
            null_value += "_"
        path = directory / f"{name}.csv"
        frame.to_csv(path, index=False, encoding="utf-8", lineterminator="\n", na_rep=null_value)
        manifest["tables"][name] = {
            "rows": len(frame), "columns": list(frame.columns),
            "dtypes": {column: str(dtype) for column, dtype in frame.dtypes.items()},
            "null_value": null_value, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
    (directory / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def load_snapshot(directory=DATA_DIR) -> tuple[dict[str, pd.DataFrame], dict]:
    """Validate a complete offline snapshot; never fall back to a live database."""
    directory = Path(directory)
    manifest_path = directory / "manifest.json"
    if not manifest_path.is_file():
        raise ValueError("Snapshot manifest.json is required; no database fallback is performed.")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest["format_version"] != FORMAT_VERSION or set(manifest["tables"]) != set(SCHEMAS):
            raise ValueError("Unsupported or incomplete snapshot manifest.")
        metadata = manifest["metadata"]
        if not isinstance(metadata, dict):
            raise ValueError("Invalid snapshot metadata.")
        _validate_metadata(metadata)
        frames = {}
        for name, schema in SCHEMAS.items():
            entry = manifest["tables"][name]
            if entry["columns"] != list(schema) or entry["dtypes"] != schema:
                raise ValueError(f"Snapshot schema/dtypes mismatch for {name}.")
            if not isinstance(entry["null_value"], str) or not entry["null_value"]:
                raise ValueError(f"Invalid CSV null token for {name}.")
            path = directory / f"{name}.csv"
            if hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
                raise ValueError(f"Snapshot checksum mismatch for {name}.")
            csv_types = {column: "string" if dtype == _UTC else dtype for column, dtype in schema.items()}
            frame = pd.read_csv(path, dtype=csv_types, encoding="utf-8", keep_default_na=False,
                                na_values=[entry["null_value"]], float_precision="round_trip")
            frame = _typed_frame(frame, name)
            if len(frame) != entry["rows"] or {col: str(dtype) for col, dtype in frame.dtypes.items()} != entry["dtypes"]:
                raise ValueError(f"Snapshot row count/dtypes mismatch for {name}.")
            frames[name] = frame
    except (KeyError, TypeError, OSError, json.JSONDecodeError):
        raise ValueError("Invalid or incomplete snapshot files/manifest.") from None
    return frames, metadata


def tag_cooccurrence(game_tags: pd.DataFrame, tags: pd.DataFrame, min_games=30) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return binary-membership intersections and Jaccard similarity by tag label."""
    if min_games < 1:
        raise ValueError("min_games must be positive.")
    members = game_tags[["package_name", "tag_id"]].dropna().drop_duplicates().merge(
        tags[["id", "label"]], left_on="tag_id", right_on="id", how="inner", validate="many_to_one",
    ).dropna(subset=["label"])
    if members.empty:
        labels = pd.Index([], name="label", dtype="string")
        counts = pd.DataFrame(index=labels, columns=labels, dtype="int64")
        return counts, counts.astype("float64")
    incidence = pd.crosstab(members["package_name"], members["label"]).gt(0).astype("int64")
    incidence = incidence.loc[:, incidence.sum() >= min_games]
    counts = incidence.T.dot(incidence)
    sizes = incidence.sum().to_numpy()
    union = sizes[:, None] + sizes[None, :] - counts.to_numpy()
    jaccard = counts / union
    counts.index.name = counts.columns.name = "label"
    jaccard.index.name = jaccard.columns.name = "label"
    return counts, jaccard


def _main() -> None:
    parser = argparse.ArgumentParser(description="Read-only catalog smoke check or explicit CSV export.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--export", action="store_true", help="explicitly write an offline CSV snapshot")
    mode.add_argument("--snapshot", action="store_true", help="validate and load the existing offline snapshot")
    args = parser.parse_args()
    try:
        frames, metadata = load_snapshot() if args.snapshot else load_database()
        if args.export:
            save_snapshot(frames, metadata)
    except (ValueError, RuntimeError, OSError):
        parser.exit(1, "Catalog analysis failed; check the selected endpoint or snapshot integrity.\n")
    print(json.dumps({
        key: metadata.get(key) for key in ("database", "host", "port", "as_of", "extracted_at")
    } | {"counts": {name: len(frame) for name, frame in frames.items()}}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    _main()

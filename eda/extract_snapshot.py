"""Read-only snapshot of the live RuStore catalog for the EDA notebook."""
from __future__ import annotations

import csv
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

DSN = "postgresql://rustore:rustore@localhost:5433/rustore"
ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
OUT = ROOT / "out"

GAMES_SQL = """
SELECT g.package_name, g.app_id, g.name, g.url, g.short_description, g.full_description,
       g.company_name, g.public_company_id, g.main_category, g.price, g.age_rating,
       g.file_size, g.version_name, g.min_android, g.device_types, g.app_updated_at,
       g.icon_url, g.screenshots, g.labels, g.rating_avg, g.rating_votes, g.downloads_text,
       g.downloads_min, g.downloads_max, g.downloads_bucket, g.weekly_downloads,
       g.monthly_downloads, g.first_seen_at, g.detail_fetched_at,
       lower(c.source_id) AS source_category, c.name AS category_name, c.total_games,
       g.raw->>'appStatus' AS app_status,
       g.raw->>'appType' AS app_type,
       g.raw->'price' AS raw_price,
       g.raw->>'currency' AS raw_currency,
       g.raw->'aggregatorInfo' AS aggregator_info,
       g.raw->'markings' AS markings,
       g.raw->>'unavailableLocation' AS unavailable_location,
       g.raw->>'signedPackageName' AS signed_package_name
FROM games g
LEFT JOIN categories c ON lower(c.source_id) = g.main_category
ORDER BY g.package_name
"""

QUERIES = {
    "games.csv": GAMES_SQL,
    "categories.csv": "SELECT * FROM categories ORDER BY id",
    "tags.csv": "SELECT * FROM tags ORDER BY id",
    "game_categories.csv": "SELECT * FROM game_categories ORDER BY package_name, category_id",
    "game_tags.csv": "SELECT * FROM game_tags ORDER BY package_name, tag_id",
    "crawl_runs.csv": "SELECT * FROM crawl_runs ORDER BY id",
    "category_rankings.csv": "SELECT * FROM category_rankings WHERE run_id = (SELECT max(id) FROM crawl_runs) ORDER BY category_id, position",
    "game_snapshots.csv": "SELECT * FROM game_snapshots ORDER BY package_name, run_id",
    "analysis_counts.csv": """SELECT
      (SELECT count(*) FROM games) AS games,
      (SELECT count(*) FROM gap_candidates) AS gap_candidates,
      (SELECT count(*) FROM gap_links) AS gap_links,
      (SELECT count(*) FROM analysis_drafts) AS analysis_drafts,
      (SELECT count(*) FROM crawl_runs) AS crawl_runs""",
    "markings_objects.json": "SELECT DISTINCT raw->'markings' AS markings FROM games WHERE jsonb_array_length(COALESCE(raw->'markings','[]'::jsonb)) > 0",
}


def json_cell(value):
    return json.dumps(value, ensure_ascii=False, default=str) if not isinstance(value, str) else value


def main():
    DATA.mkdir(exist_ok=True)
    OUT.mkdir(exist_ok=True)
    started = datetime.now(timezone.utc).isoformat()
    manifest = {"started_at": started, "read_only": True, "files": {}, "row_counts": {}}
    with psycopg.connect(DSN, row_factory=dict_row) as conn:
        conn.execute("SET default_transaction_read_only = on")
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        assert conn.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"] == "on"
        for filename, sql in QUERIES.items():
            rows = conn.execute(sql).fetchall()
            path = DATA / filename
            if filename.endswith(".json"):
                path.write_text(json.dumps(rows, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
            else:
                fields = list(rows[0]) if rows else []
                with path.open("w", encoding="utf-8", newline="") as fh:
                    writer = csv.DictWriter(fh, fieldnames=fields)
                    writer.writeheader()
                    for row in rows:
                        writer.writerow({k: json_cell(v) if isinstance(v, (dict, list)) else v for k, v in row.items()})
            payload = path.read_bytes()
            manifest["files"][filename] = {"sha256": hashlib.sha256(payload).hexdigest(), "bytes": len(payload)}
            manifest["row_counts"][filename] = len(rows)
        before = conn.execute(QUERIES["analysis_counts.csv"]).fetchone()
        manifest["counts_before"] = before
    manifest["finished_at"] = datetime.now(timezone.utc).isoformat()
    (DATA / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(manifest["row_counts"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

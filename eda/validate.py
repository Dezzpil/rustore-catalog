"""Validate the executed notebook and confirm that the live DB counters did not change."""
from pathlib import Path
import csv
import hashlib
import json
import re

import nbformat
import psycopg
from psycopg.rows import dict_row

from analysis_core import CORRIDOR_MAX, CORRIDOR_MIN, HARD_BRANDS, MAX_PACKAGE_MIB, MIN_RATING_VOTES, MIB

ROOT = Path(__file__).resolve().parent
EXPECTED = {"games": 10664, "gap_candidates": 767, "gap_links": 197, "analysis_drafts": 705, "crawl_runs": 8}


def main():
    notebook = nbformat.read(ROOT / "rustore_eda.ipynb", as_version=4)
    code_cells = [cell for cell in notebook.cells if cell.cell_type == "code"]
    errors = [i for i, cell in enumerate(notebook.cells) if any(o.output_type == "error" for o in cell.get("outputs", []))]
    no_output = [i for i, cell in enumerate(notebook.cells) if cell.cell_type == "code" and not cell.get("outputs")]
    assert not errors, errors
    assert not no_output, no_output
    assert len(list((ROOT / "figures").glob("0*.png"))) == 7
    excluded_rows = list(csv.DictReader((ROOT / "out" / "excluded.csv").open(encoding="utf-8")))
    assert len(excluded_rows) == 85
    candidate_rows = list(csv.DictReader((ROOT / "out" / "candidates.csv").open(encoding="utf-8")))
    assert len(candidate_rows) == 12
    candidate_packages = {row["package_name"] for row in candidate_rows}
    for row in candidate_rows:
        assert CORRIDOR_MIN <= float(row["monthly_downloads"]) <= CORRIDOR_MAX
        assert float(row["rating_votes"]) >= MIN_RATING_VOTES
        assert float(row["file_size"]) < MAX_PACKAGE_MIB * MIB
        assert row["age_rating"] != "18+"
        brand_text = f"{row['name']} {row['package_name']} {row['short_description']}"
        assert not any(re.search(pattern, brand_text, re.I) for pattern in HARD_BRANDS.values())
    gp_summary = list(csv.DictReader((ROOT / "out" / "gp_summary.csv").open(encoding="utf-8")))
    assert len(gp_summary) == 12
    assert {row["package_name"] for row in gp_summary} == candidate_packages
    assert sum(int(row["card_failures"]) for row in gp_summary) == 0
    assert sum(int(row["search_failures"]) for row in gp_summary) == 0
    gp_hits = list(csv.DictReader((ROOT / "out" / "gp_hits.csv").open(encoding="utf-8")))
    assert {row["package_name"] for row in gp_hits} == candidate_packages
    assert len(gp_hits) == sum(int(row["unique_similar_games"]) for row in gp_summary)
    gp_manifest = json.loads((ROOT / "data" / "gp" / "manifest.json").read_text(encoding="utf-8"))
    assert set(gp_manifest["candidates"]) == candidate_packages
    for package in candidate_packages:
        package_dir = ROOT / "data" / "gp" / package
        manifest = json.loads((package_dir / "manifest.json").read_text(encoding="utf-8"))
        for group in ("searches", "cards"):
            for entry in manifest[group].values():
                payload = (package_dir / entry["file"]).read_bytes()
                assert hashlib.sha256(payload).hexdigest() == entry["sha256"]
    visual_rows = list(csv.DictReader((ROOT / "out" / "visual_notes.csv").open(encoding="utf-8")))
    assert len(visual_rows) == 12
    assert {row["package_name"] for row in visual_rows} == candidate_packages
    visual_manifest = json.loads((ROOT / "data" / "visual" / "manifest.json").read_text(encoding="utf-8"))
    assert not visual_manifest["failures"]
    screenshot_counts = {
        package["package_name"]: len(package["screenshots"])
        for package in visual_manifest["packages"]
    }
    assert set(screenshot_counts) == candidate_packages
    for row in visual_rows:
        ordinals = {int(value) for value in row["evidence_ordinals"].split(";")}
        assert ordinals and ordinals <= set(range(1, screenshot_counts[row["package_name"]] + 1))
    for path in (ROOT / "analysis_core.py", ROOT / "extract_snapshot.py", ROOT / "build_notebook.py", ROOT / "build_report.py", ROOT / "verify_report.py"):
        assert not re.search(r"(?:^|;)\s*(?:INSERT|UPDATE|DELETE|CREATE|ALTER|DROP)\b", path.read_text(encoding="utf-8"), re.I | re.M), path
    report = ROOT / "out" / "rustore_eda_report.html"
    assert 0 < report.stat().st_size <= 4 * 1024**2
    report_validation = json.loads((ROOT / "out" / "report_validation.json").read_text(encoding="utf-8"))
    assert report_validation["status"] == "PASS"
    assert report_validation["metrics"]["images"] == sum(screenshot_counts.values())
    assert report_validation["metrics"]["images"] > 0
    assert report_validation["metrics"]["excludedRows"] == len(excluded_rows)
    assert not report_validation["external_requests"]
    assert not report_validation["console_errors"]
    with psycopg.connect("postgresql://rustore:rustore@localhost:5433/rustore", row_factory=dict_row) as conn:
        conn.execute("SET default_transaction_read_only = on")
        row = conn.execute("""SELECT (SELECT count(*) FROM games) AS games,
          (SELECT count(*) FROM gap_candidates) AS gap_candidates,
          (SELECT count(*) FROM gap_links) AS gap_links,
          (SELECT count(*) FROM analysis_drafts) AS analysis_drafts,
          (SELECT count(*) FROM crawl_runs) AS crawl_runs""").fetchone()
    assert dict(row) == EXPECTED, dict(row)
    result = {"notebook_cells": len(notebook.cells), "executed_code_cells": len(code_cells),
              "errors": errors, "code_cells_without_output": no_output, "live_counts_unchanged": dict(row),
              "report": {"bytes": report.stat().st_size, "status": report_validation["status"], "responsive_widths": sorted(map(int, report_validation["responsive"]))}}
    (ROOT / "out" / "validation.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

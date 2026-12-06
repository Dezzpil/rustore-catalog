"""Download and cache the RuStore storefront screenshots for Stage 1 visual EDA.

Only local CSV/JSON/PNG files inside eda/ are used. No database, phone, or
analysis/ access. Run from any directory with the project interpreter:

    .venv/bin/python eda/download_visuals.py

The inner RuStore CDN URL (after ``/plain/``) has its trailing ``@webp``
removed so the original image is fetched rather than the thumbnail proxy.
Saved files are always PNG; landscape images are downscaled to <=1400 px wide.
Successful files are cached by source URL and SHA-256, so a repeat run makes
no network requests for already valid screenshots.

DISCLAIMER: Storefront screenshots cannot prove game feel, performance,
session length, retention, real ad frequency, or whether a game is a reskin.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from PIL import Image

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
OUT = ROOT / "out"
VISUAL = DATA / "visual"
CANDIDATES = OUT / "candidates.csv"
GAMES = DATA / "games.csv"
MANIFEST = VISUAL / "manifest.json"
MAX_SCREENSHOTS = 5
MAX_LANDSCAPE_WIDTH = 1400
TIMEOUT = httpx.Timeout(45.0, connect=15.0)
DISCLAIMER = (
    "Storefront screenshots cannot prove game feel, performance, session length, "
    "retention, real ad frequency, or whether a game is a reskin. Visible UI is "
    "evidence of storefront presentation only, not of live gameplay frequency."
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def original_url(proxy_url: str) -> str:
    """Extract the inner URL and strip only its terminal @webp suffix."""
    inner = proxy_url.split("/plain/", 1)[-1]
    if not inner.endswith("@webp"):
        raise ValueError("screenshot inner URL does not end in @webp")
    original = inner[:-len("@webp")]
    parsed = urlsplit(original)
    if parsed.scheme != "https" or parsed.hostname != "static.rustore.ru":
        raise ValueError(f"unexpected screenshot host: {parsed.hostname!r}")
    return original


def screenshot_entries(value: str | None) -> list[dict[str, Any]]:
    entries = json.loads(value) if value else []
    if not isinstance(entries, list):
        raise ValueError("screenshots JSON is not a list")
    return entries[:MAX_SCREENSHOTS]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def cached_screenshot(path: Path, previous: dict[str, Any] | None, source_url: str) -> bool:
    """Reuse a file only when its identity, digest, and dimensions still match."""
    if not path.is_file() or not previous or previous.get("source_url") != source_url:
        return False
    if previous.get("sha256") != sha256_file(path):
        return False
    try:
        with Image.open(path) as image:
            image.verify()
        with Image.open(path) as image:
            width, height = image.size
            if image.format != "PNG":
                return False
    except (OSError, SyntaxError):
        return False
    return previous.get("dimensions") == [width, height]


def save_png(content: bytes, destination: Path) -> tuple[list[int]]:
    with Image.open(io.BytesIO(content)) as image:
        image.load()
        width, height = image.size
        if width > height:
            target_width = min(width, MAX_LANDSCAPE_WIDTH)
            if target_width < width:
                image = image.resize(
                    (target_width, max(1, round(height * target_width / width))),
                    Image.Resampling.LANCZOS,
                )
        else:
            # Portrait images keep their original size.
            pass
        if image.mode not in ("RGB", "RGBA"):
            image = image.convert("RGB")
        dimensions = list(image.size)
        temporary = destination.with_suffix(".png.tmp")
        image.save(temporary, format="PNG", optimize=True)
        os.replace(temporary, destination)
        return dimensions


def load_inputs() -> tuple[list[dict[str, str]], dict[str, dict[str, str]]]:
    with CANDIDATES.open(encoding="utf-8", newline="") as handle:
        candidates = list(csv.DictReader(handle))
    packages = [row["package_name"] for row in candidates]
    if len(packages) != 12 or len(set(packages)) != 12:
        raise ValueError("expected exactly 12 unique candidates in candidates.csv")
    wanted = set(packages)
    games: dict[str, dict[str, str]] = {}
    with GAMES.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            if row["package_name"] in wanted:
                games[row["package_name"]] = row
    missing = wanted - games.keys()
    if missing:
        raise ValueError(f"candidate screenshot rows missing from games.csv: {sorted(missing)}")
    return candidates, games


def main() -> int:
    print(DISCLAIMER, flush=True)
    candidates, games = load_inputs()
    VISUAL.mkdir(parents=True, exist_ok=True)
    previous_manifest = read_json(MANIFEST, {})
    previous_by_path = {
        entry.get("path"): entry
        for package in previous_manifest.get("packages", [])
        for entry in package.get("screenshots", [])
    }
    package_manifests: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    downloaded = cached_count = 0

    with httpx.Client(
        timeout=TIMEOUT,
        follow_redirects=True,
        headers={"User-Agent": "rustore-eda-visual/1.0 (local screenshot research)"},
    ) as client:
        for candidate in candidates:
            package = candidate["package_name"]
            package_dir = VISUAL / package
            package_dir.mkdir(parents=True, exist_ok=True)
            entries = screenshot_entries(games[package].get("screenshots"))
            result: dict[str, Any] = {
                "package_name": package,
                "name": candidate["name"],
                "screenshots": [],
            }
            print(f"[{package}] {candidate['name']}: {len(entries)} screenshot(s)", flush=True)
            for file_ordinal, entry in enumerate(entries, start=1):
                relative_path = f"{package}/{file_ordinal:02d}.png"
                destination = VISUAL / relative_path
                record: dict[str, Any] = {
                    "path": relative_path,
                    "ordinal": file_ordinal,
                    "source_ordinal": entry.get("ordinal"),
                    "proxy_url": entry["url"],
                }
                try:
                    source_url = original_url(entry["url"])
                    record["source_url"] = source_url
                    if cached_screenshot(destination, previous_by_path.get(relative_path), source_url):
                        cached = previous_by_path[relative_path]
                        record.update({
                            "orientation": cached["orientation"],
                            "sha256": cached["sha256"],
                            "dimensions": cached["dimensions"],
                            "width": cached["dimensions"][0],
                            "height": cached["dimensions"][1],
                            "fetched_at": cached["fetched_at"],
                            "cache_hit": True,
                        })
                        cached_count += 1
                    else:
                        response = client.get(source_url)
                        response.raise_for_status()
                        content_type = response.headers.get("content-type", "").split(";", 1)[0]
                        if not content_type.startswith("image/"):
                            raise ValueError(f"non-image response: {content_type!r}")
                        dimensions = save_png(response.content, destination)
                        with Image.open(destination) as saved:
                            actual_orientation = "LANDSCAPE" if saved.width > saved.height else "PORTRAIT"
                        declared = str(entry.get("orientation", "")).upper()
                        if declared and declared != actual_orientation:
                            raise ValueError(
                                f"orientation mismatch: declared {declared}, pixels {actual_orientation}"
                            )
                        record.update({
                            "orientation": actual_orientation,
                            "sha256": sha256_file(destination),
                            "dimensions": dimensions,
                            "width": dimensions[0],
                            "height": dimensions[1],
                            "fetched_at": utc_now(),
                            "cache_hit": False,
                        })
                        downloaded += 1
                except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError) as exc:
                    record["error"] = f"{type(exc).__name__}: {exc}"
                    record["failed_at"] = utc_now()
                    failure = {
                        "package_name": package,
                        "name": candidate["name"],
                        "ordinal": file_ordinal,
                        "source_url": record.get("source_url"),
                        "proxy_url": record.get("proxy_url"),
                        "error": record["error"],
                    }
                    failures.append(failure)
                    print(f"  FAILED {file_ordinal:02d}: {record['error']}", file=sys.stderr, flush=True)
                result["screenshots"].append(record)
            package_manifests.append(result)

    manifest = {
        "schema_version": 1,
        "generated_at": utc_now(),
        "disclaimer": DISCLAIMER,
        "max_screenshots_per_candidate": MAX_SCREENSHOTS,
        "max_landscape_width": MAX_LANDSCAPE_WIDTH,
        "candidate_count": len(candidates),
        "downloaded_this_run": downloaded,
        "cache_hits_this_run": cached_count,
        "failures": failures,
        "packages": package_manifests,
    }
    temporary = MANIFEST.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, MANIFEST)
    successful = downloaded + cached_count
    print(f"Saved {successful} screenshots ({downloaded} downloaded, {cached_count} cached); "
          f"{len(failures)} failure(s).", flush=True)
    print(f"Images: {VISUAL}", flush=True)
    print(f"Manifest: {MANIFEST}", flush=True)
    for failure in failures:
        print(f"FAILED {failure['package_name']} #{failure['ordinal']}: {failure['error']}", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())

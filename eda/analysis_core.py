"""Reusable, side-effect-free calculations for the RuStore EDA."""
from __future__ import annotations

import json
import re
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
OUT = ROOT / "out"
MIB = 1024**2
CORRIDOR_MIN = 10_000
CORRIDOR_MAX = 100_000
MIN_RATING_VOTES = 20
MAX_PACKAGE_MIB = 150

HARD_BRANDS = {
    "toca": r"\bтока\b|\btoca\b",
    "minecraft": r"\bмайнкрафт\b|\bminecraft\b",
    "roblox": r"\bроблокс\b|\broblox\b",
    "tetris": r"\bтетрис\b|\btetris\b",
    "block_blast": r"\bblock\s*blast\b|\bблок\s*бласт\b",
    "paper_io": r"\bpaper[.\s_-]*io\b",
    "mario": r"\bмарио\b|\bmario\b",
    "poppy_playtime": r"\bpoppy\b|\bпоппи\b",
    "among_us": r"\bamong\s*us\b|\bамонг\s*ас\b",
    "brawl_stars": r"\bbrawl\s*stars\b|\bбравл\s*старс\b",
    "granny": r"\bgranny\b|\bбабушка\b",
    "subway_surfers": r"\bsubway\s*surfers\b",
    "stickman": r"\bstickman\b|\bстикмен\b",
    "standoff": r"\bстэндофф\b|\bstandoff\b",
    "pubg": r"\bpubg\b|\bпабг\b",
    "talking_tom": r"\btalking\s*tom\b",
    "geometry_dash": r"\bgeometry\s*dash|\bгеометр\w*\s*(?:тире|волна|куб)\b",
    "red_ball": r"\bred\s*ball\s*4\b",
    "baby_in_yellow": r"\bbaby\s*in\s*yellow\b|\bребёнок\s*в\s*жёлтом\b",
    "fnaf": r"\bfive\s*nights\b|\bфнаф\b|\bфредди\b",
}
MOD_RE = re.compile(r"\bмод(?:ы|ов)?\b|\bвзлом(?:анн\w*|ы|щик\w*)?\b|много\s+денег|бессмерт|все\s+открыт|\bчит(?:ы|ов)?\b", re.I)
SEO_RE = re.compile(r"без\s+интернет|бесплатн|оффлайн\s+игр|игры\s+20\d\d", re.I)
BROAD_TAGS = {
    "Офлайн", "Однопользовательская игра", "Интеллектуальные игры", "Логическая игра",
    "Гиперказуальная игра", "Обучающие", "Соревновательная",
}
# Ошибочный тег «Шахматы» не должен задавать срез для игры про крестики-нолики.
TITLE_TAG_OVERRIDES = {"крестики-нолики": "Крестики-нолики"}
SHORTLIST_EXCLUDED = {
    "ru.yandex.games",
    "playme.find.your.love.dating.sim",
    "com.jfjf.fjf",
    "com.dendyplus",
    "com.retro.garage",
    "ru.projectfirst.leo.cars2.rs",
    "com.example.helloandroid",
    "com.topmobgames.TrafficCopSimulator3D",
    "com.animedressupgames.chibi",
    "com.musordrop.game",
}


def load_games() -> pd.DataFrame:
    games = pd.read_csv(DATA / "games.csv", low_memory=False)
    for col in ("screenshots", "device_types", "markings", "aggregator_info"):
        games[col] = games[col].apply(lambda x: json.loads(x) if isinstance(x, str) and x else None)
    for col in ("monthly_downloads", "rating_votes", "file_size", "downloads_min", "downloads_max", "weekly_downloads"):
        games[col] = pd.to_numeric(games[col], errors="coerce")
    for col in ("app_updated_at", "first_seen_at", "detail_fetched_at"):
        games[col] = pd.to_datetime(games[col], utc=True, errors="coerce")
    return games


def load_tags() -> pd.DataFrame:
    tags = pd.read_csv(DATA / "tags.csv")
    links = pd.read_csv(DATA / "game_tags.csv")
    return links.merge(tags, left_on="tag_id", right_on="id")


def add_tags(games: pd.DataFrame, tag_links: pd.DataFrame) -> pd.DataFrame:
    games = games.copy()
    mapping = tag_links.groupby("package_name")["label"].apply(list)
    games["tags"] = games["package_name"].map(mapping)
    games["tags"] = games["tags"].apply(lambda x: x if isinstance(x, list) else [])
    return games


def apply_rules(games: pd.DataFrame) -> pd.DataFrame:
    corridor = games[games["monthly_downloads"].between(CORRIDOR_MIN, CORRIDOR_MAX)].copy()
    excluded = []
    remaining = corridor.copy()
    for i, row in corridor.iterrows():
        title, package = str(row["name"]), str(row["package_name"])
        rule = token = None
        if row["age_rating"] == "18+":
            rule, token = "R1_AGE", "18+"
        elif row["aggregator_info"]:
            rule, token = "R2_AGG", json.loads(row["aggregator_info"]).get("source", "aggregator") if isinstance(row["aggregator_info"], str) else row["aggregator_info"].get("source", "aggregator")
        elif MOD_RE.search(title):
            rule, token = "R3_MOD", MOD_RE.search(title).group(0)
        elif SEO_RE.search(title):
            rule, token = "R4_SEO", SEO_RE.search(title).group(0)
        else:
            for brand, pattern in HARD_BRANDS.items():
                match = re.search(pattern, title + " " + package + " " + str(row["short_description"]), re.I)
                if match:
                    rule, token = "R5_BRAND", brand + ":" + match.group(0)
                    break
        if rule:
            excluded.append({"package_name": row["package_name"], "name": row["name"], "company_name": row["company_name"],
                             "monthly_downloads": row["monthly_downloads"], "rule": rule, "matched_token": token})
            remaining = remaining[remaining.index != i]
    publisher_counts = games["company_name"].value_counts()
    remaining["publisher_titles"] = remaining["company_name"].map(publisher_counts).fillna(0).astype(int)
    remaining["incumbent_machine"] = remaining["publisher_titles"] >= 20
    remaining["tv"] = remaining["device_types"].apply(lambda x: isinstance(x, list) and any("TV" in str(v).upper() for v in x))
    return corridor, remaining.sort_values("monthly_downloads", ascending=False), pd.DataFrame(excluded).sort_values("monthly_downloads", ascending=False)


def niche_table(games: pd.DataFrame, tag_links: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for tag, group in tag_links.groupby("label"):
        ids = set(group["package_name"])
        subset = games[games["package_name"].isin(ids)]
        rows.append({"tag": tag, "games": len(ids), "median_monthly": subset["monthly_downloads"].median(),
                     "p90_monthly": subset["monthly_downloads"].quantile(.9), "corridor": int(subset["monthly_downloads"].between(CORRIDOR_MIN, CORRIDOR_MAX).sum()),
                     "corridor_median": subset.loc[subset["monthly_downloads"].between(CORRIDOR_MIN, CORRIDOR_MAX), "monthly_downloads"].median()})
    return pd.DataFrame(rows).sort_values(["corridor", "median_monthly"], ascending=False)


def choose_candidates(games: pd.DataFrame, clean: pd.DataFrame, tag_links: pd.DataFrame, n: int = 12) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Deliberate proof-first shortlist; no composite score is calculated."""
    eligible = clean[(clean["rating_votes"] >= MIN_RATING_VOTES) & (clean["file_size"] < MAX_PACKAGE_MIB * MIB) & ~clean["package_name"].isin(SHORTLIST_EXCLUDED)].copy()
    frequency = tag_links.groupby("label")["package_name"].nunique().to_dict()
    rows = []
    for _, row in eligible.iterrows():
        specific = [t for t in row["tags"] if t not in BROAD_TAGS]
        anchor = min(specific, key=lambda t: frequency.get(t, 10**9)) if specific else row["main_category"]
        title_tag = next((tag for token, tag in TITLE_TAG_OVERRIDES.items() if token in str(row["name"]).casefold()), None)
        if title_tag:
            anchor = title_tag
        cluster = tag_links[tag_links["label"] == anchor]
        ids = set(cluster["package_name"])
        sample = games[games["package_name"].isin(ids)]
        corridor_sample = sample[sample["monthly_downloads"].between(CORRIDOR_MIN, CORRIDOR_MAX)]
        corridor_median = corridor_sample["monthly_downloads"].median()
        rows.append({**row.to_dict(), "anchor_tag": anchor,
                     "niche_games": len(ids), "niche_corridor": len(corridor_sample),
                     "niche_median_monthly": sample["monthly_downloads"].median(),
                     "niche_corridor_median": corridor_median,
                     "gap_screen_pass": bool(len(corridor_sample) <= 25 and corridor_median >= CORRIDOR_MIN)})
    ranked = pd.DataFrame(rows).sort_values(["rating_votes", "monthly_downloads"], ascending=False)
    selected, tag_counts, publisher_counts = [], {}, {}
    for _, row in ranked.iterrows():
        if tag_counts.get(row["anchor_tag"], 0) >= 3 or publisher_counts.get(row["company_name"], 0) >= 2:
            continue
        selected.append(row)
        tag_counts[row["anchor_tag"]] = tag_counts.get(row["anchor_tag"], 0) + 1
        publisher_counts[row["company_name"]] = publisher_counts.get(row["company_name"], 0) + 1
        if len(selected) == n:
            break
    return pd.DataFrame(selected), ranked


def bh_adjust(pvalues: np.ndarray) -> np.ndarray:
    p = np.asarray(pvalues, dtype=float)
    order = np.argsort(p)
    ranked = p[order] * len(p) / np.arange(1, len(p) + 1)
    adjusted = np.minimum.accumulate(ranked[::-1])[::-1]
    result = np.empty_like(adjusted)
    result[order] = np.minimum(adjusted, 1)
    return result

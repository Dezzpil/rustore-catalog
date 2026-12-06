"""Ведомость пар и метрики калибровки этапа 5.

Эталон ставит человек: `labels-draft.json` — черновик, `labels.json` — подтверждённый
эталон. Метрики считаются только по подтверждённому; черновик в расчёт не входит.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from rustore_catalog import db

HERE = Path(__file__).resolve().parent

CASE_LABELS = {
    "same_package_two_stores": "Один пакет в двух магазинах",
    "same_package_other_title": "Тот же пакет, другое название",
    "same_title_different_game": "Одинаковое название, разные игры",
    "other_regional_build": "Другая региональная сборка",
    "aggregator_card": "Агрегаторная карточка",
    "several_matches": "Несколько соответствий",
    "thematic_only": "Только тематически похожая игра",
    "in_rustore_not_local": "Есть в RuStore, нет в локальной БД",
    "manual_known_analog": "Известный аналог, найденный вручную",
}

VERDICT_LABELS = {
    "same_game": "та же игра",
    "different_game": "другая игра",
    "regional_build": "та же игра, другая сборка",
    "needs_human": "нужен человек",
    "direct_analog": "прямой аналог",
    "not_analog": "не аналог",
    "unmeasured": "не измерено",
}


def _read(name: str, default=None):
    path = HERE / name
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def load_pairs() -> list[dict]:
    pairs: list[dict] = []
    for path in sorted(HERE.glob("pairs-run*.json")):
        pairs.extend(json.loads(path.read_text(encoding="utf-8"))["pairs"])
    manual = _read("manual-pairs.json", {"pairs": []})
    pairs.extend(manual.get("pairs", []))
    return pairs


def _labels(name: str) -> dict:
    return (_read(name, {"pairs": {}}) or {}).get("pairs", {})


def _gp_line(gp: dict) -> str:
    parts = [gp.get("title") or "—", gp.get("developer") or "—"]
    tail = [gp.get("genre"), gp.get("installs_text")]
    return " · ".join([p for p in parts + [str(t) for t in tail if t] if p])


def _rs_line(rs: dict) -> str:
    parts = [rs.get("app_name") or "—", rs.get("company_name") or "—", rs.get("package_name") or "—"]
    flags = []
    if rs.get("aggregator_source"):
        flags.append(f"агрегатор: {rs['aggregator_source']}")
    if rs.get("unavailable_location"):
        flags.append(f"недоступно: {rs['unavailable_location']}")
    flags.append("в локальной БД" if rs.get("in_local_catalog") else "нет в локальной БД")
    return " · ".join(parts + flags)


def _pipeline_line(pair: dict) -> str:
    p = pair.get("pipeline") or {}
    if pair.get("origin") == "auto_proposal":
        bits = [f"связь {p.get('relation')}", f"уверенность {p.get('confidence')}",
                f"состояние {p.get('effective_state')}"]
        for check in p.get("checks", []):
            bits.append(f"проверка {check.get('check')}" + (f" по запросу «{check['query']}»" if check.get("query") else ""))
        if p.get("name_similarity") is not None:
            bits.append(f"название {p['name_similarity']}")
        if p.get("developer_similarity") is not None:
            bits.append(f"разработчик {p['developer_similarity']}")
        return "; ".join(str(b) for b in bits if b)
    if p.get("reason"):
        return f"отклонено: {p['reason']}"
    return "ручная пара, автоматикой не предлагалась"


def traits(pair: dict) -> list[str]:
    rs = pair.get("rs") or {}
    found = []
    if rs.get("aggregator_source"):
        found.append("агрегаторная карточка")
    if not rs.get("in_local_catalog"):
        found.append("есть в RuStore, нет в локальной БД")
    if rs.get("unavailable_location"):
        found.append("недоступно в регионе")
    return found


def several_matches(pairs: list[dict], labels: dict) -> dict:
    """Кандидаты, которым автоматика предложила несколько соответствий."""
    grouped: dict[tuple, list[dict]] = {}
    for pair in pairs:
        if pair.get("origin") != "auto_proposal":
            continue
        grouped.setdefault((pair["run_id"], pair["gp"].get("app_id")), []).append(pair)
    multi = {key: items for key, items in grouped.items() if len(items) >= 2}
    with_true = {key: items for key, items in multi.items()
                 if sum(1 for p in items if labels.get(p["pair_id"], {}).get("verdict")
                        in ("same_game", "regional_build")) >= 2}
    return {
        "candidates_with_several_proposals": len(multi),
        "max_proposals": max((len(items) for items in multi.values()), default=0),
        "with_two_or_more_true_matches": len(with_true),
        "ids": [f"r{run}:{app}" for run, app in sorted(multi)],
    }


def rechecks() -> dict:
    """Ручная перепроверка кандидатов, которым автоматика сказала «не найдено»."""
    data = _read("manual-pairs.json", {"pairs": [], "rechecks": []}) or {}
    items = data.get("rechecks", [])
    return {
        "candidates": len(items),
        "confirmed_not_found": sum(1 for i in items if i.get("verdict") == "not_found"),
        "disputed": [i["app_id"] for i in items if i.get("verdict") == "disputed"],
        "items": items,
    }


def manual_analogs(conn) -> list[dict]:
    """Аналоги, найденные человеком по механике: были ли они в выдаче автоматики."""
    data = _read("manual-pairs.json", {"analogs": []}) or {}
    items = []
    for item in data.get("analogs", []):
        surfaced = surfaced_by_pipeline(conn, item["run_id"], item["app_id"], item["package"])
        items.append({**item, "in_pipeline_search": surfaced["in_search_results"],
                      "proposed_by_pipeline": surfaced["proposed"]})
    return items


def coverage(pairs: list[dict], labels: dict) -> dict:
    cases = {case: 0 for case in CASE_LABELS}
    for pair in pairs:
        case = labels.get(pair["pair_id"], {}).get("case")
        if case in cases:
            cases[case] += 1
    marks = {name: 0 for name in ("агрегаторная карточка", "есть в RuStore, нет в локальной БД",
                                  "недоступно в регионе")}
    for pair in pairs:
        for name in traits(pair):
            marks[name] += 1
    return {"cases": cases, "traits": marks}


def cmd_worksheet(args) -> int:
    pairs = load_pairs()
    labels = _labels(args.labels)
    cover = coverage(pairs, labels)
    lines = ["# Ведомость пар калибровки (этап 5)", "",
             f"Пар: {len(pairs)}. Черновик разметки: `{args.labels}`.", "",
             "Колонка «Черновик» — моё предположение, его нужно подтвердить или исправить.",
             "Колонка «Эталон» заполняет владелец; метрики считаются только по ней.", "",
             "## Покрытие типов случаев", "",
             "| Тип случая | Пар |", "|---|---|"]
    lines += [f"| {CASE_LABELS[case]} | {count} |" for case, count in cover["cases"].items()]
    lines += ["", "Признаки, посчитанные по карточкам RuStore (не разметка):", ""]
    lines += [f"- {name}: {count}" for name, count in cover["traits"].items()]
    multi = several_matches(pairs, labels)
    lines += ["", "## Несколько соответствий", "",
              f"Кандидатов с двумя и более предложениями автоматики: {multi['candidates_with_several_proposals']} "
              f"(максимум {multi['max_proposals']}). Из них с двумя и более верными совпадениями: "
              f"{multi['with_two_or_more_true_matches']}."]
    check = rechecks()
    if check["items"]:
        lines += ["", "## Ручная перепроверка кандидатов «не найдено»", "",
                  "| Кандидат | Запросы | Карточек в выдаче | Вывод |", "|---|---|---|---|"]
        lines += [f"| `{i['app_id']}` (run {i['run_id']}) | {'; '.join(i['queries'])} | {i['hits']} | {i['note']} |"
                  for i in check["items"]]
    conn = db.connect()
    try:
        analogs = manual_analogs(conn)
    finally:
        conn.close()
    if analogs:
        lines += ["", "## Ручные аналоги, найденные по механике", "",
                  "| Кандидат Google Play | Аналог RuStore | Основание | Был в выдаче автоматики | Эталон |",
                  "|---|---|---|---|---|"]
        lines += [f"| `{a['app_id']}` — {a['gp_title']} | {a['app_name']} · {a['company_name']} · `{a['package']}` | "
                  f"{a['basis']} | {'да' if a['in_pipeline_search'] else 'нет'} | |" for a in analogs]
    lines += ["", "## Пары", ""]
    lines += ["| № | Пара | Google Play | RuStore | Что сделала автоматика | Черновик | Основание | Эталон |",
              "|---|---|---|---|---|---|---|---|"]
    for index, pair in enumerate(pairs, start=1):
        label = labels.get(pair["pair_id"], {})
        draft = VERDICT_LABELS.get(label.get("verdict", ""), "—")
        case = CASE_LABELS.get(label.get("case", ""), label.get("case", "—"))
        lines.append(
            f"| {index} | `{pair['pair_id']}` | {_gp_line(pair['gp'])} | {_rs_line(pair['rs'])} | "
            f"{_pipeline_line(pair)} | {draft} ({case}) | {label.get('basis', '—')} | |")
    lines += ["", "## Состояния проверки", ""]
    seen = set()
    for pair in pairs:
        key = (pair["run_id"], pair["gp"].get("app_id"))
        if key in seen:
            continue
        seen.add(key)
        unknowns = "; ".join(pair.get("unknowns") or []) or "—"
        lines.append(f"- `{pair['gp'].get('app_id')}` (run {pair['run_id']}): "
                     f"отсутствие `{pair.get('absence_state')}`; неизвестно: {unknowns}")
    path = HERE / "pairs.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"pairs": len(pairs), "out": str(path)}, ensure_ascii=False))
    return 0


def surfaced_by_pipeline(conn, run_id: int, app_id: str, package: str) -> dict:
    """Был ли пакет в выдаче автоматической проверки этого кандидата."""
    row = conn.execute(
        "SELECT result FROM gap_tasks WHERE run_id = %(run)s AND kind = 'compute' AND key = %(key)s",
        {"run": run_id, "key": f"match:{app_id}"},
    ).fetchone()
    journal = (row or {}).get("result") or {}
    proposed = any(a.get("package_name") == package for a in journal.get("accepted", []))
    in_results = proposed or any(r.get("package_name") == package for r in journal.get("rejected", []))
    return {"proposed": proposed, "in_search_results": in_results,
            "absence_state": journal.get("absence_state")}


def cmd_metrics(args) -> int:
    pairs = load_pairs()
    labels = _labels(args.labels)
    conn = db.connect()
    try:
        for pair in pairs:
            if pair.get("origin") == "manual" and pair["gp"].get("app_id"):
                pair["pipeline"] = {"surfaced": surfaced_by_pipeline(
                    conn, pair["run_id"], pair["gp"]["app_id"], pair["rs"]["package_name"])}
        analogs = manual_analogs(conn)
    finally:
        conn.close()

    labeled = [p for p in pairs if p["pair_id"] in labels]
    unlabeled = [p["pair_id"] for p in pairs if p["pair_id"] not in labels]

    proposals = [p for p in labeled if p["origin"] == "auto_proposal"]
    true_proposals = [p for p in proposals if labels[p["pair_id"]]["verdict"] in ("same_game", "regional_build")]

    def bucket_by(key) -> dict[str, dict]:
        buckets: dict[str, dict] = {}
        for pair in proposals:
            bucket = buckets.setdefault(key(pair), {"proposed": 0, "correct": 0})
            bucket["proposed"] += 1
            if labels[pair["pair_id"]]["verdict"] in ("same_game", "regional_build"):
                bucket["correct"] += 1
        return buckets

    by_case = bucket_by(lambda p: labels[p["pair_id"]].get("case", "—"))
    by_relation = bucket_by(lambda p: p["pipeline"].get("relation") or "—")

    rejected = [p for p in labeled if p["origin"] == "auto_rejected"]
    manual = [p for p in labeled if p["origin"] == "manual"]
    manual_same = [p for p in manual if labels[p["pair_id"]]["verdict"] in ("same_game", "regional_build")]
    missed = [p for p in manual_same if not p["pipeline"].get("surfaced", {}).get("proposed")]

    direct = [a for a in analogs if a.get("verdict") == "direct_analog"]
    analog_hits = [a for a in direct if a["in_pipeline_search"]]

    needs_human = [p for p in labeled if labels[p["pair_id"]]["verdict"] == "needs_human"]

    def share(part: int, whole: int) -> float | None:
        return round(part / whole, 4) if whole else None

    metrics = {
        "pairs_total": len(pairs),
        "pairs_labeled": len(labeled),
        "pairs_unlabeled": unlabeled,
        "proposals": {
            "count": len(proposals),
            "correct": len(true_proposals),
            "precision": share(len(true_proposals), len(proposals)),
            "by_case": by_case,
            "by_relation": by_relation,
        },
        "coverage": coverage(labeled, labels),
        "several_matches": several_matches(labeled, labels),
        "not_found_recheck": {k: v for k, v in rechecks().items() if k != "items"},
        "auto_rejected": {
            "count": len(rejected),
            "wrongly_rejected": [p["pair_id"] for p in rejected
                                 if labels[p["pair_id"]]["verdict"] in ("same_game", "regional_build")],
        },
        "manual_same_game": {
            "count": len(manual_same),
            "not_proposed": len(missed),
            "not_proposed_but_in_results": len([p for p in missed
                                                if p["pipeline"].get("surfaced", {}).get("in_search_results")]),
            "miss_ids": [p["pair_id"] for p in missed],
        },
        "analogs": {
            "count": len(direct),
            "surfaced_by_search": len(analog_hits),
            "recall": share(len(analog_hits), len(direct)),
            "missed": [f"{a['app_id']} → {a['package']}" for a in direct if not a["in_pipeline_search"]],
            "unmeasured": "классификация «прямой аналог» не калибруется: таксономия механик пуста",
        },
        "needs_human": {"count": len(needs_human), "share": share(len(needs_human), len(labeled))},
        "not_measured": [
            "точность на всём рынке: выборка — начало жанровых страниц Google Play, 8 жанров",
            "классификация аналогов: в таксономии механик 0 тегов",
            "малый набор: ноль ошибок на нём не гарантирует ноль ошибок на рынке",
        ],
    }
    (HERE / args.out).write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("worksheet", help="ведомость пар с черновиком разметки")
    w.add_argument("--labels", default="labels-draft.json")
    w.set_defaults(func=cmd_worksheet)
    m = sub.add_parser("metrics", help="метрики по подтверждённому эталону")
    m.add_argument("--labels", default="labels.json")
    m.add_argument("--out", default="metrics.json")
    m.set_defaults(func=cmd_metrics)
    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())

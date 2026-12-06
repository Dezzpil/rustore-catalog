"""Build the offline, mobile-first RuStore EDA report."""
from pathlib import Path
import base64
import csv
import hashlib
import html
import io
import json

import pandas as pd
from PIL import Image

from analysis_core import SHORTLIST_EXCLUDED

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
OUT = ROOT / "out"
VISUAL = DATA / "visual"
REPORT = OUT / "rustore_eda_report.html"

CSS = r"""
:root{color-scheme:dark;--bg:#15191d;--panel:#171a1f;--raised:#1d242c;--line:#232b33;--border:#313e47;--muted:#8c95a1;--text:#f0f5f6;--blue:#1e88fb;--green:#17c889;--amber:#e8a33d;--red:#f3444c;--space:16px}
*{box-sizing:border-box}html{scroll-behavior:smooth;scroll-padding-top:16px}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.5 system-ui,-apple-system,sans-serif;font-variant-numeric:tabular-nums}a{color:var(--blue);text-underline-offset:3px}a:hover{text-decoration-thickness:2px}main{max-width:1120px;margin:auto;padding:24px 16px 64px}header{padding:8px 0 24px;border-bottom:1px solid var(--border)}h1{font-size:clamp(28px,7vw,46px);line-height:1.05;letter-spacing:-.04em;margin:10px 0 16px;max-width:900px}h2{font-size:22px;line-height:1.2;letter-spacing:-.02em;margin:0 0 12px}h3{font-size:17px;line-height:1.25;margin:0 0 8px}h4{font-size:14px;margin:16px 0 6px}p{margin:8px 0}section{margin-top:16px;padding:18px 16px;background:var(--panel);border:1px solid var(--line);border-radius:8px;min-width:0}article{min-width:0}.eyebrow{font-size:11px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;color:var(--muted)}.lede{font-size:17px;line-height:1.45;color:#cbd4da;max-width:780px}.muted{color:var(--muted)}.notice{border-left:3px solid var(--blue);padding:4px 0 4px 14px;margin:16px 0}.warning{border-left-color:var(--amber)}.good{color:var(--green)}.warn{color:var(--amber)}.bad{color:#ff7b83}.toc{display:flex;flex-wrap:wrap;gap:8px;margin-top:18px}.toc a{display:inline-block;padding:6px 11px;border:1px solid var(--border);border-radius:8px;background:var(--raised);text-decoration:none;font-size:13px}.kpis{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin:16px 0}.kpi{padding:14px 12px;background:var(--raised);border:1px solid var(--line);border-radius:14px}.kpi b{display:block;font-size:clamp(23px,7vw,32px);line-height:1.1;letter-spacing:-.035em}.kpi span{display:block;margin-top:6px;color:var(--muted);font-size:12px}.grid2{display:grid;grid-template-columns:minmax(0,1fr);gap:12px}.card{padding:14px;background:var(--raised);border:1px solid var(--line);border-radius:8px}.card p:last-child{margin-bottom:0}.chart{margin:14px 0;padding:10px 8px;background:#12161a;border:1px solid var(--line);border-radius:8px;overflow:hidden}.chart svg{display:block;width:100%;height:auto}.chart figcaption{color:var(--muted);font-size:12px;padding:8px 6px 2px}.legend{display:flex;flex-wrap:wrap;gap:12px;color:var(--muted);font-size:12px;margin:8px 0}.dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:5px;background:var(--blue)}.facts{display:grid;gap:10px;margin:14px 0}.fact{padding:12px;border:1px solid var(--line);border-radius:8px;background:var(--raised)}.fact .num{font-size:21px;font-weight:650}.chip{display:inline-block;padding:2px 9px;border:1px solid var(--border);border-radius:9px;background:#222b34;color:#c6d0d8;font-size:12px;line-height:1.5}.chip.pass{border-color:rgba(23,200,137,.45);color:var(--green)}.chip.control{border-color:rgba(232,163,61,.45);color:var(--amber)}.chip.fact{color:var(--green)}.chip.hyp{color:var(--amber)}.controls{display:flex;flex-wrap:wrap;gap:8px;margin:14px 0}.controls button{font:inherit;font-size:13px;color:var(--text);background:var(--raised);border:1px solid var(--border);border-radius:8px;padding:7px 11px;cursor:pointer}.controls button[aria-pressed=true]{border-color:var(--blue);color:#8dc4ff}.controls button:hover{border-color:#617080}.candidate{border-color:var(--border)}.candidate[hidden]{display:none}.candidate-head{display:flex;gap:12px;align-items:flex-start;justify-content:space-between}.candidate-head h3{margin-bottom:4px}.role{flex:none}.metrics{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:1px;background:var(--line);border:1px solid var(--line);border-radius:8px;overflow:hidden;margin:14px 0}.metric{background:var(--raised);padding:10px}.metric b{display:block;font-size:17px}.metric span{display:block;color:var(--muted);font-size:11px;margin-top:2px}.shots{display:grid;grid-auto-flow:column;grid-auto-columns:min(72%,260px);gap:10px;overflow-x:auto;padding:2px 2px 12px;scroll-snap-type:x mandatory;scrollbar-color:var(--border) var(--raised)}.shot{scroll-snap-align:start;margin:0}.shot img{display:block;width:100%;height:300px;object-fit:contain;background:#0d1114;border:1px solid var(--line);border-radius:10px}.shot figcaption{font-size:11px;color:var(--muted);margin-top:5px}.shot figcaption a{font-size:11px}.notes{display:grid;gap:8px;margin:10px 0}.notes p{margin:0}.notes b{color:#d7e0e5}.package{font-family:ui-monospace,monospace;font-size:12px;overflow-wrap:anywhere}.table-wrap{overflow-x:auto;max-width:100%;margin:12px 0;border:1px solid var(--line);border-radius:8px}table{width:100%;border-collapse:collapse;text-align:left}caption{text-align:left;padding:10px;color:var(--muted)}th,td{padding:9px 10px;border-bottom:1px solid var(--line);vertical-align:top;overflow-wrap:anywhere}th{background:var(--raised);font-size:12px}tbody tr:last-child td{border-bottom:0}.wide{min-width:680px}.excluded{min-width:760px}.finding{border-top:1px solid var(--line);padding:14px 0}.finding:first-of-type{border-top:0}.finding dl{display:grid;grid-template-columns:minmax(0,1fr);gap:4px;margin:8px 0 0}.finding dt{color:var(--muted);font-size:11px;text-transform:uppercase;letter-spacing:.05em}.finding dd{margin:0 0 6px}.steps{counter-reset:step;list-style:none;padding:0;margin:14px 0}.steps li{counter-increment:step;position:relative;padding:0 0 16px 38px}.steps li:before{content:counter(step);position:absolute;left:0;top:0;width:26px;height:26px;display:grid;place-items:center;border:1px solid var(--border);border-radius:8px;background:var(--raised);color:#8dc4ff;font-weight:700}.questions li{margin:8px 0}details{margin-top:12px;border:1px solid var(--line);border-radius:8px;background:var(--raised)}summary{cursor:pointer;padding:12px;font-weight:600}details>div{padding:0 12px 12px}.footer{margin-top:24px;color:var(--muted);font-size:12px}.skip{position:absolute;left:-9999px}.skip:focus{left:16px;top:16px;z-index:10;background:var(--raised);padding:8px;border:1px solid var(--blue)}
@media(max-width:480px){.candidate-head{flex-direction:column;gap:8px}.role{align-self:flex-start}.shots{grid-auto-columns:82%}}
@media(min-width:640px){main{padding:32px 24px 80px}section{padding:24px}.kpis{grid-template-columns:repeat(4,minmax(0,1fr))}.grid2{grid-template-columns:repeat(2,minmax(0,1fr))}.metrics{grid-template-columns:repeat(4,minmax(0,1fr))}.shots{grid-auto-columns:min(46%,240px)}.finding dl{grid-template-columns:150px minmax(0,1fr);gap:4px 12px}.finding dd{margin:0}.chart{padding:14px}}
@media(min-width:900px){.shots{grid-auto-columns:min(31%,220px)}.shot img{height:340px}}
@media(prefers-reduced-motion:reduce){html{scroll-behavior:auto}}
"""

JS = r"""
(() => {
  const buttons = [...document.querySelectorAll('[data-filter]')];
  const cards = [...document.querySelectorAll('[data-candidate]')];
  const status = document.getElementById('candidate-count');
  function apply(filter) {
    let visible = 0;
    cards.forEach(card => {
      const show = filter === 'all' || card.dataset.role === filter || (filter === 'L1' && card.dataset.assets.startsWith('L1'));
      card.hidden = !show;
      if (show) visible++;
    });
    buttons.forEach(button => button.setAttribute('aria-pressed', String(button.dataset.filter === filter)));
    status.textContent = 'Показано: ' + visible + ' из ' + cards.length;
  }
  buttons.forEach(button => button.addEventListener('click', () => apply(button.dataset.filter)));
  apply('all');
})();
"""

RU_RULES = {
    "R1_AGE": "18+", "R2_AGG": "агрегатор", "R3_MOD": "мод/чит",
    "R4_SEO": "SEO", "R5_BRAND": "бренд",
}
MANUAL_SCREEN_REASONS = {
    "ru.yandex.games": "агрегатор более 10 000 игр",
    "playme.find.your.love.dating.sim": "симулятор свиданий, не игровая механика для первой игры",
    "com.jfjf.fjf": "копия Five Nights at Freddy’s с заменённым персонажем",
    "com.dendyplus": "компиляция 680 retro-игр",
    "com.retro.garage": "тяжёлый симулятор ремонта и тюнинга автомобилей",
    "com.example.helloandroid": "карточная MMORPG с сюжетом кланами PvP и PvE",
    "com.topmobgames.TrafficCopSimulator3D": "3D-симулятор с большим объёмом сцен и моделей",
    "com.animedressupgames.chibi": "одевалки гача и строительство города",
    "com.musordrop.game": "симулятор кейсов с отдельной экономикой",
    "ru.projectfirst.leo.cars2.rs": "много 3D-сцен машин и персонажей",
}


def esc(value):
    return html.escape(str(value), quote=True)


def read_csv(name):
    with (OUT / name).open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def num(value):
    if value is None or str(value).strip() == "":
        return "—"
    number = float(value)
    if number != number:
        return "—"
    return f"{int(number):,}".replace(",", " ")


def pct(value):
    return f"{float(value) * 100:.1f}%"


def svg_text(x, y, text, size=13, fill="#8c95a1", anchor="start", weight=400):
    return f'<text x="{x}" y="{y}" font-size="{size}" fill="{fill}" text-anchor="{anchor}" font-weight="{weight}" font-family="system-ui,sans-serif">{esc(text)}</text>'


def lorenz_svg(values):
    ordered = sorted(values)
    total = sum(ordered) or 1
    points = [(0, 0)]
    running = 0
    for index, value in enumerate(ordered, 1):
        running += value
        points.append((index / len(ordered) * 560, 240 - running / total * 200))
    path = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
    return f'''<svg viewBox="0 0 620 300" role="img" aria-labelledby="lorenz-title lorenz-desc">
<title id="lorenz-title">Кривая Лоренца месячных скачиваний</title><desc id="lorenz-desc">Топ один процент игр даёт 43,6 процента наблюдаемого спроса, топ пять процентов — 66,2 процента.</desc>
<rect width="620" height="300" fill="#12161a"/>
<path d="M55 40H585M55 140H585M55 240H585" stroke="#232b33"/>
<path d="M55 240L585 40" stroke="#8c95a1" stroke-dasharray="5 6"/>
<polyline points="{path}" fill="none" stroke="#1e88fb" stroke-width="3"/>
{svg_text(55, 20, 'Спрос сконцентрирован', 16, '#f0f5f6', weight=650)}
{svg_text(585, 274, 'Игр, % от меньшего спроса', 12, anchor='end')}
{svg_text(16, 244, '0%')}{svg_text(16, 144, '50%')}{svg_text(16, 44, '100%')}
{svg_text(55, 36, 'Наблюдаемые скачивания', 12, '#8dc4ff')}
</svg>'''


def coverage_svg(rows):
    height = 70 + len(rows) * 35
    parts = [f'<svg viewBox="0 0 620 {height}" role="img" aria-labelledby="coverage-title coverage-desc"><title id="coverage-title">Охват жанров каталога</title><desc id="coverage-desc">От 10 процентов головоломок до 92,5 процента словесных игр; это не перепись рынка.</desc><rect width="620" height="{height}" fill="#12161a"/>', svg_text(20, 28, "Охват — от 10% до 92%", 16, "#f0f5f6", weight=650)]
    for index, row in enumerate(rows):
        y = 55 + index * 35
        width = row["coverage_pct"] / 100 * 430
        parts += [svg_text(20, y + 16, row["label"], 13, "#f0f5f6"), f'<rect x="135" y="{y}" width="{width:.1f}" height="22" rx="4" fill="#1e88fb"/>', svg_text(575, y + 16, f'{row["coverage_pct"]:.1f}%', 13, "#f0f5f6", "end")]
    parts.append(svg_text(575, height - 10, "Доля объявленного каталога жанра", 12, anchor="end"))
    parts.append("</svg>")
    return "".join(parts)


def correlation_svg(overall, corridor):
    parts = ['<svg viewBox="0 0 620 300" role="img" aria-labelledby="corr-title corr-desc"><title id="corr-title">Позиция и месячные скачивания</title><desc id="corr-desc">Отрицательная связь слабее внутри коридора, но не исчезает.</desc><rect width="620" height="300" fill="#12161a"/>', svg_text(20, 26, "Позиция в списке ↔ скачивания", 16, "#f0f5f6", weight=650)]
    for index, (label, value) in enumerate((("Вся выборка", overall), ("Коридор 10–100 тыс.", corridor))):
        y = 75 + index * 95
        width = abs(value) * 430
        parts += [svg_text(20, y, label, 13, "#f0f5f6"), f'<rect x="150" y="{y + 12}" width="{width:.1f}" height="30" rx="4" fill="{"#1e88fb" if index == 0 else "#e8a33d"}"/>', svg_text(150 + width + 12, y + 34, f"{value:.3f}".replace("-", "−"), 18, "#f0f5f6", weight=650)]
    parts += [svg_text(20, 280, "Spearman ρ; отрицательное значение: выше позиция — ниже спрос", 12), "</svg>"]
    return "".join(parts)


def funnel_svg(steps):
    parts = ['<svg viewBox="0 0 620 380" role="img" aria-labelledby="funnel-title funnel-desc"><title id="funnel-title">Воронка отбора</title><desc id="funnel-desc">От 155 карточек коридора до 22 после правил и технических порогов; контентный скрин оставляет 12.</desc><rect width="620" height="380" fill="#12161a"/>', svg_text(20, 26, f"{num(steps[0][1])} → {num(steps[-1][1])} → 12", 20, "#f0f5f6", weight=650)]
    maximum = max(value for _, value in steps)
    for index, (label, value) in enumerate(steps):
        y = 52 + index * 42
        width = value / maximum * 330
        parts += [svg_text(20, y + 16, label, 12, "#f0f5f6"), f'<rect x="285" y="{y}" width="{width:.1f}" height="25" rx="4" fill="{"#1e88fb" if index < len(steps)-1 else "#17c889"}"/>', svg_text(610, y + 18, num(value), 13, "#f0f5f6", "end")]
    parts.append("</svg>")
    return "".join(parts)


def gap_svg():
    series = [("S ≤ 10", [60, 40, 14, 3], "#1e88fb"), ("S ≤ 25", [66, 45, 14, 3], "#17c889"), ("S ≤ 50", [67, 46, 14, 3], "#e8a33d"), ("S ≤ 100", [67, 46, 14, 3], "#f3444c")]
    parts = ['<svg viewBox="0 0 620 300" role="img" aria-labelledby="gap-title gap-desc"><title id="gap-title">Число ниш на сетке порогов</title><desc id="gap-desc">На высокой планке даже D от 50 тысяч оставляет три ниши при S не больше 100; это не доказательство свободного рынка.</desc><rect width="620" height="300" fill="#12161a"/>', svg_text(20, 24, "Высокий спрос ещё не значит свободная ниша", 16, "#f0f5f6", weight=650)]
    xs = [70, 220, 370, 520]
    for index, (label, vals, color) in enumerate(series):
        points = " ".join(f"{x},{240-v/100*190:.1f}" for x, v in zip(xs, vals))
        parts.append(f'<polyline points="{points}" fill="none" stroke="{color}" stroke-width="2.5"/>')
        for x, value in zip(xs, vals):
            parts.append(f'<circle cx="{x}" cy="{240-value/100*190:.1f}" r="3" fill="{color}"/>')
        parts.append(svg_text(xs[-1] + 8, 240 - vals[-1] / 100 * 190 + 4, label, 11, color))
    for x, label in zip(xs, ["10 000", "15 000", "25 000", "50 000"]):
        parts.append(svg_text(x, 270, label, 12, anchor="middle"))
    parts += [svg_text(20, 292, "Порог медианного спроса внутри коридора D, скачиваний/мес", 12), "</svg>"]
    return "".join(parts)


def webp_thumb(relative_path):
    image = Image.open(VISUAL / relative_path).convert("RGB")
    image.thumbnail((300, 560), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, "WEBP", quality=62, method=6)
    return "data:image/webp;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def main():
    games = pd.read_csv(DATA / "games.csv")
    ranks = pd.read_csv(DATA / "category_rankings.csv")
    games["position"] = games.package_name.map(ranks.groupby("package_name").position.min())
    corridor = games[games.monthly_downloads.between(10_000, 100_000)]
    overall_rho = games[["position", "monthly_downloads"]].corr(method="spearman").iloc[0, 1]
    corridor_rho = corridor[["position", "monthly_downloads"]].corr(method="spearman").iloc[0, 1]
    values = games.monthly_downloads.fillna(0).tolist()
    ordered = sorted(values)
    cumulative = 0
    top1_at = top5_at = 0
    total = sum(ordered)
    for index, value in enumerate(ordered, 1):
        cumulative += value
        if index == int(len(ordered) * 0.99):
            top1_at = 1 - cumulative / total
        if index == int(len(ordered) * 0.95):
            top5_at = 1 - cumulative / total

    candidates = read_csv("candidates.csv")
    gp = {row["package_name"]: row for row in read_csv("gp_summary.csv")}
    gp_hits = read_csv("gp_hits.csv")
    excluded = read_csv("excluded.csv")
    manual_screen = games[
        games.package_name.isin(SHORTLIST_EXCLUDED)
        & games.monthly_downloads.between(10_000, 100_000)
        & games.rating_votes.ge(20)
        & games.file_size.lt(150 * 1024**2)
    ].sort_values("monthly_downloads", ascending=False)
    findings = read_csv("findings.csv")
    visuals = {row["package_name"]: row for row in read_csv("visual_notes.csv")}
    visual_manifest = json.loads((VISUAL / "manifest.json").read_text(encoding="utf-8"))
    shots = {row["package_name"]: row["screenshots"] for row in visual_manifest["packages"]}

    labels = {"puzzle": "Головоломки", "casual": "Казуальные", "arcade": "Аркады", "adventure": "Приключения", "race": "Гоночные", "quiz": "Викторины", "shooter": "Шутеры", "word": "Словесные"}
    coverage_rows = []
    for key, label in labels.items():
        subset = games[games.main_category == key]
        declared = subset.total_games.dropna().iloc[0]
        observed = int(ranks.category_id.eq(key).sum())
        coverage_rows.append({"label": label, "coverage_pct": observed / declared * 100})
    coverage_rows.sort(key=lambda row: row["coverage_pct"])

    digest = base64.b64encode(hashlib.sha256(JS.encode("utf-8")).digest()).decode("ascii")
    csp = f"default-src 'none'; img-src data: file:; style-src 'unsafe-inline'; script-src 'sha256-{digest}'; base-uri 'none'; form-action 'none'; connect-src 'none'"
    parts = ['<!doctype html><html lang="ru"><head><meta charset="utf-8">', '<meta name="viewport" content="width=device-width, initial-scale=1">', '<meta name="referrer" content="no-referrer"><title>Первая игра в RuStore — EDA и кандидаты</title>', f'<meta http-equiv="Content-Security-Policy" content="{esc(csp)}">', '<style>', CSS, '</style></head><body><a class="skip" href="#limits">К содержанию</a><main>']
    parts += ['<header><div class="eyebrow">RuStore games · срез 06.12.2026</div><h1>Первая игра: амбициозный коридор 10–100 тысяч</h1>', f'<p class="lede">10 664 карточки, 12 кандидатов, {sum(len(value) for value in shots.values())} витринных кадров и {len({row["app_id"] for row in gp_hits})} уникальные игры-аналога из Google Play. Это очередь на проверку, а не обещание свободной ниши.</p>', '<nav class="toc" aria-label="Оглавление">', ''.join(f'<a href="#{key}">{label}</a>' for key, label in [("limits", "Границы"), ("data", "Данные"), ("anomalies", "Аномалии"), ("shortlist", "Отсев"), ("candidates", "Кандидаты"), ("gp", "Google Play"), ("conclusions", "Выводы")]), '</nav></header>']

    parts += ['<section id="limits"><h2>Сначала — границы доказательств</h2><div class="grid2">']
    limits = [
        ("Выборка, не рынок", "Обойдены 8 из 23 жанров, по 42 страницы популярности. У 15 жанров нет знаменателя — это неизвестность, а не ноль предложения."),
        ("Разные периоды", "monthly_downloads — за 30 дней; downloads_text и downloads_bucket — накопленные установки. Их нельзя сравнивать как одну метрику."),
        ("Не тренд", "Снимки охватывают около 14 часов и различаются почти только числом оценок. Динамику спроса по ним оценить нельзя."),
        ("Не причинность", "Корреляция числа оценок со скачиваниями не доказывает, что оценки вызывают скачивания. Она лишь помогает отсеять карточки без доказательств."),
        ("Не игровой процесс", "Витринные кадры показывают подачу магазина. Они не доказывают ощущение от игры, производительность, длину сессии, удержание и частоту рекламы."),
        ("Ослабленный технический порог", "Для коридора 10–100 тыс. допущены ≥20 оценок и пакет <150 МБ. Это повышает риск слабого доказательства и тяжёлого контента, поэтому визуальный и контентный скрин обязательны."),
        ("Не точное соответствие", "Поиск Google Play возвращает похожие игры, а не подтверждённые аналоги. minInstalls — накопленная нижняя граница, не месячные загрузки."),
    ]
    for title, text in limits:
        parts.append(f'<article class="card"><h3>{esc(title)}</h3><p class="muted">{esc(text)}</p></article>')
    parts += ['</div><div class="notice warning"><b>Главное:</b> дыра в жанре здесь — только результат экрана «спрос D × теснота S» внутри ограниченной выборки. Свободная ниша не заявлена ни для одного кандидата.</div></section>']

    parts += ['<section id="data"><h2>Данные: спрос, охват и связи</h2><div class="kpis">']
    for value, label in [(num(len(games)), "карточек в выборке"), (num(int(games.monthly_downloads.median())), "медиана скачиваний/мес"), (num(int(total)), "наблюдаемых скачиваний/мес"), (num(len(corridor)), "карточек в коридоре 10–100 тыс.")]:
        parts.append(f'<div class="kpi"><b>{value}</b><span>{label}</span></div>')
    parts += ['</div><div class="grid2">', f'<figure class="chart">{lorenz_svg(values)}<figcaption>Медиана — 118, среднее — 1 142,5. Топ-1% даёт {top1_at*100:.1f}% спроса, топ-5% — {top5_at*100:.1f}%. Среднее не описывает типичную игру.</figcaption></figure>', f'<figure class="chart">{correlation_svg(overall_rho, corridor_rho)}<figcaption>Связь слабее внутри коридора: {overall_rho:.3f} → {corridor_rho:.3f}. Она не исчезает, но высокой позиции недостаточно для отбора.</figcaption></figure>', '</div>', f'<figure class="chart">{coverage_svg(coverage_rows)}<figcaption>Знаменатель — category_rankings, а не число уникальных main_category. Наивный join без lower() потерял бы 294 игры.</figcaption></figure>', '<div class="grid2"><article class="card"><h3>Оценки — полезный фильтр, не прогноз</h3><p>Spearman monthly ↔ оценок = <b>0,773</b>. Медиана числа оценок — <b>2</b>; у 3 484 игр нет оценок. Порог ≥20 мягче прежнего ≥50: он нужен для объёма высокой планки, но не повышает надёжность прогноза.</p></article><article class="card"><h3>Издатели и концентрация</h3><p>Агрегаторные карточки — 22,9% выборки и 32,9% наблюдаемого спроса. Топ-20 издателей дают 54,3% скачиваний. В новом коридоре агрегаторы дают 40,5% наблюдаемого спроса, поэтому их отсев особенно важен.</p></article></div></section>']

    anomaly_items = [
        ("3 484", "карточки без оценок", "rating_avg=0 при rating_votes=0 — sentinel, а не нулевое качество."),
        ("664", "weekly=0 при monthly>0", "Недельная и месячная метрики не обязаны сходиться; периоды и округление различаются."),
        ("647", "monthly=0 при ненулевом bucket", "Месячный ноль не означает отсутствие накопленного спроса."),
        ("138", "групп дубликатов названий", "Карточка не равна отдельному продукту; есть агрегаторы и зеркала."),
        ("9 КБ — 3,74 ГБ", "диапазон размера пакета", "153 размеров неизвестны. Ноль подставлять нельзя."),
        ("64", "платные карточки", "raw.price совпадает с price, но raw.currency отсутствует: рубли и копейки не подтверждены."),
        ("13", "игр с >1000 оценок при <1000/мес", "Возможен старый накопленный спрос либо аномалия; причину по одному срезу не установить."),
        ("42", "карточки с TV", "Телефонный пользовательский опыт к ним неприменим."),
        ("3 541 / 3 479", "без описания / без min_android", "Тематику и совместимость частично придётся восстанавливать вручную."),
        ("1", "скрытая карточка HIDDEN", "appStatus не константа; недоступные страницы нельзя считать отсутствием спроса."),
    ]
    parts += ['<section id="anomalies"><h2>Странности, которые меняют выводы</h2><div class="facts">']
    for value, title, text in anomaly_items:
        parts.append(f'<article class="fact"><div class="num">{esc(value)}</div><b>{esc(title)}</b><p class="muted">{esc(text)}</p></article>')
    parts += ['</div><h3>Мёртвые и неоднозначные поля</h3><p class="muted">unavailableLocation — строка «false» везде; signedPackageName — хеш подписи, не package_name; appType всегда GAMES; labels пуст у 10 637 игр. downloads_min и downloads_max заполняются взаимоисключающе, а bucket нельзя суммировать как точные установки.</p>', '<h3>7 обозначений markings</h3><div class="table-wrap"><table class="wide"><caption>Подписи и число карточек; это обозначения содержимого, не жанры</caption><thead><tr><th>ID</th><th>Подпись</th><th>Карточек</th></tr></thead><tbody>']
    for marking_id, label, count in [(1, "жестокость", 363), (2, "страх", 237), (3, "секс", 237), (4, "сквернословие", 175), (5, "алкоголь и курение", 50), (6, "наркотики", 48), (7, "внутриигровые транзакции", 7)]:
        parts.append(f'<tr><td>{marking_id}</td><td>{label}</td><td>{num(count)}</td></tr>')
    parts += ['</tbody></table></div></section>']

    funnel = [("Коридор 10–100 тыс.", 155), ("Без 18+", 152), ("Без агрегаторов", 89), ("Без модов", 89), ("Без SEO", 84), ("Без брендов", 70), ("≥20 оценок", 69), ("Пакет <150 МБ", 22)]
    rule_counts = {rule: 0 for rule in RU_RULES}
    for row in excluded:
        rule_counts[row["rule"]] += 1
    parts += ['<section id="shortlist"><h2>Как 155 карточек стали пулом из 22, а шорт-листом из 12</h2>', f'<figure class="chart">{funnel_svg(funnel)}<figcaption>Фиксированный порядок правил. R6 «фабрика» и R7 «TV» — флаги, а не причины исключения. Контентный скрин убирает ещё 10 карточек и оставляет 12 игр для алгоритмического шорт-листа.</figcaption></figure>', '<div class="grid2"><article class="card"><h3>Отсеяно 85 карточек</h3><ul>']
    for rule, label in RU_RULES.items():
        parts.append(f'<li>{esc(label)} — <b>{num(rule_counts[rule])}</b></li>')
    parts += ['</ul><p class="muted">Первое сработавшее правило определяет правило строки. Поэтому сумма причин не равна числу отсевов на каждом промежуточном шаге.</p></article><article class="card"><h3>Контентный скрин и бренды</h3><p>Из 22 технических карточек убраны Яндекс Игры, PlayMe, компиляция Dendy, FNAF-копия, MMORPG, тяжёлые симуляторы и 3D-игра про машинки. Осталось 12 игр; отбор по доказательствам оставил их все, допустив до трёх игр на один специфический тег.</p><p class="muted">Бренды ищутся в названии, пакете и краткому описанию. Общие механики судоку, маджонга, пасьянса и три в ряд остаются свободными; запрещены клонирующие названия и описания.</p></article></div>', '<details><summary>Показать полный список из 85 отсеянных карточек</summary><div><p class="muted">Сортировка по убыванию месячных скачиваний. Таблица внутри прокручивается отдельно, страница не расширяется.</p><div class="table-wrap"><table class="excluded"><thead><tr><th>Игра</th><th>Пакет</th><th>Издатель</th><th>Скач./мес</th><th>Правило</th><th>Совпадение</th></tr></thead><tbody>']
    for row in excluded:
        parts.append(f'<tr><td>{esc(row["name"])}</td><td class="package">{esc(row["package_name"])}</td><td>{esc(row["company_name"])}</td><td>{num(row["monthly_downloads"])}</td><td>{esc(row["rule"])}</td><td>{esc(row["matched_token"])}</td></tr>')
    parts += ['</tbody></table></div></div></details>', '<details><summary>Показать 10 карточек ручного контентного скрина</summary><div><p class="muted">Они прошли числовые пороги, но не подходят для соло-игры без большого контентного бюджета. Это отдельный список, поэтому он не входит в 85 правиловых исключений.</p><div class="table-wrap"><table class="wide"><thead><tr><th>Игра</th><th>Пакет</th><th>Скач./мес</th><th>Причина</th></tr></thead><tbody>']
    for _, row in manual_screen.iterrows():
        parts.append(f'<tr><td>{esc(row["name"])}</td><td class="package">{esc(row["package_name"])}</td><td>{num(row["monthly_downloads"])}</td><td>{esc(MANUAL_SCREEN_REASONS[row["package_name"]])}</td></tr>')
    parts += ['</tbody></table></div></div></details></section>']

    pass_count = sum(row["gap_screen_pass"] == "True" for row in candidates)
    parts += ['<section id="candidates"><h2>12 кандидатов для проверки</h2>', f'<p class="muted">{pass_count} проходят экран D≥10 000 и S≤25 внутри коридора; {12-pass_count} — контроль с высоким доказательством спроса, но без прохождения экрана. Единого индекса ниши нет.</p><div class="controls" role="group" aria-label="Фильтры кандидатов">']
    for key, label in [("all", "Все 12"), ("pass", "Экран D×S"), ("control", "Контроль"), ("L1", "Только L1")]:
        parts.append(f'<button type="button" data-filter="{key}" aria-pressed="{"true" if key == "all" else "false"}">{label}</button>')
    parts += ['</div><p id="candidate-count" role="status" aria-live="polite">Показано: 12 из 12</p><noscript><p>Фильтры отключены. Все 12 карточек доступны ниже.</p></noscript>']
    for index, row in enumerate(candidates, 1):
        package = row["package_name"]
        role = "pass" if row["gap_screen_pass"] == "True" else "control"
        visual = visuals[package]
        notes = {
            "assets": visual["asset_class"].split(":", 1)[0],
            "asset_label": visual["graphics_style"],
            "composition": visual["composition"],
            "mechanic": visual["mechanic_hint"],
            "ui": visual["ui_density"] + " " + visual["monetization_evidence"],
            "risk": visual["solo_feasibility"] + " " + visual["quality_defects"],
        }
        gp_row = gp[package]
        role_label = "проходит экран D×S" if role == "pass" else "контроль: не проходит D×S"
        parts += [f'<article class="card candidate" id="candidate-{index}" data-candidate data-role="{role}" data-assets="{esc(notes["assets"])}"><div class="candidate-head"><div><h3>{index}. {esc(row["name"])}</h3><div class="package">{esc(package)}</div><div class="muted">{esc(row["company_name"])}</div></div><span class="chip role {role}">{role_label}</span></div>', '<div class="metrics">']
        metrics = [(num(row["monthly_downloads"]), "скачиваний/мес"), (num(row["rating_votes"]), f'оценок · {float(row["rating_avg"]):.2f} из 5'), (f'{float(row["size_mb"]):.1f} МБ', "размер пакета"), (num(row["niche_corridor"]), f'игр в коридоре · {esc(row["anchor_tag"])}'), (num(row["niche_corridor_median"]), "медиана ниши в коридоре"), (num(gp_row["unique_similar_games"]), "похожих игр Google Play"), (pct(gp_row["share_ad_supported"]), "аналогов с рекламой"), (pct(gp_row["share_offers_iap"]), "аналогов с покупками")]
        for value, label in metrics:
            parts.append(f'<div class="metric"><b>{value}</b><span>{label}</span></div>')
        parts += ['</div><div class="legend"><span class="chip">', esc(notes["asset_label"]), '</span><span class="chip">доказательства: кадры ', esc(visuals[package]["evidence_ordinals"].replace(";", ", ")), '</span></div><div class="shots">']
        for shot in shots[package]:
            relative = shot["path"]
            thumb = webp_thumb(relative)
            original = "../data/visual/" + relative
            parts.append(f'<figure class="shot"><a href="{esc(original)}" target="_blank" rel="noopener noreferrer"><img src="{thumb}" alt="{esc(row["name"])} — витринный кадр {shot["ordinal"]}" loading="lazy" width="{shot["width"]}" height="{shot["height"]}"></a><figcaption>Кадр {shot["ordinal"]} · <a href="{esc(original)}" target="_blank" rel="noopener noreferrer">оригинал PNG</a></figcaption></figure>')
        parts += ['</div><div class="notes">']
        for label, key in [("Композиция", "composition"), ("Механика", "mechanic"), ("Интерфейс и монетизация", "ui"), ("Риск объёма", "risk")]:
            parts.append(f'<p><b>{label}.</b> {esc(notes[key])}</p>')
        parts += ['</div><p class="muted">Google Play: медиана minInstalls — ', num(gp_row["median_min_installs"]), ', p90 — ', num(gp_row["p90_min_installs"]), ', медианная оценка — ', f'{float(gp_row["median_score"]):.2f}', ', медиана числа оценок — ', num(gp_row["median_ratings"]), '. Это поисковые аналоги, не точные соответствия.</p></article>']
    parts += ['</section>']

    gp_rows = candidates
    analog_counts = [int(gp[row["package_name"]]["unique_similar_games"]) for row in gp_rows]
    median_medians = sorted(float(gp[row["package_name"]]["median_min_installs"]) for row in gp_rows)
    median_of_medians = median_medians[len(median_medians)//2]
    parts += ['<section id="gp"><h2>Google Play: похожие игры, не соответствия</h2><p>На кандидата — 2–3 поисковых запроса, до 20 хитов в каждом. После дедупликации загружена карточка каждого уникального appId. Ошибок поиска и карточек нет.</p><div class="kpis">']
    for value, label in [(num(len(gp_hits)), "наблюдений карточек"), (num(len({row["app_id"] for row in gp_hits})), "уникальные игры"), (f"{min(analog_counts)}–{max(analog_counts)}", "аналогов на кандидата"), (num(int(median_of_medians)), "медиана медиан minInstalls")]:
        parts.append(f'<div class="kpi"><b>{value}</b><span>{label}</span></div>')
    parts += ['</div><div class="notice"><b>Не смешивать:</b> minInstalls Google Play — накопленная нижняя граница за всё время. monthly_downloads RuStore — метрика за 30 дней. Порядок поиска не является рейтингом популярности.</div><div class="table-wrap"><table class="wide"><caption>Поисковые аналоги по 12 кандидатам</caption><thead><tr><th>Кандидат</th><th>Игр</th><th>Медиана установок</th><th>p90 установок</th><th>Рейтинг</th><th>Оценок</th><th>Реклама</th><th>Покупки</th></tr></thead><tbody>']
    for row in gp_rows:
        gp_row = gp[row["package_name"]]
        parts.append(f'<tr><td>{esc(row["name"])}</td><td>{num(gp_row["unique_similar_games"])}</td><td>{num(gp_row["median_min_installs"])}</td><td>{num(gp_row["p90_min_installs"])}</td><td>{float(gp_row["median_score"]):.2f}</td><td>{num(gp_row["median_ratings"])}</td><td>{pct(gp_row["share_ad_supported"])}</td><td>{pct(gp_row["share_offers_iap"])}</td></tr>')
    parts += ['</tbody></table></div><p class="muted">Доли булевых полей и медианы считаются только по известным значениям; покрытие полей хранится в gp_summary.csv. Точное совпадение названий разработчиков может пропускать алиасы. Отсутствие игры в RuStore этим поиском не доказывается.</p><details><summary>Какой экран D×S использован</summary><div><figure class="chart">', gap_svg(), '<figcaption>Число кандидатов-ниш на сетке порогов. Полная таблица 4×4 — в ноутбуке.</figcaption></figure><p class="muted">Полная сетка 4×4 и соседние пороги — в ноутбуке. При D≥50 000 остаются три ниши даже при S≤100; это результат ограниченной выборки, а не гарантия свободного места.</p></div></details></section>']

    parts += ['<section id="conclusions"><h2>Выводы, предложения и вопросы</h2><h3>Наблюдение → число → значение → проверка</h3>']
    for row in findings:
        kind = "fact" if row["type"] == "Факт" else "hyp"
        parts.append(f'<article class="finding"><span class="chip {kind}">{esc(row["type"])}</span> <b>{esc(row["observation_number"])}</b><dl><dt>Что это значит</dt><dd>{esc(row["meaning"])}</dd><dt>Для своей игры</dt><dd>{esc(row["for_my_game"])}</dd><dt>Как проверить</dt><dd>{esc(row["how_to_verify"])}</dd><dt>Источник</dt><dd class="muted">{esc(row["source"])}</dd></dl></article>')
    parts += ['<h3>Предлагаемый порядок действий</h3><ol class="steps"><li><b>Сначала проверить самые простые по ассетам механики.</b> Выбрать по визуальным заметкам L1/L1+ и сделать играбельный прототип без контент-фабрики. Высокие скачивания кандидата не отменяют риск сложного производства.</li><li><b>Отдельно проверить высокодоказательные головоломки.</b> Слова и сборка показывают сильный спрос при пакетах 91–144 МБ; стрелки — при 28,5 МБ. Размер пакета всё равно не доказывает объём уровней и ассетов.</li><li><b>Вручную перепроверить нишу.</b> Сделать 3–5 поисковых запросов в RuStore без привязки к названию кандидата, открыть карточки издателей и записать реальные конкуренты. Поиск Google Play и экран D×S эту проверку не заменяют.</li><li><b>Не выбирать монетизацию по витрине.</b> Внешний тест прототипа должен ответить на понятность, желание продолжить и терпимость к рекламе. Только после этого проектировать покупки и награды за рекламу.</li></ol>', '<h3>Вопросы владельцу</h3><ul class="questions"><li>Готов ли бюджет на 2D-ассеты, или первая игра обязательно должна обходиться примитивами и текстом?</li><li>Что важнее на новой планке: высокие доказанные скачивания или минимальный контентный объём?</li><li>Допустима ли реклама как основная модель, если внешние тесты покажут, что она мешает первому впечатлению?</li></ul>', '<div class="notice warning"><b>Замечание:</b> 12 кандидатов не ранжированы единым индексом. «Проходит экран» — не значит «лучше»: это отдельный сигнал наряду с спросом, доказательствами, сложностью ассетов и ручной проверкой конкурентов.</div></section>']

    parts += ['<footer class="footer"><p>Источник: read-only снимок живой базы RuStore от 06.12.2026. Расчёты и доказательства — в <a href="rustore_eda.ipynb">Jupyter notebook</a>, <a href="candidates.csv">candidates.csv</a>, <a href="excluded.csv">excluded.csv</a>, <a href="gp_summary.csv">gp_summary.csv</a> и <a href="visual_notes.csv">visual_notes.csv</a>. База не изменялась.</p></footer></main><script>', JS, '</script></body></html>']
    document = "".join(parts)
    REPORT.write_text(document, encoding="utf-8")
    print(f"Wrote {REPORT} · {REPORT.stat().st_size / 1024**2:.2f} MiB")


if __name__ == "__main__":
    main()

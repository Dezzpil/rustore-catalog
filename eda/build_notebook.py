"""Build the detailed, reproducible RuStore EDA notebook."""
from pathlib import Path
import nbformat as nbf

ROOT = Path(__file__).resolve().parent
nb = nbf.v4.new_notebook()
nb.metadata.update({"kernelspec": {"display_name": "rustore-analysis", "language": "python", "name": "rustore-analysis"},
                    "language_info": {"name": "python", "version": "3.11"}})
cells = []


def md(text):
    cells.append(nbf.v4.new_markdown_cell(text.strip()))


def code(text):
    cells.append(nbf.v4.new_code_cell(text.strip()))


md("""
# RuStore games: подробный EDA и кандидаты на первую игру

Снимок живой базы от 2026-12-06. Цель — не «найти готовую нишу», а отделить факты каталога от гипопотез о рынке и получить 12 игр для визуального и Google Play разбора.

**Границы.** База читается только для выгрузки; ноутбук работает с локальным CSV-снимком и не подключается к БД. `analysis/` — прежний снимок 3 035 игр — не используется как источник чисел. Каталог не является переписью рынка: обойдены 8 из 23 жанров, по 42 страницы популярности. Порядок в этих списках — не независимый рейтинг продаж.

**Как читать.** Разделы 0–8 отвечают «что в данных». Разделы 9–11 — отбор. Разделы 12–13 подключают внешние наблюдения. В разделе 14 каждое утверждение имеет число, источник и пометку Факт/Гипотеза. Единого индекса ниши нет.
""")

md("""
### Короткий результат

- **10 664 игры**, но это выборка популярных страниц 8 жанров, а не перепись рынка.
- Медиана — **118 скачиваний/мес**, среднее — **1 142**; **top-1% игр даёт 43,6%** наблюдаемого месячного спроса.
- В коридоре 10–100 тыс./мес — **155 карточек**; после 18+, агрегаторов, модов, SEO и брендов — **70**; после ≥20 оценок и пакета <150 МБ — **22**; после контентного скрина короткого списка — **12**.
- Позиция в списке «популярных» связана со скачиваниями вне коридора (Spearman overall **−0,806**), но внутри нового коридора связь заметно слабее (**−0,372**).
- **Дыры не доказаны:** у 15 жанров нет знаменателя, а у остальных результаты зависят от порогов D×S. Короткий список из 12 — это очередь на проверку, не 12 готовых ниш.
""")

md("""
## 0. Окружение и воспроизводимость

Снимок создан `eda/extract_snapshot.py` в одной repeatable-read транзакции с `default_transaction_read_only=on`. Манифест содержит SHA-256 каждого файла. Повторная сборка ноутбука: `.venv/bin/python eda/build_notebook.py`; выполнение — `nbclient` с ядром `rustore-analysis`.
""")
code("""
from pathlib import Path
import sys, json, re, hashlib, math
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter
sys.path.insert(0, str(Path.cwd()))
from analysis_core import *

plt.rcParams.update({'figure.dpi': 120, 'font.size': 10, 'axes.spines.top': False,
                     'axes.spines.right': False, 'axes.titleweight': 'bold'})
pd.set_option('display.max_columns', 30)
pd.set_option('display.max_colwidth', 90)
FIG = ROOT / 'figures'; FIG.mkdir(exist_ok=True)
manifest = json.loads((DATA / 'manifest.json').read_text())
print('Снимок:', manifest['started_at'], '→', manifest['finished_at'])
print('Файлов:', len(manifest['files']), '| read_only:', manifest['read_only'])
print('Счётчики до выгрузки:', manifest['counts_before'])
for name, meta in manifest['files'].items():
    assert hashlib.sha256((DATA / name).read_bytes()).hexdigest() == meta['sha256'], name
print('Все контрольные суммы совпали.')
""")

md("""
## 1. Что у нас есть: охват и состав выборки

Знаменатель жанра берётся из `categories.total_games` отдельно от числа строк `games`. Наивный join `g.main_category = c.source_id` теряет 294 игры из-за регистра, поэтому в выгрузке используется `lower(c.source_id) = g.main_category`. У 15 жанров знаменателя нет: это неизвестность, а не ноль предложения.
""")
code("""
games = add_tags(load_games(), load_tags())
tag_links = load_tags()
coverage = games.groupby('main_category').agg(main_category_games=('package_name', 'nunique'),
    declared=('total_games', 'first'), category_name=('category_name', 'first')).reset_index()
ranks = pd.read_csv(DATA / 'category_rankings.csv')
position_counts = ranks.groupby('category_id').size()
coverage['observed'] = coverage.main_category.map(position_counts).fillna(0).astype(int)
coverage['coverage_pct'] = coverage.observed / coverage.declared * 100
coverage = coverage.sort_values('coverage_pct')
display(coverage)
runs = pd.read_csv(DATA / 'crawl_runs.csv', parse_dates=['started_at', 'finished_at'])
display(runs[['id', 'started_at', 'finished_at', 'status', 'max_pages']])
print('Жанров с знаменателем:', coverage.declared.notna().sum(), 'из', len(coverage))
print('Снимков:', len(pd.read_csv(DATA / 'game_snapshots.csv')))
""")
code("""
fig, ax = plt.subplots(figsize=(9, 6))
known = coverage.dropna(subset=['declared']).sort_values('coverage_pct')
ax.barh(known.main_category, known.coverage_pct, color='#1e88fb')
for y, (_, row) in enumerate(known.iterrows()):
    ax.text(row.coverage_pct + 1, y, f'{row.coverage_pct:.1f}% ({int(row.observed)}/{int(row.declared)})', va='center', fontsize=8)
ax.set(xlabel='Доля объявленного каталога жанра в выборке, %', xlim=(0, 108), title='Охват — от 10% до 92%, это не весь рынок')
ax.axvline(100, color='#8c95a1', lw=.8)
fig.tight_layout(); fig.savefig(FIG / '01_coverage.png', bbox_inches='tight'); plt.show()
""")
code("""
ranks = pd.read_csv(DATA / 'category_rankings.csv')
ranks = pd.read_csv(DATA / 'category_rankings.csv')
print('Позиций в запуске 8:', len(ranks), '| уникальных игр:', ranks.package_name.nunique())
print(ranks.groupby('category_id').agg(positions=('position', 'size'), max_position=('position', 'max')).to_string())
""")
code("""
snapshots = pd.read_csv(DATA / 'game_snapshots.csv', parse_dates=['captured_at'])
variation = snapshots.groupby('package_name')[['monthly_downloads','downloads_text','rating_avg','rating_votes']].nunique()
print('Игр в snapshots:', len(variation))
print('Метрик, которые меняются между запусками:', variation.gt(1).sum().to_dict())
print('Игр с изменением rating_votes:', int((variation.rating_votes > 1).sum()))
print('Диапазон времени снимков, часов:', round((snapshots.captured_at.max()-snapshots.captured_at.min()).total_seconds()/3600, 1))
first_run = snapshots.groupby('package_name').run_id.min().value_counts().sort_index()
print('Игр по запуску первого наблюдения:'); display(first_run.rename('games').to_frame())
print('Вывод: это не временной ряд для тренда — снимки различаются почти только числом оценок.')
""")

md("""
## 2. Что означает каждое поле

`downloads_bucket` — накопленные установки и интервальный ключ, его нельзя суммировать как точное число. `monthly_downloads` — отдельная метрика за 30 дней. `rating_avg=0` при `rating_votes=0` — sentinel отсутствия оценок, а не нулевое качество. `weekly_downloads` не обязан точно сходиться с месячным: периоды и округление различаются.
""")
code("""
field_spec = pd.DataFrame([
 ['monthly_downloads', '30 дней', 'скачивания', 'NULL/0 не доказательство отсутствия спроса'],
 ['downloads_text / bucket', 'всё время', 'диапазон / ключ', 'bucket не суммировать'],
 ['downloads_min / max', 'всё время', 'нижняя / верхняя граница', 'min=NULL в 97.5% строк'],
 ['rating_avg', 'текущее состояние', 'баллы 0–5', '0 при 0 голосов = нет оценок'],
 ['rating_votes', 'текущее состояние', 'голоса', 'не скачивания'],
 ['weekly_downloads', '7 дней', 'скачивания', 'не обязано равняться monthly*7/30'],
 ['file_size', 'карточка версии', 'байты', 'не равно размеру загрузки без данных'],
 ['app_updated_at', 'дата версии', 'UTC timestamp', 'не дата первого релиза'],
 ['first_seen_at', 'история краулера', 'UTC timestamp', 'зависит от границ обхода'],
], columns=['field', 'period', 'unit', 'sentinel / caveat'])
nulls = pd.DataFrame({'field': games.columns, 'null_pct': games.isna().mean().values * 100})
display(field_spec.merge(nulls, on='field', how='left').round(2))
ratio = games.weekly_downloads * 30 / 7 / games.monthly_downloads.replace(0, np.nan)
print('weekly*30/7 ÷ monthly: медиана', round(ratio.median(), 3), '| p25/p75', ratio.quantile([.25,.75]).round(3).to_dict())
print('weekly=0 при monthly>0:', int(((games.weekly_downloads == 0) & (games.monthly_downloads > 0)).sum()))
""")

md("""
## 3. Где данные сломаны: аномалии и мёртвые поля

Каждая строка ниже — проверяемое наблюдение. Аномалия не всегда ошибка: это может быть sentinel, округление или след способа сбора. Поэтому рядом указано, какую метрику нельзя из неё строить.
""")
code("""
normalized_title = games.name.fillna('').str.lower().str.replace(r'[^a-zа-я0-9]+', ' ', regex=True).str.strip()
dups = games.assign(norm=normalized_title).groupby('norm').filter(lambda x: len(x) > 1)
markings = games.markings.apply(lambda x: x if isinstance(x, list) else [])
agg_source = games.aggregator_info.apply(lambda x: x.get('source') if isinstance(x, dict) else None)
anomalies = pd.DataFrame([
 ['Нет оценок: avg=0 и votes=0', ((games.rating_avg == 0) & (games.rating_votes == 0)).sum(), 'Не считать рейтингом 0'],
 ['Медиана числа оценок', games.rating_votes.median(), 'Типичная игра почти не имеет социального доказательства'],
 ['monthly=0 при ненулевом bucket', ((games.monthly_downloads == 0) & (games.downloads_bucket > 0)).sum(), 'Не складывать monthly как полный спрос'],
 ['Обе границы downloads заполнены', (games.downloads_min.notna() & games.downloads_max.notna()).sum(), 'Проверить взаимную исключимость'],
 ['Групп дубликатов нормализованных названий', dups['norm'].nunique(), 'Карточек в группах: ' + str(len(dups))],
 ['Групп точных дубликатов названий', games.name.value_counts().gt(1).sum(), 'До нормализации регистра и пунктуации'],
 ['Названия с мод/взлом/чит', games.name.str.contains(MOD_RE, na=False).sum(), 'Отдельный класс карточек'],
 ['Агрегаторные карточки', games.aggregator_info.notna().sum(), 'Не считать исходным продуктом студии'],
 ['Платные карточки (price>0)', (games.price > 0).sum(), 'raw.price совпадает; raw.currency отсутствует — единицы не подтверждены'],
 ['raw.currency отсутствует', games.raw_currency.isna().sum(), 'Не переводить цену в рубли без источника'],
 ['raw.appType=GAMES', (games.app_type == 'GAMES').sum(), 'Поле не различает игры'],
 ['Размер неизвестен', games.file_size.isna().sum(), 'Не подменять нулём'],
 ['Карточки с TV', games.device_types.apply(lambda x: isinstance(x, list) and any('TV' in str(v).upper() for v in x)).sum(), 'Телефонный UX не применим'],
 ['Без full_description', games.full_description.isna().sum(), 'Тематику придётся восстанавливать'],
 ['Без min_android', games.min_android.isna().sum(), 'Совместимость неизвестна'],
 ['Невалидный min_android 1/3/4/5', games.min_android.astype(str).isin(['1','3','4','5','1.0','3.0','4.0','5.0']).sum(), 'Не использовать для фильтра устройств'],
 ['>1000 оценок при <1000 monthly', ((games.rating_votes > 1000) & (games.monthly_downloads < 1000)).sum(), 'Возможен старый накопленный спрос или аномалия'],
 ['raw.appStatus=HIDDEN', (games.app_status == 'HIDDEN').sum(), 'Одна скрытая карточка'],
 ['raw.unavailableLocation=false', (games.unavailable_location == 'false').sum(), 'Мёртвое поле'],
 ['signedPackageName совпал с package_name', (games.signed_package_name == games.package_name).sum(), 'Это хеш подписи, не идентификатор'],
 ['Пустые labels', games.labels.apply(lambda x: not x).sum(), 'Не использовать как теги'],
], columns=['anomaly', 'value', 'meaning'])
display(anomalies)
print('Размер пакета, МБ: min', round(games.file_size.min()/MIB, 3), 'median', round(games.file_size.median()/MIB, 2), 'max', round(games.file_size.max()/MIB, 2))
print('Агрегаторные источники:', agg_source.value_counts(dropna=False).to_dict())
""")
code("""
marking_rows = {}
for arr in markings:
    for item in arr:
        marking_rows[item['id']] = {'name': item.get('name'), 'description': item.get('description')}
mark_counts = markings.apply(lambda arr: pd.Series({m['id']: 1 for m in arr})).fillna(0).astype(int).sum()
marking_table = pd.DataFrame([{'id': k, **v, 'games': int(mark_counts[k])} for k, v in sorted(marking_rows.items())])
display(marking_table)
display(games[games.app_status == 'HIDDEN'][['package_name','name','app_status']])
display(games.nlargest(10, 'file_size')[['name','file_size','monthly_downloads']].assign(MB=lambda x: (x.file_size/MIB).round(1)))
""")
code("""
dup_sample = dups.sort_values('monthly_downloads', ascending=False).groupby('norm').head(2)
display(dup_sample[['norm','package_name','name','company_name','monthly_downloads']].head(24))
""")

md("""
## 4. Насколько сконцентрирован спрос

Кривая Лоренца считается по `monthly_downloads` внутри выбранной выборки, не по всему рынку. Верхние 1% и 5% — не «доля продаж», а доля наблюдаемых месячных скачиваний.
""")
code("""
values = np.sort(games.monthly_downloads.fillna(0).to_numpy(dtype=float))
cum = np.cumsum(values) / values.sum()
x = np.arange(1, len(values)+1) / len(values)
top1 = 1 - cum[int(len(values)*.99)-1]
top5 = 1 - cum[int(len(values)*.95)-1]
print('Игр:', len(values), '| сумма monthly:', int(values.sum()))
print('Медиана:', np.median(values), '| среднее:', round(np.mean(values), 1))
print('Доля top 1%:', round(top1*100, 1), '% | top 5%:', round(top5*100, 1), '%')
fig, ax = plt.subplots(figsize=(7, 5))
ax.plot(np.r_[0,x]*100, np.r_[0,cum]*100, color='#1e88fb', lw=2, label='Наблюдаемый спрос')
ax.plot([0,100],[0,100], '--', color='#8c95a1', lw=1, label='Равенство')
ax.set(xlabel='Игр, % (от меньшего спроса)', ylabel='Месячные скачивания, %', title='Спрос сильно сконцентрирован')
ax.legend(frameon=False); fig.tight_layout(); fig.savefig(FIG/'02_lorenz.png'); plt.show()
""")

md("""
## 5. Предсказывает ли позиция скачивания

Основная метрика — Spearman. p-value приближённо через t-аппроксимацию; это ориентир для отбора, не точный статистический тест. BH поправка применяется ко всему заранее зафиксированному списку пар. Корреляция внутри коридора показывается отдельно: позиция там ограничена узким диапазоном.
""")
code("""
def spearman_test(x, y):
    d = pd.DataFrame({'x': x, 'y': y}).dropna()
    rho = d.x.rank().corr(d.y.rank())
    n = len(d)
    if n < 4 or abs(rho) >= .999999:
        return rho, n, np.nan
    t = abs(rho) * np.sqrt((n-2)/(1-rho**2))
    # Нормальное приближение без scipy; на n>100 ошибка мала.
    p = math.erfc(t / math.sqrt(2))
    return rho, n, p

pairs = [
 ('monthly_downloads','rating_votes'), ('monthly_downloads','rating_avg'),
 ('monthly_downloads','file_size'), ('monthly_downloads','position'),
 ('rating_votes','rating_avg'), ('rating_votes','file_size'),
 ('file_size','monthly_downloads'), ('position','file_size'),
 ('publisher_titles','monthly_downloads'), ('tag_count','monthly_downloads')]
games['position'] = games.package_name.map(ranks.groupby('package_name').position.min())
games['publisher_titles'] = games.company_name.map(games.company_name.value_counts())
games['tag_count'] = games.tags.apply(len)
results = []
for a,b in pairs:
    rho,n,p = spearman_test(games[a], games[b])
    results.append({'pair': f'{a} ↔ {b}', 'n': n, 'spearman': rho, 'p_approx': p})
corr = pd.DataFrame(results)
corr['q_BH'] = bh_adjust(corr.p_approx.fillna(1).to_numpy())
corr['decision_0.10'] = np.where(corr.q_BH < .10, 'найдена связь', 'не нашли при q>0.10')
display(corr.round(4))
print('Заведомо не интерпретируем: rating_votes↔monthly как причинность; всё с downloads_bucket; жанры без total_games.')
""")
code("""
corr2 = pd.DataFrame({'x': np.log1p(games.monthly_downloads), 'y': np.log1p(games.rating_votes)}).dropna()
print('Pearson log1p(monthly) ↔ log1p(votes):', round(corr2.corr().iloc[0,1], 3), '| n=', len(corr2))
position_rows = []
for genre, grp in games[games.position.notna()].groupby('main_category'):
    for label, sample in [('all', grp), ('corridor', grp[grp.monthly_downloads.between(CORRIDOR_MIN,CORRIDOR_MAX)])]:
        if len(sample) >= 10:
            rho,n,p = spearman_test(sample.position, sample.monthly_downloads)
            position_rows.append({'genre':genre,'sample':label,'n':n,'rho':rho,'p_approx':p})
poscorr = pd.DataFrame(position_rows)
display(poscorr.round(3))
print('В коридоре позиция ограничена p25–p75:', ranks.position.quantile([.25,.75]).to_dict(), 'из', ranks.position.max())
""")
code("""
fig, ax = plt.subplots(figsize=(8,4))
piv = poscorr.pivot(index='genre', columns='sample', values='rho').dropna()
piv.plot.bar(ax=ax, color=['#1e88fb','#17c889'])
ax.axhline(0,color='#8c95a1',lw=.8); ax.set(ylabel='Spearman ρ', title='Позиция объясняет скачивания вне коридора, но не внутри')
plt.xticks(rotation=35, ha='right'); fig.tight_layout(); fig.savefig(FIG/'03_position_corr.png'); plt.show()
""")

md("""
## 6. Кто издаёт: концентрация и классы карточек

Классы: агрегатор по `raw.aggregatorInfo`; фабрика ≥20 игр у издателя; студия 5–19; мелкий издатель <5. HHI считается как сумма квадратов долей по числу карточек и отдельно по месячным скачиваниям. Большое HHI по скачиваниям может возникнуть из одной суперпопулярной игры, а не из монополии издателя.
""")
code("""
games['is_aggregator'] = games.aggregator_info.notna()
games['publisher_titles'] = games.company_name.map(games.company_name.value_counts())
games['publisher_class'] = np.select([games.is_aggregator, games.publisher_titles >= 20, games.publisher_titles >= 5],
                                    ['агрегатор','фабрика ≥20','студия 5–19'], default='мелкие <5')
publisher = games.groupby(['publisher_class','main_category']).size().unstack(fill_value=0)
class_stats = games.groupby('publisher_class').agg(games=('package_name','size'), monthly=('monthly_downloads','sum'), median_monthly=('monthly_downloads','median'))
class_stats['games_pct'] = class_stats.games / len(games)*100
class_stats['monthly_pct'] = class_stats.monthly / games.monthly_downloads.sum()*100
display(class_stats.round(1))
def hhi(s):
    s = s.dropna(); return float(((s/s.sum())**2).sum()*10000) if s.sum() else np.nan
print('HHI по карточкам, с агрегаторами:', round(hhi(games.company_name.value_counts())))
print('HHI по карточкам, без агрегаторов:', round(hhi(games[~games.is_aggregator].company_name.value_counts())))
print('HHI по monthly, с агрегаторами:', round(hhi(games.groupby('company_name').monthly_downloads.sum())))
print('HHI по monthly, без агрегаторов:', round(hhi(games[~games.is_aggregator].groupby('company_name').monthly_downloads.sum())))
top20 = games.groupby('company_name').monthly_downloads.sum().nlargest(20)
print('Доля top-20 издателей по monthly:', round(top20.sum()/games.monthly_downloads.sum()*100,1), '%')
display(games[~games.is_aggregator].groupby('company_name').agg(titles=('package_name','size'), monthly=('monthly_downloads','sum')).nlargest(15,'monthly'))
""")
code("""
fig, ax = plt.subplots(figsize=(8,4))
class_stats[['games_pct','monthly_pct']].plot.bar(ax=ax, color=['#8c95a1','#17c889'])
ax.set(ylabel='Доля, %', title='Агрегаторы: много карточек, но не доминируют в monthly')
plt.xticks(rotation=15); fig.tight_layout(); fig.savefig(FIG/'04_publishers.png'); plt.show()
""")

md("""
## 7. Что говорят теги

Широкие теги «Офлайн» и «Однопользовательская» встречаются почти везде и мало помогают выбрать механику. Для нишевых кластеров используются специфические теги. `support` — число игр с обеими метками; `lift = P(A,B)/(P(A)P(B))`. Это ассоциации внутри выборки, не причинные связи и не оценка спроса.
""")
code("""
top_tags = tag_links.groupby('label').package_name.nunique().sort_values(ascending=False)
display(top_tags.head(25).rename('games').to_frame())
print('Тегов на игру: медиана', games.tag_count.median(), '| p90', games.tag_count.quantile(.9), '| без тегов', int((games.tag_count==0).sum()))
tag_sets = {tag:set(grp.package_name) for tag,grp in tag_links.groupby('label')}
rows=[]
for a in top_tags.index:
    for b in top_tags.index:
        if a >= b: continue
        support = len(tag_sets[a]&tag_sets[b])
        if support >= 100:
            lift = (support/len(games))/((len(tag_sets[a])/len(games))*(len(tag_sets[b])/len(games)))
            rows.append({'a':a,'b':b,'support':support,'lift':lift})
cooc = pd.DataFrame(rows).sort_values('lift',ascending=False)
display(cooc.head(25).round(3))
""")
code("""
focus = ['Судоку','Кроссворды','Поиск слов','Три в ряд','Пасьянс маджонг','Стрельба по шарикам','Поиск отличий','Поиск выхода','Арканоид','Совмещение предметов','Idle-игра','Пиксельная графика']
heat = pd.crosstab(tag_links.label, tag_links.merge(games[['package_name','main_category']], on='package_name').main_category)
heat = heat.reindex(focus).fillna(0)
heat = heat.loc[:, heat.sum().sort_values(ascending=False).index]
fig, ax = plt.subplots(figsize=(11,6))
im = ax.imshow(heat, aspect='auto', cmap='Blues')
ax.set_xticks(range(len(heat.columns)), heat.columns, rotation=45, ha='right'); ax.set_yticks(range(len(heat.index)), heat.index)
ax.set_title('Тег × жанр: абсолютное число карточек')
fig.colorbar(im, ax=ax, shrink=.7); fig.tight_layout(); fig.savefig(FIG/'05_tag_genre.png'); plt.show()
""")

md("""
## 8. Свежесть и скорость

`velocity = monthly_downloads / downloads_min` — доля нижней границы накопленных установок, набранная за месяц. Это не скорость в строгом смысле: знаменатель округлён вверх, возраст игры неизвестен. Децили показывают распределение, а не прогноз.
""")
code("""
games['velocity'] = games.monthly_downloads / games.downloads_min.replace(0,np.nan)
games['update_age_days'] = (pd.Timestamp.now(tz='UTC') - games.app_updated_at).dt.days
games['update_age_bin'] = pd.cut(games.update_age_days, [-1,30,90,180,365,730,np.inf], labels=['≤30д','31–90д','91–180д','181–365д','1–2г','>2г'])
display(games.groupby('update_age_bin', observed=True).agg(games=('package_name','size'), median_monthly=('monthly_downloads','median'), median_votes=('rating_votes','median')))
vel = games.dropna(subset=['velocity']).copy()
vel['decile'] = pd.qcut(vel.velocity, 10, duplicates='drop')
print('velocity известен у', len(vel), 'игр; медиана', round(vel.velocity.median(),4))
display(vel.groupby('decile', observed=True).agg(games=('package_name','size'), median_velocity=('velocity','median'), median_monthly=('monthly_downloads','median')).round(4))
fig, ax = plt.subplots(figsize=(8,4))
vel.velocity.clip(upper=vel.velocity.quantile(.99)).hist(bins=50, ax=ax, color='#1e88fb')
ax.set(xlabel='monthly / downloads_min (обрезка на p99)', ylabel='Игр', title='Скорость: длинный правый хвост')
fig.tight_layout(); fig.savefig(FIG/'06_velocity.png'); plt.show()
""")

md("""
## 9. Коридор и отсев

Порядок правил фиксирован: R1 18+ → R2 агрегатор → R3 мод/чит → R4 SEO → R5 бренд. Бренды проверяются по названию, пакету и краткому описанию. Одна карточка получает только первое сработавшее правило. R6 (издатель ≥20 игр) и R7 (TV) — флаги, не отсев. Общие механики (судоку, маджонг, пасьянс, три в ряд) не запрещены; запрещены только клоны перечисленных брендов.

**Важно:** 22 — это технически готовый пул, а не доказательство всех критериев. Контентный скрин исключает агрегаторы, социальные сервисы, компиляции и заведомо тяжёлые проекты; «дыра в жанре» проверяется отдельно в §10.
""")
code("""
corridor, clean, excluded = apply_rules(games)
proof_pool = clean[(clean.rating_votes >= MIN_RATING_VOTES) & (clean.file_size < MAX_PACKAGE_MIB*MIB)].copy()
funnel = pd.DataFrame([
 ['Коридор 10–100k monthly', len(corridor)],
 ['Без 18+', int((corridor.age_rating != '18+').sum())],
 ['+ без агрегаторов', int(((corridor.age_rating != '18+') & corridor.aggregator_info.isna()).sum())],
 ['+ без модов', int(((corridor.age_rating != '18+') & corridor.aggregator_info.isna() & ~corridor.name.str.contains(MOD_RE,na=False)).sum())],
 ['+ без SEO', int(((corridor.age_rating != '18+') & corridor.aggregator_info.isna() & ~corridor.name.str.contains(MOD_RE,na=False) & ~corridor.name.str.contains(SEO_RE,na=False)).sum())],
 ['+ без брендов (clean)', len(clean)],
 ['+ ≥20 оценок', int((clean.rating_votes >= MIN_RATING_VOTES).sum())],
 ['+ размер <150 МБ', len(proof_pool)],
], columns=['step','games'])
funnel['retained_pct'] = (funnel.games/funnel.games.iloc[0]*100).round(1)
display(funnel)
excluded.to_csv(OUT/'excluded.csv', index=False)
print('Отсев по правилам (первое сработавшее):'); display(excluded.groupby('rule').size())
print('Совпадающие признаки без учёта порядка: мод', int(corridor.name.str.contains(MOD_RE,na=False).sum()), '| агрегатор', int(corridor.aggregator_info.notna().sum()))
naive_mod = corridor.name.str.contains(r'мод|взлом|чит', case=False, na=False)
print('Наивный подстрочный поиск «мод/взлом/чит»: ', int(naive_mod.sum()), '— ложные срабатывания вроде «Эмодзи», «Модный салон», «Симулятор учителя» не считаем модами.')
for rule, grp in excluded.groupby('rule'):
    print('\\n', rule); display(grp.head(5)[['name','company_name','monthly_downloads','matched_token']])
""")
code("""
print('Флаги в пуле: incumbent_machine=', int(proof_pool.incumbent_machine.sum()), '| TV=', int(proof_pool.tv.sum()))
display(proof_pool.groupby('main_category').agg(games=('package_name','size'), median_monthly=('monthly_downloads','median'), median_votes=('rating_votes','median')).sort_values('games',ascending=False))
""")

md("""
## 10. Дыры в жанрах: экран, а не обещание свободной ниши

Для каждого специфического тега считаем D — медиану месячных скачиваний **внутри коридора 10–100k** и S — число коридорных карточек. Так рынок не размывается тысячами игр с нулевым наблюдаемым спросом. Сетка 4×4 показывает, сколько ниш проходят одновременно пороги спроса и тесноты. Пустая ячейка означает «в этой выборке ничего не прошло», а не «рынок пуст». Ближайшие непустые соседи показывают цену ослабления порога.
""")
code("""
niches = niche_table(games, tag_links)
niches = niches[~niches.tag.isin(BROAD_TAGS)]
D_grid = [10000,15000,25000,50000]; S_grid = [10,25,50,100]
grid = pd.DataFrame(index=[f'D ≥ {d}' for d in D_grid], columns=[f'S ≤ {s}' for s in S_grid])
for d in D_grid:
    for s in S_grid:
        grid.loc[f'D ≥ {d}', f'S ≤ {s}'] = int(((niches.corridor_median >= d) & (niches.corridor <= s)).sum())
display(grid)
print('Пример ближайшего непустого соседа к D≥25000, S≤10:')
display(niches[(niches.corridor_median >= 25000)].nsmallest(8,'corridor')[['tag','corridor','corridor_median','games','median_monthly']])
fig, ax = plt.subplots(figsize=(8,4))
for s in S_grid:
    counts = [int(((niches.corridor_median >= d) & (niches.corridor <= s)).sum()) for d in D_grid]
    ax.plot(D_grid, counts, marker='o', label=f'S ≤ {s}')
ax.set(xlabel='Порог медианного спроса коридора D', ylabel='Число ниш', title='Чувствительность к порогам: один кандидат ≠ свободная ниша')
ax.legend(frameon=False); fig.tight_layout(); fig.savefig(FIG/'07_gap_screen.png'); plt.show()
""")
code("""
known = coverage.dropna(subset=['declared']).copy()
known['observed_share_pct'] = known.observed/known.declared*100
known['gap_status'] = np.where(known.observed_share_pct <= 35, 'низкий охват — гипотеза headroom', 'высокий охват внутри жанра')
display(known[['main_category','observed','declared','observed_share_pct','gap_status']])
print('Без знаменателя (неизвестность, не свободная ниша):', coverage.loc[coverage.declared.isna(),'main_category'].tolist())
""")

md("""
## 11. Двенадцать кандидатов для подробного анализа

Это не готовые рекомендации запуска. Отбор намеренный, без составного скора: сначала ≥20 оценок, затем пакет <150 МБ, один специфический тег на кандидата (не более трёх игр на тег) и не более двух игр издателя. Контентный скрин убирает агрегаторы, социальные сервисы, компиляции и заведомо тяжёлые проекты. Бренды проверяются по названию, пакету и краткому описанию. Внутри этого правила — по числу оценок. Для каждой игры сохранены отдельные доказательства: спрос, размер, оценки, теснота тега и состояние жанра. `gap_screen_pass` — формальный проход экрана D≥10 000 и S≤25 внутри коридора; игры без прохода оставлены как контрольные примеры.
""")
code("""
technical_pool = clean[(clean.rating_votes >= MIN_RATING_VOTES) & (clean.file_size < MAX_PACKAGE_MIB*MIB)].copy()
shortlist_screen = technical_pool[technical_pool.package_name.isin(SHORTLIST_EXCLUDED)]
print('Технический пул:', len(technical_pool), '| контентный скрин:', len(shortlist_screen), '| короткий список:', len(technical_pool)-len(shortlist_screen))
display(shortlist_screen[['name','package_name','monthly_downloads','rating_votes','file_size']].assign(MB=lambda x:(x.file_size/MIB).round(1)))
candidates, ranked = choose_candidates(games, clean, tag_links)
assert len(candidates) == 12
candidates['size_mb'] = (candidates.file_size/MIB).round(1)
candidates['gap_evidence'] = candidates.main_category.map(known.set_index('main_category').gap_status).fillna('нет знаменателя — неизвестность')
candidates['selection_role'] = np.where(candidates.gap_screen_pass, 'проходит экран D×S', 'контроль: высокое доказательство, но не проходит D×S')
show = ['package_name','name','main_category','anchor_tag','monthly_downloads','rating_votes','size_mb','company_name','niche_corridor','niche_corridor_median','gap_screen_pass','selection_role']
display(candidates[show])
print('Проходят экран D×S:', int(candidates.gap_screen_pass.sum()), 'из', len(candidates), '| контрольных:', int((~candidates.gap_screen_pass).sum()))
candidates.drop(columns=['screenshots','device_types','markings','aggregator_info']).to_csv(OUT/'candidates.csv', index=False)
""")

md("""
## 12. Google Play: похожие игры, а не сопоставление в БД

Поиск независимый: 2–3 запроса на кандидата, дедупликация `appId`, затем карточка каждого уникального хита. Порядок поиска — не рейтинг популярности. Установки — накопленная нижняя граница, не месячный спрос. Отсутствие игры в RuStore этим поиском не доказывается. Полный кэш и ошибки — в `eda/data/gp/`.
""")
code("""
if (OUT/'gp_summary.csv').exists():
    gp_summary = pd.read_csv(OUT/'gp_summary.csv')
    gp_hits = pd.read_csv(OUT/'gp_hits.csv')
    assert set(gp_summary.package_name) == set(candidates.package_name)
    gp_show = ['candidate_name','anchor_tag','unique_similar_games','median_min_installs','p90_min_installs',
               'share_min_installs_ge_100k','share_min_installs_ge_1m','median_score','median_ratings',
               'share_ad_supported','share_offers_iap','same_developer_hits','card_failures']
    display(gp_summary[gp_show].round(3))
    print('Всего наблюдений карточек:', len(gp_hits), '| ошибок карточек:', int(gp_summary.card_failures.sum()),
          '| не найдено:', int(gp_summary.cards_not_found.sum()), '| ошибок поиска:', int(gp_summary.search_failures.sum()))
    print('Оговорки: порядок поиска не рейтинг; minInstalls — накопленная нижняя граница; это аналоги, не подтверждённые соответствия.')
else:
    print('Google Play разбор ещё не готов; ячейка не выполняет сетевых запросов.')
""")

md("""
## 13. Витринные скриншоты: что можно и нельзя увидеть

Кадры только с витрины RuStore; телефон и установка игр не используются. По кадрам оцениваются композиция, класс сложности ассетов (L1 примитивы/текст, L2 2D-спрайты, L3 3D-модели), UI, видимые признаки монетизации и дефекты. **Нельзя** судить об ощущении от игры, производительности, длине сессии, удержании, реальной частоте рекламы и о том, не рескин ли это шаблона. Каждое утверждение привязано к номерам кадров.
""")
code("""
if (OUT/'visual_notes.csv').exists():
    visual = pd.read_csv(OUT/'visual_notes.csv')
    assert set(visual.package_name) == set(candidates.package_name)
    display(visual[['name','asset_class','ui_density','monetization_evidence','solo_feasibility','evidence_ordinals']])
    missing_evidence = visual[visual.evidence_ordinals.fillna('').astype(str).str.strip() == '']
    print('Заметок без evidence_ordinals:', len(missing_evidence))
else:
    print('Визуальные заметки ещё не готовы.')
""")

md("""
## 14. Выводы: наблюдение → число → значение → проверка

Факт — свойство этого снимка. Гипотеза — объяснение или продуктовое предположение, которое нужно проверять отдельно.
""")
code("""
corr_main = corr.set_index('pair')
rho_month_votes = corr_main.loc['monthly_downloads ↔ rating_votes','spearman']
rho_pos = poscorr[(poscorr['sample']=='all') & (poscorr.genre=='puzzle')].rho.iloc[0]
findings = pd.DataFrame([
 ['Факт', f'В выборке {len(games)} игр, но знаменатель известен лишь у {coverage.declared.notna().sum()} из {len(coverage)} жанров', 'Головоломки покрыты ~10%, словесные ~92%', 'Нельзя экстраполировать долю рынка на все жанры', 'Догрузить недостающие жанры и страницы', '§1: покрытие'],
 ['Факт', f'Top 1% игр дают {top1*100:.1f}% месячных скачиваний; медиана {np.median(values):.0f}', 'Среднее по каталогу не описывает типичную игру', 'Ориентироваться на коридор, а не на топ-1', 'Сравнить candidate niche с её D и S', '§4: кривая Лоренца'],
 ['Факт', f'Spearman monthly↔оценки = {rho_month_votes:.3f}; BH q={corr_main.loc["monthly_downloads ↔ rating_votes","q_BH"]:.3g}', 'Число оценок — доказательство, но не гарантия спроса', 'Использовать ≥20 как технический порог, не как прогноз', 'Проверить маленький прототип на удержание', '§5: корреляции'],
 ['Факт', f'Spearman позиция↔monthly в головоломках = {rho_pos:.3f}; внутри коридора связь слабее', 'Позиция популярности плохо работает внутри ниши', 'Не отбирать игру только по высокому месту в списке', 'Смотреть механику и витрину', '§5: позиция'],
 ['Факт', f'Пула после правил: {len(corridor)} → {len(proof_pool)}; отсеяно {len(excluded)}', 'Значительная часть коридора — служебные/SEO/брендовые карточки', 'Не считать каждую карточку отдельным продуктовым предложением', 'Ручная проверка excluded.csv', '§9: воронка, excluded.csv'],
 ['Факт', f'Агрегаторов в коридоре {int(corridor.aggregator_info.notna().sum())}, их monthly доля {corridor.loc[corridor.aggregator_info.notna(),"monthly_downloads"].sum()/corridor.monthly_downloads.sum()*100:.1f}%', 'В новом коридоре агрегаторы дают заметную долю спроса', 'Искать прямые игры студий, а не только крупные бренды', 'Проверить 12 карточек в магазине', '§6, §9: издатели'],
 ['Гипотеза', '12 кандидатов имеют ≥20 оценок и пакет <150 МБ', 'Порог допуска ослаблен ради амбициозного коридора; малый пакет больше не доказывает простоту', 'Сначала отсеять тяжёлый контент визуально, затем оценивать соло-прототип', 'Визуальный разбор и оценка объёма ассетов', '§11–13'],
 ['Гипотеза', f'{int(candidates.gap_screen_pass.sum())} из 12 кандидатов проходят экран D≥10000, S≤25 внутри коридора', 'Это отдельный сигнал, а не доказательство свободной ниши', 'Сначала проверять проходящие экран, контрольные — для сравнения', 'Google Play, витрина и ручной поиск в RuStore', '§10–12'],
], columns=['type','observation_number','meaning','for_my_game','how_to_verify','source'])
display(findings)
findings.to_csv(OUT/'findings.csv', index=False)
""")
code("""
print('Готово. Основные артефакты:')
for path in [OUT/'excluded.csv', OUT/'candidates.csv', OUT/'findings.csv', OUT/'gp_summary.csv', OUT/'gp_hits.csv', OUT/'visual_notes.csv']:
    print(path, path.stat().st_size if path.exists() else 'not ready', 'bytes' if path.exists() else '')
print('Графики:', len(list(FIG.glob('*.png'))))
""")

nb.cells = cells
nbf.write(nb, ROOT / "rustore_eda.ipynb")
print(f"Notebook written: {len(cells)} cells")

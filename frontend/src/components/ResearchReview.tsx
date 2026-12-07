import {useRef, useState} from "react";
import {num} from "../format";
import {researchApi, type AnalogLimit, type Candidate, type Card, type Relation, type Similarity, type Target} from "../researchApi";

const labels: Record<Relation, string> = {
  clone: "Полный клон", analog: "Близкий аналог", uncertain: "Спорный случай", unrelated: "Нерелевантная игра",
};

type GameMap = Map<string, Card>;

function Image({card}: {card?: Card}) {
  const sources = [...new Set([card?.screenshots?.[0]?.url, card?.icon_url].filter(
    (source): source is string => !!source && /^https?:\/\//.test(source),
  ))];
  const [unavailable, setUnavailable] = useState<string[]>([]);
  const source = sources.find(url => !unavailable.includes(url));
  return <div className={`research-cover ${source === card?.icon_url ? "icon" : ""}`}>
    {source ? <a href={source} target="_blank" rel="noreferrer" aria-label="Открыть изображение игры">
      <img src={source} loading="lazy" decoding="async" alt=""
        onError={() => setUnavailable(urls => [...urls, source])} />
    </a> : <span aria-label="Изображение недоступно">◇<small>Нет изображения в карточке</small></span>}
  </div>;
}

function StoreTitle({card, pkg}: {card?: Card; pkg: string}) {
  return <h3><a href={card?.url ?? `https://www.rustore.ru/catalog/app/${encodeURIComponent(pkg)}`}
    target="_blank" rel="noreferrer">{card?.name || pkg}</a></h3>;
}

function Metrics({card}: {card?: Card}) {
  return <dl className="research-tile-metrics">
    <div><dt>Скачиваний / мес.</dt><dd>{num(card?.monthly_downloads)}</dd></div>
    <div><dt>Рейтинг</dt><dd>{card?.rating_avg == null ? "—" : card.rating_avg.toLocaleString("ru-RU", {maximumFractionDigits: 2})}
      {card?.rating_votes != null && <span className="dim"> ({num(card.rating_votes)})</span>}</dd></div>
    <div><dt>Размер</dt><dd>{card?.file_size == null ? "—" :
      `${(card.file_size / 1e6).toLocaleString("ru-RU", {maximumFractionDigits: 1})} МБ`}</dd></div>
    <div><dt>Возраст</dt><dd>{card?.age_rating || "—"}</dd></div>
  </dl>;
}

type DeckGame = {package: string; relation: Relation | "seed"; target?: Target};

const targetStatus: Record<string, string> = {
  pending: "В очереди", running: "Идёт анализ", done: "Готово", failed: "Сбой", blocked: "Заблокирован",
  skipped: "Пропущен", cancelled: "Отменён",
};

const deckFilters = {
  all: "Все игры", work: "В выборке", analog: "Близкие аналоги", clone: "Полные клоны",
} as const;

export function WorkDeck({candidate, games, targets, ready, scope}: {
  candidate: Candidate; games: GameMap; targets: Target[]; ready: number | null;
  scope?: {busy: boolean; confirm: (analogs: string[], limit: AnalogLimit) => void};
}) {
  const track = useRef<HTMLDivElement>(null);
  const [limit, setLimit] = useState<AnalogLimit>(5);
  const [manual, setManual] = useState<Set<string> | null>(null);
  const [kind, setKind] = useState<keyof typeof deckFilters>("all");
  const ranked = candidate.ranked_analogs;
  const clones = candidate.classified.filter(game => game.relation === "clone");
  const byTarget = new Map(targets.map(target => [target.package, target]));
  const shortlisted = targets.length ? ranked.filter(pkg => byTarget.has(pkg)) :
    manual && scope ? ranked.filter(pkg => manual.has(pkg)) : ranked.slice(0, limit);
  const included = new Set([candidate.package, ...shortlisted]);
  const deck: DeckGame[] = [
    {package: candidate.package, relation: "seed", target: byTarget.get(candidate.package)},
    ...ranked.map(packageName => ({
      package: packageName, relation: "analog" as const, target: byTarget.get(packageName),
    })),
    ...clones,
  ];
  const shown = deck.filter(game => kind === "all" ||
    (kind === "work" ? included.has(game.package) : game.relation === kind));
  const move = (offset: number) => track.current?.scrollBy({left: offset * track.current.clientWidth * 0.9});
  return <section className="panel research-section research-work">
    <div className="research-heading">
      <div><h2>{scope ? "Отбор для глубокого анализа" : targets.length ?
        "Выборка и исключённые игры" : "Предварительная выборка для анализа"}</h2>
        <p className="dim">{candidate.card.name}</p>
      </div>
      <div className="research-actions research-carousel-nav">
        {candidate.classified.length > 0 && <button className="btn" onClick={() => {
          const reviews = document.getElementById(`similarity-${candidate.package}`) as HTMLDetailsElement | null;
          if (!reviews) return;
          reviews.open = true;
          reviews.querySelector("summary")?.focus({preventScroll: true});
          reviews.scrollIntoView({block: "start"});
        }}>Проверить оценки</button>}
        <button className="btn" aria-label="Предыдущие игры" onClick={() => move(-1)}>←</button>
        <button className="btn" aria-label="Следующие игры" onClick={() => move(1)}>→</button>
      </div>
    </div>
    <div className="research-work-stats">
      <div><strong>{num(included.size)}</strong><span>Всего в выборке</span></div>
      <div><strong>{num(shortlisted.length)} / {num(ranked.length)}</strong><span>Близкие аналоги</span></div>
      <div><strong>{num(clones.length)}</strong><span>Полные клоны исключены</span></div>
      {targets.length ? <div><strong>{num(ready)} / {num(targets.length)}</strong><span>Анализ завершён</span></div> :
        <div><strong>{num(candidate.counts.uncertain ?? 0)}</strong><span>Спорные случаи</span></div>}
    </div>
    {scope && <>
      <p>Аналоги отсортированы по рейтингу. При равном рейтинге учитываются число оценок и скачивания за месяц. Исходная игра входит в выборку сверх лимита.</p>
      <div className="research-actions research-scope-controls">
        <label>Лимит аналогов <select value={limit} disabled={scope.busy} onChange={event => {
          setLimit(event.target.value === "10" ? 10 : 5);
          setManual(null);
        }}><option value={5}>5</option><option value={10}>10</option></select></label>
        {manual && <button className="btn" disabled={scope.busy} onClick={() => setManual(null)}>Восстановить топ по рейтингу</button>}
        <button className="btn research-primary" disabled={scope.busy}
          onClick={() => scope.confirm(shortlisted, limit)}>Подтвердить список</button>
      </div>
    </>}
    <div className="research-actions research-filters" aria-label="Фильтр игр для анализа">
      {(Object.keys(deckFilters) as (keyof typeof deckFilters)[]).map(value => <button key={value} className="btn"
        aria-pressed={kind === value} onClick={() => {setKind(value); track.current?.scrollTo({left: 0});}}>
        {deckFilters[value]}{value === "clone" && ` · ${num(clones.length)}`}
      </button>)}
    </div>
    {shown.length ? <div className="research-deck" ref={track} tabIndex={0} aria-label="Карусель игр исследования">
      {shown.map(game => {
        const card = games.get(game.package);
        const job = game.target?.job_status;
        const chosen = included.has(game.package);
        return <article className={`research-game-tile${game.relation === "clone" ? " research-clone-tile" : ""}`} key={game.package}>
          <Image card={card} />
          <div className="research-tile-body">
            <span className={`research-match ${game.relation}`}>{game.relation === "seed" ? "Исходная игра" : labels[game.relation]}</span>
            <StoreTitle card={card} pkg={game.package} />
            <Metrics card={card} />
            {game.relation === "clone" && <p className="research-excluded">Исключён из анализа</p>}
            {scope && game.relation === "analog" && <label className="research-include">
              <input type="checkbox" checked={chosen} disabled={scope.busy || (!chosen && shortlisted.length >= limit)}
                aria-label={`Включить в анализ: ${card?.name || game.package}`}
                onChange={event => {
                  const next = new Set(shortlisted);
                  if (event.target.checked) next.add(game.package); else next.delete(game.package);
                  setManual(next);
                }} />
              Включить в анализ
            </label>}
            {!scope && game.relation === "analog" && !chosen && <p className="dim">Вне выборки</p>}
            {game.target && <p className="dim">{game.target.result_status === "partial" ? "Частичный результат" :
              job ? targetStatus[job] : "Ожидает запуска"}</p>}
          </div>
        </article>;
      })}
    </div> : <p className="empty">В этой категории игр нет.</p>}
  </section>;
}

function ReviewTile({id, candidate, row, card, editable, onSaved}: {
  id: number; candidate: string; row: Similarity; card?: Card; editable: boolean; onSaved: () => void;
}) {
  const [draft, setDraft] = useState<Similarity | null>(null);
  const [before, setBefore] = useState<Similarity | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const save = async () => {
    if (!draft || !before || !draft.note.trim()) return;
    setBusy(true);
    setError("");
    try {
      await researchApi.reviewRelation(id, candidate, before, draft.relation, draft.note);
      setDraft(null);
      onSaved();
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };
  return <article className="research-game-tile">
    <Image card={card} />
    <div className="research-tile-body">
      <span className={`research-match ${row.relation}`}>{labels[row.relation]}</span>
      <StoreTitle card={card} pkg={row.package} />
      <span className="dim research-package">{row.package}</span>
      <p className="research-text">{row.note}</p>
      {editable && (draft ? <form className="research-review-form" onSubmit={e => {e.preventDefault(); void save();}}>
        <label>Оценка<select value={draft.relation} disabled={busy}
          onChange={e => setDraft({...draft, relation: e.target.value as Relation})}>
          {Object.entries(labels).map(([value,label]) => <option value={value} key={value}>{label}</option>)}
        </select></label>
        <label>Обоснование<textarea required maxLength={10000} rows={4} value={draft.note} disabled={busy}
          onChange={e => setDraft({...draft, note: e.target.value})} /></label>
        {error && <p role="alert" className="err">{error}</p>}
        <div className="research-actions">
          <button className="btn research-primary" disabled={busy || !draft.note.trim()}>Сохранить</button>
          <button type="button" className="btn" disabled={busy} onClick={() => setDraft(null)}>Отмена</button>
        </div>
      </form> : <button className="btn" onClick={() => {setError(""); setBefore(row); setDraft(row);}}>Изменить оценку</button>)}
    </div>
  </article>;
}

export function SimilarityReview({id, candidate, games, editable, onSaved, multiple}: {
  id: number; candidate: Candidate; games: GameMap; editable: boolean; onSaved: () => void; multiple: boolean;
}) {
  const [kind, setKind] = useState<"work" | "all" | Relation>("work");
  const [query, setQuery] = useState("");
  const [limit, setLimit] = useState(24);
  const term = query.trim().toLocaleLowerCase("ru-RU");
  const shown = candidate.classified.filter(row => {
    const matchesKind = kind === "all" || row.relation === kind ||
      (kind === "work" && row.relation === "analog");
    return matchesKind && `${games.get(row.package)?.name ?? ""} ${row.package}`.toLocaleLowerCase("ru-RU").includes(term);
  });
  const count = (relation: Relation) => candidate.counts[relation] ?? 0;
  return <details className="panel research-section research-review" id={`similarity-${candidate.package}`}>
    <summary>Оценки сходства {multiple ? `· ${candidate.card.name} ` : ""}· {num(candidate.classified.length)}</summary>
    <p className="dim">{editable
      ? "Исправьте тип и обоснование. Если откроется новая ветка рекомендаций, исследование вернётся к сбору."
      : "Оценки зафиксированы для глубокого анализа."}</p>
    <div className="research-actions">
      <input type="search" aria-label="Поиск по оценкам сходства" placeholder="Название или пакет" value={query}
        onChange={e => {setQuery(e.target.value); setLimit(24);}} />
      <select aria-label="Тип сходства" value={kind}
        onChange={e => {setKind(e.target.value as typeof kind); setLimit(24);}}>
        <option value="work">Доступны для отбора · {num(count("analog"))}</option>
        <option value="all">Все оценки · {num(candidate.classified.length)}</option>
        {Object.entries(labels).map(([value,label]) =>
          <option value={value} key={value}>{label} · {num(count(value as Relation))}</option>)}
      </select>
      <span className="dim">{num(Math.min(limit, shown.length))} из {num(shown.length)}</span>
    </div>
    {shown.length ? <div className="research-review-grid">
      {shown.slice(0, limit).map(row => <ReviewTile key={row.package} id={id} candidate={candidate.package}
        row={row} card={games.get(row.package)} editable={editable} onSaved={onSaved} />)}
    </div> : <p className="empty">Оценки по этому фильтру отсутствуют.</p>}
    {shown.length > limit && <button className="btn" onClick={() => setLimit(n => n + 24)}>Показать ещё</button>}
  </details>;
}

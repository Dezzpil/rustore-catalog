import { useEffect, useState, type FormEvent } from "react";
import { analysisApi, api, type AnalysisResultDetail, type Category } from "../api";
import { dateTime, num } from "../format";
import { SimilarityReview, WorkDeck } from "../components/ResearchReview";
import {
  researchApi, type Card, type Observation, type Phase, type Report,
  type ResearchDetail, type Stage, type Summary,
} from "../researchApi";
import "../research.css";

const stageLabels: Record<Stage, string> = {
  shortlist: "Отбор кандидатов", collect: "Сбор аналогов", choose: "Ожидает выбора игры",
  deep: "Глубокий анализ", idea: "Продуктовая идея", complete: "Завершено",
};
const displayStage = (run: Summary) => run.stage === "deep" && !run.analysis_scope_confirmed
  ? "Отбор для глубокого анализа"
  : stageLabels[run.stage];

const cardLabels: Record<Observation["status"], string> = {
  found: "Рекомендации сохранены", empty: "Пустой список", no_section: "Блок отсутствует",
  unavailable: "Карточка недоступна",
};
const jobLabels: Record<string, string> = {
  pending: "В очереди", running: "Идёт анализ", done: "Готово", failed: "Сбой", blocked: "Заблокирован",
  skipped: "Пропущен", cancelled: "Отменён",
};
const closedJobStatuses = ["done", "failed", "blocked", "skipped", "cancelled"];
const eventLabels: Record<string, string> = {
  created: "Подготовка выборки", shortlist: "Отбор кандидатов", card: "Проверка карточки",
  analysis_scope_confirmed: "Подтверждён список для анализа", analysis_scope_prepared: "Полные клоны исключены из очереди",
  relation: "Оценка сходства", relation_reviewed: "Ручная правка оценки", media: "Добавлены обложки", collection_finished: "Обход завершён", selected: "Подтверждён выбор",
  analysis_queued: "Разбор в очереди", analysis_status: "Результат разбора",
  analysis_conflict: "Конфликт задач", deep_finished: "Глубокий анализ закрыт",
  frame_review: "Разбор кадров",
  asset: "Добавлено изображение", report: "Сохранён итоговый отчёт",
};

const frameStateLabels: Record<string, string> = {
  closed: "закрыто кадрами", confirmed: "подтверждено кадрами",
  caveat: "частично, правило ненаблюдённое", open: "не закрыто",
};

type FrameCheck = {state?: string; frames?: string[]; note?: string};

function FrameReview({detail}: {detail: Record<string, unknown>}) {
  const games = (detail.games ?? {}) as Record<string, Record<string, FrameCheck>>;
  return (
    <div>
      {Object.entries(games).map(([pkg, checks]) => (
        <div key={pkg}>
          <p><strong>{pkg}</strong></p>
          <ul>
            {Object.entries(checks).map(([name, check]) => (
              <li key={name}>
                {name}: {frameStateLabels[check.state ?? ""] ?? check.state}
                {check.frames?.length ? ` — кадры ${check.frames.join(", ")}` : ""}
                {check.note ? ` — ${check.note}` : ""}
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  );
}

function progress(done: number | null, total: number | null) {
  return total === null ? "—" : `${num(done)} / ${num(total)}`;
}

function usePoll<T>(load: () => Promise<T>, key: number | string, interval: number) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    const refresh = async () => {
      try {
        const result = await load();
        if (alive) { setData(result); setError(""); }
      } catch (e) {
        if (alive) setError(String((e as Error).message));
      } finally {
        if (alive) timer = setTimeout(refresh, interval);
      }
    };
    void refresh();
    return () => { alive = false; clearTimeout(timer); };
  }, [key, interval, revision]);
  return { data, error, refresh: () => setRevision(n => n + 1) };
}

function ResearchList() {
  const { data: rows, error } = usePoll(researchApi.list, "list", 8000);
  const [genres, setGenres] = useState<Category[]>([]);
  const [selected, setSelected] = useState(["puzzle"]);
  const [createError, setCreateError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    api.categories().then(setGenres).catch(e => setCreateError(String(e.message)));
  }, []);
  const create = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setCreateError("");
    try {
      const row = await researchApi.create({genres: selected});
      location.hash = `/researches/${row.id}`;
    } catch (err) {
      setCreateError((err as Error).message);
    } finally { setBusy(false); }
  };
  return <div className="research-page">
    <h1>Исследования</h1>
    <details className="panel research-section">
      <summary>Новое исследование по жанру</summary>
      <form className="research-form" onSubmit={create}>
        <fieldset>
          <legend>Жанры</legend>
          <div className="research-genres">{genres.map(g => <label key={g.id}>
            <input type="checkbox" checked={selected.includes(g.id)} onChange={e =>
              setSelected(e.target.checked ? [...selected, g.id] : selected.filter(id => id !== g.id))} />
            {g.name ?? g.id}
          </label>)}</div>
        </fieldset>
        <p className="dim">1 000–100 000 скачиваний за месяц · до 200 МБ · младше 12+</p>
        <button className="btn research-primary" disabled={busy || !selected.length || !genres.length}>Создать исследование</button>
        {createError && <p className="err" role="alert">{createError}</p>}
      </form>
    </details>
    {error && <p className="err" role="alert">{error}</p>}
    {rows === null && !error && <p className="empty">Загрузка…</p>}
    {rows?.length === 0 && <p className="empty">Исследований пока нет. Создайте исследование по жанру или из карточки игры.</p>}
    {!!rows?.length && <div className="panel research-table">
      <div className="table-wrap">
        <table>
          <thead><tr>
            <th>Исследование</th><th>Дата создания</th><th>Параметры</th><th>Статус</th><th>Кандидаты</th>
            <th>Проверено</th><th>В очереди</th><th>Клоны / аналоги</th><th>Глубокий анализ</th>
          </tr></thead>
          <tbody>{rows.map(row => <SummaryRow key={row.id} row={row} />)}</tbody>
        </table>
      </div>
    </div>}
  </div>;
}

function SummaryRow({row}: {row: Summary}) {
  const c = row.counts;
  return <tr>
    <td><a href={`#/researches/${row.id}`}>{row.title}</a><div className="dim">№{row.id}</div></td>
    <td>{dateTime(row.created_at)}</td>
    <td>{row.seed_package ? <span>{row.seed_package}</span> :
      <span>{row.title}<br /><span className="dim">1 000–100 000/мес. · ≤200 МБ · младше 12+</span></span>}</td>
    <td><span className={`research-stage ${row.stage}`}>{displayStage(row)}</span></td>
    <td>{num(c.candidates)}</td><td>{num(c.checked)}</td><td>{num(c.pending)}</td>
    <td>{c.clones === null ? "—" : `${num(c.clones)} / ${num(c.analogs)}`}</td>
    <td>{progress(c.done, c.total)}</td>
  </tr>;
}

function Prompt({id, phase, title}: {id: number; phase: Phase; title: string}) {
  const [text, setText] = useState("");
  const [status, setStatus] = useState("");
  const [open, setOpen] = useState(false);
  useEffect(() => {
    let alive = true;
    fetch(researchApi.prompt(id, phase)).then(res => {
      if (!res.ok) throw new Error(`Промпт недоступен (${res.status})`);
      return res.text();
    }).then(text => { if (alive) setText(text); })
      .catch(e => { if (alive) setStatus(e.message); });
    return () => { alive = false; };
  }, [id, phase]);
  const copy = async () => {
    try { await navigator.clipboard.writeText(text); setStatus("Промпт скопирован"); }
    catch { setOpen(true); setStatus("Выделите текст промпта и скопируйте его"); }
  };
  return <section className="panel research-section">
    <h2>{title}</h2>
    <div className="research-actions">
      <button className="btn research-primary" disabled={!text} onClick={() => void copy()}>Копировать промпт</button>
      <a className="btn" href={researchApi.prompt(id, phase, true)} download>Скачать .txt</a>
      <button className="btn" disabled={!text} aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? "Свернуть текст" : "Показать текст"}
      </button>
    </div>
    {open && <pre className="research-pre">{text}</pre>}
    {status && <span role="status" className="dim">{status}</span>}
  </section>;
}

function CatalogSnapshot({run}: {run: ResearchDetail}) {
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("all");
  const [limit, setLimit] = useState(40);
  if (!run.genres.length) return null;
  const rows = run.games.filter(g => g.eligibility !== "discovered");
  const count = (status: string) => rows.filter(g => g.eligibility === status).length;
  const visible = rows.filter(g => (filter === "all" || g.eligibility === filter) &&
    `${g.card.name} ${g.package}`.toLowerCase().includes(query.trim().toLowerCase()))
    .sort((a, b) => (b.card.monthly_downloads ?? -1) - (a.card.monthly_downloads ?? -1));
  return <details className="panel research-section" open={run.stage === "shortlist" ? true : undefined}>
    <summary>Исходная выборка · {num(rows.length)} игр</summary>
    <p className="dim">Подходят {num(count("eligible"))} · исключены {num(count("excluded"))} · неполные данные {num(count("unknown"))}</p>
    <div className="research-actions">
      <input aria-label="Поиск по выборке" placeholder="Найти игру" value={query} onChange={e => { setQuery(e.target.value); setLimit(40); }} />
      <select aria-label="Статус отбора" value={filter} onChange={e => { setFilter(e.target.value); setLimit(40); }}>
        <option value="all">Все игры</option><option value="eligible">Подходят</option>
        <option value="excluded">Исключены</option><option value="unknown">Неполные данные</option>
      </select>
    </div>
    <div className="table-wrap"><table>
      <thead><tr><th>Игра</th><th>За месяц</th><th>МБ</th><th>Возраст</th><th>Данные от</th><th>Решение</th></tr></thead>
      <tbody>{visible.slice(0, limit).map(g => <tr key={g.package}>
        <td><StoreLink card={g.card} pkg={g.package} /></td><td>{num(g.card.monthly_downloads)}</td>
        <td>{g.card.file_size == null ? "—" : (g.card.file_size / 1e6).toFixed(1)}</td><td>{g.card.age_rating || "—"}</td>
        <td>{dateTime(g.card.fetched_at)}</td><td>{g.reasons.join("; ") || "Подходит"}</td>
      </tr>)}</tbody>
    </table></div>
    {!visible.length && <p className="empty">Игры не найдены.</p>}
    {visible.length > limit && <button className="btn" onClick={() => setLimit(n => n + 40)}>Показать ещё</button>}
  </details>;
}

function StoreLink({card, pkg}: {card?: Card; pkg: string}) {
  return <a href={card?.url ?? `https://www.rustore.ru/catalog/app/${encodeURIComponent(pkg)}`}
    target="_blank" rel="noreferrer">{card?.name ?? pkg}</a>;
}

function Recommendations({run, games}: {run: ResearchDetail; games: Map<string, Card>}) {
  const [filter, setFilter] = useState("");
  const candidate = run.candidates.find(c => c.package === filter);
  const visible = candidate ? run.cards.filter(row => candidate.checked.includes(row.package)) : run.cards;
  if (!run.cards.length) return null;
  return <details className="panel research-section">
    <summary>Карточки и рекомендации · {num(run.cards.length)}</summary>
    <label className="research-actions">Кандидат
      <select value={filter} onChange={e => setFilter(e.target.value)}>
        <option value="">Все кандидаты</option>{run.candidates.map(c =>
          <option key={c.package} value={c.package}>{c.card.name}</option>)}
      </select>
    </label>
    {visible.map(card => <details className="research-item" key={card.package}>
      <summary>{games.get(card.package)?.name ?? card.package} · {cardLabels[card.status]}</summary>
      <p className="dim">{dateTime(card.observed_at)} · {card.source === "android" ? "RuStore для Android" : "Веб-каталог"}</p>
      <p className="research-text">{card.note}</p>
      <div className="research-actions">
        <StoreLink card={games.get(card.package)} pkg={card.package} />
        {card.asset_id && <a href={researchApi.asset(run.id, card.asset_id)} target="_blank" rel="noreferrer">Скриншот блока</a>}
      </div>
      {card.recommendations.length > 0 && <ol>{card.recommendations.map(pkg =>
        <li key={pkg}><StoreLink card={games.get(pkg)} pkg={pkg} /></li>)}</ol>}
      {card.unresolved.length > 0 && <ul>
        {card.unresolved.map(entry => <li key={entry.position}>
          Позиция {entry.position} · {entry.name}<div className="dim">{entry.note}</div>
        </li>)}
      </ul>}
    </details>)}
    {run.assets.some(asset => asset.tool === "rustore") && <details className="research-item">
      <summary>Скриншоты карточек RuStore</summary>
      <ul>{run.assets.filter(asset => asset.tool === "rustore").map(asset => <li key={asset.id}>
        <a href={researchApi.asset(run.id, asset.id)} target="_blank" rel="noreferrer">{asset.caption}</a>
      </li>)}</ul>
    </details>}
  </details>;
}

function AnalysisEvidence({id}: {id: number}) {
  const [open, setOpen] = useState(false);
  const [record, setRecord] = useState<AnalysisResultDetail | null>(null);
  const [error, setError] = useState("");
  const toggle = async (next: boolean) => {
    setOpen(next);
    if (!next || record) return;
    try { setRecord(await analysisApi.result(id)); }
    catch (e) { setError((e as Error).message); }
  };
  return <details onToggle={e => void toggle(e.currentTarget.open)}>
    <summary>Данные и скриншоты</summary>
    {open && !record && <p>{error || "Загрузка…"}</p>}
    {record && <><div className="research-gallery">
      {record.evidence.filter(e => e.kind === "frame" && !e.suppressed && e.path).map(e => {
        const url = `/api/analysis/results/${id}/evidence/${encodeURIComponent(e.evidence_id)}`;
        return <a href={url} key={e.evidence_id} target="_blank" rel="noreferrer">
          <img loading="lazy" src={url} alt={e.caption || e.evidence_id} />
          <span>{e.caption || e.evidence_id}</span>
        </a>;
      })}
    </div><details><summary>Структурированные наблюдения</summary>
      <pre className="research-pre">{JSON.stringify(record.raw, null, 2)}</pre>
    </details></>}
  </details>;
}

const reportSections = {
  overview: "Описание", mechanics: "Суть и особенности механик", common_mechanics: "Общие механики аналогов",
  mechanic_variations: "Вариации", visuals: "Визуальная часть и интерфейс", screens: "Экраны", ads: "Реклама",
  weaknesses: "Слабые места аналогов", missing: "Чего не хватает", differentiators: "Чем отличиться",
  keep: "Что сохранить", improve: "Что улучшить",
} as const;

function ProductReport({run, report}: {run: ResearchDetail; report: Report}) {
  return <article className="research-report">
    <p className="dim">Версия от {dateTime(report.created_at)}</p>
    {Object.entries(reportSections).map(([field, label]) => <section key={field}>
      <h3>{label}</h3><p className="research-text">{report.content[field as keyof typeof reportSections]}</p>
    </section>)}
    <h3>Концепты</h3>
    {report.content.concepts.map((concept, i) => <section className="research-item" key={i}>
      <h4>{concept.title}</h4><p className="research-text">{concept.description}</p>
      <div className="research-gallery concepts">{concept.asset_ids.map(id => {
        const asset = run.assets.find(row => row.id === id);
        const url = researchApi.asset(run.id, id);
        return <a key={id} href={url} target="_blank" rel="noreferrer">
          <img loading="lazy" src={url} alt={asset?.caption || concept.title} />
          {asset?.caption} <span className="dim">{asset?.tool}</span>
        </a>;
      })}</div>
    </section>)}
    {!!report.content.result_ids.length && <details>
      <summary>Исходные разборы · {report.content.result_ids.length}</summary>
      {report.content.result_ids.map(id => <details key={id} className="research-item">
        <summary>Разбор №{id}</summary><AnalysisEvidence id={id} />
      </details>)}
    </details>}
  </article>;
}

function ResearchPage({id}: {id: number}) {
  const {data: run, error, refresh} = usePoll(() => researchApi.get(id), id, 5000);
  const [selected, setSelected] = useState("");
  const [gaps, setGaps] = useState("");
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState("");
  const action = async (call: () => Promise<unknown>) => {
    setBusy(true);
    setActionError("");
    try { await call(); refresh(); }
    catch (e) { setActionError((e as Error).message); }
    finally { setBusy(false); }
  };
  if (!run) return <div className="research-page"><a href="#/researches">Все исследования</a>
    {error ? <p role="alert" className="err">{error}</p> : <p className="empty">Загрузка…</p>}
  </div>;
  const games = new Map(run.games.map(g => [g.package, g.card]));
  const c = run.counts;
  const canFinish = run.candidates.length > 0 && c.pending === 0;
  const active = run.targets.some(t => t.job_status === "running");
  const needsScope = run.stage === "deep" && !run.analysis_scope_confirmed;
  const targets = needsScope ? [] : run.targets;
  const closedTargets = run.targets.filter(t => closedJobStatuses.includes(t.job_status ?? "")).length;
  const featured = run.candidates.find(candidate => candidate.package === (run.selected_package || selected)) ?? run.candidates[0];
  const canReview = run.stage === "collect" || run.stage === "choose" ||
    (run.stage === "deep" && !active && (needsScope || run.targets.every(target => target.job_id === null)));
  return <div className="research-page">
    <a href="#/researches">Все исследования</a>
    <header className="research-heading">
      <div><h1>{run.title}</h1><p className="dim">Исследование №{id} · {dateTime(run.created_at)}</p></div>
      <span className={`research-stage ${run.stage}`}>{displayStage(run)}</span>
    </header>
    {(error || actionError) && <p className="err" role="alert">{actionError || error}</p>}
    {run.stage === "shortlist" && run.games.some(g => g.eligibility === "eligible") &&
      <Prompt key="shortlist" id={id} phase="shortlist" title="Промпт для отбора кандидатов" />}
    {run.stage === "shortlist" && !run.games.some(g => g.eligibility === "eligible") &&
      <p className="empty">В снимке каталога нет игр, подходящих под заданные фильтры.</p>}
    {featured && (featured.classified.length > 0 || run.stage === "choose" || needsScope || targets.length > 0) &&
      <WorkDeck key={featured.package} candidate={featured} games={games} targets={targets} ready={c.done}
        scope={needsScope ? {busy: busy || active, confirm: (analogs, limit) => void action(() => researchApi.confirmScope(id, analogs, limit))} : undefined} />}
    <CatalogSnapshot run={run} />
    {run.candidates.length > 0 && <section className="panel research-section">
      <h2>{run.seed_package ? "Исходная игра и её окружение" : "Сравнение кандидатов"}</h2>
      <p className="dim">Карточек проверено {num(c.checked)} · в очереди {num(c.pending)}</p>
      {run.stage === "choose" && <p>Выберите исходную игру. Затем подтвердите, какие аналоги разбирать вместе с ней.</p>}
      {run.candidates.some(candidate => candidate.gaps.length > 0) &&
        <p className="dim">Для части карточек список или отдельные пакеты не удалось подтвердить. Рейтинг учитывает подтверждённые находки.</p>}
      {run.selected_package && <p>Выбрана <strong>{games.get(run.selected_package)?.name ?? run.selected_package}</strong></p>}
      <div className="research-candidates" role={run.stage === "choose" ? "radiogroup" : undefined} aria-label="Кандидаты">
        {run.candidates.map((candidate, i) => <article className="research-item" key={candidate.package}>
          <div className="research-heading">
            <h3><StoreLink card={candidate.card} pkg={candidate.package} /></h3>
            {run.stage === "choose" && <label>
              <input type="radio" name="candidate" value={candidate.package} checked={selected === candidate.package}
                onChange={() => setSelected(candidate.package)} /> Выбрать
            </label>}
          </div>
          <p className="research-text">{candidate.candidate_note}</p>
          <p className="dim">{num(candidate.card.monthly_downloads)} скачиваний в месяц · {num(candidate.counts.clone ?? 0)} клонов · {num(candidate.counts.analog ?? 0)} близких аналогов · {num(candidate.counts.uncertain ?? 0)} спорных</p>
          {!run.seed_package && i === 0 && run.stage !== "collect" &&
            <p>Первое место по числу клонов и месячным скачиваниям.</p>}
          {candidate.gaps.length > 0 && <details><summary>Пробелы обхода · {candidate.gaps.length}</summary>
            <ul>{candidate.gaps.map(pkg => <li key={pkg}><StoreLink card={games.get(pkg)} pkg={pkg} /></li>)}</ul>
          </details>}
          {(candidate.pending.length > 0 || candidate.unchecked.length > 0) && <details>
            <summary>Очередь карточек и оценок</summary>
            <ul>{[...new Set([...candidate.pending, ...candidate.unchecked])].map(pkg =>
              <li key={pkg}><StoreLink card={games.get(pkg)} pkg={pkg} /></li>)}</ul>
          </details>}
        </article>)}
      </div>
      {run.stage === "choose" && <button className="btn research-primary" disabled={!selected || busy}
        onClick={() => void action(() => researchApi.select(id, selected))}>Подтвердить выбор</button>}
      {run.stage === "collect" && canFinish && <button className="btn research-primary" disabled={busy}
        onClick={() => void action(() => researchApi.finishCollection(id))}>Завершить обход</button>}
    </section>}
    {run.candidates.filter(candidate => candidate.classified.length > 0).map(candidate =>
      <SimilarityReview key={candidate.package} id={id} candidate={candidate} games={games}
        editable={canReview} onSaved={refresh} multiple={run.candidates.length > 1} />)}
    {run.stage === "collect" && <Prompt key="collection" id={id} phase="collection" title="Промпт для сбора рекомендаций RuStore" />}
    <Recommendations run={run} games={games} />
    {targets.length > 0 && <section className="panel research-section">
      <h2>Результаты глубокого анализа</h2>
      <p className="dim">Готово {progress(c.done, c.total)} · задач закрыто {progress(closedTargets, run.targets.length)}</p>
      <details>
        <summary>Прогресс по играм · {num(run.targets.length)}</summary>
        {run.targets.map(t => <article className="research-item" key={t.package}>
        <div className="research-heading"><h3><StoreLink card={games.get(t.package)} pkg={t.package} /></h3>
          <span className="dim">{t.result_status === "partial" ? "Частичный результат" :
            t.job_status ? jobLabels[t.job_status] || t.job_status : "Ожидает запуска"}</span></div>
        {t.error && <p className="err">{t.error}</p>}
        {t.core_loop && <p className="research-text">{t.core_loop}</p>}
        {t.result_id && <><p className="dim">Версия {t.app_version_name || num(t.app_ver_code)} · Охват {num(t.coverage_percent)}%</p>
          <AnalysisEvidence key={t.result_id} id={t.result_id} /></>}
        </article>)}
      </details>
      {run.stage === "deep" && !active && <form className="research-form" onSubmit={e => {
        e.preventDefault(); void action(() => researchApi.finishDeep(id, gaps.trim() || null));
      }}>
        {c.done !== c.total && <label>Причина завершения с пробелами<textarea required value={gaps} onChange={e => setGaps(e.target.value)} /></label>}
        <button className="btn" disabled={busy || (c.done !== c.total && !gaps.trim())}>
          {c.done === c.total ? "Завершить глубокий анализ" : "Завершить с пробелами"}
        </button>
      </form>}
    </section>}
    {run.stage === "deep" && !needsScope && <Prompt key={run.targets.map(t => t.package).join(",")} id={id} phase="deep" title="Промпт для глубокого анализа" />}
    {(run.stage === "idea" || run.stage === "complete") &&
      <Prompt key="idea" id={id} phase="idea" title="Промпт для итоговой продуктовой идеи" />}
    {!!run.reports.length && <section className="panel research-section">
      <h2>Итоговая продуктовая идея</h2>
      <ProductReport run={run} report={run.reports[0]} />
      {run.reports.slice(1).map(report => <details key={report.id}>
        <summary>Версия от {dateTime(report.created_at)}</summary><ProductReport run={run} report={report} />
      </details>)}
    </section>}
    <details className="panel research-section">
      <summary>Журнал исследования · {run.events.length}</summary>
      {[...run.events].reverse().map(e => <details className="research-item" key={e.id}>
        <summary>{dateTime(e.created_at)} · {eventLabels[e.kind] || e.kind}
          {typeof e.detail.package === "string" && ` · ${games.get(e.detail.package)?.name ?? e.detail.package}`}</summary>
        {e.kind === "frame_review"
          ? <FrameReview detail={e.detail} />
          : <pre className="research-pre">{JSON.stringify(e.detail, null, 2)}</pre>}
      </details>)}
    </details>
  </div>;
}

export default function Researches({id}: {id?: number}) {
  return id === undefined ? <ResearchList /> : <ResearchPage key={id} id={id} />;
}

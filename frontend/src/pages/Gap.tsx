import { useEffect, useMemo, useRef, useState } from "react";
import { apiErrorText } from "../api";
import { gapApi, type GapCandidate, type GapFilters, type GapProgress, type GapRun, type GapSummary, type GapTask } from "../gapApi";
import { dateTime, decimal, num } from "../format";
import GapDrawer from "../components/GapDrawer";
import GapImport, { type GapImportMode } from "../components/GapImport";
import GapLaunch from "../components/GapLaunch";
import GapProgressPanel from "../components/GapProgress";
import { EXACT, FLAGS, PICKS, STATES, GapTasks, QueueNotice, RecordFields, gapNavigate, stateName } from "../components/GapUI";
import "../gap.css";

const PAGE_SIZES = [25, 50, 100, 200];
const POLL_MS = 2500;
const TABS = [
  { key: "candidates", label: "Кандидаты" },
  { key: "directions", label: "Направления" },
  { key: "checks", label: "Проверки" },
] as const;
type Tab = (typeof TABS)[number]["key"];

type Slice = { items: GapCandidate[]; total: number; summary: GapSummary };

export default function Gap({ params }: { params: URLSearchParams }) {
  const [runs, setRuns] = useState<GapRun[]>([]);
  const [limitations, setLimitations] = useState<string[]>([]);
  const [runsState, setRunsState] = useState<"loading" | "ready" | "error">("loading");
  const [runsError, setRunsError] = useState<string | null>(null);
  const [slice, setSlice] = useState<Slice | null>(null);
  const [tasks, setTasks] = useState<GapTask[]>([]);
  const [progress, setProgress] = useState<GapProgress | null>(null);
  const [progressError, setProgressError] = useState<string | null>(null);
  const [progressTick, setProgressTick] = useState(0);
  const [launching, setLaunching] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [importMode, setImportMode] = useState<GapImportMode | null>(null);
  const [mechanicNames, setMechanicNames] = useState<Record<string, string>>({});
  const [tick, setTick] = useState(0);
  const returnFocus = useRef<string | null>(null);

  const runId = params.get("run");
  const openId = params.get("candidate");
  const tab: Tab = TABS.some((t) => t.key === params.get("tab")) ? (params.get("tab") as Tab) : "candidates";
  const run = useMemo(() => runs.find((r) => String(r.id) === runId) ?? null, [runs, runId]);

  useEffect(() => {
    let alive = true;
    gapApi
      .runs()
      .then((res) => {
        if (!alive) return;
        setRuns(res.items);
        setLimitations(res.limitations);
        setRunsState("ready");
        setRunsError(null);
      })
      .catch((err) => {
        if (!alive) return;
        setRunsState("error");
        setRunsError(apiErrorText(err));
      });
    return () => {
      alive = false;
    };
  }, [tick]);

  useEffect(() => {
    if (runsState === "ready" && runs.length && !runId) gapNavigate({ run: String(runs[0].id) }, true);
  }, [runsState, runs, runId]);

  const query = useMemo<GapFilters>(() => {
    const get = (key: string) => params.get(key) ?? "";
    const limit = Math.min(200, Math.max(1, Number(params.get("limit") ?? 50) || 50));
    const offset = Math.max(0, Number(params.get("offset") ?? 0) || 0);
    return {
      run_id: runId ?? "",
      q: get("q"),
      mechanic: get("mechanic"),
      flag: get("flag"),
      state: get("state"),
      pick: get("pick"),
      sort: get("sort") || "id",
      order: get("order") || "asc",
      limit: String(limit),
      offset: String(offset),
    };
  }, [params, runId]);

  useEffect(() => {
    if (!runId) return;
    let alive = true;
    setLoading(true);
    setError(null);
    Promise.all([gapApi.candidates(query), gapApi.tasks(Number(runId))])
      .then(([candidates, queue]) => {
        if (!alive) return;
        setSlice(candidates);
        setTasks(queue.items);
        setError(null);
      })
      .catch((err) => alive && setError(apiErrorText(err)))
      .finally(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
  }, [query, runId, tick]);

  useEffect(() => {
    if (!slice) return;
    setMechanicNames((old) => {
      const next = { ...old };
      for (const item of slice.summary.mechanics) next[item.key] = item.label;
      return next;
    });
  }, [slice]);

  const pendingTasks = useMemo(() => tasks.filter((t) => t.status === "pending" || t.status === "running").length, [tasks]);
  const working = useMemo(() => {
    if (!progress) return false;
    return progress.worker.alive || progress.worker.queued > 0 || progress.launches.some((l) => l.status === "running" || l.status === "pending");
  }, [progress]);
  const wasWorking = useRef(false);

  useEffect(() => {
    if (!runId) return;
    let alive = true;
    const load = () =>
      gapApi
        .progress(Number(runId))
        .then((res) => {
          if (!alive) return;
          setProgress(res);
          setProgressError(null);
        })
        .catch((err) => alive && setProgressError(apiErrorText(err)));
    void load();
    if (!working) return () => {
      alive = false;
    };
    const id = window.setInterval(load, POLL_MS);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, [runId, working, progressTick]);

  useEffect(() => {
    if (wasWorking.current && !working) setTick((t) => t + 1);
    wasWorking.current = working;
  }, [working]);

  useEffect(() => {
    if (!run || !(run.active || pendingTasks > 0 || working)) return;
    const id = window.setInterval(() => setTick((t) => t + 1), 5000);
    return () => window.clearInterval(id);
  }, [run, pendingTasks, working]);

  useEffect(() => {
    if (openId || !returnFocus.current) return;
    document.getElementById(`gap-row-${returnFocus.current}`)?.focus();
    returnFocus.current = null;
  }, [openId]);

  async function act(message: string, fn: () => Promise<unknown>) {
    setActionError(null);
    setNotice(null);
    try {
      await fn();
      setNotice(message);
      setTick((t) => t + 1);
      setProgressTick((t) => t + 1);
    } catch (err) {
      setActionError(apiErrorText(err));
    }
  }

  function closeDrawer() {
    returnFocus.current = openId;
    gapNavigate({ candidate: null, verdict: null });
  }

  const exportHref = (format: "html" | "csv", patch: Partial<GapFilters> = {}) =>
    runId ? gapApi.exportUrl(format, { ...query, ...patch }) : undefined;

  if (runsState === "loading") return <p className="empty">Загрузка выборок…</p>;
  if (runsState === "error") {
    return (
      <div className="section">
        <div className="gap-error" role="alert">
          <p>{runsError}</p>
          <p>Остальные разделы приложения продолжают работать; раздел гэпа станет доступен после применения схемы.</p>
        </div>
        <button type="button" className="btn" onClick={() => setTick((t) => t + 1)}>
          Повторить
        </button>
      </div>
    );
  }

  const summary = slice?.summary ?? null;
  const total = slice?.total ?? 0;
  const limit = Number(query.limit ?? 50);
  const offset = Number(query.offset ?? 0);
  const pages = Math.max(1, Math.ceil(total / limit));
  const page = Math.min(pages, Math.floor(offset / limit) + 1);

  return (
    <div className="section">
      <div className="gap-top">
        <label className="mini">
          Выборка
          <select
            value={runId ?? ""}
            onChange={(e) => gapNavigate({ run: e.target.value, offset: null, candidate: null, verdict: null })}
            aria-label="Выборка исследования"
          >
            {runs.map((r) => (
              <option key={r.id} value={r.id}>
                #{r.id} · {dateTime(r.started_at)} · {num(r.candidates)} игр · {stateName(r.status)}
              </option>
            ))}
          </select>
        </label>
        <span className="dim">
          Регион: {run ? `${run.country} / ${run.lang}` : "—"}
        </span>
        <button type="button" className="btn" onClick={() => setImportMode({ kind: "import", country: run?.country ?? "us", lang: run?.lang ?? "en" })}>
          Добавить / импортировать
        </button>
        <button type="button" className="btn" disabled={!run} onClick={() => run && setImportMode({ kind: "refresh", run: run.id, selectedOnly: false })}>
          Обновить
        </button>
        <button type="button" className="btn" disabled={!run} onClick={() => run && setImportMode({ kind: "refresh", run: run.id, selectedOnly: true })}>
          Обновить отобранные
        </button>
        <button type="button" className="btn" disabled={!run} onClick={() => run && setLaunching(true)}>
          Запустить сопоставление
        </button>
        <a className="btn" href={exportHref("html")} download aria-disabled={total ? undefined : true}>
          Экспорт HTML
        </a>
        <a className="btn" href={exportHref("csv")} download aria-disabled={total ? undefined : true}>
          Экспорт CSV
        </a>
        <a className="btn" href={exportHref("html", { pick: "confirmed" })} download aria-disabled={total ? undefined : true} title="Только отобранные решениями кандидаты">
          Короткий список HTML
        </a>
      </div>

      {actionError && (
        <div className="gap-error" role="alert">
          {actionError}
        </div>
      )}
      {notice && (
        <p className="gap-notice" role="status">
          {notice}
        </p>
      )}

      {importMode && (
        <GapImport
          mode={importMode}
          onClose={() => setImportMode(null)}
          onCreated={(created) => {
            setImportMode(null);
            setNotice(`Создана выборка #${created.id}: ${num(created.candidates)} игр. Сбор выполнит отдельный обработчик.`);
            gapNavigate({ run: String(created.id), offset: null, candidate: null, verdict: null });
            setTick((t) => t + 1);
            setProgressTick((t) => t + 1);
          }}
        />
      )}

      {launching && run && (
        <GapLaunch
          run={run}
          onClose={() => setLaunching(false)}
          onStarted={(message) => {
            setLaunching(false);
            setActionError(null);
            setNotice(message);
            setTick((t) => t + 1);
            setProgressTick((t) => t + 1);
          }}
        />
      )}

      {!runs.length && (
        <section className="panel">
          <h2 className="panel-title">Независимой выборки Google Play ещё нет</h2>
          <p className="dim">Добавьте список пакетов или CSV: пустые графики не создаются, пока нечего сравнивать.</p>
        </section>
      )}

      {progressError && (
        <div className="gap-error" role="alert">
          Ход сопоставления не загрузился: {progressError}
        </div>
      )}

      {run && progress && (
        <GapProgressPanel
          progress={progress}
          busy={loading}
          onLaunch={() => setLaunching(true)}
          onWorker={() => void act("Обработчик поднят для задач в очереди", () => gapApi.start(run.id, {}))}
          onStop={() => void act("Остановка запрошена; сделанное сохранится", () => gapApi.control(run.id, "cancel"))}
          onResume={() => void act("Возобновление запрошено", () => gapApi.control(run.id, "resume"))}
        />
      )}

      {run && (
        <div className="gap-context">
          <section className="panel">
            <h2 className="panel-title">Источник и границы выборки</h2>
            <dl className="props">
              <dt>Игр в выборке</dt>
              <dd className="tabular">{num(run.candidates)}</dd>
              <dt>Регион / язык</dt>
              <dd className="mono">
                {run.country} / {run.lang}
              </dd>
              <dt>Таксономия</dt>
              <dd className="mono">{run.taxonomy_version ?? "не закреплена"}</dd>
            </dl>
            <h3>Бюджет</h3>
            <RecordFields value={run.budget ?? {}} />
            <h3>Версии правил</h3>
            <RecordFields value={run.rule_versions ?? {}} />
            <details>
              <summary>Область и источники выборки</summary>
              <h3>Область</h3>
              <RecordFields value={run.scope ?? {}} />
              <h3>Источники</h3>
              <RecordFields value={run.sources ?? {}} />
            </details>
          </section>
          <section className="panel">
            <h2 className="panel-title">Свежесть наблюдений</h2>
            <dl className="props">
              <dt>Срез создан</dt>
              <dd>{dateTime(run.started_at)}</dd>
              <dt>Завершён</dt>
              <dd>{dateTime(run.finished_at)}</dd>
              <dt>Последний успешный ответ</dt>
              <dd>{dateTime(run.last_success)}</dd>
              <dt>Устаревание</dt>
              <dd>
                {num(Number((run.scope.analog_study as { rules?: Record<string, unknown> } | undefined)?.rules?.max_age_days ?? 90))} дн. по правилам выборки
              </dd>
            </dl>
            <p className="dim">Подтверждённая связь не означает, что доступность проверена сегодня.</p>
          </section>
          <section className="panel">
            <h2 className="panel-title">Ход проверки</h2>
            <dl className="props">
              <dt>Состояние</dt>
              <dd>
                {stateName(run.status)} <span className="mono">({run.status})</span>
              </dd>
              <dt>Выполняется</dt>
              <dd>{run.active ? "да" : "нет"}</dd>
              <dt>Задачи</dt>
              <dd className="tabular">
                ожидают {num(run.tasks.pending ?? 0)} · выполняются {num(run.tasks.running ?? 0)} · готово {num(run.tasks.done ?? 0)} · ошибок{" "}
                {num((run.tasks.failed ?? 0) - (run.tasks.refused ?? 0))}
                {(run.tasks.refused ?? 0) > 0 && <> · отказов по бюджету {num(run.tasks.refused)}</>} · отменено {num(run.tasks.cancelled ?? 0)}
              </dd>
            </dl>
          </section>
        </div>
      )}

      {limitations.length > 0 && (
        <section className="panel">
          <h2 className="panel-title">Ограничения вывода</h2>
          <ul className="gap-limitations">
            {limitations.map((text) => (
              <li key={text}>{text}</li>
            ))}
          </ul>
        </section>
      )}

      <div className="gap-tabs" role="tablist" aria-label="Разделы гэпа">
        {TABS.map((item) => (
          <button
            key={item.key}
            type="button"
            role="tab"
            id={`gap-tab-${item.key}`}
            className="gap-tab"
            aria-selected={tab === item.key}
            aria-controls={`gap-panel-${item.key}`}
            onClick={() => gapNavigate({ tab: item.key === "candidates" ? null : item.key })}
          >
            {item.label}
          </button>
        ))}
      </div>

      {error && (
        <div className="gap-error" role="alert">
          {error}
        </div>
      )}

      {tab === "candidates" && (
        <div id="gap-panel-candidates" role="tabpanel" aria-labelledby="gap-tab-candidates">
          <Filters params={params} mechanics={mechanicNames} summary={summary} />
          {summary && <Composition summary={summary} activeState={params.get("state") ?? ""} />}
          <div className="list-head">
            <span className="found">
              Найдено <b className="tabular">{num(total)}</b>
              {loading && <i className="busy" aria-hidden="true" />}
            </span>
            <span className="pager">
              <button type="button" disabled={page <= 1} onClick={() => gapNavigate({ offset: String(Math.max(0, offset - limit)) })} aria-label="Предыдущая страница">
                ‹
              </button>
              <span className="tabular">
                {page} / {pages}
              </span>
              <button type="button" disabled={page >= pages} onClick={() => gapNavigate({ offset: String(offset + limit) })} aria-label="Следующая страница">
                ›
              </button>
            </span>
          </div>
          <div className="panel table-panel">
            {!slice ? (
              !runId ? (
                <p className="empty">Выборки нет — добавьте список пакетов или CSV</p>
              ) : error ? (
                <p className="empty">
                  Срез не загрузился
                  <button type="button" className="btn" onClick={() => setTick((t) => t + 1)}>
                    Повторить
                  </button>
                </p>
              ) : (
                <p className="empty">Загрузка…</p>
              )
            ) : !slice.items.length ? (
              <p className="empty">{total ? "На этой странице нет строк" : "Кандидатов в срезе нет — ослабьте фильтры или проверьте очередь"}</p>
            ) : (
              <div className="table-wrap">
                <table className="data gap-table">
                  <caption className="dim">Кандидаты Google Play и результаты проверки RuStore</caption>
                  <thead>
                    <tr>
                      <Sortable params={params} sort="title" label="Игра Google Play" />
                      <Sortable params={params} sort="ratings" label="Оценки GP, шт." numeric />
                      <Sortable params={params} sort="score" label="Рейтинг GP, из 5" numeric />
                      <th>Установки GP, накопительные</th>
                      <th>Та же игра в RuStore</th>
                      <Sortable params={params} sort="confirmed_analogs" label="Подтверждённые аналоги, шт." numeric />
                      <th>Возможные аналоги, шт.</th>
                      <th>Проверка</th>
                      <th>Признаки гэпа</th>
                      <th>Решение</th>
                    </tr>
                  </thead>
                  <tbody>
                    {slice.items.map((c) => (
                      <tr key={c.id}>
                        <th scope="row">
                          <button type="button" id={`gap-row-${c.id}`} className="gap-open" onClick={() => gapNavigate({ candidate: String(c.id) })}>
                            {c.title ?? c.gp_app_id}
                          </button>
                          <div className="sub">
                            {c.developer ?? "—"} · <span className="mono">{c.gp_app_id}</span>
                          </div>
                        </th>
                        <td className="num">{num(c.ratings)}</td>
                        <td className="num">{decimal(c.score)}</td>
                        <td>{c.installs_text ?? "—"}</td>
                        <td>
                          <span className={`gap-state ${c.exact_state}`}>{EXACT[c.exact_state] ?? c.exact_state}</span>
                        </td>
                        <td className="num">{num(c.confirmed_analogs)}</td>
                        <td className="num">{num(c.possible_analogs)}</td>
                        <td>
                          <div>{c.research_complete ? "завершено" : "не завершено"}</div>
                          <div className="dim">{c.stale ? "снимок устарел" : "актуально"}</div>
                          <div className="dim">{dateTime(c.checked_at)}</div>
                        </td>
                        <td>
                          <div className="gap-flags">
                            {c.gap_flags.length ? c.gap_flags.map((flag) => <span key={flag} className="gap-flag">{FLAGS[flag] ?? flag}</span>) : <span className="dim">не показаны</span>}
                          </div>
                        </td>
                        <td>
                          <div className={`gap-state pick-${c.pick_verdict ?? "unreviewed"}`}>{PICKS[c.pick_verdict ?? "unreviewed"]}</div>
                          <div className="gap-verdicts">
                            <button type="button" className="btn" onClick={() => gapNavigate({ candidate: String(c.id), verdict: "confirmed" })}>
                              Отобрать
                            </button>
                            <button type="button" className="btn" onClick={() => gapNavigate({ candidate: String(c.id), verdict: "rejected" })}>
                              Отклонить
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
          {summary && <Scatter summary={summary} />}
        </div>
      )}

      {tab === "directions" && summary && (
        <div id="gap-panel-directions" role="tabpanel" aria-labelledby="gap-tab-directions">
          <Directions summary={summary} activeMechanic={params.get("mechanic") ?? ""} />
        </div>
      )}

      {tab === "checks" && (
        <div id="gap-panel-checks" role="tabpanel" aria-labelledby="gap-tab-checks">
          <section className="panel">
            <div className="gap-toolbar">
              <h2 className="panel-title">Проверки и очередь</h2>
              <button type="button" className="btn" disabled={!run} onClick={() => run && setLaunching(true)}>
                Запустить сопоставление
              </button>
              <button type="button" className="btn" disabled={!run} onClick={() => run && void act("Возобновление запрошено", () => gapApi.control(run.id, "resume"))}>
                Возобновить
              </button>
              <button type="button" className="btn" disabled={!run} onClick={() => run && void act("Остановка запрошена; сделанное сохранится", () => gapApi.control(run.id, "cancel"))}>
                Остановить
              </button>
            </div>
            <GapTasks tasks={tasks} />
            <QueueNotice />
          </section>
        </div>
      )}

      {openId && (
        <GapDrawer
          id={Number(openId)}
          runId={Number(runId ?? 0)}
          preset={params.get("verdict")}
          onClose={closeDrawer}
          onChanged={() => setTick((t) => t + 1)}
        />
      )}
    </div>
  );
}

function Sortable({ params, sort, label, numeric }: { params: URLSearchParams; sort: string; label: string; numeric?: boolean }) {
  const active = params.get("sort") === sort;
  const order = active ? (params.get("order") === "asc" ? "asc" : "desc") : null;
  return (
    <th className={numeric ? "num" : undefined} aria-sort={active ? (order === "asc" ? "ascending" : "descending") : "none"}>
      <button
        type="button"
        className={`sort ${active ? "on" : ""}`}
        onClick={() => gapNavigate({ sort, order: active ? (order === "desc" ? "asc" : "desc") : "desc", offset: null })}
      >
        {label}
        {active && <i className="arrow">{order === "asc" ? "▲" : "▼"}</i>}
      </button>
    </th>
  );
}

function Filters({ params, mechanics, summary }: { params: URLSearchParams; mechanics: Record<string, string>; summary: GapSummary | null }) {
  const [q, setQ] = useState(params.get("q") ?? "");
  const timer = useRef<number | undefined>(undefined);

  useEffect(() => setQ(params.get("q") ?? ""), [params.get("q")]);

  const push = (patch: Record<string, string | null>) => gapNavigate({ ...patch, offset: null });
  const onText = (value: string) => {
    setQ(value);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => push({ q: value }), 300);
  };

  const counts = Object.fromEntries((summary?.mechanics ?? []).map((m) => [m.key, m.count]));
  const keys = Object.keys(mechanics).sort((a, b) => (mechanics[a] ?? a).localeCompare(mechanics[b] ?? b, "ru"));

  return (
    <form className="filters" onSubmit={(e) => e.preventDefault()}>
      <input type="search" placeholder="Название, пакет, разработчик" value={q} onChange={(e) => onText(e.target.value)} aria-label="Поиск" />
      <select value={params.get("mechanic") ?? ""} onChange={(e) => push({ mechanic: e.target.value })} aria-label="Механика">
        <option value="">Все механики</option>
        {keys.map((key) => (
          <option key={key} value={key}>
            {mechanics[key] ?? key}
            {counts[key] === undefined ? "" : ` (${num(counts[key])})`}
          </option>
        ))}
      </select>
      <select value={params.get("flag") ?? ""} onChange={(e) => push({ flag: e.target.value })} aria-label="Вид гэпа">
        <option value="">Любой признак</option>
        {Object.entries(FLAGS).map(([key, label]) => (
          <option key={key} value={key}>
            {label}
          </option>
        ))}
      </select>
      <select value={params.get("state") ?? ""} onChange={(e) => push({ state: e.target.value })} aria-label="Готовность проверки">
        <option value="">Любая готовность</option>
        {Object.entries(STATES).map(([key, label]) => (
          <option key={key} value={key}>
            {label}
          </option>
        ))}
      </select>
      <select value={params.get("pick") ?? ""} onChange={(e) => push({ pick: e.target.value })} aria-label="Отбор">
        <option value="">Любое решение</option>
        {Object.entries(PICKS).map(([key, label]) => (
          <option key={key} value={key}>
            {label}
          </option>
        ))}
      </select>
      <label className="mini">
        на странице
        <select value={params.get("limit") ?? "50"} onChange={(e) => gapNavigate({ limit: e.target.value, offset: null })}>
          {PAGE_SIZES.map((n) => (
            <option key={n} value={n}>
              {n}
            </option>
          ))}
        </select>
      </label>
      <button type="button" className="btn" onClick={() => { setQ(""); gapNavigate({ q: null, mechanic: null, flag: null, state: null, pick: null, offset: null }); }}>
        Сбросить
      </button>
    </form>
  );
}

function Composition({ summary, activeState }: { summary: GapSummary; activeState: string }) {
  if (!summary.total) return null;
  return (
    <section className="panel gap-comp">
      <h2 className="panel-title">Состав среза</h2>
      <p className="dim">
        Знаменатель: {num(summary.total)} кандидатов в текущем срезе. Это результаты проверки, а не доли магазинов; не проверенные не исчезают.
      </p>
      <div className="gap-bar" role="group" aria-label="Состав среза по поиску точной игры">
        {summary.composition.map((part) => (
          <button
            key={part.key}
            type="button"
            className={`gap-seg ${part.key} ${activeState === part.key ? "on" : ""}`}
            style={{ flexGrow: Math.max(part.count, 0.001) }}
            disabled={!part.count}
            aria-pressed={activeState === part.key}
            aria-label={`${part.label}: ${num(part.count)}`}
            title={`${part.label}: ${num(part.count)}`}
            onClick={() => gapNavigate({ state: activeState === part.key ? null : part.key, offset: null })}
          >
            {num(part.count)}
          </button>
        ))}
      </div>
      <div className="table-wrap">
        <table className="data small gap-table">
          <caption className="dim">Число кандидатов по состоянию поиска точной игры</caption>
          <thead>
            <tr>
              <th scope="col">Состояние</th>
              <th scope="col" className="num">
                Кандидаты, шт.
              </th>
              <th scope="col">Фильтр</th>
            </tr>
          </thead>
          <tbody>
            {summary.composition.map((part) => (
              <tr key={part.key}>
                <th scope="row">{part.label}</th>
                <td className="num">{num(part.count)}</td>
                <td>
                  <button type="button" className="btn" disabled={!part.count} aria-pressed={activeState === part.key} onClick={() => gapNavigate({ state: activeState === part.key ? null : part.key, offset: null })}>
                    {activeState === part.key ? "Снять" : "Показать"}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function Directions({ summary, activeMechanic }: { summary: GapSummary; activeMechanic: string }) {
  return (
    <section className="panel">
      <h2 className="panel-title">Направления механик</h2>
      <p className="dim">
        Группировка идёт по основной механике кандидата: одна игра входит ровно в одну группу, дополнительные механики перечислены в досье. Числа описывают исследованную выборку, а не рынок, и группы нельзя суммировать как независимые сегменты.
      </p>
      {!summary.mechanics.length && <p className="empty inline">Нет кандидатов в срезе.</p>}
      {summary.mechanics.map((group) => (
        <div className="gap-mech" key={group.key}>
          <button
            type="button"
            className="gap-mech-name"
            aria-pressed={activeMechanic === group.key}
            onClick={() => gapNavigate({ mechanic: activeMechanic === group.key ? null : group.key, offset: null })}
          >
            {group.label}
          </button>
          <div className="gap-mech-bar" aria-hidden="true">
            {(["found", "not_found_by_search", "unchecked"] as const).map((state) => (
              <span key={state} className={`gap-seg ${state}`} style={{ flexGrow: Math.max(group[state], 0.001) }} />
            ))}
          </div>
          <span className="tabular">{num(group.count)}</span>
        </div>
      ))}
      {summary.mechanics.length > 0 && (
        <div className="table-wrap" style={{ marginTop: 12 }}>
          <table className="data small gap-table">
          <caption className="dim">Распределение результатов проверки по направлениям</caption>
          <thead>
            <tr>
              <th scope="col">Направление</th>
              <th scope="col" className="num">
                Кандидатов
              </th>
              <th scope="col" className="num">
                Найдено
              </th>
              <th scope="col" className="num">
                Не найдено поиском
              </th>
              <th scope="col" className="num">
                Не проверено
              </th>
            </tr>
          </thead>
          <tbody>
            {summary.mechanics.map((group) => (
              <tr key={group.key}>
                <th scope="row">{group.label}</th>
                <td className="num">{num(group.count)}</td>
                <td className="num">{num(group.found)}</td>
                <td className="num">{num(group.not_found_by_search)}</td>
                <td className="num">{num(group.unchecked)}</td>
              </tr>
            ))}
          </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function Scatter({ summary }: { summary: GapSummary }) {
  const points = summary.points;
  const maxX = Math.max(1, ...points.map((p) => p.x));
  const maxY = Math.max(10, ...points.map((p) => p.y));
  const left = (x: number) => (x / maxX) * 100;
  const bottom = (y: number) => (Math.log10(y + 1) / Math.log10(maxY + 1)) * 100;
  const yTicks = [1, 10, 100, 1000, 10000, 100000].filter((v) => v <= maxY);
  const xTicks = maxX >= 2 ? [0, Math.round(maxX / 2), maxX] : [0, maxX];

  return (
    <section className="panel">
      <h2 className="panel-title">Карта проверки кандидатов</h2>
      <p className="dim">
        X — подтверждённые прямые аналоги в RuStore, шт.; Y — число оценок в Google Play (логарифмическая шкала). Нанесены только завершённые исследования с данными; это карта проверки, а не карта гарантированных ниш.
      </p>
      {points.length ? (
        <div className="gap-scatter">
          <div className="gap-plot" role="group" aria-label="Карта проверки кандидатов">
            {yTicks.map((v) => (
              <span key={v} className="gap-tick-y" style={{ bottom: `${bottom(v)}%` }}>
                {num(v)}
              </span>
            ))}
            {xTicks.map((v) => (
              <span key={v} className="gap-tick-x" style={{ left: `${left(v)}%` }}>
                {num(v)}
              </span>
            ))}
            {points.map((p) => (
              <button
                key={p.id}
                type="button"
                className="gap-dot"
                style={{ left: `${left(p.x)}%`, bottom: `${bottom(p.y)}%` }}
                title={`${p.title}: подтверждённых аналогов ${num(p.x)}, оценок Google Play ${num(p.y)}`}
                aria-label={`${p.title}: подтверждённых аналогов ${num(p.x)}, оценок Google Play ${num(p.y)}`}
                onClick={() => gapNavigate({ candidate: String(p.id) })}
              />
            ))}
          </div>
        </div>
      ) : (
        <p className="empty inline">Завершённых исследований с данными нет — карта недоступна.</p>
      )}
      <p className="gap-unplotted">
        Не нанесено: {num(summary.unplotted)} кандидатов — исследование не завершено или нет данных. Они не показаны как «0 аналогов».
      </p>
      {points.length > 0 && (
        <details>
          <summary>Табличное представление</summary>
          <div className="table-wrap">
            <table className="data small gap-table">
              <caption className="dim">Нанесённые кандидаты</caption>
              <thead>
                <tr>
                  <th scope="col">Кандидат</th>
                  <th scope="col" className="num">
                    Подтверждённые аналоги, шт.
                  </th>
                  <th scope="col" className="num">
                    Оценки Google Play, шт.
                  </th>
                </tr>
              </thead>
              <tbody>
                {points.map((p) => (
                  <tr key={p.id}>
                    <th scope="row">{p.title}</th>
                    <td className="num">{num(p.x)}</td>
                    <td className="num">{num(p.y)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}
    </section>
  );
}

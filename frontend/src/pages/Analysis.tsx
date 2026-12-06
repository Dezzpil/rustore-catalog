import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  analysisApi,
  apiErrorText,
  dictionaries,
  type AnalysisDevice,
  type AnalysisDraft,
  type AnalysisJob,
  type AnalysisResult,
  type AnalysisScoreParts,
} from "../api";
import type { NewResults } from "../newResults";
import { StackedBar, StatusPill } from "../components/Charts";
import AnalysisDrawer from "../components/AnalysisDrawer";
import GameDrawer from "../components/GameDrawer";
import { ago, dateTime, decimal, num } from "../format";
import { navigate } from "./Games";

// У разбора собственный агрегатор с тиком 5 с: job идёт 5–25 минут, 1,5 с — лишние запросы.
const TICK_MS = 5000;
const DAY_MS = 24 * 60 * 60 * 1000;

/** Причина отказа в записи: кнопка «Не надо» не спрашивает текст, а блоклист хранит значение. */
const DISMISS_REASON = "owner_dismissed";

type Section<T> = { state: "loading" | "ready" | "down"; rows: T[]; total: number | null; error: string | null };

const loading = <T,>(): Section<T> => ({ state: "loading", rows: [], total: null, error: null });

/** Ответ разбора может прийти и списком, и объектом `{total, items}` — берём то, что есть. */
function listOf<T>(res: unknown): T[] {
  if (Array.isArray(res)) return res as T[];
  if (res && typeof res === "object") {
    const items = (res as { items?: unknown }).items;
    if (Array.isArray(items)) return items as T[];
  }
  return [];
}

function totalOf(res: unknown): number | null {
  if (res && typeof res === "object") {
    const total = (res as { total?: unknown }).total;
    if (typeof total === "number") return total;
  }
  return null;
}

function settle<T>(res: PromiseSettledResult<unknown>): Section<T> {
  if (res.status === "fulfilled") {
    return { state: "ready", rows: listOf<T>(res.value), total: totalOf(res.value), error: null };
  }
  return { state: "down", rows: [], total: null, error: apiErrorText(res.reason) };
}

/** Черновик — сотни кандидатов: без пагинации хвост недостижим, а страница растёт на тысячи пикселей. */
const DRAFTS_PER_PAGE = 20;

/** Статусы очереди разбора — значения из БД, не переводятся. */
const QUEUE_STATUSES = ["done", "running", "pending", "failed", "blocked", "skipped", "cancelled"] as const;

const STATUS_LABELS: Record<string, string> = {
  done: "Готово",
  running: "Разбирается",
  pending: "Ждёт",
  failed: "Упало",
  blocked: "Заблокировано",
  skipped: "Пропущено",
  cancelled: "Отменено",
};

const SCORE_PARTS: { key: keyof AnalysisScoreParts; label: string; hint: string }[] = [
  { key: "demand", label: "спрос", hint: "log-нормировка скачиваний за месяц в коридоре 1000–10000, вес 0,45" },
  { key: "fit", label: "размер", hint: "обратный персентиль размера APK, вес 0,30" },
  { key: "proof", label: "оценки", hint: "log-нормировка числа оценок, вес 0,10" },
  { key: "studio", label: "студия", hint: "штраф за число тайтлов издателя, вес −0,15" },
];

function factsOf(d: AnalysisDraft): string {
  const facts: string[] = [];
  if (d.file_size) facts.push(`${Math.round(d.file_size / 1048576)} МБ`);
  if (d.titles_by_publisher !== null && d.titles_by_publisher !== undefined) facts.push(`${num(d.titles_by_publisher)} тайтлов у издателя`);
  if (d.rating_votes !== null && d.rating_votes !== undefined) facts.push(`${num(d.rating_votes)} голосов`);
  return facts.join(" · ");
}

/** Риск 11: `mvp_person_days` — оценка агента, а не измерение. Без подтверждения
 *  наблюдением (кадров нет) показываем `—`, а не число. */
function mvpDays(r: AnalysisResult): { text: string; hint: string } {
  if (r.mvp_person_days === null || r.mvp_person_days === undefined) return { text: "—", hint: "агент не оценил размер MVP" };
  if (!r.evidence_count) return { text: "—", hint: "оценка агента без подтверждения наблюдением: кадров нет" };
  const confidence = r.mvp_confidence ? ` · уверенность: ${r.mvp_confidence}` : "";
  return { text: num(r.mvp_person_days), hint: `оценка агента${confidence}` };
}

export default function Analysis({ params, news }: { params: URLSearchParams; news: NewResults }) {
  const [drafts, setDrafts] = useState<Section<AnalysisDraft>>(loading);
  const [jobs, setJobs] = useState<Section<AnalysisJob>>(loading);
  const [results, setResults] = useState<Section<AnalysisResult>>(loading);
  const [devices, setDevices] = useState<Section<AnalysisDevice>>(loading);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [catNames, setCatNames] = useState<Record<string, string>>({});
  const restOk = useRef(false);
  const draftPage = Math.max(1, Number(params.get("dpage") ?? "1") || 1);

  // Карточка игры открывается поверх разбора, поэтому словарь жанров нужен и здесь.
  useEffect(() => {
    let alive = true;
    dictionaries()
      .then((d) => alive && setCatNames(Object.fromEntries(d.categories.map((c) => [c.id, c.name ?? c.id]))))
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, []);

  const load = useCallback(async () => {
    const draftQuery = new URLSearchParams({
      limit: String(DRAFTS_PER_PAGE),
      offset: String((draftPage - 1) * DRAFTS_PER_PAGE),
    });
    const [d, j, r, dev] = await Promise.allSettled([
      analysisApi.drafts(draftQuery),
      analysisApi.jobs(),
      analysisApi.results(),
      analysisApi.devices(),
    ]);
    setDrafts(settle<AnalysisDraft>(d));
    setJobs(settle<AnalysisJob>(j));
    setResults(settle<AnalysisResult>(r));
    setDevices(settle<AnalysisDevice>(dev));
    restOk.current = [d, j, r, dev].some((x) => x.status === "fulfilled");
  }, [draftPage]);

  useEffect(() => {
    let alive = true;
    let timer: number | undefined;
    void load();
    // Свой поток разбора: тик 5 с. Если потока нет, а REST отвечает — опрашиваем тем же тиком.
    const source = new EventSource(analysisApi.streamUrl());
    const onFrame = () => {
      if (alive) void load();
    };
    source.addEventListener("analysis", onFrame);
    source.addEventListener("error", () => {
      source.close();
      if (!alive || !restOk.current || timer) return;
      timer = window.setInterval(() => void load(), TICK_MS);
    });
    return () => {
      alive = false;
      source.close();
      if (timer) window.clearInterval(timer);
    };
  }, [load]);

  const run = async (key: string, fn: () => Promise<unknown>) => {
    setBusyKey(key);
    setActionError(null);
    try {
      await fn();
      await load();
    } catch (err) {
      setActionError(apiErrorText(err));
    } finally {
      setBusyKey(null);
    }
  };

  const metrics = useMemo(() => {
    const ready = jobs.state === "ready";
    const rows = jobs.rows;
    const count = (status: string) => rows.filter((j) => j.status === status).length;
    const now = Date.now();
    const done24 = rows.filter(
      (j) => j.status === "done" && j.finished_at && now - new Date(j.finished_at).getTime() <= DAY_MS
    ).length;
    // Средний разбор — только по закрытым интервалам: у running интервал ещё не закрыт.
    const closed = rows.filter((j) => j.status === "done" && j.started_at && j.finished_at);
    const avgMin = closed.length
      ? Math.round(
          closed.reduce((sum, j) => sum + (new Date(j.finished_at as string).getTime() - new Date(j.started_at as string).getTime()) / 60000, 0) /
            closed.length
        )
      : null;
    return {
      ready,
      pending: ready ? count("pending") : null,
      running: ready ? count("running") : null,
      blocked: ready ? count("blocked") : null,
      done24: ready ? done24 : null,
      avgMin: ready ? avgMin : null,
    };
  }, [jobs]);

  const byStatus = useMemo(() => {
    const acc: Record<string, number> = {};
    for (const status of QUEUE_STATUSES) acc[status] = jobs.rows.filter((j) => j.status === status).length;
    return acc;
  }, [jobs]);

  // Все четыре маршрута отваливаются одинаково — одна строка на страницу, а не четыре копии.
  const sections = [drafts, jobs, results, devices];
  const downMessages = [...new Set(sections.filter((s) => s.state === "down" && s.error).map((s) => s.error as string))];
  const singleFailure = downMessages.length === 1 && sections.every((s) => s.state === "down");

  const openResult = params.get("result");
  const openGame = params.get("pkg");

  return (
    <section className={news.count > 0 ? "analysis has-news" : "analysis"}>
      <div className="metrics" role="group" aria-label="Показатели разбора">
        <div className="metric">
          <span className="metric-label">В очереди</span>
          <span className="metric-value" title="задачи со статусом pending">
            {metrics.pending === null ? "—" : num(metrics.pending)}
          </span>
        </div>
        <div className="metric">
          <span className="metric-label">Разбирается</span>
          <span className="metric-value" title="задачи со статусом running">
            {metrics.running === null ? "—" : num(metrics.running)}
          </span>
        </div>
        <div className="metric">
          <span className="metric-label">Готово за 24 ч</span>
          <span className="metric-value" title="задачи done с finished_at за последние сутки">
            {metrics.done24 === null ? "—" : num(metrics.done24)}
          </span>
        </div>
        <div className="metric">
          <span className="metric-label">Заблокировано</span>
          <span className="metric-value" title="задачи со статусом blocked: нужен человек">
            {metrics.blocked === null ? "—" : num(metrics.blocked)}
          </span>
        </div>
        <div className="metric">
          <span className="metric-label">Средний разбор, мин</span>
          <span className="metric-value" title="среднее по закрытым интервалам started_at → finished_at">
            {metrics.avgMin === null ? "—" : num(metrics.avgMin)}
          </span>
        </div>
        {singleFailure && <p className="note page-note">{downMessages[0]}</p>}
      </div>

      {news.count > 0 && (
        <section className="panel news" aria-label="Новые разборы">
          <h2 className="panel-title">
            Новые разборы
            <span className="title-note">
              {news.count > news.items.length
                ? `показаны первые ${news.items.length} из ${num(news.count)}`
                : "игры, прошедшие разбор с прошлого визита"}
            </span>
            <button type="button" className="btn" onClick={news.markAllSeen}>
              Прочитано
            </button>
          </h2>
          <ul className="news-list">
            {news.items.map((r) => (
              <li key={r.id}>
                <button
                  type="button"
                  className="news-row"
                  onClick={() => {
                    news.markSeen(r.id);
                    navigate(params, { result: String(r.id) }, "/analysis");
                  }}
                >
                  <span className="game-name">{r.name ?? r.package_name}</span>
                  <span className="mono">{r.package_name}</span>
                  <StatusPill status={r.status} />
                  <span className="news-when">{ago(r.created_at)} назад</span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}

      <section className="panel drafts" aria-label="Черновик очереди">
        <h2 className="panel-title">
          Черновик очереди
          <span className="title-note">разбор 20 игр ≈ 8 ч телефона</span>
        </h2>
        {actionError && <p className="note err">{actionError}</p>}
        <SectionNote section={drafts} hide={singleFailure} />
        <div className="table-wrap">
          <table className="data">
            <colgroup>
              <col style={{ width: "30%" }} />
              <col style={{ width: "10%" }} />
              <col style={{ width: "26%" }} />
              <col style={{ width: "8%" }} />
              <col style={{ width: "10%" }} />
              <col style={{ width: "16%" }} />
            </colgroup>
            <thead>
              <tr>
                <th>Игра</th>
                <th className="num">За месяц</th>
                <th>Причины</th>
                <th className="num">Оценка</th>
                <th>Режим</th>
                <th>Действия</th>
              </tr>
            </thead>
            <tbody>
              {drafts.rows.map((d) => {
                const key = `${d.package_name}|${d.mode}`;
                const parts = d.score_parts ?? {};
                const facts = factsOf(d);
                const reasons = (d.reasons ?? []).join(" · ");
                return (
                  <tr key={key}>
                    <td className="gcell">
                      <div className="game-name">{d.name ?? d.package_name}</div>
                      <div className="sub">
                        {d.company_name ?? "—"} · <span className="mono">{d.package_name}</span>
                      </div>
                    </td>
                    <td className="num">{num(d.monthly_downloads)}</td>
                    <td className="chips" title={reasons || undefined}>
                      {SCORE_PARTS.map((p) => {
                        const value = parts[p.key];
                        if (value === null || value === undefined) return null;
                        return (
                          <span key={p.key} className="chip" title={p.hint}>
                            {p.label} {decimal(value)}
                          </span>
                        );
                      })}
                      {facts && <div className="sub">{facts}</div>}
                      {reasons && <div className="sub">{reasons}</div>}
                    </td>
                    <td className="num strong">{decimal(d.score)}</td>
                    <td className="mono">{d.mode}</td>
                    <td className="acts">
                      {d.state === "suggested" ? (
                        <>
                          <button
                            type="button"
                            className="btn"
                            disabled={busyKey !== null}
                            title="Утвердить кандидата: создаёт задачу в очереди разбора"
                            onClick={() => void run(`approve:${key}`, () => analysisApi.approve([d.package_name], d.mode))}
                          >
                            В очередь
                          </button>
                          <button
                            type="button"
                            className="btn"
                            disabled={busyKey !== null}
                            title="Отклонить кандидата: игра уходит в блоклист"
                            onClick={() => void run(`dismiss:${key}`, () => analysisApi.dismiss(d.package_name, DISMISS_REASON))}
                          >
                            Не надо
                          </button>
                        </>
                      ) : (
                        <span className="mono dim">{d.state}</span>
                      )}
                    </td>
                  </tr>
                );
              })}
              {!drafts.rows.length && (
                <tr>
                  <td className="empty" colSpan={6}>
                    {drafts.state === "loading" ? "Загрузка…" : "Черновик очереди пуст: кандидатов нет."}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
        {drafts.state === "ready" && drafts.total !== null && drafts.total > DRAFTS_PER_PAGE && (
          <span className="pager">
            <button
              type="button"
              disabled={draftPage <= 1}
              onClick={() => navigate(params, { dpage: String(draftPage - 1) }, "/analysis")}
            >
              ‹
            </button>
            <span className="tabular">
              {draftPage} / {Math.ceil(drafts.total / DRAFTS_PER_PAGE)}
            </span>
            <button
              type="button"
              disabled={draftPage >= Math.ceil(drafts.total / DRAFTS_PER_PAGE)}
              onClick={() => navigate(params, { dpage: String(draftPage + 1) }, "/analysis")}
            >
              ›
            </button>
          </span>
        )}
      </section>

      <section className="panel queue" aria-label="Очередь разбора">
        <h2 className="panel-title">Очередь</h2>
        <SectionNote section={jobs} hide={singleFailure} />
        <div className="queue-bar">
          <StackedBar
            parts={QUEUE_STATUSES.map((status) => ({ value: byStatus[status], cls: status }))}
            width={229}
          />
          <ul className="legend">
            {QUEUE_STATUSES.map((status) => (
              <li key={status}>
                <i className={`dot ${status}`} />
                {STATUS_LABELS[status]} <span className="tabular">{jobs.state === "ready" ? num(byStatus[status]) : "—"}</span>
              </li>
            ))}
          </ul>
        </div>
        <div className="table-wrap">
          <table className="data">
            <colgroup>
              <col style={{ width: "19%" }} />
              <col style={{ width: "9%" }} />
              <col style={{ width: "14%" }} />
              <col style={{ width: "12%" }} />
              <col style={{ width: "15%" }} />
              <col style={{ width: "17%" }} />
              <col style={{ width: "14%" }} />
            </colgroup>
            <thead>
              <tr>
                <th>Игра</th>
                <th>Режим</th>
                <th>Статус</th>
                <th>Устройство</th>
                <th>Ранний старт</th>
                <th>Причина</th>
                <th>Действия</th>
              </tr>
            </thead>
            <tbody>
              {jobs.rows.map((j) => {
                const active = j.status === "pending" || j.status === "running";
                return (
                  <tr key={j.id}>
                    <td className="gcell">
                      <div className="game-name">{j.name ?? j.package_name}</div>
                      <div className="sub mono">{j.package_name}</div>
                    </td>
                    <td className="mono">{j.mode}</td>
                    <td>
                      <StatusPill status={j.status} />
                    </td>
                    <td className="mono">{j.device_serial ?? "—"}</td>
                    <td className="mono" title="earliest_at: раньше этого момента задача не стартует">
                      {dateTime(j.earliest_at)}
                    </td>
                    <td className={`mono ${j.error ? "err-text" : "dim"}`} title={j.error ?? j.blocked_reason ?? undefined}>
                      {/* Причины — snake_case-токены: переносим после подчёркивания, а не посреди слова. */}
                      {(j.blocked_reason ?? j.error ?? "—").split("_").map((part, i) => (
                        <Fragment key={i}>
                          {i > 0 && "_"}
                          {i > 0 && <wbr />}
                          {part}
                        </Fragment>
                      ))}
                    </td>
                    <td className="acts">
                      {j.result_id !== null && j.result_id !== undefined && (
                        <button
                          type="button"
                          className="btn"
                          title="Открыть результат разбора: в портфеле видны только успешные"
                          onClick={() => navigate(params, { result: String(j.result_id) }, "/analysis")}
                        >
                          Разбор
                        </button>
                      )}
                      {active && (
                        <button
                          type="button"
                          className="btn"
                          disabled={busyKey !== null}
                          title="Отменить задачу: игра снимается с устройства"
                          onClick={() => void run(`cancel:${j.id}`, () => analysisApi.cancelJob(j.id))}
                        >
                          Отменить
                        </button>
                      )}
                      {(j.status === "failed" || j.status === "cancelled") && (
                        <button
                          type="button"
                          className="btn"
                          disabled={busyKey !== null}
                          title="Вернуть задачу в очередь"
                          onClick={() => void run(`retry:${j.id}`, () => analysisApi.retryJob(j.id))}
                        >
                          Повторить
                        </button>
                      )}
                      {!active && j.status !== "failed" && j.status !== "cancelled" && (j.result_id === null || j.result_id === undefined) && (
                        <span className="dim">—</span>
                      )}
                    </td>
                  </tr>
                );
              })}
              {!jobs.rows.length && (
                <tr>
                  <td className="empty" colSpan={7}>
                    {jobs.state === "loading" ? "Загрузка…" : "Очередь разбора пуста."}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      <section className="panel devices" aria-label="Устройства">
        <h2 className="panel-title">Устройства</h2>
        <SectionNote section={devices} hide={singleFailure} />
        <ul className="device-list">
          {devices.rows.map((d) => (
            <li key={d.serial} className="device-row">
              <span className="mono dev-serial" title={d.serial}>
                {d.serial}
              </span>
              <span className="mono dev-status">{d.status}</span>
              <span className="dev-meta">
                {d.kind} · {d.android_release ?? "—"} · {d.screen ?? "—"} · заряд {d.battery_pct === null ? "—" : `${num(d.battery_pct)} %`}
              </span>
              <span className="dev-meta">
                задача {d.job_id === null ? "—" : `№ ${num(d.job_id)}`} · {d.wifi === null ? "связь неизвестна" : d.wifi ? "Wi-Fi" : "только сотовая"} ·{" "}
                {ago(d.last_seen_at)} назад
              </span>
            </li>
          ))}
          {!devices.rows.length && (
            <li className="empty">{devices.state === "loading" ? "Загрузка…" : "Устройств в пуле нет."}</li>
          )}
        </ul>
      </section>

      <section className="panel results" aria-label="Результаты разбора">
        <h2 className="panel-title">Результаты</h2>
        <SectionNote section={results} hide={singleFailure} />
        <div className="table-wrap">
          <table className="data">
            <colgroup>
              <col style={{ width: "19%" }} />
              <col style={{ width: "27%" }} />
              <col style={{ width: "18%" }} />
              <col style={{ width: "10%" }} />
              <col style={{ width: "11%" }} />
              <col style={{ width: "15%" }} />
            </colgroup>
            <thead>
              <tr>
                <th>Игра</th>
                <th>Схема игры</th>
                <th>Механики</th>
                <th className="num">MVP, дней</th>
                <th className="num">Покрытие</th>
                <th>Реклама</th>
              </tr>
            </thead>
            <tbody>
              {results.rows.map((r) => {
                const mvp = mvpDays(r);
                return (
                  <tr
                    key={r.id}
                    className="click"
                    onClick={() => navigate(params, { result: String(r.id) }, "/analysis")}
                  >
                    <td className="gcell">
                      <div className="game-name">{r.name ?? r.package_name}</div>
                      <div className="sub">
                        <StatusPill status={r.status} /> <span className="mono">{r.package_name}</span> ·{" "}
                        <span className="mono">{r.mode}</span> ·{" "}
                        <span className="mono" title="релиз таксономии, на котором сделан разбор">
                          {r.taxonomy_version ?? "—"}
                        </span>{" "}
                        ·{" "}
                        <button
                          type="button"
                          className="row-link"
                          onClick={(e) => {
                            e.stopPropagation();
                            navigate(params, { pkg: r.package_name }, "/analysis");
                          }}
                        >
                          карточка игры
                        </button>
                      </div>
                    </td>
                    <td>
                      <div className="loop" title={r.core_loop ?? undefined}>
                        {r.core_loop ?? "—"}
                      </div>
                    </td>
                    <td className="chips">
                      {(r.mechanic_tags ?? []).map((t) => (
                        <span key={t} className="chip">
                          {t}
                        </span>
                      ))}
                      {!(r.mechanic_tags ?? []).length && <span className="dim">—</span>}
                    </td>
                    <td className="num" title={mvp.hint}>
                      {mvp.text}
                    </td>
                    <td className="num">{r.coverage_percent === null || r.coverage_percent === undefined ? "—" : `${num(r.coverage_percent)} %`}</td>
                    <td className="chips">
                      {(r.ad_formats ?? []).map((f) => (
                        <span key={f} className="chip">
                          {f}
                        </span>
                      ))}
                      {!(r.ad_formats ?? []).length && <span className="dim">—</span>}
                    </td>
                  </tr>
                );
              })}
              {!results.rows.length && (
                <tr>
                  <td className="empty" colSpan={6}>
                    {results.state === "loading" ? "Загрузка…" : "Разборов ещё нет: портфель пуст."}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      {openResult && (
        <AnalysisDrawer
          id={Number(openResult)}
          suspended={!!openGame}
          onOpenGame={(pkg) => navigate(params, { pkg }, "/analysis")}
          onClose={() => navigate(params, { result: null }, "/analysis")}
        />
      )}
      {openGame && (
        <GameDrawer pkg={openGame} catNames={catNames} onClose={() => navigate(params, { pkg: null }, "/analysis")} />
      )}
    </section>
  );
}

function SectionNote({ section, hide }: { section: Section<unknown>; hide: boolean }) {
  if (hide || section.state !== "down" || !section.error) return null;
  return <p className="note">{section.error}</p>;
}

import { useEffect, useMemo, useState } from "react";
import type { LiveState } from "../useLive";
import { api, ApiError } from "../api";
import { StackedBar, Sparkline } from "../components/Charts";
import { clock, decimal, duration, num } from "../format";

const STATUS_LABELS: Record<string, string> = {
  done: "Завершено",
  running: "В процессе",
  pending: "В очереди",
  failed: "Ошибка",
  gone: "Удалено",
};

function outcomeOf(event: { kind: string; status: string; name: string | null; error: string | null }): string {
  if (event.status === "failed") return event.error ?? "ошибка";
  if (event.status === "gone") return "пропущено";
  if (event.status === "running") return event.kind === "detail" ? "собирается" : "открывает страницу";
  if (event.kind === "detail") return event.name ?? "сохранено";
  if (event.kind === "list") return "страница пройдена";
  return "жанры обновлены";
}

export default function Monitor({ live, runId }: { live: LiveState; runId?: number }) {
  const snap = live.snap;
  const [paused, setPaused] = useState(false);
  const [frozen, setFrozen] = useState<LiveState["snap"] | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ text: string; kind: "ok" | "err" } | null>(null);

  useEffect(() => {
    if (!paused) setFrozen(null);
  }, [paused]);

  // Как только обход снова в работе, сообщение о запуске не нужно: его заменяет живая очередь.
  useEffect(() => {
    if (snap?.run?.status === "running") setNotice(null);
  }, [snap?.run?.status]);

  const view = paused ? frozen ?? snap : snap;
  useEffect(() => {
    if (paused && !frozen) setFrozen(snap);
  }, [paused, frozen, snap]);

  const totals = useMemo(() => {
    const acc = { pending: 0, running: 0, done: 0, failed: 0, gone: 0 };
    const queue = view?.queue;
    for (const counts of [...Object.values(queue?.by_kind ?? {}), ...Object.values(queue?.other_kinds ?? {})]) {
      for (const key of Object.keys(acc) as (keyof typeof acc)[]) acc[key] += counts[key] ?? 0;
    }
    return acc;
  }, [view]);

  if (!view || (runId && !view.run)) {
    return (
      <section className="monitor">
        <p className="empty">
          {view ? `Прогон №${runId} не найден.` :
            live.status === "offline" ? "База недоступна: нет ни потока, ни опроса." : "Первый кадр…"}
        </p>
      </section>
    );
  }

  const rate = view.rate;
  // Последняя минутка ряда ещё не закрыта: показывать её как «скорость» — значит врать.
  const rateShown = rate.avg15 ?? view.eta.rate_per_min;
  const deltaRaw = rate.avg15 !== null && rate.avg15_prev !== null ? Math.round(rate.avg15 - rate.avg15_prev) : null;
  // ±1–2 задачи/мин — шум минутной выборки, а не тренд: красным он быть не должен.
  const noise = Math.max(2, Math.round((rate.avg15 ?? 0) * 0.1));
  const delta = deltaRaw === null ? null : Math.abs(deltaRaw) < noise ? 0 : deltaRaw;
  const left = totals.pending + totals.running;
  const dead = !!view.run && view.run.status !== "running" && left > 0;
  const stalled = dead || ((view.idle_seconds ?? 0) >= 120 && left > 0);
  const errorsTotal = totals.failed;
  const genres = view.genres.slice(0, 8);
  const events = view.events.slice(0, 11);
  const cards = view.feed.slice(0, 4);
  const tasks = view.events.slice(0, 6);

  const liveRun = snap?.run ?? null;
  // Возобновляем по живому статусу, а не по замороженной паузе ленте: обход может уже идти.
  const resumable = !!liveRun && liveRun.status !== "running" && left > 0;
  const startNew = !resumable && (!liveRun || liveRun.status === "finished");

  async function resume() {
    if (!liveRun) return;
    setBusy(true);
    setNotice(null);
    try {
      await api.resumeRun(liveRun.id);
      setNotice({ text: `Прогон №${liveRun.id} возобновлён: задачи снова в очереди`, kind: "ok" });
    } catch (err) {
      const detail = err instanceof ApiError && typeof err.detail === "string" ? err.detail : null;
      setNotice({ text: detail ?? "Не удалось возобновить сбор. Проверьте доступность сервера.", kind: "err" });
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="monitor">
      <div className="metrics" role="group" aria-label="Показатели обхода">
        <div className="metric">
          <span className="metric-label">Скорость сбора</span>
          <span className={`metric-value ${stalled ? "alarm" : ""}`} title={`среднее за ${rate.window_min ?? 15} мин`}>
            {decimal(rateShown, 0)} <span className="metric-unit">задач/мин</span>
            {delta !== null && (
              <span className={`delta ${delta > 0 ? "up" : delta < 0 ? "down" : ""}`}>
                {delta > 0 ? `+${delta}` : delta < 0 ? `${delta}` : "±0"}
              </span>
            )}
          </span>
        </div>
        <div className="metric">
          <span className="metric-label">Всего игр в базе</span>
          <span className="metric-value">{num(view.totals.games)}</span>
        </div>
        <div className="metric">
          <span className="metric-label">В очереди</span>
          <span className="metric-value">{num(totals.pending + totals.running)}</span>
        </div>
        <div className="metric">
          <span className="metric-label">Ошибок</span>
          <span className={`metric-value ${errorsTotal ? "alarm" : ""}`}>{num(errorsTotal)}</span>
        </div>
        <div className="metric">
          <span className="metric-label">Остаток</span>
          <span className={`metric-value ${stalled ? "alarm" : ""}`} title={stalled ? (dead ? `запуск ${view.run?.status}: остаток ${num(left)} задач не собран` : `нет движения ${duration(view.idle_seconds)}`) : `по среднему за ${rate.window_min ?? 15} мин`}>
            {stalled ? "—" : duration(view.eta.seconds)}
          </span>
        </div>
      </div>

      <section className="panel genres" aria-label="Очередь по жанрам">
        <h2 className="panel-title">
          Очередь по жанрам
          {resumable && (
            <button type="button" className="resume-run" onClick={() => void resume()} disabled={busy}>
              {busy ? "Возобновляем…" : `Возобновить сбор №${liveRun?.id}`}
            </button>
          )}
          {startNew && (
            <a className="resume-run" href="#/runs" title="Очередь пуста: новый прогон запускается на странице «Запуски»">
              Новый обход
            </a>
          )}
        </h2>
        {notice && (
          <p className={`note ${notice.kind}`} role={notice.kind === "err" ? "alert" : "status"}>{notice.text}</p>
        )}
        <div className="row-head">
          <span>Жанр</span>
          <span>Прогресс</span>
          <span>Карточки</span>
          <span>Страницы</span>
          <span title="переходы list-задач жанра по минутам">Темп</span>
          <span>Текущая</span>
        </div>
        <div className="rows">
          {genres.map((g) => (
            <div key={g.category_id} className={`row ${g.current ? "current" : ""}`}>
              <span className="g-name" title={g.name}>
                {g.name}
              </span>
              <StackedBar
                parts={[
                  { value: g.tasks.done, cls: "done" },
                  { value: g.tasks.running, cls: "running" },
                  { value: g.tasks.pending, cls: "pending" },
                  { value: g.tasks.failed, cls: "failed" },
                  { value: g.tasks.gone, cls: "gone" },
                ]}
              />
              <span className="g-pages tabular">
                {num(g.cards_collected)}/{num(g.cards_seen)}
              </span>
              <span className="g-str tabular">
                {g.pages_done}/{g.pages_total} стр
              </span>
              <Sparkline points={g.series.slice(-30)} width={50} />
              <span className={`g-cur mono ${g.current ? "" : "dim"}`} title={g.current ? "собирается сейчас" : "последняя карточка"}>
                {g.current ?? g.recent ?? "—"}
              </span>
            </div>
          ))}
          {!genres.length && <p className="empty">Задач жанров пока нет.</p>}
        </div>
        <ul className="legend">
          {(["done", "running", "pending", "failed", "gone"] as const).map((s) => (
            <li key={s}>
              <i className={`dot ${s}`} />
              {STATUS_LABELS[s]} <span className="tabular">{num(totals[s])}</span>
            </li>
          ))}
        </ul>
      </section>

      <section className="panel feed" aria-label="Живая лента">
        <h2 className="panel-title">
          Живая лента
          <button type="button" className={`pause ${paused ? "on" : ""}`} onClick={() => setPaused(!paused)}>
            <span className="pause-glyph" aria-hidden="true" />
            {paused ? "Продолжить" : "Пауза"}
          </button>
        </h2>
        <ul className="events">
          {events.map((e) => (
            <li key={`${e.kind}|${e.key}|${e.status}|${e.updated_at}`} className={`event ${e.status}`}>
              <span className="t mono">{clock(e.updated_at)}</span>
              <span className={`glyph ${e.status}`} aria-hidden="true" />
              <span className="k mono">{e.kind}</span>
              <span className="text" title={outcomeOf(e)}>
                <b className="mono">{e.key}</b> · {outcomeOf(e)}
              </span>
            </li>
          ))}
          {!events.length && <li className="empty">Пока тише: задач в работе нет.</li>}
        </ul>
      </section>

      <section className="panel cards" aria-label="Последние карточки">
        <h2 className="panel-title">
          Последние карточки
          <a className="all" href="#/games">
            Все →
          </a>
        </h2>
        <ul className="tiles">
          {cards.map((c) => (
            <li key={c.package_name} className="tile">
              <a href={`#/game/${encodeURIComponent(c.package_name)}`} className="tile-link">
                {c.icon_url ? <img src={c.icon_url} alt="" loading="lazy" width={56} height={56} /> : <span className="noicon" />}
                <span className="t-name">{c.name ?? c.package_name}</span>
                <span className="t-met">
                  <span className="t-meta tabular">
                    {c.rating_avg !== null ? `${String(c.rating_avg).replace(".", ",")} · ${num(c.rating_votes)} отз.` : "нет оценок"}
                  </span>
                  <span className="t-meta tabular">{c.downloads_text ?? "—"}</span>
                </span>
              </a>
            </li>
          ))}
          {!cards.length && <li className="empty">Карточек в базе ещё нет.</li>}
        </ul>
      </section>

      <section className="panel tasks" aria-label="Задачи">
        <h2 className="panel-title">
          Задачи
          {view.errors.length > 0 && (
            <span className="err-summary">
              {view.errors.slice(0, 2).map((e) => (
                <span key={e.kind} className="err-chip" title={`${e.sample} · ${clock(e.last_at)}`}>
                  <b className="mono">{e.kind}</b> ×{num(e.n)}
                  <span className="err-sample mono">{e.sample.replace(/^[^:]*:\s*/, "")}</span>
                </span>
              ))}
            </span>
          )}
        </h2>
        <div className="table-wrap">
        <table>
          <colgroup>
            <col style={{ width: "8.98%" }} />
            <col style={{ width: "25.92%" }} />
            <col style={{ width: "14.35%" }} />
            <col style={{ width: "11.09%" }} />
            <col style={{ width: "14.29%" }} />
            <col style={{ width: "25.37%" }} />
          </colgroup>
          <thead>
            <tr>
              <th>Kind</th>
              <th>Key</th>
              <th>Status</th>
              <th>Attempts</th>
              <th>Updated</th>
              <th>Error</th>
            </tr>
          </thead>
          <tbody>
            {tasks.map((t) => (
              <tr key={`${t.kind}|${t.key}|${t.updated_at}`}>
                <td className="mono">{t.kind}</td>
                <td className="mono key">{t.key}</td>
                <td>
                  <span className={`pill s-${t.status}`}>{t.status}</span>
                </td>
                <td className="tabular">{t.attempts}/{view.max_attempts}</td>
                <td className="mono">{clock(t.updated_at)}</td>
                <td className={`mono ${t.error ? "err" : "muted"}`}>{t.error ?? "—"}</td>
              </tr>
            ))}
            {!tasks.length && (
              <tr>
                <td className="empty" colSpan={6}>
                  Переходов задач ещё нет: очередь стоит.
                </td>
              </tr>
            )}
          </tbody>
        </table>
        </div>
      </section>
    </section>
  );
}

import type { GapLaunch, GapProgress } from "../gapApi";
import { dateTime, num } from "../format";
import { EXACT, RELATIONS, gapNavigate, stateName } from "./GapUI";

const OPERATIONS: Record<string, string> = { check: "Проверка RuStore", recompute: "Пересчёт выводов", collect: "Сбор карточек Google Play" };

function searchLimit(launch: GapLaunch): number | null {
  const b = launch.budget;
  if (!b) return null;
  return b.queries_per_candidate * Math.max(launch.total, 1) * b.search_pages + 20;
}

function Launch({ launch }: { launch: GapLaunch }) {
  const percent = launch.total ? Math.min(100, Math.round((launch.done / launch.total) * 100)) : 0;
  const limit = searchLimit(launch);
  return (
    <div className="gap-launch-item">
      <div className="gap-launch-head">
        <b>{OPERATIONS[launch.operation ?? ""] ?? stateName(launch.operation ?? "—")}</b>
        <span className={`gap-state ${launch.status === "done" ? "found" : launch.status === "failed" ? "pick-rejected" : ""}`}>{stateName(launch.status)}</span>
        <span className="tabular">
          {num(launch.done)} / {num(launch.total)} кандидатов
        </span>
        {launch.failed > 0 && <span className="note err">ошибок: {num(launch.failed)}</span>}
      </div>
      <div className="gap-meter" role="progressbar" aria-label="Проверено кандидатов" aria-valuemin={0} aria-valuemax={launch.total || 1} aria-valuenow={launch.done}>
        <i style={{ width: `${percent}%` }} />
      </div>
      <p className="dim">
        Карточки RuStore: <b className="tabular">{num(launch.spent.card)}</b>
        {launch.budget ? ` из ${num(launch.budget.rs_cards)}` : ""} · страницы поиска: <b className="tabular">{num(launch.spent.search)}</b>
        {limit === null ? "" : ` из ${num(limit)}`} · последний сигнал обработчика: {dateTime(launch.heartbeat_at)}
      </p>
      {launch.partial && (
        <p className="dim">
          Результат частичный: у части кандидатов проверка не завершена — исчерпан бюджет, поиск не просмотрен до конца или аналоги не
          проверены. Причина указана в строке кандидата.
        </p>
      )}
      {launch.last_error && <p className="gap-error">Последняя ошибка: {launch.last_error}</p>}
    </div>
  );
}

export default function GapProgressPanel({
  progress,
  busy,
  onLaunch,
  onWorker,
  onStop,
  onResume,
}: {
  progress: GapProgress;
  busy: boolean;
  onLaunch: () => void;
  onWorker: () => void;
  onStop: () => void;
  onResume: () => void;
}) {
  const { worker, result, launches } = progress;
  const active = worker.alive || worker.queued > 0 || launches.some((l) => l.status === "running" || l.status === "pending");
  return (
    <section className="panel gap-progress" aria-labelledby="gap-progress-title">
      <div className="gap-toolbar">
        <h2 id="gap-progress-title" className="panel-title">
          Сопоставление и обработчик
        </h2>
        <button type="button" className="btn" disabled={busy || progress.run.status === "cancelled"} onClick={onLaunch}>
          Запустить сопоставление
        </button>
        <button type="button" className="btn" disabled={busy || !worker.queued} onClick={onWorker} title="Поднять обработчик для уже поставленных в очередь задач">
          Запустить обработчик
        </button>
        <button type="button" className="btn" disabled={busy || !active} onClick={onStop}>
          Остановить
        </button>
        <button type="button" className="btn" disabled={busy || progress.run.status !== "cancelled"} onClick={onResume} title="Вернуть остановленную выборку в работу">
          Возобновить
        </button>
      </div>
      <dl className="props">
        <dt>Обработчик</dt>
        <dd>
          {worker.alive ? "работает" : worker.queued ? "не запущен" : "нет задач"}
          {worker.registry.pid !== null && <span className="mono"> · pid {worker.registry.pid}</span>}
          {worker.registry.exit_code !== null && <span className="note err"> · завершился с кодом {worker.registry.exit_code}</span>}
        </dd>
        <dt>Задач в очереди</dt>
        <dd className="tabular">{num(worker.queued)}</dd>
      </dl>
      {launches.length ? launches.map((launch, i) => <Launch key={launch.launch_id ?? i} launch={launch} />) : <p className="dim">Запусков сопоставления из интерфейса ещё не было.</p>}
      <h3>Итог по выборке</h3>
      <dl className="props">
        <dt>Кандидатов</dt>
        <dd className="tabular">{num(result.candidates)}</dd>
        <dt>Проверено</dt>
        <dd className="tabular">
          {num(result.checked)} из {num(result.candidates)}
        </dd>
        <dt>Точное соответствие</dt>
        <dd className="gap-result-links">
          {Object.entries(EXACT).map(([key, label]) => (
            <button key={key} type="button" className="btn" onClick={() => gapNavigate({ state: key, offset: null })}>
              {label}: <b className="tabular">{num(result.exact_state[key] ?? 0)}</b>
            </button>
          ))}
        </dd>
        <dt>Связи с RuStore</dt>
        <dd className="gap-result-links">
          {result.links_total === 0 ? (
            <span className="dim">связей нет</span>
          ) : (
            Object.entries(result.links).map(([key, count]) => (
              <span key={key} className="gap-state">
                {RELATIONS[key] ?? key}: <b className="tabular">{num(count)}</b>
              </span>
            ))
          )}
        </dd>
        <dt>Устарело</dt>
        <dd className="tabular">{num(result.stale)}</dd>
      </dl>
      <p className="dim">
        «Проверка не завершена» означает, что поиск не просмотрен до конца, бюджет исчерпан, карточка Google Play не загружена, данные
        устарели или найденное совпадение по названию ждёт подтверждения. Это не отсутствие игры в RuStore.
      </p>
    </section>
  );
}

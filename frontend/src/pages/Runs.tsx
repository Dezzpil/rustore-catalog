import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { api, ApiError, apiErrorText, type RunRow } from "../api";
import { dateTime, num } from "../format";

/** Прогон без движения задач дольше этого считается зависшим; порог совпадает с серверным. */
const STUCK_MINUTES = 10;

function isStuck(r: RunRow): boolean {
  if (r.status !== "running") return false;
  return !r.last_task_at || Date.now() - Date.parse(r.last_task_at) > STUCK_MINUTES * 60_000;
}

function StartRunForm({ onStarted }: { onStarted: () => void }) {
  const [maxPages, setMaxPages] = useState("");
  const [genres, setGenres] = useState("");
  const [busy, setBusy] = useState(false);
  const [started, setStarted] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    const categories = genres.split(",").map((genre) => genre.trim()).filter(Boolean);
    try {
      const { id } = await api.startRun({
        max_pages: maxPages === "" ? undefined : Number(maxPages),
        categories: categories.length ? categories : undefined,
      });
      setStarted(id);
      onStarted();
    } catch (err) {
      if (err instanceof ApiError && typeof err.detail === "string") {
        setError(err.detail);
      } else {
        setError("Не удалось запустить обход. Проверьте параметры и доступность сервера.");
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="panel run-launch" onSubmit={(event) => void submit(event)} aria-label="Новый обход каталога">
      <div className="filters">
        <label className="mini">
          Страниц на жанр
          <input type="number" min={0} max={2147483647} step={1} placeholder="Авто"
            value={maxPages} onChange={(event) => setMaxPages(event.target.value)} />
        </label>
        <label className="mini">
          Коды жанров
          <input type="text" placeholder="Например, puzzle, casual"
            value={genres} onChange={(event) => setGenres(event.target.value)} />
        </label>
        <button type="submit" className="btn" disabled={busy}>
          {busy ? "Запускаем…" : "Запустить обход"}
        </button>
      </div>
      <p className="note">0 — все страницы. Для пустых полей используются настройки сервера.</p>
      {error && <p className="note err" role="alert">{error}</p>}
      {started !== null && (
        <p className="note" role="status">
          <a href={`#/monitor?run_id=${started}`}>Открыть монитор прогона №{started}</a>
        </p>
      )}
    </form>
  );
}

function FinishDialog({ run, onClose, onDone }: { run: RunRow; onClose: () => void; onDone: () => void }) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    heading.current?.focus();
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  async function submit() {
    setBusy(true);
    setError(null);
    try {
      await api.finishRun(run.id, reason);
      onDone();
    } catch (err) {
      setError(apiErrorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <div className="backdrop" onClick={onClose} />
      <section className="panel modal" role="dialog" aria-modal="true" aria-labelledby="finish-run-title" aria-busy={busy}>
        <h2 id="finish-run-title" className="panel-title" tabIndex={-1} ref={heading}>
          Завершить зависший прогон #{run.id}
        </h2>
        <p className="note">
          Задачи в статусе «running» вернутся в ожидание, прогон получит статус «stopped» и останется возобновляемым. Причина
          сохранится в прогоне.
        </p>
        <label className="modal-field">
          Причина закрытия (обязательно)
          <textarea required maxLength={500} rows={3} value={reason} onChange={(e) => setReason(e.target.value)} />
        </label>
        {error && (
          <p className="note err" role="alert">
            {error}
          </p>
        )}
        <div className="acts">
          <button type="button" className="btn" disabled={busy || !reason.trim()} onClick={() => void submit()}>
            Завершить прогон
          </button>
          <button type="button" className="btn" disabled={busy} onClick={onClose}>
            Отмена
          </button>
        </div>
      </section>
    </>
  );
}

export default function Runs() {
  const [rows, setRows] = useState<RunRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [finishing, setFinishing] = useState<RunRow | null>(null);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    let alive = true;
    api
      .runs()
      .then((res) => {
        if (!alive) return;
        setRows(res);
        setError(null);
      })
      .catch((e) => alive && setError(String(e.message ?? e)));
    return () => {
      alive = false;
    };
  }, [reload]);

  return (
    <div className="section">
      <div className="list-head">
        <h2 className="section-title">Запуски обхода</h2>
        <span className="found">
          {rows ? (
            <>
              <b className="tabular">{num(rows.length)}</b> записей
            </>
          ) : (
            "…"
          )}
        </span>
      </div>
      <StartRunForm onStarted={() => setReload((n) => n + 1)} />
      <div className="panel table-panel">
        {error ? (
          <p className="empty">{error}</p>
        ) : !rows ? (
          <p className="empty">Загрузка…</p>
        ) : (
          <div className="table-wrap">
            <table className="data">
              <thead>
                <tr>
                  <th>#</th>
                  <th>Статус</th>
                  <th>Начало</th>
                  <th>Конец</th>
                  <th>Движение задач</th>
                  <th>Страниц на жанр</th>
                  <th>Жанры</th>
                  <th>Задачи</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => {
                  const kinds = Object.entries(r.progress ?? {});
                  const cats = (r.params?.categories as string[] | undefined) ?? null;
                  const stuck = isStuck(r);
                  return (
                    <tr key={r.id}>
                      <td className="mono">
                        <a className="run-link" href={`#/monitor?run_id=${r.id}`}
                          aria-label={`Монитор прогона №${r.id}`}>{r.id}</a>
                      </td>
                      <td>
                        <span className={`pill s-${r.status}`}>{r.status}</span>
                        {stuck && <div className="note err">завис: нет движения задач</div>}
                        {r.stop_reason && <div className="dim">Причина: {r.stop_reason}</div>}
                        {stuck && (
                          <div className="acts">
                            <button type="button" className="btn" onClick={() => setFinishing(r)}>
                              Завершить зависший прогон
                            </button>
                          </div>
                        )}
                      </td>
                      <td>{dateTime(r.started_at)}</td>
                      <td>{r.finished_at ? dateTime(r.finished_at) : "—"}</td>
                      <td>{r.last_task_at ? dateTime(r.last_task_at) : "нет"}</td>
                      <td className="num">{r.max_pages === 0 || r.max_pages === null ? "все" : r.max_pages}</td>
                      <td className="dim">{cats ? cats.join(", ") : "все жанры"}</td>
                      <td className="prog">
                        {kinds.length === 0 ? (
                          "—"
                        ) : (
                          kinds.map(([kind, st]) => (
                            <span key={kind} className="prog-kind">
                              <b>{kind}</b>
                              {Object.entries(st).map(([s, n]) => (
                                <i key={s} className={`prog-${s}`}>
                                  {s} {num(n)}
                                </i>
                              ))}
                            </span>
                          ))
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
      {finishing && (
        <FinishDialog
          run={finishing}
          onClose={() => setFinishing(null)}
          onDone={() => {
            setFinishing(null);
            setReload((n) => n + 1);
          }}
        />
      )}
    </div>
  );
}

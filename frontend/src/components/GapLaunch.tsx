import { useEffect, useMemo, useRef, useState } from "react";
import { apiErrorText } from "../api";
import { gapApi, type GapBudget, type GapRun, type StartInput } from "../gapApi";
import { decimal, num } from "../format";

const LIMITS = { rs_cards: [0, 300], search_pages: [1, 3], queries_per_candidate: [1, 3] } as const;
const MAX_ITEMS = 1000;
type Scope = "top" | "all" | "ids";

function parseIds(text: string): string[] {
  return [...new Set(text.split(/[\s,;]+/).map((v) => v.trim()).filter(Boolean))];
}

function clampInt(value: string, low: number, high: number, fallback: number): number {
  const parsed = Number.parseInt(value, 10);
  if (Number.isNaN(parsed)) return fallback;
  return Math.min(high, Math.max(low, parsed));
}

export default function GapLaunch({ run, onClose, onStarted }: { run: GapRun; onClose: () => void; onStarted: (message: string) => void }) {
  const [operation, setOperation] = useState<"check" | "recompute">("check");
  const [scope, setScope] = useState<Scope>("top");
  const [limit, setLimit] = useState(50);
  const [ids, setIds] = useState("");
  const [budget, setBudget] = useState<GapBudget>({ rs_cards: 20, search_pages: 1, queries_per_candidate: 3 });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    heading.current?.focus();
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const all = Math.min(run.candidates, MAX_ITEMS);
  const idsList = useMemo(() => parseIds(ids), [ids]);
  const count = scope === "top" ? Math.min(limit, run.candidates || MAX_ITEMS) : scope === "all" ? all : idsList.length;
  const searchLimit = budget.queries_per_candidate * Math.max(count, 1) * budget.search_pages + 20;
  const problem =
    !run.candidates ? "В выборке нет кандидатов" :
    scope === "ids" && !idsList.length ? "Укажите хотя бы один пакет" :
    scope === "ids" && idsList.length > MAX_ITEMS ? `Не больше ${MAX_ITEMS} пакетов` :
    scope === "top" && limit > run.candidates ? `В выборке всего ${num(run.candidates)} кандидатов` :
    null;

  async function submit() {
    setBusy(true);
    setError(null);
    const payload: StartInput = { operation, budget };
    if (scope === "ids") payload.app_ids = idsList;
    else if (scope === "all") Object.assign(payload, { limit: all, sort: "id" as const, order: "asc" as const });
    else Object.assign(payload, { limit, sort: "ratings" as const, order: "desc" as const });
    try {
      const result = await gapApi.start(run.id, payload);
      onStarted(
        `Запуск сопоставления: ${num(result.launch?.candidates ?? 0)} кандидатов, обработчик ${
          result.worker.state === "started" ? "поднят" : result.worker.state === "running" ? "уже работает" : "не запущен"
        }.`,
      );
    } catch (err) {
      setError(apiErrorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <div className="backdrop" onClick={onClose} />
      <section className="panel modal gap-launch" role="dialog" aria-modal="true" aria-labelledby="gap-launch-title" aria-busy={busy}>
        <h2 id="gap-launch-title" className="panel-title" tabIndex={-1} ref={heading}>
          Запуск сопоставления · выборка #{run.id}
        </h2>
        <fieldset className="gap-launch-fields" disabled={busy}>
          <legend>Что делать</legend>
          <label className="gap-check">
            <input type="radio" name="gap-launch-operation" checked={operation === "check"} onChange={() => setOperation("check")} />
            <span>
              <b>Проверить RuStore</b> — точные совпадения и поиск по названию; аналоги считаются, если в релизе таксономии есть утверждённые механики.
            </span>
          </label>
          <label className="gap-check">
            <input type="radio" name="gap-launch-operation" checked={operation === "recompute"} onChange={() => setOperation("recompute")} />
            <span>
              <b>Пересчитать выводы</b> — аналоги и объяснения по уже собранным наблюдениям, без новых карточек Google Play.
            </span>
          </label>
        </fieldset>
        <fieldset className="gap-launch-fields" disabled={busy}>
          <legend>Кого проверять</legend>
          <label className="gap-check">
            <input type="radio" name="gap-launch-scope" checked={scope === "top"} onChange={() => setScope("top")} />
            <span>
              Первые по числу оценок Google Play
              <input
                type="number"
                min={1}
                max={MAX_ITEMS}
                value={limit}
                aria-label="Сколько кандидатов"
                onChange={(e) => setLimit(clampInt(e.target.value, 1, MAX_ITEMS, 50))}
              />
            </span>
          </label>
          <label className="gap-check">
            <input type="radio" name="gap-launch-scope" checked={scope === "all"} onChange={() => setScope("all")} />
            <span>
              Всю выборку{run.candidates > MAX_ITEMS ? ` — за один запуск не больше ${num(MAX_ITEMS)} из ${num(run.candidates)}` : ` — ${num(all)} кандидатов`}
            </span>
          </label>
          <label className="gap-check">
            <input type="radio" name="gap-launch-scope" checked={scope === "ids"} onChange={() => setScope("ids")} />
            <span>Список пакетов ниже</span>
          </label>
          {scope === "ids" && (
            <textarea
              className="gap-launch-ids"
              rows={4}
              value={ids}
              onChange={(e) => setIds(e.target.value)}
              aria-label="Пакеты Google Play, по одному на строку"
              placeholder="com.example.game"
            />
          )}
        </fieldset>
        <fieldset className="gap-launch-fields gap-launch-budget" disabled={busy}>
          <legend>Бюджет запросов к RuStore</legend>
          <label>
            Карточек RuStore
            <input
              type="number"
              min={LIMITS.rs_cards[0]}
              max={LIMITS.rs_cards[1]}
              value={budget.rs_cards}
              onChange={(e) => setBudget((b) => ({ ...b, rs_cards: clampInt(e.target.value, LIMITS.rs_cards[0], LIMITS.rs_cards[1], b.rs_cards) }))}
            />
          </label>
          <label>
            Страниц поиска
            <input
              type="number"
              min={LIMITS.search_pages[0]}
              max={LIMITS.search_pages[1]}
              value={budget.search_pages}
              onChange={(e) => setBudget((b) => ({ ...b, search_pages: clampInt(e.target.value, LIMITS.search_pages[0], LIMITS.search_pages[1], b.search_pages) }))}
            />
          </label>
          <label>
            Запросов на кандидата
            <input
              type="number"
              min={LIMITS.queries_per_candidate[0]}
              max={LIMITS.queries_per_candidate[1]}
              value={budget.queries_per_candidate}
              onChange={(e) => setBudget((b) => ({ ...b, queries_per_candidate: clampInt(e.target.value, LIMITS.queries_per_candidate[0], LIMITS.queries_per_candidate[1], b.queries_per_candidate) }))}
            />
          </label>
        </fieldset>
        <p className="dim">
          Кандидатов: <b className="tabular">{num(count)}</b> · карточек RuStore не больше <b className="tabular">{num(budget.rs_cards)}</b>{" "}
          {count ? `(≈ ${decimal(budget.rs_cards / count)} на кандидата)` : ""} · страниц поиска не больше{" "}
          <b className="tabular">{num(searchLimit)}</b>. Исчерпанный бюджет не считается отсутствием игры: такой кандидат останется с пометкой «Проверка не завершена».
        </p>
        {problem && <p className="note err">{problem}</p>}
        {error && (
          <p className="note err" role="alert">
            {error}
          </p>
        )}
        <div className="acts">
          <button type="button" className="btn" disabled={busy || !!problem} onClick={() => void submit()}>
            Запустить
          </button>
          <button type="button" className="btn" disabled={busy} onClick={onClose}>
            Отмена
          </button>
        </div>
      </section>
    </>
  );
}

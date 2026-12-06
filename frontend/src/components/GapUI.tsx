import { Fragment, type ReactNode } from "react";
import type { Claim, GapProfile, GapTask } from "../gapApi";
import { dateTime, num } from "../format";

export const EXACT: Record<string, string> = { found: "Соответствие найдено", not_found_by_search: "Не найдено выполненным поиском", unchecked: "Проверка не завершена" };
export const PICKS: Record<string, string> = { confirmed: "Отобран", rejected: "Отклонён", unsure: "Не уверен", unreviewed: "Без решения" };
export const FLAGS: Record<string, string> = { no_exact_match: "Нет точного соответствия в выполненном поиске", only_aggregator: "Только агрегаторные карточки", few_direct_analogs: "Мало подтверждённых аналогов", functional_difference: "Подтверждённое функциональное различие", availability_issue: "Ограничение доступности" };
export const STATES: Record<string, string> = { ...EXACT, complete: "Исследование завершено", limited: "Частично / ограничено", stale: "Устарело" };
export const RELATIONS: Record<string, string> = { same_package: "Тот же пакет", other_build: "Другая сборка", possible_match: "Возможное соответствие", direct_analog: "Прямой аналог", related: "Смежная игра" };
const STATUS: Record<string, string> = { pending: "Ожидает worker", queued: "В очереди", running: "Выполняется", done: "Готово", failed: "Ошибка", cancelled: "Отменено", blocked: "Доступ ограничен", confirmed: "Подтверждено", rejected: "Отклонено", unsure: "Не уверен", needs_recheck: "Нужна перепроверка", proposed: "Предложено, не подтверждено", suggested: "Предложено, не подтверждено", inferred: "Предположение", unknown: "Неизвестно", outdated: "Сохранённый отчёт устарел", stopped: "Остановлено", finished: "Завершено", planned: "Запланировано", partial: "Частично" };
const FIELDS: Record<string, string> = { primary_mechanic: "Основная механика", core_loop: "Игровой цикл", mechanic_tags: "Механики", languages: "Языки", offline: "Офлайн", multiplayer: "Мультиплеер", controls: "Управление", monetization: "Монетизация", availability_issue: "Ограничения доступности", taxonomy_version: "Версия таксономии", title: "Название", developer: "Разработчик", summary: "Краткое описание", description: "Описание", genre: "Жанр", ratings: "GP: число оценок", reviews: "GP: число отзывов", score: "GP: рейтинг, из 5", installs_text: "GP: накопительные установки", installs_min: "GP: нижняя граница установок", price: "Цена", currency: "Валюта", free: "Бесплатно", version: "Версия", app_id: "Пакет GP", url: "URL", country: "Страна", lang: "Язык", source: "Источник", query: "Запрос", fetched_at: "Получено", complete: "Проверка завершена", confirmed_products: "Подтверждённые продукты", pending_candidates: "Ожидающие кандидаты", cards: "Карточек GP", rs_cards: "Карточек RuStore", search_pages: "Страниц поиска", queries_per_candidate: "Запросов на кандидата", hubs: "Хабы", genres: "Жанры", google_play: "Google Play" };
export const fieldName = (key: string) => FIELDS[key] ?? key;
export const stateName = (state: string) => STATUS[state] ?? state;

export function gapHref(params: URLSearchParams, patch: Record<string, string | null> = {}) {
  const next = new URLSearchParams(params);
  next.set("view", "gap");
  for (const [key, value] of Object.entries(patch)) {
    if (value === null || value === "") next.delete(key);
    else next.set(key, value);
  }
  return `#/stats?${next}`;
}
export function gapNavigate(patch: Record<string, string | null>, replace = false) {
  const params = new URLSearchParams(window.location.hash.split("?")[1] ?? "");
  const href = gapHref(params, patch);
  if (replace) {
    window.history.replaceState(null, "", href);
    window.dispatchEvent(new HashChangeEvent("hashchange"));
  } else window.location.hash = href;
}

/** Never interpret evidence as HTML, or turn arbitrary source URLs into links. */
export function Value({ value }: { value: unknown }) {
  if (value === null || value === undefined || value === "") return <span className="dim">Неизвестно</span>;
  if (typeof value === "boolean") return <>{value ? "Да" : "Нет (false)"}</>;
  if (typeof value === "number") return <>{num(value)}</>;
  if (typeof value === "string") return <>{value}</>;
  return <pre className="gap-json">{JSON.stringify(value, null, 2)}</pre>;
}
export function RecordFields({ value }: { value: Record<string, unknown> }) {
  return Object.keys(value).length ? <dl className="gap-props">{Object.entries(value).map(([key, item]) => <Fragment key={key}><dt>{fieldName(key)}</dt><dd><Value value={item} /></dd></Fragment>)}</dl> : <p className="dim">Сведения не записаны.</p>;
}
export function ProfileValue({ claim }: { claim: Claim | string | undefined }) {
  if (claim === undefined) return <span className="dim">Неизвестно</span>;
  if (typeof claim === "string") return <>{claim}</>;
  return <><span>{stateName(claim.status)}: </span><Value value={claim.value} /></>;
}
export function Profile({ profile }: { profile: GapProfile }) {
  return Object.keys(profile).length ? <dl className="gap-props">{Object.entries(profile).map(([key, claim]) => <Fragment key={key}>
    <dt>{fieldName(key)}</dt><dd><ProfileValue claim={claim} />{typeof claim !== "string" && <details><summary>Основания ({claim.evidence.length})</summary>{claim.evidence.length ? claim.evidence.map((ev, i) => <RecordFields key={i} value={ev} />) : <p className="dim">Основания не записаны.</p>}</details>}</dd>
  </Fragment>)}</dl> : <p className="dim">Профиль не заполнен; свойства неизвестны, а не отсутствуют.</p>;
}
export function safeStoreUrl(raw: string, store: "gp" | "rs"): string | null {
  try {
    const url = new URL(raw);
    if (url.protocol !== "https:" || url.username || url.password || url.port) return null;
    if (store === "gp" && url.hostname === "play.google.com" && url.pathname === "/store/apps/details" && /^[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+$/.test(url.searchParams.get("id") ?? "")) return url.href;
    if (store === "rs" && ["rustore.ru", "www.rustore.ru"].includes(url.hostname) && /^\/catalog\/app\/[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+\/?$/.test(url.pathname)) return url.href;
  } catch { /* Untrusted URL remains non-interactive. */ }
  return null;
}
export function StoreLink({ url, store, children }: { url: string; store: "gp" | "rs"; children: ReactNode }) {
  const safe = safeStoreUrl(url, store);
  return safe ? <a className="ext" href={safe} target="_blank" rel="noopener noreferrer">{children} (новая вкладка)</a> : <span className="dim">Ссылка магазина недоступна: неподдерживаемый URL.</span>;
}
export function QueueNotice() {
  return <p className="gap-notice">Задачи выполняет отдельный обработчик: поднимите его кнопкой «Запустить сопоставление» или «Запустить обработчик». Из командной строки: <code>.venv/bin/python -m rustore_catalog gap work --apply</code>.</p>;
}
export function GapTasks({ tasks }: { tasks: GapTask[] }) {
  if (!tasks.length) return <p className="dim">Задач нет.</p>;
  return <div className="table-wrap"><table className="data gap-table gap-tasks"><caption>Локальная очередь проверок гэпа — без устройств</caption><thead><tr><th scope="col">Задача</th><th scope="col">Состояние / попытки</th><th scope="col">Время</th><th scope="col">Ошибка источника</th></tr></thead><tbody>{tasks.map(task => <tr key={task.id}>
    <td><b>#{task.id} · {task.kind}</b><div className="mono">{task.key}</div></td>
    <td>{stateName(task.status)} <span className="mono">({task.status})</span><div>Попыток: {num(task.attempts)}</div></td>
    <td>Начало: {dateTime(task.started_at)}<br />Конец: {dateTime(task.finished_at)}<br />Сигнал worker: {dateTime(task.heartbeat_at)}</td>
    <td>{task.error ? <span className="gap-error">{task.error}</span> : <span className="dim">Не записана</span>}</td>
  </tr>)}</tbody></table></div>;
}

import { useEffect, useMemo, useRef, useState } from "react";
import { api, csvUrl, dictionaries, type Category, type Game, type Tag } from "../api";
import { decimal, num } from "../format";
import GameDrawer from "../components/GameDrawer";

const PAGE_SIZES = [25, 50, 100, 250];

export default function Games({ params }: { params: URLSearchParams }) {
  const [dict, setDict] = useState<{ categories: Category[]; tags: Tag[] } | null>(null);
  const [data, setData] = useState<{ total: number; items: Game[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(true);
  const open = params.get("pkg");

  useEffect(() => {
    dictionaries().then(setDict).catch(() => setDict(null));
  }, []);

  const query = useMemo(() => {
    const p = new URLSearchParams();
    for (const key of ["q", "category", "tag", "min_downloads", "min_rating", "min_votes", "free", "sort", "order"]) {
      const v = params.get(key);
      if (v) p.set(key, v);
    }
    const size = params.get("limit") ?? "50";
    const page = Math.max(1, Number(params.get("page") ?? "1") || 1);
    p.set("limit", size);
    p.set("offset", String((page - 1) * Number(size)));
    return p;
  }, [params.toString()]);

  useEffect(() => {
    let alive = true;
    setBusy(true);
    api.games(query)
      .then((res) => alive && (setData(res), setError(null)))
      .catch((err) => alive && setError(String(err.message ?? err)))
      .finally(() => alive && setBusy(false));
    return () => {
      alive = false;
    };
  }, [query.toString()]);

  const catNames = useMemo(() => Object.fromEntries((dict?.categories ?? []).map((c) => [c.id, c.name ?? c.id])), [dict]);
  const limit = Number(query.get("limit") ?? 50);
  const total = data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / limit));
  const page = Math.max(1, Number(params.get("page") ?? "1") || 1);

  return (
    <div className="section games-section">
      <Filters params={params} dict={dict} catNames={catNames} />
      <div className="list-head">
        <span className="found">
          Найдено <b className="tabular">{num(total)}</b>
          {busy && <i className="busy" aria-hidden="true" />}
        </span>
        <Pager page={page} pages={pages} params={params} />
        <a
          className={total ? "csv-button" : "csv-button off"}
          href={total ? csvUrl(query) : undefined}
          download
          aria-disabled={total ? undefined : true}
          title={total ? "Выгрузить отфильтрованный список" : "Нечего выгружать"}
        >
          CSV
        </a>
      </div>
      <div className="panel table-panel">
        {error ? (
          <p className="empty">{error}</p>
        ) : !data || !data.items.length ? (
          <p className="empty">{busy ? "Загрузка…" : "Ничего не найдено — ослабьте фильтры"}</p>
        ) : (
          <div className="table-wrap">
            <table className="data">
              <thead>
                <tr>
                  <th aria-label="иконка" />
                  <Sortable params={params} sort="name" label="Игра" />
                  <th>Жанры</th>
                  <th className="col-narrow">Тематики</th>
                  <Sortable params={params} sort="rating" label="Рейтинг" num />
                  <Sortable params={params} sort="votes" label="Оценок" num />
                  <Sortable params={params} sort="downloads" label="Скачиваний" num narrow2 />
                  <Sortable params={params} sort="monthly" label="За месяц" num />
                  <Sortable params={params} sort="weekly" label="За неделю" num narrow />
                </tr>
              </thead>
              <tbody>
                {data.items.map((g) => (
                  <tr key={g.package_name} className="click" onClick={() => navigate(params, { pkg: g.package_name })}>
                    <td className="icon">
                      {g.icon_url ? <img loading="lazy" src={g.icon_url} alt="" /> : <span className="noicon" />}
                    </td>
                    <td className="gcell">
                      <div className="game-name">{g.name ?? g.package_name}</div>
                      <div className="sub">
                        {g.company_name ?? "—"} · <span className="mono">{g.package_name}</span>
                      </div>
                    </td>
                    <td className="chips">
                      {(g.categories ?? []).slice(0, 3).map((c) => (
                        <span key={c} className="chip cat">
                          {catNames[c] ?? c}
                        </span>
                      ))}
                      {(g.categories ?? []).length > 3 && <span className="chip more">+{(g.categories ?? []).length - 3}</span>}
                    </td>
                    <td className="chips col-narrow">
                      {(g.tags ?? []).slice(0, 4).map((t) => (
                        <span key={t} className="chip">
                          {t}
                        </span>
                      ))}
                    </td>
                    <td className="num">{decimal(g.rating_avg)}</td>
                    <td className="num">{num(g.rating_votes)}</td>
                    <td className="num col-narrow-2">{g.downloads_text ?? "—"}</td>
                    <td className="num strong">{num(g.monthly_downloads)}</td>
                    <td className="num dim col-narrow">{num(g.weekly_downloads)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
      {open && <GameDrawer pkg={open} catNames={catNames} onClose={() => navigate(params, { pkg: null })} />}
    </div>
  );
}

export function navigate(params: URLSearchParams, patch: Record<string, string | null>, path = "/games") {
  const p = new URLSearchParams(params);
  for (const [k, v] of Object.entries(patch)) {
    if (v === null || v === "") p.delete(k);
    else p.set(k, v);
  }
  const q = p.toString();
  window.location.hash = q ? `${path}?${q}` : path;
}

function Sortable({ params, sort, label, num: isNum, narrow, narrow2 }: { params: URLSearchParams; sort: string; label: string; num?: boolean; narrow?: boolean; narrow2?: boolean }) {
  const active = params.get("sort") === sort;
  const order = active ? (params.get("order") === "asc" ? "asc" : "desc") : null;
  return (
    <th className={[isNum ? "num" : "", narrow ? "col-narrow" : "", narrow2 ? "col-narrow-2" : ""].join(" ").trim() || undefined}>
      <button
        type="button"
        className={`sort ${active ? "on" : ""}`}
        onClick={() => navigate(params, { sort, order: active ? (order === "desc" ? "asc" : "desc") : "desc", page: null })}
      >
        {label}
        {active && <i className="arrow">{order === "asc" ? "▲" : "▼"}</i>}
      </button>
    </th>
  );
}

function Pager({ page, pages, params }: { page: number; pages: number; params: URLSearchParams }) {
  return (
    <span className="pager">
      <button type="button" disabled={page <= 1} onClick={() => navigate(params, { page: String(page - 1) })}>
        ‹
      </button>
      <span className="tabular">
        {page} / {pages}
      </span>
      <button type="button" disabled={page >= pages} onClick={() => navigate(params, { page: String(page + 1) })}>
        ›
      </button>
    </span>
  );
}

function Filters({ params, dict, catNames }: { params: URLSearchParams; dict: { categories: Category[]; tags: Tag[] } | null; catNames: Record<string, string> }) {
  const [q, setQ] = useState(params.get("q") ?? "");
  const timer = useRef<number | undefined>(undefined);

  useEffect(() => setQ(params.get("q") ?? ""), [params.get("q")]);

  const push = (patch: Record<string, string | null>) => navigate(params, { ...patch, page: null });

  const onText = (value: string) => {
    setQ(value);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => push({ q: value }), 300);
  };

  const cats = [...(dict?.categories ?? [])].filter((c) => c.games > 0).sort((a, b) => (a.name ?? a.id).localeCompare(b.name ?? b.id, "ru"));
  const tags = [...(dict?.tags ?? [])].sort((a, b) => a.label.localeCompare(b.label, "ru"));

  return (
    <form className="filters" onSubmit={(e) => e.preventDefault()}>
      <input type="search" placeholder="Название, пакет, разработчик" value={q} onChange={(e) => onText(e.target.value)} aria-label="Поиск" />
      <select value={params.get("category") ?? ""} onChange={(e) => push({ category: e.target.value })} aria-label="Жанр">
        <option value="">Все жанры</option>
        {cats.map((c) => (
          <option key={c.id} value={c.id}>
            {c.name ?? c.id} ({num(c.games)})
          </option>
        ))}
      </select>
      <select value={params.get("tag") ?? ""} onChange={(e) => push({ tag: e.target.value })} aria-label="Тематика">
        <option value="">Все тематики</option>
        {tags.map((t) => (
          <option key={t.id} value={t.id}>
            {t.label} ({num(t.games)})
          </option>
        ))}
      </select>
      <label className="mini">
        скачиваний ≥
        <input
          type="number"
          min={0}
          step={10000}
          value={params.get("min_downloads") ?? ""}
          onChange={(e) => push({ min_downloads: e.target.value })}
        />
      </label>
      <label className="mini">
        рейтинг ≥
        <input type="number" min={0} max={5} step={0.1} value={params.get("min_rating") ?? ""} onChange={(e) => push({ min_rating: e.target.value })} />
      </label>
      <label className="mini">
        оценок ≥
        <input type="number" min={0} step={100} value={params.get("min_votes") ?? ""} onChange={(e) => push({ min_votes: e.target.value })} />
      </label>
      <label className="mini">
        цена
        <select value={params.get("free") ?? ""} onChange={(e) => push({ free: e.target.value })}>
          <option value="">любая</option>
          <option value="true">бесплатно</option>
          <option value="false">платно</option>
        </select>
      </label>
      <label className="mini">
        на странице
        <select value={params.get("limit") ?? "50"} onChange={(e) => navigate(params, { limit: e.target.value, page: null })}>
          {PAGE_SIZES.map((n) => (
            <option key={n} value={n}>
              {n}
            </option>
          ))}
        </select>
      </label>
      <button type="button" className="btn" onClick={() => { setQ(""); navigate(params, { q: null, category: null, tag: null, min_downloads: null, min_rating: null, min_votes: null, free: null, page: null }); }}>
        Сбросить
      </button>
      {catNames[params.get("category") ?? ""] && <span className="active-filter">жанр: {catNames[params.get("category") ?? ""]}</span>}
    </form>
  );
}

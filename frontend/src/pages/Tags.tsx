import { useEffect, useState } from "react";
import { api, dictionaries, type Category, type Tag } from "../api";
import { decimal, num } from "../format";

export default function Tags() {
  const [cats, setCats] = useState<Category[]>([]);
  const [cat, setCat] = useState("");
  const [rows, setRows] = useState<Tag[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    dictionaries().then((d) => setCats(d.categories)).catch(() => setCats([]));
  }, []);

  useEffect(() => {
    let alive = true;
    setRows(null);
    api.tags(cat || undefined)
      .then((res) => alive && setRows(res))
      .catch((e) => alive && setError(String(e.message ?? e)));
    return () => {
      alive = false;
    };
  }, [cat]);

  const open = (id: number) => {
    window.location.hash = `#/games?tag=${id}${cat ? `&category=${encodeURIComponent(cat)}` : ""}`;
  };

  const sorted = [...(cats ?? [])].filter((c) => c.games > 0).sort((a, b) => (a.name ?? a.id).localeCompare(b.name ?? b.id, "ru"));

  return (
    <div className="section">
      <div className="list-head">
        <h2 className="section-title">Тематики</h2>
        <select className="pick" value={cat} onChange={(e) => setCat(e.target.value)} aria-label="Фильтр по жанру">
          <option value="">Все жанры</option>
          {sorted.map((c) => (
            <option key={c.id} value={c.id}>
              {c.name ?? c.id} ({num(c.games)})
            </option>
          ))}
        </select>
        <span className="found">{rows ? <><b className="tabular">{num(rows.length)}</b> тематик</> : "…"}</span>
      </div>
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
                  <th>Тематика</th>
                  <th className="num">Игр</th>
                  <th className="num">Средний рейтинг</th>
                  <th className="num">Скачиваний за месяц</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((t) => (
                  <tr key={t.id} className="click" onClick={() => open(t.id)}>
                    <td className="cell-name">{t.label}</td>
                    <td className="num strong">{num(t.games)}</td>
                    <td className="num">{decimal(t.avg_rating)}</td>
                    <td className="num green tabular">{num(t.monthly_downloads)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}

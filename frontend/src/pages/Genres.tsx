import { useEffect, useState } from "react";
import { api, type Category } from "../api";
import { decimal, num } from "../format";

export default function Genres() {
  const [rows, setRows] = useState<Category[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.categories().then(setRows).catch((e) => setError(String(e.message ?? e)));
  }, []);

  const open = (id: string) => {
    window.location.hash = `#/games?category=${encodeURIComponent(id)}`;
  };

  return (
    <div className="section">
      <div className="list-head">
        <h2 className="section-title">Жанры</h2>
        <span className="found">{rows ? <><b className="tabular">{num(rows.length)}</b> жанров</> : "…"}</span>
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
                  <th>Жанр</th>
                  <th>Игр в базе</th>
                  <th className="col-narrow-2">Как основной</th>
                  <th className="col-narrow-2">Обещано на RuStore</th>
                  <th className="num">Средний рейтинг</th>
                  <th className="num">Оценок</th>
                  <th className="num">Скачиваний за месяц</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((c) => (
                  <tr key={c.id} className="click" onClick={() => open(c.id)}>
                    <td>
                      <div className="cell-name">
                        {c.icon_url ? <img loading="lazy" src={c.icon_url} alt="" /> : <span className="noicon sm" />}
                        {c.name ?? c.id}
                      </div>
                      <div className="sub mono">{c.id}</div>
                    </td>
                    <td className="num strong">{num(c.games)}</td>
                    <td className="num col-narrow-2">{num(c.as_main)}</td>
                    <td className="num dim col-narrow-2">{num(c.total_on_rustore)}</td>
                    <td className="num">{decimal(c.avg_rating)}</td>
                    <td className="num">{num(c.votes)}</td>
                    <td className="num green tabular">{num(c.monthly_downloads)}</td>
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

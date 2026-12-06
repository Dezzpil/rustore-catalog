import { useEffect, useMemo, useState } from "react";
import { api, type Category, type Stats as StatsData, type Tag } from "../api";
import { dateTime, num, shortNum } from "../format";
import { BarRows } from "../components/Charts";

export default function Stats() {
  const [data, setData] = useState<StatsData | null>(null);
  const [cats, setCats] = useState<Category[]>([]);
  const [tags, setTags] = useState<Tag[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.stats().then(setData).catch((e) => setError(String(e.message ?? e)));
    api.categories().then(setCats).catch(() => setCats([]));
    api.tags().then(setTags).catch(() => setTags([]));
  }, []);

  const used = useMemo(() => cats.filter((c) => c.games > 0), [cats]);

  const toGames = (patch: Record<string, string>) => {
    window.location.hash = `#/games?${new URLSearchParams(patch)}`;
  };

  if (error) return <p className="empty">{error}</p>;
  if (!data) return <p className="empty">Загрузка…</p>;

  const t = data.totals;

  return (
    <div className="section">
      <div className="kpis">
        <Kpi v={num(t.games)} l="игр в базе" />
        <Kpi v={num(t.categories)} l="жанров с играми" />
        <Kpi v={num(t.tags)} l="тематик" />
        <Kpi v={num(t.companies)} l="разработчиков" />
        <Kpi v={shortNum(t.monthly_downloads)} l="скачиваний за месяц" tone="green" />
        <Kpi v={dateTime(t.last_update)} l="последняя карточка" small />
      </div>
      <div className="grid2">
        <section className="panel">
          <h2 className="panel-title">Игр по жанрам</h2>
          <BarRows
            rows={[...used].sort((a, b) => b.games - a.games).slice(0, 20)}
            label={(r: Category) => r.name ?? r.id}
            value={(r: Category) => r.games}
            onPick={(r: Category) => toGames({ category: r.id })}
          />
        </section>
        <section className="panel">
          <h2 className="panel-title">Скачивания за месяц по жанрам</h2>
          <BarRows
            rows={[...used].sort((a, b) => b.monthly_downloads - a.monthly_downloads).slice(0, 20)}
            label={(r: Category) => r.name ?? r.id}
            value={(r: Category) => r.monthly_downloads}
            display={(v: number | null) => shortNum(v)}
            onPick={(r: Category) => toGames({ category: r.id })}
          />
        </section>
        <section className="panel">
          <h2 className="panel-title">Распределение по объёму скачиваний</h2>
          <BarRows
            rows={data.downloads_buckets}
            label={(r) => r.downloads_text ?? "нет данных"}
            value={(r) => r.games}
          />
        </section>
        <section className="panel">
          <h2 className="panel-title">Оценки игроков</h2>
          <BarRows
            rows={data.rating_bins}
            label={(r) => (Number(r.bin) >= 5 ? "5,0" : `${Number(r.bin).toFixed(1).replace(".", ",")}–${(Number(r.bin) + 0.5).toFixed(1).replace(".", ",")}`)}
            value={(r) => r.games}
          />
        </section>
        <section className="panel">
          <h2 className="panel-title">Тематик на игру</h2>
          <BarRows rows={data.tags_per_game} label={(r) => `${r.tags}`} value={(r) => r.games} />
        </section>
        <section className="panel">
          <h2 className="panel-title">Топ тематик</h2>
          <BarRows
            rows={[...tags].sort((a, b) => b.games - a.games).slice(0, 20)}
            label={(r: Tag) => r.label}
            value={(r: Tag) => r.games}
            onPick={(r: Tag) => toGames({ tag: String(r.id) })}
          />
        </section>
      </div>
    </div>
  );
}

function Kpi({ v, l, tone, small }: { v: string; l: string; tone?: "green"; small?: boolean }) {
  return (
    <div className="kpi">
      <div className={`v ${tone ?? ""} ${small ? "small" : ""}`}>{v}</div>
      <div className="l">{l}</div>
    </div>
  );
}

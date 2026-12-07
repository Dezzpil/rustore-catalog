import { useEffect, useMemo, useState } from "react";
import { api, type Category, type Tag } from "../api";
import { decimal, num, shortNum } from "../format";

/** «Однопользовательская игра» и «Офлайн» есть почти у всех жанров и о самом жанре не говорят. */
const SERVICE_TAG_IDS = new Set([44, 45]);
const TOP_LEGEND = 5;
const TOP_TAGS = 14;

const pct = (value: number) => `${decimal(value * 100, 1)} %`;

type Axis = {
  label: string;
  value: (c: Category) => number;
  max: (rows: Category[]) => number;
  fmt: (value: number) => string;
};

const AXES: Axis[] = [
  { label: "Игры", value: (c) => c.games, max: (rows) => Math.max(...rows.map((c) => c.games), 1), fmt: num },
  { label: "Основной", value: (c) => c.as_main, max: (rows) => Math.max(...rows.map((c) => c.as_main), 1), fmt: num },
  {
    label: "Покрытие",
    value: (c) => (c.total_on_rustore ? c.games / c.total_on_rustore : 0),
    max: () => 1,
    fmt: (v) => pct(v),
  },
  { label: "Рейтинг", value: (c) => c.avg_rating ?? 0, max: () => 5, fmt: (v) => decimal(v, 2) },
  { label: "Оценки", value: (c) => c.votes, max: (rows) => Math.max(...rows.map((c) => c.votes), 1), fmt: num },
  { label: "Скачивания", value: (c) => c.monthly_downloads, max: (rows) => Math.max(...rows.map((c) => c.monthly_downloads), 1), fmt: shortNum },
];

function median(values: number[]): number {
  const sorted = [...values].sort((a, b) => a - b);
  if (!sorted.length) return 0;
  const mid = sorted.length >> 1;
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

function arcPath(cx: number, cy: number, outer: number, inner: number, from: number, to: number): string {
  const large = to - from > Math.PI ? 1 : 0;
  const at = (radius: number, angle: number) => `${(cx + radius * Math.cos(angle)).toFixed(2)} ${(cy + radius * Math.sin(angle)).toFixed(2)}`;
  return `M${at(outer, from)}A${outer} ${outer} 0 ${large} 1 ${at(outer, to)}L${at(inner, to)}A${inner} ${inner} 0 ${large} 0 ${at(inner, from)}Z`;
}

export function GenresDashboard({
  rows,
  selected,
  onSelect,
  showService,
  onToggleService,
}: {
  rows: Category[];
  selected: Category;
  onSelect: (id: string) => void;
  showService: boolean;
  onToggleService: () => void;
}) {
  return (
    <div className="genres-dash">
      <section className="panel">
        <h2 className="panel-title">
          Доля жанров в базе <span className="panel-sub">по основному жанру игры</span>
        </h2>
        <Donut rows={rows} selected={selected} onSelect={onSelect} />
      </section>
      <section className="panel">
        <h2 className="panel-title">
          Профиль жанра <span className="panel-sub">к медиане по {rows.length} жанрам</span>
        </h2>
        <Radar rows={rows} selected={selected} />
      </section>
      <section className="panel">
        <div className="tags-head">
          <h2 className="panel-title">
            Тематики в жанре <span className="panel-sub">доля игр жанра</span>
          </h2>
          <button type="button" className="btn" onClick={onToggleService}>
            {showService ? "Скрыть служебные" : "Показать служебные"}
          </button>
        </div>
        <GenreTags category={selected} showService={showService} />
      </section>
    </div>
  );
}

function Donut({ rows, selected, onSelect }: { rows: Category[]; selected: Category; onSelect: (id: string) => void }) {
  const sorted = useMemo(() => rows.filter((r) => r.as_main > 0).sort((a, b) => b.as_main - a.as_main), [rows]);
  const total = useMemo(() => sorted.reduce((sum, r) => sum + r.as_main, 0), [sorted]);
  const alphaOf = (index: number) => (sorted.length > 1 ? 0.86 - 0.58 * (index / (sorted.length - 1)) : 0.86);

  const segments = useMemo(() => {
    const gap = 0.014;
    let cursor = -Math.PI / 2;
    return sorted.map((row, index) => {
      const sweep = (row.as_main / (total || 1)) * Math.PI * 2;
      const from = cursor + gap / 2;
      const to = Math.max(cursor + sweep - gap / 2, from + 0.006);
      cursor += sweep;
      return { row, alpha: alphaOf(index), d: arcPath(100, 100, 92, 60, from, to) };
    });
  }, [sorted, total]);

  const top = sorted.slice(0, TOP_LEGEND);
  const extra = top.some((r) => r.id === selected.id) ? [] : [selected];
  const rest = sorted.slice(TOP_LEGEND).filter((r) => r.id !== selected.id);
  const restShare = rest.reduce((sum, r) => sum + r.as_main, 0) / (total || 1);

  return (
    <>
      <svg className="donut" viewBox="0 0 200 200" role="img" aria-label={`Доли жанров по основному жанру игры, всего ${num(total)} игр`}>
        {segments.map((s) => (
          <path
            key={s.row.id}
            className={s.row.id === selected.id ? "seg on" : "seg"}
            d={s.d}
            style={{ "--a": s.alpha } as React.CSSProperties}
            onClick={() => onSelect(s.row.id)}
          >
            <title>{`${s.row.name ?? s.row.id}: ${num(s.row.as_main)} игр, ${pct(s.row.as_main / (total || 1))}`}</title>
          </path>
        ))}
        <text className="donut-value" x="100" y="99" textAnchor="middle">
          {pct(selected.as_main / (total || 1))}
        </text>
        <text className="donut-sub" x="100" y="118" textAnchor="middle">
          {`от ${num(total)} игр`}
        </text>
      </svg>
      <ul className="donut-legend">
        {top.map((row) => (
          <li key={row.id}>
            <button type="button" className={row.id === selected.id ? "on" : undefined} onClick={() => onSelect(row.id)}>
              <i className="sw" style={{ "--a": alphaOf(sorted.indexOf(row)) } as React.CSSProperties} />
              <span className="nm">{row.name ?? row.id}</span>
              <span className="vl">{pct(row.as_main / (total || 1))}</span>
            </button>
          </li>
        ))}
        {extra.map((row) => (
          <li key={row.id}>
            <button type="button" className="on" onClick={() => onSelect(row.id)}>
              <i className="sw" />
              <span className="nm">{row.name ?? row.id}</span>
              <span className="vl">{pct(row.as_main / (total || 1))}</span>
            </button>
          </li>
        ))}
        <li className="tail">
          <i className="sw" style={{ "--a": 0.3 } as React.CSSProperties} />
          <span className="nm">{`Остальные ${rest.length} жанров`}</span>
          <span className="vl">{pct(restShare)}</span>
        </li>
      </ul>
    </>
  );
}

function Radar({ rows, selected }: { rows: Category[]; selected: Category }) {
  const axes = useMemo(
    () =>
      AXES.map((axis) => {
        const max = axis.max(rows) || 1;
        const med = median(rows.map(axis.value));
        return { ...axis, max, med, medNorm: Math.min(1, med / max) };
      }),
    [rows],
  );
  const cx = 170;
  const cy = 130;
  const radius = 86;
  const at = (index: number, k: number) => {
    const angle = -Math.PI / 2 + (index * 2 * Math.PI) / axes.length;
    return [cx + radius * k * Math.cos(angle), cy + radius * k * Math.sin(angle)] as const;
  };
  const polygon = (ks: number[]) => ks.map((k, i) => at(i, k).map((n) => n.toFixed(1)).join(",")).join(" ");
  const values = axes.map((axis) => Math.min(1, axis.value(selected) / axis.max));

  return (
    <>
      <svg className="radar" viewBox="0 0 340 260" role="img" aria-label={`Профиль жанра «${selected.name ?? selected.id}» против медианы`}>
        {[1 / 3, 2 / 3, 1].map((k) => (
          <polygon key={k} className="grid" points={polygon(axes.map(() => k))} />
        ))}
        {axes.map((axis, i) => (
          <line key={axis.label} className="axis" x1={cx} y1={cy} x2={at(i, 1)[0]} y2={at(i, 1)[1]} />
        ))}
        <polygon className="median" points={polygon(axes.map((a) => a.medNorm))} />
        <polygon className="value" points={polygon(values)} />
        {values.map((k, i) => (
          <circle key={axes[i].label} className="dot" cx={at(i, k)[0]} cy={at(i, k)[1]} r="2.5" />
        ))}
        {axes.map((axis, i) => {
          const angle = -Math.PI / 2 + (i * 2 * Math.PI) / axes.length;
          const cos = Math.cos(angle);
          const sin = Math.sin(angle);
          return (
            <text
              key={axis.label}
              className="axis-label"
              x={cx + (radius + 12) * cos}
              y={cy + (radius + 12) * sin + (sin > 0.5 ? 16 : sin < -0.5 ? -8 : 4)}
              textAnchor={cos > 0.3 ? "start" : cos < -0.3 ? "end" : "middle"}
            >
              {axis.label}
            </text>
          );
        })}
      </svg>
      <div className="radar-legend">
        <span className="key sel">
          <i />
          {selected.name ?? selected.id}
        </span>
        <span className="key med">
          <i />
          {`Медиана по ${rows.length} жанрам`}
        </span>
      </div>
      <table className="data small radar-table">
        <thead>
          <tr>
            <th>Показатель</th>
            <th className="num" title={selected.name ?? selected.id}>
              {selected.name ?? selected.id}
            </th>
            <th className="num">Медиана</th>
          </tr>
        </thead>
        <tbody>
          {axes.map((axis) => (
            <tr key={axis.label}>
              <td>{axis.label}</td>
              <td className="num strong">{axis.fmt(axis.value(selected))}</td>
              <td className="num dim">{axis.fmt(axis.med)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}

function GenreTags({ category, showService }: { category: Category; showService: boolean }) {
  const [tags, setTags] = useState<Tag[] | null>(null);
  const [untagged, setUntagged] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    setTags(null);
    setUntagged(null);
    setError(null);
    api
      .tags(category.id)
      .then((res) => alive && setTags(res))
      .catch((e) => alive && setError(String(e.message ?? e)));
    api
      .games(new URLSearchParams({ category: category.id, untagged: "true", limit: "1" }))
      .then((res) => alive && setUntagged(res.total))
      .catch(() => alive && setUntagged(null));
    return () => {
      alive = false;
    };
  }, [category.id]);

  const total = category.games || 1;
  const visible = (tags ?? []).filter((t) => t.games > 0 && (showService || !SERVICE_TAG_IDS.has(t.id))).slice(0, TOP_TAGS);
  const open = (tagId: number) => {
    window.location.hash = `#/games?category=${encodeURIComponent(category.id)}&tag=${tagId}`;
  };

  if (error) return <p className="empty inline">{error}</p>;
  if (!tags) return <p className="empty inline">Загрузка…</p>;

  return (
    <>
      <div className="tag-rows">
        {visible.map((tag) => (
          <div
            key={tag.id}
            className="tag-row click"
            onClick={() => open(tag.id)}
            title={`${tag.label}: ${num(tag.games)} из ${num(category.games)} игр жанра, скачиваний за месяц ${num(tag.monthly_downloads)}`}
          >
            <div className="tag-label">{tag.label}</div>
            <div className="bar-track">
              <div className="bar-fill" style={{ width: `${(100 * tag.games) / total}%` }} />
            </div>
            <div className="tag-share">{pct(tag.games / total)}</div>
            <div className="tag-count">{num(tag.games)}</div>
          </div>
        ))}
        {untagged !== null && (
          <div className="tag-row" title={`Игры жанра без единой тематики: ${num(untagged)}`}>
            <div className="tag-label dim">Без тематик</div>
            <div className="bar-track">
              <div className="bar-fill dim" style={{ width: `${(100 * untagged) / total}%` }} />
            </div>
            <div className="tag-share">{pct(untagged / total)}</div>
            <div className="tag-count">{num(untagged)}</div>
          </div>
        )}
      </div>
      <p className="dash-note">
        {showService
          ? "Служебные тематики показаны: «Однопользовательская игра», «Офлайн»."
          : "Служебные тематики скрыты: «Однопользовательская игра», «Офлайн» — они есть почти у всех жанров."}
      </p>
    </>
  );
}

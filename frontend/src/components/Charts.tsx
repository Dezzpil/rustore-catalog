import type { Point } from "../api";
import { num } from "../format";

export function Sparkline({ points, width = 64, height = 22 }: { points: Point[]; width?: number; height?: number }) {
  const values = points.map((p) => p.n);
  if (!values.length) return <svg className="spark" width={width} height={height} aria-hidden="true" />;
  const max = Math.max(...values, 1);
  const step = values.length > 1 ? width / (values.length - 1) : width;
  const d = values
    .map((v, i) => `${i === 0 ? "M" : "L"}${(i * step).toFixed(1)},${(height - (v / max) * (height - 2) - 1).toFixed(1)}`)
    .join(" ");
  return (
    <svg className="spark" width={width} height={height} viewBox={`0 0 ${width} ${height}`} aria-hidden="true">
      <path d={d} fill="none" stroke="var(--blue)" strokeWidth="1.5" />
    </svg>
  );
}

export function StackedBar({ parts, width }: { parts: { value: number; cls: string }[]; width?: number }) {
  const total = parts.reduce((s, p) => s + p.value, 0);
  return (
    <span className="stacked" style={width ? { width } : undefined} aria-label={num(total)}>
      {total === 0 ? <i className="seg empty" /> : parts.map((p) => (p.value > 0 ? <i key={p.cls} className={`seg ${p.cls}`} style={{ flexGrow: p.value }} /> : null))}
    </span>
  );
}

export function StatusPill({ status }: { status: string }) {
  return <span className={`pill s-${status}`}>{status}</span>;
}

export function BarRows({
  rows,
  label,
  value,
  display = num,
  onPick,
}: {
  rows: readonly object[];
  label: (row: any) => string;
  value: (row: any) => number | null;
  display?: (value: number | null) => string;
  onPick?: (row: any) => void;
}) {
  const items = rows as any[];
  if (!items.length) return <p className="empty inline">Нет данных</p>;
  const max = Math.max(...items.map((r) => Number(value(r)) || 0), 1);
  return (
    <div className="bars">
      {items.map((r, i) => (
        <div
          key={i}
          className={`bar-row ${onPick ? "click" : ""}`}
          title={`${label(r)}: ${num(Number(value(r)) || 0)}`}
          onClick={onPick ? () => onPick(r) : undefined}
        >
          <div className="bar-label">{label(r)}</div>
          <div className="bar-track">
            <div className="bar-fill" style={{ width: `${(100 * (Number(value(r)) || 0)) / max}%` }} />
          </div>
          <div className="bar-val tabular">{display(value(r))}</div>
        </div>
      ))}
    </div>
  );
}

export function RateChart({ tasks, cards }: { tasks: Point[]; cards: Point[] }) {
  const width = 900;
  const height = 190;
  const max = Math.max(...tasks.map((t) => t.n), ...cards.map((c) => c.n), 1);
  const toPath = (series: Point[]) => {
    if (series.length < 2) return "";
    const step = width / (series.length - 1);
    return series
      .map((p, i) => `${i === 0 ? "M" : "L"}${(i * step).toFixed(1)},${(height - (p.n / max) * (height - 12) - 6).toFixed(1)}`)
      .join(" ");
  };
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => ({ y: height - f * (height - 12) - 6, v: Math.round(f * max) }));
  return (
    <svg className="chart" viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="none" role="img" aria-label="темпа за минуту">
      {ticks.map((t) => (
        <line key={t.v} x1="0" x2={width} y1={t.y} y2={t.y} stroke="var(--border)" strokeWidth="1" />
      ))}
      <path d={toPath(tasks)} fill="none" stroke="var(--blue)" strokeWidth="2" />
      <path d={toPath(cards)} fill="none" stroke="var(--green)" strokeWidth="1.5" />
    </svg>
  );
}

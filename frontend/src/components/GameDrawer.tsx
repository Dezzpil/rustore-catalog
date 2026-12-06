import { useEffect, useRef, useState } from "react";
import { analysisApi, api, apiErrorText, MP_HARD_TAG_IDS, type AnalysisMode, type GameDetail } from "../api";
import { researchApi } from "../researchApi";
import { dateTime, decimal, num } from "../format";

export default function GameDrawer({ pkg, catNames, onClose }: { pkg: string; catNames: Record<string, string>; onClose: () => void }) {
  const [g, setG] = useState<GameDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [queuedMode, setQueuedMode] = useState<AnalysisMode | null>(null);
  const [queueBusy, setQueueBusy] = useState(false);
  const [queueError, setQueueError] = useState<string | null>(null);
  const [researchBusy, setResearchBusy] = useState(false);

  const startResearch = async () => {
    setResearchBusy(true);
    setQueueError(null);
    try {
      const run = await researchApi.create({package: pkg});
      location.hash = `/researches/${run.id}`;
    } catch (err) {
      setQueueError((err as Error).message);
    } finally { setResearchBusy(false); }
  };

  useEffect(() => {
    let alive = true;
    setG(null);
    setQueuedMode(null);
    setQueueError(null);
    api.game(pkg)
      .then((res) => alive && setG(res))
      .catch((err) => alive && setError(String(err.message ?? err)));
    return () => {
      alive = false;
    };
  }, [pkg]);

  const drawerRef = useRef<HTMLElement>(null);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  useEffect(() => {
    drawerRef.current?.querySelector<HTMLButtonElement>(".drawer-close")?.focus();
  }, [pkg]);

  const best = g?.rankings ? [...g.rankings].sort((a, b) => a.position - b.position)[0] : undefined;

  // Кнопка отключается заранее по МП-тегам; решает всё равно сервер — его 409 показывается ниже.
  const mpTags = (g?.tag_items ?? []).filter((t) => MP_HARD_TAG_IDS.includes(t.id));
  const mpBlocked = mpTags.length > 0;
  const mpHint = `Многопользовательская игра: в разбор не ставится (теги: ${mpTags.map((t) => t.label).join(", ")})`;

  const enqueue = async (mode: AnalysisMode) => {
    setQueueBusy(true);
    setQueueError(null);
    try {
      await analysisApi.enqueue(pkg, mode);
      setQueuedMode(mode);
    } catch (err) {
      setQueueError(apiErrorText(err));
    } finally {
      setQueueBusy(false);
    }
  };

  return (
    <>
      <div className="backdrop" onClick={onClose} />
      <aside className="drawer" ref={drawerRef} role="dialog" aria-modal="true" aria-label="Карточка игры">
        <button type="button" className="drawer-close" onClick={onClose} aria-label="Закрыть">
          ×
        </button>
        {error && <p className="empty">{error}</p>}
        {!g && !error && <p className="empty">Загрузка…</p>}
        {g && (
          <>
            <div className="d-head">
              {g.icon_url ? <img src={g.icon_url} alt="" /> : <span className="noicon big" />}
              <div className="d-title">
                <h1>{g.name ?? g.package_name}</h1>
                <div className="sub">{g.company_name ?? "—"}</div>
                {g.url && (
                  <a className="ext" href={g.url} target="_blank" rel="noopener noreferrer">
                    Открыть в RuStore
                  </a>
                )}
              </div>
            </div>
            <div className="chips chips-line">
              {(g.categories ?? []).map((c) => (
                <span key={c} className="chip cat">
                  {catNames[c] ?? c}
                </span>
              ))}
              {(g.tags ?? []).map((t) => (
                <span key={t} className="chip">
                  {t}
                </span>
              ))}
            </div>
            <div className="d-actions">
              <button type="button" className="btn" disabled={researchBusy} onClick={() => void startResearch()}>
                Начать исследование
              </button>
              <span title={mpBlocked ? mpHint : "Поставить игру в очередь разбора в режиме scan"}>
                <button
                  type="button"
                  className="btn"
                  disabled={mpBlocked || queueBusy || queuedMode !== null}
                  onClick={() => void enqueue("scan")}
                >
                  Поставить в разбор
                </button>
              </span>
              <span
                title={
                  mpBlocked
                    ? mpHint
                    : "Глубокий разбор: если scan этой игры ещё не делался, он встанет в очередь первым"
                }
              >
                <button
                  type="button"
                  className="btn"
                  disabled={mpBlocked || queueBusy || queuedMode !== null}
                  onClick={() => void enqueue("deep_dive")}
                >
                  Глубокий разбор
                </button>
              </span>
              {queuedMode && <span className="note">Игра поставлена в очередь разбора: {queuedMode}.</span>}
              {queueError && <span className="note err">{queueError}</span>}
            </div>
            <div className="d-grid">
              <Kpi v={decimal(g.rating_avg)} l="рейтинг" />
              <Kpi v={num(g.rating_votes)} l="оценок" />
              <Kpi v={g.downloads_text ?? "—"} l="скачиваний" />
              <Kpi v={num(g.monthly_downloads)} l="за месяц" tone="green" />
              <Kpi v={num(g.weekly_downloads)} l="за неделю" tone="green" />
              <Kpi v={best ? `№ ${best.position}` : "—"} l={best ? `в «${best.category_name ?? best.category_id}»` : "место в жанрах"} />
            </div>
            {g.screenshots?.length ? (
              <div className="shots">
                {g.screenshots.map((s, i) => (
                  <img key={i} loading="lazy" src={s.url} alt="" />
                ))}
              </div>
            ) : null}
            <h3>Кратко</h3>
            <p className="brief">{g.short_description ?? "—"}</p>
            <h3>Описание</h3>
            <p className="desc">{g.full_description ?? "—"}</p>
            {g.whats_new && (
              <>
                <h3>Что нового</h3>
                <p className="desc">{g.whats_new}</p>
              </>
            )}
            <h3>Параметры</h3>
            <dl className="props">
              <dt>Пакет</dt>
              <dd className="mono">{g.package_name}</dd>
              <dt>Версия</dt>
              <dd>{g.version_name ?? "—"}</dd>
              <dt>Обновлено</dt>
              <dd>{dateTime(g.app_updated_at)}</dd>
              <dt>Цена</dt>
              <dd>{Number(g.price) ? `${num(g.price)} ₽` : "Бесплатно"}</dd>
              <dt>Возраст</dt>
              <dd>{g.age_rating ?? "—"}</dd>
              <dt>Размер</dt>
              <dd>{g.file_size ? `${Math.round(g.file_size / 1048576)} МБ` : "—"}</dd>
              <dt>Android от</dt>
              <dd>{g.min_android ?? "—"}</dd>
              <dt>Устройства</dt>
              <dd>{(g.device_types ?? []).join(", ") || "—"}</dd>
              <dt>Видео</dt>
              <dd>
                {g.video_url ? (
                  <a className="ext" href={g.video_url} target="_blank" rel="noopener noreferrer">
                    ролик
                  </a>
                ) : (
                  "—"
                )}
              </dd>
              <dt>Метки RuStore</dt>
              <dd>{(g.labels ?? []).map((l) => l.name).join(", ") || "—"}</dd>
              <dt>Места в жанрах</dt>
              <dd>{g.rankings.map((r) => `${r.category_name ?? r.category_id}: ${r.position}`).join("; ") || "—"}</dd>
              <dt>Впервые в базе</dt>
              <dd>{dateTime(g.first_seen_at)}</dd>
              <dt>Карточка собрана</dt>
              <dd>{dateTime(g.detail_fetched_at)}</dd>
            </dl>
            <h3>История метрик</h3>
            {g.history.length ? (
              <div className="table-wrap">
                <table className="data small">
                  <thead>
                    <tr>
                      <th>Дата</th>
                      <th className="num">Рейтинг</th>
                      <th className="num">Оценок</th>
                      <th className="num">Скачиваний</th>
                      <th className="num">За месяц</th>
                      <th className="num">За неделю</th>
                    </tr>
                  </thead>
                  <tbody>
                    {g.history.map((h) => (
                      <tr key={h.captured_at}>
                        <td>{dateTime(h.captured_at)}</td>
                        <td className="num">{decimal(h.rating_avg)}</td>
                        <td className="num">{num(h.rating_votes)}</td>
                        <td className="num">{h.downloads_text ?? "—"}</td>
                        <td className="num">{num(h.monthly_downloads)}</td>
                        <td className="num">{num(h.weekly_downloads)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="empty inline">Снимков ещё нет — метрики пишутся при каждом обходе карточки.</p>
            )}
          </>
        )}
      </aside>
    </>
  );
}

function Kpi({ v, l, tone }: { v: string | number; l: string; tone?: "green" }) {
  return (
    <div className="kpi">
      <div className={`v ${tone ?? ""}`}>{v}</div>
      <div className="l">{l}</div>
    </div>
  );
}

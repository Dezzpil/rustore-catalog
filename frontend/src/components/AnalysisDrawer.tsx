import { Fragment, useEffect, useRef, useState } from "react";
import { analysisApi, apiErrorText, type AnalysisEvidence, type AnalysisRaw, type AnalysisResultDetail } from "../api";
import { dateTime, duration, num } from "../format";

/** Кадр — чужая картинка: радиус 10 px, подпись = mono evidence_id + Inter caption.
 *  Подавленный кадр не запрашивается вовсе: сервер ответил бы 410, а причина — в title. */
function Shot({ resultId, ev, onOpen }: { resultId: number; ev: AnalysisEvidence; onOpen: () => void }) {
  if (ev.suppressed) {
    return (
      <figure className="shot">
        <span className="noicon frame" title={ev.suppress_reason ?? "кадр скрыт: причина не записана"}>
          кадр скрыт
        </span>
        <figcaption className="shot-cap">
          <span className="mono">{ev.evidence_id}</span>
          <span>{ev.suppress_reason ?? "причина не записана"}</span>
        </figcaption>
      </figure>
    );
  }
  return (
    <figure className="shot">
      <button type="button" className="shot-open" onClick={onOpen} aria-label={`Открыть кадр ${ev.evidence_id}`}>
        <img loading="lazy" src={analysisApi.evidenceUrl(resultId, ev.evidence_id)} alt={ev.caption ?? ""} />
      </button>
      <figcaption className="shot-cap">
        <span className="mono">{ev.evidence_id}</span>
        {ev.caption && <span>{ev.caption}</span>}
      </figcaption>
    </figure>
  );
}

/** Частичный разбор: агент обязан назвать причину, иначе непонятно, что именно не проверено. */
function PartialWhy({ raw }: { raw?: AnalysisRaw | null }) {
  // Модель пишет причину то в `blocked_reason`, то блоком `blocker` — читаем обе формы.
  const blocker = raw?.run?.blocker;
  const reason = raw?.run?.blocked_reason ?? blocker?.type ?? null;
  const detail = blocker?.detail ?? null;
  const notChecked = raw?.coverage?.not_checked ?? [];
  const why = raw?.coverage?.reasons ?? [];
  if (!reason && !notChecked.length && !why.length) {
    return <p className="note">Причина частичного результата не записана.</p>;
  }
  return (
    <div className="note">
      {reason && <p>{reason}</p>}
      {detail && <p>{detail}</p>}
      {notChecked.length > 0 && <p>Не проверено: {notChecked.join(" · ")}</p>}
      {why.length > 0 && <p>Почему: {why.join(" · ")}</p>}
    </div>
  );
}

export default function AnalysisDrawer({
  id,
  onClose,
  onOpenGame,
  suspended = false,
}: {
  id: number;
  onClose: () => void;
  onOpenGame?: (pkg: string) => void;
  suspended?: boolean;
}) {
  const [r, setR] = useState<AnalysisResultDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [shot, setShot] = useState<number | null>(null);
  const drawerRef = useRef<HTMLElement>(null);

  useEffect(() => {
    let alive = true;
    setR(null);
    setError(null);
    setShot(null);
    analysisApi
      .result(id)
      .then((res) => alive && setR(res))
      .catch((err) => alive && setError(apiErrorText(err)));
    return () => {
      alive = false;
    };
  }, [id]);

  const evidence = r?.evidence ?? [];
  const frames = evidence.filter((e) => e.kind === "frame");
  const others = evidence.filter((e) => e.kind !== "frame");
  // Скрытый кадр файла не имеет: в просмотре ему не место, а в полосе он остаётся заглушкой.
  const viewable = frames.filter((e) => !e.suppressed);
  // Основная механика писателем попадает и в `mechanic_tags`: второй чип с тем же slug'ом — шум.
  const primary = r?.primary_mechanic ?? null;
  const tags = (r?.mechanic_tags ?? []).filter((t) => t !== primary);
  const unmapped = (r?.unmapped_tags ?? []).filter((t) => t !== primary);

  const step = (delta: number) =>
    setShot((i) => (i === null ? null : (i + delta + viewable.length) % viewable.length));

  // Escape сначала закрывает просмотр кадра и только потом шторку; при открытой карточке игры
  // шторка разбора клавишу не трогает — её закрывает сама карточка.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (shot !== null) {
        if (e.key === "Escape") setShot(null);
        else if (e.key === "ArrowRight") step(1);
        else if (e.key === "ArrowLeft") step(-1);
        return;
      }
      if (e.key === "Escape" && !suspended) onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
    // eslint-disable-next-line react-hooks/exhaustive-deps — step зависит только от числа кадров
  }, [onClose, shot, suspended, viewable.length]);

  useEffect(() => {
    if (!suspended) drawerRef.current?.querySelector<HTMLButtonElement>(".drawer-close")?.focus();
  }, [id, suspended]);

  return (
    <>
      <div className="backdrop" onClick={onClose} />
      <aside className="drawer" ref={drawerRef} role="dialog" aria-modal="true" aria-label="Разбор игры">
        <button type="button" className="drawer-close" onClick={onClose} aria-label="Закрыть">
          ×
        </button>
        {error && <p className="empty">{error}</p>}
        {!r && !error && <p className="empty">Загрузка…</p>}
        {r && (
          <>
            <div className="d-head">
              {r.icon_url ? <img src={r.icon_url} alt="" /> : <span className="noicon big" />}
              <div className="d-title">
                <h1>{r.name ?? r.package_name}</h1>
                <div className="sub">
                  {r.company_name ?? "—"} · <span className="mono">{r.package_name}</span>
                </div>
                <div className="sub">
                  <span className="mono">{r.mode}</span> · <span className={`pill s-${r.status}`}>{r.status}</span>
                </div>
              </div>
            </div>
            {onOpenGame && (
              <div className="d-actions">
                <button type="button" className="btn" onClick={() => onOpenGame(r.package_name)}>
                  Карточка игры
                </button>
              </div>
            )}
            {r.status === "partial" && <PartialWhy raw={r.raw} />}
            <div className="d-grid">
              <Kpi
                v={r.mvp_person_days === null || !r.evidence_count ? "—" : num(r.mvp_person_days)}
                l="MVP, дней"
                hint={
                  !r.evidence_count
                    ? "оценка агента без подтверждения наблюдением: кадров нет"
                    : `оценка агента${r.mvp_confidence ? ` · уверенность: ${r.mvp_confidence}` : ""}`
                }
              />
              <Kpi v={r.coverage_percent === null ? "—" : `${num(r.coverage_percent)} %`} l="покрытие" />
              <Kpi v={duration(r.duration_sec)} l="длительность" />
              <Kpi v={num(r.actions_used)} l="действий" />
              <Kpi v={num(r.evidence_count)} l="кадров" />
              <Kpi v={r.mvp_size_class ?? "—"} l="размер MVP" mono />
            </div>

            <h3>Схема игры</h3>
            <p className="brief">{r.core_loop ?? "—"}</p>

            <h3>Механики</h3>
            <div className="chips chips-line">
              {primary && <span className="chip cat">{primary}</span>}
              {tags.map((t) => (
                <span key={t} className="chip">
                  {t}
                </span>
              ))}
              {unmapped.map((t) => (
                <span key={t} className="chip" title="предложено агентом, в релиз таксономии не попало">
                  {t}
                </span>
              ))}
              {!primary && !tags.length && !unmapped.length && <span className="dim">—</span>}
            </div>

            <h3>Монетизация</h3>
            <p className="brief">{r.monetization ?? "—"}</p>
            <div className="chips chips-line">
              {(r.ad_formats ?? []).map((f) => (
                <span key={f} className="chip">
                  {f}
                </span>
              ))}
              {!(r.ad_formats ?? []).length && <span className="dim">—</span>}
            </div>
            <dl className="props">
              <dt>Офлайн</dt>
              <dd>{r.offline_playable === null ? "—" : r.offline_playable ? "играется без сети" : "нужна сеть"}</dd>
              <dt>Мультиплеер</dt>
              <dd>{r.is_multiplayer_observed === null ? "—" : r.is_multiplayer_observed ? "наблюдался: игра выпадает из черновика" : "не наблюдался"}</dd>
            </dl>

            <h3>Кадры</h3>
            {frames.length ? (
              <div className="shots">
                {frames.map((ev) => (
                  <Shot
                    key={ev.id}
                    resultId={r.id}
                    ev={ev}
                    onOpen={() => setShot(viewable.findIndex((v) => v.id === ev.id))}
                  />
                ))}
              </div>
            ) : (
              <p className="empty inline">Кадров нет: доказательная база пуста.</p>
            )}
            {others.length > 0 && (
              <dl className="props">
                {others.map((ev) => (
                  <Fragment key={ev.id}>
                    <dt className="mono">{ev.evidence_id}</dt>
                    <dd>
                      {ev.kind} · {ev.caption ?? "—"}
                      {ev.claim_count ? ` · утверждений: ${num(ev.claim_count)}` : ""}
                    </dd>
                  </Fragment>
                ))}
              </dl>
            )}

            <h3>Предупреждения</h3>
            {(r.warnings ?? []).length ? (
              <ul className="warnings">
                {(r.warnings ?? []).map((w) => (
                  <li key={w}>{w}</li>
                ))}
              </ul>
            ) : (
              <p className="empty inline">Предупреждений нет.</p>
            )}

            <h3>Параметры</h3>
            <dl className="props">
              <dt>Пакет</dt>
              <dd className="mono">{r.package_name}</dd>
              <dt>Режим</dt>
              <dd className="mono">{r.mode}</dd>
              <dt>Попытка</dt>
              <dd className="tabular">{r.attempt === null ? "—" : num(r.attempt)}</dd>
              <dt>Версия игры</dt>
              <dd>
                {r.app_version_name ?? "—"}
                {r.app_ver_code === null ? "" : ` · ${num(r.app_ver_code)}`}
              </dd>
              <dt>Устройство</dt>
              <dd className="mono">{r.device_serial ?? "—"}</dd>
              <dt>Таксономия</dt>
              <dd className="mono">{r.taxonomy_version ?? "—"}</dd>
              <dt>Сессия агента</dt>
              <dd className="mono">{r.session_id ?? "—"}</dd>
              <dt>Транскрипт</dt>
              <dd className="mono">{r.transcript_path ?? "—"}</dd>
              <dt>Записано</dt>
              <dd>{dateTime(r.created_at)}</dd>
            </dl>
          </>
        )}
      </aside>
      {r && shot !== null && viewable[shot] && (
        <div
          className="shot-viewer"
          role="dialog"
          aria-modal="true"
          aria-label="Просмотр кадра"
          onClick={() => setShot(null)}
        >
          <img
            src={analysisApi.evidenceUrl(r.id, viewable[shot].evidence_id)}
            alt={viewable[shot].caption ?? ""}
            onClick={(e) => e.stopPropagation()}
          />
          <div className="shot-viewer-bar" onClick={(e) => e.stopPropagation()}>
            <button type="button" className="btn" onClick={() => step(-1)} aria-label="Предыдущий кадр">
              ‹
            </button>
            <span className="mono">{viewable[shot].evidence_id}</span>
            <span className="dim">
              {shot + 1} / {viewable.length}
            </span>
            {viewable[shot].caption && <span className="shot-viewer-cap">{viewable[shot].caption}</span>}
            <button type="button" className="btn" onClick={() => step(1)} aria-label="Следующий кадр">
              ›
            </button>
          </div>
        </div>
      )}
    </>
  );
}

function Kpi({ v, l, hint, mono }: { v: string; l: string; hint?: string; mono?: boolean }) {
  return (
    <div className="kpi" title={hint}>
      <div className={`v ${mono ? "mono" : ""}`}>{v}</div>
      <div className="l">{l}</div>
    </div>
  );
}

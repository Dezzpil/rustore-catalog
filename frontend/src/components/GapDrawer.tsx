import { useCallback, useEffect, useRef, useState } from "react";
import { analysisApi, apiErrorText } from "../api";
import { gapApi, type GapDossier, type GapLink, type GapObservation } from "../gapApi";
import { dateTime, decimal, num } from "../format";
import { EXACT, FLAGS, PICKS, Profile, ProfileValue, RecordFields, RELATIONS, GapTasks, QueueNotice, StoreLink, Value, fieldName, stateName } from "./GapUI";

type Verdict = "confirmed" | "rejected" | "unsure";
const VERDICTS: Record<Verdict, string> = { confirmed: "Подтвердить", rejected: "Отклонить", unsure: "Не уверен" };
const HASH = /^[a-f0-9]{64}$/;
const MANUAL_RELATIONS = ["direct_analog", "related", "possible_match"] as const;
const EXACT_RELATIONS = ["same_package", "other_build", "possible_match"];

export default function GapDrawer({ id, runId, preset, onClose, onChanged }: { id: number; runId: number; preset: string | null; onClose: () => void; onChanged: () => void }) {
  const [data, setData] = useState<GapDossier | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const closeRef = useRef<HTMLButtonElement>(null);
  const basisRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  useEffect(() => closeRef.current?.focus(), []);

  useEffect(() => {
    let alive = true;
    setError(null);
    gapApi
      .dossier(id)
      .then((res) => alive && setData(res))
      .catch((err) => alive && setError(apiErrorText(err)));
    return () => {
      alive = false;
    };
  }, [id, reload]);

  useEffect(() => {
    if (preset && data) basisRef.current?.focus();
  }, [preset, data]);

  const refresh = useCallback(() => {
    setReload((n) => n + 1);
    onChanged();
  }, [onChanged]);

  const candidate = data?.candidate;
  const gpObs = data?.observations.find((o) => o.id === candidate?.observation_id);
  const exactLinks = (data?.links ?? []).filter((l) => EXACT_RELATIONS.includes(l.relation));
  const analogLinks = (data?.links ?? []).filter((l) => !EXACT_RELATIONS.includes(l.relation));
  const report = data?.report ?? null;
  const gpUrl = typeof gpObs?.normalized?.url === "string" ? gpObs.normalized.url : "";

  return (
    <>
      <div className="backdrop" onClick={onClose} />
      <aside className="drawer gap-drawer" role="dialog" aria-modal="true" aria-label="Досье кандидата">
        <button type="button" className="drawer-close" ref={closeRef} onClick={onClose} aria-label="Закрыть">
          ×
        </button>
        {error && <p className="empty">{error}</p>}
        {!data && !error && <p className="empty">Загрузка…</p>}
        {data && candidate && (
          <>
            <div className="d-head">
              <div className="d-title">
                <h1>{candidate.title ?? candidate.gp_app_id}</h1>
                <div className="sub">
                  {candidate.developer ?? "—"} · <span className="mono">{candidate.gp_app_id}</span>
                </div>
                {gpUrl && <StoreLink url={gpUrl} store="gp">Открыть в Google Play</StoreLink>}
              </div>
            </div>
            <div className="chips chips-line">
              <span className={`gap-state ${candidate.exact_state}`}>{EXACT[candidate.exact_state]}</span>
              <span className={`gap-state pick-${candidate.pick_verdict ?? "unreviewed"}`}>{PICKS[candidate.pick_verdict ?? "unreviewed"]}</span>
              {candidate.stale && <span className="gap-flag">Снимок устарел</span>}
              {candidate.gap_flags.map((flag) => (
                <span key={flag} className="gap-flag">
                  {FLAGS[flag] ?? flag}
                </span>
              ))}
            </div>
            <div className="d-grid">
              <Kpi v={num(candidate.ratings)} l="оценок GP" />
              <Kpi v={decimal(candidate.score)} l="рейтинг GP, из 5" />
              <Kpi v={candidate.installs_text ?? "—"} l="установки GP, накопительные" />
              <Kpi v={num(candidate.confirmed_analogs)} l="подтверждённых аналогов" />
              <Kpi v={num(candidate.possible_analogs)} l="возможных аналогов" />
              <Kpi v={candidate.confirmed_products === null ? "—" : num(candidate.confirmed_products)} l="подтверждённых продуктов" />
            </div>

            <section className="gap-drawer-section">
              <h2>1. Игра Google Play</h2>
              <dl className="props">
                <dt>Состояние проверки</dt>
                <dd>
                  {candidate.research_complete ? "исследование завершено" : "исследование не завершено"} · отчёт: {stateName(candidate.report_status ?? "нет")}
                </dd>
                <dt>Получено</dt>
                <dd>{dateTime(candidate.fetched_at)}</dd>
                <dt>Страна / язык</dt>
                <dd className="mono">
                  {candidate.country} / {candidate.lang}
                </dd>
                <dt>Карточки RuStore получены</dt>
                <dd>{dateTime(candidate.rs_fetched_at)}</dd>
                <dt>Выводы рассчитаны</dt>
                <dd>{dateTime(candidate.checked_at)}</dd>
              </dl>
              {gpObs ? (
                <>
                  <h3>Контекст наблюдения</h3>
                  <RecordFields value={gpObs.context} />
                  <h3>Нормализованные поля</h3>
                  <RecordFields value={gpObs.normalized ?? {}} />
                </>
              ) : (
                <p className="dim">Наблюдение Google Play не записано.</p>
              )}
              <h3>Профиль механики и основания</h3>
              <Profile profile={candidate.profile} />
              {candidate.reasons.length > 0 && (
                <>
                  <h3>Причины</h3>
                  <ul>
                    {candidate.reasons.map((reason) => (
                      <li key={reason}>{reason}</li>
                    ))}
                  </ul>
                </>
              )}
              {candidate.unknowns.length > 0 && (
                <>
                  <h3>Неизвестно (не значит «нет»)</h3>
                  <ul>
                    {candidate.unknowns.map((item) => (
                      <li key={item}>{item}</li>
                    ))}
                  </ul>
                </>
              )}
            </section>

            <section className="gap-drawer-section">
              <h2>2. Та же игра в RuStore</h2>
              {!exactLinks.length && <p className="dim">Карточки RuStore для этой игры не найдены или проверка не завершена. Отсутствие записи не означает отсутствие игры.</p>}
              {exactLinks.map((link) => (
                <ExactLink key={link.id} link={link} candidateId={candidate.id} revision={candidate.revision} onDone={refresh} />
              ))}
            </section>

            <section className="gap-drawer-section">
              <h2>3. Ближайшие альтернативы</h2>
              {!analogLinks.length ? (
                <p className="dim">Аналоги не записаны. Число подтверждённых аналогов — 0 только если поиск был выполнен полностью.</p>
              ) : (
                <div className="table-wrap">
                  <table className="data small gap-compare">
                    <caption className="dim">Сравнение с найденными играми RuStore; неизвестное показано явно</caption>
                    <thead>
                      <tr>
                        <th scope="col">Игра RuStore</th>
                        <th scope="col">Игровой цикл</th>
                        <th scope="col">Языки</th>
                        <th scope="col">Офлайн</th>
                        <th scope="col">Ограничения доступности</th>
                        <th scope="col">Подтверждение</th>
                      </tr>
                    </thead>
                    <tbody>
                      {analogLinks.map((link) => (
                        <tr key={link.id}>
                          <th scope="row">
                            {link.title ?? link.rustore_package}
                            <div className="sub mono">{link.rustore_package}</div>
                            <div className="sub">{RELATIONS[link.relation] ?? link.relation}</div>
                          </th>
                          <td>
                            <ProfileValue claim={link.profile.core_loop} />
                          </td>
                          <td>
                            <ProfileValue claim={link.profile.languages} />
                          </td>
                          <td>
                            <ProfileValue claim={link.profile.offline} />
                          </td>
                          <td>
                            <ProfileValue claim={link.profile.availability_issue} />
                          </td>
                          <td>
                            {stateName(link.effective_state)}
                            <div className="dim">{link.card_verified ? "карточка подтверждена" : "карточка не подтверждена"}</div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              {analogLinks.map((link) => (
                <details key={`ev-${link.id}`}>
                  <summary>
                    Основания связи «{link.title ?? link.rustore_package}»
                  </summary>
                  <RecordFields value={link.evidence} />
                  <Profile profile={link.profile} />
                  <p className="dim">
                    Получено: {dateTime(link.fetched_at)} · хеш оснований <span className="mono">{link.evidence_hash}</span>
                  </p>
                  <LinkDecision link={link} candidateId={candidate.id} revision={candidate.revision} onDone={refresh} />
                </details>
              ))}
            </section>

            <section className="gap-drawer-section">
              <h2>4. Почему это кандидат</h2>
              {candidate.report_status !== "done" && (
                <p className="gap-notice">Выводы неактуальны или не рассчитаны: требуется пересчёт. Признаки гэпа и число продуктов не показаны.</p>
              )}
              <dl className="props">
                <dt>Подтверждённые продукты</dt>
                <dd>{candidate.confirmed_products === null ? "не рассчитано" : num(candidate.confirmed_products)}</dd>
                <dt>Завершённость поиска</dt>
                <dd>{report?.search?.complete === true ? "поиск выполнен полностью" : "поиск не завершён или отчёт отсутствует"}</dd>
                <dt>Ожидающие кандидаты</dt>
                <dd>{report?.supply?.pending_candidates === undefined ? "неизвестно" : num(report.supply.pending_candidates)}</dd>
                <dt>Почему игрок выбирает</dt>
                <dd>{report?.why_player_chooses ?? "не заполнено: требует отдельного исследования"}</dd>
                <dt>Гипотеза привлечения</dt>
                <dd>{report?.acquisition_hypothesis ?? "не заполнено: требует отдельного исследования"}</dd>
              </dl>
              {!!report?.findings?.length && (
                <>
                  <h3>Находки</h3>
                  <ul>
                    {report.findings.map((finding, index) => (
                      <li key={index}>
                        <b>{finding.observation}</b>
                        <div>Основание: <Value value={finding.basis} /></div>
                        <div>Возможное отличие: {finding.possible_difference}</div>
                        <div>Риск: {finding.risk}</div>
                        <div>Следующая проверка: {finding.next_experiment}</div>
                      </li>
                    ))}
                  </ul>
                </>
              )}
              {report?.search && (
                <>
                  <h3>Границы поиска</h3>
                  <RecordFields value={report.search} />
                </>
              )}
            </section>

            <section className="gap-drawer-section">
              <h2>5. Доказательства и история</h2>
              <h3>Наблюдения</h3>
              <div className="table-wrap">
                <table className="data small gap-table">
                  <caption className="dim">Записанные наблюдения источников</caption>
                  <thead>
                    <tr>
                      <th scope="col">Магазин</th>
                      <th scope="col">Идентификатор / запрос</th>
                      <th scope="col">Получено</th>
                      <th scope="col">Событие источника</th>
                      <th scope="col">Хеш содержимого</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.observations.map((obs) => (
                      <ObservationRow key={obs.id} obs={obs} />
                    ))}
                  </tbody>
                </table>
              </div>
              <h3>Решения</h3>
              {!data.history.length && <p className="dim">Ручных решений пока нет.</p>}
              {!!data.history.length && (
                <ul>
                  {data.history.map((item) => (
                    <li key={item.id}>
                      {stateName(item.verdict)} · {fieldName(item.kind)} · {dateTime(item.decided_at)}
                      <div className="sub">
                        {item.author ?? "без автора"}: {item.basis ?? "без основания"}
                      </div>
                    </li>
                  ))}
                </ul>
              )}
              <h3>Задачи</h3>
              <GapTasks tasks={data.tasks} />
              <QueueNotice />
            </section>

            <section className="gap-drawer-section">
              <h2>6. Решение</h2>
              <PickForm candidateId={candidate.id} revision={candidate.revision} preset={preset} basisRef={basisRef} current={candidate.pick_verdict} onDone={refresh} />
              <h3>Перепроверка</h3>
              <p className="dim">Перепроверка RuStore ставит задачу в очередь; выполняет её отдельный worker.</p>
              <Recheck runId={runId} appId={candidate.gp_app_id} />
              <h3>Добавить пропущенный аналог</h3>
              <ManualLink runId={runId} appId={candidate.gp_app_id} onDone={refresh} />
            </section>
          </>
        )}
      </aside>
    </>
  );
}

function Kpi({ v, l }: { v: string; l: string }) {
  return (
    <div className="kpi">
      <div className="v">{v}</div>
      <div className="l">{l}</div>
    </div>
  );
}

function ObservationRow({ obs }: { obs: GapObservation }) {
  return (
    <tr>
      <td>{obs.store}</td>
      <td>
        <span className="mono">{obs.external_id ?? "—"}</span>
        {obs.query && <div className="sub">запрос: {obs.query}</div>}
      </td>
      <td>{dateTime(obs.fetched_at)}</td>
      <td>{dateTime(obs.source_event_at)}</td>
      <td className="mono">{obs.content_hash ?? "—"}</td>
    </tr>
  );
}

function ExactLink({ link, candidateId, revision, onDone }: { link: GapLink; candidateId: number; revision: string; onDone: () => void }) {
  const [queued, setQueued] = useState(false);
  const [busy, setBusy] = useState(false);
  const [queueError, setQueueError] = useState<string | null>(null);
  const canAnalyze = link.in_catalog && link.effective_state === "confirmed" && (link.relation === "same_package" || link.relation === "other_build");

  async function enqueue() {
    setBusy(true);
    setQueueError(null);
    try {
      await analysisApi.enqueue(link.rustore_package, "scan");
      setQueued(true);
    } catch (err) {
      setQueueError(apiErrorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <article className="gap-link-card">
      <h3>
        {link.title ?? link.rustore_package} <span className="dim">· {RELATIONS[link.relation] ?? link.relation}</span>
      </h3>
      <dl className="props">
        <dt>Пакет</dt>
        <dd className="mono">{link.rustore_package}</dd>
        <dt>Состояние связи</dt>
        <dd>{stateName(link.effective_state)}</dd>
        <dt>Карточка подтверждена</dt>
        <dd>{link.card_verified ? "да" : "нет"}</dd>
        <dt>Источник карточки</dt>
        <dd>{link.aggregator_source ? `агрегатор: ${link.aggregator_source}` : "карточка RuStore"}</dd>
        <dt>В основном каталоге</dt>
        <dd>{link.in_catalog ? "да" : "нет — только наблюдение модуля"}</dd>
        <dt>Получено</dt>
        <dd>{dateTime(link.fetched_at)}</dd>
        <dt>Ссылка</dt>
        <dd>
          <StoreLink url={link.url} store="rs">Открыть в RuStore</StoreLink>
        </dd>
      </dl>
      <details>
        <summary>Основания связи</summary>
        <RecordFields value={link.evidence} />
        <Profile profile={link.profile} />
      </details>
      <LinkDecision link={link} candidateId={candidateId} revision={revision} onDone={onDone} />
      <div className="d-actions">
        <button type="button" className="btn" disabled={!canAnalyze || busy || queued} onClick={() => void enqueue()} title={canAnalyze ? "Поставить игру в очередь разбора" : "Доступно только для подтверждённой карточки, уже представленной в основном каталоге"}>
          В разбор
        </button>
        {!canAnalyze && (
          <span className="note">
            {link.in_catalog
              ? "В разбор доступно после подтверждения связи."
              : "Карточка найдена вне локального среза: сначала отдельный явный импорт в каталог. Автоматического импорта нет."}
          </span>
        )}
        {queued && <span className="note">Игра поставлена в очередь разбора.</span>}
        {queueError && <span className="note err">{queueError}</span>}
      </div>
    </article>
  );
}

function LinkDecision({ link, candidateId, revision, onDone }: { link: GapLink; candidateId: number; revision: string; onDone: () => void }) {
  const [verdict, setVerdict] = useState<Verdict>("confirmed");
  const [author, setAuthor] = useState("Владелец");
  const [basis, setBasis] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const hashOk = HASH.test(link.evidence_hash ?? "");

  async function submit() {
    setBusy(true);
    setError(null);
    try {
      await gapApi.decision({ candidate_id: candidateId, revision, kind: "link", verdict, author, basis, rustore_package: link.rustore_package, evidence_hash: link.evidence_hash });
      setBasis("");
      onDone();
    } catch (err) {
      setError(apiErrorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="gap-form" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
      <fieldset className="gap-fields" disabled={busy}>
        <legend>Решение по связи</legend>
        <label>
          Вердикт
          <select value={verdict} onChange={(e) => setVerdict(e.target.value as Verdict)}>
            {(Object.keys(VERDICTS) as Verdict[]).map((key) => (
              <option key={key} value={key}>
                {VERDICTS[key]}
              </option>
            ))}
          </select>
        </label>
        <label>
          Автор
          <input required maxLength={200} value={author} onChange={(e) => setAuthor(e.target.value)} />
        </label>
        <label className="gap-wide">
          Основание (обязательно)
          <textarea required maxLength={4000} rows={2} value={basis} onChange={(e) => setBasis(e.target.value)} />
        </label>
        <button type="submit" className="btn" disabled={!basis.trim() || !author.trim() || !hashOk}>
          Сохранить решение по связи
        </button>
        {!hashOk && <span className="note err">Хеш прочитанных оснований не записан: решение по связи недоступно.</span>}
      </fieldset>
      {error && <p className="gap-error" role="alert">{error}</p>}
    </form>
  );
}

function PickForm({ candidateId, revision, preset, basisRef, current, onDone }: { candidateId: number; revision: string; preset: string | null; basisRef: React.RefObject<HTMLTextAreaElement>; current: string | null; onDone: () => void }) {
  const initial: Verdict = preset === "confirmed" || preset === "rejected" || preset === "unsure" ? preset : "confirmed";
  const [verdict, setVerdict] = useState<Verdict>(initial);
  const [author, setAuthor] = useState("Владелец");
  const [basis, setBasis] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);

  useEffect(() => {
    if (preset === "confirmed" || preset === "rejected" || preset === "unsure") setVerdict(preset);
  }, [preset]);

  async function submit() {
    setBusy(true);
    setError(null);
    setDone(false);
    try {
      await gapApi.decision({ candidate_id: candidateId, revision, kind: "candidate", verdict, author, basis });
      setBasis("");
      setDone(true);
      onDone();
    } catch (err) {
      setError(apiErrorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="gap-form" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
      <fieldset className="gap-fields" disabled={busy}>
        <legend>Отбор кандидата · сейчас: {PICKS[current ?? "unreviewed"]}</legend>
        <div className="gap-verdicts" role="group" aria-label="Вердикт отбора">
          {(Object.keys(VERDICTS) as Verdict[]).map((key) => (
            <button key={key} type="button" className="btn" aria-pressed={verdict === key} onClick={() => setVerdict(key)}>
              {VERDICTS[key]}
            </button>
          ))}
        </div>
        <label>
          Автор
          <input required maxLength={200} value={author} onChange={(e) => setAuthor(e.target.value)} />
        </label>
        <label className="gap-wide">
          Основание (обязательно)
          <textarea ref={basisRef} required maxLength={4000} rows={2} value={basis} onChange={(e) => setBasis(e.target.value)} />
        </label>
        <button type="submit" className="btn" disabled={!basis.trim() || !author.trim()}>
          Сохранить решение
        </button>
      </fieldset>
      {done && <p className="gap-notice" role="status">Решение сохранено.</p>}
      {error && <p className="gap-error" role="alert">{error}</p>}
    </form>
  );
}

function Recheck({ runId, appId }: { runId: number; appId: string }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);

  async function submit() {
    setBusy(true);
    setError(null);
    try {
      await gapApi.check(runId, [appId]);
      setDone(true);
    } catch (err) {
      setError(apiErrorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <button type="button" className="btn" disabled={busy || done} onClick={() => void submit()}>
        Перепроверить RuStore
      </button>
      {done && <p className="gap-notice" role="status">Задача поставлена в очередь.</p>}
      {error && <p className="gap-error" role="alert">{error}</p>}
    </>
  );
}

function ManualLink({ runId, appId, onDone }: { runId: number; appId: string; onDone: () => void }) {
  const [pkg, setPkg] = useState("");
  const [relation, setRelation] = useState<string>("direct_analog");
  const [author, setAuthor] = useState("Владелец");
  const [basis, setBasis] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);

  async function submit() {
    setBusy(true);
    setError(null);
    setDone(false);
    try {
      await gapApi.manualLink(runId, { app_ids: [appId], package: pkg.trim(), relation, author, basis });
      setPkg("");
      setBasis("");
      setDone(true);
      onDone();
    } catch (err) {
      setError(apiErrorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="gap-form" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
      <fieldset className="gap-fields" disabled={busy}>
        <legend>Известный пакет RuStore</legend>
        <label>
          Пакет
          <input required maxLength={255} className="mono" value={pkg} onChange={(e) => setPkg(e.target.value)} />
        </label>
        <label>
          Тип связи
          <select value={relation} onChange={(e) => setRelation(e.target.value)}>
            {MANUAL_RELATIONS.map((key) => (
              <option key={key} value={key}>
                {RELATIONS[key]}
              </option>
            ))}
          </select>
        </label>
        <label>
          Автор
          <input required maxLength={200} value={author} onChange={(e) => setAuthor(e.target.value)} />
        </label>
        <label className="gap-wide">
          Основание (обязательно)
          <textarea required maxLength={4000} rows={2} value={basis} onChange={(e) => setBasis(e.target.value)} />
        </label>
        <button type="submit" className="btn" disabled={!pkg.trim() || !basis.trim() || !author.trim()}>
          Поставить задачу проверки связи
        </button>
      </fieldset>
      <p className="dim">Заявка создаёт задачу: карточка RuStore будет прочитана и предложена как связь. Решение по ней принимается отдельно.</p>
      {done && <p className="gap-notice" role="status">Задача поставлена в очередь.</p>}
      {error && <p className="gap-error" role="alert">{error}</p>}
    </form>
  );
}

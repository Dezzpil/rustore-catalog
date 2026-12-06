import { useEffect, useRef, useState } from "react";
import { apiErrorText } from "../api";
import { gapApi, type GapRun, type ImportInput, type ImportPreview } from "../gapApi";
import { num } from "../format";

export type GapImportMode = { kind: "import"; country: string; lang: string } | { kind: "refresh"; run: number; selectedOnly: boolean };
const MAX_BYTES = 256 * 1024;

export default function GapImport({ mode, onCreated, onClose }: { mode: GapImportMode; onCreated: (run: GapRun) => void; onClose: () => void }) {
  const [input, setInput] = useState<ImportInput>({ text: "", source: "", country: mode.kind === "import" ? mode.country : "", lang: mode.kind === "import" ? mode.lang : "" });
  const [preview, setPreview] = useState<{ result: ImportPreview; input: ImportInput; version: number } | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [retry, setRetry] = useState(0);
  const version = useRef(0);
  const locked = useRef(false);
  const alive = useRef(true);
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => { alive.current = true; heading.current?.focus(); return () => { alive.current = false; }; }, []);

  useEffect(() => {
    if (mode.kind !== "refresh") return;
    let current = true;
    locked.current = true; setBusy(true); setError(null); setPreview(null); setConfirmed(false);
    gapApi.refreshPreview(mode.run, mode.selectedOnly).then(result => {
      if (!current) return;
      setInput(result.input); setPreview({ result, input: result.input, version: version.current });
    }).catch(err => current && setError(apiErrorText(err))).finally(() => { if (current) { locked.current = false; setBusy(false); } });
    return () => { current = false; };
  }, [mode, retry]);

  function change(patch: Partial<ImportInput>) {
    version.current += 1; setInput(old => ({ ...old, ...patch })); setPreview(null); setConfirmed(false);
  }
  async function readFile(file: File | undefined) {
    if (!file || locked.current) return;
    change({ text: "" }); setError(null);
    if (file.size > MAX_BYTES) { setError("Файл превышает 256 КБ. Уменьшите выборку."); return; }
    locked.current = true; setBusy(true);
    try {
      const text = await file.text();
      if (alive.current) change({ text });
    } catch { if (alive.current) setError("Не удалось прочитать файл. Выберите его снова."); }
    finally { locked.current = false; if (alive.current) setBusy(false); }
  }
  async function getPreview() {
    if (locked.current) return;
    if (new Blob([input.text]).size > MAX_BYTES) { setError("Текст превышает 256 КБ."); return; }
    const snapshot = { ...input }, stamp = version.current;
    locked.current = true; setBusy(true); setError(null); setPreview(null); setConfirmed(false);
    try {
      const result = await gapApi.preview(snapshot);
      if (alive.current && stamp === version.current) setPreview({ result, input: snapshot, version: stamp });
    } catch (err) { if (alive.current) setError(apiErrorText(err)); }
    finally { locked.current = false; if (alive.current) setBusy(false); }
  }
  async function create() {
    if (locked.current || !confirmed || !preview || preview.version !== version.current || JSON.stringify(input) !== JSON.stringify(preview.input) || preview.result.errors.length || !preview.result.count) return;
    locked.current = true; setBusy(true); setError(null);
    try {
      const run = await gapApi.create({ ...preview.input, fingerprint: preview.result.fingerprint });
      if (alive.current) { setPreview(null); setConfirmed(false); onCreated(run); }
    } catch (err) { if (alive.current) setError(apiErrorText(err)); }
    finally { locked.current = false; if (alive.current) setBusy(false); }
  }
  const result = preview?.result;
  return <section className="panel gap-import" aria-labelledby="gap-import-title" aria-busy={busy}>
    <div className="gap-toolbar"><h2 id="gap-import-title" className="panel-title" tabIndex={-1} ref={heading}>{mode.kind === "import" ? "Добавить / импортировать" : "Обновить в новой выборке"}</h2><button type="button" className="btn" disabled={busy} onClick={onClose}>Закрыть импорт</button></div>
    {mode.kind === "refresh" && <p>Новый неизменяемый срез: {mode.selectedOnly ? "сохранённый короткий список (отобранные решениями)" : "вся выборка"} #{mode.run}. Исходная выборка сохранится; текущие фильтры и флажки строк здесь не применяются.</p>}
    <form onSubmit={e => { e.preventDefault(); void getPreview(); }}>
      <fieldset className="gap-fields" disabled={busy || mode.kind === "refresh"}>
        <legend>Источник и контекст Google Play</legend>
        <label>Источник (обязательно)<input required maxLength={500} value={input.source} onChange={e => change({ source: e.target.value })} /></label>
        <label>Страна<input required minLength={2} maxLength={2} pattern="[A-Za-z]{2}" value={input.country} onChange={e => change({ country: e.target.value })} /></label>
        <label>Язык<input required maxLength={10} value={input.lang} onChange={e => change({ lang: e.target.value })} /></label>
        <label className="gap-wide">Пакеты, по одному на строку, или CSV<textarea required rows={6} value={input.text} onChange={e => change({ text: e.target.value })} aria-describedby="gap-import-help" /></label>
        <p className="dim gap-wide" id="gap-import-help">До 256 КБ UTF-8. Пакеты или ссылки Google Play; CSV с колонками app_id, source. Разбор, ошибки и дубли проверяются API до создания.</p>
        {mode.kind === "import" && <label className="gap-wide">Загрузить CSV / текст<input type="file" accept=".csv,.txt,text/csv,text/plain" onChange={e => { void readFile(e.target.files?.[0]); e.target.value = ""; }} /></label>}
        {mode.kind === "import" && <button className="btn" type="submit" disabled={!input.source.trim() || !input.text.trim()}>Предварительный просмотр</button>}
      </fieldset>
    </form>
    {busy && <p role="status">{preview ? "Создание локальной выборки…" : "Подготовка предварительного просмотра…"}</p>}
    {error && <div role="alert" className="gap-error"><p>{error}</p>{mode.kind === "refresh" && !preview && <button className="btn" disabled={busy} onClick={() => setRetry(n => n + 1)}>Повторить просмотр</button>}</div>}
    {result && <div className="gap-preview">
      <p role="status">Уникальных игр: <b>{num(result.count)}</b> · ожидается запросов: <b>{num(result.requests)}</b> · дублей: <b>{num(result.duplicates.length)}</b> · ошибок: <b>{num(result.errors.length)}</b>.</p>
      {result.errors.length > 0 && <ul className="gap-error">{result.errors.map((item, i) => <li key={i}>Строка {item.line}: {item.message}</li>)}</ul>}
      {result.duplicates.length > 0 && <details><summary>Исключённые дубли ({num(result.duplicates.length)})</summary><ul>{result.duplicates.map((pkg, i) => <li className="mono" key={i}>{pkg}</li>)}</ul></details>}
      <details><summary>Состав ({num(result.count)} игр)</summary><ul>{result.items.map(item => <li key={item.app_id}><span className="mono">{item.app_id}</span> — {item.source}</li>)}</ul></details>
      <label className="gap-check"><input type="checkbox" checked={confirmed} disabled={busy || !!result.errors.length || !result.count} onChange={e => setConfirmed(e.target.checked)} />Подтверждаю создание новой выборки: {num(result.count)} игр, ожидается {num(result.requests)} запросов. Сбор выполнит отдельный worker.</label>
      <button type="button" className="btn" disabled={busy || !confirmed || !!result.errors.length || !result.count} onClick={() => void create()}>Создать выборку и очередь</button>
      <p className="dim">Изменение любого поля отменяет предварительный просмотр и подтверждение.</p>
    </div>}
  </section>;
}

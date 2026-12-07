import { useEffect, useState } from "react";
import type { LiveState } from "./useLive";
import { useLive } from "./useLive";
import { useNewResults } from "./newResults";
import Monitor from "./pages/Monitor";
import Games from "./pages/Games";
import Genres from "./pages/Genres";
import Tags from "./pages/Tags";
import Stats from "./pages/Stats";
import Gap from "./pages/Gap";
import Runs from "./pages/Runs";
import Analysis from "./pages/Analysis";
import Researches from "./pages/Researches";
import { duration, num } from "./format";

const ROUTES = [
  { path: "/monitor", label: "Монитор" },
  { path: "/games", label: "Игры" },
  { path: "/genres", label: "Жанры" },
  { path: "/tags", label: "Тематики" },
  { path: "/stats", label: "Обзор" },
  { path: "/runs", label: "Запуски" },
  { path: "/analysis", label: "Разбор" },
  { path: "/researches", label: "Исследования" },
];

type Route = { path: string; params: URLSearchParams };

function parseHash(): Route {
  const raw = window.location.hash.replace(/^#/, "") || "/monitor";
  const [path, qs] = raw.split("?");
  if (path.startsWith("/game/")) {
    return { path: "/games", params: new URLSearchParams({ pkg: decodeURIComponent(path.slice("/game/".length)) }) };
  }
  return { path, params: new URLSearchParams(qs ?? "") };
}

function useHashRoute(): Route {
  const [route, setRoute] = useState(parseHash);
  useEffect(() => {
    const onChange = () => setRoute(parseHash());
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return route;
}

const RUN_LABELS: Record<string, string> = {
  running: "идёт",
  stopped: "остановлен",
  finished: "завершён",
  failed: "упал",
};

// Пилюля отвечает на «сбор идёт?», поэтому одного «поток жив» мало: сервис шлёт кадры
// и когда процесс краулера мёртв. Порог — сколько секунд без единого перехода задачи.
const STALL_SECONDS = 120;

export function LiveBadge({ live }: { live: LiveState }) {
  const snap = live.snap;
  const left = (snap?.eta.pending ?? 0) + (snap?.eta.running ?? 0);
  const idle = snap?.idle_seconds ?? null;
  const runStatus = snap?.run?.status ?? null;
  let cls = "bad";
  let text = "нет данных";
  if (live.status === "connecting") {
    cls = "wait";
    text = "соединение";
  } else if (snap && runStatus && runStatus !== "running" && left > 0) {
    cls = "warn";
    text = `сбор ${RUN_LABELS[runStatus] ?? runStatus}`;
  } else if (snap && idle !== null && idle >= STALL_SECONDS && left > 0) {
    cls = "warn";
    text = `простой ${duration(idle)}`;
  } else if (live.status === "live") {
    cls = "ok";
    text = `SSE · ${(live.tick ?? 1.5).toFixed(1).replace(".", ",")} с`;
  } else if (live.status === "polling") {
    cls = "warn";
    text = "опрос 5 с";
  }
  return (
    <span className={`live-pill ${cls}`} title={live.lastError ?? undefined}>
      <i className="dot" />
      {text}
    </span>
  );
}

export default function App() {
  const route = useHashRoute();
  const path = route.path;
  const runId = path === "/monitor" ? Number(route.params.get("run_id")) : 0;
  const monitoredRun = Number.isSafeInteger(runId) && runId > 0 ? runId : undefined;
  const live = useLive(monitoredRun);
  const snap = live.snap;
  const news = useNewResults(snap?.analysis?.latest_result_id ?? null);
  const researchId = /^\/researches\/(\d+)$/.exec(path)?.[1];
  const gapView = path.startsWith("/stats") && route.params.get("view") === "gap";

  return (
    <div className="app">
      <header className="top-bar">
        <a className="wordmark" href="#/monitor">
          RuStore Catalog
        </a>
        <nav className="nav-tabs" aria-label="Разделы">
          {ROUTES.map((r) => (
            <a key={r.path} href={`#${r.path}`} className={path.startsWith(r.path) ? "tab active" : "tab"}>
              {r.label}
            </a>
          ))}
        </nav>
        <div className="top-right">
          {gapView && <span className="dim">Каталог RuStore</span>}
          {news.count > 0 && (
            <a className="news-chip" href="#/analysis" title="Игры, которые прошли разбор с прошлого визита">
              Новые разборы · {num(news.count)}
            </a>
          )}
          <LiveBadge live={live} />
          <span className="run-chip">run #{snap?.run ? num(snap.run.id) : "—"}</span>
          <a className="csv-button" href="/api/games.csv" download title={gapView ? "Выгрузка каталога RuStore" : undefined}>
            <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true">
              <path d="M8 1v9m0 0 3.5-3.5M8 10 4.5 6.5M2 13h12" fill="none" stroke="currentColor" strokeWidth="1.6" />
            </svg>
            {gapView ? "CSV RuStore" : "CSV"}
          </a>
        </div>
      </header>

      <main className="page">
        {path.startsWith("/games") ? (
          <Games params={route.params} />
        ) : path.startsWith("/genres") ? (
          <Genres />
        ) : path.startsWith("/tags") ? (
          <Tags />
        ) : path.startsWith("/stats") ? (
          <>
            <nav className="view-switch" aria-label="Представление обзора">
              <a href="#/stats" aria-current={gapView ? undefined : "page"}>
                Каталог RuStore
              </a>
              <a href="#/stats?view=gap" aria-current={gapView ? "page" : undefined}>
                Гэп Google Play
              </a>
            </nav>
            {gapView ? <Gap params={route.params} /> : <Stats />}
          </>
        ) : path.startsWith("/runs") ? (
          <Runs />
        ) : path === "/researches" || researchId ? (
          <Researches id={researchId ? Number(researchId) : undefined} />
        ) : path.startsWith("/analysis") ? (
          <Analysis params={route.params} news={news} />
        ) : (
          <Monitor key={monitoredRun} live={live} runId={monitoredRun} />
        )}
      </main>
    </div>
  );
}

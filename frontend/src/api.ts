export type TaskCounts = {
  pending: number;
  running: number;
  done: number;
  failed: number;
  gone: number;
  total: number;
};

export type Snapshot = {
  server_time: string;
  max_attempts: number;
  run: Run | null;
  queue: { by_kind: Record<string, TaskCounts>; other_kinds: Record<string, Partial<TaskCounts>> };
  rate: {
    tasks: Point[];
    cards: Point[];
    current: number;
    peak: number;
    avg: number | null;
    avg15: number | null;
    avg15_prev: number | null;
    window_min?: number;
  };
  idle_seconds: number | null;
  eta: { tasks_left: number; pending: number; running: number; finished: number; rate_per_min: number | null; seconds: number | null };
  genres: GenreRow[];
  errors: ErrorRow[];
  events: EventRow[];
  feed: FeedCard[];
  totals: Totals;
  /** Компактный блок разбора: шапка отвечает на «есть ли живая работа» и «есть ли новые разборы». */
  analysis?: {
    running: number;
    pending: number;
    blocked: number;
    last_done_at: string | null;
    latest_result_id: number | null;
  };
};

export type Run = {
  id: number;
  started_at: string;
  finished_at: string | null;
  status: string;
  max_pages: number | null;
  params: Record<string, unknown>;
};

export type Point = { ts: string; n: number };

export type GenreRow = {
  category_id: string;
  name: string;
  pages_done: number;
  pages_total: number;
  pages_running: number;
  pages_pending: number;
  pages_failed: number;
  pages_gone: number;
  cards_seen: number;
  cards_collected: number;
  last_card_at: string | null;
  current: string | null;
  recent: string | null;
  series: Point[];
  tasks: Record<"pending" | "running" | "done" | "failed" | "gone", number>;
};

export type ErrorRow = { kind: string; sample: string; n: number; last_at: string };

export type EventRow = {
  kind: string;
  key: string;
  status: string;
  attempts: number;
  error: string | null;
  updated_at: string;
  name: string | null;
  icon_url: string | null;
  main_category: string | null;
};

export type FeedCard = {
  package_name: string;
  name: string | null;
  icon_url: string | null;
  main_category: string | null;
  category_name: string | null;
  downloads_text: string | null;
  rating_avg: number | null;
  rating_votes: number | null;
  detail_fetched_at: string | null;
};

export type Totals = {
  games: number;
  categories: number;
  tags: number;
  companies: number;
  last_card_at: string | null;
  snapshots: number;
  with_monthly: number;
};

export type Game = {
  package_name: string;
  name: string | null;
  url: string | null;
  short_description: string | null;
  company_name: string | null;
  main_category: string | null;
  price: number | null;
  age_rating: string | null;
  rating_avg: number | null;
  rating_votes: number | null;
  downloads_text: string | null;
  downloads_bucket: number | null;
  weekly_downloads: number | null;
  monthly_downloads: number | null;
  version_name: string | null;
  app_updated_at: string | null;
  icon_url: string | null;
  file_size: number | null;
  categories: string[] | null;
  tags: string[] | null;
};

export type Category = {
  id: string;
  source_id: string | null;
  name: string | null;
  icon_url: string | null;
  total_on_rustore: number | null;
  games: number;
  avg_rating: number | null;
  votes: number;
  monthly_downloads: number;
  as_main: number;
};

export type Tag = { id: number; label: string; games: number; avg_rating: number | null; monthly_downloads: number };

export type Ranking = { category_id: string; category_name: string | null; position: number; run_id: number };

export type SnapshotRow = {
  captured_at: string;
  rating_avg: number | null;
  rating_votes: number | null;
  downloads_text: string | null;
  monthly_downloads: number | null;
  weekly_downloads: number | null;
};

export type GameDetail = Game & {
  full_description: string | null;
  whats_new: string | null;
  screenshots: { url: string }[] | null;
  labels: { name: string }[] | null;
  video_url: string | null;
  min_android: string | null;
  device_types: string[] | null;
  first_seen_at: string | null;
  detail_fetched_at: string | null;
  tag_items: { id: number; label: string }[];
  rankings: Ranking[];
  history: SnapshotRow[];
};

export type Stats = {
  totals: {
    games: number;
    categories: number;
    tags: number;
    companies: number;
    monthly_downloads: number;
    last_update: string | null;
  };
  downloads_buckets: { downloads_text: string | null; downloads_bucket: number | null; games: number }[];
  rating_bins: { bin: number; games: number }[];
  tags_per_game: { tags: number; games: number }[];
};

export type RunRow = Run & {
  progress: Record<string, Record<string, number>>;
  last_task_at: string | null;
  running_tasks: number;
  stop_reason: string | null;
};

async function getJSON<T>(url: string): Promise<T> {
  const res = await fetch(url);
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  return (await res.json()) as T;
}

/** Ошибка ответа API: `detail` — уже разобранное поле `detail` из тела FastAPI,
 *  поэтому `err.detail.code === "multiplayer_game"` читается без повторного разбора. */
export class ApiError extends Error {
  readonly status: number;
  readonly detail: unknown;

  constructor(status: number, detail: unknown, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

async function readError(res: Response): Promise<ApiError> {
  let detail: unknown = null;
  try {
    const text = await res.text();
    if (text) {
      const body: unknown = JSON.parse(text);
      detail = body && typeof body === "object" && "detail" in body ? (body as { detail: unknown }).detail : body;
    }
  } catch {
    detail = null;
  }
  return new ApiError(res.status, detail, `${res.status} ${res.statusText}`);
}

async function sendJSON<T>(url: string, method: "POST" | "PATCH" | "PUT" | "DELETE", body?: unknown): Promise<T> {
  const res = await fetch(url, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) throw await readError(res);
  const text = await res.text();
  return (text ? JSON.parse(text) : null) as T;
}

/** GET для маршрутов разбора: `getJSON` не трогаем, а здесь ошибка приходит как ApiError. */
async function getApiJSON<T>(url: string): Promise<T> {
  const res = await fetch(url);
  if (!res.ok) throw await readError(res);
  return (await res.json()) as T;
}

type ApiErrorDetail = { code?: string; message?: string; tags?: { id: number; label: string }[] } | string | null;

/** Русская фраза для ошибки API разбора: 409 с `detail.code` разбирается здесь,
 *  чтобы и форма, и шторка игры показывали одно и то же. */
export function apiErrorText(err: unknown): string {
  if (!(err instanceof ApiError)) return String((err as Error)?.message ?? err);
  const detail = err.detail as ApiErrorDetail;
  if (detail && typeof detail === "object") {
    if (detail.code === "multiplayer_game") {
      const tags = (detail.tags ?? []).map((t) => t.label).filter(Boolean);
      return tags.length
        ? `Многопользовательская игра: в разбор не ставится (теги: ${tags.join(", ")}).`
        : "Многопользовательская игра: в разбор не ставится.";
    }
    if (detail.code === "duplicate_job") return "Игра уже стоит в очереди на этот режим.";
    if (detail.code === "schema_missing") return "Схема разбора не применена: выполните `python -m rustore_catalog migrate`.";
  }
  if (err.status === 404) return "Маршрут разбора не найден (404): API разбора не подключён.";
  if (err.status === 405) return "Маршрут разбора не принимает запись (405): API разбора не подключён.";
  if (err.status === 409) return typeof detail === "string" ? detail : "Конфликт: игра уже стоит в очереди.";
  return `Не получилось выполнить действие: ${err.status}.`;
}

/* ── разбор игр: маршруты /api/analysis ───────────────────────── */

export type AnalysisMode = "scan" | "deep_dive";
export type AnalysisDraftState = "suggested" | "approved" | "dismissed";
export type AnalysisJobStatus = "pending" | "running" | "done" | "failed" | "blocked" | "skipped" | "cancelled";
export type AnalysisOrigin = "draft" | "manual" | "cli";
export type AnalysisResultStatus = "ok" | "partial";
export type AnalysisEvidenceKind = "frame" | "uiautomator" | "transcript" | "note";
export type AnalysisDeviceKind = "phone" | "avd";
export type AnalysisDeviceStatus = "free" | "busy" | "offline" | "quarantine";

/** Слагаемые скоринга из CANDIDATE_WEIGHTS: части хранятся и показываются, числа не выдумываются. */
export type AnalysisScoreParts = {
  demand?: number | null;
  fit?: number | null;
  proof?: number | null;
  studio?: number | null;
};

export type AnalysisDraft = {
  package_name: string;
  mode: AnalysisMode;
  state: AnalysisDraftState;
  score: number | null;
  score_parts: AnalysisScoreParts | null;
  reasons: string[] | null;
  computed_at: string | null;
  decided_at: string | null;
  name: string | null;
  company_name: string | null;
  icon_url: string | null;
  monthly_downloads: number | null;
  rating_votes: number | null;
  file_size: number | null;
  titles_by_publisher: number | null;
};

export type AnalysisJob = {
  id: number;
  package_name: string;
  mode: AnalysisMode;
  status: AnalysisJobStatus;
  origin: AnalysisOrigin;
  priority: number;
  attempts: number;
  error: string | null;
  blocked_reason: string | null;
  depends_on_job_id: number | null;
  device_serial: string | null;
  claimed_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  heartbeat_at: string | null;
  time_budget_sec: number | null;
  action_budget: number | null;
  actions_used: number | null;
  earliest_at: string | null;
  created_at: string | null;
  updated_at: string | null;
  /** Есть только у ответов чтения: мутации возвращают строку задачи без результата. */
  result_id?: number | null;
  name: string | null;
  company_name: string | null;
};

export type AnalysisResult = {
  id: number;
  job_id: number | null;
  attempt: number | null;
  package_name: string;
  mode: AnalysisMode;
  status: AnalysisResultStatus;
  taxonomy_version: string | null;
  core_loop: string | null;
  primary_mechanic: string | null;
  mechanic_tags: string[] | null;
  unmapped_tags: string[] | null;
  monetization: string | null;
  ad_formats: string[] | null;
  offline_playable: boolean | null;
  is_multiplayer_observed: boolean | null;
  mvp_size_class: string | null;
  mvp_person_days: number | null;
  mvp_confidence: string | null;
  coverage_percent: number | null;
  evidence_count: number | null;
  duration_sec: number | null;
  actions_used: number | null;
  app_version_name: string | null;
  app_ver_code: number | null;
  device_serial: string | null;
  session_id: string | null;
  transcript_path: string | null;
  warnings: string[] | null;
  created_at: string | null;
  name: string | null;
  company_name: string | null;
  icon_url: string | null;
};

export type AnalysisEvidence = {
  id: number;
  evidence_id: string;
  kind: AnalysisEvidenceKind;
  ordinal: number | null;
  path: string | null;
  caption: string | null;
  claim_count: number | null;
  suppressed: boolean;
  suppress_reason: string | null;
};

/** Дословный ответ агента: из него читается причина частичного результата. */
export type AnalysisRaw = {
  run?: {
    blocked_reason?: string | null;
    blocker?: { type?: string | null; detail?: string | null } | null;
  };
  coverage?: { not_checked?: string[]; reasons?: string[] };
};

export type AnalysisResultDetail = AnalysisResult & { evidence: AnalysisEvidence[]; raw?: AnalysisRaw | null };

export type AnalysisDevice = {
  serial: string;
  kind: AnalysisDeviceKind;
  status: AnalysisDeviceStatus;
  job_id: number | null;
  android_release: string | null;
  screen: string | null;
  density: number | null;
  battery_pct: number | null;
  wifi: boolean | null;
  last_seen_at: string | null;
};

export type AnalysisControl = {
  paused: boolean;
  note: string | null;
  updated_at: string | null;
};

export type AnalysisTaxonomy = {
  version: string;
  released_at: string | null;
  note: string | null;
  tag_ids: string[] | null;
  tag_count: number | null;
};

/** Подсказка интерфейса, а не гейт: зеркалит `analysis/gate.py::MP_HARD` и только
 *  отключает кнопку заранее. Решает всё равно сервер — `POST /api/analysis/jobs`
 *  отвечает 409 с `detail.code == "multiplayer_game"`, и его фраза показывается. */
export const MP_HARD_TAG_IDS = [30, 39, 174, 38, 95];

const withQuery = (params?: URLSearchParams): string => (params && params.toString() ? `?${params}` : "");

export const analysisApi = {
  drafts: (params?: URLSearchParams) => getApiJSON<{ total: number; items: AnalysisDraft[] }>(`/api/analysis/drafts${withQuery(params)}`),
  rebuildDrafts: () => sendJSON<{ rebuilt: number }>("/api/analysis/drafts:rebuild", "POST"),
  approve: (packages: string[], mode: AnalysisMode) => sendJSON<{ created: number }>("/api/analysis/approve", "POST", { packages, mode }),
  dismiss: (pkg: string, reason: string) => sendJSON<{ dismissed: number }>("/api/analysis/dismiss", "POST", { package: pkg, reason }),
  jobs: (params?: URLSearchParams) => getApiJSON<{ total: number; items: AnalysisJob[] }>(`/api/analysis/jobs${withQuery(params)}`),
  enqueue: (package_name: string, mode: AnalysisMode, priority?: number) =>
    sendJSON<AnalysisJob>("/api/analysis/jobs", "POST", priority === undefined ? { package_name, mode } : { package_name, mode, priority }),
  cancelJob: (id: number) => sendJSON<AnalysisJob>(`/api/analysis/jobs/${id}:cancel`, "POST"),
  retryJob: (id: number) => sendJSON<AnalysisJob>(`/api/analysis/jobs/${id}:retry`, "POST"),
  results: (params?: URLSearchParams) => getApiJSON<{ total: number; items: AnalysisResult[] }>(`/api/analysis/results${withQuery(params)}`),
  result: (id: number) => getApiJSON<AnalysisResultDetail>(`/api/analysis/results/${id}`),
  evidenceUrl: (resultId: number, evidenceId: string) => `/api/analysis/results/${resultId}/evidence/${encodeURIComponent(evidenceId)}`,
  devices: () => getApiJSON<AnalysisDevice[]>("/api/analysis/devices"),
  resetDevice: (serial: string) => sendJSON<AnalysisDevice>(`/api/analysis/devices/${encodeURIComponent(serial)}:reset`, "POST"),
  taxonomy: () => getApiJSON<AnalysisTaxonomy[]>("/api/analysis/taxonomy"),
  releaseTaxonomy: (include: string[], note: string) => sendJSON<AnalysisTaxonomy>("/api/analysis/taxonomy:release", "POST", { include, note }),
  control: () => getApiJSON<AnalysisControl>("/api/analysis/control"),
  setPaused: (paused: boolean) => sendJSON<AnalysisControl>("/api/analysis/control", "POST", { paused }),
  streamUrl: () => "/api/analysis/stream",
};

export const api = {
  live: (runId?: number) => getJSON<Snapshot>(runId ? `/api/live?run_id=${runId}` : "/api/live"),
  games: (params: URLSearchParams) => getJSON<{ total: number; items: Game[] }>(`/api/games?${params}`),
  game: (pkg: string) => getJSON<GameDetail>(`/api/games/${encodeURIComponent(pkg)}`),
  categories: () => getJSON<Category[]>("/api/categories"),
  tags: (category?: string) => getJSON<Tag[]>(`/api/tags${category ? `?category=${encodeURIComponent(category)}` : ""}`),
  stats: () => getJSON<Stats>("/api/stats"),
  runs: () => getJSON<RunRow[]>("/api/runs"),
  startRun: (options: { max_pages?: number; categories?: string[] }) =>
    sendJSON<{ id: number }>("/api/runs", "POST", options),
  resumeRun: (id: number) => sendJSON<{ id: number }>(`/api/runs/${id}:resume`, "POST", {}),
  finishRun: (id: number, reason: string) => sendJSON<Run>(`/api/runs/${id}:finish`, "POST", { reason }),
};

let dictCache: Promise<{ categories: Category[]; tags: Tag[] }> | null = null;

export function dictionaries() {
  if (!dictCache) {
    dictCache = Promise.all([api.categories(), api.tags()])
      .then(([categories, tags]) => ({ categories, tags }))
      .catch((err) => {
        dictCache = null;
        throw err;
      });
  }
  return dictCache;
}

export function csvUrl(params: URLSearchParams): string {
  const p = new URLSearchParams(params);
  p.delete("limit");
  p.delete("offset");
  p.delete("page");
  p.delete("pkg");
  const q = p.toString();
  return `/api/games.csv${q ? `?${q}` : ""}`;
}

export type Claim = { status: "unknown" | "inferred" | "confirmed"; value: unknown; evidence: Record<string, unknown>[] };
export type GapProfile = Record<string, Claim | string>;
export type GapRun = {
  id: number; status: string; country: string; lang: string; started_at: string; finished_at: string | null;
  scope: Record<string, unknown>; sources: Record<string, unknown>; budget: Record<string, unknown>;
  rule_versions: Record<string, unknown>; taxonomy_version: string | null; note: string | null;
  candidates: number; tasks: Record<string, number>; active: boolean; last_success: string | null;
};
export type GapCandidate = {
  id: number; run_id: number; gp_app_id: string; observation_id: number | null;
  title: string | null; developer: string | null; ratings: number | null; score: number | null; installs_text: string | null;
  country: string; lang: string; fetched_at: string | null; rs_fetched_at: string | null;
  absence_state: string; exact_state: "found" | "not_found_by_search" | "unchecked";
  gap_flags: string[]; reasons: string[]; unknowns: string[]; profile: GapProfile;
  pick_verdict: string | null; decision_id: number | null; updated_at: string; revision: string;
  confirmed_analogs: number; possible_analogs: number; confirmed_products: number | null;
  report_status: string | null; checked_at: string | null; stale: boolean; research_complete: boolean;
};
export type GapLink = {
  id: number; rustore_package: string; relation: string; effective_state: string; evidence_hash: string;
  observation_id: number | null; decision_id: number | null; evidence: Record<string, unknown>;
  title: string | null; in_catalog: boolean; aggregator_source: string | null; fetched_at: string | null;
  profile: GapProfile; url: string; card_verified: boolean;
};
export type GapTask = { id: number; kind: string; key: string; status: string; attempts: number; error: string | null; started_at: string | null; finished_at: string | null; heartbeat_at: string | null; input: Record<string, unknown>; result: Record<string, unknown> | null };
export type GapObservation = { id: number; store: string; external_id: string | null; query: string | null; fetched_at: string; source_event_at: string | null; content_hash: string | null; context: Record<string, unknown>; normalized: Record<string, unknown> | null; provenance: Record<string, unknown> };
export type GapDecision = { id: number; kind: string; verdict: string; subject_key: string; author: string | null; basis: string | null; decided_at: string; claim: string | null };
export type GapFinding = { observation: string; basis: unknown; possible_difference: string; risk: string; next_experiment: string };
export type GapReport = { findings?: GapFinding[]; search?: Record<string, unknown>; supply?: Record<string, number>; computed_at?: string; why_player_chooses?: string | null; acquisition_hypothesis?: string | null; [key: string]: unknown };
export type GapDossier = { candidate: GapCandidate; run: GapRun; links: GapLink[]; observations: GapObservation[]; history: GapDecision[]; tasks: GapTask[]; report: GapReport | null; taxonomy: { version: string | null; tags: { id: string; name: string }[] } };
export type GapSummary = {
  total: number; composition: { key: string; label: string; count: number }[];
  mechanics: { key: string; label: string; count: number; found: number; not_found_by_search: number; unchecked: number }[];
  points: { id: number; title: string; x: number; y: number }[]; unplotted: number;
};
export type ImportInput = { text: string; source: string; country: string; lang: string };
export type ImportPreview = { items: { app_id: string; source: string }[]; errors: { line: number; message: string }[]; duplicates: string[]; count: number; requests: number; fingerprint: string };
export type GapFilters = { run_id: string; q?: string; mechanic?: string; flag?: string; state?: string; pick?: string; sort?: string; order?: string; limit?: string; offset?: string };
export type GapBudget = { rs_cards: number; search_pages: number; queries_per_candidate: number };
export type GapLaunch = {
  launch_id: string | null; operation: string | null; budget: GapBudget | null;
  total: number; done: number; failed: number; errors: number; last_error: string | null;
  partial: boolean; heartbeat_at: string | null; status: string; spent: { card: number; search: number };
};
export type GapProgress = {
  run: GapRun;
  worker: { alive: boolean; queued: number; registry: { pid: number | null; exit_code: number | null } };
  spent: { card: number; search: number };
  launches: GapLaunch[];
  result: {
    candidates: number; checked: number; stale: number;
    exact_state: Record<string, number>; absence_state: Record<string, number>;
    links: Record<string, number>; links_total: number;
  };
};
export type StartInput = {
  operation?: "check" | "recompute";
  app_ids?: string[];
  limit?: number;
  sort?: "ratings" | "id";
  order?: "asc" | "desc";
  budget?: GapBudget;
};
export type StartResult = {
  launch: { launch_id: string; operation: string; candidates: number; budget: GapBudget; tasks: number[] } | null;
  worker: { state: string; pid: number | null; exit_code: number | null; log: string | null };
};

const query = (p: GapFilters) => new URLSearchParams(Object.entries(p).filter(([, v]) => v !== undefined && v !== "") as [string, string][]).toString();
async function request<T>(path: string, body?: unknown): Promise<T> {
  const response = await fetch(`/api/gap${path}`, body === undefined ? undefined : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  if (!response.ok) {
    let message = `Ошибка запроса (${response.status})`;
    try { const { detail } = await response.json(); message = typeof detail === "string" ? detail : detail?.message ?? message; } catch { /* Ответ может не быть JSON. */ }
    throw new Error(message);
  }
  return response.json() as Promise<T>;
}
export const gapApi = {
  runs: () => request<{ items: GapRun[]; limitations: string[] }>("/runs"),
  candidates: (p: GapFilters) => request<{ items: GapCandidate[]; total: number; summary: GapSummary }>(`/candidates?${query(p)}`),
  dossier: (id: number) => request<GapDossier>(`/candidates/${id}`),
  tasks: (run: number) => request<{ items: GapTask[] }>(`/runs/${run}/tasks`),
  preview: (p: ImportInput) => request<ImportPreview>("/imports:preview", p),
  create: (p: ImportInput & { fingerprint: string }) => request<GapRun>("/runs", p),
  control: (run: number, action: "resume" | "cancel") => request<GapRun>(`/runs/${run}:${action}`, {}),
  progress: (run: number) => request<GapProgress>(`/runs/${run}/progress`),
  start: (run: number, p: StartInput) => request<StartResult>(`/runs/${run}:start`, p),
  check: (run: number, app_ids?: string[], operation: "check" | "recompute" = "check") => request<GapTask>(`/runs/${run}/tasks`, { operation, app_ids }),
  refreshPreview: (run: number, selected_only: boolean) => request<ImportPreview & { input: ImportInput }>(`/runs/${run}/refresh:preview`, { selected_only }),
  decision: (p: { candidate_id: number; revision: string; kind: "candidate" | "link"; verdict: "confirmed" | "rejected" | "unsure"; author: string; basis: string; rustore_package?: string; evidence_hash?: string }) => request<GapDecision>("/decisions", p),
  manualLink: (run: number, p: { app_ids: string[]; package: string; relation: string; author: string; basis: string }) => request<GapTask>(`/runs/${run}/tasks`, { operation: "manual_link", ...p }),
  exportUrl: (format: "html" | "csv", p: GapFilters) => `/api/gap/export.${format}?${query(p)}`,
};

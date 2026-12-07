
export type Stage = "shortlist" | "collect" | "choose" | "deep" | "idea" | "complete";
export type Phase = "shortlist" | "collection" | "deep" | "idea";
export type Relation = "clone" | "analog" | "uncertain" | "unrelated";
export type Card = {
  package: string; name: string; url: string; monthly_downloads: number | null;
  file_size?: number | null; age_rating?: string | null; fetched_at?: string | null;
  icon_url?: string | null; screenshots?: {url: string}[]; rating_avg?: number | null; rating_votes?: number | null;
};
export type ResearchGame = {
  package: string; card: Card; eligibility: string; reasons: string[]; candidate_note: string | null;
};
export type AnalogLimit = 5 | 10;
export type Similarity = {package: string; relation: Relation; note: string};
export type Candidate = ResearchGame & {
  counts: Partial<Record<Relation, number>>; checked: string[]; pending: string[]; unchecked: string[]; gaps: string[];
  classified: Similarity[]; ranked_analogs: string[];
};
export type Observation = {
  package: string; status: "found" | "empty" | "no_section" | "unavailable"; source: "web" | "android";
  note: string; asset_id: number | null; recommendations: string[]; observed_at: string;
  unresolved: {position: number; name: string; note: string}[];
};
export type Target = {
  package: string; job_id: number | null; job_status: string | null; result_id: number | null;
  result_status: string | null; app_version_name: string | null; app_ver_code: number | null;
  coverage_percent: number | null; core_loop: string | null; ad_formats: string[] | null;
  error: string | null; blocked_reason: string | null;
};
export type Summary = {
  id: number; title: string; genres: string[]; seed_package: string | null; source_name?: string | null;
  selected_package: string | null; analysis_scope_confirmed: boolean; stage: Stage; created_at: string; updated_at: string;
  counts: Record<"candidates" | "checked" | "pending" | "clones" | "analogs" | "done" | "total", number | null>;
};
export type Report = {
  id: number; created_at: string;
  content: {
    overview: string; mechanics: string; mechanic_variations: string; common_mechanics: string;
    visuals: string; screens: string; ads: string; weaknesses: string; missing: string; differentiators: string;
    keep: string; improve: string; result_ids: number[];
    concepts: {title: string; description: string; asset_ids: number[]}[];
  };
};
export type ResearchDetail = Summary & {
  games: ResearchGame[]; cards: Observation[]; candidates: Candidate[]; targets: Target[];
  events: {id: number; kind: string; detail: Record<string, unknown>; created_at: string}[];
  assets: {id: number; caption: string; tool: string}[];
  reports: Report[];
};

const root = "/api/researches";

async function request<T>(path = "", body?: unknown): Promise<T> {
  const res = await fetch(root + path, body === undefined ? undefined : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => null);
    throw new Error(typeof data?.detail === "string" ? data.detail : data?.detail?.message ?? `Ошибка API (${res.status})`);
  }
  return res.json() as Promise<T>;
}

export const researchApi = {
  list: () => request<Summary[]>(),
  create: (body: {package: string} | {genres: string[]}) => request<{id: number}>("", body),
  get: (id: number) => request<ResearchDetail>(`/${id}`),
  select: (id: number, pkg: string) => request(`/${id}/select`, {package: pkg}),
  confirmScope: (id: number, analogs: string[], limit: AnalogLimit) => request(`/${id}/analysis-scope`, {analogs, limit}),
  reviewRelation: (id: number, candidate: string, previous: Similarity, relation: Relation, note: string) =>
    request<{stage: Stage}>(`/${id}/review-relation`, {
      candidate, package: previous.package, relation, note,
      previous_relation: previous.relation, previous_note: previous.note,
    }),
  finishCollection: (id: number) => request(`/${id}/finish-collection`, {}),
  finishDeep: (id: number, gaps: string | null) => request(`/${id}/finish-deep`, {gaps}),
  asset: (id: number, asset: number) => `${root}/${id}/assets/${asset}`,
  prompt: (id: number, phase: Phase, download = false) =>
    `${root}/${id}/prompts/${phase}${download ? "?download=true" : ""}`,
};

import type {
  ArtifactKey,
  ArtifactPayload,
  CreateRunPayload,
  GateName,
  HealthStatus,
  RunLogEntry,
  RunSummary,
} from "../types/mimir";

const API_BASE = (import.meta.env.VITE_API_BASE_URL || "http://127.0.0.1:8787").replace(/\/+$/, "");

async function request<T>(
  path: string,
  options: RequestInit = {},
  token?: string,
): Promise<T> {
  const headers = new Headers(options.headers);
  if (options.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (token?.trim()) {
    headers.set("Authorization", `Bearer ${token.trim()}`);
  }

  const res = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers,
  });
  if (!res.ok) {
    let detail = `Request failed (${res.status})`;
    try {
      const data = (await res.json()) as { detail?: unknown };
      if (typeof data.detail === "string") {
        detail = data.detail;
      }
    } catch {
      // Keep HTTP status fallback when response is not JSON.
    }
    throw new Error(detail);
  }
  return (await res.json()) as T;
}

export const mimirApi = {
  baseUrl: API_BASE,
  health: () => request<HealthStatus>("/health"),
  listRuns: (token?: string) => request<RunSummary[]>("/runs?limit=100", {}, token),
  getRun: (runId: string, token?: string) =>
    request<RunSummary>(`/runs/${encodeURIComponent(runId)}`, {}, token),
  createRun: (payload: CreateRunPayload, token?: string) =>
    request<RunSummary>(
      "/runs",
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  approveGate: (
    runId: string,
    gate: GateName,
    approved: boolean,
    notes: string,
    token?: string,
  ) =>
    request<RunSummary>(
      `/runs/${encodeURIComponent(runId)}/approve`,
      {
        method: "POST",
        body: JSON.stringify({
          gate,
          approved,
          notes: notes.trim() || undefined,
          auto_resume: true,
        }),
      },
      token,
    ),
  advanceRun: (runId: string, token?: string) =>
    request<RunSummary>(`/runs/${encodeURIComponent(runId)}/advance`, { method: "POST" }, token),
  getArtifact: (runId: string, key: ArtifactKey, token?: string) =>
    request<ArtifactPayload>(
      `/runs/${encodeURIComponent(runId)}/artifacts/${encodeURIComponent(key)}`,
      {},
      token,
    ),
  getLogs: (runId: string, token?: string) =>
    request<RunLogEntry[]>(`/runs/${encodeURIComponent(runId)}/logs?limit=300`, {}, token),
};

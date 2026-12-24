export type RunPhase =
  | "CREATED"
  | "SPEC_REVIEW"
  | "CODING"
  | "BUILD_CHECK"
  | "SECURITY_SCAN"
  | "SECURITY_FIX"
  | "SECURITY_REVIEW"
  | "PR_REVIEW"
  | "DEPLOY_REVIEW"
  | "DEPLOYING"
  | "DEPLOYED"
  | "NEEDS_HUMAN_REVIEW"
  | "FAILED"
  | "REJECTED";

export type GateName = "SPEC_REVIEW" | "SECURITY_REVIEW" | "DEPLOY_REVIEW";
export type DeployProvider = "auto" | "vercel" | "netlify";
export type RunStack =
  | "auto"
  | "html"
  | "react_vite"
  | "fullstack_react_express"
  | "python_fastapi";
export type StyleSource = "auto" | "21st_dev" | "react_bits" | "spline";
export type IteratePreset =
  | "improve_ui"
  | "improve_features"
  | "fix_bug"
  | "manual_proceed"
  | "custom";

export type ArtifactKey =
  | "spec"
  | "plan"
  | "build_report"
  | "security_report"
  | "pr_review"
  | "deploy"
  | "phased_progress"
  | "ui_upgrade";

export interface OptionalToolStatus {
  name: string;
  available: boolean;
  path: string | null;
  mode: string;
  note: string;
}

export interface AiBrowserState {
  visible: boolean;
  url: string;
  canGoBack: boolean;
  canGoForward: boolean;
  loading: boolean;
  error: string | null;
}

export interface MimirDesktopApi {
  isElectron: boolean;
  partition: string;
  getBackendStatus: () => Promise<{
    reachable: boolean;
    managedByDesktop: boolean;
    url: string;
    pid: number | null;
  }>;
  showBrowser: (bounds: { x: number; y: number; width: number; height: number }) => Promise<AiBrowserState | null>;
  hideBrowser: () => Promise<AiBrowserState | null>;
  navigate: (url: string) => Promise<{ ok: boolean; error?: string; state?: AiBrowserState }>;
  goBack: () => Promise<AiBrowserState | null>;
  goForward: () => Promise<AiBrowserState | null>;
  reload: () => Promise<AiBrowserState | null>;
  getState: () => Promise<AiBrowserState | null>;
  onStateChange: (listener: (state: AiBrowserState) => void) => () => void;
}

declare global {
  interface Window {
    mimirDesktop?: MimirDesktopApi;
  }
}

export interface HealthStatus {
  status: string;
  ollama_reachable: boolean;
  ollama_models: string[];
  opencode: string;
  semgrep: string;
  vercel: string;
  netlify?: string;
  netlify_available?: boolean;
  pr_agent_repo_present: boolean;
  optional_tools?: OptionalToolStatus[];
}

export interface RunSummary {
  run_id: string;
  project_name: string;
  phase: RunPhase;
  complexity: "small" | "complex" | string;
  coder_model: string;
  router_model: string;
  code_retries: number;
  build_retries: number;
  security_retries: number;
  max_retries: number;
  allow_fallback_writes: boolean;
  execution_mode: string;
  deploy_provider: DeployProvider;
  stack?: RunStack;
  worktree_path: string | null;
  deploy_url: string | null;
  last_error: string | null;
  coding_duration_s: number | null;
  coding_started_at: string | null;
  estimated_dev_seconds_min: number | null;
  estimated_dev_seconds_max: number | null;
  iteration_count: number;
  satisfied: boolean;
  ui_upgraded: boolean;
  ui_prompt_dismissed: boolean;
  model_warning?: string | null;
  backend_hosting?: string | null;
  local_commands?: string[];
  current_progress?: string | null;
  artifacts: Partial<Record<ArtifactKey, string>>;
  handoff_commands: string[];
}

export interface RunLogEntry {
  id: number;
  run_id: string;
  timestamp: string;
  level: string;
  phase: RunPhase;
  message: string;
  metadata: Record<string, unknown> | null;
}

export interface ArtifactPayload {
  name: ArtifactKey;
  filename: string;
  content: string;
}

export interface CreateRunPayload {
  run_id?: string;
  project_name: string;
  research_input: string;
  complexity_hint?: "small" | "complex";
  max_retries?: number;
  allow_fallback_writes: boolean;
  deploy_provider: DeployProvider;
  stack: RunStack;
}

export interface UpgradeUIPayload {
  accept: boolean;
  spline_url?: string;
  palette?: string;
  style_source: StyleSource;
  include_hero_3d?: boolean;
}

export interface HelperChatMessage {
  role: "user" | "assistant";
  content: string;
}

export const ACTIVE_GATES: ReadonlySet<RunPhase> = new Set<RunPhase>([
  "SPEC_REVIEW",
  "SECURITY_REVIEW",
  "DEPLOY_REVIEW",
]);

export const AUTOMATED_PHASES: ReadonlySet<RunPhase> = new Set<RunPhase>([
  "CODING",
  "BUILD_CHECK",
  "SECURITY_SCAN",
  "SECURITY_FIX",
  "PR_REVIEW",
  "DEPLOYING",
]);

export function formatComplexityLabel(complexity: string): "SIMPLE" | "COMPLEX" {
  return complexity.toLowerCase() === "complex" ? "COMPLEX" : "SIMPLE";
}

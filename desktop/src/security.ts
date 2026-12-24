import fs from "node:fs";
import path from "node:path";

export const AI_BROWSER_PARTITION = "persist:mimir-ai-browser";
export const BACKEND_BASE_URL = "http://127.0.0.1:8787";
export const DEV_UI_URL = "http://127.0.0.1:5173";
export const PROD_UI_PORT = 4173;
export const PROD_UI_URL = `http://127.0.0.1:${PROD_UI_PORT}`;
export const ALLOWED_APP_ORIGINS: readonly string[] = [
  "http://127.0.0.1:5173",
  "http://localhost:5173",
  "http://127.0.0.1:4173",
  "http://localhost:4173",
];

export const ALLOWED_BOOKMARKS: Readonly<Record<"gemini" | "chatgpt" | "claude", string>> = {
  gemini: "https://gemini.google.com/app",
  chatgpt: "https://chatgpt.com/",
  claude: "https://claude.ai/",
};

export interface RectBounds {
  x: number;
  y: number;
  width: number;
  height: number;
}

export type UrlValidationResult =
  | { ok: true; url: string }
  | { ok: false; error: string };

const FORBIDDEN_URL_CHARS = /[\x00-\x1f\x7f"'<>\\]/;

export function validateAiBrowserUrl(rawUrl: unknown): UrlValidationResult {
  if (typeof rawUrl !== "string") {
    return { ok: false, error: "URL must be a string." };
  }
  const trimmed = rawUrl.trim();
  if (!trimmed) {
    return { ok: false, error: "URL is empty." };
  }
  if (FORBIDDEN_URL_CHARS.test(trimmed)) {
    return { ok: false, error: "URL contains forbidden characters." };
  }
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return { ok: false, error: "Enter a valid https:// URL." };
  }
  if (parsed.protocol !== "https:") {
    return { ok: false, error: "Only https:// URLs are allowed in the AI mini-browser." };
  }
  if (parsed.username || parsed.password) {
    return { ok: false, error: "Credentials in URLs are not allowed." };
  }
  if (!parsed.hostname) {
    return { ok: false, error: "URL must include a hostname." };
  }
  return { ok: true, url: parsed.toString() };
}

export function isAllowedAppOrigin(rawUrl: string, allowedOrigins: readonly string[]): boolean {
  try {
    const parsed = new URL(rawUrl);
    return allowedOrigins.includes(parsed.origin);
  } catch {
    return false;
  }
}

export function sanitizeBounds(raw: unknown): RectBounds | null {
  if (!raw || typeof raw !== "object") return null;
  const candidate = raw as Record<string, unknown>;
  const x = Number(candidate.x);
  const y = Number(candidate.y);
  const width = Number(candidate.width);
  const height = Number(candidate.height);
  if (
    !Number.isFinite(x) ||
    !Number.isFinite(y) ||
    !Number.isFinite(width) ||
    !Number.isFinite(height)
  ) {
    return null;
  }
  if (x < 0 || y < 0 || width <= 0 || height <= 0) {
    return null;
  }
  if (x > 10000 || y > 10000 || width > 10000 || height > 10000) {
    return null;
  }
  return {
    x: Math.round(x),
    y: Math.round(y),
    width: Math.round(width),
    height: Math.round(height),
  };
}

export function resolveStaticDistFile(distRoot: string, requestPath: string): string | null {
  if (!requestPath || requestPath.includes("\x00")) {
    return null;
  }
  const cleanUrlPath = requestPath.split("?")[0].split("#")[0];
  let decoded: string;
  try {
    decoded = decodeURIComponent(cleanUrlPath);
  } catch {
    return null;
  }
  if (decoded.includes("\x00") || decoded.includes("\\")) {
    return null;
  }
  const segments = decoded.split("/").filter((s) => s.length > 0);
  if (segments.some((s) => s === ".." || s === ".")) {
    return null;
  }

  const rootResolved = path.resolve(distRoot);
  const relPath = segments.length === 0 ? "index.html" : segments.join(path.sep);
  const candidate = path.resolve(rootResolved, relPath);
  const relCheck = path.relative(rootResolved, candidate);
  if (relCheck.startsWith("..") || path.isAbsolute(relCheck)) {
    return null;
  }

  if (fs.existsSync(candidate)) {
    const stat = fs.lstatSync(candidate);
    if (stat.isSymbolicLink() || !stat.isFile()) {
      return null;
    }
    return candidate;
  }
  return null;
}

export interface BackendSpawnSpec {
  exe: string;
  args: string[];
  cwd: string;
  env: Record<string, string | undefined>;
}

export function buildBackendSpawnSpec(
  mimirRoot: string,
  baseEnv: NodeJS.ProcessEnv = process.env,
): BackendSpawnSpec {
  const root = path.resolve(mimirRoot);
  const winUvicorn = path.join(root, ".venv", "Scripts", "uvicorn.exe");
  const winPython = path.join(root, ".venv", "Scripts", "python.exe");
  const unixUvicorn = path.join(root, ".venv", "bin", "uvicorn");
  const unixPython = path.join(root, ".venv", "bin", "python");

  let exe: string;
  let args: string[];
  if (fs.existsSync(winUvicorn)) {
    exe = winUvicorn;
    args = ["orchestrator.main:app", "--host", "127.0.0.1", "--port", "8787"];
  } else if (fs.existsSync(winPython)) {
    exe = winPython;
    args = ["-m", "uvicorn", "orchestrator.main:app", "--host", "127.0.0.1", "--port", "8787"];
  } else if (fs.existsSync(unixUvicorn)) {
    exe = unixUvicorn;
    args = ["orchestrator.main:app", "--host", "127.0.0.1", "--port", "8787"];
  } else if (fs.existsSync(unixPython)) {
    exe = unixPython;
    args = ["-m", "uvicorn", "orchestrator.main:app", "--host", "127.0.0.1", "--port", "8787"];
  } else {
    exe = "uvicorn";
    args = ["orchestrator.main:app", "--host", "127.0.0.1", "--port", "8787"];
  }

  return {
    exe,
    args,
    cwd: root,
    env: { ...baseEnv },
  };
}

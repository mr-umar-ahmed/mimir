import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";

import {
  AI_BROWSER_PARTITION,
  ALLOWED_BOOKMARKS,
  buildBackendSpawnSpec,
  isAllowedAppOrigin,
  resolveStaticDistFile,
  sanitizeBounds,
  validateAiBrowserUrl,
} from "../dist/security.js";

test("uses isolated persistent partition for AI mini-browser", () => {
  assert.equal(AI_BROWSER_PARTITION, "persist:mimir-ai-browser");
  assert.equal(ALLOWED_BOOKMARKS.gemini, "https://gemini.google.com/app");
  assert.equal(ALLOWED_BOOKMARKS.chatgpt, "https://chatgpt.com/");
  assert.equal(ALLOWED_BOOKMARKS.claude, "https://claude.ai/");
});

test("validateAiBrowserUrl accepts https URLs and blocks unsafe schemes", () => {
  assert.deepEqual(validateAiBrowserUrl("https://gemini.google.com/app"), {
    ok: true,
    url: "https://gemini.google.com/app",
  });
  assert.deepEqual(validateAiBrowserUrl("  https://claude.ai/new  "), {
    ok: true,
    url: "https://claude.ai/new",
  });

  const rejected = [
    "",
    "http://gemini.google.com/app",
    "file:///C:/Windows/System32/drivers/etc/hosts",
    "javascript:alert(1)",
    "data:text/html,<h1>hi</h1>",
    "https://user:pass@gemini.google.com/app",
    "https://example.com/\r\nInjected",
    'https://example.com/"onclick="x',
    "ftp://example.com/file",
  ];
  for (const url of rejected) {
    const res = validateAiBrowserUrl(url);
    assert.equal(res.ok, false, `Expected rejection for ${url}`);
  }
});

test("isAllowedAppOrigin permits only configured local origins", () => {
  const allowed = ["http://127.0.0.1:5173", "http://localhost:5173", "http://127.0.0.1:4173"];
  assert.equal(isAllowedAppOrigin("http://127.0.0.1:5173/index.html", allowed), true);
  assert.equal(isAllowedAppOrigin("http://127.0.0.1:4173/", allowed), true);
  assert.equal(isAllowedAppOrigin("http://127.0.0.1:9999/", allowed), false);
  assert.equal(isAllowedAppOrigin("https://evil.example/", allowed), false);
  assert.equal(isAllowedAppOrigin("file:///C:/index.html", allowed), false);
});

test("sanitizeBounds rejects invalid or negative rectangles", () => {
  assert.deepEqual(sanitizeBounds({ x: 10.4, y: 20.6, width: 320.2, height: 480.9 }), {
    x: 10,
    y: 21,
    width: 320,
    height: 481,
  });
  assert.equal(sanitizeBounds({ x: -1, y: 0, width: 200, height: 200 }), null);
  assert.equal(sanitizeBounds({ x: 0, y: 0, width: 0, height: 200 }), null);
  assert.equal(sanitizeBounds({ x: Number.NaN, y: 0, width: 200, height: 200 }), null);
  assert.equal(sanitizeBounds(null), null);
});

test("resolveStaticDistFile enforces strict containment inside dist root", () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "mimir-dist-"));
  try {
    fs.writeFileSync(path.join(root, "index.html"), "<h1>Mimir</h1>");
    fs.mkdirSync(path.join(root, "assets"));
    fs.writeFileSync(path.join(root, "assets", "app.js"), "console.log('ok')");

    assert.equal(resolveStaticDistFile(root, "/"), path.join(root, "index.html"));
    assert.equal(resolveStaticDistFile(root, "/assets/app.js"), path.join(root, "assets", "app.js"));
    assert.equal(resolveStaticDistFile(root, "/../../etc/passwd"), null);
    assert.equal(resolveStaticDistFile(root, "/assets/../index.html"), null);
    assert.equal(resolveStaticDistFile(root, "/bad\x00file"), null);
    assert.equal(resolveStaticDistFile(root, "/missing.js"), null);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test("buildBackendSpawnSpec binds strictly to 127.0.0.1:8787", () => {
  const fakeRoot = fs.mkdtempSync(path.join(os.tmpdir(), "mimir-root-"));
  try {
    const uvicorn = path.join(fakeRoot, ".venv", "Scripts", "uvicorn.exe");
    fs.mkdirSync(path.dirname(uvicorn), { recursive: true });
    fs.writeFileSync(uvicorn, "");
    const spec = buildBackendSpawnSpec(fakeRoot, { OLLAMA_MODELS: "E:\\ollama_models" });
    assert.equal(spec.exe, uvicorn);
    assert.deepEqual(spec.args, ["orchestrator.main:app", "--host", "127.0.0.1", "--port", "8787"]);
    assert.equal(spec.cwd, fakeRoot);
    assert.equal(spec.env.OLLAMA_MODELS, "E:\\ollama_models");
  } finally {
    fs.rmSync(fakeRoot, { recursive: true, force: true });
  }
});

# Mimir v1 — Local-First Meta-Orchestrator

Mimir is a local-first, zero-cost autonomous SDLC orchestrator for Windows PowerShell built on FastAPI, SQLite (WAL), Ollama, OpenCode CLI v2, Semgrep, a Phase 2 PR-Agent stub, and Vercel CLI.

- **Repository:** https://github.com/mr-umar-ahmed/mimir.git (`origin`, branch `main`)
- **CI Workflow:** `.github/workflows/ci.yml` (`pytest` + Semgrep `p/python` on push/PR to `main`)

## Verified Local Toolchain (Phase 0)

| Tool | Version / Ref | Notes |
| --- | --- | --- |
| Python | `3.12.0` (`mimir\.venv`) | Isolated from system Python `3.14.6` to keep native wheels reliable |
| Ollama | `0.40.25` | Listening on `http://127.0.0.1:11434`; models stored at `E:\ollama_models` |
| Models (Option A) | `qwen2.5-coder:3b` (1.9 GB), `llama3.2:1b` (1.3 GB) | Tuned for CPU-only, 16 GB RAM (`i7-1360P`, Intel Iris Xe) |
| OpenCode CLI | `@opencode/cli` `v2.6.7` | `opencode.cmd` headless mode (`run --format json --archived --standalone`) |
| Semgrep | `1.190.0` | Installed via `uv tool install --python 3.12 semgrep` (`C:\Users\DELL\.local\bin\semgrep.exe`) |
| PR-Agent | `The-PR-Agent/pr-agent` (`7d2f080`) | Shallow-cloned into `mimir/tools/pr-agent` (Phase 2 ready, gitignored) |
| Vercel CLI | `54.18.1` | Authenticated locally; gated behind `DEPLOY_REVIEW` approval |
| OpenHands | Skipped (no Docker) | See Phase 2 WSL + Docker Desktop notes below |

## Disk & Memory Tuning (Important on This Machine)

- **`OLLAMA_MODELS`** is set at Windows User scope to **`E:\ollama_models`** so downloaded weights never consume `C:` (which has limited free space).
- **RAM headroom:** With 15.69 GB total RAM and CPU-only inference, Mimir defaults to **Option A** (`qwen2.5-coder:3b` + `llama3.2:1b`) and caps context hints (`num_ctx` 8192 for `small`, 16384 for `complex`).
- **Upgrading to Option B later** (close heavy browsers/apps first):
  ```powershell
  $env:OLLAMA_MODELS = 'E:\ollama_models'
  ollama pull qwen2.5-coder:7b
  ollama pull llama3.2:3b
  # Optional explicit overrides:
  $env:MIMIR_CODER_MODEL = 'qwen2.5-coder:7b'
  $env:MIMIR_ROUTER_MODEL = 'llama3.2:3b'
  ```

## Quick Start (Windows PowerShell)

Restart PowerShell once after Phase 0 so `ollama` and `C:\Users\DELL\.local\bin` (`semgrep`) are loaded into your `PATH`.

```powershell
# 1. Confirm Ollama models are visible
ollama list

# 2. Enter Mimir and activate the Python 3.12 venv
cd E:\PROJECTS\MIMIR\mimir
.\.venv\Scripts\Activate.ps1

# 3. (Optional) Enable bearer auth on API endpoints (keep loopback-only)
# $env:MIMIR_API_TOKEN = "replace-with-a-random-local-secret"

# 4. Run the test suite
pytest -v

# 5. Start the orchestrator strictly on loopback (127.0.0.1:8787)
uvicorn orchestrator.main:app --host 127.0.0.1 --port 8787

# 6. (Optional) Start the dark-mode Operator Dashboard in a second PowerShell window
cd E:\PROJECTS\MIMIR\mimir\ui
npm install
npm run dev   # http://127.0.0.1:5173 (scoped CORS enabled)

# 7. (Optional) Launch the Mimir Desktop Electron shell with embedded AI mini-browser
cd E:\PROJECTS\MIMIR\mimir\desktop
npm install
npm run dev   # wraps http://127.0.0.1:5173; auto-starts FastAPI if not running
```

## API Workflow & Human-in-the-Loop Gates

All runs isolate artifacts inside `mimir/mimir_runs/<run_id>/` (gitignored).

1. `GET /health` — Check Ollama reachability, pulled models, and CLI paths.
2. `POST /runs` — Submit Gemini Deep Research output -> generates validated `SPEC.md` and pauses at **`SPEC_REVIEW`**.
3. `POST /runs/{run_id}/approve` — Approve/reject the active gate (`SPEC_REVIEW`, `SECURITY_REVIEW`, or `DEPLOY_REVIEW`).
4. `POST /runs/{run_id}/advance` — Execute the next automated step (`CODING` -> `SECURITY_SCAN` -> optional `SECURITY_FIX` loop -> `PR_REVIEW` stub -> `DEPLOYING`).
5. `GET /runs/{run_id}` and `GET /runs/{run_id}/logs` — Inspect state, artifacts, retry counters, and manual handoff commands.

Example PowerShell smoke flow:

```powershell
Invoke-RestMethod http://127.0.0.1:8787/health | ConvertTo-Json -Depth 4

$body = @{
  run_id = "demo-notes-001"
  project_name = "Local Notes"
  research_input = "Build a static markdown notes web app using HTML, CSS, JS, and localStorage."
} | ConvertTo-Json

Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8787/runs -ContentType "application/json" -Body $body

# Gate 1: approve spec before coding starts
$approve = @{ gate = "SPEC_REVIEW"; approved = $true; notes = "Scope looks good" } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8787/runs/demo-notes-001/approve -ContentType "application/json" -Body $approve
```

## Manual GUI Handoff (No Desktop Automation)

Mimir never automates desktop GUI apps (`Zed`, `Onlook`, `Dyad`, `VS Code`). Every run response includes informational commands you can run manually when you want visual polish:

```powershell
zed "E:\PROJECTS\MIMIR\mimir\mimir_runs\<run_id>\workspace"
code "E:\PROJECTS\MIMIR\mimir\mimir_runs\<run_id>\workspace"
```

## Security Defaults

- Loopback-only default bind (`127.0.0.1:8787`); optional `MIMIR_API_TOKEN` bearer guard uses constant-time comparison (`secrets.compare_digest`).
- Subprocess wrappers always pass argument lists with `shell=False` and explicit timeouts.
- Strict `run_id` regex + Windows reserved device-name blocklist + `Path.resolve().is_relative_to()` containment.
- Semgrep `--config` is restricted to `auto`, `p/<slug>`, or a YAML file inside the run workspace (blocks arbitrary URLs/SSRF).
- Production Vercel deployment refuses to execute unless `DEPLOY_REVIEW` has been explicitly approved.
- Prompt template rendering uses literal replacement rather than Python `.format()`.

## Phase 2 Notes (PR-Agent & OpenHands)

### PR-Agent (`mimir/tools/pr-agent`)
In v1, `adapters/pr_agent_runner.py` produces a local `PR_REVIEW.json` stub with zero outbound network calls. To enable live PR reviews in Phase 2:
1. Initialize a git repository and push a PR branch.
2. Provide your Git provider token and LLM configuration via environment variables (never commit secrets).
3. Run from `mimir/tools/pr-agent` against a PR on `mr-umar-ahmed/mimir`:
   ```powershell
   python -m pr_agent.cli --pr_url="https://github.com/mr-umar-ahmed/mimir/pull/<PR_NUMBER>" review
   ```

### OpenHands (Requires Docker Desktop + WSL 2)
Your machine already has WSL `2.6.1.0`, so when you want OpenHands in Phase 2:
1. Install Docker Desktop for Windows with the **WSL 2 backend** enabled (note: reserve extra RAM headroom before running alongside Ollama).
2. Clone the official repo into `mimir/tools/openhands`:
   ```powershell
   git clone --depth 1 https://github.com/OpenHands/OpenHands.git E:\PROJECTS\MIMIR\mimir\tools\openhands
   ```
3. Follow the upstream Docker launch instructions inside `mimir/tools/openhands/README.md`.

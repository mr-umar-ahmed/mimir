import { type FormEvent, useState } from "react";
import { X } from "lucide-react";
import { Button } from "../ui/Button";
import type { CreateRunPayload, DeployProvider, RunStack } from "../../types/mimir";

interface NewRunModalProps {
  open: boolean;
  busy: boolean;
  availableModels?: string[];
  onClose: () => void;
  onSubmit: (payload: CreateRunPayload) => Promise<boolean>;
}

const SLUG_RE = /^[A-Za-z0-9][A-Za-z0-9_-]{2,63}$/;
const MULTIFILE_STACKS: ReadonlySet<RunStack> = new Set([
  "react_vite",
  "fullstack_react_express",
  "python_fastapi",
]);

export function NewRunModal({
  open,
  busy,
  availableModels = [],
  onClose,
  onSubmit,
}: NewRunModalProps) {
  const [slug, setSlug] = useState("");
  const [projectName, setProjectName] = useState("");
  const [researchInput, setResearchInput] = useState("");
  const [allowFallbackWrites, setAllowFallbackWrites] = useState(false);
  const [deployProvider, setDeployProvider] = useState<DeployProvider>("auto");
  const [stack, setStack] = useState<RunStack>("auto");
  const [validationError, setValidationError] = useState<string | null>(null);

  if (!open) return null;

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    const trimmedSlug = slug.trim();
    const trimmedName = projectName.trim();
    const trimmedSpec = researchInput.trim();

    if (trimmedSlug && !SLUG_RE.test(trimmedSlug)) {
      setValidationError("Use 3-64 letters, digits, underscores, or hyphens starting with alphanumeric.");
      return;
    }
    if (!trimmedName || !trimmedSpec) {
      setValidationError("Enter a project name and paste research or spec markdown.");
      return;
    }
    setValidationError(null);
    const ok = await onSubmit({
      run_id: trimmedSlug || undefined,
      project_name: trimmedName,
      research_input: trimmedSpec,
      allow_fallback_writes: allowFallbackWrites,
      deploy_provider: deployProvider,
      stack,
    });
    if (ok) {
      setSlug("");
      setProjectName("");
      setResearchInput("");
      setAllowFallbackWrites(false);
      setDeployProvider("auto");
      setStack("auto");
      onClose();
    }
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="new-run-title"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4"
    >
      <form
        onSubmit={(e) => void handleSubmit(e)}
        className="w-full max-w-xl rounded-md border border-[#26262C] bg-[#111114] p-5"
      >
        <div className="flex items-center justify-between border-b border-[#26262C] pb-3">
          <h2 id="new-run-title" className="text-sm font-semibold text-[#F4F4F5]">
            New run
          </h2>
          <Button variant="ghost" onClick={onClose} aria-label="Close modal">
            <X className="h-4 w-4" />
          </Button>
        </div>

        <div className="mt-4 space-y-4">
          <div className="grid gap-4 sm:grid-cols-2">
            <div>
              <label htmlFor="project-slug" className="block text-xs font-medium text-[#E4E4E7]">
                Project slug
              </label>
              <input
                id="project-slug"
                type="text"
                value={slug}
                onChange={(e) => setSlug(e.target.value)}
                placeholder="static-notes-001"
                className="mt-1.5 w-full rounded-md border border-[#26262C] bg-[#18181C] px-3 py-2 font-mono text-xs text-[#F4F4F5] placeholder:text-[#71717A]"
              />
            </div>
            <div>
              <label htmlFor="project-name" className="block text-xs font-medium text-[#E4E4E7]">
                Project name
              </label>
              <input
                id="project-name"
                type="text"
                required
                value={projectName}
                onChange={(e) => setProjectName(e.target.value)}
                placeholder="Static Notes App"
                className="mt-1.5 w-full rounded-md border border-[#26262C] bg-[#18181C] px-3 py-2 text-xs text-[#F4F4F5] placeholder:text-[#71717A]"
              />
            </div>
          </div>

          <div>
            <label htmlFor="spec-input" className="block text-xs font-medium text-[#E4E4E7]">
              INPUT.md / SPEC.md (Gemini Deep Research output)
            </label>
            <textarea
              id="spec-input"
              required
              rows={8}
              value={researchInput}
              onChange={(e) => setResearchInput(e.target.value)}
              placeholder="# Project title&#10;Summary: ...&#10;## Goals&#10;- ..."
              className="mt-1.5 w-full rounded-md border border-[#26262C] bg-[#18181C] px-3 py-2 font-mono text-xs leading-relaxed text-[#F4F4F5] placeholder:text-[#71717A]"
            />
          </div>

          <div className="grid gap-4 sm:grid-cols-2">
            <div>
              <label htmlFor="stack-selector" className="block text-xs font-medium text-[#E4E4E7]">
                Tech stack / language
              </label>
              <select
                id="stack-selector"
                value={stack}
                onChange={(e) => setStack(e.target.value as RunStack)}
                className="mt-1.5 w-full rounded-md border border-[#26262C] bg-[#18181C] px-3 py-2 text-xs text-[#F4F4F5]"
              >
                <option value="auto">auto (infer from spec)</option>
                <option value="html">html (single self-contained file)</option>
                <option value="react_vite">react_vite (multi-file SPA)</option>
                <option value="fullstack_react_express">fullstack_react_express (React + Express)</option>
                <option value="python_fastapi">python_fastapi (FastAPI + static UI)</option>
              </select>
              <p className="mt-1 text-[11px] text-[#71717A]">
                Multi-file stacks run file-by-file via phased_coder.py.
              </p>
            </div>

            <div>
              <label htmlFor="deploy-provider" className="block text-xs font-medium text-[#E4E4E7]">
                Deploy provider
              </label>
              <select
                id="deploy-provider"
                value={deployProvider}
                onChange={(e) => setDeployProvider(e.target.value as DeployProvider)}
                className="mt-1.5 w-full rounded-md border border-[#26262C] bg-[#18181C] px-3 py-2 text-xs text-[#F4F4F5]"
              >
                <option value="auto">auto (Vercel first, Netlify fallback)</option>
                <option value="vercel">vercel (Vercel only)</option>
                <option value="netlify">netlify (Netlify only)</option>
              </select>
            </div>
          </div>

          {MULTIFILE_STACKS.has(stack) &&
            !availableModels.some((m) => m.includes("7b") || m.includes("14b") || m.includes("32b")) && (
              <div className="rounded-md border border-[#F59E0B]/40 bg-[#F59E0B]/10 px-3 py-2 text-[11px] text-[#FCD34D]">
                Multi-file stack selected on CPU-only qwen2.5-coder:3b. Generation runs via phased_coder.py, but 3B models may need retries or Studio edits.
              </div>
            )}

          <label className="flex cursor-pointer items-start gap-2.5 rounded-md border border-[#26262C] bg-[#18181C] px-3 py-2.5">
            <input
              type="checkbox"
              checked={allowFallbackWrites}
              onChange={(e) => setAllowFallbackWrites(e.target.checked)}
              className="mt-0.5 accent-[#F4F4F5]"
            />
            <span className="text-xs leading-relaxed text-[#E4E4E7]">
              Enable <code className="font-mono text-[#F4F4F5]">allow_fallback_writes</code>
              <span className="block text-[11px] text-[#9CA3AF]">
                Default off. Enable only for small CPU models such as qwen2.5-coder:3b inside isolated workspaces.
              </span>
            </span>
          </label>

          {validationError && (
            <div className="rounded-sm border border-[#EF4444]/35 bg-[#EF4444]/10 px-3 py-2 text-xs text-[#FCA5A5]">
              {validationError}
            </div>
          )}
        </div>

        <div className="mt-5 flex items-center justify-end gap-2 border-t border-[#26262C] pt-4">
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" disabled={busy}>
            {busy ? "Creating..." : "Create run"}
          </Button>
        </div>
      </form>
    </div>
  );
}

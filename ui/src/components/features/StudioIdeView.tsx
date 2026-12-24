import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowLeft, ExternalLink, FileCode2, Loader2, PanelRightClose, PanelRightOpen, Play, RefreshCw, Save } from "lucide-react";
import { mimirApi } from "../../services/api";
import type { IteratePreset, RunSummary } from "../../types/mimir";
import { Badge, phaseTone } from "../ui/Badge";
import { Button } from "../ui/Button";
import { AiHelperPanel } from "./AiHelperPanel";
import { CodeEditor } from "./CodeEditor";
import { EtaBadge } from "./EtaBadge";

interface StudioIdeViewProps {
  run: RunSummary;
  token: string;
  busyAction: string | null;
  overlayOpen?: boolean;
  onBack: () => void;
  onIterate: (runId: string, preset: IteratePreset, instructions: string) => Promise<RunSummary | null>;
}

export function StudioIdeView({
  run,
  token,
  busyAction,
  overlayOpen = false,
  onBack,
  onIterate,
}: StudioIdeViewProps) {
  const [files, setFiles] = useState<string[]>([]);
  const [activeFile, setActiveFile] = useState<string | null>(null);
  const [content, setContent] = useState("");
  const [savedContent, setSavedContent] = useState("");
  const [loadingFile, setLoadingFile] = useState(false);
  const [saving, setSaving] = useState(false);
  const [studioMsg, setStudioMsg] = useState<string | null>(null);
  const [studioErr, setStudioErr] = useState<string | null>(null);
  const [instructions, setInstructions] = useState("");
  const [helperOpen, setHelperOpen] = useState(true);
  const [inFlightPreset, setInFlightPreset] = useState<IteratePreset | null>(null);
  const iterateLockRef = useRef(false);

  const dirty = activeFile !== null && content !== savedContent;
  const iterateLocked = busyAction !== null || inFlightPreset !== null;

  const refreshFiles = useCallback(async () => {
    try {
      const res = await mimirApi.listFiles(run.run_id, token);
      setFiles(res.files);
      setActiveFile((prev) => {
        if (prev && res.files.includes(prev)) return prev;
        return res.files.includes("index.html") ? "index.html" : (res.files[0] ?? null);
      });
      setStudioErr(null);
    } catch (err) {
      setStudioErr(err instanceof Error ? err.message : "Could not list workspace files.");
    }
  }, [run.run_id, token]);

  useEffect(() => {
    void refreshFiles();
  }, [refreshFiles]);

  useEffect(() => {
    if (!activeFile) {
      setContent("");
      setSavedContent("");
      return;
    }
    let cancelled = false;
    setLoadingFile(true);
    void mimirApi
      .readFile(run.run_id, activeFile, token)
      .then((res) => {
        if (!cancelled) {
          setContent(res.content);
          setSavedContent(res.content);
          setStudioErr(null);
        }
      })
      .catch((err) => {
        if (!cancelled) setStudioErr(err instanceof Error ? err.message : "Could not read file.");
      })
      .finally(() => {
        if (!cancelled) setLoadingFile(false);
      });
    return () => {
      cancelled = true;
    };
  }, [run.run_id, activeFile, token]);

  const handleSave = useCallback(async () => {
    if (!activeFile || saving) return;
    setSaving(true);
    setStudioErr(null);
    try {
      const res = await mimirApi.saveFile(run.run_id, activeFile, content, token);
      setSavedContent(content);
      setStudioMsg(`Saved ${res.path} (${res.bytes} bytes).`);
    } catch (err) {
      setStudioErr(err instanceof Error ? err.message : "Failed to save file.");
    } finally {
      setSaving(false);
    }
  }, [run.run_id, activeFile, content, saving, token]);

  async function handlePreset(preset: IteratePreset) {
    if (iterateLockRef.current || busyAction !== null) return;
    iterateLockRef.current = true;
    setInFlightPreset(preset);
    try {
      if (dirty && activeFile) {
        await handleSave();
      }
      setStudioMsg(null);
      const updated = await onIterate(run.run_id, preset, instructions);
      if (updated) {
        await refreshFiles();
        if (activeFile) {
          const refreshed = await mimirApi.readFile(run.run_id, activeFile, token).catch(() => null);
          if (refreshed) {
            setContent(refreshed.content);
            setSavedContent(refreshed.content);
          }
        }
        if (preset === "custom") setInstructions("");
      }
    } finally {
      iterateLockRef.current = false;
      setInFlightPreset(null);
    }
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col bg-[#09090B]">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#26262C] bg-[#111114] px-4 py-2">
        <div className="flex flex-wrap items-center gap-2.5">
          <Button variant="ghost" onClick={onBack}>
            <ArrowLeft className="h-3.5 w-3.5" />
            <span>Pipeline</span>
          </Button>
          <span className="font-mono text-xs font-semibold text-[#F4F4F5]">{run.run_id}</span>
          <Badge tone={phaseTone(run.phase)}>{run.phase}</Badge>
          <EtaBadge run={run} />
          {run.deploy_url && (
            <a
              href={run.deploy_url}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1 font-mono text-[11px] text-[#6EE7B7] underline underline-offset-2"
            >
              <span>Live</span>
              <ExternalLink className="h-3 w-3" />
            </a>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button variant="secondary" disabled={!activeFile || !dirty || saving} onClick={() => void handleSave()}>
            <Save className="h-3.5 w-3.5" />
            <span>{saving ? "Saving..." : "Save (Ctrl+S)"}</span>
          </Button>
          <Button variant="primary" disabled={iterateLocked} onClick={() => void handlePreset("manual_proceed")}>
            {busyAction === "iterate:manual_proceed" || inFlightPreset === "manual_proceed" ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Play className="h-3.5 w-3.5" />
            )}
            <span>
              {busyAction === "iterate:manual_proceed" || inFlightPreset === "manual_proceed"
                ? "Deploying..."
                : "Proceed (Build & Redeploy)"}
            </span>
          </Button>
          <Button variant="ghost" onClick={() => setHelperOpen((v) => !v)} aria-label="Toggle AI helper">
            {helperOpen ? <PanelRightClose className="h-4 w-4" /> : <PanelRightOpen className="h-4 w-4" />}
          </Button>
        </div>
      </div>

      {studioErr && (
        <div className="border-b border-[#EF4444]/35 bg-[#EF4444]/10 px-4 py-1.5 text-xs text-[#FCA5A5]">
          {studioErr}
        </div>
      )}
      {studioMsg && !studioErr && (
        <div className="border-b border-[#10B981]/30 bg-[#10B981]/10 px-4 py-1.5 text-xs text-[#6EE7B7]">
          {studioMsg}
        </div>
      )}

      <div className="flex min-h-[420px] flex-1 flex-col lg:flex-row">
        <aside className="flex w-full shrink-0 flex-col border-b border-[#26262C] bg-[#111114] lg:w-56 lg:border-b-0 lg:border-r">
          <div className="flex items-center justify-between border-b border-[#26262C] px-3 py-2">
            <span className="text-[11px] font-medium text-[#E4E4E7]">Workspace ({files.length})</span>
            <button
              type="button"
              onClick={() => void refreshFiles()}
              className="text-[#9CA3AF] hover:text-[#F4F4F5] cursor-pointer"
              aria-label="Refresh files"
            >
              <RefreshCw className="h-3 w-3" />
            </button>
          </div>
          <ul className="max-h-40 overflow-y-auto py-1 lg:max-h-none lg:flex-1">
            {files.map((file) => (
              <li key={file}>
                <button
                  type="button"
                  onClick={() => setActiveFile(file)}
                  className={`flex w-full items-center gap-2 px-3 py-1.5 text-left font-mono text-xs cursor-pointer ${
                    file === activeFile
                      ? "bg-[#18181C] text-[#F4F4F5]"
                      : "text-[#9CA3AF] hover:bg-[#151519] hover:text-[#E4E4E7]"
                  }`}
                >
                  <FileCode2 className="h-3.5 w-3.5 shrink-0 opacity-75" />
                  <span className="truncate">{file}</span>
                </button>
              </li>
            ))}
          </ul>
        </aside>

        <div className="flex min-h-0 min-w-0 flex-1 flex-col">
          <CodeEditor
            filePath={activeFile}
            value={content}
            dirty={dirty}
            loading={loadingFile}
            onChange={setContent}
            onSave={() => void handleSave()}
          />

          <section className="border-t border-[#26262C] bg-[#111114] p-3">
            <div className="flex flex-wrap items-center gap-2">
              <Button variant="secondary" disabled={iterateLocked} onClick={() => void handlePreset("improve_ui")}>
                {busyAction === "iterate:improve_ui" ? "Improving..." : "Improve UI/UX"}
              </Button>
              <Button variant="secondary" disabled={iterateLocked} onClick={() => void handlePreset("improve_features")}>
                {busyAction === "iterate:improve_features" ? "Updating..." : "Improve Features"}
              </Button>
              <Button variant="danger" disabled={iterateLocked} onClick={() => void handlePreset("fix_bug")}>
                {busyAction === "iterate:fix_bug" ? "Fixing..." : "Not Working Properly"}
              </Button>
            </div>
            <div className="mt-2.5 flex flex-col gap-2 sm:flex-row">
              <textarea
                rows={2}
                value={instructions}
                onChange={(e) => setInstructions(e.target.value)}
                placeholder="Optional custom instructions (e.g., Add keyboard shortcut Ctrl+K to search tasks)"
                className="min-w-0 flex-1 rounded-md border border-[#26262C] bg-[#18181C] px-3 py-1.5 text-xs text-[#F4F4F5] placeholder:text-[#71717A]"
              />
              <Button
                variant="primary"
                disabled={iterateLocked || !instructions.trim()}
                onClick={() => void handlePreset("custom")}
              >
                {busyAction === "iterate:custom" ? "Running..." : "Apply custom"}
              </Button>
            </div>
          </section>
        </div>

        {helperOpen && <AiHelperPanel run={run} token={token} suspended={overlayOpen} />}
      </div>
    </div>
  );
}

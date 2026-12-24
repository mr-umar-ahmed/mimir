import { Badge } from "../ui/Badge";
import type {
  ArtifactKey,
  ArtifactPayload,
  RunLogEntry,
  RunSummary,
} from "../../types/mimir";

const TABS: { key: ArtifactKey | "logs"; label: string }[] = [
  { key: "spec", label: "SPEC.md" },
  { key: "plan", label: "PLAN.json" },
  { key: "build_report", label: "BUILD_REPORT.json" },
  { key: "security_report", label: "SECURITY_REPORT.json" },
  { key: "pr_review", label: "PR_REVIEW.json" },
  { key: "deploy", label: "DEPLOY.json" },
  { key: "ui_upgrade", label: "UI_UPGRADE.json" },
  { key: "logs", label: "Logs" },
];

function formatContent(payload: ArtifactPayload): string {
  if (!payload.filename.endsWith(".json")) return payload.content;
  try {
    return JSON.stringify(JSON.parse(payload.content), null, 2);
  } catch {
    return payload.content;
  }
}

interface ArtifactTabsProps {
  run: RunSummary;
  activeTab: ArtifactKey | "logs";
  artifactCache: Partial<Record<ArtifactKey, ArtifactPayload>>;
  logs: RunLogEntry[];
  onTabChange: (tab: ArtifactKey | "logs") => void;
}

export function ArtifactTabs({
  run,
  activeTab,
  artifactCache,
  logs,
  onTabChange,
}: ArtifactTabsProps) {
  const activeArtifact = activeTab === "logs" ? null : artifactCache[activeTab];
  const exists = activeTab === "logs" ? true : Boolean(run.artifacts[activeTab]);

  return (
    <section className="flex min-h-[320px] flex-1 flex-col overflow-hidden rounded-md border border-[#26262C] bg-[#111114]">
      <div
        role="tablist"
        aria-label="Run artifacts"
        className="flex items-center gap-1 overflow-x-auto border-b border-[#26262C] px-3 pt-2"
      >
        {TABS.map((tab) => {
          const selected = activeTab === tab.key;
          const available = tab.key === "logs" || Boolean(run.artifacts[tab.key]);
          return (
            <button
              key={tab.key}
              role="tab"
              aria-selected={selected}
              type="button"
              onClick={() => onTabChange(tab.key)}
              className={`shrink-0 border-b-2 px-2.5 pb-2 pt-1 font-mono text-[11px] transition-colors cursor-pointer ${
                selected
                  ? "border-[#F4F4F5] text-[#F4F4F5]"
                  : available
                    ? "border-transparent text-[#9CA3AF] hover:text-[#F4F4F5]"
                    : "border-transparent text-[#52525B] hover:text-[#9CA3AF]"
              }`}
            >
              {tab.label}
            </button>
          );
        })}
      </div>

      <div className="flex-1 overflow-auto bg-[#0C0C0F] p-4">
        {activeTab === "logs" ? (
          logs.length === 0 ? (
            <p className="text-xs text-[#9CA3AF]">No log entries recorded yet.</p>
          ) : (
            <ul className="space-y-2 font-mono text-xs">
              {logs.map((entry) => (
                <li
                  key={entry.id}
                  className="flex flex-wrap items-baseline gap-2 border-b border-[#18181C] pb-2"
                >
                  <span className="text-[11px] text-[#71717A] tabular-nums">
                    {entry.timestamp.slice(11, 19)}
                  </span>
                  <Badge>{entry.phase}</Badge>
                  <span className="text-[#E4E4E7]">{entry.message}</span>
                </li>
              ))}
            </ul>
          )
        ) : !exists ? (
          <p className="text-xs text-[#9CA3AF]">
            This artifact has not been generated yet. Approve the active gate to run the next stage.
          </p>
        ) : !activeArtifact ? (
          <p className="text-xs text-[#9CA3AF]">Loading artifact...</p>
        ) : (
          <pre className="whitespace-pre-wrap break-words font-mono text-xs leading-relaxed text-[#E4E4E7]">
            {formatContent(activeArtifact)}
          </pre>
        )}
      </div>
    </section>
  );
}

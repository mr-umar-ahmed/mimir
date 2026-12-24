import { Badge, phaseTone } from "../ui/Badge";
import { formatComplexityLabel, type RunSummary } from "../../types/mimir";

interface RunsSidebarProps {
  runs: RunSummary[];
  selectedRunId: string | null;
  loading: boolean;
  onSelect: (runId: string) => void;
}

export function RunsSidebar({
  runs,
  selectedRunId,
  loading,
  onSelect,
}: RunsSidebarProps) {
  return (
    <aside className="flex w-full shrink-0 flex-col border-b border-[#26262C] bg-[#111114] md:w-80 md:border-r md:border-b-0">
      <div className="flex items-center justify-between border-b border-[#26262C] px-4 py-3">
        <span className="text-xs font-medium text-[#F4F4F5]">Runs</span>
        <span className="text-xs text-[#9CA3AF] tabular-nums">{runs.length}</span>
      </div>

      <div className="max-h-64 overflow-y-auto md:max-h-none md:flex-1">
        {loading && runs.length === 0 ? (
          <div className="px-4 py-6 text-xs text-[#9CA3AF]">Loading local runs...</div>
        ) : runs.length === 0 ? (
          <div className="px-4 py-6 text-xs leading-relaxed text-[#9CA3AF]">
            No runs yet. Select New run to turn Gemini Deep Research notes into a validated spec.
          </div>
        ) : (
          <ul className="divide-y divide-[#26262C]">
            {runs.map((run) => {
              const active = run.run_id === selectedRunId;
              const complexity = formatComplexityLabel(run.complexity);
              return (
                <li key={run.run_id}>
                  <button
                    type="button"
                    onClick={() => onSelect(run.run_id)}
                    className={`w-full px-4 py-3 text-left transition-colors cursor-pointer ${
                      active
                        ? "border-l-2 border-l-[#F4F4F5] bg-[#18181C]"
                        : "border-l-2 border-l-transparent hover:bg-[#151519]"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate font-mono text-xs font-medium text-[#F4F4F5]">
                        {run.run_id}
                      </span>
                      <Badge tone={complexity === "COMPLEX" ? "neutral" : "neutral"}>
                        {complexity}
                      </Badge>
                    </div>
                    <div className="mt-1 truncate text-xs text-[#9CA3AF]">
                      {run.project_name}
                    </div>
                    <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
                      <Badge tone={phaseTone(run.phase)}>{run.phase}</Badge>
                      <div className="flex items-center gap-2 text-[11px] text-[#9CA3AF] tabular-nums">
                        <span>code {run.code_retries}</span>
                        <span>build {run.build_retries}</span>
                        <span>sec {run.security_retries}</span>
                      </div>
                    </div>
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </aside>
  );
}

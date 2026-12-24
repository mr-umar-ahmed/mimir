import { useEffect, useState } from "react";
import { Clock } from "lucide-react";
import { AUTOMATED_PHASES, type RunSummary } from "../../types/mimir";

function formatDuration(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return rem === 0 ? `${m}m` : `${m}m ${rem}s`;
}

export function EtaBadge({ run }: { run: RunSummary }) {
  const isRunning = AUTOMATED_PHASES.has(run.phase) && Boolean(run.coding_started_at);
  const [nowMs, setNowMs] = useState(() => Date.now());

  useEffect(() => {
    if (!isRunning) return;
    const id = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [isRunning]);

  const elapsedS =
    isRunning && run.coding_started_at
      ? Math.max(0, (nowMs - Date.parse(run.coding_started_at)) / 1000)
      : run.coding_duration_s;

  const hasEta =
    run.estimated_dev_seconds_min !== null && run.estimated_dev_seconds_max !== null;

  if (!hasEta && elapsedS === null) return null;

  return (
    <span className="inline-flex items-center gap-1.5 rounded-sm border border-[#26262C] bg-[#18181C] px-2 py-0.5 text-[11px] text-[#9CA3AF] tabular-nums">
      <Clock className="h-3 w-3" />
      {hasEta && (
        <span>
          ETA {formatDuration(run.estimated_dev_seconds_min!)}–{formatDuration(run.estimated_dev_seconds_max!)}
        </span>
      )}
      {elapsedS !== null && elapsedS >= 0 && (
        <span className={isRunning ? "text-[#FCD34D]" : "text-[#E4E4E7]"}>
          {isRunning ? `elapsed ${formatDuration(elapsedS)}` : `took ${formatDuration(elapsedS)}`}
        </span>
      )}
    </span>
  );
}

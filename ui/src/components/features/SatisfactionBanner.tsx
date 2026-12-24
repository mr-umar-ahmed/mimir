import { Check, Code2 } from "lucide-react";
import { Button } from "../ui/Button";
import type { RunSummary } from "../../types/mimir";

interface SatisfactionBannerProps {
  run: RunSummary;
  busy: boolean;
  onFinish: () => void;
  onOpenStudio: () => void;
}

export function SatisfactionBanner({
  run,
  busy,
  onFinish,
  onOpenStudio,
}: SatisfactionBannerProps) {
  if (run.phase !== "DEPLOYED" || run.satisfied) return null;

  return (
    <section className="flex flex-col gap-3 rounded-md border border-[#10B981]/35 bg-[#10B981]/10 px-4 py-3 sm:flex-row sm:items-center sm:justify-between">
      <div>
        <h2 className="text-xs font-semibold text-[#F4F4F5]">Are you satisfied?</h2>
        <p className="mt-0.5 text-xs text-[#D1FAE5]">
          {run.deploy_url ? `Live at ${run.deploy_url}. ` : ""}
          Finish this run or open Mimir Studio to edit code and redeploy.
        </p>
      </div>
      <div className="flex shrink-0 items-center gap-2">
        <Button variant="secondary" disabled={busy} onClick={onOpenStudio}>
          <Code2 className="h-3.5 w-3.5" />
          <span>No, open IDE & improve</span>
        </Button>
        <Button variant="primary" disabled={busy} onClick={onFinish}>
          <Check className="h-3.5 w-3.5" />
          <span>Yes, finish</span>
        </Button>
      </div>
    </section>
  );
}

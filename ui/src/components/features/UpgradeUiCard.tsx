import { Layers, X } from "lucide-react";
import { Button } from "../ui/Button";
import { formatComplexityLabel, type RunSummary } from "../../types/mimir";

interface UpgradeUiCardProps {
  run: RunSummary;
  busy: boolean;
  onUpgrade: () => void;
  onDismiss: () => void;
}

export function UpgradeUiCard({
  run,
  busy,
  onUpgrade,
  onDismiss,
}: UpgradeUiCardProps) {
  if (
    run.phase !== "DEPLOYED" ||
    formatComplexityLabel(run.complexity) !== "SIMPLE" ||
    run.ui_upgraded ||
    run.ui_prompt_dismissed
  ) {
    return null;
  }

  return (
    <section className="flex flex-col gap-3 rounded-md border border-[#26262C] bg-[#111114] px-4 py-3 sm:flex-row sm:items-center sm:justify-between">
      <div>
        <h2 className="text-xs font-semibold text-[#F4F4F5]">Want amazing UI?</h2>
        <p className="mt-0.5 text-xs text-[#9CA3AF]">
          Apply hairline dark framing, a fresh high-contrast accent palette, and a Spline scene or offline 3D centerpiece.
        </p>
      </div>
      <div className="flex shrink-0 items-center gap-2">
        <Button variant="ghost" disabled={busy} onClick={onDismiss}>
          <X className="h-3.5 w-3.5" />
          <span>No, keep as-is</span>
        </Button>
        <Button variant="secondary" disabled={busy} onClick={onUpgrade}>
          <Layers className="h-3.5 w-3.5" />
          <span>Yes, upgrade UI</span>
        </Button>
      </div>
    </section>
  );
}

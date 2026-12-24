import { useState } from "react";
import { Check, X } from "lucide-react";
import { Button } from "../ui/Button";
import { Badge, phaseTone } from "../ui/Badge";
import {
  ACTIVE_GATES,
  AUTOMATED_PHASES,
  type GateName,
  type RunPhase,
  type RunSummary,
} from "../../types/mimir";

const STEPPER_STAGES: { id: RunPhase; label: string }[] = [
  { id: "SPEC_REVIEW", label: "SPEC_REVIEW" },
  { id: "BUILD_CHECK", label: "BUILD_CHECK" },
  { id: "SECURITY_REVIEW", label: "SECURITY_REVIEW" },
  { id: "DEPLOY_REVIEW", label: "DEPLOY_REVIEW" },
  { id: "DEPLOYED", label: "DONE" },
];

function stageIndex(phase: RunPhase): number {
  switch (phase) {
    case "CREATED":
    case "SPEC_REVIEW":
      return 0;
    case "CODING":
    case "BUILD_CHECK":
      return 1;
    case "SECURITY_SCAN":
    case "SECURITY_FIX":
    case "SECURITY_REVIEW":
      return 2;
    case "PR_REVIEW":
    case "DEPLOY_REVIEW":
    case "DEPLOYING":
      return 3;
    case "DEPLOYED":
      return 4;
    default:
      return -1;
  }
}

interface PipelineStepperProps {
  run: RunSummary;
  busyAction: string | null;
  onDecideGate: (runId: string, gate: GateName, approved: boolean, notes: string) => void;
  onAdvance: (runId: string) => void;
}

export function PipelineStepper({
  run,
  busyAction,
  onDecideGate,
  onAdvance,
}: PipelineStepperProps) {
  const [notes, setNotes] = useState("");
  const currentIdx = stageIndex(run.phase);
  const isGate = ACTIVE_GATES.has(run.phase);
  const isHalted =
    run.phase === "NEEDS_HUMAN_REVIEW" || run.phase === "FAILED" || run.phase === "REJECTED";
  const isAutomated = AUTOMATED_PHASES.has(run.phase);

  return (
    <section className="rounded-md border border-[#26262C] bg-[#111114] p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-xs font-medium text-[#F4F4F5]">Pipeline progress</h2>
        <Badge tone={phaseTone(run.phase)}>{run.phase}</Badge>
      </div>

      <ol className="mt-4 flex flex-wrap items-center gap-2 overflow-x-auto pb-1">
        {STEPPER_STAGES.map((stage, idx) => {
          const completed = currentIdx > idx || run.phase === "DEPLOYED";
          const current = currentIdx === idx && run.phase !== "DEPLOYED";
          return (
            <li key={stage.id} className="flex items-center gap-2">
              <div
                className={`flex items-center gap-2 rounded-sm border px-2.5 py-1.5 text-[11px] font-medium ${
                  completed
                    ? "border-[#10B981]/40 bg-[#10B981]/10 text-[#6EE7B7]"
                    : current
                      ? "border-[#F59E0B]/50 bg-[#F59E0B]/10 text-[#FCD34D]"
                      : "border-[#26262C] bg-[#18181C] text-[#9CA3AF]"
                }`}
              >
                <span className="tabular-nums text-[10px] opacity-80">
                  {completed ? <Check className="h-3 w-3" /> : idx + 1}
                </span>
                <span>{stage.label}</span>
              </div>
              {idx < STEPPER_STAGES.length - 1 && (
                <span aria-hidden="true" className="h-px w-4 bg-[#26262C]" />
              )}
            </li>
          );
        })}
        {isHalted && (
          <li className="flex items-center gap-2">
            <span aria-hidden="true" className="h-px w-4 bg-[#EF4444]/40" />
            <div className="flex items-center gap-1.5 rounded-sm border border-[#EF4444]/45 bg-[#EF4444]/10 px-2.5 py-1.5 text-[11px] font-medium text-[#FCA5A5]">
              <X className="h-3 w-3" />
              <span>{run.phase}</span>
            </div>
          </li>
        )}
      </ol>

      {run.last_error && (
        <div className="mt-3 rounded-sm border border-[#EF4444]/35 bg-[#EF4444]/10 px-3 py-2 font-mono text-xs text-[#FCA5A5]">
          {run.last_error}
        </div>
      )}

      {isGate && (
        <div className="mt-4 flex flex-col gap-3 border-t border-[#26262C] pt-4 sm:flex-row sm:items-center sm:justify-between">
          <div className="min-w-0 flex-1">
            <label htmlFor="gate-notes" className="block text-xs text-[#9CA3AF]">
              Waiting at {run.phase}. Add optional reviewer notes before continuing.
            </label>
            <input
              id="gate-notes"
              type="text"
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              placeholder="Optional note recorded with gate decision"
              className="mt-1.5 w-full rounded-md border border-[#26262C] bg-[#18181C] px-3 py-1.5 text-xs text-[#F4F4F5] placeholder:text-[#71717A]"
            />
          </div>
          <div className="flex shrink-0 items-center gap-2 sm:pt-5">
            <Button
              variant="danger"
              disabled={busyAction !== null}
              onClick={() => onDecideGate(run.run_id, run.phase as GateName, false, notes)}
            >
              Reject
            </Button>
            <Button
              variant="primary"
              disabled={busyAction !== null}
              onClick={() => {
                onDecideGate(run.run_id, run.phase as GateName, true, notes);
                setNotes("");
              }}
            >
              {busyAction === "approve" ? "Running..." : "Approve and continue"}
            </Button>
          </div>
        </div>
      )}

      {isAutomated && (
        <div className="mt-4 flex items-center justify-between border-t border-[#26262C] pt-4">
          <span className="text-xs text-[#9CA3AF]">
            Paused on automated phase {run.phase}.
          </span>
          <Button
            variant="primary"
            disabled={busyAction !== null}
            onClick={() => onAdvance(run.run_id)}
          >
            {busyAction === "advance" ? "Advancing..." : "Advance step"}
          </Button>
        </div>
      )}

      {run.deploy_url && (
        <div className="mt-4 border-t border-[#26262C] pt-3 text-xs text-[#9CA3AF]">
          Live deployment:{" "}
          <a
            href={run.deploy_url}
            target="_blank"
            rel="noreferrer"
            className="font-mono text-[#6EE7B7] underline underline-offset-2"
          >
            {run.deploy_url}
          </a>
        </div>
      )}
    </section>
  );
}

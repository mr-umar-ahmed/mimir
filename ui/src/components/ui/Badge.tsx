import type { ReactNode } from "react";

type BadgeTone = "neutral" | "ok" | "warn" | "danger";

const TONE_CLASSES: Record<BadgeTone, string> = {
  neutral: "border-[#27272A] bg-[#18181C] text-[#E4E4E7]",
  ok: "border-[#10B981]/35 bg-[#10B981]/10 text-[#6EE7B7]",
  warn: "border-[#F59E0B]/35 bg-[#F59E0B]/10 text-[#FCD34D]",
  danger: "border-[#EF4444]/35 bg-[#EF4444]/10 text-[#FCA5A5]",
};

export function phaseTone(phase: string): BadgeTone {
  if (phase === "DEPLOYED") return "ok";
  if (phase === "SPEC_REVIEW" || phase === "SECURITY_REVIEW" || phase === "DEPLOY_REVIEW") {
    return "warn";
  }
  if (phase === "NEEDS_HUMAN_REVIEW" || phase === "FAILED" || phase === "REJECTED") {
    return "danger";
  }
  return "neutral";
}

interface BadgeProps {
  tone?: BadgeTone;
  children: ReactNode;
  className?: string;
}

export function Badge({ tone = "neutral", children, className = "" }: BadgeProps) {
  return (
    <span
      className={`inline-flex items-center rounded-sm border px-1.5 py-0.5 text-[11px] font-medium leading-none tracking-tight tabular-nums ${TONE_CLASSES[tone]} ${className}`}
    >
      {children}
    </span>
  );
}

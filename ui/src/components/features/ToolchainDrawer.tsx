import { Badge } from "../ui/Badge";
import type { HealthStatus } from "../../types/mimir";

interface ToolchainDrawerProps {
  open: boolean;
  health: HealthStatus | null;
}

export function ToolchainDrawer({ open, health }: ToolchainDrawerProps) {
  if (!open) return null;

  const coreTools = [
    { name: "Ollama", ok: Boolean(health?.ollama_reachable), detail: health?.ollama_models.join(", ") || "offline" },
    { name: "OpenCode", ok: Boolean(health?.opencode && health.opencode !== "missing"), detail: health?.opencode || "unknown" },
    { name: "Semgrep", ok: Boolean(health?.semgrep && health.semgrep !== "missing"), detail: health?.semgrep || "unknown" },
    { name: "Netlify", ok: Boolean(health?.netlify_available), detail: health?.netlify || "optional fallback" },
    { name: "Vercel", ok: Boolean(health?.vercel && health.vercel !== "missing"), detail: health?.vercel || "optional" },
  ];

  const optionalTools = health?.optional_tools ?? [];

  return (
    <section
      aria-label="Local toolchain status"
      className="border-b border-[#26262C] bg-[#141418] px-4 py-3 text-xs"
    >
      <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:gap-8">
        <div className="min-w-0 flex-1">
          <p className="font-medium text-[#E4E4E7]">Default local path (zero Docker)</p>
          <div className="mt-2 flex flex-wrap gap-2">
            {coreTools.map((tool) => (
              <div
                key={tool.name}
                title={tool.detail}
                className="inline-flex items-center gap-1.5 rounded-sm border border-[#26262C] bg-[#18181C] px-2 py-1"
              >
                <span className="font-mono text-[11px] text-[#F4F4F5]">{tool.name}</span>
                <Badge tone={tool.ok ? "ok" : "neutral"}>{tool.ok ? "ready" : "off"}</Badge>
              </div>
            ))}
          </div>
        </div>

        <div className="min-w-0 flex-1">
          <p className="font-medium text-[#E4E4E7]">Optional Phase 2/3 hooks</p>
          {optionalTools.length === 0 ? (
            <p className="mt-2 text-[11px] text-[#71717A]">
              Connect to the local FastAPI server to inspect optional CLI/Docker tools.
            </p>
          ) : (
            <div className="mt-2 flex flex-wrap gap-2">
              {optionalTools.map((tool) => (
                <div
                  key={tool.name}
                  title={tool.note}
                  className="inline-flex items-center gap-1.5 rounded-sm border border-[#26262C] bg-[#111114] px-2 py-1"
                >
                  <span className="font-mono text-[11px] text-[#E4E4E7]">{tool.name}</span>
                  <Badge tone={tool.available ? "ok" : "neutral"}>
                    {tool.available ? tool.mode : "not installed"}
                  </Badge>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </section>
  );
}

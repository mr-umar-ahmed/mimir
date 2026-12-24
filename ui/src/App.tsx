import { useState } from "react";
import { Code2, KeyRound, Plus, RefreshCw, Wrench } from "lucide-react";
import { Badge } from "./components/ui/Badge";
import { Button } from "./components/ui/Button";
import { ArtifactTabs } from "./components/features/ArtifactTabs";
import { EtaBadge } from "./components/features/EtaBadge";
import { HandoffPanel } from "./components/features/HandoffPanel";
import { NewRunModal } from "./components/features/NewRunModal";
import { PipelineStepper } from "./components/features/PipelineStepper";
import { RunsSidebar } from "./components/features/RunsSidebar";
import { SatisfactionBanner } from "./components/features/SatisfactionBanner";
import { StudioIdeView } from "./components/features/StudioIdeView";
import { ToolchainDrawer } from "./components/features/ToolchainDrawer";
import { UpgradeUiCard } from "./components/features/UpgradeUiCard";
import { UpgradeUiModal } from "./components/features/UpgradeUiModal";
import { useMimirDashboard } from "./hooks/useMimirDashboard";
import { formatComplexityLabel } from "./types/mimir";

export function App() {
  const vm = useMimirDashboard();
  const [modalOpen, setModalOpen] = useState(false);
  const [tokenOpen, setTokenOpen] = useState(false);
  const [toolchainOpen, setToolchainOpen] = useState(false);
  const [upgradeOpen, setUpgradeOpen] = useState(false);
  const [viewMode, setViewMode] = useState<"pipeline" | "studio">("pipeline");

  return (
    <div className="flex min-h-screen flex-col bg-[#09090B] text-[#F4F4F5]">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[#26262C] bg-[#111114] px-4 py-3">
        <div className="flex items-center gap-3">
          <span className="font-mono text-sm font-semibold tracking-tight text-[#F4F4F5]">
            Mimir
          </span>
          <Badge tone={vm.health ? "ok" : "danger"}>
            {vm.health
              ? vm.health.ollama_reachable
                ? `Ollama online (${vm.health.ollama_models.length})`
                : "API online, Ollama offline"
              : "API offline"}
          </Badge>
        </div>

        <div className="flex items-center gap-2">
          <Button variant="ghost" onClick={() => setToolchainOpen((v) => !v)}>
            <Wrench className="h-3.5 w-3.5" />
            <span>Toolchain</span>
          </Button>
          <Button variant="ghost" onClick={() => setTokenOpen((v) => !v)}>
            <KeyRound className="h-3.5 w-3.5" />
            <span>{vm.token ? "Token set" : "API token"}</span>
          </Button>
          <Button variant="secondary" onClick={() => void vm.refreshAll()} aria-label="Refresh runs">
            <RefreshCw className="h-3.5 w-3.5" />
            <span>Refresh</span>
          </Button>
          <Button variant="primary" onClick={() => setModalOpen(true)}>
            <Plus className="h-3.5 w-3.5" />
            <span>New run</span>
          </Button>
        </div>
      </header>

      <ToolchainDrawer open={toolchainOpen} health={vm.health} />

      {tokenOpen && (
        <div className="flex flex-wrap items-center gap-2 border-b border-[#26262C] bg-[#141418] px-4 py-2 text-xs">
          <label htmlFor="api-token-input" className="text-[#9CA3AF]">
            Optional bearer token (session storage only):
          </label>
          <input
            id="api-token-input"
            type="password"
            value={vm.token}
            onChange={(e) => vm.setToken(e.target.value)}
            placeholder="Matches MIMIR_API_TOKEN"
            className="w-64 rounded-md border border-[#26262C] bg-[#18181C] px-2.5 py-1 font-mono text-xs text-[#F4F4F5]"
          />
        </div>
      )}

      {vm.error && (
        <div className="border-b border-[#EF4444]/35 bg-[#EF4444]/10 px-4 py-2 text-xs text-[#FCA5A5]">
          {vm.error}
        </div>
      )}
      {vm.notice && !vm.error && (
        <div className="border-b border-[#10B981]/30 bg-[#10B981]/10 px-4 py-2 text-xs text-[#6EE7B7]">
          {vm.notice}
        </div>
      )}

      <div className="flex min-h-0 flex-1 flex-col md:flex-row">
        <RunsSidebar
          runs={vm.runs}
          selectedRunId={vm.selectedRunId}
          loading={vm.loading}
          onSelect={(id) => {
            vm.setSelectedRunId(id);
            setViewMode("pipeline");
          }}
        />

        {vm.selectedRun && viewMode === "studio" ? (
          <StudioIdeView
            run={vm.selectedRun}
            token={vm.token}
            busyAction={vm.busyAction}
            overlayOpen={modalOpen}
            onBack={() => setViewMode("pipeline")}
            onIterate={vm.iterateRun}
          />
        ) : (
          <main className="flex min-w-0 flex-1 flex-col gap-4 overflow-y-auto p-4 md:p-6">
            {!vm.selectedRun ? (
              <div className="flex flex-1 flex-col items-start justify-center rounded-md border border-[#26262C] bg-[#111114] p-8">
                <h1 className="text-base font-semibold text-[#F4F4F5]">Operator workspace ready</h1>
                <p className="mt-2 max-w-md text-xs leading-relaxed text-[#9CA3AF]">
                  Start a run by pasting research or spec markdown. Mimir validates SPEC.md, routes complexity into PLAN.json, and pauses at human approval gates before coding, PR review, and deployment.
                </p>
                <Button variant="primary" className="mt-4" onClick={() => setModalOpen(true)}>
                  <Plus className="h-3.5 w-3.5" />
                  <span>Create run</span>
                </Button>
              </div>
            ) : (
              <>
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <h1 className="font-mono text-base font-semibold text-[#F4F4F5]">
                        {vm.selectedRun.run_id}
                      </h1>
                      <Badge>{formatComplexityLabel(vm.selectedRun.complexity)}</Badge>
                      {vm.selectedRun.stack && vm.selectedRun.stack !== "auto" && (
                        <Badge tone="neutral">{vm.selectedRun.stack}</Badge>
                      )}
                      <EtaBadge run={vm.selectedRun} />
                      {vm.selectedRun.current_progress && (
                        <Badge tone="neutral">{vm.selectedRun.current_progress}</Badge>
                      )}
                      {vm.selectedRun.allow_fallback_writes && (
                        <Badge tone="warn">fallback writes on</Badge>
                      )}
                      {vm.selectedRun.satisfied && (
                        <Badge tone="ok">finished</Badge>
                      )}
                    </div>
                    <p className="mt-1 text-xs text-[#9CA3AF]">
                      {vm.selectedRun.project_name}
                    </p>
                  </div>

                  <div className="flex flex-wrap items-center gap-3 text-xs text-[#9CA3AF] tabular-nums">
                    <span className="font-mono text-[#E4E4E7]">{vm.selectedRun.coder_model}</span>
                    <span>
                      code {vm.selectedRun.code_retries}/{vm.selectedRun.max_retries}
                    </span>
                    <span
                      title={
                        vm.selectedRun.build_retries > vm.selectedRun.max_retries
                          ? `${vm.selectedRun.build_retries} historical checks recorded`
                          : undefined
                      }
                    >
                      build {Math.min(vm.selectedRun.build_retries, vm.selectedRun.max_retries)}/{vm.selectedRun.max_retries}
                      {vm.selectedRun.build_retries > vm.selectedRun.max_retries ? "+" : ""}
                    </span>
                    <span>
                      sec {vm.selectedRun.security_retries}/{vm.selectedRun.max_retries}
                    </span>
                    <Button variant="secondary" onClick={() => setViewMode("studio")}>
                      <Code2 className="h-3.5 w-3.5" />
                      <span>Open Studio IDE</span>
                    </Button>
                  </div>
                </div>

                <SatisfactionBanner
                  run={vm.selectedRun}
                  busy={vm.busyAction !== null}
                  onFinish={() => void vm.markSatisfied(vm.selectedRun!.run_id, true)}
                  onOpenStudio={() => setViewMode("studio")}
                />

                <UpgradeUiCard
                  run={vm.selectedRun}
                  busy={vm.busyAction !== null}
                  onUpgrade={() => setUpgradeOpen(true)}
                  onDismiss={() =>
                    void vm.upgradeUI(vm.selectedRun!.run_id, {
                      accept: false,
                      style_source: "auto",
                    })
                  }
                />

                {vm.selectedRun.model_warning && (
                  <div className="rounded-md border border-[#F59E0B]/40 bg-[#F59E0B]/10 px-4 py-2.5 text-xs text-[#FCD34D]">
                    {vm.selectedRun.model_warning}
                  </div>
                )}

                {vm.selectedRun.backend_hosting === "local_only" &&
                  (vm.selectedRun.local_commands?.length ?? 0) > 0 && (
                    <section className="rounded-md border border-[#F59E0B]/35 bg-[#111114] px-4 py-3 text-xs">
                      <p className="font-medium text-[#FCD34D]">
                        Backend is local-only (static hosting serves frontend preview only)
                      </p>
                      <ul className="mt-2 space-y-1 font-mono text-[#E4E4E7]">
                        {vm.selectedRun.local_commands!.map((cmd) => (
                          <li key={cmd} className="rounded-sm border border-[#26262C] bg-[#18181C] px-2.5 py-1.5">
                            {cmd}
                          </li>
                        ))}
                      </ul>
                    </section>
                  )}

                <PipelineStepper
                  run={vm.selectedRun}
                  busyAction={vm.busyAction}
                  onDecideGate={(id, gate, approved, notes) =>
                    void vm.decideGate(id, gate, approved, notes)
                  }
                  onAdvance={(id) => void vm.advanceRun(id)}
                />

                <ArtifactTabs
                  run={vm.selectedRun}
                  activeTab={vm.activeTab}
                  artifactCache={vm.artifactCache}
                  logs={vm.logs}
                  onTabChange={vm.setActiveTab}
                />

                <HandoffPanel
                  commands={vm.selectedRun.handoff_commands}
                  worktreePath={vm.selectedRun.worktree_path}
                />
              </>
            )}
          </main>
        )}
      </div>

      <NewRunModal
        open={modalOpen}
        busy={vm.busyAction === "create"}
        availableModels={vm.health?.ollama_models ?? []}
        onClose={() => setModalOpen(false)}
        onSubmit={vm.createRun}
      />

      {vm.selectedRun && (
        <UpgradeUiModal
          open={upgradeOpen}
          busy={vm.busyAction === "upgrade_ui"}
          runId={vm.selectedRun.run_id}
          onClose={() => setUpgradeOpen(false)}
          onSubmit={async (payload) => {
            const updated = await vm.upgradeUI(vm.selectedRun!.run_id, payload);
            return Boolean(updated);
          }}
        />
      )}
    </div>
  );
}
export default App;

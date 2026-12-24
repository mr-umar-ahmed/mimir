import { useCallback, useEffect, useState } from "react";
import { mimirApi } from "../services/api";
import type {
  ArtifactKey,
  ArtifactPayload,
  CreateRunPayload,
  GateName,
  HealthStatus,
  IteratePreset,
  RunLogEntry,
  RunSummary,
  UpgradeUIPayload,
} from "../types/mimir";

const TOKEN_STORAGE_KEY = "mimir_api_token";

export function useMimirDashboard() {
  const [token, setTokenState] = useState<string>(() => {
    try {
      return window.sessionStorage.getItem(TOKEN_STORAGE_KEY) || "";
    } catch {
      return "";
    }
  });
  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [logs, setLogs] = useState<RunLogEntry[]>([]);
  const [activeTab, setActiveTab] = useState<ArtifactKey | "logs">("spec");
  const [artifactCache, setArtifactCache] = useState<Partial<Record<ArtifactKey, ArtifactPayload>>>({});
  const [loading, setLoading] = useState(true);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const setToken = useCallback((next: string) => {
    setTokenState(next);
    try {
      if (next.trim()) {
        window.sessionStorage.setItem(TOKEN_STORAGE_KEY, next.trim());
      } else {
        window.sessionStorage.removeItem(TOKEN_STORAGE_KEY);
      }
    } catch {
      // Ignore storage access failures.
    }
  }, []);

  const refreshAll = useCallback(async () => {
    try {
      const [h, list] = await Promise.all([
        mimirApi.health(),
        mimirApi.listRuns(token),
      ]);
      setHealth(h);
      setRuns(list);
      setSelectedRunId((prev) => {
        if (prev && list.some((r) => r.run_id === prev)) return prev;
        return list[0]?.run_id ?? null;
      });
      setError(null);
    } catch (err) {
      const message = err instanceof Error ? err.message : "Could not reach Mimir API.";
      setHealth(null);
      setError(
        message.includes("Failed to fetch")
          ? `Backend offline at ${mimirApi.baseUrl}. Start uvicorn orchestrator.main:app --host 127.0.0.1 --port 8787.`
          : message,
      );
    } finally {
      setLoading(false);
    }
  }, [token]);

  useEffect(() => {
    void refreshAll();
    const id = window.setInterval(() => {
      void refreshAll();
    }, 5000);
    return () => window.clearInterval(id);
  }, [refreshAll]);

  const selectedRun = runs.find((r) => r.run_id === selectedRunId) ?? null;

  useEffect(() => {
    setArtifactCache({});
    if (!selectedRunId) {
      setLogs([]);
      return;
    }
    let cancelled = false;
    void mimirApi
      .getLogs(selectedRunId, token)
      .then((rows) => {
        if (!cancelled) setLogs(rows);
      })
      .catch(() => {
        if (!cancelled) setLogs([]);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedRunId, selectedRun?.phase, token]);

  useEffect(() => {
    if (!selectedRun || activeTab === "logs") return;
    if (!selectedRun.artifacts[activeTab]) return;
    let cancelled = false;
    void mimirApi
      .getArtifact(selectedRun.run_id, activeTab, token)
      .then((payload) => {
        if (!cancelled) {
          setArtifactCache((prev) => ({ ...prev, [activeTab]: payload }));
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Failed to load artifact.");
        }
      });
    return () => {
      cancelled = true;
    };
  }, [selectedRun, activeTab, token]);

  const createRun = useCallback(
    async (payload: CreateRunPayload) => {
      setBusyAction("create");
      setError(null);
      setNotice(null);
      try {
        const created = await mimirApi.createRun(payload, token);
        setRuns((prev) => [created, ...prev.filter((r) => r.run_id !== created.run_id)]);
        setSelectedRunId(created.run_id);
        setActiveTab("spec");
        setNotice(`Created ${created.run_id} and paused at SPEC_REVIEW.`);
        return true;
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to create run.");
        return false;
      } finally {
        setBusyAction(null);
      }
    },
    [token],
  );

  const decideGate = useCallback(
    async (runId: string, gate: GateName, approved: boolean, notes: string) => {
      setBusyAction(approved ? "approve" : "reject");
      setError(null);
      setNotice(null);
      try {
        const updated = await mimirApi.approveGate(runId, gate, approved, notes, token);
        setRuns((prev) => prev.map((r) => (r.run_id === updated.run_id ? updated : r)));
        setArtifactCache({});
        setNotice(
          approved
            ? `Approved ${gate}. Run is now at ${updated.phase}.`
            : `Rejected ${gate}. Run halted at ${updated.phase}.`,
        );
      } catch (err) {
        setError(err instanceof Error ? err.message : "Gate decision failed.");
      } finally {
        setBusyAction(null);
      }
    },
    [token],
  );

  const advanceRun = useCallback(
    async (runId: string) => {
      setBusyAction("advance");
      setError(null);
      setNotice(null);
      try {
        const updated = await mimirApi.advanceRun(runId, token);
        setRuns((prev) => prev.map((r) => (r.run_id === updated.run_id ? updated : r)));
        setArtifactCache({});
        setNotice(`Advanced ${updated.run_id} to ${updated.phase}.`);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Advance failed.");
      } finally {
        setBusyAction(null);
      }
    },
    [token],
  );

  const iterateRun = useCallback(
    async (runId: string, preset: IteratePreset, instructions = "") => {
      setBusyAction(`iterate:${preset}`);
      setError(null);
      setNotice(null);
      try {
        const updated = await mimirApi.iterateRun(runId, preset, instructions, token);
        setRuns((prev) => prev.map((r) => (r.run_id === updated.run_id ? updated : r)));
        setArtifactCache({});
        setNotice(
          updated.deploy_url && updated.phase === "DEPLOYED"
            ? `Iteration ${updated.iteration_count} deployed to ${updated.deploy_url}.`
            : `Iteration ${updated.iteration_count} finished at ${updated.phase}.`,
        );
        return updated;
      } catch (err) {
        setError(err instanceof Error ? err.message : "Iteration failed.");
        return null;
      } finally {
        setBusyAction(null);
      }
    },
    [token],
  );

  const markSatisfied = useCallback(
    async (runId: string, satisfied: boolean) => {
      setBusyAction("satisfy");
      setError(null);
      try {
        const updated = await mimirApi.markSatisfied(runId, satisfied, token);
        setRuns((prev) => prev.map((r) => (r.run_id === updated.run_id ? updated : r)));
        setNotice(satisfied ? `Marked ${runId} as finished.` : `Reopened ${runId} for edits.`);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Could not update satisfaction state.");
      } finally {
        setBusyAction(null);
      }
    },
    [token],
  );

  const upgradeUI = useCallback(
    async (runId: string, payload: UpgradeUIPayload) => {
      setBusyAction(payload.accept ? "upgrade_ui" : "dismiss_ui");
      setError(null);
      setNotice(null);
      try {
        const updated = await mimirApi.upgradeUI(runId, payload, token);
        setRuns((prev) => prev.map((r) => (r.run_id === updated.run_id ? updated : r)));
        setArtifactCache({});
        if (!payload.accept) {
          setNotice(`Kept existing UI for ${runId}.`);
        } else if (updated.phase === "DEPLOYED" && updated.deploy_url) {
          setNotice(`UI upgraded and deployed to ${updated.deploy_url}.`);
        } else {
          setNotice(`UI upgrade finished at ${updated.phase}.`);
        }
        return updated;
      } catch (err) {
        setError(err instanceof Error ? err.message : "UI upgrade failed.");
        return null;
      } finally {
        setBusyAction(null);
      }
    },
    [token],
  );

  return {
    token,
    setToken,
    health,
    runs,
    selectedRun,
    selectedRunId,
    setSelectedRunId,
    logs,
    activeTab,
    setActiveTab,
    artifactCache,
    loading,
    busyAction,
    error,
    notice,
    refreshAll,
    createRun,
    decideGate,
    advanceRun,
    iterateRun,
    markSatisfied,
    upgradeUI,
  };
}

import { spawn, spawnSync, type ChildProcess } from "node:child_process";
import { BACKEND_BASE_URL, buildBackendSpawnSpec } from "./security";

export interface BackendRuntimeStatus {
  reachable: boolean;
  managedByDesktop: boolean;
  url: string;
  pid: number | null;
}

export class BackendManager {
  private child: ChildProcess | null = null;
  private managedByDesktop = false;

  async isHealthy(timeoutMs = 1200): Promise<boolean> {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const resp = await fetch(`${BACKEND_BASE_URL}/health`, {
        method: "GET",
        signal: controller.signal,
      });
      return resp.ok;
    } catch {
      return false;
    } finally {
      clearTimeout(timer);
    }
  }

  async ensureRunning(mimirRoot: string): Promise<BackendRuntimeStatus> {
    if (await this.isHealthy()) {
      return {
        reachable: true,
        managedByDesktop: this.managedByDesktop,
        url: BACKEND_BASE_URL,
        pid: this.child?.pid ?? null,
      };
    }

    if (process.env.MIMIR_AUTO_START_BACKEND === "0") {
      return {
        reachable: false,
        managedByDesktop: false,
        url: BACKEND_BASE_URL,
        pid: null,
      };
    }

    const spec = buildBackendSpawnSpec(mimirRoot);
    const proc = spawn(spec.exe, spec.args, {
      cwd: spec.cwd,
      env: spec.env,
      shell: false,
      stdio: "ignore",
      windowsHide: true,
    });
    this.child = proc;
    this.managedByDesktop = true;

    proc.once("exit", () => {
      if (this.child === proc) {
        this.child = null;
        this.managedByDesktop = false;
      }
    });

    let reachable = false;
    for (let i = 0; i < 20; i += 1) {
      if (await this.isHealthy(600)) {
        reachable = true;
        break;
      }
      if (!this.child) break;
      await new Promise((resolve) => setTimeout(resolve, 400));
    }

    return {
      reachable,
      managedByDesktop: this.managedByDesktop,
      url: BACKEND_BASE_URL,
      pid: this.child?.pid ?? null,
    };
  }

  async getStatus(): Promise<BackendRuntimeStatus> {
    const reachable = await this.isHealthy();
    return {
      reachable,
      managedByDesktop: this.managedByDesktop,
      url: BACKEND_BASE_URL,
      pid: this.child?.pid ?? null,
    };
  }

  stopOwnedBackend(): void {
    const proc = this.child;
    if (!proc || !this.managedByDesktop || typeof proc.pid !== "number") {
      return;
    }
    const pid = proc.pid;
    this.child = null;
    this.managedByDesktop = false;

    if (process.platform === "win32") {
      spawnSync("taskkill", ["/T", "/F", "/PID", String(pid)], {
        shell: false,
        stdio: "ignore",
        windowsHide: true,
      });
    } else {
      try {
        proc.kill("SIGTERM");
      } catch {
        // Process already exited.
      }
    }
  }
}

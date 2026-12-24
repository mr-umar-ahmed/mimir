import { BrowserWindow, WebContentsView, session } from "electron";
import {
  AI_BROWSER_PARTITION,
  ALLOWED_BOOKMARKS,
  sanitizeBounds,
  validateAiBrowserUrl,
  type RectBounds,
} from "./security";

export interface AiBrowserState {
  visible: boolean;
  url: string;
  canGoBack: boolean;
  canGoForward: boolean;
  loading: boolean;
  error: string | null;
}

export class AiBrowserController {
  private readonly hostWindow: BrowserWindow;
  private view: WebContentsView | null = null;
  private visible = false;
  private lastError: string | null = null;

  constructor(hostWindow: BrowserWindow) {
    this.hostWindow = hostWindow;
    this.hostWindow.on("closed", () => {
      this.destroy();
    });
  }

  private ensureView(): WebContentsView {
    if (this.view) return this.view;

    const aiSession = session.fromPartition(AI_BROWSER_PARTITION);
    aiSession.setPermissionRequestHandler((_wc, _permission, callback) => {
      callback(false);
    });

    const view = new WebContentsView({
      webPreferences: {
        partition: AI_BROWSER_PARTITION,
        contextIsolation: true,
        nodeIntegration: false,
        sandbox: true,
        plugins: false,
      },
    });

    const wc = view.webContents;
    wc.setWindowOpenHandler(({ url }) => {
      const check = validateAiBrowserUrl(url);
      if (check.ok) {
        void wc.loadURL(check.url);
      }
      return { action: "deny" };
    });

    wc.on("will-navigate", (event, targetUrl) => {
      const check = validateAiBrowserUrl(targetUrl);
      if (!check.ok) {
        event.preventDefault();
        this.lastError = check.error;
        this.emitState();
      }
    });

    wc.on("will-redirect", (event, targetUrl) => {
      const check = validateAiBrowserUrl(targetUrl);
      if (!check.ok) {
        event.preventDefault();
        this.lastError = check.error;
        this.emitState();
      }
    });

    wc.on("did-start-loading", () => this.emitState());
    wc.on("did-stop-loading", () => this.emitState());
    wc.on("did-navigate", () => {
      this.lastError = null;
      this.emitState();
    });
    wc.on("did-navigate-in-page", () => this.emitState());
    wc.on("did-fail-load", (_e, _code, desc, validatedUrl, isMainFrame) => {
      if (isMainFrame && validatedUrl) {
        this.lastError = desc || "Failed to load page.";
        this.emitState();
      }
    });

    this.view = view;
    void wc.loadURL(ALLOWED_BOOKMARKS.gemini);
    return view;
  }

  getState(): AiBrowserState {
    if (!this.view) {
      return {
        visible: false,
        url: ALLOWED_BOOKMARKS.gemini,
        canGoBack: false,
        canGoForward: false,
        loading: false,
        error: this.lastError,
      };
    }
    const wc = this.view.webContents;
    return {
      visible: this.visible,
      url: wc.getURL() || ALLOWED_BOOKMARKS.gemini,
      canGoBack: wc.navigationHistory.canGoBack(),
      canGoForward: wc.navigationHistory.canGoForward(),
      loading: wc.isLoading(),
      error: this.lastError,
    };
  }

  private emitState(): void {
    if (this.hostWindow.isDestroyed()) return;
    this.hostWindow.webContents.send("mimir:ai-browser:state", this.getState());
  }

  show(rawBounds: unknown): AiBrowserState {
    const bounds: RectBounds | null = sanitizeBounds(rawBounds);
    if (!bounds) {
      return this.hide();
    }
    const view = this.ensureView();
    if (!this.visible) {
      this.hostWindow.contentView.addChildView(view);
      this.visible = true;
    }
    view.setBounds(bounds);
    this.emitState();
    return this.getState();
  }

  hide(): AiBrowserState {
    if (this.view && this.visible && !this.hostWindow.isDestroyed()) {
      this.hostWindow.contentView.removeChildView(this.view);
    }
    this.visible = false;
    this.emitState();
    return this.getState();
  }

  async navigate(rawUrl: string): Promise<{ ok: boolean; error?: string; state: AiBrowserState }> {
    const check = validateAiBrowserUrl(rawUrl);
    if (!check.ok) {
      this.lastError = check.error;
      this.emitState();
      return { ok: false, error: check.error, state: this.getState() };
    }
    const view = this.ensureView();
    this.lastError = null;
    await view.webContents.loadURL(check.url);
    this.emitState();
    return { ok: true, state: this.getState() };
  }

  goBack(): AiBrowserState {
    if (this.view && this.view.webContents.navigationHistory.canGoBack()) {
      this.view.webContents.navigationHistory.goBack();
    }
    return this.getState();
  }

  goForward(): AiBrowserState {
    if (this.view && this.view.webContents.navigationHistory.canGoForward()) {
      this.view.webContents.navigationHistory.goForward();
    }
    return this.getState();
  }

  reload(): AiBrowserState {
    if (this.view) {
      this.view.webContents.reload();
    }
    return this.getState();
  }

  destroy(): void {
    if (!this.view) return;
    try {
      if (this.visible && !this.hostWindow.isDestroyed()) {
        this.hostWindow.contentView.removeChildView(this.view);
      }
      this.view.webContents.close();
    } catch {
      // Window or WebContents already disposed.
    }
    this.view = null;
    this.visible = false;
  }
}

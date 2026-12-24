import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { BrowserWindow, app, ipcMain, shell } from "electron";
import { AiBrowserController } from "./aiBrowser";
import { BackendManager } from "./backend";
import {
  ALLOWED_APP_ORIGINS,
  DEV_UI_URL,
  PROD_UI_PORT,
  PROD_UI_URL,
  isAllowedAppOrigin,
  resolveStaticDistFile,
  validateAiBrowserUrl,
} from "./security";

const MIME_TYPES: Record<string, string> = {
  ".html": "text/html; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".ico": "image/x-icon",
  ".woff2": "font/woff2",
};

const backendManager = new BackendManager();
let staticServer: http.Server | null = null;
let mainWindow: BrowserWindow | null = null;
let aiBrowser: AiBrowserController | null = null;

function startStaticServer(distDir: string): Promise<http.Server> {
  return new Promise((resolve, reject) => {
    const server = http.createServer((req, res) => {
      const reqUrl = req.url || "/";
      let filePath = resolveStaticDistFile(distDir, reqUrl);
      if (
        !filePath &&
        reqUrl.startsWith("/") &&
        !reqUrl.includes("..") &&
        !path.extname(reqUrl.split("?")[0])
      ) {
        filePath = resolveStaticDistFile(distDir, "/index.html");
      }
      if (!filePath) {
        res.writeHead(404, { "Content-Type": "text/plain; charset=utf-8" });
        res.end("Not found");
        return;
      }
      const ext = path.extname(filePath).toLowerCase();
      res.writeHead(200, {
        "Content-Type": MIME_TYPES[ext] || "application/octet-stream",
        "X-Content-Type-Options": "nosniff",
      });
      fs.createReadStream(filePath).pipe(res);
    });
    server.on("error", reject);
    server.listen(PROD_UI_PORT, "127.0.0.1", () => resolve(server));
  });
}

function registerIpcHandlers(): void {
  ipcMain.handle("mimir:backend:status", () => backendManager.getStatus());
  ipcMain.handle("mimir:ai-browser:show", (_event, bounds: unknown) => {
    return aiBrowser ? aiBrowser.show(bounds) : null;
  });
  ipcMain.handle("mimir:ai-browser:hide", () => {
    return aiBrowser ? aiBrowser.hide() : null;
  });
  ipcMain.handle("mimir:ai-browser:navigate", (_event, rawUrl: string) => {
    if (!aiBrowser) return { ok: false, error: "AI browser unavailable." };
    return aiBrowser.navigate(String(rawUrl ?? ""));
  });
  ipcMain.handle("mimir:ai-browser:back", () => (aiBrowser ? aiBrowser.goBack() : null));
  ipcMain.handle("mimir:ai-browser:forward", () => (aiBrowser ? aiBrowser.goForward() : null));
  ipcMain.handle("mimir:ai-browser:reload", () => (aiBrowser ? aiBrowser.reload() : null));
  ipcMain.handle("mimir:ai-browser:get-state", () => (aiBrowser ? aiBrowser.getState() : null));
}

async function createMainWindow(): Promise<void> {
  const mimirRoot = path.resolve(__dirname, "..", "..");
  await backendManager.ensureRunning(mimirRoot);

  let targetUrl = DEV_UI_URL;
  if (process.env.MIMIR_DEV !== "1") {
    const uiDistDir = path.join(mimirRoot, "ui", "dist");
    if (fs.existsSync(path.join(uiDistDir, "index.html"))) {
      staticServer = await startStaticServer(uiDistDir);
      targetUrl = PROD_UI_URL;
    }
  }

  mainWindow = new BrowserWindow({
    width: 1440,
    height: 920,
    minWidth: 1024,
    minHeight: 680,
    backgroundColor: "#09090B",
    autoHideMenuBar: true,
    title: "Mimir",
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      preload: path.join(__dirname, "preload.js"),
    },
  });

  mainWindow.webContents.on("will-navigate", (event, url) => {
    if (!isAllowedAppOrigin(url, ALLOWED_APP_ORIGINS)) {
      event.preventDefault();
    }
  });

  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    const check = validateAiBrowserUrl(url);
    if (check.ok) {
      void shell.openExternal(check.url);
    }
    return { action: "deny" };
  });

  aiBrowser = new AiBrowserController(mainWindow);
  mainWindow.on("closed", () => {
    aiBrowser?.destroy();
    aiBrowser = null;
    mainWindow = null;
  });

  await mainWindow.loadURL(targetUrl);
}

app.whenReady().then(async () => {
  registerIpcHandlers();
  await createMainWindow();
  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      void createMainWindow();
    }
  });
});

app.on("before-quit", () => {
  aiBrowser?.destroy();
  if (staticServer) {
    staticServer.close();
    staticServer = null;
  }
  backendManager.stopOwnedBackend();
});

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") {
    app.quit();
  }
});

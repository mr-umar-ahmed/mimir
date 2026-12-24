import { contextBridge, ipcRenderer } from "electron";

interface RectBounds {
  x: number;
  y: number;
  width: number;
  height: number;
}

interface AiBrowserState {
  visible: boolean;
  url: string;
  canGoBack: boolean;
  canGoForward: boolean;
  loading: boolean;
  error: string | null;
}

contextBridge.exposeInMainWorld("mimirDesktop", {
  isElectron: true,
  partition: "persist:mimir-ai-browser",
  getBackendStatus: () => ipcRenderer.invoke("mimir:backend:status"),
  showBrowser: (bounds: RectBounds) => ipcRenderer.invoke("mimir:ai-browser:show", bounds),
  hideBrowser: () => ipcRenderer.invoke("mimir:ai-browser:hide"),
  navigate: (url: string) => ipcRenderer.invoke("mimir:ai-browser:navigate", url),
  goBack: () => ipcRenderer.invoke("mimir:ai-browser:back"),
  goForward: () => ipcRenderer.invoke("mimir:ai-browser:forward"),
  reload: () => ipcRenderer.invoke("mimir:ai-browser:reload"),
  getState: () => ipcRenderer.invoke("mimir:ai-browser:get-state"),
  onStateChange: (listener: (state: AiBrowserState) => void) => {
    const handler = (_event: Electron.IpcRendererEvent, state: AiBrowserState) => {
      listener(state);
    };
    ipcRenderer.on("mimir:ai-browser:state", handler);
    return () => {
      ipcRenderer.removeListener("mimir:ai-browser:state", handler);
    };
  },
});

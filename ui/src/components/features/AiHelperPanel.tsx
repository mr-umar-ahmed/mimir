import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";
import {
  ArrowLeft,
  ArrowRight,
  ExternalLink,
  Globe,
  RotateCw,
  Send,
  Sparkles,
} from "lucide-react";
import { mimirApi } from "../../services/api";
import type { AiBrowserState, HelperChatMessage, RunSummary } from "../../types/mimir";
import { Button } from "../ui/Button";

interface AiHelperPanelProps {
  run: RunSummary;
  token: string;
  suspended?: boolean;
}

const BOOKMARKS = [
  { label: "Gemini", url: "https://gemini.google.com/app" },
  { label: "ChatGPT", url: "https://chatgpt.com/" },
  { label: "Claude", url: "https://claude.ai/" },
] as const;

export function AiHelperPanel({ run, token, suspended = false }: AiHelperPanelProps) {
  const desktop =
    typeof window !== "undefined" && window.mimirDesktop?.isElectron
      ? window.mimirDesktop
      : null;

  const [tab, setTab] = useState<"ollama" | "browser">("ollama");
  const [messages, setMessages] = useState<HelperChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [chatError, setChatError] = useState<string | null>(null);

  const [urlInput, setUrlInput] = useState<string>(BOOKMARKS[0].url);
  const [browserState, setBrowserState] = useState<AiBrowserState | null>(null);
  const [browserError, setBrowserError] = useState<string | null>(null);
  const slotRef = useRef<HTMLDivElement | null>(null);

  const syncBounds = useCallback(() => {
    if (!desktop || tab !== "browser" || suspended || !slotRef.current) return;
    const rect = slotRef.current.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) {
      void desktop.hideBrowser();
      return;
    }
    void desktop.showBrowser({
      x: rect.left,
      y: rect.top,
      width: rect.width,
      height: rect.height,
    });
  }, [desktop, tab, suspended]);

  useEffect(() => {
    if (!desktop) return;
    const unsubscribe = desktop.onStateChange((state) => {
      setBrowserState(state);
      if (state.url) setUrlInput(state.url);
      if (state.error) setBrowserError(state.error);
    });
    return () => {
      unsubscribe();
      void desktop.hideBrowser();
    };
  }, [desktop]);

  useEffect(() => {
    if (!desktop) return;
    if (tab !== "browser" || suspended) {
      void desktop.hideBrowser();
      return;
    }
    syncBounds();
    const slot = slotRef.current;
    const observer = slot ? new ResizeObserver(() => syncBounds()) : null;
    if (slot && observer) observer.observe(slot);
    const onResize = () => syncBounds();
    window.addEventListener("resize", onResize);
    window.addEventListener("scroll", onResize, true);
    return () => {
      observer?.disconnect();
      window.removeEventListener("resize", onResize);
      window.removeEventListener("scroll", onResize, true);
      void desktop.hideBrowser();
    };
  }, [desktop, tab, suspended, syncBounds]);

  async function handleSend(e: FormEvent) {
    e.preventDefault();
    const text = input.trim();
    if (!text || sending) return;
    setSending(true);
    setChatError(null);
    setMessages((prev) => [...prev, { role: "user", content: text }]);
    setInput("");
    try {
      const res = await mimirApi.helperChat(run.run_id, text, run.router_model, token);
      setMessages((prev) => [...prev, { role: "assistant", content: res.reply }]);
    } catch (err) {
      setChatError(err instanceof Error ? err.message : "Local helper request failed.");
    } finally {
      setSending(false);
    }
  }

  async function navigateTo(rawUrl: string) {
    if (!desktop) return;
    const trimmed = rawUrl.trim();
    if (!trimmed.startsWith("https://")) {
      setBrowserError("Only https:// URLs are allowed in the AI mini-browser.");
      return;
    }
    setBrowserError(null);
    setUrlInput(trimmed);
    const res = await desktop.navigate(trimmed);
    if (!res.ok) {
      setBrowserError(res.error || "Navigation blocked.");
    }
  }

  function openGeminiPopup() {
    window.open(
      "https://gemini.google.com/app",
      "mimir-gemini-helper",
      "noopener,noreferrer,width=1024,height=760",
    );
  }

  return (
    <aside className="flex w-full shrink-0 flex-col border-t border-[#26262C] bg-[#111114] lg:w-96 lg:border-l lg:border-t-0">
      <div className="flex items-center justify-between border-b border-[#26262C] px-3 py-2">
        <div className="flex items-center gap-1.5 text-xs font-medium text-[#F4F4F5]">
          {tab === "browser" ? (
            <Globe className="h-3.5 w-3.5 text-[#9CA3AF]" />
          ) : (
            <Sparkles className="h-3.5 w-3.5 text-[#9CA3AF]" />
          )}
          <span>AI helper</span>
        </div>
        {desktop ? (
          <div className="flex items-center rounded-md border border-[#26262C] bg-[#0C0C0F] p-0.5 text-[11px]">
            <button
              type="button"
              onClick={() => setTab("ollama")}
              className={`rounded-sm px-2 py-0.5 cursor-pointer ${
                tab === "ollama" ? "bg-[#18181C] text-[#F4F4F5]" : "text-[#9CA3AF] hover:text-[#F4F4F5]"
              }`}
            >
              Ollama
            </button>
            <button
              type="button"
              onClick={() => setTab("browser")}
              className={`rounded-sm px-2 py-0.5 cursor-pointer ${
                tab === "browser" ? "bg-[#18181C] text-[#F4F4F5]" : "text-[#9CA3AF] hover:text-[#F4F4F5]"
              }`}
            >
              Browser
            </button>
          </div>
        ) : (
          <span className="font-mono text-[11px] text-[#9CA3AF]">{run.router_model}</span>
        )}
      </div>

      {tab === "browser" && desktop ? (
        <div className="flex min-h-[420px] flex-1 flex-col">
          <div className="flex flex-wrap items-center gap-1.5 border-b border-[#26262C] px-3 py-2">
            {BOOKMARKS.map((bm) => (
              <button
                key={bm.label}
                type="button"
                onClick={() => void navigateTo(bm.url)}
                className="rounded-sm border border-[#26262C] bg-[#18181C] px-2 py-1 text-[11px] text-[#E4E4E7] hover:border-[#3F3F46] cursor-pointer"
              >
                {bm.label}
              </button>
            ))}
          </div>

          <form
            onSubmit={(e) => {
              e.preventDefault();
              void navigateTo(urlInput);
            }}
            className="flex items-center gap-1 border-b border-[#26262C] px-2 py-1.5"
          >
            <button
              type="button"
              disabled={!browserState?.canGoBack}
              onClick={() => void desktop.goBack()}
              className="rounded-sm p-1 text-[#9CA3AF] hover:bg-[#18181C] hover:text-[#F4F4F5] disabled:opacity-40 cursor-pointer"
              aria-label="Back"
            >
              <ArrowLeft className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              disabled={!browserState?.canGoForward}
              onClick={() => void desktop.goForward()}
              className="rounded-sm p-1 text-[#9CA3AF] hover:bg-[#18181C] hover:text-[#F4F4F5] disabled:opacity-40 cursor-pointer"
              aria-label="Forward"
            >
              <ArrowRight className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={() => void desktop.reload()}
              className="rounded-sm p-1 text-[#9CA3AF] hover:bg-[#18181C] hover:text-[#F4F4F5] cursor-pointer"
              aria-label="Reload"
            >
              <RotateCw className={`h-3.5 w-3.5 ${browserState?.loading ? "animate-spin" : ""}`} />
            </button>
            <input
              type="url"
              value={urlInput}
              onChange={(e) => setUrlInput(e.target.value)}
              placeholder="https://gemini.google.com/app"
              className="min-w-0 flex-1 rounded-sm border border-[#26262C] bg-[#18181C] px-2 py-1 font-mono text-[11px] text-[#F4F4F5] placeholder:text-[#71717A]"
            />
          </form>

          {browserError && (
            <div className="border-b border-[#EF4444]/35 bg-[#EF4444]/10 px-3 py-1.5 text-[11px] text-[#FCA5A5]">
              {browserError}
            </div>
          )}

          <div
            ref={slotRef}
            className="min-h-[300px] flex-1 bg-[#09090B]"
            aria-label="Embedded AI mini-browser viewport"
          />

          <div className="border-t border-[#26262C] px-3 py-2 text-[11px] leading-snug text-[#71717A]">
            Isolated session (<span className="font-mono text-[#9CA3AF]">{desktop.partition}</span>). Paste selection manually into the editor — no scraping or automation.
          </div>
        </div>
      ) : (
        <>
          {!desktop && (
            <div className="border-b border-[#26262C] p-3">
              <Button variant="secondary" className="w-full" onClick={openGeminiPopup}>
                <ExternalLink className="h-3.5 w-3.5" />
                <span>Open Gemini popup</span>
              </Button>
              <p className="mt-1.5 text-[11px] leading-snug text-[#71717A]">
                Open in Mimir Desktop (Electron) for the embedded isolated login browser.
              </p>
            </div>
          )}

          <div className="max-h-64 flex-1 space-y-2 overflow-y-auto p-3 lg:max-h-none">
            {messages.length === 0 ? (
              <p className="text-xs leading-relaxed text-[#9CA3AF]">
                Ask local Ollama for quick CSS, JS, or debugging advice without leaving Mimir Studio.
              </p>
            ) : (
              messages.map((m, i) => (
                <div
                  key={i}
                  className={`rounded-md border px-2.5 py-2 text-xs whitespace-pre-wrap break-words ${
                    m.role === "user"
                      ? "border-[#26262C] bg-[#18181C] text-[#F4F4F5]"
                      : "border-[#26262C] bg-[#0C0C0F] text-[#E4E4E7]"
                  }`}
                >
                  <span className="mb-1 block text-[10px] font-medium text-[#71717A]">
                    {m.role === "user" ? "You" : run.router_model}
                  </span>
                  {m.content}
                </div>
              ))
            )}
            {chatError && (
              <div className="rounded-sm border border-[#EF4444]/35 bg-[#EF4444]/10 px-2.5 py-1.5 text-[11px] text-[#FCA5A5]">
                {chatError}
              </div>
            )}
          </div>

          <form onSubmit={(e) => void handleSend(e)} className="flex gap-2 border-t border-[#26262C] p-3">
            <input
              type="text"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder="Ask local Ollama..."
              className="min-w-0 flex-1 rounded-md border border-[#26262C] bg-[#18181C] px-2.5 py-1.5 text-xs text-[#F4F4F5] placeholder:text-[#71717A]"
            />
            <Button type="submit" variant="primary" disabled={sending || !input.trim()} aria-label="Send message">
              <Send className="h-3.5 w-3.5" />
            </Button>
          </form>
        </>
      )}
    </aside>
  );
}

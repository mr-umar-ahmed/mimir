import { type FormEvent, useState } from "react";
import { ExternalLink, Send, Sparkles } from "lucide-react";
import { mimirApi } from "../../services/api";
import type { HelperChatMessage, RunSummary } from "../../types/mimir";
import { Button } from "../ui/Button";

interface AiHelperPanelProps {
  run: RunSummary;
  token: string;
}

export function AiHelperPanel({ run, token }: AiHelperPanelProps) {
  const [messages, setMessages] = useState<HelperChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [chatError, setChatError] = useState<string | null>(null);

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

  function openGeminiPopup() {
    window.open("https://gemini.google.com/app", "mimir-gemini-helper", "noopener,noreferrer,width=1024,height=760");
  }

  return (
    <aside className="flex w-full shrink-0 flex-col border-t border-[#26262C] bg-[#111114] lg:w-80 lg:border-l lg:border-t-0">
      <div className="flex items-center justify-between border-b border-[#26262C] px-3 py-2">
        <div className="flex items-center gap-1.5 text-xs font-medium text-[#F4F4F5]">
          <Sparkles className="h-3.5 w-3.5 text-[#9CA3AF]" />
          <span>AI helper</span>
        </div>
        <span className="font-mono text-[11px] text-[#9CA3AF]">{run.router_model}</span>
      </div>

      <div className="border-b border-[#26262C] p-3">
        <Button variant="secondary" className="w-full" onClick={openGeminiPopup}>
          <ExternalLink className="h-3.5 w-3.5" />
          <span>Open Gemini popup</span>
        </Button>
        <p className="mt-1.5 text-[11px] leading-snug text-[#71717A]">
          Full embedded login browser comes in the Electron wrapper.
        </p>
      </div>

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
    </aside>
  );
}

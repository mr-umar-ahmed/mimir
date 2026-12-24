import { type KeyboardEvent, useRef } from "react";

interface CodeEditorProps {
  filePath: string | null;
  value: string;
  dirty: boolean;
  loading: boolean;
  onChange: (next: string) => void;
  onSave: () => void;
}

function detectLanguage(path: string | null): string {
  if (!path) return "text";
  const ext = path.split(".").pop()?.toLowerCase();
  if (ext === "html" || ext === "htm") return "html";
  if (ext === "css") return "css";
  if (ext === "js" || ext === "mjs") return "javascript";
  if (ext === "ts" || ext === "tsx") return "typescript";
  if (ext === "py") return "python";
  if (ext === "json") return "json";
  if (ext === "md") return "markdown";
  return ext || "text";
}

export function CodeEditor({
  filePath,
  value,
  dirty,
  loading,
  onChange,
  onSave,
}: CodeEditorProps) {
  const gutterRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const lines = Math.max(1, value.split("\n").length);

  function handleKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
      e.preventDefault();
      onSave();
      return;
    }
    if (e.key === "Tab") {
      e.preventDefault();
      const el = e.currentTarget;
      const start = el.selectionStart;
      const end = el.selectionEnd;
      const next = value.slice(0, start) + "  " + value.slice(end);
      onChange(next);
      window.requestAnimationFrame(() => {
        if (textareaRef.current) {
          textareaRef.current.selectionStart = start + 2;
          textareaRef.current.selectionEnd = start + 2;
        }
      });
    }
  }

  function handleScroll() {
    if (gutterRef.current && textareaRef.current) {
      gutterRef.current.scrollTop = textareaRef.current.scrollTop;
    }
  }

  if (!filePath) {
    return (
      <div className="flex flex-1 items-center justify-center bg-[#0C0C0F] p-6 text-xs text-[#9CA3AF]">
        Select a workspace file on the left to inspect or edit.
      </div>
    );
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col bg-[#0C0C0F]">
      <div className="flex items-center justify-between border-b border-[#26262C] bg-[#111114] px-3 py-1.5 text-[11px]">
        <div className="flex items-center gap-2 font-mono text-[#E4E4E7]">
          <span>{filePath}</span>
          {dirty && <span className="h-2 w-2 rounded-full bg-[#F59E0B]" title="Unsaved changes" />}
        </div>
        <div className="flex items-center gap-3 text-[#9CA3AF]">
          <span className="font-mono">{detectLanguage(filePath)}</span>
          <span className="tabular-nums">{lines} lines</span>
        </div>
      </div>

      {loading ? (
        <div className="flex flex-1 items-center justify-center text-xs text-[#9CA3AF]">
          Loading {filePath}...
        </div>
      ) : (
        <div className="relative flex min-h-0 flex-1 overflow-hidden">
          <div
            ref={gutterRef}
            aria-hidden="true"
            className="w-12 shrink-0 select-none overflow-hidden border-r border-[#18181C] bg-[#09090B] py-3 pr-2 text-right font-mono text-xs leading-5 text-[#52525B] tabular-nums"
          >
            {Array.from({ length: lines }, (_, i) => (
              <div key={i}>{i + 1}</div>
            ))}
          </div>
          <textarea
            ref={textareaRef}
            aria-label={`Code editor for ${filePath}`}
            value={value}
            spellCheck={false}
            onChange={(e) => onChange(e.target.value)}
            onKeyDown={handleKeyDown}
            onScroll={handleScroll}
            className="min-h-0 flex-1 resize-none overflow-auto bg-[#0C0C0F] p-3 font-mono text-xs leading-5 text-[#F4F4F5] focus:outline-none"
          />
        </div>
      )}
    </div>
  );
}

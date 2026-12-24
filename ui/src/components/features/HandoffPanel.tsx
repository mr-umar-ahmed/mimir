import { useState } from "react";
import { Check, Copy, Terminal } from "lucide-react";
import { Button } from "../ui/Button";

interface HandoffPanelProps {
  commands: string[];
  worktreePath: string | null;
}

export function HandoffPanel({ commands, worktreePath }: HandoffPanelProps) {
  const [copiedIdx, setCopiedIdx] = useState<number | null>(null);

  async function copyCommand(cmd: string, idx: number) {
    try {
      await navigator.clipboard.writeText(cmd);
      setCopiedIdx(idx);
      window.setTimeout(() => {
        setCopiedIdx((prev) => (prev === idx ? null : prev));
      }, 1500);
    } catch {
      setCopiedIdx(null);
    }
  }

  return (
    <section className="rounded-md border border-[#26262C] bg-[#111114] p-4">
      <div className="flex items-center gap-2">
        <Terminal className="h-3.5 w-3.5 text-[#9CA3AF]" />
        <h2 className="text-xs font-medium text-[#F4F4F5]">Manual handoff commands</h2>
      </div>
      <p className="mt-1 text-xs text-[#9CA3AF]">
        Open the isolated workspace locally whenever you want to polish UI visually. Mimir never automates desktop editors.
      </p>

      <ul className="mt-3 space-y-2">
        {commands.map((cmd, idx) => (
          <li
            key={cmd}
            className="flex items-center justify-between gap-2 rounded-md border border-[#26262C] bg-[#18181C] px-3 py-2"
          >
            <code className="min-w-0 flex-1 truncate font-mono text-xs text-[#E4E4E7]">
              {cmd}
            </code>
            <Button variant="ghost" onClick={() => void copyCommand(cmd, idx)}>
              {copiedIdx === idx ? (
                <>
                  <Check className="h-3.5 w-3.5 text-[#6EE7B7]" />
                  <span>Copied</span>
                </>
              ) : (
                <>
                  <Copy className="h-3.5 w-3.5" />
                  <span>Copy</span>
                </>
              )}
            </Button>
          </li>
        ))}
      </ul>

      {worktreePath && (
        <p className="mt-3 font-mono text-[11px] text-[#9CA3AF]">
          Complex worktree: {worktreePath}
        </p>
      )}
    </section>
  );
}

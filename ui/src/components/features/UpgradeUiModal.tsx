import { type FormEvent, useRef, useState } from "react";
import { Loader2, Shuffle, X } from "lucide-react";
import { Button } from "../ui/Button";
import type { StyleSource, UpgradeUIPayload } from "../../types/mimir";

interface UpgradeUiModalProps {
  open: boolean;
  busy: boolean;
  runId: string;
  onClose: () => void;
  onSubmit: (payload: UpgradeUIPayload) => Promise<boolean>;
}

const STYLE_SOURCES: { key: StyleSource; label: string; desc: string }[] = [
  { key: "auto", label: "Auto", desc: "Balanced frame + 3D fallback" },
  { key: "21st_dev", label: "21st.dev", desc: "Hairline cards & hero" },
  { key: "react_bits", label: "React Bits", desc: "Spotlight & reveal" },
  { key: "spline", label: "Spline", desc: "3D embed or coded wireframe" },
];

const PALETTE_OPTIONS: { id: string; label: string; bg: string; accent: string }[] = [
  { id: "obsidian-amber", label: "Obsidian Amber", bg: "#0A0B0D", accent: "#F59E0B" },
  { id: "graphite-emerald", label: "Graphite Emerald", bg: "#090B0A", accent: "#10B981" },
  { id: "slate-cyan", label: "Slate Cyan", bg: "#080B0E", accent: "#06B6D4" },
  { id: "carbon-vermilion", label: "Carbon Vermilion", bg: "#0B0A0A", accent: "#F97316" },
  { id: "ink-cobalt", label: "Ink Cobalt", bg: "#080A0F", accent: "#3B82F6" },
];

export function UpgradeUiModal({
  open,
  busy,
  runId,
  onClose,
  onSubmit,
}: UpgradeUiModalProps) {
  const [styleSource, setStyleSource] = useState<StyleSource>("auto");
  const [palette, setPalette] = useState<string>("random");
  const [splineUrl, setSplineUrl] = useState("");
  const [includeHero3d, setIncludeHero3d] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);
  const submitLockRef = useRef(false);

  if (!open) return null;

  function randomizePalette() {
    const others = PALETTE_OPTIONS.filter((p) => p.id !== palette);
    const pick = others[Math.floor(Math.random() * others.length)] ?? PALETTE_OPTIONS[0];
    setPalette(pick.id);
  }

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    if (submitLockRef.current || busy) return;
    const trimmedUrl = splineUrl.trim();
    if (trimmedUrl) {
      try {
        const parsed = new URL(trimmedUrl);
        if (
          parsed.protocol !== "https:" ||
          (parsed.hostname !== "prod.spline.design" && parsed.hostname !== "my.spline.design")
        ) {
          setLocalError("Use an https:// URL on prod.spline.design or my.spline.design, or leave blank for coded 3D.");
          return;
        }
      } catch {
        setLocalError("Enter a valid https:// Spline URL, or leave blank for coded 3D fallback.");
        return;
      }
    }
    setLocalError(null);
    submitLockRef.current = true;
    try {
      const ok = await onSubmit({
        accept: true,
        style_source: styleSource,
        palette: palette === "random" ? undefined : palette,
        spline_url: trimmedUrl || undefined,
        include_hero_3d: includeHero3d,
      });
      if (ok) {
        setSplineUrl("");
        onClose();
      }
    } finally {
      submitLockRef.current = false;
    }
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="upgrade-ui-title"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4"
    >
      <form
        onSubmit={(e) => void handleSubmit(e)}
        className="w-full max-w-lg rounded-md border border-[#26262C] bg-[#111114] p-5"
      >
        <div className="flex items-center justify-between border-b border-[#26262C] pb-3">
          <div>
            <h2 id="upgrade-ui-title" className="text-sm font-semibold text-[#F4F4F5]">
              Upgrade UI
            </h2>
            <p className="mt-0.5 font-mono text-[11px] text-[#9CA3AF]">{runId}</p>
          </div>
          <Button variant="ghost" onClick={onClose} disabled={busy} aria-label="Close modal">
            <X className="h-4 w-4" />
          </Button>
        </div>

        <div className="mt-4 space-y-4">
          <div>
            <span className="block text-xs font-medium text-[#E4E4E7]">Style source</span>
            <div className="mt-2 grid grid-cols-2 gap-2">
              {STYLE_SOURCES.map((opt) => {
                const selected = styleSource === opt.key;
                return (
                  <button
                    key={opt.key}
                    type="button"
                    onClick={() => setStyleSource(opt.key)}
                    className={`rounded-md border px-3 py-2 text-left transition-colors cursor-pointer ${
                      selected
                        ? "border-[#F4F4F5] bg-[#18181C] text-[#F4F4F5]"
                        : "border-[#26262C] bg-[#0C0C0F] text-[#9CA3AF] hover:border-[#3F3F46] hover:text-[#E4E4E7]"
                    }`}
                  >
                    <div className="text-xs font-medium">{opt.label}</div>
                    <div className="mt-0.5 text-[11px] text-[#71717A]">{opt.desc}</div>
                  </button>
                );
              })}
            </div>
          </div>

          <div>
            <div className="flex items-center justify-between">
              <span className="text-xs font-medium text-[#E4E4E7]">Accent palette</span>
              <button
                type="button"
                onClick={randomizePalette}
                className="inline-flex items-center gap-1 text-[11px] text-[#9CA3AF] hover:text-[#F4F4F5] cursor-pointer"
              >
                <Shuffle className="h-3 w-3" />
                <span>Randomize</span>
              </button>
            </div>
            <div className="mt-2 flex flex-wrap gap-2">
              <button
                type="button"
                onClick={() => setPalette("random")}
                className={`rounded-md border px-2.5 py-1.5 text-[11px] cursor-pointer ${
                  palette === "random"
                    ? "border-[#F4F4F5] bg-[#18181C] text-[#F4F4F5]"
                    : "border-[#26262C] bg-[#0C0C0F] text-[#9CA3AF] hover:text-[#F4F4F5]"
                }`}
              >
                Auto contrast
              </button>
              {PALETTE_OPTIONS.map((opt) => (
                <button
                  key={opt.id}
                  type="button"
                  onClick={() => setPalette(opt.id)}
                  className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-[11px] cursor-pointer ${
                    palette === opt.id
                      ? "border-[#F4F4F5] bg-[#18181C] text-[#F4F4F5]"
                      : "border-[#26262C] bg-[#0C0C0F] text-[#9CA3AF] hover:text-[#F4F4F5]"
                  }`}
                >
                  <span
                    className="h-2.5 w-2.5 rounded-full border border-white/15"
                    style={{ backgroundColor: opt.accent }}
                  />
                  <span>{opt.label}</span>
                </button>
              ))}
            </div>
          </div>

          <div>
            <label htmlFor="spline-url-input" className="block text-xs font-medium text-[#E4E4E7]">
              Spline scene URL (optional)
            </label>
            <input
              id="spline-url-input"
              type="url"
              value={splineUrl}
              onChange={(e) => setSplineUrl(e.target.value)}
              placeholder="https://prod.spline.design/.../scene.splinecode"
              className="mt-1.5 w-full rounded-md border border-[#26262C] bg-[#18181C] px-3 py-2 font-mono text-xs text-[#F4F4F5] placeholder:text-[#71717A]"
            />
            <p className="mt-1 text-[11px] text-[#71717A]">
              Leave blank (or if offline/unreachable) to fall back to a coded 3D wireframe centerpiece when Hero 3D is enabled.
            </p>
          </div>

          <label className="flex cursor-pointer items-start gap-2.5 rounded-md border border-[#26262C] bg-[#18181C] px-3 py-2.5">
            <input
              type="checkbox"
              checked={includeHero3d}
              onChange={(e) => setIncludeHero3d(e.target.checked)}
              className="mt-0.5 accent-[#F4F4F5]"
            />
            <span className="text-xs leading-relaxed text-[#E4E4E7]">
              Include full hero &amp; 3D centerpiece
              <span className="block text-[11px] text-[#9CA3AF]">
                Default off for utility apps (notes, todo, timer, dashboard) so controls stay above the fold with a compact header bar.
              </span>
            </span>
          </label>

          {localError && (
            <p className="rounded-md border border-[#EF4444]/35 bg-[#EF4444]/10 px-3 py-2 text-xs text-[#FCA5A5]">
              {localError}
            </p>
          )}
        </div>

        <div className="mt-5 flex items-center justify-end gap-2 border-t border-[#26262C] pt-4">
          <Button variant="ghost" disabled={busy} onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" disabled={busy}>
            {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
            <span>{busy ? "Upgrading..." : "Upgrade & redeploy"}</span>
          </Button>
        </div>
      </form>
    </div>
  );
}

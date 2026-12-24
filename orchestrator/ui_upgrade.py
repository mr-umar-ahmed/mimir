"""Deterministic local UI Upgrade Engine (21st.dev / React Bits / Spline + coded 3D fallback)."""

from __future__ import annotations

import colorsys
import html
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel

from orchestrator.state import atomic_write_text

StyleSource = Literal["auto", "21st_dev", "react_bits", "spline"]
UpgradeMode = Literal["spline_embed", "coded_3d_fallback"]
LayoutMode = Literal["compact_header", "hero_3d"]

_UTILITY_KEYWORDS = (
    "notes",
    "todo",
    "task",
    "timer",
    "pomodoro",
    "kanban",
    "dashboard",
    "calculator",
    "tracker",
    "planner",
    "calendar",
    "editor",
    "counter",
    "converter",
    "budget",
    "expense",
)

_ALLOWED_SPLINE_HOSTS = frozenset({"prod.spline.design", "my.spline.design"})
_HEX_RE = re.compile(r"#([0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b")
_FORBIDDEN_URL_CHARS = frozenset({'<', '>', '"', "'", "\\", "\r", "\n", "\t", " "})

_STYLE_START = "<!-- mimir-ui-upgrade-style:start -->"
_STYLE_END = "<!-- mimir-ui-upgrade-style:end -->"
_HERO_START = "<!-- mimir-ui-upgrade:start -->"
_HERO_END = "<!-- mimir-ui-upgrade:end -->"
_SCRIPT_START = "<!-- mimir-ui-upgrade-script:start -->"
_SCRIPT_END = "<!-- mimir-ui-upgrade-script:end -->"


class PaletteSpec(BaseModel):
    id: str
    label: str
    bg: str
    surface: str
    border: str
    text: str
    muted: str
    accent: str
    accent_secondary: str


class UiUpgradeReport(BaseModel):
    mode: UpgradeMode
    layout_mode: LayoutMode = "compact_header"
    include_hero_3d: bool = False
    palette_id: str
    palette: PaletteSpec
    style_source: StyleSource
    base_dominant_color: str | None = None
    spline_url: str | None = None
    fallback_reason: str | None = None
    timestamp: str


PALETTES: tuple[PaletteSpec, ...] = (
    PaletteSpec(
        id="obsidian-amber",
        label="Obsidian Amber",
        bg="#0A0B0D",
        surface="#121418",
        border="#262A32",
        text="#F4F5F7",
        muted="#9BA3B0",
        accent="#F59E0B",
        accent_secondary="#FCD34D",
    ),
    PaletteSpec(
        id="graphite-emerald",
        label="Graphite Emerald",
        bg="#090B0A",
        surface="#101513",
        border="#223029",
        text="#F2F7F4",
        muted="#93A89D",
        accent="#10B981",
        accent_secondary="#6EE7B7",
    ),
    PaletteSpec(
        id="slate-cyan",
        label="Slate Cyan",
        bg="#080B0E",
        surface="#10161D",
        border="#21303E",
        text="#F0F6FA",
        muted="#8DA3B5",
        accent="#06B6D4",
        accent_secondary="#67E8F9",
    ),
    PaletteSpec(
        id="carbon-vermilion",
        label="Carbon Vermilion",
        bg="#0B0A0A",
        surface="#151212",
        border="#2F2626",
        text="#FAF5F4",
        muted="#B2A09E",
        accent="#F97316",
        accent_secondary="#FDBA74",
    ),
    PaletteSpec(
        id="ink-cobalt",
        label="Ink Cobalt",
        bg="#080A0F",
        surface="#10141F",
        border="#232B40",
        text="#F2F5FC",
        muted="#93A0BD",
        accent="#3B82F6",
        accent_secondary="#93C5FD",
    ),
)
_PALETTE_BY_ID: dict[str, PaletteSpec] = {p.id: p for p in PALETTES}


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    cleaned = hex_color.lstrip("#")
    if len(cleaned) == 3:
        cleaned = "".join(ch * 2 for ch in cleaned)
    return int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16)


def _rgb_distance(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2) ** 0.5


def extract_dominant_color(html_text: str) -> str | None:
    """Extract the most frequent saturated hex color from existing HTML/CSS."""
    counts: Counter[str] = Counter()
    for match in _HEX_RE.finditer(html_text):
        raw = match.group(1).lower()
        normalized = f"#{''.join(c * 2 for c in raw) if len(raw) == 3 else raw}"
        r, g, b = _hex_to_rgb(normalized)
        _, sat, val = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        if sat < 0.2 or val < 0.15:
            continue
        counts[normalized] += 1
    if not counts:
        return None
    return counts.most_common(1)[0][0]


def select_palette(html_text: str, palette_id: str | None = None) -> PaletteSpec:
    """Select a curated palette, ensuring the accent differs from the base dominant color."""
    if palette_id and palette_id != "random":
        chosen = _PALETTE_BY_ID.get(palette_id)
        if chosen is None:
            raise ValueError(f"Unknown palette: {palette_id}")
        return chosen

    dominant = extract_dominant_color(html_text)
    if dominant is None:
        return PALETTES[1] if palette_id == "random" else PALETTES[0]

    dom_rgb = _hex_to_rgb(dominant)
    ranked = sorted(
        PALETTES,
        key=lambda pal: _rgb_distance(dom_rgb, _hex_to_rgb(pal.accent)),
        reverse=True,
    )
    return ranked[0]


def validate_spline_url(raw_url: str) -> str:
    """Validate an optional Spline scene URL against a strict HTTPS host allowlist."""
    if not isinstance(raw_url, str):
        raise ValueError("Spline URL must be a string.")
    cleaned = raw_url.strip()
    if not cleaned:
        raise ValueError("Spline URL is empty.")
    if any(ch in _FORBIDDEN_URL_CHARS or ord(ch) < 32 for ch in cleaned):
        raise ValueError("Spline URL contains forbidden characters.")
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() != "https":
        raise ValueError("Spline URL must use https://.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Spline URL must not include credentials.")
    host = (parsed.hostname or "").lower()
    if host not in _ALLOWED_SPLINE_HOSTS:
        raise ValueError("Spline URL host must be prod.spline.design or my.spline.design.")
    if parsed.port not in (None, 443):
        raise ValueError("Spline URL must use standard HTTPS port 443.")
    if not parsed.path.strip("/"):
        raise ValueError("Spline URL must point to a specific scene path.")
    return cleaned


def probe_spline_url(
    url: str,
    *,
    transport: httpx.BaseTransport | None = None,
    timeout_s: float = 3.0,
) -> tuple[bool, str | None]:
    """Perform a lightweight non-redirecting reachability check on an allowlisted Spline URL."""
    try:
        with httpx.Client(timeout=timeout_s, follow_redirects=False, transport=transport) as client:
            resp = client.head(url)
            if resp.status_code == 405:
                resp = client.get(url)
    except httpx.HTTPError as exc:
        return False, f"Spline scene unreachable: {exc.__class__.__name__}"
    if 200 <= resp.status_code < 300:
        return True, None
    return False, f"Spline scene returned HTTP {resp.status_code}"


def _replace_or_insert_block(doc: str, start: str, end: str, block: str, anchor_pattern: str, before: bool) -> str:
    pattern = re.compile(re.escape(start) + r".*?" + re.escape(end), re.DOTALL)
    if pattern.search(doc):
        return pattern.sub(lambda _: block, doc, count=1)
    anchor_match = re.search(anchor_pattern, doc, re.IGNORECASE)
    if anchor_match:
        idx = anchor_match.start() if before else anchor_match.end()
        return doc[:idx] + "\n" + block + "\n" + doc[idx:]
    return (block + "\n" + doc) if before else (doc + "\n" + block)


def _extract_title(doc: str, fallback: str) -> str:
    match = re.search(r"<title[^>]*>(.*?)</title>", doc, re.IGNORECASE | re.DOTALL)
    raw = match.group(1).strip() if match else fallback
    return html.escape(raw or fallback, quote=True)


def detect_is_utility_app(html_text: str, project_name: str = "") -> bool:
    """Detect utility/form apps where a large hero would bury controls below the fold."""
    lower = f"{project_name}\n{html_text}".lower()
    if any(kw in lower for kw in _UTILITY_KEYWORDS):
        return True
    has_input = bool(re.search(r"<(input|textarea|select)\b", lower))
    has_button = "<button" in lower
    return has_input and has_button


def _build_style_block(pal: PaletteSpec, style_source: StyleSource) -> str:
    spotlight_css = (
        ".mimir-hero::before{content:'';position:absolute;inset:0;pointer-events:none;"
        "background:radial-gradient(420px circle at var(--mx,72%) var(--my,30%),color-mix(in srgb,var(--mimir-accent) 18%,transparent),transparent 70%);"
        "transition:opacity .25s ease;}"
        if style_source in ("auto", "react_bits", "spline")
        else ""
    )
    css = (
        f"{_STYLE_START}\n<style>\n"
        f":root{{--mimir-bg:{pal.bg};--mimir-surface:{pal.surface};--mimir-input:#141418;"
        f"--mimir-border:{pal.border};--mimir-text:{pal.text};--mimir-muted:{pal.muted};"
        f"--mimir-accent:{pal.accent};--mimir-accent-2:{pal.accent_secondary};}}\n"
        "*,*::before,*::after{box-sizing:border-box;}\n"
        "html,body{margin:0;padding:0;overflow-x:hidden;max-width:100%;"
        "background:var(--mimir-bg)!important;color:var(--mimir-text)!important;"
        "font-family:system-ui,-apple-system,'Segoe UI',sans-serif;line-height:1.5;}\n"
        "body{padding:0 12px 24px;}\n"
        "input:not([type='radio']):not([type='checkbox']):not([type='range']):not([type='color']),"
        "textarea,select{width:100%;max-width:100%;background:var(--mimir-input);"
        "color:var(--mimir-text);border:1px solid var(--mimir-border);border-radius:8px;"
        "padding:9px 12px;font:inherit;font-size:0.9rem;outline:none;"
        "transition:border-color .15s ease,box-shadow .15s ease;}\n"
        "input::placeholder,textarea::placeholder{color:var(--mimir-muted);}\n"
        "input:focus-visible,textarea:focus-visible,select:focus-visible,button:focus-visible{"
        "border-color:var(--mimir-accent);outline:none;"
        "box-shadow:0 0 0 2px color-mix(in srgb,var(--mimir-accent) 30%,transparent);}\n"
        "textarea{min-height:110px;resize:vertical;}\n"
        "input[type='radio'],input[type='checkbox']{accent-color:var(--mimir-accent);"
        "width:15px;height:15px;margin:0 4px 0 0;vertical-align:middle;cursor:pointer;}\n"
        "label{display:inline-flex;align-items:center;gap:4px;color:var(--mimir-text);font-size:0.875rem;cursor:pointer;}\n"
        "button,input[type='submit'],input[type='button']{background:var(--mimir-surface);"
        "color:var(--mimir-text);border:1px solid var(--mimir-border);border-radius:8px;"
        "padding:8px 14px;font:inherit;font-size:0.875rem;font-weight:500;cursor:pointer;"
        "transition:border-color .15s ease,background .15s ease;}\n"
        "button:hover,input[type='submit']:hover,input[type='button']:hover{border-color:var(--mimir-accent);}\n"
        ".save-button,.btn-primary,.primary-btn,button[type='submit']{"
        "background:var(--mimir-accent)!important;color:#09090B!important;"
        "border-color:transparent!important;font-weight:600;}\n"
        ".cancel-button,.btn-secondary,.secondary-btn{"
        "background:transparent!important;color:var(--mimir-muted)!important;"
        "border-color:var(--mimir-border)!important;}\n"
        ".cancel-button:hover,.btn-secondary:hover,.secondary-btn:hover{"
        "color:var(--mimir-text)!important;border-color:var(--mimir-muted)!important;}\n"
        ".container,.editor-preview,.editor,.preview,.header,.filters,.categories,.tags,.chip-row,.notes-list{"
        "max-width:100%;min-width:0;}\n"
        ".container{width:min(1120px,100%);margin:0 auto;display:grid;gap:16px;}\n"
        ".header{max-width:1120px;margin:0 auto 12px;padding:12px 16px;display:flex;flex-wrap:wrap;"
        "gap:12px;align-items:center;background:var(--mimir-surface)!important;"
        "border:1px solid var(--mimir-border);border-radius:10px;}\n"
        ".search-input{margin-bottom:0!important;flex:1 1 220px;}\n"
        ".filters,.categories,.tags,.chip-row{display:flex;flex-wrap:wrap;gap:8px;align-items:center;}\n"
        ".filter-chip{background:var(--mimir-input)!important;color:var(--mimir-text)!important;"
        "border:1px solid var(--mimir-border)!important;border-radius:999px!important;"
        "padding:6px 12px!important;font-size:0.8125rem;}\n"
        ".filter-chip.active,.filter-chip.pinned{background:var(--mimir-accent)!important;"
        "color:#09090B!important;border-color:transparent!important;font-weight:600;}\n"
        ".editor,.preview,.note{background:var(--mimir-surface)!important;"
        "border:1px solid var(--mimir-border)!important;border-radius:10px;"
        "padding:16px;display:flex;flex-direction:column;gap:12px;margin:0!important;}\n"
        ".editor-preview{display:grid;gap:16px;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));}\n"
        ".mimir-compact-header{max-width:1120px;margin:12px auto;padding:10px 16px;"
        "border:1px solid var(--mimir-border);border-radius:10px;background:var(--mimir-surface);"
        "display:flex;flex-wrap:wrap;gap:10px;align-items:center;justify-content:space-between;}\n"
        ".mimir-compact-title{margin:0;display:inline-flex;align-items:center;gap:8px;"
        "font-size:1rem;font-weight:600;letter-spacing:-0.015em;color:var(--mimir-text);}\n"
        ".mimir-compact-meta{font-size:0.75rem;color:var(--mimir-muted);"
        "display:inline-flex;align-items:center;gap:6px;}\n"
        ".mimir-hero{position:relative;overflow:hidden;margin:14px auto 18px;max-width:1120px;"
        "padding:22px;border:1px solid var(--mimir-border);border-radius:14px;"
        "background:linear-gradient(180deg,color-mix(in srgb,var(--mimir-surface) 96%,transparent),var(--mimir-bg));"
        "box-shadow:inset 0 1px 0 rgba(255,255,255,0.06);display:grid;gap:20px;"
        "grid-template-columns:minmax(0,1.25fr) minmax(240px,1fr);align-items:center;"
        "animation:mimirReveal .45s ease both;}\n"
        f"{spotlight_css}\n"
        ".mimir-hero-copy{position:relative;z-index:1;}\n"
        ".mimir-hero-title{margin:0;font-size:clamp(1.35rem,2.6vw,2rem);letter-spacing:-0.025em;"
        "line-height:1.15;color:var(--mimir-text);}\n"
        ".mimir-hero-note{margin:10px 0 0;max-width:52ch;font-size:0.9rem;line-height:1.5;color:var(--mimir-muted);}\n"
        ".mimir-hero-swatch{display:inline-flex;align-items:center;gap:8px;margin-top:14px;padding:6px 10px;"
        "border-radius:999px;border:1px solid var(--mimir-border);background:var(--mimir-surface);"
        "font-size:0.75rem;color:var(--mimir-muted);}\n"
        ".mimir-hero-dot{width:8px;height:8px;border-radius:999px;background:var(--mimir-accent);}\n"
        ".mimir-hero-stage{position:relative;z-index:1;height:210px;border-radius:12px;"
        "border:1px solid var(--mimir-border);background:var(--mimir-surface);overflow:hidden;"
        "display:flex;align-items:center;justify-content:center;}\n"
        ".mimir-hero-stage canvas{width:100%;height:100%;display:block;}\n"
        "@keyframes mimirReveal{from{opacity:0;transform:translateY(8px);}to{opacity:1;transform:none;}}\n"
        "@media (max-width:720px){.mimir-hero{grid-template-columns:1fr;padding:18px;}}\n"
        "@media (prefers-reduced-motion:reduce){.mimir-hero{animation:none;}}\n"
        f"</style>\n{_STYLE_END}"
    )
    return css


def _build_header_or_hero_block(
    title: str,
    pal: PaletteSpec,
    mode: UpgradeMode,
    layout_mode: LayoutMode,
    safe_spline_url: str | None,
) -> str:
    if layout_mode == "compact_header":
        return (
            f"{_HERO_START}\n"
            '<header class="mimir-compact-header" id="mimir-hero-stage">\n'
            f'  <h1 class="mimir-compact-title"><span class="mimir-hero-dot"></span><span>{title}</span></h1>\n'
            f'  <span class="mimir-compact-meta">{html.escape(pal.label, quote=True)}</span>\n'
            "</header>\n"
            f"{_HERO_END}"
        )

    if mode == "spline_embed" and safe_spline_url:
        escaped_src = html.escape(safe_spline_url, quote=True)
        stage_html = (
            '<iframe src="' + escaped_src + '" title="Interactive 3D scene" loading="lazy" '
            'referrerpolicy="no-referrer" sandbox="allow-scripts allow-same-origin" '
            'style="width:100%;height:100%;border:0;border-radius:12px;"></iframe>'
        )
        stage_label = "Spline 3D scene"
    else:
        stage_html = '<canvas id="mimir-3d-canvas" width="420" height="210" aria-label="Interactive 3D wireframe centerpiece"></canvas>'
        stage_label = "Coded 3D centerpiece"

    return (
        f"{_HERO_START}\n"
        '<section class="mimir-hero" id="mimir-hero-stage">\n'
        '  <div class="mimir-hero-copy">\n'
        f'    <h2 class="mimir-hero-title">{title}</h2>\n'
        '    <p class="mimir-hero-note">Refined dark interface frame with hairline elevation and matched accent contrast.</p>\n'
        f'    <div class="mimir-hero-swatch"><span class="mimir-hero-dot"></span><span>{html.escape(pal.label, quote=True)} / {stage_label}</span></div>\n'
        "  </div>\n"
        f'  <div class="mimir-hero-stage">{stage_html}</div>\n'
        "</section>\n"
        f"{_HERO_END}"
    )


def _build_script_block(pal: PaletteSpec, mode: UpgradeMode, layout_mode: LayoutMode) -> str:
    js_lines = [
        "(function(){",
        "var hero=document.getElementById('mimir-hero-stage');",
        "var reduced=window.matchMedia&&window.matchMedia('(prefers-reduced-motion: reduce)').matches;",
        "if(hero&&!reduced){hero.addEventListener('pointermove',function(e){"
        "var r=hero.getBoundingClientRect();"
        "hero.style.setProperty('--mx',((e.clientX-r.left)/Math.max(r.width,1)*100).toFixed(1)+'%');"
        "hero.style.setProperty('--my',((e.clientY-r.top)/Math.max(r.height,1)*100).toFixed(1)+'%');"
        "});}",
    ]
    if layout_mode == "hero_3d" and mode == "coded_3d_fallback":
        js_lines.extend(
            [
                "var cv=document.getElementById('mimir-3d-canvas');",
                "if(!cv||!cv.getContext)return;",
                "var ctx=cv.getContext('2d');",
                "var verts=[[-1,-1,-1],[1,-1,-1],[1,1,-1],[-1,1,-1],[-1,-1,1],[1,-1,1],[1,1,1],[-1,1,1],"
                "[0,1.45,0],[0,-1.45,0],[1.45,0,0],[-1.45,0,0],[0,0,1.45],[0,0,-1.45]];",
                "var edges=[[0,1],[1,2],[2,3],[3,0],[4,5],[5,6],[6,7],[7,4],[0,4],[1,5],[2,6],[3,7],"
                "[8,10],[8,11],[8,12],[8,13],[9,10],[9,11],[9,12],[9,13],[10,12],[12,11],[11,13],[13,10]];",
                "var angle=0.55;",
                "function project(v,ax,ay){var cx=Math.cos(ay),sx=Math.sin(ay),cy=Math.cos(ax),sy=Math.sin(ax);"
                "var x=v[0]*cx-v[2]*sx,z=v[0]*sx+v[2]*cx;var y=v[1]*cy-z*sy;var z2=v[1]*sy+z*cy+4.2;"
                "var s=165/z2;return [cv.width/2+x*s,cv.height/2+y*s];}",
                "function draw(){ctx.clearRect(0,0,cv.width,cv.height);"
                "var pts=verts.map(function(v){return project(v,angle*0.7,angle);});"
                "ctx.lineWidth=1.4;",
                "for(var i=0;i<edges.length;i++){var e=edges[i];var a=pts[e[0]],b=pts[e[1]];"
                f"ctx.strokeStyle=i<12?'{pal.accent}':'{pal.accent_secondary}';"
                "ctx.globalAlpha=i<12?0.9:0.55;ctx.beginPath();ctx.moveTo(a[0],a[1]);ctx.lineTo(b[0],b[1]);ctx.stroke();}"
                "ctx.globalAlpha=1;if(!reduced){angle+=0.008;window.requestAnimationFrame(draw);}}",
                "draw();",
            ]
        )
    js_lines.append("})();")
    return f"{_SCRIPT_START}\n<script>\n" + "\n".join(js_lines) + f"\n</script>\n{_SCRIPT_END}"


def upgrade_workspace_ui(
    workspace_dir: Path,
    run_dir: Path,
    *,
    style_source: StyleSource = "auto",
    palette_id: str | None = None,
    spline_url: str | None = None,
    include_hero_3d: bool = False,
    project_name: str = "Mimir App",
    probe_transport: httpx.BaseTransport | None = None,
) -> UiUpgradeReport:
    """Apply curated dark-mode form/element styling plus compact header or optional 3D hero."""
    index_path = (workspace_dir.resolve() / "index.html")
    if not index_path.is_file() or index_path.is_symlink():
        raise FileNotFoundError("Workspace index.html is required for UI upgrade.")
    original = index_path.read_text(encoding="utf-8", errors="replace")

    dominant = extract_dominant_color(original)
    palette = select_palette(original, palette_id=palette_id)

    mode: UpgradeMode = "coded_3d_fallback"
    accepted_spline_url: str | None = None
    fallback_reason: str | None = None

    raw_spline = (spline_url or "").strip()
    if raw_spline:
        try:
            validated = validate_spline_url(raw_spline)
            reachable, probe_err = probe_spline_url(validated, transport=probe_transport)
            if reachable:
                mode = "spline_embed"
                accepted_spline_url = validated
            else:
                fallback_reason = probe_err or "Spline scene could not be reached."
        except ValueError as exc:
            fallback_reason = str(exc)
    elif style_source == "spline":
        fallback_reason = "No Spline URL provided; used coded 3D centerpiece."

    layout_mode: LayoutMode = "hero_3d" if include_hero_3d else "compact_header"
    title = _extract_title(original, project_name)
    updated = _replace_or_insert_block(
        original,
        _STYLE_START,
        _STYLE_END,
        _build_style_block(palette, style_source),
        r"</head>",
        before=True,
    )
    updated = _replace_or_insert_block(
        updated,
        _HERO_START,
        _HERO_END,
        _build_header_or_hero_block(title, palette, mode, layout_mode, accepted_spline_url),
        r"<body[^>]*>",
        before=False,
    )
    updated = _replace_or_insert_block(
        updated,
        _SCRIPT_START,
        _SCRIPT_END,
        _build_script_block(palette, mode, layout_mode),
        r"</body>",
        before=True,
    )

    atomic_write_text(index_path, updated)
    report = UiUpgradeReport(
        mode=mode,
        layout_mode=layout_mode,
        include_hero_3d=include_hero_3d,
        palette_id=palette.id,
        palette=palette,
        style_source=style_source,
        base_dominant_color=dominant,
        spline_url=accepted_spline_url,
        fallback_reason=fallback_reason,
        timestamp=datetime.now(timezone.utc).isoformat(),
    )
    atomic_write_text(run_dir.resolve() / "UI_UPGRADE.json", report.model_dump_json(indent=2))
    return report

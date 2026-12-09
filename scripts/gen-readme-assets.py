#!/usr/bin/env python3
"""Generate the README images (banner and task flow, dark and light) with the project's sans text as outlines.

GitHub serves README images through <img>, which cannot load web fonts, so every piece of text is converted to
SVG paths here. The output is plain geometry: no <text>, no font-family, no external references.

    python3 scripts/gen-readme-assets.py --fonts <font dir> [--out docs/assets]

The font directory holds one TrueType file each ending in -Regular.ttf, -Medium.ttf and -Bold.ttf (the three
weights drawn). It can also come from the README_FONTS_DIR environment variable. Needs fontTools
(pip install fonttools). Output is deterministic.
"""
import argparse
import math
import os
import random
import sys
from pathlib import Path
from xml.sax.saxutils import escape



def die(msg):
    print(f"gen-readme-assets: {msg}", file=sys.stderr)
    sys.exit(2)


try:
    from fontTools.pens.svgPathPen import SVGPathPen
    from fontTools.pens.transformPen import TransformPen
    from fontTools.ttLib import TTFont
except ImportError:
    die("fontTools is missing; run: pip install fonttools")

DEFAULT_OUT = Path(__file__).resolve().parent.parent / "docs" / "assets"
_fonts_dir = None
_cache = {}
RUNS = []  # (string, x, baseline y, size, width) of every run drawn; for layout checks


def font_path(w):
    found = sorted(Path(_fonts_dir).glob(f"*-{w}.ttf"))
    if len(found) != 1:
        die(f"need exactly one *-{w}.ttf in {_fonts_dir}, found {len(found)}")
    return found[0]


def font(w):
    if w not in _cache:
        _cache[w] = TTFont(str(font_path(w)))
    return _cache[w]


def text(s, x, y, size, weight="Regular", fill="#fff", tracking=0.0, anchor="start", opacity=1):
    """Return (<path> markup, width) for s drawn as outlines, baseline at y."""
    f = font(weight)
    upm = f["head"].unitsPerEm
    cmap = f.getBestCmap()
    gs = f.getGlyphSet()
    hmtx = f["hmtx"]
    sc = size / upm
    names = []
    for c in s:
        if ord(c) not in cmap:
            die(f"the {weight} font has no glyph for {c!r} in {s!r}")
        names.append(cmap[ord(c)])
    adv = [hmtx[n][0] + tracking * upm for n in names]
    width = sum(adv) * sc
    if anchor == "middle":
        x -= width / 2
    elif anchor == "end":
        x -= width
    d = []
    cx = 0
    for n, a in zip(names, adv):
        pen = SVGPathPen(gs)
        gs[n].draw(TransformPen(pen, (sc, 0, 0, -sc, x + cx * sc, y)))
        d.append(pen.getCommands())
        cx += a
    RUNS.append((s, x, y, size, width))
    op = "" if opacity == 1 else f' fill-opacity="{opacity}"'
    return f'<path fill="{fill}"{op} d="{" ".join(d)}"/>', width


# dark and light differ only here
THEMES = {
    "dark": dict(bg0="#0d0f14", bg1="#1b1e27", ink="#f3f4f7", sub="#a9afbd", dim="#6b7285",
                 node0="#eef1ff", node1="#9db0f5", glow="#9fb4ff", star="#ffffff",
                 you="#f2b33d", agent="#7c9cff", ring="#ffffff", chip="#ffffff", chipo=0.06, chipb=0.14),
    "light": dict(bg0="#f7f8fb", bg1="#e6e9f1", ink="#14161c", sub="#4a5162", dim="#7a8194",
                  node0="#2f3a6b", node1="#4762d1", glow="#6d82d6", star="#3b4256",
                  you="#9a6700", agent="#4762d1", ring="#1b1f2a", chip="#14161c", chipo=0.04, chipb=0.12),
}

TAGLINE = ["Plan it, approve it, and let a small team of agents", "build, review and merge it."]
BANNER_LABEL = "orch — plan it, approve it, and let a small team of agents build, review and merge it"
CHIPS = ["Claude Code plugin", "Plain-Markdown state", "Merges locally, never pushes"]


def constellation(t, p):
    """Right-hand banner art: a central node on tilted rings, satellite agent nodes (one amber: you)."""
    cx, cy, r, tilt = 1010, 206, 52, -14
    rings = [(214, 88), (156, 68)]
    # (ring index, angle in degrees, radius, who)
    sats = [(0, 22, 8, "you"), (0, 158, 6, "agent"), (0, 268, 7, "agent"), (1, 100, 6, "agent"), (1, 214, 5, "agent")]
    ca, sa = math.cos(math.radians(tilt)), math.sin(math.radians(tilt))
    pts = []
    for ri, deg, sr, who in sats:
        rx, ry = rings[ri]
        dx, dy = rx * math.cos(math.radians(deg)), ry * math.sin(math.radians(deg))
        pts.append((cx + dx * ca - dy * sa, cy + dx * sa + dy * ca, sr, who))
    defs = f"""<defs>
    <radialGradient id="{p}halo" cx="{cx}" cy="{cy}" r="{r*2.8}" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="{t['glow']}" stop-opacity="0.34"/>
      <stop offset="0.45" stop-color="{t['glow']}" stop-opacity="0.09"/>
      <stop offset="1" stop-color="{t['glow']}" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="{p}node" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="{t['node0']}"/><stop offset="1" stop-color="{t['node1']}"/>
    </linearGradient>
  </defs>"""
    out = [defs, f'<circle cx="{cx}" cy="{cy}" r="{r*2.8}" fill="url(#{p}halo)"/>']
    for (rx, ry), o in zip(rings, (0.09, 0.13)):
        out.append(f'<ellipse cx="{cx}" cy="{cy}" rx="{rx}" ry="{ry}" fill="none" stroke="{t["ring"]}" '
                   f'stroke-opacity="{o}" transform="rotate({tilt} {cx} {cy})"/>')
    for x, y, sr, who in pts:
        out.append(f'<line x1="{cx}" y1="{cy}" x2="{x:.1f}" y2="{y:.1f}" stroke="{t[who]}" stroke-opacity="0.28"/>')
    out.append(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="url(#{p}node)"/>')
    for x, y, sr, who in pts:
        out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{sr*2.2:.1f}" fill="{t[who]}" fill-opacity="0.16"/>'
                   f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{sr}" fill="{t[who]}"/>')
    return "\n  ".join(out)


def banner(theme):
    t = THEMES[theme]
    W, H = 1280, 420
    p = "b"  # ids only need to be unique inside one file
    rnd = random.Random(7)
    stars = []
    for _ in range(70):
        x, y = rnd.uniform(0, W), rnd.uniform(0, H)
        r, o = rnd.uniform(0.6, 1.7), rnd.uniform(0.12, 0.55)
        if 80 < x < 880 and 85 < y < 360:  # keep the text area clean
            continue
        stars.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r:.2f}" fill="{t["star"]}" opacity="{o:.2f}"/>')
    title, tw = text("orch", 96, 182, 112, "Bold", t["ink"], tracking=-0.02)
    dot = f'<circle cx="{96+tw+14:.1f}" cy="174" r="9" fill="{t["you"]}"/>'
    tag = "".join(text(l, 100, 236 + i * 38, 30, "Regular", t["sub"])[0] for i, l in enumerate(TAGLINE))
    chips = []
    cx = 100
    for label in CHIPS:
        lp, lw = text(label, cx + 16, 332, 18, "Medium", t["ink"], opacity=0.85)
        chips.append(f'<rect x="{cx}" y="305" width="{lw+32:.1f}" height="38" rx="19" fill="{t["chip"]}" '
                     f'fill-opacity="{t["chipo"]}" stroke="{t["chip"]}" stroke-opacity="{t["chipb"]}"/>{lp}')
        cx += lw + 32 + 10
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" role="img" aria-label="{escape(BANNER_LABEL)}">
  <defs><linearGradient id="{p}bg" x1="0" y1="0" x2="1" y2="1">
    <stop offset="0" stop-color="{t['bg0']}"/><stop offset="1" stop-color="{t['bg1']}"/></linearGradient>
    <clipPath id="{p}clip"><rect width="{W}" height="{H}" rx="24"/></clipPath></defs>
  <g clip-path="url(#{p}clip)">
  <rect width="{W}" height="{H}" fill="url(#{p}bg)"/>
  {''.join(stars)}
  {constellation(t, p)}
  {title}{dot}{tag}{''.join(chips)}
  </g>
</svg>
"""


# (title lines, sublabel lines, who): "you" boxes are amber, agent boxes blue
FLOW_STEPS = [
    (["You describe", "a task"], [], "you"),
    (["Plan"], [], "agent"),
    (["You approve"], [], "you"),
    (["Build"], ["in its own", "worktree"], "agent"),
    (["Review"], [], "agent"),
    (["Merged"], ["into your branch,", "local, never pushed"], "agent"),
]
FLOW_LOOPS = [(2, 1, "change it"), (4, 3, "issues")]  # (from box, back to box, label)
FLOW_LABEL = ("orch task flow: you describe a task, a planner writes a plan, you approve it (or change it and it "
              "is re-planned), agents build it in their own worktree, reviewers check it (issues go back to build), "
              "and it is merged into your branch locally, never pushed")


def flow(theme):
    t = THEMES[theme]
    W, H = 1280, 256
    TS, SS, TL, SL = 21, 16, 27, 21  # title size, sub size and their line heights
    pad, bh, by = 18, 108, 28
    widths = []
    for title, sub, who in FLOW_STEPS:
        w = max([text(l, 0, 0, TS, "Medium")[1] for l in title] + [text(l, 0, 0, SS, "Regular")[1] for l in sub])
        widths.append(max(w + 2 * pad, 128))
    margin = 24
    gap = (W - 2 * margin - sum(widths)) / (len(widths) - 1)
    xs, x = [], margin
    for w in widths:
        xs.append(x)
        x += w + gap
    out = []
    for i, (title, sub, who) in enumerate(FLOW_STEPS):
        c = t[who]
        bx, bw = xs[i], widths[i]
        out.append(f'<rect x="{bx:.1f}" y="{by}" width="{bw:.1f}" height="{bh}" rx="12" fill="{t["bg0"]}"/>'
                   f'<rect x="{bx:.1f}" y="{by}" width="{bw:.1f}" height="{bh}" rx="12" fill="{c}" fill-opacity="0.10" '
                   f'stroke="{c}" stroke-opacity="0.75" stroke-width="1.6"/>')
        block = len(title) * TL + (10 + len(sub) * SL if sub else 0)
        ty = by + (bh - block) / 2 + TL - 6  # baseline of the first title line
        for k, l in enumerate(title):
            out.append(text(l, bx + bw / 2, ty + k * TL, TS, "Medium", t["ink"], anchor="middle")[0])
        for k, l in enumerate(sub):
            out.append(text(l, bx + bw / 2, ty + (len(title) - 1) * TL + 10 + SL * (k + 1) - 3, SS, "Regular",
                            t["sub"], anchor="middle")[0])
        if i < len(FLOW_STEPS) - 1:
            ax = bx + bw + 8
            n = xs[i + 1] - 8 - ax
            out.append(f'<path d="M{ax:.1f} {by+bh/2} h{n:.1f} m-6 -6 l6 6 l-6 6" fill="none" stroke="{t["dim"]}" '
                       f'stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>')
    # loop-backs under the row: from the bottom of the later box to the bottom of the earlier one
    ly, r = by + bh + 40, 20
    for src, dst, label in FLOW_LOOPS:
        sx, dx = xs[src] + widths[src] / 2, xs[dst] + widths[dst] / 2
        out.append(f'<path d="M{sx:.1f} {by+bh+3} V{ly-r} q0 {r} -{r} {r} H{dx+r:.1f} q-{r} 0 -{r} -{r} V{by+bh+16}" '
                   f'fill="none" stroke="{t["dim"]}" stroke-width="2.2" stroke-linecap="round" stroke-dasharray="6 6"/>'
                   f'<path d="M{dx-6:.1f} {by+bh+11} l6 -7 l6 7" fill="none" stroke="{t["dim"]}" stroke-width="2.2" '
                   f'stroke-linecap="round" stroke-linejoin="round"/>')
        out.append(text(label, (sx + dx) / 2, ly + 26, SS + 1, "Regular", t["sub"], anchor="middle")[0])
    # key
    kx, ky = margin, H - 22
    for who, label in (("you", "you"), ("agent", "agents")):
        c = t[who]
        out.append(f'<rect x="{kx}" y="{ky-12}" width="16" height="16" rx="4" fill="{c}" fill-opacity="0.10" '
                   f'stroke="{c}" stroke-opacity="0.75" stroke-width="1.6"/>')
        tp, tw = text(label, kx + 26, ky + 1, SS, "Regular", t["sub"])
        out.append(tp)
        kx += 26 + tw + 28
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" role="img" aria-label="{escape(FLOW_LABEL)}">
  {''.join(out)}
</svg>
"""


def main():
    global _fonts_dir
    ap = argparse.ArgumentParser(description="Write the README banner and flow SVGs (text outlined to paths).")
    ap.add_argument("--fonts", default=os.environ.get("README_FONTS_DIR"),
                    help="directory with *-Regular.ttf, *-Medium.ttf, *-Bold.ttf (else env README_FONTS_DIR)")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="output directory (default: docs/assets)")
    args = ap.parse_args()
    if not args.fonts:
        die("no font directory; pass --fonts <dir> or set README_FONTS_DIR")
    _fonts_dir = args.fonts
    for w in ("Regular", "Medium", "Bold"):
        font_path(w)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for th in THEMES:
        for name, svg in ((f"banner-{th}.svg", banner(th)), (f"flow-{th}.svg", flow(th))):
            with open(out / name, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(svg)
    print(f"wrote 4 files to {out}")


if __name__ == "__main__":
    main()

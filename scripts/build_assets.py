#!/usr/bin/env python3
"""
Builds every image used in the profile README and saves it in assets/.

It runs in GitHub Actions (.github/workflows/build-assets.yml), so all the
images live inside this repository and never depend on outside services.

    python scripts/build_assets.py              # everything
    python scripts/build_assets.py --svg-only   # only the SVG files

To change a text, edit it here and push: the workflow rebuilds the images.
Needs: Node.js (npm), Python 3.10+ and "pip install playwright pillow fonttools brotli".
"""
import base64
import html
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "assets"
WORK = Path(tempfile.gettempdir()) / "readme-build"

# ---------------------------------------------------------------- palette
YELLOW = "#FFD500"
JS_YELLOW = "#F7DF1E"
BLACK = "#0B0B0B"
CARD = "#111111"
LINE = "#262626"
WHITE = "#F5F5F5"
MUTED = "#9A9A9A"
DIM = "#6B6B6B"

# ================================================================ helpers
def run(cmd, cwd=None, env=None, check=True):
    print("$", " ".join(cmd) if isinstance(cmd, list) else cmd, flush=True)
    return subprocess.run(cmd, cwd=cwd, env=env, check=check)


def esc(text):
    return html.escape(text, quote=True)


def clone(repo):
    dest = WORK / "src" / repo
    if not (dest / ".git").exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        run(["git", "clone", "-q", "--depth", "1", f"https://github.com/{repo}", str(dest)])
    return dest


# ================================================================== fonts
FONT_FILES = {
    # key: (npm package, file inside the package)
    "inter-900": ("@fontsource/inter@5", "files/inter-latin-900-normal.woff2"),
    "inter-800": ("@fontsource/inter@5", "files/inter-latin-800-normal.woff2"),
    "inter-700": ("@fontsource/inter@5", "files/inter-latin-700-normal.woff2"),
    "inter-600": ("@fontsource/inter@5", "files/inter-latin-600-normal.woff2"),
    "inter-500": ("@fontsource/inter@5", "files/inter-latin-500-normal.woff2"),
    "mono-500": ("@fontsource/jetbrains-mono@5", "files/jetbrains-mono-latin-500-normal.woff2"),
    "mono-800": ("@fontsource/jetbrains-mono@5", "files/jetbrains-mono-latin-800-normal.woff2"),
}
FALLBACK = {
    "inter": "'Inter','Segoe UI',Helvetica,Arial,sans-serif",
    "mono": "'JetBrains Mono',Consolas,'Liberation Mono',Menlo,monospace",
}
_fonts = {}


def load_fonts():
    from fontTools.ttLib import TTFont

    cache = WORK / "fonts"
    cache.mkdir(parents=True, exist_ok=True)
    for pkg in sorted({p for p, _ in FONT_FILES.values()}):
        name = pkg.rsplit("@", 1)[0].replace("@", "").replace("/", "-")
        target = cache / name
        if not target.exists():
            run(["npm", "pack", pkg, "--pack-destination", str(cache), "--silent"])
            tgz = sorted(cache.glob(f"{name}-*.tgz"))[-1]
            with tarfile.open(tgz) as tar:
                tar.extractall(cache / "tmp", filter="data")
            shutil.move(str(cache / "tmp" / "package"), target)
    for key, (pkg, rel) in FONT_FILES.items():
        name = pkg.rsplit("@", 1)[0].replace("@", "").replace("/", "-")
        path = cache / name / rel
        _fonts[key] = {"path": path, "tt": TTFont(path)}


def text_width(font, text, size, spacing=0.0):
    tt = _fonts[font]["tt"]
    cmap, hmtx = tt.getBestCmap(), tt["hmtx"]
    upm = tt["head"].unitsPerEm
    total = 0
    for ch in text:
        glyph = cmap.get(ord(ch), cmap.get(ord("?")))
        total += hmtx[glyph][0]
    return total * size / upm + spacing * max(len(text) - 1, 0)


def font_face(font, text):
    """@font-face with a subset of the font that only has the glyphs in "text"."""
    from fontTools import subset

    chars = "".join(sorted(set(text + " ")))
    opts = subset.Options()
    opts.flavor = "woff2"
    opts.layout_features = ["kern", "liga", "calt"]
    sub = subset.Subsetter(opts)
    from fontTools.ttLib import TTFont

    tt = TTFont(_fonts[font]["path"])
    sub.populate(text=chars)
    sub.subset(tt)
    buf = io.BytesIO()
    tt.flavor = "woff2"
    tt.save(buf)
    data = base64.b64encode(buf.getvalue()).decode()
    return f"@font-face{{font-family:'{font}';src:url(data:font/woff2;base64,{data}) format('woff2');}}"


class Svg:
    """Collects the text used by each font so only those glyphs get embedded."""

    def __init__(self, w, h, title):
        self.w, self.h, self.title = w, h, title
        self.parts, self.defs, self.used, self.css = [], [], {}, []

    def font(self, key):
        family = key.split("-")[0]
        return f"font-family:'{key}',{FALLBACK[family]}"

    def text(self, x, y, s, font, size, fill, spacing=0, anchor="start", extra=""):
        self.used[font] = self.used.get(font, "") + s
        ls = f"letter-spacing:{spacing}px;" if spacing else ""
        self.parts.append(
            f'<text x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}" fill="{fill}" '
            f'style="{self.font(font)};font-size:{size}px;{ls}" {extra}>{esc(s)}</text>'
        )

    def tspans(self, x, y, runs, font, size, spacing=0):
        """runs = [(text, fill), ...] on one line."""
        content = ""
        for s, fill in runs:
            self.used[font] = self.used.get(font, "") + s
            content += f'<tspan fill="{fill}">{esc(s)}</tspan>'
        ls = f"letter-spacing:{spacing}px;" if spacing else ""
        self.parts.append(
            f'<text x="{x:.1f}" y="{y:.1f}" style="{self.font(font)};font-size:{size}px;{ls}'
            f'white-space:pre" xml:space="preserve">{content}</text>'
        )

    def add(self, raw):
        self.parts.append(raw)

    def render(self):
        faces = "".join(font_face(k, v) for k, v in self.used.items())
        style = f"<style>{faces}{''.join(self.css)}</style>"
        defs = f"<defs>{''.join(self.defs)}</defs>" if self.defs else ""
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.w}" height="{self.h}" '
            f'viewBox="0 0 {self.w} {self.h}" role="img" aria-label="{esc(self.title)}">'
            f"<title>{esc(self.title)}</title>{style}{defs}{''.join(self.parts)}</svg>"
        )

    def save(self, name):
        path = OUT / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.render(), encoding="utf-8")
        print(f"  saved {path.relative_to(ROOT)} ({path.stat().st_size // 1024} KB)")


# ------------------------------------------------------------ small icons
def icon_dot(x, y, r, fill, pulse=False):
    anim = ""
    if pulse:
        anim = (
            f'<animate attributeName="opacity" values="1;.25;1" dur="1.6s" repeatCount="indefinite"/>'
        )
    return f'<circle cx="{x}" cy="{y}" r="{r}" fill="{fill}">{anim}</circle>'


def icon_arrow_ne(x, y, s, color, width=2):
    return (
        f'<path d="M{x} {y + s} L{x + s} {y} M{x + s * .3} {y} H{x + s} V{y + s * .7}" '
        f'fill="none" stroke="{color}" stroke-width="{width}" stroke-linecap="round" stroke-linejoin="round"/>'
    )


def icon_arrow_right(x, y, s, color, width=2):
    return (
        f'<path d="M{x} {y} H{x + s} M{x + s * .6} {y - s * .38} L{x + s} {y} L{x + s * .6} {y + s * .38}" '
        f'fill="none" stroke="{color}" stroke-width="{width}" stroke-linecap="round" stroke-linejoin="round"/>'
    )


def icon_check(x, y, s, color, width=2.4):
    return (
        f'<path d="M{x} {y + s * .55} L{x + s * .38} {y + s * .9} L{x + s} {y + s * .1}" fill="none" '
        f'stroke="{color}" stroke-width="{width}" stroke-linecap="round" stroke-linejoin="round"/>'
    )


def icon_lock(x, y, s, color):
    return (
        f'<rect x="{x + s * .12}" y="{y + s * .45}" width="{s * .76}" height="{s * .55}" rx="{s * .12}" fill="{color}"/>'
        f'<path d="M{x + s * .28} {y + s * .47} V{y + s * .3} a{s * .22} {s * .22} 0 0 1 {s * .44} 0 V{y + s * .47}" '
        f'fill="none" stroke="{color}" stroke-width="{s * .12}"/>'
    )


def icon_globe(x, y, s, color, width=1.8):
    c, r = (x + s / 2, y + s / 2), s / 2 - width / 2
    return (
        f'<g fill="none" stroke="{color}" stroke-width="{width}">'
        f'<circle cx="{c[0]}" cy="{c[1]}" r="{r}"/>'
        f'<ellipse cx="{c[0]}" cy="{c[1]}" rx="{r * .45}" ry="{r}"/>'
        f'<path d="M{x + width} {c[1]} H{x + s - width}"/></g>'
    )


def icon_mail(x, y, s, color, width=1.8):
    h = s * .74
    top = y + (s - h) / 2
    return (
        f'<g fill="none" stroke="{color}" stroke-width="{width}" stroke-linejoin="round">'
        f'<rect x="{x + width / 2}" y="{top}" width="{s - width}" height="{h}" rx="{s * .12}"/>'
        f'<path d="M{x + s * .1} {top + s * .12} L{x + s / 2} {top + h * .58} L{x + s * .9} {top + s * .12}"/></g>'
    )


SKILL_ICONS = None


def skill_icon(name):
    global SKILL_ICONS
    if SKILL_ICONS is None:
        SKILL_ICONS = clone("tandpfun/skill-icons") / "icons"
    return (SKILL_ICONS / f"{name}.svg").read_text(encoding="utf-8")


def nested_icon(name, x, y, size, prefix):
    """Puts a skill-icon (256x256) inside another SVG, with unique ids."""
    raw = skill_icon(name)
    inner = re.sub(r"^.*?<svg[^>]*>", "", raw, flags=re.S)
    inner = inner.rsplit("</svg>", 1)[0]
    inner = re.sub(r'id="([^"]+)"', lambda m: f'id="{prefix}{m.group(1)}"', inner)
    inner = re.sub(r"url[(]#([^)]+)[)]", lambda m: f"url(#{prefix}{m.group(1)})", inner)
    inner = re.sub(r'href="#([^"]+)"', lambda m: f'href="#{prefix}{m.group(1)}"', inner)
    return f'<svg x="{x}" y="{y}" width="{size}" height="{size}" viewBox="0 0 256 256">{inner}</svg>'


def glyph(name, x, y, size, color):
    """Only the white glyph of a skill-icon (no background), recolored."""
    raw = skill_icon(name)
    paths = re.findall(r'<path[^>]*fill="white"[^>]*/>', raw)
    paths = [p.replace('fill="white"', f'fill="{color}"') for p in paths]
    return (
        f'<svg x="{x}" y="{y}" width="{size}" height="{size}" viewBox="28 28 200 200">{"".join(paths)}</svg>'
    )


# ================================================================ header
def typing_keys(starts, steps, cycle):
    """Builds keyTimes/values for a discrete SMIL animation."""
    pts = {}
    for t, v in steps:
        pts[round(min(max(t / cycle, 0), 1), 5)] = v
    if 0 not in pts:
        pts[0] = steps[0][1] if steps[0][0] <= 0 else starts
    keys = sorted(pts)
    return ";".join(f"{k:g}" for k in keys), ";".join(str(pts[k]) for k in keys)


def build_header():
    w, h = 900, 300
    s = Svg(w, h, "Julio Cesar Viana — Full Stack Developer (Node.js), founder of FixFlow")
    s.defs.append(
        f'<clipPath id="card"><rect width="{w}" height="{h}" rx="20"/></clipPath>'
        f'<radialGradient id="glow" cx="80%" cy="10%" r="70%"><stop offset="0" stop-color="{YELLOW}" stop-opacity=".22"/>'
        f'<stop offset="1" stop-color="{YELLOW}" stop-opacity="0"/></radialGradient>'
        f'<linearGradient id="wave" x1="0" x2="1"><stop offset="0" stop-color="{JS_YELLOW}"/>'
        f'<stop offset=".5" stop-color="{YELLOW}"/><stop offset="1" stop-color="{JS_YELLOW}"/></linearGradient>'
        f'<pattern id="grid" width="30" height="30" patternUnits="userSpaceOnUse">'
        f'<path d="M30 0H0V30" fill="none" stroke="{YELLOW}" stroke-opacity=".07"/></pattern>'
    )
    s.add('<g clip-path="url(#card)">')
    s.add(f'<rect width="{w}" height="{h}" fill="{BLACK}"/>')
    s.add(f'<rect width="{w}" height="{h}" fill="url(#grid)"/>')
    s.add(f'<rect width="{w}" height="{h}" fill="url(#glow)"/>')

    # big "</>" on the right
    s.add(
        f'<g fill="none" stroke="{YELLOW}" stroke-width="9" stroke-linecap="round" stroke-linejoin="round" opacity=".2">'
        f'<path d="M738 92 L684 146 L738 200"/><path d="M806 92 L860 146 L806 200"/><path d="M786 78 L758 214"/>'
        f'<animate attributeName="opacity" values=".2;.32;.2" dur="4s" repeatCount="indefinite"/></g>'
    )

    # top bar
    s.text(44, 52, "~/julio-cesar-viana", "mono-500", 13, DIM)
    pill_txt = "OPEN TO WORK"
    pw = text_width("mono-800", pill_txt, 11, 1.5) + 44
    s.add(f'<rect x="{w - 44 - pw}" y="32" width="{pw}" height="28" rx="14" fill="{CARD}" stroke="{YELLOW}" stroke-opacity=".55"/>')
    s.add(icon_dot(w - 44 - pw + 17, 46, 4.5, YELLOW, pulse=True))
    s.text(w - 44 - pw + 29, 50, pill_txt, "mono-800", 11, YELLOW, spacing=1.5)

    # name + role
    s.tspans(42, 132, [("JULIO CESAR ", WHITE), ("VIANA", YELLOW)], "inter-900", 60, spacing=-1)
    s.text(44, 172, "Full Stack Developer (Node.js)  ·  Founder of FixFlow", "inter-600", 20, "#E6E6E6")

    # typing line
    lines = [
        "building FixFlow, a SaaS for small businesses",
        "learning cybersecurity and Python",
        "open to jobs (CLT/PJ) and freelance work",
        "coding from Goiânia, Brazil",
    ]
    size, x0, y0 = 17, 70, 222
    s.text(44, y0, "›", "mono-800", size + 2, YELLOW)
    cw = text_width("mono-500", "M", size)
    slot, cps = 4.6, 0.045
    cycle = slot * len(lines)
    cursor_steps = []
    for k, line in enumerate(lines):
        t0 = k * slot
        n = len(line)
        # visibility of the line
        if k == 0:
            vk, vv = f"0;{slot / cycle:g}", "1;0"
        else:
            vk, vv = f"0;{t0 / cycle:g};{(t0 + slot) / cycle:g}", "0;1;0"
            if k == len(lines) - 1:
                vk, vv = f"0;{t0 / cycle:g}", "0;1"
        width_steps = [(0, 0)] + [(t0 + i * cps, round(i * cw, 2)) for i in range(n + 1)]
        keys, vals = typing_keys(0, width_steps, cycle)
        s.defs.append(
            f'<clipPath id="t{k}"><rect x="{x0}" y="{y0 - 20}" width="0" height="28">'
            f'<animate attributeName="width" dur="{cycle}s" repeatCount="indefinite" calcMode="discrete" '
            f'keyTimes="{keys}" values="{vals}"/></rect></clipPath>'
        )
        s.add(f'<g opacity="{1 if k == 0 else 0}"><animate attributeName="opacity" dur="{cycle}s" '
              f'repeatCount="indefinite" calcMode="discrete" keyTimes="{vk}" values="{vv}"/>'
              f'<g clip-path="url(#t{k})">')
        s.text(x0, y0, line, "mono-500", size, "#D8D8D8")
        s.add("</g></g>")
        cursor_steps += [(t0 + i * cps, round(x0 + i * cw + 2, 2)) for i in range(n + 1)]
    keys, vals = typing_keys(x0, cursor_steps, cycle)
    s.add(
        f'<rect x="{x0}" y="{y0 - 15}" width="{cw * .62:.1f}" height="19" fill="{YELLOW}">'
        f'<animate attributeName="x" dur="{cycle}s" repeatCount="indefinite" calcMode="discrete" '
        f'keyTimes="{keys}" values="{vals}"/>'
        f'<animate attributeName="opacity" values="1;1;0;0" keyTimes="0;.5;.5;1" dur="1s" repeatCount="indefinite"/></rect>'
    )

    # animated waves at the bottom (period 300 so the loop is seamless)
    def wave(y, amp, period=300):
        d = f"M-{period} {y}"
        x = -period
        while x < w + period:
            d += f" q{period / 4} {-amp} {period / 2} 0 t{period / 2} 0"
            x += period
        return d + f" V{h + 10} H-{period} Z"

    s.add(f'<path d="{wave(268, 14)}" fill="{YELLOW}" fill-opacity=".28">'
          f'<animateTransform attributeName="transform" type="translate" from="0 0" to="300 0" dur="9s" repeatCount="indefinite"/></path>')
    s.add(f'<path d="{wave(280, 10)}" fill="url(#wave)">'
          f'<animateTransform attributeName="transform" type="translate" from="0 0" to="-300 0" dur="7s" repeatCount="indefinite"/></path>')
    s.add("</g>")
    s.save("header.svg")


# ============================================================ about card
def build_about():
    w = 900
    rows = [
        ("whoami", [("Julio Cesar Viana", WHITE), ("  ·  Full Stack Developer (Node.js)  ·  Goiânia, Brazil", "#CFCFCF")]),
        ("cat focus.txt", [("Back-end, APIs, databases and ", "#CFCFCF"), ("cybersecurity", YELLOW)]),
        ("fixflow --status", "STATUS"),
        ("languages --list", [("Portuguese ", WHITE), ("(native)", MUTED), ("   ·   English ", WHITE), ("(B2, upper-intermediate)", YELLOW)]),
        ("./open-to-work", "OPEN"),
    ]
    lh, top = 25, 78
    h = top + lh * (len(rows) * 2 + 1) + 8
    s = Svg(w, h, "About me: Julio Cesar Viana, Full Stack Developer (Node.js) from Goiânia, Brazil. "
                  "Focus: back-end, APIs, databases and cybersecurity. Building FixFlow. "
                  "Portuguese (native), English (B2). Open to jobs and freelance work.")
    s.add(f'<rect x=".5" y=".5" width="{w - 1}" height="{h - 1}" rx="16" fill="{BLACK}" stroke="{LINE}"/>')
    s.add(f'<path d="M.5 40 V16.5 a16 16 0 0 1 16 -16 H{w - 16.5} a16 16 0 0 1 16 16 V40 Z" fill="#151515"/>')
    s.add(f'<path d="M.5 40.5 H{w - .5}" stroke="{LINE}"/>')
    for i, c in enumerate([YELLOW, "#8C7A14", "#3A3A3A"]):
        s.add(icon_dot(24 + i * 20, 20.5, 6, c))
    s.text(w / 2, 25, "julio@github: ~", "mono-500", 12.5, DIM, anchor="middle")

    size = 14.5
    cw = text_width("mono-500", "M", size)
    prompt = [("julio@dev", YELLOW), (":", WHITE), ("~", MUTED), ("$ ", WHITE)]
    prompt_w = text_width("mono-500", "julio@dev:~$ ", size)
    t, y = 0.4, top
    for i, (cmd, out) in enumerate(rows):
        # prompt line
        s.add(f'<g opacity="0"><set attributeName="opacity" to="1" begin="{t:.2f}s" fill="freeze"/>')
        s.tspans(28, y, prompt, "mono-500", size)
        n = len(cmd)
        dur = n * 0.045
        vals = ";".join(f"{j * cw:.2f}" for j in range(n + 1))
        s.defs.append(
            f'<clipPath id="c{i}"><rect x="{28 + prompt_w}" y="{y - 16}" width="0" height="22">'
            f'<animate attributeName="width" begin="{t + .25:.2f}s" dur="{dur:.2f}s" calcMode="discrete" '
            f'values="{vals}" fill="freeze"/></rect></clipPath>'
        )
        s.add(f'<g clip-path="url(#c{i})">')
        s.text(28 + prompt_w, y, cmd, "mono-800", size, WHITE)
        s.add("</g></g>")
        t += 0.25 + dur + 0.25
        y += lh
        # output line
        s.add(f'<g opacity="0"><set attributeName="opacity" to="1" begin="{t:.2f}s" fill="freeze"/>')
        if out == "STATUS":
            s.add(icon_dot(34, y - 5, 4.5, "#3DDC84", pulse=True))
            s.text(46, y, "ONLINE", "mono-800", size, "#3DDC84")
            s.text(46 + text_width("mono-800", "ONLINE  ", size), y,
                   "Management SaaS for small businesses", "mono-500", size, "#CFCFCF")
            xa = 46 + text_width("mono-500", "ONLINE  Management SaaS for small businesses  ", size)
            s.add(icon_arrow_right(xa, y - 5, 14, MUTED, 1.6))
            s.text(xa + 22, y, "fixflow.app.br", "mono-800", size, YELLOW)
        elif out == "OPEN":
            s.add(icon_check(29, y - 13, 13, YELLOW))
            s.tspans(50, y, [("Jobs ", WHITE), ("(CLT / PJ)", MUTED), (" and freelance projects", WHITE)], "mono-500", size)
        else:
            s.tspans(28, y, out, "mono-500", size)
        s.add("</g>")
        t += 0.35
        y += lh
    # last prompt with blinking cursor
    s.add(f'<g opacity="0"><set attributeName="opacity" to="1" begin="{t:.2f}s" fill="freeze"/>')
    s.tspans(28, y, prompt, "mono-500", size)
    s.add(f'<rect x="{28 + prompt_w + 1}" y="{y - 13}" width="{cw * .62:.1f}" height="17" fill="{YELLOW}">'
          f'<animate attributeName="opacity" values="1;1;0;0" keyTimes="0;.5;.5;1" dur="1s" repeatCount="indefinite"/></rect></g>')
    s.save("about.svg")


# ========================================================= section titles
SECTIONS = [
    ("about", "01", "ABOUT ME", "whoami"),
    ("featured", "02", "FEATURED PROJECT", "fixflow.app.br"),
    ("projects", "03", "MORE PROJECTS", "ls ./projects"),
    ("stack", "04", "TECH STACK", "cat stack.json"),
    ("now", "05", "RIGHT NOW", "status --now"),
    ("activity", "06", "GITHUB ACTIVITY", "git log --graph"),
    ("contact", "07", "LET'S CONNECT", "ping julio"),
]


def build_sections():
    for slug, num, title, hint in SECTIONS:
        w, h = 900, 54
        s = Svg(w, h, title.title())
        s.defs.append(
            f'<linearGradient id="fade" x1="0" x2="1"><stop offset="0" stop-color="{YELLOW}" stop-opacity=".9"/>'
            f'<stop offset="1" stop-color="{YELLOW}" stop-opacity="0"/></linearGradient>'
        )
        s.add(f'<rect x=".5" y=".5" width="{w - 1}" height="{h - 1}" rx="12" fill="{CARD}" stroke="{LINE}"/>')
        s.add(f'<rect x="10" y="10" width="54" height="34" rx="8" fill="{YELLOW}"/>')
        s.text(37, 33, num, "mono-800", 16, "#111", anchor="middle")
        s.text(82, 33.5, title, "inter-800", 17, WHITE, spacing=2.5)
        tw = 82 + text_width("inter-800", title, 17, 2.5) + 18
        hint_txt = f"// {hint}"
        hw = text_width("mono-500", hint_txt, 12.5)
        line_end = w - 30 - hw - 16
        if line_end - tw > 40:
            s.add(f'<rect x="{tw:.1f}" y="26" width="{line_end - tw:.1f}" height="2" rx="1" fill="url(#fade)"/>')
        s.text(w - 28, 31.5, hint_txt, "mono-500", 12.5, DIM, anchor="end")
        s.save(f"sections/{slug}.svg")


# ================================================================ buttons
def button(name, label, style, icon=None, title=None):
    size, sp = 12, 1.6
    tw = text_width("inter-800", label, size, sp)
    pad, iw = 18, (22 if icon else 0)
    w, h = round(pad * 2 + iw + tw), 38
    s = Svg(w, h, title or label.title())
    if style == "yellow":
        bg, fg, stroke = YELLOW, "#111111", YELLOW
    elif style == "muted":
        bg, fg, stroke = CARD, MUTED, "#333333"
    else:
        bg, fg, stroke = CARD, WHITE, "#3A3A3A"
    s.add(f'<rect x=".5" y=".5" width="{w - 1}" height="{h - 1}" rx="10" fill="{bg}" stroke="{stroke}"/>')
    ix, iy = pad, (h - 15) / 2
    icon_color = "#111111" if style == "yellow" else (MUTED if style == "muted" else YELLOW)
    if icon == "arrow":
        s.add(icon_arrow_ne(ix + 1, iy + 1, 12, icon_color, 2.2))
    elif icon == "github":
        s.add(glyph("Github-Dark", ix - 1, iy - 1, 17, icon_color))
    elif icon == "lock":
        s.add(icon_lock(ix, iy, 15, icon_color))
    elif icon == "dot":
        s.add(icon_dot(ix + 6, h / 2, 4.5, "#3DDC84" if name == "production" else icon_color, pulse=True))
    s.text(pad + iw, h / 2 + 4.3, label, "inter-800", size, fg, spacing=sp)
    s.save(f"buttons/{name}.svg")


def build_buttons():
    button("live", "LIVE DEMO", "yellow", "arrow", "Live demo")
    button("code", "SOURCE CODE", "dark", "github", "Source code")
    button("private", "PRIVATE CODE", "muted", "lock", "Private code")
    button("production", "IN PRODUCTION", "dark", "dot", "In production")
    button("development", "IN DEVELOPMENT", "muted", "dot", "In development")


def social(name, label, style, icon):
    size, sp = 13, 1.2
    tw = text_width("inter-800", label, size, sp)
    w, h = round(20 + 24 + tw + 22), 44
    s = Svg(w, h, label.title())
    yellow = style == "yellow"
    bg, fg = (YELLOW, "#111111") if yellow else (CARD, WHITE)
    ic = "#111111" if yellow else YELLOW
    s.add(f'<rect x=".5" y=".5" width="{w - 1}" height="{h - 1}" rx="12" fill="{bg}" stroke="{YELLOW if yellow else "#3A3A3A"}"/>')
    x, y, sz = 18, (h - 18) / 2, 18
    if icon in ("Github-Dark", "LinkedIn", "Instagram"):
        s.add(glyph(icon, x, y, sz, ic))
    elif icon == "globe":
        s.add(icon_globe(x, y, sz, ic))
    elif icon == "mail":
        s.add(icon_mail(x, y, sz, ic))
    s.text(20 + 24, h / 2 + 4.6, label, "inter-800", size, fg, spacing=sp)
    s.save(f"social/{name}.svg")


def build_social():
    social("github", "GITHUB", "dark", "Github-Dark")
    social("linkedin", "LINKEDIN", "yellow", "LinkedIn")
    social("instagram", "INSTAGRAM", "dark", "Instagram")
    social("portfolio", "PORTFOLIO", "yellow", "globe")
    social("email", "EMAIL", "dark", "mail")


# ============================================================= tech stack
STACK = [
    ("DAILY USE", "what I use every day", [
        ("JavaScript", "JavaScript"), ("NodeJS-Dark", "Node.js"), ("HTML", "HTML"), ("CSS", "CSS"),
        ("Git", "Git"), ("Github-Dark", "GitHub"), ("VSCode-Dark", "VS Code")]),
    ("ALSO USED", "in real projects", [
        ("ExpressJS-Dark", "Express"), ("Vite-Dark", "Vite"), ("Python-Dark", "Python"),
        ("MySQL-Dark", "MySQL"), ("Vercel-Dark", "Vercel"), ("GithubActions-Dark", "Actions")]),
    ("LEARNING NOW", "my next steps", [
        ("TypeScript", "TypeScript"), ("NextJS-Dark", "Next.js"), ("React-Dark", "React"),
        ("TailwindCSS-Dark", "Tailwind"), ("Supabase-Dark", "Supabase"), ("Linux-Dark", "Linux"), ("Bash-Dark", "Bash")]),
]
INTEGRATIONS = ["Mercado Pago", "Resend", "Groq", "Claude API", "Claude Code", "Render"]


def build_stack():
    w = 900
    label_w, isz, step = 190, 46, 92
    row_h = 92
    h = 24 + row_h * len(STACK) + 70
    s = Svg(w, h, "Tech stack: " + ", ".join(n for _, _, items in STACK for _, n in items)
            + ". Integrations: " + ", ".join(INTEGRATIONS))
    s.add(f'<rect x=".5" y=".5" width="{w - 1}" height="{h - 1}" rx="16" fill="{BLACK}" stroke="{LINE}"/>')
    y = 24
    for r, (label, sub, items) in enumerate(STACK):
        if r:
            s.add(f'<path d="M24 {y - 6.5} H{w - 24}" stroke="{LINE}" stroke-dasharray="3 5"/>')
        s.text(28, y + 32, label, "mono-800", 12.5, YELLOW, spacing=1.6)
        s.text(28, y + 52, sub, "inter-500", 12.5, DIM)
        for i, (icon, name) in enumerate(items):
            cx = label_w + i * step + step / 2
            s.add(f'<g><animateTransform attributeName="transform" type="translate" values="0 0;0 -3;0 0" '
                  f'dur="3s" begin="{(r * 7 + i) * .18:.2f}s" repeatCount="indefinite"/>')
            s.add(nested_icon(icon, cx - isz / 2, y + 6, isz, f"i{r}{i}_"))
            s.add("</g>")
            s.text(cx, y + 72, name, "inter-600", 11.5, "#BDBDBD", anchor="middle")
        y += row_h
    s.add(f'<path d="M24 {y - 6.5} H{w - 24}" stroke="{LINE}" stroke-dasharray="3 5"/>')
    s.text(28, y + 33, "INTEGRATIONS", "mono-800", 12.5, YELLOW, spacing=1.6)
    x = label_w
    for name in INTEGRATIONS:
        cw = text_width("inter-600", name, 12.5) + 26
        s.add(f'<rect x="{x}" y="{y + 14}" width="{cw:.1f}" height="28" rx="14" fill="{CARD}" stroke="#333"/>')
        s.text(x + cw / 2, y + 32.5, name, "inter-600", 12.5, "#E0E0E0", anchor="middle")
        x += cw + 9
    s.save("stack.svg")


# ================================================================= footer
def build_footer():
    w, h = 900, 190
    s = Svg(w, h, "Great software isn't just built. It's engineered.")
    s.defs.append(
        f'<clipPath id="card"><rect width="{w}" height="{h}" rx="20"/></clipPath>'
        f'<linearGradient id="wave" x1="0" x2="1"><stop offset="0" stop-color="{JS_YELLOW}"/>'
        f'<stop offset=".5" stop-color="{YELLOW}"/><stop offset="1" stop-color="{JS_YELLOW}"/></linearGradient>'
        f'<pattern id="grid" width="30" height="30" patternUnits="userSpaceOnUse">'
        f'<path d="M30 0H0V30" fill="none" stroke="{YELLOW}" stroke-opacity=".06"/></pattern>'
    )
    s.add('<g clip-path="url(#card)">')
    s.add(f'<rect width="{w}" height="{h}" fill="{BLACK}"/><rect width="{w}" height="{h}" fill="url(#grid)"/>')

    def wave(y, amp, period=300):
        d, x = f"M-{period} {y}", -period
        while x < w + period:
            d += f" q{period / 4} {amp} {period / 2} 0 t{period / 2} 0"
            x += period
        return d + f" V-10 H-{period} Z"

    s.add(f'<path d="{wave(26, 12)}" fill="{YELLOW}" fill-opacity=".28">'
          f'<animateTransform attributeName="transform" type="translate" from="0 0" to="-300 0" dur="9s" repeatCount="indefinite"/></path>')
    s.add(f'<path d="{wave(16, 9)}" fill="url(#wave)">'
          f'<animateTransform attributeName="transform" type="translate" from="0 0" to="300 0" dur="7s" repeatCount="indefinite"/></path>')
    s.text(w / 2, 92, "“Great software isn't just built.", "inter-800", 26, WHITE, anchor="middle")
    s.text(w / 2, 126, "It's engineered.”", "inter-800", 26, YELLOW, anchor="middle")
    status = "build: success   ·   motivation: 100%   ·   thanks for visiting!"
    s.text(w / 2, 165, status, "mono-500", 12.5, DIM, anchor="middle")
    s.add("</g>")
    s.save("footer.svg")


# ============================================================ screenshots
SHOTS = [
    # name, repo, how to serve, folder inside the repo, url shown in the frame, color scheme, height
    ("portfolio", "JulioCesarViana20/Portfolio", "static", ".", "juliocesarvianaportifolio.me", "dark", 700),
    ("ingles-sem-fronteiras", "JulioCesarViana20/InglesSemFronteiras", "next", ".", "inglês sem fronteiras · preview", "light", 700),
    ("connect-life", "JulioCesarViana20/ConnectLifeEletronics", "static", "public", "connectlifeeletronics.onrender.com", "light", 700),
    ("tuba-brasil", "JulioCesarViana20/Tuba-Brasil", "node", ".", "tuba-brasil.onrender.com", "light", 630),
]


def wait_http(url, timeout=240):
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(url, timeout=10) as r:
                if r.status < 500:
                    return True
        except Exception:
            time.sleep(2)
    return False


def start_server(kind, folder, port):
    env = dict(os.environ, PORT=str(port), NODE_ENV="development")
    log = open(WORK / f"server-{port}.log", "w")
    if kind == "static":
        cmd = [sys.executable, "-m", "http.server", str(port), "--directory", str(folder)]
    elif kind == "node":
        cmd = ["node", "server.js"]
    elif kind == "next":
        # fake keys: only the public pages are opened, nothing talks to Supabase or Resend
        env_lines = [
            f"NEXT_PUBLIC_SITE_URL=http://localhost:{port}",
            "NEXT_PUBLIC_SUPABASE_URL=http://127.0.0.1:54321",
            "NEXT_PUBLIC_SUPABASE_ANON_KEY=preview-only",
            "SUPABASE_SERVICE_ROLE_KEY=preview-only",
            "RESEND_API_KEY=re_preview",
            "EMAIL_FROM=Preview <preview@example.com>",
            "ESCOLA_EMAIL_NOTIFICACOES=preview@example.com",
        ]
        (folder / ".env.local").write_text(os.linesep.join(env_lines) + os.linesep)
        if not (folder / "node_modules").exists():
            run(["npm", "ci", "--no-audit", "--no-fund", "--loglevel=error"], cwd=folder)
        cmd = ["npx", "next", "dev", "-p", str(port)]
    return subprocess.Popen(cmd, cwd=folder, env=env, stdout=log, stderr=subprocess.STDOUT,
                            start_new_session=True)


def stop_server(proc):
    try:
        os.killpg(proc.pid, 15)
        proc.wait(timeout=15)
    except Exception:
        pass


def pil_font(key, size):
    from PIL import ImageFont
    from fontTools.ttLib import TTFont

    ttf = WORK / f"{key}.ttf"
    if not ttf.exists():
        tt = TTFont(_fonts[key]["path"])
        tt.flavor = None
        tt.save(ttf)
    return ImageFont.truetype(str(ttf), size)


def rounded_mask(size, radius):
    from PIL import Image, ImageDraw

    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, size[0] - 1, size[1] - 1], radius=radius, fill=255)
    return mask


def frame(shot, url_text, out_name, width=1000):
    """Puts a screenshot inside a dark browser window, in the README colors."""
    from PIL import Image, ImageDraw

    sc = 2  # draw at 2x and scale down for smooth edges
    W = width * sc
    shot = shot.convert("RGB")
    sh = round(shot.height * W / shot.width)
    shot = shot.resize((W, sh), Image.LANCZOS)
    bar = 46 * sc
    H = bar + sh
    win = Image.new("RGB", (W, H), "#151515")
    d = ImageDraw.Draw(win)
    for i, c in enumerate([YELLOW, "#8C7A14", "#3A3A3A"]):
        cx, cy, r = (24 + i * 20) * sc, bar // 2, 6 * sc
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=c)
    font = pil_font("mono-500", 13 * sc)
    tw = d.textlength(url_text, font=font)
    pw = tw + 58 * sc
    px0, py0 = (W - pw) / 2, 10 * sc
    d.rounded_rectangle([px0, py0, px0 + pw, bar - 10 * sc], radius=13 * sc, fill="#0B0B0B", outline="#2A2A2A", width=sc)
    lx, ly, ls = px0 + 18 * sc, bar / 2 - 6 * sc, 12 * sc
    d.rounded_rectangle([lx, ly + ls * .45, lx + ls * .8, ly + ls], radius=2 * sc, fill=YELLOW)
    d.arc([lx + ls * .14, ly, lx + ls * .66, ly + ls * .7], 180, 360, fill=YELLOW, width=2 * sc)
    d.text((lx + 22 * sc, bar / 2), url_text, font=font, fill="#A8A8A8", anchor="lm")
    d.line([0, bar - 1, W, bar - 1], fill="#262626", width=sc)
    win.paste(shot, (0, bar))
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    img.paste(win, (0, 0), rounded_mask((W, H), 16 * sc))
    ImageDraw.Draw(img).rounded_rectangle([0, 0, W - 1, H - 1], radius=16 * sc, outline="#2E2E2E", width=2 * sc)
    img = img.resize((width, round(H / sc)), Image.LANCZOS)
    path = OUT / "projects" / out_name
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, optimize=True)
    print(f"  saved {path.relative_to(ROOT)} ({path.stat().st_size // 1024} KB)")


def build_fixflow_card():
    """FixFlow's code is private: use the dashboard image from the Portfolio repo (fictional data)."""
    from PIL import Image, ImageChops, ImageDraw, ImageFilter

    src = clone("JulioCesarViana20/Portfolio") / "assets/images/fixflow-painel.webp"
    shot = Image.open(src).convert("RGB")
    pad = 34
    W, H = shot.width + pad * 2, shot.height + pad * 2
    glow = Image.new("RGB", (W, H), BLACK)
    ImageDraw.Draw(glow).ellipse([W * .25, H * .05, W * 1.1, H * .9], fill="#3A3000")
    base = glow.filter(ImageFilter.GaussianBlur(90))
    layer = Image.new("RGB", (W, H), "#000000")
    layer.paste(shot, (pad, pad))
    base = ImageChops.lighter(base, layer)  # the image's black background takes the glow
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    img.paste(base, (0, 0), rounded_mask((W, H), 18))
    ImageDraw.Draw(img).rounded_rectangle([0, 0, W - 1, H - 1], radius=18, outline="#2E2E2E", width=2)
    path = OUT / "projects" / "fixflow.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, optimize=True)
    print(f"  saved {path.relative_to(ROOT)} ({path.stat().st_size // 1024} KB)")


def build_screenshots():
    from PIL import Image
    from playwright.sync_api import sync_playwright

    try:
        build_fixflow_card()
    except Exception as e:  # keep the old image if something fails
        print("  ! fixflow:", e)

    with sync_playwright() as p:
        launch = {"args": ["--use-gl=swiftshader", "--enable-webgl", "--ignore-gpu-blocklist"]}
        if os.environ.get("CHROME_PATH"):
            launch["executable_path"] = os.environ["CHROME_PATH"]
        browser = p.chromium.launch(**launch)
        for i, (name, repo, kind, sub, url_text, scheme, height) in enumerate(SHOTS):
            port = 4100 + i
            proc = None
            try:
                folder = clone(repo) / sub
                proc = start_server(kind, folder, port)
                if not wait_http(f"http://localhost:{port}/"):
                    raise RuntimeError("server did not start")
                page = browser.new_page(viewport={"width": 1280, "height": 720}, color_scheme=scheme,
                                        device_scale_factor=1.5)
                page.goto(f"http://localhost:{port}/", wait_until="networkidle", timeout=180000)
                page.add_style_tag(content="nextjs-portal{display:none!important}")
                page.wait_for_timeout(5000)
                png = page.screenshot(clip={"x": 0, "y": 0, "width": 1280, "height": height})
                page.close()
                frame(Image.open(io.BytesIO(png)), url_text, f"{name}.png")
            except Exception as e:
                print(f"  ! {name}: {e}")
            finally:
                if proc:
                    stop_server(proc)
        browser.close()


# =================================================================== main
def main():
    WORK.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    load_fonts()
    print("SVG files:")
    build_header()
    build_about()
    build_sections()
    build_buttons()
    build_social()
    build_stack()
    build_footer()
    if "--svg-only" not in sys.argv:
        print("Screenshots:")
        build_screenshots()


if __name__ == "__main__":
    main()

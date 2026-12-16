"""
Renders the real output of demo_agent_lifecycle.py as an animated terminal GIF (docs/demo.gif).

Nothing here is mocked up: the script runs the demo, captures its ANSI output and replays it chapter by
chapter.  Needs Pillow and a monospace TTF (DejaVu Sans Mono by default).

    python tools/make_demo_gif.py [--tests 150]
"""
import argparse
import os
import re
import subprocess
import sys
from typing import List, Tuple

from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "demo.gif")
FONT = os.environ.get("AMBIT_GIF_FONT", "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf")
FONT_B = os.environ.get("AMBIT_GIF_FONT_BOLD", "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf")

COLS, ROWS, FS = 104, 14, 15
BG, FG, BAR = (22, 24, 33), (205, 211, 222), (38, 41, 56)
PALETTE = {"31": (255, 107, 107), "32": (95, 220, 130), "33": (250, 204, 90), "36": (90, 200, 250)}
DIM = (120, 128, 148)

ANSI = re.compile(r"\x1b\[([0-9;]*)m")
Segment = Tuple[str, Tuple[int, int, int], bool]


def parse(line: str) -> List[Segment]:
    segs: List[Segment] = []
    color, bold, pos = FG, False, 0
    for m in ANSI.finditer(line):
        if m.start() > pos:
            segs.append((line[pos:m.start()], color, bold))
        for code in (m.group(1) or "0").split(";"):
            if code in ("0", ""):
                color, bold = FG, False
            elif code == "1":
                bold = True
            elif code == "2":
                color = DIM
            elif code in PALETTE:
                color = PALETTE[code]
        pos = m.end()
    if pos < len(line):
        segs.append((line[pos:], color, bold))
    return segs


def clip(segs: List[Segment], width: int) -> List[Segment]:
    out, used = [], 0
    for text, color, bold in segs:
        if used + len(text) > width:
            out.append((text[: max(width - used - 1, 0)] + "…", color, bold))
            return out
        out.append((text, color, bold))
        used += len(text)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tests", type=int, default=0, help="number of passing tests to show on the end card")
    args = ap.parse_args()

    raw = subprocess.run([sys.executable, os.path.join(ROOT, "demo_agent_lifecycle.py")], capture_output=True, text=True,
                         cwd=ROOT, check=True).stdout
    lines = raw.split("\n")
    chapters: List[List[str]] = []
    for ln in lines:
        plain = ANSI.sub("", ln)
        if re.match(r"^\[\d\]", plain):
            chapters.append([ln])
        elif chapters and plain.strip() and not plain.startswith("Done."):
            chapters[-1].append(ln)

    f, fb = ImageFont.truetype(FONT, FS), ImageFont.truetype(FONT_B, FS)
    cw = int(f.getlength("M"))
    lh = FS + 7
    W, H = cw * COLS + 40, lh * ROWS + 70
    frames: List[Image.Image] = []
    durations: List[int] = []

    def canvas(title: str = "ambit  -  python demo_agent_lifecycle.py") -> Tuple[Image.Image, ImageDraw.ImageDraw]:
        img = Image.new("RGB", (W, H), BG)
        d = ImageDraw.Draw(img)
        d.rectangle([0, 0, W, 34], fill=BAR)
        for i, c in enumerate(((255, 95, 86), (255, 189, 46), (39, 201, 63))):
            d.ellipse([14 + i * 22, 11, 26 + i * 22, 23], fill=c)
        d.text((W // 2 - len(title) * cw // 2, 8), title, font=f, fill=DIM)
        return img, d

    def draw_lines(d: ImageDraw.ImageDraw, rendered: List[List[Segment]]) -> None:
        y = 48
        for segs in rendered:
            x = 20
            for text, color, bold in clip(segs, COLS):
                d.text((x, y), text, font=fb if bold else f, fill=color)
                x += cw * len(text)
            y += lh

    def add(img: Image.Image, ms: int) -> None:
        frames.append(img)
        durations.append(ms)

    # intro card
    img, d = canvas()
    card = [("", FG, False), ("   AMBIT", PALETTE["36"], True), ("", FG, False),
            ("   The policy, trust and liability layer between AI agents and payments.", FG, False), ("", FG, False),
            ("   • cryptographic agent identity      • buyer-owned limits & step-up approval", DIM, False),
            ("   • budgeted mandates                 • verifiable-intent receipts (offline-verifiable)", DIM, False),
            ("   • idempotent payment lifecycle      • reconciliation, circuit breaker, dispute evidence", DIM, False),
            ("", FG, False), ("   Real output of  python demo_agent_lifecycle.py  (no keys, no network)", PALETTE["33"], False)]
    draw_lines(d, [[c] for c in card])
    add(img, 3200)

    for chapter in chapters:
        shown: List[List[Segment]] = []
        for i, ln in enumerate(chapter):
            shown.append(parse(ln))
            img, d = canvas()
            draw_lines(d, shown[-ROWS:])
            last = i == len(chapter) - 1
            add(img, 700 if i == 0 else (2200 if last else 330))

    # end card
    img, d = canvas()
    end = [("", FG, False), ("   ✓  Every step ran through ONE pipeline:", PALETTE["32"], True),
           ("      HTTP /chat  ·  buyer approvals  ·  merchant approval queue  ·  MCP server", FG, False), ("", FG, False)]
    if args.tests:
        end.append((f"   ✓  {args.tests} automated tests passing", PALETTE["32"], True))
    end += [("   ✓  github.com/Saparajeeta/Ambit", PALETTE["32"], True), ("", FG, False),
            ("   AI proposes. Code disposes. Buyers consent. Receipts prove it.", PALETTE["36"], True)]
    draw_lines(d, [[c] for c in end])
    add(img, 4500)

    pal = [im.convert("P", palette=Image.ADAPTIVE, colors=96) for im in frames]
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    pal[0].save(OUT, save_all=True, append_images=pal[1:], duration=durations, loop=0, optimize=True, disposal=1)
    print(f"wrote {OUT}: {len(frames)} frames, {os.path.getsize(OUT) / 1e6:.2f} MB, {sum(durations) / 1000:.1f}s")


if __name__ == "__main__":
    main()

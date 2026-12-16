"""
Builds docs/dashboard-tour.gif from the real dashboard screenshots in docs/screenshots/ (cross-fade + captions).

    python tools/make_dashboard_gif.py
"""
import os
from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHOTS = os.path.join(ROOT, "docs", "screenshots")
OUT = os.path.join(ROOT, "docs", "dashboard-tour.gif")
FONT_B = os.environ.get("AMBIT_GIF_FONT_BOLD", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
FONT = os.environ.get("AMBIT_GIF_FONT", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")

SLIDES = [
    ("commerce.png", "Commerce", "An AI agent proposes a cart. Every check is shown before the decision."),
    ("buyer_app.png", "Buyer App", "The human's own controls: limits, approvals with a one-time code, panic button."),
    ("buyer_frozen.png", "Freeze", "One click and every agent acting for the buyer is stopped."),
    ("insights.png", "Insights", "Agent GMV, approval rate and the value of carts Ambit blocked."),
    ("wind_tunnel.png", "Wind Tunnel", "Test AI-rewritten product listings against synthetic buyers before going live."),
]
W, H, BAR = 1100, 560, 64
HOLD_MS, FADE_STEPS, FADE_MS = 2600, 6, 70


def slide(fname: str, title: str, caption: str) -> Image.Image:
    shot = Image.open(os.path.join(SHOTS, fname)).convert("RGB")
    shot = shot.resize((W, int(shot.height * W / shot.width)), Image.LANCZOS)
    canvas = Image.new("RGB", (W, H), (255, 255, 255))
    canvas.paste(shot.crop((0, 0, W, H - BAR)), (0, 0))
    d = ImageDraw.Draw(canvas)
    d.rectangle([0, H - BAR, W, H], fill=(14, 22, 40))
    d.rectangle([0, H - BAR, 6, H], fill=(59, 130, 246))
    d.text((24, H - BAR + 11), title, font=ImageFont.truetype(FONT_B, 20), fill=(255, 255, 255))
    d.text((24, H - BAR + 37), caption, font=ImageFont.truetype(FONT, 15), fill=(170, 184, 210))
    return canvas


def main() -> None:
    imgs = [slide(*s) for s in SLIDES]
    frames, durations = [], []
    for i, im in enumerate(imgs):
        frames.append(im)
        durations.append(HOLD_MS)
        nxt = imgs[(i + 1) % len(imgs)]
        for k in range(1, FADE_STEPS):
            frames.append(Image.blend(im, nxt, k / FADE_STEPS))
            durations.append(FADE_MS)
    pal = [f.convert("P", palette=Image.ADAPTIVE, colors=128) for f in frames]
    pal[0].save(OUT, save_all=True, append_images=pal[1:], duration=durations, loop=0, optimize=True, disposal=1)
    print(f"wrote {OUT}: {len(frames)} frames, {os.path.getsize(OUT) / 1e6:.2f} MB")


if __name__ == "__main__":
    main()

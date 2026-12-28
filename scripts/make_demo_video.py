from __future__ import annotations

from pathlib import Path
import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

OUT_DIR = Path("/Users/dhruvaryaman/.gemini/antigravity/scratch/savestate")
ART_DIR = Path("/Users/dhruvaryaman/.gemini/antigravity/brain/902b656f-df2e-4e16-8529-6aabd897bc1d")

W, H = 1440, 900
FPS = 24

BG = (8, 9, 10)
PANEL = (16, 17, 19)
LINE = (39, 43, 50)
FG = (244, 245, 246)
MUTED = (138, 144, 156)
GREEN = (61, 214, 140)
BLUE = (107, 161, 255)
RED = (242, 85, 90)
AMBER = (240, 180, 41)

SHOTS = [
    (
        "/Users/dhruvaryaman/.gemini/antigravity/brain/47825fb2-2f39-4324-a61a-2cc13e47b380/browser_sandbox/screenshots/step_40_shot_1_demo_01_overview.png",
        "01 / CONTROL DECK",
        "Linear-style dashboard with live ROI savings & workflow run status",
        BLUE,
        3.0,
    ),
    (
        "/Users/dhruvaryaman/.gemini/antigravity/brain/47825fb2-2f39-4324-a61a-2cc13e47b380/browser_sandbox/screenshots/step_40_shot_2_demo_02_crash_drawer.png",
        "02 / 502 CRASH & WATERFALL",
        "Step 4 fails on Stripe 502 timeout — Steps 1–3 stay safely checkpointed",
        RED,
        3.6,
    ),
    (
        "/Users/dhruvaryaman/.gemini/antigravity/brain/47825fb2-2f39-4324-a61a-2cc13e47b380/browser_sandbox/screenshots/step_42_shot_1_demo_03_resumed_drawer.png",
        "03 / ONE-CLICK REPLAY",
        "Resumed at Step 4 — skipped LLM call & saved cost with 0 duplicate side effects",
        GREEN,
        3.6,
    ),
    (
        "/Users/dhruvaryaman/.gemini/antigravity/brain/47825fb2-2f39-4324-a61a-2cc13e47b380/browser_sandbox/screenshots/step_42_shot_2_demo_04_cached_payload.png",
        "04 / CACHED LLM PAYLOAD",
        "Inspect saved JSON input & reused output — never re-pay LLM tokens",
        GREEN,
        3.0,
    ),
    (
        "/Users/dhruvaryaman/.gemini/antigravity/brain/47825fb2-2f39-4324-a61a-2cc13e47b380/browser_sandbox/screenshots/step_44_shot_1_demo_05_alerts.png",
        "05 / FAILURE ALERTS",
        "Instant Slack & Discord webhook pings when retries exhaust or halt",
        AMBER,
        2.8,
    ),
    (
        "/Users/dhruvaryaman/.gemini/antigravity/brain/47825fb2-2f39-4324-a61a-2cc13e47b380/browser_sandbox/screenshots/step_44_shot_2_demo_06_sdk.png",
        "06 / PYTHON SDK",
        "Drop-in @durable_step decorator — zero worker daemons on Day 1",
        BLUE,
        3.0,
    ),
]


def load_font(size: int, bold: bool = False, mono: bool = False) -> ImageFont.FreeTypeFont:
    candidates = []
    if mono:
        candidates = [
            "/System/Library/Fonts/SFNSMono.ttf",
            "/System/Library/Fonts/Menlo.ttc",
            "/Library/Fonts/JetBrainsMono-Regular.ttf",
        ]
    elif bold:
        candidates = [
            "/System/Library/Fonts/SFNS.ttf",
            "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
            "/System/Library/Fonts/Helvetica.ttc",
        ]
    else:
        candidates = [
            "/System/Library/Fonts/SFNS.ttf",
            "/System/Library/Fonts/Helvetica.ttc",
            "/System/Library/Fonts/Supplemental/Arial.ttf",
        ]
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


FONT_TITLE = load_font(62, bold=True)
FONT_SUB = load_font(26, bold=False)
FONT_TAG = load_font(15, bold=True, mono=True)
FONT_CAPTION = load_font(20, bold=False)
FONT_URL = load_font(24, bold=True, mono=True)


def make_title_card(title: str, subtitle: str, badge: str, footer: str) -> Image.Image:
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)

    # Subtle architectural hairline grid
    for x in range(0, W, 90):
        d.line([(x, 0), (x, H)], fill=(18, 20, 24), width=1)
    for y in range(0, H, 90):
        d.line([(0, y), (W, y)], fill=(18, 20, 24), width=1)

    # Centered save-slot emblem
    cx = W // 2
    d.rounded_rectangle([cx - 32, 245, cx + 32, 309], radius=12, fill=FG)
    d.rounded_rectangle([cx - 17, 259, cx + 17, 295], radius=3, outline=BG, width=4)
    d.rectangle([cx - 10, 259, cx + 6, 273], fill=BG)
    d.rectangle([cx - 10, 281, cx + 10, 295], outline=BG, width=3)

    # Badge pill
    bb = d.textbbox((0, 0), badge, font=FONT_TAG)
    bw = bb[2] - bb[0]
    d.rounded_rectangle([cx - bw // 2 - 14, 338, cx + bw // 2 + 14, 368], radius=15, fill=(20, 26, 40), outline=(60, 96, 160), width=1)
    d.text((cx - bw // 2, 345), badge, font=FONT_TAG, fill=BLUE)

    # Title
    tb = d.textbbox((0, 0), title, font=FONT_TITLE)
    d.text((cx - (tb[2] - tb[0]) // 2, 392), title, font=FONT_TITLE, fill=FG)

    # Subtitle
    sb = d.textbbox((0, 0), subtitle, font=FONT_SUB)
    d.text((cx - (sb[2] - sb[0]) // 2, 476), subtitle, font=FONT_SUB, fill=MUTED)

    # Footer pill
    fb = d.textbbox((0, 0), footer, font=FONT_URL)
    fw = fb[2] - fb[0]
    d.rounded_rectangle([cx - fw // 2 - 22, 558, cx + fw // 2 + 22, 608], radius=8, fill=PANEL, outline=LINE, width=1)
    d.text((cx - fw // 2, 570), footer, font=FONT_URL, fill=GREEN)

    return img


def make_shot_frame(path: str, tag: str, caption: str, accent: tuple[int, int, int], progress: float) -> Image.Image:
    base = Image.open(path).convert("RGB").resize((W, H), Image.Resampling.LANCZOS)
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)

    # Crisp floating bottom caption bar
    bar_h = 66
    margin_x = 44
    y1 = H - 24 - bar_h
    y2 = H - 24
    d.rounded_rectangle(
        [margin_x, y1, W - margin_x, y2],
        radius=10,
        fill=(10, 11, 13, 238),
        outline=(44, 48, 55, 255),
        width=1,
    )

    # Status dot + tag pill
    d.ellipse([margin_x + 22, y1 + 27, margin_x + 32, y1 + 37], fill=(*accent, 255))
    d.text((margin_x + 42, y1 + 24), tag, font=FONT_TAG, fill=(*accent, 255))

    tb = d.textbbox((0, 0), tag, font=FONT_TAG)
    cap_x = margin_x + 42 + (tb[2] - tb[0]) + 22
    d.line([(cap_x - 11, y1 + 18), (cap_x - 11, y2 - 18)], fill=(44, 48, 55, 255), width=1)
    d.text((cap_x, y1 + 21), caption, font=FONT_CAPTION, fill=(*FG, 255))

    # Subtle bottom progress hairline
    d.rectangle([0, H - 4, W, H], fill=(20, 22, 26, 255))
    d.rectangle([0, H - 4, int(W * progress), H], fill=(*BLUE, 255))

    return Image.alpha_composite(base.convert("RGBA"), overlay).convert("RGB")


def ease(t: float) -> float:
    return t * t * (3.0 - 2.0 * t)


def build_video() -> None:
    intro = make_title_card(
        "Savestate",
        'A "Save Game" button for Python background jobs & AI pipelines',
        "LIVE PRODUCTION DEMO",
        "savestatee.vercel.app",
    )
    outro = make_title_card(
        "Never re-run a paid LLM step.",
        "Checkpoints · Idempotency Keys · Smart Retries · One-Click Replay",
        "TRY IT LIVE",
        "https://savestatee.vercel.app",
    )

    raw_scenes: list[tuple[Image.Image, float]] = [(intro, 2.2)]
    total_dur = 2.2 + sum(s[4] for s in SHOTS) + 2.6
    elapsed = 2.2
    for path, tag, caption, accent, dur in SHOTS:
        elapsed += dur
        prog = min(1.0, elapsed / total_dur)
        raw_scenes.append((make_shot_frame(path, tag, caption, accent, prog), dur))
    raw_scenes.append((outro, 2.6))

    mp4_path = OUT_DIR / "savestate-demo.mp4"
    gif_path = OUT_DIR / "savestate-demo.gif"
    art_mp4 = ART_DIR / "savestate-demo.mp4"

    fourcc = cv2.VideoWriter_fourcc(*"avc1")
    writer = cv2.VideoWriter(str(mp4_path), fourcc, FPS, (W, H))
    if not writer.isOpened():
        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        writer = cv2.VideoWriter(str(mp4_path), fourcc, FPS, (W, H))

    fade_frames = 10  # ~0.42s smooth crossfade
    gif_frames: list[Image.Image] = []

    arrays = [np.array(img)[:, :, ::-1] for img, _ in raw_scenes]  # RGB -> BGR for cv2

    for idx, ((img, dur), arr) in enumerate(zip(raw_scenes, arrays)):
        hold_frames = max(1, int(dur * FPS) - (fade_frames if idx < len(raw_scenes) - 1 else 0))
        for f in range(hold_frames):
            writer.write(arr)
            if f % 8 == 0:
                gif_frames.append(img.resize((864, 540), Image.Resampling.LANCZOS))
        if idx < len(raw_scenes) - 1:
            next_arr = arrays[idx + 1]
            for f in range(fade_frames):
                alpha = ease((f + 1) / (fade_frames + 1))
                blended = cv2.addWeighted(next_arr, alpha, arr, 1.0 - alpha, 0.0)
                writer.write(blended)
                if f == fade_frames // 2:
                    gif_frames.append(
                        Image.fromarray(blended[:, :, ::-1]).resize((864, 540), Image.Resampling.LANCZOS)
                    )

    writer.release()

    # Copy MP4 to artifacts directory so user has easy access
    art_mp4.write_bytes(mp4_path.read_bytes())

    # Export optimized animated GIF for README / Reddit
    quantized = [fr.convert("P", palette=Image.Palette.ADAPTIVE, colors=128) for fr in gif_frames]
    quantized[0].save(
        gif_path,
        save_all=True,
        append_images=quantized[1:],
        duration=330,
        loop=0,
        optimize=True,
    )

    print(f"MP4: {mp4_path} ({mp4_path.stat().st_size / (1024*1024):.2f} MB)")
    print(f"GIF: {gif_path} ({gif_path.stat().st_size / (1024*1024):.2f} MB)")


if __name__ == "__main__":
    build_video()

#!/usr/bin/env python3
"""
Retro TV news Short renderer  (Stage 4-6 of the pipeline)

Input : stories.json  (contract: channel, date, intro, outro, stories[])
Output: 1080x1920 vintage-CRT-style MP4 + meta.json with timings

Usage : python render.py stories.json -o out/news.mp4
        python render.py stories.json --no-tts      (silent test run, no internet needed)
Needs : ffmpeg + ffprobe on PATH (>= 5.0), pip install -r requirements.txt
"""
import argparse, asyncio, json, shutil, subprocess, sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

# ---------------- config ----------------
W, H = 1080, 1920
FPS = 15                      # low fps = old-TV feel
VOICE = "en-US-GuyNeural"     # try en-GB-RyanNeural / en-IN-PrabhatNeural
PAD_AFTER = 0.45              # seconds of pause after each segment
FONT_CANDIDATES = [
    "C:/Windows/Fonts/georgiab.ttf", "C:/Windows/Fonts/timesbd.ttf",
    "/System/Library/Fonts/Supplemental/Georgia Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
]
FONT_BODY_CANDIDATES = [
    "C:/Windows/Fonts/georgia.ttf", "C:/Windows/Fonts/times.ttf",
    "/System/Library/Fonts/Supplemental/Georgia.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
]

# ---------------- helpers ----------------
def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"\nFFmpeg failed:\n{' '.join(map(str, cmd))}\n\n{r.stderr[-1500:]}")
    return r

def load_font(cands, size):
    for p in cands:
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    return ImageFont.load_default(size)

def wrap(draw, text, font, max_w):
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if draw.textlength(trial, font=font) <= max_w:
            cur = trial
        else:
            lines.append(cur); cur = word
    if cur: lines.append(cur)
    return lines

def probe_duration(path):
    r = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(path)])
    return float(r.stdout.strip())

# ---------------- stage: cards ----------------
def make_card(path, kicker, title, body, footer):
    img = Image.new("RGB", (W, H), (18, 22, 30))
    d = ImageDraw.Draw(img)
    for y in range(H):                       # subtle vertical gradient
        c = int(18 + 22 * (y / H))
        d.line([(0, y), (W, y)], fill=(c + 6, c + 10, c + 22))
    m = 130                                  # safe margin (TV bezel + zoom)
    f_kick = load_font(FONT_CANDIDATES, 44)
    f_title = load_font(FONT_CANDIDATES, 100)
    f_body = load_font(FONT_BODY_CANDIDATES, 56)
    f_foot = load_font(FONT_BODY_CANDIDATES, 38)

    d.rectangle([m, 400, W - m, 460], fill=(200, 40, 40))
    d.text((m + 24, 406), kicker, font=f_kick, fill=(255, 245, 225))

    y = 600
    for line in wrap(d, title, f_title, W - 2 * m):
        d.text((m, y), line, font=f_title, fill=(250, 240, 215)); y += 126
    y += 40
    d.line([(m, y), (W - m, y)], fill=(250, 240, 215), width=4); y += 60
    if body:
        for line in wrap(d, body, f_body, W - 2 * m):
            d.text((m, y), line, font=f_body, fill=(200, 195, 180)); y += 78
    if footer:
        d.text((m, H - 420), footer, font=f_foot, fill=(150, 150, 140))
    img.save(path)

def make_overlay(path):
    """Scanlines + rounded CRT bezel, one transparent PNG."""
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    for y in range(0, H, 4):
        d.line([(0, y), (W, y + 1)], fill=(0, 0, 0, 70), width=2)
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).rounded_rectangle([40, 90, W - 40, H - 90], radius=120, fill=255)
    bezel = Image.new("RGBA", (W, H), (6, 6, 6, 255))
    ov = Image.composite(ov, bezel, mask)
    ImageDraw.Draw(ov).rounded_rectangle([40, 90, W - 40, H - 90], radius=120,
                                         outline=(70, 70, 65, 255), width=6)
    ov.save(path)

# ---------------- stage: voice ----------------
def synth(text, out, voice, use_tts):
    if use_tts:
        try:
            import edge_tts
            asyncio.run(edge_tts.Communicate(text, voice, rate="+4%").save(str(out)))
            return out
        except Exception as e:
            print(f"  [warn] TTS failed ({e.__class__.__name__}); using silence")
    dur = max(2.0, len(text.split()) / 2.6)
    silent = out.with_suffix(".wav")
    run(["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
         "-t", f"{dur:.2f}", str(silent)])
    return silent

# ---------------- stage: segments ----------------
def make_segment(card, audio, out, dur):
    frames = int(dur * FPS) + 1
    vf = (f"scale={int(W*1.5)}:{int(H*1.5)},"
          f"zoompan=z='min(1+0.0006*on,1.10)':d={frames}:"
          f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={W}x{H}:fps={FPS},format=yuv420p")
    run(["ffmpeg", "-y", "-i", str(card), "-i", str(audio),
         "-vf", vf, "-af", f"aformat=sample_rates=44100:channel_layouts=stereo,apad",
         "-t", f"{dur:.2f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
         "-c:a", "aac", "-b:a", "128k", str(out)])

# ---------------- stage: retro grade ----------------
def retro_render(joined, overlay, out, starts, total):
    burst = "+".join(f"between(t,{s:.2f},{s+0.25:.2f})" for s in starts)
    vf = (
        "colorchannelmixer=.393:.769:.189:0:.349:.686:.168:0:.272:.534:.131,"
        "eq=contrast=1.1:brightness=0.03:gamma=1.25:saturation=0.9,"
        "noise=alls=16:allf=t+u,"
        f"noise=alls=95:allf=t+u:enable='{burst}',"
        "rgbashift=rh=-3:bh=3,"
        "lenscorrection=k1=-0.035:k2=-0.035,"
        "vignette=PI/5,"
        "eq=eval=frame:brightness='0.015*sin(37*t)'"
    )
    fc = (f"[0:v]{vf}[g];[g][2:v]overlay=format=auto[v];"
          "[0:a]highpass=f=180,lowpass=f=4200,acompressor=threshold=-18dB:ratio=3[voice];"
          "[1:a]aformat=channel_layouts=stereo,volume=0.35,lowpass=f=5000[hiss];"
          "[voice][hiss]amix=inputs=2:duration=first:normalize=0[a]")
    run(["ffmpeg", "-y", "-i", str(joined),
         "-f", "lavfi", "-i", "anoisesrc=color=pink:amplitude=0.05:sample_rate=44100",
         "-loop", "1", "-framerate", str(FPS), "-i", str(overlay),
         "-filter_complex", fc, "-map", "[v]", "-map", "[a]",
         "-t", f"{total:.2f}", "-r", "30",
         "-c:v", "libx264", "-preset", "medium", "-crf", "26", "-maxrate", "3500k", "-bufsize", "7000k",
         "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(out)])

# ---------------- main ----------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("stories"); ap.add_argument("-o", "--out", default="out/news.mp4")
    ap.add_argument("--voice", default=VOICE); ap.add_argument("--no-tts", action="store_true")
    a = ap.parse_args()
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool): sys.exit(f"{tool} not found on PATH")

    data = json.loads(Path(a.stories).read_text(encoding="utf-8"))
    out = Path(a.out); work = out.parent / "work"; work.mkdir(parents=True, exist_ok=True)
    n = len(data["stories"])

    segs = [dict(kicker=data["channel"], title=data["date"], body="Top stories of the day",
                 footer="", narration=data["intro"])]
    for i, s in enumerate(data["stories"], 1):
        segs.append(dict(kicker=f"STORY {i} OF {n}", title=s["headline"].replace("SAMPLE: ", ""),
                         body=s.get("summary", ""), footer=f"Source: {s.get('source','')}",
                         narration=s["narration"]))
    segs.append(dict(kicker=data["channel"], title="Good night", body="Follow for tomorrow's news",
                     footer="AI-assisted video · sources credited in caption", narration=data["outro"]))

    make_overlay(work / "overlay.png")
    clips, starts, t = [], [], 0.0
    for i, s in enumerate(segs):
        print(f"[{i+1}/{len(segs)}] {s['title'][:50]}")
        card = work / f"card{i}.png"
        make_card(card, s["kicker"], s["title"], s["body"], s["footer"])
        audio = synth(s["narration"], work / f"voice{i}.mp3", a.voice, not a.no_tts)
        dur = probe_duration(audio) + PAD_AFTER
        clip = work / f"seg{i}.mp4"
        make_segment(card, audio, clip, dur)
        clips.append(clip); starts.append(t); t += dur

    (work / "list.txt").write_text("".join(f"file '{c.name}'\n" for c in clips))
    joined = work / "joined.mp4"
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(work / "list.txt"),
         "-c", "copy", str(joined)])
    retro_render(joined, work / "overlay.png", out, starts[1:], t)

    meta = dict(duration=round(t, 1), segments=[dict(start=round(s, 2), title=g["title"])
                                                for s, g in zip(starts, segs)])
    (out.parent / "meta.json").write_text(json.dumps(meta, indent=2))
    print(f"\nDone: {out}  ({t:.1f}s)")
    if not 30 <= t <= 45:
        print("  [note] target is 30-45s: trim/extend the narration in stories.json")

if __name__ == "__main__":
    main()
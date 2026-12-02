"""Render the TaxChronos LinkedIn video: voiceover (edge-tts) + motion graphics (scene.html) -> out/TaxChronos.mp4.

Needs: pip install playwright edge-tts imageio-ffmpeg numpy  (uses the installed Microsoft Edge, no browser download)
Run:   python video/build.py            full render
       python video/build.py --still 12 one frame at t=12s -> out/still.png (for checking a scene)
"""
import asyncio
import hashlib
import json
import re
import subprocess
import sys
import wave
from pathlib import Path

import edge_tts
import imageio_ffmpeg
import numpy as np
from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
FPS = 30
W, H = 1920, 1080
RATE = 44100

LEAD = {"hook": 0.5, "intro": 0.6}           # silence before a scene's first line
TAIL = {"demo": 2.2, "how": 1.6, "outro": 2.6, "intro": 0.9, "time": 1.0}  # hold after its last line
MIN = {"intro": 3.2, "time": 7.5}
GAP = 0.35


def say_show(line):
    return (line, line) if isinstance(line, str) else (line["say"], line["show"])


async def tts(text, voice, rate, path):
    for attempt in range(4):  # the free service drops connections now and then
        try:
            return await edge_tts.Communicate(text, voice, rate=rate).save(str(path))
        except edge_tts.exceptions.EdgeTTSException:
            if attempt == 3:
                raise
            await asyncio.sleep(2 * (attempt + 1))


def duration(path):
    err = subprocess.run([FFMPEG, "-i", str(path)], capture_output=True, text=True).stderr
    h, m, s = re.search(r"Duration: (\d+):(\d+):([\d.]+)", err).groups()
    return int(h) * 3600 + int(m) * 60 + float(s)


def voiceover(script):
    audio = OUT / "audio"
    audio.mkdir(parents=True, exist_ok=True)
    clips = []
    for scene in script["scenes"]:
        for line in scene["lines"]:
            say, show = say_show(line)
            path = audio / (hashlib.sha1(f"{script['voice']}{script['rate']}{say}".encode()).hexdigest()[:12] + ".mp3")
            if not path.exists() or path.stat().st_size < 1000:  # a dropped connection leaves an empty file
                print("tts:", say[:60])
                asyncio.run(tts(say, script["voice"], script["rate"], path))
            clips.append((scene["id"], say, show, path, duration(path)))
    return clips


def timeline(script, clips):
    t, scenes, i = 0.0, [], 0
    for scene in script["scenes"]:
        start = t
        t += LEAD.get(scene["id"], 0.45)
        lines = []
        for _ in scene["lines"]:
            _, _, show, path, d = clips[i]
            lines.append({"start": round(t, 3), "end": round(t + d, 3), "show": show, "audio": str(path)})
            t += d + GAP
            i += 1
        t += TAIL.get(scene["id"], 0.5) - GAP
        t = max(t, start + MIN.get(scene["id"], 0))
        scenes.append({"id": scene["id"], "start": round(start, 3), "end": round(t, 3), "lines": lines})
    return {"scenes": scenes, "total": round(t + 0.4, 3)}


def music(total, path):
    """A soft four-chord pad, quiet enough to sit under the voice."""
    n = int(total * RATE)
    tt = np.arange(n) / RATE
    hz = lambda note: 440 * 2 ** ((note - 69) / 12)
    chords = [[57, 60, 64, 69], [53, 57, 60, 65], [48, 55, 60, 64], [55, 59, 62, 67]]  # Am F C G
    bar = 4.0
    out = np.zeros(n)
    for k in range(int(total / bar) + 2):
        a, b = int(k * bar * RATE), int(min(n, (k + 1.6) * bar * RATE))
        if a >= n:
            break
        seg = tt[a:b] - k * bar
        env = np.minimum(1, seg / 1.4) * np.exp(-np.maximum(0, seg - bar) / 0.9)
        for note in chords[k % 4]:
            f = hz(note)
            out[a:b] += env * (np.sin(2 * np.pi * f * seg) + 0.35 * np.sin(2 * np.pi * f * 2.003 * seg) + 0.12 * np.sin(2 * np.pi * f * 0.5 * seg))
    out *= np.minimum(1, tt / 2) * np.minimum(1, (total - tt) / 2.5)
    out = out / np.abs(out).max() * 0.9
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((out * 32767).astype(np.int16).tobytes())


def mix(tl, path):
    bed = OUT / "music.wav"
    music(tl["total"], bed)
    lines = [l for s in tl["scenes"] for l in s["lines"]]
    args = [FFMPEG, "-y", "-i", str(bed)]
    for l in lines:
        args += ["-i", l["audio"]]
    parts = ["[0:a]volume=0.07,aformat=channel_layouts=stereo[m]"]
    for k, l in enumerate(lines, 1):
        ms = int(l["start"] * 1000)
        parts.append(f"[{k}:a]aformat=sample_rates={RATE}:channel_layouts=stereo,adelay={ms}|{ms}[v{k}]")
    parts.append("[m]" + "".join(f"[v{k}]" for k in range(1, len(lines) + 1)) + f"amix=inputs={len(lines) + 1}:normalize=0:duration=first,loudnorm=I=-14:TP=-1.5[a]")
    subprocess.run(args + ["-filter_complex", ";".join(parts), "-map", "[a]", "-ar", str(RATE), str(path)], check=True, capture_output=True)


def open_page(p, tl):
    browser = p.chromium.launch(channel="msedge")
    page = browser.new_page(viewport={"width": W, "height": H}, device_scale_factor=1)
    page.goto((HERE / "scene.html").as_uri(), wait_until="networkidle")
    page.evaluate("document.fonts.ready")
    page.evaluate("tl => setup(tl)", tl)
    return browser, page


def frames(tl, path):
    total = int(tl["total"] * FPS)
    enc = subprocess.Popen(
        [FFMPEG, "-y", "-f", "image2pipe", "-framerate", str(FPS), "-c:v", "mjpeg", "-i", "-",
         "-vf", "scale=in_range=pc:out_range=tv,format=yuv420p", "-c:v", "libx264", "-preset", "slow", "-crf", "17", "-color_range", "tv", str(path)],
        stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
    with sync_playwright() as p:
        browser, page = open_page(p, tl)
        for f in range(total):
            page.evaluate(f"render({f / FPS})")
            enc.stdin.write(page.screenshot(type="jpeg", quality=95))
            if f % 150 == 0:
                print(f"frame {f}/{total}")
        browser.close()
    enc.stdin.close()
    enc.wait()


def main():
    OUT.mkdir(exist_ok=True)
    script = json.loads((HERE / "script.json").read_text(encoding="utf-8"))
    tl = timeline(script, voiceover(script))
    (OUT / "timeline.json").write_text(json.dumps(tl, indent=1), encoding="utf-8")
    print(f"length {tl['total']:.1f}s")
    if "--still" in sys.argv:
        times = [float(x) for x in sys.argv[sys.argv.index("--still") + 1:]]
        with sync_playwright() as p:
            browser, page = open_page(p, tl)
            for t in times:
                page.evaluate(f"render({t})")
                page.screenshot(path=str(OUT / f"still_{t:05.1f}.png"))
            browser.close()
        return
    mix(tl, OUT / "audio.m4a")
    frames(tl, OUT / "video.mp4")
    final = OUT / "TaxChronos.mp4"
    subprocess.run([FFMPEG, "-y", "-i", str(OUT / "video.mp4"), "-i", str(OUT / "audio.m4a"), "-c:v", "copy", "-c:a", "aac",
                    "-b:a", "192k", "-shortest", "-movflags", "+faststart", str(final)], check=True, capture_output=True)
    print("wrote", final)


if __name__ == "__main__":
    main()

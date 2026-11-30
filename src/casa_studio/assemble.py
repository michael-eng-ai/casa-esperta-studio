"""ffmpeg assembly: 1080x1920, burned captions in the safe zone, big on-screen text, AI label from 0 s.

Safe zone (TikTok UI): nothing important in the top ~150 px, bottom ~350 px or the right edge.
Music is NOT added here: add a track from TikTok's Commercial Music Library in the app when posting
(required later to attach a product link)."""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

from .media import FPS, H, W, drawtext, ffmpeg_bin, ffprobe_bin, run


def duration(path: Path) -> float:
    r = probe(["-show_entries", "format=duration", "-of", "json", str(path)])
    return float(json.loads(r.stdout)["format"]["duration"])


def has_audio(path: Path) -> bool:
    r = probe(["-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0", str(path)])
    return bool(r.stdout.strip())


def probe(args: list[str]) -> subprocess.CompletedProcess[str]:
    """A probe that cannot run must stop the video: treating its empty output as "no audio" or
    letting it surface as a JSON error hides the real cause (missing or broken ffprobe)."""
    r = subprocess.run([ffprobe_bin(), "-v", "error", *args], capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f"ffprobe falhou: {' '.join(args[-3:])}\n{r.stderr[-1500:]}")
    return r


def build_segment(shot: dict, beat: dict, clip: Path | None, voice: Path | None, out: Path, tmp: Path,
                  native_audio: bool) -> Path:
    d = float(shot["seconds"])
    if voice is not None:
        d = max(d, duration(voice) + 0.3)
    on_screen = beat.get("on_screen") or ""
    line = beat.get("line") or ""
    texts = []
    if on_screen:
        texts.append(drawtext(on_screen, tmp, size=78, y="h*0.26", width_chars=16))
    if line and shot["kind"] != "cta_card":
        # caption above the bottom 350 px UI band, away from the right-side buttons
        texts.append(drawtext(line, tmp, size=44, y="h-350-th-40", x="(w-tw)/2-40", width_chars=30))
    args = [ffmpeg_bin(), "-y", "-v", "error"]
    if clip is not None:
        args += ["-i", str(clip)]
        base = (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS},"
                f"tpad=stop_mode=clone:stop_duration={d},trim=0:{d},setpts=PTS-STARTPTS")
    else:  # CTA card: no generation cost
        args += ["-f", "lavfi", "-i", f"color=c=0x0e7c66:s={W}x{H}:d={d}:r={FPS}"]
        base = "[0:v]null"
    vf = ",".join([base, *texts, "format=yuv420p"]) + "[v]"
    if voice is not None:
        args += ["-i", str(voice)]
        af = f"[1:a]aformat=sample_rates=44100:channel_layouts=stereo,apad,atrim=0:{d}[a]"
    elif clip is not None and native_audio and has_audio(clip):
        af = f"[0:a]aformat=sample_rates=44100:channel_layouts=stereo,apad,atrim=0:{d}[a]"
    else:
        args += ["-f", "lavfi", "-t", f"{d}", "-i", "anullsrc=r=44100:cl=stereo"]
        af = f"[1:a]atrim=0:{d}[a]"
    args += ["-filter_complex", f"{vf};{af}", "-map", "[v]", "-map", "[a]", "-t", f"{d}",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-r", str(FPS),
             "-c:a", "aac", "-ar", "44100", "-ac", "2", str(out)]
    run(args)
    return out


def assemble(segments: list[Path], ai_label: str, out: Path) -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="studio_"))
    lst = tmp / "concat.txt"
    lst.write_text("".join(f"file '{p.resolve()}'\n" for p in segments))
    joined = tmp / "joined.mp4"
    run([ffmpeg_bin(), "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(joined)])
    # AI label from the very first frame, below the top 150 px UI band, left side
    label = drawtext(ai_label, tmp, size=34, y="165", x="40", width_chars=40)
    run([ffmpeg_bin(), "-y", "-v", "error", "-i", str(joined), "-vf", label + ",format=yuv420p",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-c:a", "copy",
         "-movflags", "+faststart", str(out)])
    return out

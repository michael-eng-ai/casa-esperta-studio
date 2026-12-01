"""Image / video / voice adapters, always called through Gateway.media() (routing + budgets + ledger).

Direct providers only (no resellers): Gemini API (Nano Banana images, Gemini Omni video, Gemini TTS),
Cloudflare Workers AI (FLUX.1 schnell, free daily allocation), and $0 local options: your own product photos
(local_stills), ffmpeg camera motion (ken_burns), Edge TTS (free, unofficial) and Kokoro (local, pt-BR).
In --mock mode network adapters are simulated; ffmpeg runs for real."""

from __future__ import annotations

import base64
import functools
import os
import shutil
import subprocess
import tempfile
import textwrap
import wave
from pathlib import Path

import httpx

from .gateway import Gateway, RateLimited, Unavailable

W, H, FPS = 1080, 1920, 30
GEMINI = "https://generativelanguage.googleapis.com/v1beta/models"
FONT_CANDIDATES = [
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
]
IMG_EXT = (".jpg", ".jpeg", ".png", ".webp")
# Keg-only Homebrew build with libfreetype (Apple Silicon, then Intel prefix).
FFMPEG_FALLBACKS = [
    "/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg",
    "/usr/local/opt/ffmpeg-full/bin/ffmpeg",
]


def font() -> str | None:
    env = os.environ.get("STUDIO_FONT")
    if env and Path(env).exists():
        return env
    return next((f for f in FONT_CANDIDATES if Path(f).exists()), None)


@functools.cache
def has_drawtext(binary: str) -> bool:
    """Captions, on-screen text and the mandatory AI label are all burned with drawtext, so a build
    without it cannot produce a compliant video. Cached because the answer is fixed per binary."""
    listed = subprocess.run([binary, "-hide_banner", "-filters"], capture_output=True, text=True)
    return any(line.split()[1:2] == ["drawtext"] for line in listed.stdout.splitlines())


def ffmpeg_bin() -> str:
    """Pick an ffmpeg that can burn text. Homebrew's default `ffmpeg` formula no longer links freetype,
    so the first binary on PATH may lack drawtext; the keg-only `ffmpeg-full` is tried next.
    STUDIO_FFMPEG pins a specific binary and is never silently replaced."""
    pinned = os.environ.get("STUDIO_FFMPEG")
    if pinned and not Path(pinned).exists():
        raise RuntimeError(f"STUDIO_FFMPEG aponta para um arquivo que nao existe: {pinned}")
    candidates = [pinned] if pinned else [shutil.which("ffmpeg"), *FFMPEG_FALLBACKS]
    installed = [c for c in candidates if c and Path(c).exists()]
    if not installed:
        raise RuntimeError("ffmpeg nao encontrado. Mac: brew install ffmpeg-full | Linux: apt install ffmpeg")
    capable = next((c for c in installed if has_drawtext(c)), None)
    if not capable:
        raise RuntimeError(
            "ffmpeg sem o filtro drawtext (legenda e selo de IA dependem dele): " + ", ".join(installed)
            + ". Mac: brew install ffmpeg-full | Linux: apt install ffmpeg"
            + " | ou aponte STUDIO_FFMPEG para um build com libfreetype.")
    return capable


def ffprobe_bin() -> str:
    """Use the ffprobe shipped with the chosen ffmpeg: the one on PATH can belong to a different,
    possibly broken build (a Homebrew upgrade of a shared codec leaves the old keg unable to load)."""
    chosen = Path(ffmpeg_bin())
    sibling = chosen.with_name("ffprobe" + chosen.suffix)
    if sibling.exists():
        return str(sibling)
    on_path = shutil.which("ffprobe")
    if not on_path:
        raise RuntimeError(f"ffprobe nao encontrado ao lado de {chosen} nem no PATH.")
    return on_path


def run(args: list[str]) -> None:
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f"ffmpeg falhou: {' '.join(args[:6])}...\n{r.stderr[-1500:]}")


def drawtext(text: str, tmpdir: Path, *, size: int, y: str, x: str = "(w-tw)/2", box: bool = True,
             color: str = "white", enable: str | None = None, width_chars: int = 22) -> str:
    """drawtext filter reading from a file (avoids ffmpeg escaping problems with pt-BR text)."""
    f = tempfile.NamedTemporaryFile("w", suffix=".txt", dir=tmpdir, delete=False, encoding="utf-8")
    f.write("\n".join(textwrap.wrap(text, width_chars)) or " ")
    f.close()
    path = f.name.replace("\\", "/").replace(":", r"\:")
    fnt = font()
    parts = [f"textfile='{path}'", f"fontsize={size}", f"fontcolor={color}", f"x={x}", f"y={y}",
             "line_spacing=10", "borderw=3", "bordercolor=black@0.8"]
    if fnt:
        parts.insert(0, "fontfile='" + fnt.replace(":", r"\:") + "'")
    if box:
        parts += ["box=1", "boxcolor=black@0.45", "boxborderw=18"]
    if enable:
        parts.append(f"enable='{enable}'")
    return "drawtext=" + ":".join(parts)


def _post(who: str, url: str, **kwargs) -> httpx.Response:
    """POST for the provider adapters that turns a timeout or a dropped connection into a skippable failure.

    A transport error used to escape as a traceback and end the whole round, although the route still had
    other candidates. It gets the same treatment as an HTTP 5xx: short cooldown, then the next candidate."""
    try:
        return httpx.post(url, **kwargs)
    except httpx.TransportError as e:
        raise RateLimited(f"{who}: {type(e).__name__}", overloaded=True) from e


def _raise_for(r: httpx.Response, who: str, billing: str = "free") -> None:
    if r.status_code == 429:
        t = r.text
        if billing == "paid" and ("FreeTier" in t or "free_tier" in t or "Free Tier" in t):
            # paid-only model hit on a project without billing: free quota is 0, so skip it until the daily reset
            raise RateLimited(f"{who}: projeto sem faturamento (camada gratis tem cota 0 para este modelo). "
                              "Ative o faturamento no AI Studio e use GEMINI_TIER=paid.", per_day=True)
        raise RateLimited(f"{who}: 429 {t[:200]}", per_day="perday" in t.lower().replace(" ", ""))
    if r.status_code >= 500:
        # the provider is up but cannot serve now (e.g. 503 "high demand"): rest it and try the next candidate
        raise RateLimited(f"{who}: HTTP {r.status_code} {r.text[:200]}", overloaded=True)
    if r.status_code in (401, 403, 404):
        raise Unavailable(f"{who}: HTTP {r.status_code} {r.text[:160]}")
    if r.status_code == 400 and ("billing" in r.text.lower() or "free tier" in r.text.lower()
                                 or "not available" in r.text.lower()):
        raise Unavailable(f"{who}: exige faturamento ativo ({r.text[:120]})")
    r.raise_for_status()


# ============================================================================ $0 local helpers
def placeholder_image(prompt: str, out: Path, label: str) -> None:
    tmp = out.parent
    vf = ",".join([
        drawtext("[MOCK] " + label, tmp, size=50, y="h*0.50", box=False),
        drawtext(prompt[:180], tmp, size=34, y="h*0.56", box=False, color="white@0.85", width_chars=34),
    ])
    run([ffmpeg_bin(), "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c=0x2b4a5a:s={W}x{H}",
         "-frames:v", "1", "-vf", vf, str(out)])


def ken_burns(image: Path, seconds: float, out: Path, variant: int = 0) -> None:
    """Still photo -> slow push-in / pan clip (the $0 'video model')."""
    frames = max(int(seconds * FPS), 1)
    big_w, big_h = int(W * 1.12), int(H * 1.12)
    dx, dy = big_w - W, big_h - H
    moves = [f"{dx}*n/{frames}:{dy}/2", f"{dx}-{dx}*n/{frames}:{dy}/2",
             f"{dx}/2:{dy}*n/{frames}", f"{dx}/2:{dy}-{dy}*n/{frames}"]
    x, y = moves[variant % len(moves)].split(":")
    vf = (f"scale={big_w}:{big_h}:force_original_aspect_ratio=increase,crop={big_w}:{big_h},"
          f"crop={W}:{H}:'{x}':'{y}',fps={FPS},format=yuv420p")
    run([ffmpeg_bin(), "-y", "-v", "error", "-loop", "1", "-i", str(image), "-t", f"{seconds}",
         "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", str(out)])


def silence(seconds: float, out: Path) -> None:
    run([ffmpeg_bin(), "-y", "-v", "error", "-f", "lavfi", "-t", f"{seconds}", "-i",
         "anullsrc=r=24000:cl=mono", str(out)])


def pcm_to_wav(pcm: bytes, out: Path, rate: int = 24000) -> None:
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)


def audio_seconds(path: Path) -> float:
    r = subprocess.run([ffprobe_bin(), "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


# ============================================================================ provider adapters
def gemini_image(cand: dict, prompt: str, out: Path) -> None:
    key = os.environ["GEMINI_API_KEY"]
    body = {"contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseModalities": ["IMAGE"], "imageConfig": {"aspectRatio": "9:16"}}}
    r = _post(cand["key"], f"{GEMINI}/{cand['model']}:generateContent", json=body, timeout=120,
              headers={"x-goog-api-key": key})
    _raise_for(r, cand["key"], cand.get("billing", "paid"))
    for part in r.json()["candidates"][0]["content"]["parts"]:
        data = part.get("inlineData") or part.get("inline_data")
        if data:
            out.write_bytes(base64.b64decode(data["data"]))
            return
    raise Unavailable(f"{cand['key']}: resposta sem imagem")


def cloudflare_flux(cand: dict, prompt: str, out: Path) -> None:
    acct, token = os.environ["CLOUDFLARE_ACCOUNT_ID"], os.environ["CLOUDFLARE_API_TOKEN"]
    r = _post(cand["key"], f"https://api.cloudflare.com/client/v4/accounts/{acct}/ai/run/{cand['model']}",
              json={"prompt": prompt, "steps": 4}, timeout=120, headers={"Authorization": f"Bearer {token}"})
    if r.status_code == 429 or (r.status_code >= 400 and "neuron" in r.text.lower()):
        raise RateLimited(f"{cand['key']}: {r.text[:200]}", per_day=True)
    _raise_for(r, cand["key"])
    out.write_bytes(base64.b64decode(r.json()["result"]["image"]))


def gemini_tts(cand: dict, text: str, out: Path) -> None:
    key = os.environ["GEMINI_API_KEY"]
    body = {"contents": [{"parts": [{"text": text}]}],
            "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": {
                "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": os.environ.get("STUDIO_GEMINI_VOICE", "Kore")}}}}}
    r = _post(cand["key"], f"{GEMINI}/{cand['model']}:generateContent", json=body, timeout=120,
              headers={"x-goog-api-key": key})
    _raise_for(r, cand["key"])
    data = r.json()["candidates"][0]["content"]["parts"][0]["inlineData"]
    raw = base64.b64decode(data["data"])
    if raw[:4] == b"RIFF":
        out.write_bytes(raw)
    else:  # raw 16-bit PCM (audio/L16;rate=24000)
        rate = 24000
        mime = data.get("mimeType", "")
        if "rate=" in mime:
            rate = int(mime.split("rate=")[1].split(";")[0])
        pcm_to_wav(raw, out, rate)


def edge_tts(cand: dict, text: str, out: Path) -> None:
    try:
        import asyncio

        import edge_tts as et
    except ImportError as e:
        raise Unavailable("edge-tts nao instalado (uv sync --extra freetts)") from e
    voice = os.environ.get("STUDIO_EDGE_VOICE", "pt-BR-FranciscaNeural")
    mp3 = out.with_suffix(".mp3")
    try:
        asyncio.run(et.Communicate(text, voice).save(str(mp3)))
    except Exception as e:  # unofficial endpoint: treat any failure as "try next"
        raise Unavailable(f"edge-tts falhou: {e}") from e
    run([ffmpeg_bin(), "-y", "-v", "error", "-i", str(mp3), str(out)])


def kokoro(cand: dict, text: str, out: Path) -> None:
    try:
        import numpy as np
        from kokoro import KPipeline
    except ImportError as e:
        raise Unavailable("kokoro nao instalado (uv sync --extra kokoro; precisa de espeak-ng)") from e
    pipe = KPipeline(lang_code="p")
    chunks = [audio for _, _, audio in pipe(text, voice=os.environ.get("STUDIO_KOKORO_VOICE", "pf_dora"))]
    pcm = (np.concatenate(chunks) * 32767).astype("int16").tobytes()
    pcm_to_wav(pcm, out, 24000)


def gemini_omni(cand: dict, image: Path, prompt: str, seconds: float, out: Path) -> None:
    """Gemini Omni Flash image-to-video via the Interactions REST API (synchronous, no SDK: the SDK retries 429s
    silently, which hides "limit: 0 on Free Tier"). Paid tier only."""
    key = os.environ["GEMINI_API_KEY"]
    mime = "image/png" if image.suffix == ".png" else "image/jpeg"
    body = {"model": cand["model"], "store": False, "background": False, "stream": False,
            "input": [{"type": "image", "mime_type": mime, "data": base64.b64encode(image.read_bytes()).decode()},
                      {"type": "text", "text": prompt}],
            "response_format": {"type": "video", "aspect_ratio": "9:16",
                                "duration": f"{max(3, min(15, round(seconds)))}s",
                                "resolution": cand.get("resolution", "720p")}}
    r = _post(cand["key"], "https://generativelanguage.googleapis.com/v1beta/interactions", json=body,
              headers={"x-goog-api-key": key}, timeout=httpx.Timeout(600, connect=20))
    _raise_for(r, cand["key"], cand.get("billing", "paid"))
    vids = [c for st in r.json().get("steps", []) if st.get("type") == "model_output"
            for c in st.get("content", []) if c.get("type") == "video"]
    if not vids:
        raise Unavailable(f"{cand['key']}: resposta sem video")
    out.write_bytes(base64.b64decode(vids[0]["data"]))


# ============================================================================ public API (routed)
def _stills_for(base: Path, topic_id: int | None, pillar: str | None, shot: int) -> Path | None:
    for d in [base / f"v{topic_id:03d}" if topic_id else None, base / str(topic_id) if topic_id else None,
              base / pillar if pillar else None]:
        if d and d.is_dir():
            files = sorted(p for p in d.iterdir() if p.suffix.lower() in IMG_EXT)
            if files:
                return files[shot % len(files)]
    return None


def generate_image(gw: Gateway, channel: str, route: str, prompt: str, out: Path, video_id: str, *,
                   label: str = "", topic_id: int | None = None, pillar: str | None = None, shot: int = 0) -> Path:
    def run_one(cand):
        a = cand["adapter"]
        if a == "local_stills":
            src = _stills_for(gw.s.stills_dir, topic_id, pillar, shot)
            if not src:
                raise Unavailable(f"sem fotos em {gw.s.stills_dir}/<tema|pilar>/")
            shutil.copy(src, out.with_suffix(src.suffix))
            if out.with_suffix(src.suffix) != out:
                run([ffmpeg_bin(), "-y", "-v", "error", "-i", str(out.with_suffix(src.suffix)), str(out)])
            return out, {"units": 1, "note": f"foto real: {src.name}"}
        if gw.s.mock:
            placeholder_image(prompt, out, f"{label} via {cand['key']}")
            return out, {"units": 1}
        if a == "gemini_image":
            gemini_image(cand, prompt, out)
        elif a == "cloudflare_flux":
            cloudflare_flux(cand, prompt, out)
        else:
            raise Unavailable(f"adaptador de imagem desconhecido: {a}")
        return out, {"units": 1}

    return gw.media("image", route, 1, run_one, channel=channel, video_id=video_id)


def generate_video(gw: Gateway, channel: str, route: str, image: Path, prompt: str, seconds: float, out: Path,
                   video_id: str, variant: int = 0) -> tuple[Path, bool]:
    """Returns (clip, has_native_audio)."""
    native = {"v": False}

    def run_one(cand):
        a = cand["adapter"]
        if a == "ken_burns":
            ken_burns(image, seconds, out, variant)
            return out, {"units": seconds}
        if gw.s.mock:
            ken_burns(image, seconds, out, variant)
            return out, {"units": seconds, "note": "mock: ken-burns no lugar do video pago"}
        if a == "gemini_omni":
            gemini_omni(cand, image, prompt, seconds, out)
            native["v"] = bool(cand.get("native_audio"))
            return out, {"units": seconds}
        raise Unavailable(f"adaptador de video desconhecido: {a}")

    clip = gw.media("video", route, seconds, run_one, channel=channel, video_id=video_id)
    return clip, native["v"]


def generate_tts(gw: Gateway, channel: str, route: str, text: str, out: Path, video_id: str) -> Path | None:
    est_seconds = max(1.0, len(text) / 15)  # ~15 chars/s in pt-BR

    def run_one(cand):
        a = cand["adapter"]
        if a == "silence" or gw.s.mock:
            silence(est_seconds, out)
            return out, {"units": est_seconds, "note": "mock/silencio"}
        {"gemini_tts": gemini_tts, "edge_tts": edge_tts, "kokoro": kokoro}[a](cand, text, out)
        return out, {"units": audio_seconds(out) or est_seconds}

    return gw.media("tts", route, est_seconds, run_one, channel=channel, video_id=video_id)



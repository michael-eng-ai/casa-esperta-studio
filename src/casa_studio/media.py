"""Image / video / voice generation. Real mode: fal.ai queue API (FAL_KEY). Mock mode: ffmpeg placeholders.
Every call is pre-authorized by the Gateway (budget check) and recorded after success."""

from __future__ import annotations

import base64
import os
import shutil
import subprocess
import tempfile
import textwrap
import time
from pathlib import Path

import httpx

from .gateway import Gateway
from .pricing import fal_id

W, H, FPS = 1080, 1920, 30
FONT_CANDIDATES = [
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
]


def font() -> str | None:
    env = os.environ.get("STUDIO_FONT")
    if env and Path(env).exists():
        return env
    return next((f for f in FONT_CANDIDATES if Path(f).exists()), None)


def ffmpeg_bin() -> str:
    b = shutil.which("ffmpeg")
    if not b:
        raise RuntimeError("ffmpeg nao encontrado. Mac: brew install ffmpeg | Linux: apt install ffmpeg")
    return b


def run(args: list[str]) -> None:
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f"ffmpeg falhou: {' '.join(args[:6])}...\n{r.stderr[-1500:]}")


def drawtext(text: str, tmpdir: Path, *, size: int, y: str, x: str = "(w-tw)/2", box: bool = True,
             color: str = "white", enable: str | None = None, width_chars: int = 22) -> str:
    """Build a drawtext filter reading from a file (avoids ffmpeg escaping problems with pt-BR text)."""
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


# ----------------------------------------------------------------------------- mock generators
def mock_image(prompt: str, out: Path, label: str) -> None:
    tmp = out.parent
    vf = ",".join([
        drawtext("[MOCK] " + label, tmp, size=50, y="h*0.50", box=False),
        drawtext(prompt[:180], tmp, size=34, y="h*0.56", box=False, color="white@0.85", width_chars=34),
    ])
    run([ffmpeg_bin(), "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c=0x2b4a5a:s={W}x{H}",
         "-frames:v", "1", "-vf", vf, str(out)])


def mock_video(image: Path, seconds: float, out: Path) -> None:
    frames = int(seconds * FPS)
    vf = (f"scale={int(W*1.1)}:{int(H*1.1)},crop={W}:{H}:(iw-{W})/2*n/{frames}:(ih-{H})/2,"
          f"fps={FPS},format=yuv420p")
    run([ffmpeg_bin(), "-y", "-v", "error", "-loop", "1", "-i", str(image), "-t", f"{seconds}",
         "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", str(out)])


# ----------------------------------------------------------------------------- fal.ai
class FalClient:
    BASE = "https://queue.fal.run"

    def __init__(self, key: str | None = None, timeout: float = 600):
        self.key = key or os.environ.get("FAL_KEY")
        if not self.key:
            raise RuntimeError("FAL_KEY ausente no .env (ou rode com --mock).")
        self.timeout = timeout
        self.http = httpx.Client(timeout=60, headers={"Authorization": f"Key {self.key}"})

    def run(self, model_id: str, payload: dict) -> dict:
        r = self.http.post(f"{self.BASE}/{model_id}", json=payload)
        r.raise_for_status()
        job = r.json()
        status_url, response_url = job["status_url"], job["response_url"]
        t0 = time.time()
        while time.time() - t0 < self.timeout:
            st = self.http.get(status_url).json()
            if st.get("status") == "COMPLETED":
                return self.http.get(response_url).json()
            if st.get("status") in ("FAILED", "ERROR"):
                raise RuntimeError(f"fal.ai falhou: {st}")
            time.sleep(3)
        raise TimeoutError(f"fal.ai demorou mais de {self.timeout}s ({model_id})")

    def download(self, url: str, out: Path) -> Path:
        with self.http.stream("GET", url) as r:
            r.raise_for_status()
            with open(out, "wb") as f:
                for chunk in r.iter_bytes():
                    f.write(chunk)
        return out


def _data_uri(path: Path) -> str:
    mime = "image/png" if path.suffix == ".png" else "image/jpeg"
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode()


# ----------------------------------------------------------------------------- public API
def generate_image(gw: Gateway, channel: str, model_key: str, prompt: str, out: Path, video_id: str,
                   label: str = "") -> Path:
    gw.preauthorize("image", model_key, 1, channel=channel, video_id=video_id)
    if gw.s.mock:
        mock_image(prompt, out, label or "quadro")
    else:
        res = FalClient().run(fal_id(gw.s, "image", model_key),
                              {"prompt": prompt, "aspect_ratio": "9:16", "num_images": 1})
        FalClient().download(res["images"][0]["url"], out)
    gw.record_generation("image", model_key, 1, channel=channel, video_id=video_id)
    return out


def generate_video(gw: Gateway, channel: str, model_key: str, image: Path, prompt: str, seconds: float,
                   out: Path, video_id: str) -> Path:
    gw.preauthorize("video", model_key, seconds, channel=channel, video_id=video_id)
    if gw.s.mock:
        mock_video(image, seconds, out)
    else:
        fal = FalClient()
        res = fal.run(fal_id(gw.s, "video", model_key),
                      {"prompt": prompt, "image_url": _data_uri(image), "duration": int(round(seconds)),
                       "aspect_ratio": "9:16"})
        fal.download(res["video"]["url"], out)
    gw.record_generation("video", model_key, seconds, channel=channel, video_id=video_id)
    return out


def generate_tts(gw: Gateway, channel: str, model_key: str, text: str, out: Path, video_id: str) -> Path | None:
    if model_key in (None, "", "none"):
        return None
    units = len(text) / 1000
    gw.preauthorize("tts", model_key, units, channel=channel, video_id=video_id)
    if gw.s.mock:
        gw.record_generation("tts", model_key, units, channel=channel, video_id=video_id, note="mock: sem audio")
        return None
    fal = FalClient()
    res = fal.run(fal_id(gw.s, "tts", model_key), {"text": text})
    fal.download(res["audio"]["url"], out)
    gw.record_generation("tts", model_key, units, channel=channel, video_id=video_id)
    return out

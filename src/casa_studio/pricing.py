"""Pre-flight cost estimates from the routes + price catalog (config/providers.yaml + config/prices.yaml)."""

from __future__ import annotations

import os
from pathlib import Path

from .config import Settings

GENERATED_KINDS = {"presenter", "hands_macro", "broll", "product_broll", "list_item"}


def _pick(gw, route: str, est_tokens: int = 0, units: float = 1) -> tuple[dict | None, dict | None]:
    """(expected candidate = first usable now, worst-case paid candidate)."""
    expected, paid = None, None
    for cand, skip in gw.candidates(route, est_tokens=est_tokens, units=units):
        if cand.get("adapter") == "local_stills" and not _has_stills():
            skip = "sem fotos em assets/stills"
        if not skip and expected is None:
            expected = cand
        if paid is None and gw.billing(cand) == "paid" and gw.has_keys(cand):
            paid = cand
    return expected, paid


def _has_stills() -> bool:
    base = Path(os.environ.get("STUDIO_STILLS", "assets/stills"))
    return base.is_dir() and any(p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp") for p in base.rglob("*"))


def estimate_video(settings: Settings, channel: str, gw, script_chars: int = 320) -> dict:
    """USD estimate for ONE video: 'total_usd' with the providers that would be used right now (free tiers
    count as 0) and 'paid_fallback_usd' if every free option were exhausted."""
    ch = settings.channels[channel]
    routes = ch.get("routes", {})
    retake = float(settings.prices.get("retake_factor", 1.5))
    exp = {"images": 0.0, "video": 0.0, "tts": 0.0, "llm": 0.0}
    worst = dict(exp)
    used: dict[str, str] = {}

    def add(bucket, route, units, est_tokens=0, tin=0, tout=0):
        e, p = _pick(gw, route, est_tokens, units)
        for target, cand in ((exp, e), (worst, p or e)):
            if cand is None:
                continue
            if cand["kind"] == "llm":
                c = gw.llm_price(cand, tin, tout)
            else:
                c = units * gw.unit_price(cand)
            billed = c if (target is worst or gw.billing(cand) == "paid") else 0.0
            target[bucket] += billed
        if e:
            used.setdefault(bucket, e["key"])

    vroutes = routes.get("video", {})
    for shot in ch.get("shots", []):
        if shot["kind"] not in GENERATED_KINDS:
            continue
        add("images", routes["image"], 1 * retake)
        vr = vroutes.get(shot["kind"]) or vroutes.get("default")
        add("video", vr, float(shot["seconds"]) * retake)
    if ch.get("voice") == "tts" and routes.get("tts"):
        add("tts", routes["tts"], script_chars / 15)
    lina = settings.agents["lina"]
    for route, tin, tout in [(lina["draft_route"], 1500, 700), (lina["final_route"], 1800, 700),
                             (settings.agents["visual"]["route"], 1200, 600), (lina["review_route"], 1500, 300)]:
        add("llm", route, 0, tin + tout, tin, tout)
    total = sum(exp.values())
    wtotal = sum(worst.values())
    return {"channel": channel, **{k: round(v, 4) for k, v in exp.items()}, "total_usd": round(total, 4),
            "total_brl": round(total * settings.fx, 2), "paid_fallback_usd": round(wtotal, 4),
            "providers": used}

"""Price table lookups (config/prices.yaml) and pre-flight estimates."""

from __future__ import annotations

from .config import Settings


def llm_cost(settings: Settings, model: str, tokens_in: int, tokens_out: int) -> tuple[float, str]:
    table = settings.prices.get("llm_per_million", {})
    if model in table:
        p, src = table[model], "prices.yaml"
    else:
        p, src = table.get("default", {"in": 3.0, "out": 15.0}), "price_unknown(default)"
    return (tokens_in * p["in"] + tokens_out * p["out"]) / 1_000_000, src


def gen_unit_price(settings: Settings, kind: str, model_key: str) -> float:
    section = {"image": "image", "video": "video_per_second", "tts": "tts_per_1k_chars"}[kind]
    entry = settings.prices.get(section, {}).get(model_key)
    if entry is None:
        raise KeyError(f"'{model_key}' nao esta em prices.yaml [{section}]")
    return float(entry["usd"])


def fal_id(settings: Settings, kind: str, model_key: str) -> str:
    section = {"image": "image", "video": "video_per_second", "tts": "tts_per_1k_chars"}[kind]
    return settings.prices[section][model_key]["fal_id"]


GENERATED_KINDS = {"presenter", "hands_macro", "broll", "product_broll", "list_item"}


def estimate_video(settings: Settings, channel: str, script_chars: int = 320) -> dict:
    """Pre-flight estimate for ONE video of a channel (USD), before any spend."""
    ch = settings.channels[channel]
    models = ch.get("models", {})
    retake = float(settings.prices.get("retake_factor", 1.5))
    gen_shots = [s for s in ch.get("shots", []) if s["kind"] in GENERATED_KINDS]
    n_img = len(gen_shots)
    seconds = sum(s["seconds"] for s in gen_shots)
    img = n_img * gen_unit_price(settings, "image", models["image"]) * retake
    vid = seconds * gen_unit_price(settings, "video", models["video"]) * retake
    tts_model = models.get("tts", "none") if ch.get("voice") == "tts" else "none"
    tts = script_chars / 1000 * gen_unit_price(settings, "tts", tts_model)
    # LLM: garimpo share + lina draft+final + visual + reviewer, ~ rough token budget
    llm = 0.0
    for model, tin, tout in [
        (settings.agents["lina"].get("draft_model"), 1500, 700),
        (settings.agents["lina"].get("final_model"), 1800, 700),
        (settings.agents["visual"].get("model"), 1200, 600),
        (settings.agents["revisor"].get("model"), 1500, 300),
    ]:
        llm += llm_cost(settings, model, tin, tout)[0]
    total = img + vid + tts + llm
    return {"channel": channel, "images": round(img, 4), "video": round(vid, 4), "tts": round(tts, 4),
            "llm": round(llm, 4), "total_usd": round(total, 4), "total_brl": round(total * settings.fx, 2),
            "generated_seconds": seconds, "n_images": n_img}

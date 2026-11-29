"""Loads YAML config (with ${VAR:-default} expansion from the environment / .env) and validates it."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(os.environ.get("STUDIO_ROOT", Path(__file__).resolve().parents[2]))
_VAR = re.compile(r"\$\{([A-Z0-9_]+)(?::-([^}]*))?\}")


def load_env() -> None:
    try:
        from dotenv import load_dotenv

        load_dotenv(ROOT / ".env", override=False)
    except ImportError:  # pragma: no cover
        pass


def _expand(obj: Any) -> Any:
    if isinstance(obj, str):
        return _VAR.sub(lambda m: os.environ.get(m.group(1)) or (m.group(2) or ""), obj)
    if isinstance(obj, dict):
        return {k: _expand(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_expand(v) for v in obj]
    return obj


def read_yaml(name: str, config_dir: Path | None = None) -> dict:
    path = (config_dir or ROOT / "config") / name
    with open(path, encoding="utf-8") as f:
        return _expand(yaml.safe_load(f) or {})


def provider_of(model: str) -> str:
    """Provider *family* of a LiteLLM model id. openrouter/anthropic/x -> anthropic."""
    parts = model.split("/")
    if parts[0] == "openrouter" and len(parts) > 2:
        return parts[1]
    if parts[0] in ("vertex_ai", "gemini"):
        return "google"
    return parts[0]


def is_mock() -> bool:
    return os.environ.get("STUDIO_MOCK", "0").lower() in ("1", "true", "yes")


@dataclass
class Settings:
    channels: dict
    agents: dict
    budgets: dict
    prices: dict
    topics_seed: list
    niche: str = "Casa Esperta"
    phase: int = 1
    pillars: list = field(default_factory=list)
    models: dict = field(default_factory=dict)
    mock: bool = False

    @property
    def fx(self) -> float:
        return float(os.environ.get("STUDIO_FX_BRL_PER_USD") or self.prices.get("fx_brl_per_usd", 5.5))

    @property
    def active_channels(self) -> dict:
        return {k: v for k, v in self.channels.items() if v.get("enabled", True)}

    @property
    def db_path(self) -> Path:
        if self.mock:
            return ROOT / os.environ.get("STUDIO_MOCK_DB", "data/studio-mock.db")
        return ROOT / os.environ.get("STUDIO_DB", "data/studio.db")

    @property
    def output_dir(self) -> Path:
        base = ROOT / os.environ.get("STUDIO_OUTPUT", "output")
        return base / "mock" if self.mock else base


def load_settings(mock: bool | None = None, config_dir: Path | None = None) -> Settings:
    load_env()
    ch = read_yaml("channels.yaml", config_dir)
    ag = read_yaml("agents.yaml", config_dir)
    s = Settings(
        channels=ch.get("channels", {}),
        agents=ag.get("agents", {}),
        models=ag.get("models", {}),
        budgets=read_yaml("budgets.yaml", config_dir),
        prices=read_yaml("prices.yaml", config_dir),
        topics_seed=read_yaml("topics_seed.yaml", config_dir).get("topics", []),
        niche=ch.get("niche", "Casa Esperta"),
        phase=int(ch.get("phase", 1)),
        pillars=ch.get("pillars", []),
        mock=is_mock() if mock is None else mock,
    )
    validate(s)
    return s


class ConfigError(ValueError):
    pass


def validate(s: Settings) -> list[str]:
    """Raise on hard errors; return warnings."""
    errors, warnings = [], []
    if not 2 <= len(s.active_channels) <= 6:
        warnings.append(f"{len(s.active_channels)} canais ativos; o teste A/B foi pensado para 3 ou 4.")
    lina = s.agents.get("lina", {})
    for key in ("draft_model", "final_model"):
        m = lina.get(key)
        if m and lina.get("reviewer") and provider_of(m) == provider_of(lina["reviewer"]):
            errors.append(f"lina.{key}={m} e lina.reviewer={lina['reviewer']} sao do mesmo provedor: "
                          "a revisao cruzada exige provedores diferentes.")
    for name, ch in s.channels.items():
        img, vid = ch.get("models", {}).get("image"), ch.get("models", {}).get("video")
        if img and img not in s.prices.get("image", {}):
            errors.append(f"canal {name}: imagem '{img}' nao esta em prices.yaml")
        if vid and vid not in s.prices.get("video_per_second", {}):
            errors.append(f"canal {name}: video '{vid}' nao esta em prices.yaml")
        if not ch.get("ai_label"):
            errors.append(f"canal {name}: ai_label e obrigatorio (selo de IA desde o 1o segundo)")
        if "budget" not in ch:
            errors.append(f"canal {name}: defina budget.daily_usd e budget.monthly_usd")
    if errors:
        raise ConfigError("\n".join(errors))
    return warnings


def available_keys() -> dict[str, bool]:
    names = ["ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "FAL_KEY"]
    return {n: bool(os.environ.get(n)) for n in names}

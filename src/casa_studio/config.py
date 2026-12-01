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
    providers: dict
    topics_seed: list
    niche: str = "Casa Esperta"
    phase: int = 1
    pillars: list = field(default_factory=list)
    mock: bool = False

    def candidate(self, key: str) -> dict:
        """Catalog entry (config/prices.yaml) by key, with its kind and key attached."""
        for kind in ("llm", "decision", "image", "video", "tts"):
            if key in self.prices.get(kind, {}):
                return {**self.prices[kind][key], "key": key, "kind": kind}
        raise KeyError(f"'{key}' nao esta em config/prices.yaml")

    def route(self, name: str) -> list[dict]:
        if name not in self.providers.get("routes", {}):
            raise KeyError(f"rota '{name}' nao existe em config/providers.yaml")
        return [self.candidate(k) for k in self.providers["routes"][name]]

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
    def stills_dir(self) -> Path:
        """Anchored at the project root like the database and the output folder: resolved against the
        current directory, a run started elsewhere finds no photos and silently falls back to image
        generation."""
        return ROOT / os.environ.get("STUDIO_STILLS", "assets/stills")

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
        providers=read_yaml("providers.yaml", config_dir),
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
    routes = s.providers.get("routes", {})
    for rname, keys in routes.items():
        for k in keys:
            try:
                s.candidate(k)
            except KeyError as e:
                errors.append(f"rota {rname}: {e}")
    for name, a in s.agents.items():
        for key in ("route", "draft_route", "final_route", "review_route", "fallback_route"):
            if a.get(key) and a[key] not in routes:
                errors.append(f"agente {name}: {key}='{a[key]}' nao existe em providers.yaml")
    for qid, q in (s.agents.get("validador", {}).get("questions") or {}).items():
        t = q.get("type")
        if t not in ("noul", "choice", "score") or not q.get("instructions"):
            errors.append(f"validador.{qid}: type deve ser noul|choice|score e instructions e obrigatorio")
        elif t == "choice" and (not isinstance(q.get("criteria"), dict) or not set(q.get("pass") or []) <= set(q["criteria"])
                                or not q.get("pass")):
            errors.append(f"validador.{qid}: choice precisa de criteria (mapa) e pass (opcoes boas)")
        elif t == "score" and (not isinstance(q.get("criteria"), list) or len(q["criteria"]) < 2):
            errors.append(f"validador.{qid}: score precisa de criteria (lista de 2+ niveis, do pior ao melhor)")
    lina = s.agents.get("lina", {})
    if not errors and lina.get("draft_route") and lina.get("review_route"):
        review_fams = {s.candidate(k).get("family") for k in routes[lina["review_route"]]}
        for k in routes[lina["draft_route"]]:
            fam = s.candidate(k).get("family")
            if not review_fams - {fam}:
                errors.append(f"revisao cruzada impossivel: todo candidato de '{lina['review_route']}' e da familia "
                              f"'{fam}', a mesma do rascunho '{k}'. Inclua um revisor de outro fabricante.")
    for name, ch in s.channels.items():
        r = ch.get("routes", {})
        vids = r.get("video", {})
        for rn in [r.get("image"), r.get("tts"), *(vids.values() if isinstance(vids, dict) else [vids])]:
            if rn and rn not in routes:
                errors.append(f"canal {name}: rota '{rn}' nao existe em providers.yaml")
        if not r.get("image") or not vids:
            errors.append(f"canal {name}: defina routes.image e routes.video")
        if not ch.get("ai_label"):
            errors.append(f"canal {name}: ai_label e obrigatorio (selo de IA desde o 1o segundo)")
        if "budget" not in ch:
            errors.append(f"canal {name}: defina budget.daily_usd e budget.monthly_usd")
    if errors:
        raise ConfigError("\n".join(errors))
    return warnings


def available_keys() -> dict[str, bool]:
    names = ["GEMINI_API_KEY", "ANTHROPIC_API_KEY", "GROQ_API_KEY", "ZAI_API_KEY", "DEEPSEEK_API_KEY",
             "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN"]
    return {n: bool(os.environ.get(n)) for n in names}

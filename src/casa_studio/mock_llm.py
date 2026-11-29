"""Deterministic fake LLM for --mock mode and tests (no keys, no network)."""

from __future__ import annotations

import json
import re


def _field(user: str, name: str, default: str = "") -> str:
    m = re.search(rf"^{name}:\s*(.+)$", user, re.MULTILINE)
    return m.group(1).strip() if m else default


def mock_responder(agent: str, system: str, user: str) -> str:
    topic = _field(user, "TEMA", "Truque de casa")
    channel = _field(user, "CANAL", "apresentadora")
    pillar = _field(user, "PILAR", "limpeza")
    n_shots = int(_field(user, "CORTES", "4") or 4)
    if agent == "garimpo":
        return json.dumps({"topics": [
            {"title": f"[mock] O erro mais comum em {pillar}", "pillar": pillar,
             "future_product": "produto a definir", "angle": "curiosidade"},
            {"title": f"[mock] 3 truques de {pillar} que ninguem usa", "pillar": pillar,
             "future_product": "produto a definir", "angle": "lista"},
        ]}, ensure_ascii=False)
    if agent == "lina":
        short = topic[:70]
        beats = [
            {"t": "0-2s", "line": f"{short}?", "on_screen": short},
            {"t": "2-10s", "line": "Olha o que acontece quando voce faz do jeito certo.", "on_screen": "Do jeito certo"},
            {"t": "10-18s", "line": "O detalhe do material explica: e fisica, nao magica.", "on_screen": "O motivo"},
            {"t": "18-21s", "line": "Segue pra ver a parte 2.", "on_screen": "Segue pra parte 2"},
        ]
        return json.dumps({
            "hook": f"{short}?", "beats": beats[: max(2, min(len(beats), n_shots))],
            "caption": f"{topic} | parte 1 #casaesperta",
            "hashtags": ["#casaesperta", "#dicasdecasa", "#curiosidades", f"#{pillar}"],
            "cta": "Segue pra ver a parte 2", "facts_to_check": ["[mock] nenhum dado tecnico usado"],
            "channel": channel,
        }, ensure_ascii=False)
    if agent == "visual":
        frames = [{"shot": i, "prompt": f"[mock] 9:16 vertical, {pillar}, cena {i + 1} sobre '{topic[:40]}', "
                   "luz frontal suave, produto real no terco central, sem texto, sem logos"}
                  for i in range(n_shots)]
        return json.dumps({"frames": frames}, ensure_ascii=False)
    if agent == "revisor":
        return json.dumps({"verdict": "approve", "issues": [], "notes": "[mock] revisao simulada"})
    if agent == "nexo":
        return "[mock] Resumo do Nexo: compare os formatos com pelo menos 1.000 views por video antes de decidir."
    return "{}"

"""Deterministic compliance checks run on every script BEFORE the LLM reviewer and before any spend.

Rules (TikTok + CDC + plano Casa Esperta): AI label from 1st second, no fake testimonials, no fake
scarcity / sales counts, no health promises, no alcohol shown, phase-1 has no shop CTA, real product only.
"""

from __future__ import annotations

import re
import unicodedata


def _norm(t: str) -> str:
    t = unicodedata.normalize("NFKD", t.lower())
    return "".join(c for c in t if not unicodedata.combining(c))


RULES: list[tuple[str, str]] = [
    (r"\b(comprei e amei|minha cliente|meus clientes amaram|depoimento|testei e aprovo)\b",
     "depoimento/experiencia inventada (proibido: apresentadora e de IA)"),
    (r"\b(ultimas unidades|so hoje|acaba hoje|restam \d+|vagas limitadas|corre que acaba|estoque acabando)\b",
     "escassez nao verificavel (CDC art. 37)"),
    (r"\b(\d[\d.]* (vendidos|vendas)|mais vendido do brasil)\b",
     "numero de vendas so se aparecer no painel da loja; remova ou confirme"),
    (r"\b(cura|emagrece|trata (doenca|dor|ansiedade)|previne doenca|garante saude|medicamento|anvisa aprova)\b",
     "promessa de saude/resultado (proibido)"),
    (r"\b(whisky|whiskey|uisque|vodka|cachaca|cerveja|vinho|gin|rum|tequila|bebida alcoolica|alcool|drink com alcool)\b",
     "alcool em cena/fala: use drink sem alcool (regra do plano; alcool reduz alcance e e categoria restrita)"),
]
PHASE1_FORBIDDEN = (r"\b(carrinho laranja|link na bio|compre agora|clique no produto|cupom|frete gratis)\b",
                    "fase 1 nao tem link: CTA deve ser 'segue pra parte 2' ou 'salva pra lembrar'")


def script_text(script: dict) -> str:
    parts = [script.get("hook", ""), script.get("caption", ""), script.get("cta", "")]
    for b in script.get("beats", []):
        parts += [b.get("line", ""), b.get("on_screen", "")]
    return "\n".join(p for p in parts if p)


def check_script(script: dict, phase: int = 1) -> list[str]:
    text = _norm(script_text(script))
    text = re.sub(r"\b(sem|zero|0%)\s+alcool\b", "", text)  # "drink sem alcool" is exactly what we want
    issues = [msg for pat, msg in RULES if re.search(pat, text)]
    if phase == 1 and re.search(PHASE1_FORBIDDEN[0], text):
        issues.append(PHASE1_FORBIDDEN[1])
    if not script.get("beats"):
        issues.append("roteiro sem beats (0-2s gancho, demonstracao, prova, CTA)")
    elif len(script.get("hook", "")) > 90:
        issues.append("gancho longo demais para 0-2 s (max ~90 caracteres)")
    return issues


def caption_with_disclosure(script: dict, ai_label: str) -> str:
    tags = " ".join(script.get("hashtags", []))
    return f"{script.get('caption', '').strip()}\n\n{tags}\n\n⚠️ {ai_label}. #conteudogeradoporIA"

"""VALIDADOR: Gemini Decision 1 (Decisions API). It never writes text: it answers typed questions
(noul = yes/no probability, choice = pick one option, score = ordered rubric) about the script, and the
pipeline sends the script back for rework when any check is below its threshold.

Runs twice: after the script is written (stage 'script') and again right before the final approval ('final').
Billed on input tokens only (output is always 0); free on the Gemini free tier. Every call goes through the
gateway, so it is logged in the ledger/FinOps like any other call (kind='decision')."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

import httpx

from .gateway import Gateway, NoProvider, RateLimited, Unavailable

URL = "https://generativelanguage.googleapis.com/v1beta/decisions"


@dataclass
class Verdict:
    ok: bool
    stage: str
    checks: dict = field(default_factory=dict)   # id -> {value, threshold, passed, confidence, raw}
    candidate: str | None = None
    skipped: str | None = None
    unavailable: str | None = None      # Decision 1 AND the Claude fallback failed: NOT a pass
    via: str = "decision"               # decision | decision_fallback (Claude) | mock
    calibrated: bool = True             # Decision 1 probabilities are calibrated; Claude's are not
    independent: bool | None = None     # False when the validator is the writer's own manufacturer
    decision_error: str | None = None   # why Decision 1 was not used

    @property
    def failed(self) -> list[str]:
        if self.unavailable:
            return ["validacao_indisponivel"]
        return [k for k, c in self.checks.items() if not c["passed"]]

    def feedback(self) -> str:
        if self.unavailable:
            return f"validacao indisponivel: {self.unavailable}"
        return "; ".join(f"{k} ({self.checks[k]['value']:.2f} < {self.checks[k]['threshold']:.2f}): "
                         f"{self.checks[k]['instructions']}" for k in self.failed)

    def as_dict(self) -> dict:
        return {"ok": self.ok, "stage": self.stage, "candidate": self.candidate, "skipped": self.skipped,
                "unavailable": self.unavailable, "via": self.via, "calibrated": self.calibrated,
                "independent": self.independent, "decision_error": self.decision_error,
                "failed": self.failed, "checks": self.checks}


def _api_questions(questions: dict) -> dict:
    out = {}
    for qid, q in questions.items():
        item = {"type": q["type"], "instructions": q["instructions"]}
        if q.get("criteria") is not None:
            item["criteria"] = q["criteria"]
        out[qid] = item
    return out


def value_of(q: dict, ans: dict) -> float:
    """Normalize any answer to 0..1 where higher = better (passes)."""
    t = q["type"]
    if t == "noul":
        v = float(ans.get("noul", 0.0))
        return 1.0 - v if q.get("bad_if_yes") else v
    if t == "choice":
        probs = ans.get("probabilities") or {}
        good = q.get("pass", [])
        if probs:
            return float(sum(probs.get(k, 0.0) for k in good))
        return 1.0 if ans.get("choice") in good else 0.0
    if t == "score":
        levels = len(q.get("criteria") or []) or 2
        return float(ans.get("score", 0.0)) / max(levels - 1, 1)
    raise ValueError(f"tipo de pergunta desconhecido: {t}")


def mock_answers(questions: dict) -> dict:
    """Deterministic passing answers for --mock/tests (override Gateway.decision_responder to simulate failures)."""
    out = {}
    for qid, q in questions.items():
        if q["type"] == "noul":
            out[qid] = {"type": "noul", "noul": 0.05 if q.get("bad_if_yes") else 0.95, "confidence": 0.9}
        elif q["type"] == "choice":
            keys = list(q["criteria"])
            good = (q.get("pass") or keys[:1])[0]
            out[qid] = {"type": "choice", "choice": good, "confidence": 0.9,
                        "probabilities": {k: (0.95 if k == good else 0.05 / max(len(keys) - 1, 1)) for k in keys}}
        else:
            n = len(q["criteria"])
            out[qid] = {"type": "score", "score": n - 1 - 0.1, "confidence": 0.9}
    return out


def mock_fallback_reply(questions: dict) -> str:
    out = {}
    for qid, q in questions.items():
        if q["type"] == "noul":
            out[qid] = {"p": 0.05 if q.get("bad_if_yes") else 0.95}
        elif q["type"] == "choice":
            good = (q.get("pass") or list(q["criteria"])[:1])[0]
            out[qid] = {"choice": good, "probs": {k: (0.9 if k == good else 0.1 / max(len(q["criteria"]) - 1, 1))
                                                  for k in q["criteria"]}}
        else:
            out[qid] = {"level": len(q["criteria"]) - 1, "p": 0.8}
    return json.dumps(out)


def call_decisions(cand: dict, text: str, questions: dict) -> tuple[dict, int]:
    key = os.environ["GEMINI_API_KEY"]
    try:
        r = httpx.post(URL, headers={"x-goog-api-key": key}, timeout=60,
                       json={"model": cand["model"], "input": text, "questions": _api_questions(questions)})
    except httpx.HTTPError as e:   # timeout / connection: treat like a 503 (short cooldown, fallback)
        raise RateLimited(f"{cand['key']}: {type(e).__name__}", overloaded=True) from e
    if r.status_code == 429:
        raise RateLimited(f"{cand['key']}: {r.status_code} {r.text[:200]}", per_day="perday" in r.text.lower().replace(" ", ""))
    if r.status_code >= 500:
        raise RateLimited(f"{cand['key']}: {r.status_code} {r.text[:200]}", overloaded=True)
    if r.status_code in (400, 401, 403, 404):
        raise Unavailable(f"{cand['key']}: HTTP {r.status_code} {r.text[:200]}")
    r.raise_for_status()
    j = r.json()
    if (j.get("prompt_feedback") or {}).get("block_reason"):
        raise Unavailable(f"{cand['key']}: entrada bloqueada ({j['prompt_feedback']['block_reason']})")
    tin = int((j.get("usage") or {}).get("total_input_tokens") or 0)
    answers = j.get("answers")
    if not isinstance(answers, dict) or any(not isinstance(answers.get(q), dict) for q in questions):
        # parse error / missing answers: never read as a pass; the route fails over to the Claude fallback
        raise Unavailable(f"{cand['key']}: resposta sem todas as respostas ({sorted((answers or {}).keys())[:10]})",
                          usage={"tokens_in": tin, "tokens_out": 0})
    return answers, tin


FALLBACK_SYSTEM = """Voce e um VALIDADOR. Nao escreva texto livre. Responda APENAS um objeto JSON, sem markdown, sem
comentario, sem nada antes ou depois. Para cada id de pergunta recebido, use exatamente:
- tipo noul (sim/nao): {"<id>": {"p": <0.00 a 1.00 = probabilidade de a resposta ser SIM>}}
- tipo choice: {"<id>": {"choice": "<uma das opcoes>", "probs": {"<opcao>": <0..1>, ...}}} (probs somam 1)
- tipo score: {"<id>": {"level": <indice inteiro do nivel, 0 = o primeiro da lista>, "p": <0..1 = sua confianca>}}
Seja rigoroso e honesto; na duvida, probabilidade baixa."""


def fallback_prompt(text: str, questions: dict) -> str:
    qs = {}
    for qid, q in questions.items():
        item = {"tipo": q["type"], "pergunta": q["instructions"]}
        if q.get("criteria") is not None:
            item["criterios"] = q["criteria"]
        qs[qid] = item
    return f"CONTEUDO A VALIDAR:\n{text}\n\nPERGUNTAS (responda todas, JSON apenas):\n{json.dumps(qs, ensure_ascii=False)}"


def parse_fallback(reply: str, questions: dict) -> dict:
    """Claude JSON -> the same answer shape as Decision 1 (so value_of/thresholds are identical)."""
    s, e = reply.find("{"), reply.rfind("}")
    if s < 0 or e <= s:
        raise ValueError("sem JSON")
    raw = json.loads(reply[s:e + 1])
    out = {}
    for qid, q in questions.items():
        a = raw.get(qid)
        if not isinstance(a, dict):
            raise ValueError(f"faltou a resposta de {qid}")
        if q["type"] == "noul":
            out[qid] = {"type": "noul", "noul": min(max(float(a["p"]), 0.0), 1.0), "confidence": None}
        elif q["type"] == "choice":
            probs = {k: float(v) for k, v in (a.get("probs") or {}).items() if k in q["criteria"]}
            if not probs and a.get("choice") not in q["criteria"]:
                raise ValueError(f"{qid}: escolha invalida")
            out[qid] = {"type": "choice", "choice": a.get("choice"), "probabilities": probs, "confidence": None}
        else:
            lvl = int(a["level"])
            n = len(q["criteria"])
            out[qid] = {"type": "score", "score": min(max(lvl, 0), n - 1), "confidence": a.get("p")}
    return out


def build_input(stage: str, channel: str, ch: dict, script: dict, caption: str | None = None) -> str:
    parts = [f"ETAPA: {stage}", f"CANAL: {channel}", f"ESTILO: {ch.get('style', '')}",
             f"SELO_DE_IA_GRAVADO_NO_VIDEO_DESDE_0S: {ch.get('ai_label', '')}",
             "ROTEIRO (JSON):", json.dumps(script, ensure_ascii=False)]
    if caption is not None:
        parts += ["LEGENDA_FINAL:", caption]
    return "\n".join(parts)


def validate(gw: Gateway, stage: str, text: str, *, channel: str | None, video_id: str | None,
             agent: str = "validador", writer_family: str | None = None) -> Verdict:
    a = gw.s.agents.get(agent)
    if not a:
        return Verdict(ok=True, stage=stage, skipped="validador nao configurado")
    thr_default = float(a.get("threshold", 0.7))
    questions = {k: q for k, q in a.get("questions", {}).items() if stage in q.get("stages", ["script", "final"])}
    if not questions:
        return Verdict(ok=True, stage=stage, skipped="sem perguntas para esta etapa")
    est_in = len(text) // 3 + 60 * len(questions)

    def run(cand):
        if gw.decision_responder is not None:
            answers, tin = gw.decision_responder(questions), est_in
        elif gw.s.mock:
            answers, tin = mock_answers(questions), est_in
        else:
            answers, tin = call_decisions(cand, text, questions)
        return answers, {"tokens_in": tin, "tokens_out": 0, "note": f"validador:{stage}"}

    via, calibrated, independent, decision_error = "decision", True, True, None
    try:
        answers = gw._route_call("decision", a.get("route", "decision"), agent=agent, channel=channel,
                                 video_id=video_id, tier=stage, est_tokens=est_in, units=0,
                                 est_cost_fn=lambda c: gw.llm_price(c, est_in, 0), run_fn=run)
    except NoProvider as e:
        # Decision 1 failed (timeout/5xx/429/auth/parse). Never a pass: ask Claude the SAME questions.
        decision_error = str(e)[:400]
        fb_route = a.get("fallback_route")
        if not fb_route:
            return Verdict(ok=False, stage=stage, unavailable=f"Decision 1 falhou e nao ha fallback: {decision_error}",
                           decision_error=decision_error)
        user = fallback_prompt(text, questions)
        fb_out = max(800, 120 * len(questions))
        fb_in = len(user) // 3 + len(FALLBACK_SYSTEM) // 3

        def run_fb(cand):
            indep = cand.get("family") != writer_family if writer_family else None
            flags = f"calibrated=false independent={'unknown' if indep is None else str(indep).lower()}"
            if gw.decision_fallback_responder is not None or gw.s.mock:
                reply = (gw.decision_fallback_responder or mock_fallback_reply)(questions)
                tin, tout = fb_in, len(reply) // 4
            else:
                mt = max(fb_out, int(cand.get("min_output_tokens", 0)))
                reply, tin, tout = gw._litellm(cand["model"], FALLBACK_SYSTEM, user, mt)
            usage = {"tokens_in": tin, "tokens_out": tout, "note": f"validador:{stage} {flags}",
                     "calibrated": 0, "independent": None if indep is None else int(indep)}
            try:
                return (parse_fallback(reply, questions), indep), usage
            except (ValueError, KeyError, TypeError) as err:
                raise Unavailable(f"{cand['key']}: JSON invalido do fallback ({err})",
                                  usage={"tokens_in": tin, "tokens_out": tout}) from err

        try:
            answers, independent = gw._route_call(
                "decision_fallback", fb_route, agent=agent, channel=channel, video_id=video_id, tier=stage,
                est_tokens=fb_in + fb_out, units=0, est_cost_fn=lambda c: gw.llm_price(c, fb_in, fb_out),
                run_fn=run_fb)
        except Exception as e2:  # noqa: BLE001 - NoProvider/BudgetExceeded: fail CLOSED, never a silent pass
            return Verdict(ok=False, stage=stage, unavailable=f"Decision 1 e fallback Claude falharam: {str(e2)[:300]}",
                           decision_error=decision_error, via="decision_fallback", calibrated=False)
        via, calibrated = "decision_fallback", False
    if via == "decision" and writer_family:
        independent = writer_family != "google"
    elif via == "decision":
        independent = None
    checks = {}
    for qid, q in questions.items():
        ans = answers.get(qid)
        thr = float(q.get("threshold", thr_default))
        if ans is None:
            checks[qid] = {"value": 0.0, "threshold": thr, "passed": False, "confidence": None,
                           "instructions": q["instructions"], "raw": None}
            continue
        v = value_of(q, ans)
        checks[qid] = {"value": round(v, 3), "threshold": thr, "passed": v >= thr,
                       "confidence": ans.get("confidence"), "instructions": q["instructions"], "raw": ans}
    return Verdict(ok=all(c["passed"] for c in checks.values()), stage=stage, checks=checks,
                   candidate=gw.last.get("key"), via=via, calibrated=calibrated, independent=independent,
                   decision_error=decision_error)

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

from .gateway import Gateway, RateLimited, Unavailable

URL = "https://generativelanguage.googleapis.com/v1beta/decisions"


@dataclass
class Verdict:
    ok: bool
    stage: str
    checks: dict = field(default_factory=dict)   # id -> {value, threshold, passed, confidence, raw}
    candidate: str | None = None
    skipped: str | None = None

    @property
    def failed(self) -> list[str]:
        return [k for k, c in self.checks.items() if not c["passed"]]

    def feedback(self) -> str:
        return "; ".join(f"{k} ({self.checks[k]['value']:.2f} < {self.checks[k]['threshold']:.2f}): "
                         f"{self.checks[k]['instructions']}" for k in self.failed)

    def as_dict(self) -> dict:
        return {"ok": self.ok, "stage": self.stage, "candidate": self.candidate, "skipped": self.skipped,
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


def call_decisions(cand: dict, text: str, questions: dict) -> tuple[dict, int]:
    key = os.environ["GEMINI_API_KEY"]
    r = httpx.post(URL, headers={"x-goog-api-key": key}, timeout=60,
                   json={"model": cand["model"], "input": text, "questions": _api_questions(questions)})
    if r.status_code in (429, 503):
        raise RateLimited(f"{cand['key']}: {r.status_code} {r.text[:200]}", per_day="perday" in r.text.lower().replace(" ", ""))
    if r.status_code in (400, 401, 403, 404):
        raise Unavailable(f"{cand['key']}: HTTP {r.status_code} {r.text[:200]}")
    r.raise_for_status()
    j = r.json()
    if (j.get("prompt_feedback") or {}).get("block_reason"):
        raise Unavailable(f"{cand['key']}: entrada bloqueada ({j['prompt_feedback']['block_reason']})")
    tin = int((j.get("usage") or {}).get("total_input_tokens") or 0)
    return j.get("answers") or {}, tin


def build_input(stage: str, channel: str, ch: dict, script: dict, caption: str | None = None) -> str:
    parts = [f"ETAPA: {stage}", f"CANAL: {channel}", f"ESTILO: {ch.get('style', '')}",
             f"SELO_DE_IA_GRAVADO_NO_VIDEO_DESDE_0S: {ch.get('ai_label', '')}",
             "ROTEIRO (JSON):", json.dumps(script, ensure_ascii=False)]
    if caption is not None:
        parts += ["LEGENDA_FINAL:", caption]
    return "\n".join(parts)


def validate(gw: Gateway, stage: str, text: str, *, channel: str | None, video_id: str | None,
             agent: str = "validador") -> Verdict:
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

    answers = gw._route_call("decision", a.get("route", "decision"), agent=agent, channel=channel,
                             video_id=video_id, tier=stage, est_tokens=est_in, units=0,
                             est_cost_fn=lambda c: gw.llm_price(c, est_in, 0), run_fn=run)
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
                   candidate=gw.last.get("key"))

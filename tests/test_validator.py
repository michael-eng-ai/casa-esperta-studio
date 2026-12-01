"""VALIDADOR (Gemini Decision 1): typed checks after the script and before the final approval."""

import json

import httpx
import pytest

from casa_studio import db, validator
from casa_studio.config import ConfigError, validate
from casa_studio.finops import report
from casa_studio.gateway import Gateway
from casa_studio.pipeline import AWAIT_FINAL, NEEDS_FIX, READY, SCRIPTED


def _one_channel(settings, keep="maos_macro"):
    for name, ch in settings.channels.items():
        ch["enabled"] = name == keep
        for shot in ch["shots"]:
            shot["seconds"] = 1


def _failing(*bad):
    def responder(questions):
        ans = validator.mock_answers(questions)
        for q in bad:
            if q in ans:
                ans[q] = {"type": "noul", "noul": 0.2, "confidence": 0.9}
        return ans
    return responder


def test_value_normalization():
    assert validator.value_of({"type": "noul"}, {"noul": 0.8}) == 0.8
    assert validator.value_of({"type": "noul", "bad_if_yes": True}, {"noul": 0.8}) == pytest.approx(0.2)
    q = {"type": "choice", "pass": ["natural"], "criteria": {"natural": "", "formal": "", "traduzido": ""}}
    assert validator.value_of(q, {"choice": "natural", "probabilities": {"natural": 0.7, "formal": 0.3}}) == 0.7
    s = {"type": "score", "criteria": ["a", "b", "c", "d"]}
    assert validator.value_of(s, {"score": 1.5}) == 0.5


def test_script_validated_and_logged_free_with_zero_output(settings, studio, con):
    _one_channel(settings)
    (vid,) = studio.plan(1)
    studio.produce()
    rows = db.rows(con, "SELECT * FROM ledger WHERE kind='decision'")
    assert len(rows) == 1
    r = rows[0]
    assert r["agent"] == "validador" and r["candidate"] == "gemini-decision-1" and r["billing"] == "free"
    assert r["tokens_in"] > 0 and r["tokens_out"] == 0 and r["cost_usd"] == 0 and r["shadow_usd"] > 0
    assert r["tier"] == "script"
    val = json.loads(studio.video(vid)["review_json"])["validation"][0]
    assert val["ok"] and "ai_label_present" not in val["checks"]          # final-only check
    assert {"claims_true", "no_fake_testimonial", "hook_in_first_3s", "portuguese_natural"} <= set(val["checks"])
    fin = report(settings, con)
    assert any(x["k"] == "decision" for x in fin["by_kind"])


def test_below_threshold_triggers_rework_then_needs_fix(settings, studio, con):
    _one_channel(settings)
    studio.gw.decision_responder = _failing("no_fake_testimonial")
    (vid,) = studio.plan(1)
    finals_before = db.one(con, "SELECT COUNT(*) FROM ledger WHERE agent='lina' AND tier='final'")
    studio.write_script(studio.video(vid))
    assert studio.video(vid)["status"] == NEEDS_FIX
    assert db.one(con, "SELECT COUNT(*) FROM ledger WHERE kind='decision'") == 2          # 1 check + 1 recheck
    assert db.one(con, "SELECT COUNT(*) FROM ledger WHERE agent='lina' AND tier='final'") == finals_before + 2
    val = json.loads(studio.video(vid)["review_json"])["validation"]
    assert val[-1]["failed"] == ["no_fake_testimonial"]


def test_rework_fixes_and_passes(settings, studio, con):
    _one_channel(settings)
    calls = {"n": 0}

    def responder(questions):
        calls["n"] += 1
        return _failing("claims_true")(questions) if calls["n"] == 1 else validator.mock_answers(questions)

    studio.gw.decision_responder = responder
    (vid,) = studio.plan(1)
    studio.write_script(studio.video(vid))
    assert studio.video(vid)["status"] == SCRIPTED and calls["n"] == 2


def test_final_approval_is_revalidated(settings, studio, con):
    _one_channel(settings)
    (vid,) = studio.plan(1)
    studio.produce()
    studio.approve(vid, "frames")
    studio.produce()
    assert studio.video(vid)["status"] == AWAIT_FINAL
    studio.gw.decision_responder = _failing("ai_label_present")
    assert studio.approve(vid, "final") == NEEDS_FIX
    assert db.one(con, "SELECT decision FROM approvals WHERE gate='final'") == "blocked_by_validator"
    assert db.one(con, "SELECT tier FROM ledger WHERE kind='decision' ORDER BY id DESC LIMIT 1") == "final"


def test_final_approval_force_overrides(settings, studio, con):
    _one_channel(settings)
    (vid,) = studio.plan(1)
    studio.produce()
    studio.approve(vid, "frames")
    studio.produce()
    studio.gw.decision_responder = _failing("ai_label_present")
    assert studio.approve(vid, "final", force=True) == READY


def test_decisions_rest_call(settings, con, monkeypatch):
    settings.mock = False
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    seen = {}

    def handler(req: httpx.Request):
        seen["url"] = str(req.url)
        seen["key"] = req.headers["x-goog-api-key"]
        seen["body"] = json.loads(req.content)
        answers = validator.mock_answers({k: {**q} for k, q in settings.agents["validador"]["questions"].items()})
        return httpx.Response(200, json={"answers": answers, "usage": {"total_input_tokens": 187,
                                                                       "total_output_tokens": 0}})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(validator.httpx, "post", lambda url, **kw: client.post(url, **kw))
    gw = Gateway(settings, con)
    v = validator.validate(gw, "script", "ROTEIRO: ...", channel="curiosidade", video_id="v1")
    assert v.ok
    assert seen["url"].endswith("/v1beta/decisions") and seen["key"] == "test-key"
    body = seen["body"]
    assert body["model"] == "gemini-decision-1" and "claims_true" in body["questions"]
    assert all(set(q) <= {"type", "instructions", "criteria"} for q in body["questions"].values())
    row = db.rows(con, "SELECT * FROM ledger WHERE kind='decision'")[0]
    assert row["tokens_in"] == 187 and row["tokens_out"] == 0 and row["cost_usd"] == 0 and row["mock"] == 0


def test_decisions_429_is_logged_and_raises(settings, con, monkeypatch):
    settings.mock = False
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(429, text="quota")))
    monkeypatch.setattr(validator.httpx, "post", lambda url, **kw: client.post(url, **kw))
    gw = Gateway(settings, con)
    # no ANTHROPIC_API_KEY either: Decision 1 429 + no fallback provider -> fail closed, never a pass
    verdict = validator.validate(gw, "script", "x", channel=None, video_id=None)
    assert verdict.ok is False and "decision" in verdict.unavailable and verdict.failed == ["validacao_indisponivel"]
    assert db.one(con, "SELECT status FROM ledger WHERE kind='decision'") == "rate_limited"


def test_bad_question_config_is_rejected(settings):
    settings.agents["validador"]["questions"]["portuguese_natural"]["pass"] = ["nao-existe"]
    with pytest.raises(ConfigError, match="portuguese_natural"):
        validate(settings)


def test_needs_fix_rewrite_carries_the_failure_reasons(settings, studio, con):
    """Regression (real e2e 01/12/2026): a needs_fix video was re-scripted with the identical prompt, so the LLM
    cache returned the same script and the validator failed it the same way again."""
    _one_channel(settings)
    studio.gw.decision_responder = _failing("product_shown")
    (vid,) = studio.plan(1)
    studio.write_script(studio.video(vid))
    assert studio.video(vid)["status"] == NEEDS_FIX
    seen = []
    orig = studio.gw.responder

    def spy(agent, system, user):
        seen.append(user)
        return orig(agent, system, user)

    studio.gw.responder = spy
    studio.gw.decision_responder = None
    studio.produce()
    assert "TENTATIVA_ANTERIOR_REPROVADA" in seen[0] and "product_shown" in seen[0]
    assert db.one(con, "SELECT COUNT(*) FROM ledger WHERE status='cache_hit' AND agent='lina' AND tier='draft'") == 0
    assert studio.video(vid)["status"] != NEEDS_FIX


def test_review_skipped_when_only_the_writers_maker_is_left(settings, studio, con, monkeypatch):
    """Writer on Claude and both Gemini reviewers down: never self-review; record the skip, Decision 1 still runs."""
    _one_channel(settings)
    from casa_studio.gateway import NoProvider
    orig = studio.gw.complete

    def complete(agent, *a, **kw):
        if agent == "revisor":
            raise NoProvider("text_review: gemini-4-hydrogen 503; gemini-3.8-flash 503; claude-haiku-5-5 mesmo fabricante")
        return orig(agent, *a, **kw)

    monkeypatch.setattr(studio.gw, "complete", complete)
    (vid,) = studio.plan(1)
    studio.write_script(studio.video(vid))
    v = studio.video(vid)
    review = db.jload(v["review_json"], {})["reviewer"]
    assert review["verdict"] == "skipped" and "outro fabricante" in review["skipped_reason"]
    assert db.one(con, "SELECT COUNT(*) FROM ledger WHERE agent='revisor' AND status='skipped' AND cost_usd=0") == 1
    assert db.one(con, "SELECT COUNT(*) FROM ledger WHERE agent='validador' AND status='ok'") >= 1
    assert v["status"] == SCRIPTED


# ---------------------------------------------------------------- Claude fallback (Michael 01/12/2026, t46u)
def _decision_down(questions):
    from casa_studio.gateway import RateLimited
    raise RateLimited("gemini-decision-1: 503 high demand", overloaded=True)


def test_decision_down_falls_back_to_claude_logged_uncalibrated(settings, studio, con):
    _one_channel(settings)
    studio.gw.decision_responder = _decision_down
    (vid,) = studio.plan(1)
    studio.write_script(studio.video(vid))
    v = studio.video(vid)
    val = db.jload(v["review_json"], {})["validation"][-1]
    assert val["via"] == "decision_fallback" and val["calibrated"] is False and val["ok"] is True
    assert "503" in val["decision_error"]
    row = db.rows(con, "SELECT * FROM ledger WHERE kind='decision_fallback'")[0]
    assert row["candidate"] == "claude-haiku-5-5" and row["calibrated"] == 0 and row["tokens_in"] > 0
    assert "calibrated=false" in row["note"]
    # mock writer is Gemini: Claude validating is independent of it
    assert row["independent"] == 1 and val["independent"] is True
    assert db.one(con, "SELECT COUNT(*) FROM ledger WHERE kind='decision' AND status='rate_limited'") >= 1
    assert v["status"] == SCRIPTED


def test_claude_fallback_with_claude_writer_is_marked_not_independent(settings, con):
    gw = Gateway(settings, con)
    gw.decision_responder = _decision_down
    verdict = validator.validate(gw, "script", "roteiro", channel="maos_macro", video_id="v1",
                                 writer_family="anthropic")
    assert verdict.ok and verdict.via == "decision_fallback" and verdict.independent is False
    assert db.one(con, "SELECT independent FROM ledger WHERE kind='decision_fallback'") == 0


def test_fallback_scores_use_the_same_thresholds(settings, con):
    gw = Gateway(settings, con)
    gw.decision_responder = _decision_down
    qs = settings.agents["validador"]["questions"]
    good = json.loads(validator.mock_fallback_reply(qs))
    bad_q = next(k for k, q in qs.items() if q["type"] == "noul" and not q.get("bad_if_yes"))
    good[bad_q] = {"p": 0.4}
    gw.decision_fallback_responder = lambda q: "```json\n" + json.dumps({k: good[k] for k in q}) + "\n```"
    verdict = validator.validate(gw, "script", "roteiro", channel="maos_macro", video_id="v1")
    assert not verdict.ok and verdict.failed == [bad_q] and verdict.checks[bad_q]["value"] == 0.4


def test_both_validators_down_is_never_a_pass(settings, studio, con):
    _one_channel(settings)
    studio.gw.decision_responder = _decision_down
    studio.gw.decision_fallback_responder = lambda q: "desculpe, nao posso"   # not JSON
    (vid,) = studio.plan(1)
    studio.write_script(studio.video(vid))
    v = studio.video(vid)
    val = db.jload(v["review_json"], {})["validation"]
    assert len(val) == 1 and val[0]["ok"] is False and val[0]["unavailable"]   # no pointless rewrite
    assert v["status"] == NEEDS_FIX
    assert db.one(con, "SELECT COUNT(*) FROM ledger WHERE kind='decision_fallback' AND status='failed'") == 1


def test_decision_missing_answers_is_a_parse_error_not_a_pass(settings, con, monkeypatch):
    settings.mock = False
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

    def post(url, **kw):
        return httpx.Response(200, json={"answers": {}, "usage": {"total_input_tokens": 50}},
                              request=httpx.Request("POST", url))

    monkeypatch.setattr(validator.httpx, "post", post)
    gw = Gateway(settings, con)
    replies = []

    def fake_litellm(model, system, user, mt):
        replies.append(model)
        return validator.mock_fallback_reply(settings.agents["validador"]["questions"]), 400, 120

    monkeypatch.setattr(gw, "_litellm", fake_litellm)
    verdict = validator.validate(gw, "script", "roteiro", channel="maos_macro", video_id="v1")
    assert replies == ["anthropic/claude-haiku-5-5"] and verdict.via == "decision_fallback"
    assert db.one(con, "SELECT status FROM ledger WHERE kind='decision'") == "failed"
    row = db.rows(con, "SELECT * FROM ledger WHERE kind='decision_fallback'")[0]
    assert row["tokens_in"] == 400 and row["tokens_out"] == 120 and row["cost_usd"] > 0

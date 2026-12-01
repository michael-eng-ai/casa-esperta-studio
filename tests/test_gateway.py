import pytest

from casa_studio import db
from casa_studio.gateway import BudgetExceeded, Gateway, NoProvider, RateLimited, Unavailable


def _paid_only(settings, route="text_draft", keys=("claude-haiku-5-5",)):
    settings.providers["routes"][route] = list(keys)


def test_free_llm_call_logged_at_zero_with_tokens_and_shadow(settings, con):
    gw = Gateway(settings, con)
    gw.complete("lina", "sys", "TEMA: x\nCANAL: apresentadora", channel="apresentadora", video_id="v1")
    row = db.rows(con, "SELECT * FROM ledger")[0]
    assert row["agent"] == "lina" and row["channel"] == "apresentadora" and row["video_id"] == "v1"
    assert row["candidate"] == "gemini-4-hydrogen" and row["billing"] == "free"
    assert row["cost_usd"] == 0 and row["tokens_in"] > 0 and row["tokens_out"] > 0 and row["shadow_usd"] > 0


def test_paid_llm_call_costs_money(settings, con):
    _paid_only(settings)
    gw = Gateway(settings, con)
    gw.complete("lina", "sys", "TEMA: x", channel="apresentadora")
    row = db.rows(con, "SELECT * FROM ledger")[0]
    assert row["billing"] == "paid" and row["cost_usd"] > 0 and row["cost_usd"] == row["shadow_usd"]


def test_gemini_tier_env_switches_billing(settings, con, monkeypatch):
    monkeypatch.setenv("GEMINI_TIER", "paid")
    from casa_studio.config import load_settings

    s = load_settings(mock=True)
    gw = Gateway(s, con)
    gw.complete("lina", "sys", "TEMA: z", channel="apresentadora")
    row = db.rows(con, "SELECT * FROM ledger")[0]
    # writer route keeps its order (Gemini Flash-Lite first); with billing on it is charged
    assert row["billing"] == "paid" and row["candidate"] == "gemini-4-hydrogen" and row["cost_usd"] > 0


def test_cache_hit_costs_zero(settings, con):
    gw = Gateway(settings, con)
    a = gw.complete("lina", "sys", "TEMA: y", channel="apresentadora")
    b = gw.complete("lina", "sys", "TEMA: y", channel="apresentadora")
    assert a == b
    hit = db.rows(con, "SELECT * FROM ledger WHERE status='cache_hit'")
    assert len(hit) == 1 and hit[0]["cost_usd"] == 0


def test_429_falls_back_to_next_provider_and_cools_down(settings, con):
    gw = Gateway(settings, con)
    seen = []

    def run_fn(cand):
        seen.append(cand["key"])
        if cand["key"] == "gemini-4-hydrogen":
            raise RateLimited("429 RESOURCE_EXHAUSTED per minute")
        return "x", {"tokens_in": 10, "tokens_out": 5}

    out = gw._route_call("llm", "text_draft", agent="lina", channel=None, video_id=None, tier="draft",
                         est_tokens=100, units=0, est_cost_fn=lambda c: 0.0, run_fn=run_fn)
    assert out == "x" and seen[:2] == ["gemini-4-hydrogen", "gemini-3.8-flash"]
    assert db.one(con, "SELECT COUNT(*) FROM ledger WHERE status='rate_limited'") == 1
    assert gw.cooling(settings.candidate("gemini-4-hydrogen"))
    # next call skips the cooling provider entirely
    seen.clear()
    gw._route_call("llm", "text_draft", agent="lina", channel=None, video_id=None, tier="draft",
                   est_tokens=100, units=0, est_cost_fn=lambda c: 0.0, run_fn=run_fn)
    assert seen == ["gemini-3.8-flash"]


def test_daily_free_quota_is_respected(settings, con):
    gw = Gateway(settings, con)
    c = settings.candidate("gemini-4-hydrogen")
    c["free"]["rpd"] = 2
    gw.complete("garimpo", "s", "a")
    gw.complete("garimpo", "s", "b")
    gw.complete("garimpo", "s", "c")
    used = [r["candidate"] for r in db.rows(con, "SELECT candidate FROM ledger ORDER BY id")]
    assert used == ["gemini-4-hydrogen", "gemini-4-hydrogen", "gemini-3.8-flash"]
    skip = dict((k["key"], why) for k, why in gw.candidates("text_draft"))
    assert "rpd" in skip["gemini-4-hydrogen"]


def test_unavailable_candidate_is_skipped_and_none_left_raises(settings, con):
    gw = Gateway(settings, con)
    settings.providers["routes"]["image"] = ["local-stills"]

    def run_fn(cand):
        raise Unavailable("sem fotos")

    with pytest.raises(NoProvider, match="sem fotos"):
        gw.media("image", "image", 1, run_fn, channel="maos_macro", video_id="v")


def test_reviewer_excludes_writer_family(settings, con):
    gw = Gateway(settings, con)
    gw.complete("lina", "s", "draft", tier="draft")
    fam = gw.last["family"]
    gw.complete("lina", "s", "review me", tier="review", exclude_families={fam})
    assert gw.last["family"] != fam


def test_free_only_switch_skips_paid(settings, con, monkeypatch):
    monkeypatch.setenv("STUDIO_FREE_ONLY", "1")
    gw = Gateway(settings, con)
    keys = [c["key"] for c, why in gw.candidates("video_presenter") if not why]
    assert keys == ["ken-burns"]


def test_hard_cap_blocks_paid_and_is_recorded(settings, con):
    settings.channels["maos_macro"]["budget"]["daily_usd"] = 0.05
    settings.providers["routes"]["image"] = ["gemini-2.5-flash-image"]
    gw = Gateway(settings, con)
    gw.media("image", "image", 1, lambda c: ("f", {"units": 1}), channel="maos_macro", video_id="v")  # 0.039
    with pytest.raises(BudgetExceeded, match="maos_macro"):
        gw.media("image", "image", 1, lambda c: ("f", {"units": 1}), channel="maos_macro", video_id="v")
    assert db.one(con, "SELECT COUNT(*) FROM ledger WHERE status='blocked'") == 1
    assert db.one(con, "SELECT COUNT(*) FROM alerts WHERE level='hard'") == 1


def test_free_calls_pass_even_with_zero_budget(settings, con):
    settings.agents["revisor"]["budget"]["daily_usd"] = 0.0
    gw = Gateway(settings, con)
    gw.complete("revisor", "s", "u", tier="review")  # Claude is blocked by the $0 cap -> falls to free Gemini
    assert gw.last["key"] == "gemini-4-hydrogen"
    assert db.one(con, "SELECT COUNT(*) FROM ledger WHERE status='blocked' AND candidate='claude-haiku-5-5'") == 1
    _paid_only(settings, "text_review")
    with pytest.raises(BudgetExceeded):
        gw.complete("revisor", "s", "u2", tier="review")


def test_soft_alert_at_80_percent(settings, con):
    settings.channels["curiosidade"]["budget"]["daily_usd"] = 0.10
    settings.providers["routes"]["image"] = ["gemini-2.5-flash-image"]
    gw = Gateway(settings, con)
    gw.media("image", "image", 2, lambda c: ("f", {"units": 2}), channel="curiosidade", video_id="v")  # 0.078
    gw.media("image", "image", 0.2, lambda c: ("f", {"units": 0.2}), channel="curiosidade", video_id="v")
    assert any("ALERTA" in m and "curiosidade" in m for m in gw.messages)


def test_downgrade_final_to_draft_when_channel_is_burning(settings, con):
    settings.channels["apresentadora"]["budget"]["daily_usd"] = 1.0
    gw = Gateway(settings, con)
    route, down = gw.route_for("lina", "final", "apresentadora")
    assert route == settings.agents["lina"]["final_route"] and not down
    gw.media("video", "video_presenter", 9, lambda c: ("f", {"units": 9}), channel="apresentadora", video_id="v")
    route, down = gw.route_for("lina", "final", "apresentadora")
    assert route == settings.agents["lina"]["draft_route"] and down


def test_default_reviewer_is_claude_and_never_writer_family(settings, con):
    gw = Gateway(settings, con)
    gw.complete("lina", "s", "rascunho", tier="draft")
    assert gw.last["family"] == "google"
    gw.complete("lina", "s", "revise", tier="review", exclude_families={"google"})
    assert gw.last["key"] == "claude-haiku-5-5"
    # if the writer had fallen back to Anthropic (not in the default chain), the reviewer would skip Claude
    gw.complete("lina", "s", "revise 2", tier="review", exclude_families={"anthropic"})
    assert gw.last["family"] != "anthropic"


def test_writer_chain_is_newest_gemini_first(settings):
    """Michael 01/12/2026: Hydrogen -> 3.8 Flash -> Claude Haiku 5.5; never the Flash-Lites for writing."""
    keys = settings.providers["routes"]["text_draft"]
    assert keys == ["gemini-4-hydrogen", "gemini-3.8-flash", "claude-haiku-5-5"]
    assert settings.providers["routes"]["text_final"] == keys
    assert not any("lite" in k for k in keys)
    assert settings.providers["routes"]["text_review"] == ["claude-haiku-5-5", "gemini-4-hydrogen", "gemini-3.8-flash"]


def test_503_high_demand_falls_back(settings, con):
    gw = Gateway(settings, con)

    def run_fn(cand):
        if cand["key"] == "gemini-4-hydrogen":
            raise RateLimited("ServiceUnavailableError: 503 high demand", overloaded=True)
        return "ok", {"tokens_in": 5, "tokens_out": 1}

    gw._route_call("llm", "text_final", agent="lina", channel=None, video_id=None, tier="final",
                   est_tokens=10, units=0, est_cost_fn=lambda c: 0.0, run_fn=run_fn)
    assert gw.last["key"] == "gemini-3.8-flash"
    until = db.one(con, "SELECT until_ts FROM cooldowns WHERE candidate='gemini-4-hydrogen'")
    from datetime import datetime
    assert (datetime.fromisoformat(until) - db.now()).total_seconds() > 200   # 503 cools ~5 min, no retry storm


def _version(model: str) -> tuple:
    import re
    m = re.search(r"(\d+(?:[.-]\d+)*)", model.split("/")[-1])
    return tuple(int(x) for x in re.split(r"[.-]", m.group(1))) if m else ()


@pytest.mark.parametrize("route", ["text_draft", "text_final", "text_review"])
def test_newest_model_first_within_each_provider(settings, route):
    """Michael's rule: among a provider's cheap models, the newest comes first; older ones only as fallback.
    Lite and non-lite Gemini are compared separately (Flash-Lite is a cheaper line, placed after the full models)."""
    seen: dict[str, tuple] = {}
    for key in settings.providers["routes"][route]:
        c = settings.candidate(key)
        tier = (c["family"], "lite" if "lite" in key else "full")
        v = _version(c["model"])
        if tier in seen:
            assert v <= seen[tier], f"{route}: {key} e mais novo que um modelo anterior do mesmo provedor"
        seen[tier] = v
    assert "claude-haiku-4-5" not in settings.providers["routes"][route]

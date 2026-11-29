import pytest

from casa_studio import db
from casa_studio.gateway import BudgetExceeded, Gateway


def test_llm_call_is_logged_with_cost(settings, con):
    gw = Gateway(settings, con)
    gw.complete("lina", "sys", "TEMA: x\nCANAL: apresentadora", channel="apresentadora", video_id="v1")
    row = db.rows(con, "SELECT * FROM ledger")[0]
    assert row["agent"] == "lina" and row["channel"] == "apresentadora" and row["video_id"] == "v1"
    assert row["model"] == settings.agents["lina"]["draft_model"]
    assert row["tokens_in"] > 0 and row["cost_usd"] > 0 and row["status"] == "ok"


def test_cache_hit_costs_zero(settings, con):
    gw = Gateway(settings, con)
    a = gw.complete("lina", "sys", "TEMA: y", channel="apresentadora")
    b = gw.complete("lina", "sys", "TEMA: y", channel="apresentadora")
    assert a == b
    hit = db.rows(con, "SELECT * FROM ledger WHERE status='cache_hit'")
    assert len(hit) == 1 and hit[0]["cost_usd"] == 0


def test_hard_cap_blocks_and_is_recorded(settings, con):
    settings.channels["maos_macro"]["budget"]["daily_usd"] = 0.05
    gw = Gateway(settings, con)
    gw.preauthorize("image", "nano-banana", 1, channel="maos_macro", video_id="v")
    gw.record_generation("image", "nano-banana", 1, channel="maos_macro", video_id="v")  # 0.0398
    with pytest.raises(BudgetExceeded, match="maos_macro"):
        gw.preauthorize("image", "nano-banana", 1, channel="maos_macro", video_id="v")
    assert db.one(con, "SELECT COUNT(*) FROM ledger WHERE status='blocked'") == 1
    assert db.one(con, "SELECT COUNT(*) FROM alerts WHERE level='hard'") == 1


def test_soft_alert_at_80_percent(settings, con):
    settings.channels["curiosidade"]["budget"]["daily_usd"] = 0.10
    gw = Gateway(settings, con)
    gw.record_generation("image", "nano-banana", 2, channel="curiosidade", video_id="v")  # 0.0796
    gw.preauthorize("video", "pixverse-v6", 1, channel="curiosidade", video_id="v")       # +0.005 -> 85%
    assert any("ALERTA" in m and "curiosidade" in m for m in gw.messages)


def test_agent_cap_blocks_llm(settings, con):
    settings.agents["revisor"]["budget"]["daily_usd"] = 0.0
    gw = Gateway(settings, con)
    with pytest.raises(BudgetExceeded):
        gw.complete("revisor", "s", "u", tier="review")


def test_downgrade_final_to_draft_when_channel_is_burning(settings, con):
    settings.channels["apresentadora"]["budget"]["daily_usd"] = 1.0
    gw = Gateway(settings, con)
    model, down = gw.resolve_model("lina", "final", "apresentadora")
    assert model == settings.agents["lina"]["final_model"] and not down
    gw.record_generation("video", "grok-imagine", 13, channel="apresentadora", video_id="v")  # 0.65 = 65%
    model, down = gw.resolve_model("lina", "final", "apresentadora")
    assert model == settings.agents["lina"]["draft_model"] and down

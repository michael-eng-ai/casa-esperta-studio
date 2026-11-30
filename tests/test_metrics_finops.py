from pathlib import Path

from casa_studio import db
from casa_studio.finops import add_platform, import_platform, render_text, report
from casa_studio.metrics import ab_report, decide, ingest_metrics, ingest_sales, record_followers

EX = Path(__file__).resolve().parents[1] / "examples"


def _seed_videos(con):
    con.execute("INSERT INTO topics(id,title,pillar) VALUES (1,'rejunte','limpeza'),(2,'box','limpeza')")
    for tid, title in [(1, "Por que o rejunte escurece (e o que tira de verdade) | parte 1 #casaesperta"),
                       (2, "Para de esfregar o box assim | parte 1 #casaesperta")]:
        for ch in ("apresentadora", "maos_macro"):
            con.execute("INSERT INTO videos(id,topic_id,channel,status,post_title) VALUES (?,?,?,?,?)",
                        (f"v{tid:03d}-{ch}", tid, ch, "ready_to_post", title))
    con.commit()


def test_ingest_ptbr_and_en_exports_and_pick_winner(con):
    _seed_videos(con)
    r1 = ingest_metrics(con, EX / "tiktok_studio_apresentadora.csv", "apresentadora")
    r2 = ingest_metrics(con, EX / "tiktok_studio_maos_macro.csv", "maos_macro")
    assert r1["rows"] == 2 and r1["matched"] == 2 and r2["matched"] == 2
    m = db.rows(con, "SELECT * FROM metrics WHERE video_id='v001-apresentadora'")[0]
    assert m["views"] == 4200 and abs(m["completion_rate"] - 0.34) < 1e-9 and m["avg_watch_s"] == 9.4
    record_followers(con, "maos_macro", 640)
    ab = ab_report(con)
    assert ab["sample_ok"] and ab["winner"] == "maos_macro"
    assert ab["topic_wins"].get("maos_macro") == 2
    assert ab["channels"]["maos_macro"]["next_milestone"] == 1000


def test_decision_rules():
    base = {"views": 500, "follows_per_1k": 0, "saves_per_1k": 0}
    assert decide(base).startswith("aguardar")
    weak = {"views": 3000, "retention_2s": 0.4, "completion_rate": 0.1, "follows_per_1k": 0.5, "saves_per_1k": 1}
    assert decide(weak).startswith("cortar")
    strong = {"views": 3000, "retention_2s": 0.8, "completion_rate": 0.4, "follows_per_1k": 5, "saves_per_1k": 12}
    assert decide(strong).startswith("escalar")


def test_sales_platform_spend_and_roi(settings, con):
    _seed_videos(con)
    assert ingest_sales(con, EX / "tiktok_shop_affiliate_sample.csv", "maos_macro")["rows"] == 2
    assert import_platform(con, EX / "platform_spend_sample.csv") == 3
    add_platform(con, "Nexo Metricas", 0.25)
    from casa_studio.gateway import Gateway
    Gateway(settings, con).media("video", "video_presenter", 5, lambda c: ("f", {"units": 5}),
                                 channel="maos_macro", video_id="v001-maos_macro")
    r = report(settings, con, "2026-12")
    roi = {x["channel"]: x for x in r["roi"]}
    assert roi["maos_macro"]["commission_brl"] == 19.78
    now = report(settings, con)
    assert now["studio_usd"] > 0 and now["platform_usd"] >= 0.25
    assert "FinOps" in render_text(now)
    assert "Cota gratis hoje" in render_text(now)


def test_free_calls_tracked_in_finops(settings, con):
    from casa_studio.gateway import Gateway

    gw = Gateway(settings, con)
    gw.complete("garimpo", "sistema " * 20, "liste temas de cozinha " * 10)
    r = report(settings, con)
    free = {x["k"]: x for x in r["by_billing"]}["free"]
    assert free["usd"] == 0 and free["tin"] > 0 and free["shadow"] > 0 and r["saved_usd"] > 0
    q = {x["k"]: x for x in r["free_quota"]}["gemini-3.5-flash-lite"]
    assert q["rpd_used"] == 1 and q["trains_on_free"]

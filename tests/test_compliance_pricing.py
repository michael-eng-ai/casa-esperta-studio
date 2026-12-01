from casa_studio.compliance import caption_with_disclosure, check_script
from casa_studio.pricing import estimate_video


def s(line, cta="Segue pra ver a parte 2"):
    return {"hook": "Por que isso?", "beats": [{"line": line}], "cta": cta, "caption": "x"}


def test_clean_script_passes():
    assert check_script(s("A fumaca muda o aroma do drink sem álcool.")) == []


def test_rules_flag_bad_scripts():
    assert any("depoimento" in i for i in check_script(s("Comprei e amei, minha cliente tambem")))
    assert any("escassez" in i for i in check_script(s("Ultimas unidades, so hoje!")))
    assert any("alcool" in i for i in check_script(s("Coloque whisky no copo")))
    assert any("saude" in i for i in check_script(s("Esse relogio cura insonia")))
    assert any("fase 1" in i for i in check_script(s("Olha isso", cta="Toca no carrinho laranja"), phase=1))
    assert not any("fase 1" in i for i in check_script(s("Olha isso", cta="Toca no carrinho laranja"), phase=2))


def test_caption_always_has_ai_disclosure():
    c = caption_with_disclosure({"caption": "Oi", "hashtags": ["#casa"]}, "Apresentadora gerada por IA")
    assert "Apresentadora gerada por IA" in c and "#conteudogeradoporIA" in c


def test_preflight_estimates(settings):
    from casa_studio import db
    from casa_studio.gateway import Gateway

    gw = Gateway(settings, db.connect(settings.db_path))
    a = estimate_video(settings, "apresentadora", gw)
    m = estimate_video(settings, "maos_macro", gw)
    assert a["total_usd"] > 0.5                       # Gemini Omni 720p presenter shot (paid)
    assert m["images"] == m["video"] == m["tts"] == 0  # stills/FLUX free + ken-burns + free TTS
    assert 0 < m["llm"] < 0.001                       # only the Claude Haiku review is paid (~US$0,0003)
    assert m["paid_fallback_usd"] > 0                 # what it would cost once every free quota is gone
    assert a["total_brl"] == round(a["total_usd"] * settings.fx, 2)
    assert a["providers"]["video"] == "gemini-omni-720p" and m["providers"]["video"] == "ken-burns"

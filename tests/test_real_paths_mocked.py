"""Real-mode code paths with the network mocked: LiteLLM (mock_response), Gemini image REST, Cloudflare FLUX,
Gemini TTS, and the 429 -> fallback path. No keys, no network."""

import base64

import httpx
import litellm
import pytest

from casa_studio import db, media
from casa_studio.gateway import Gateway, RateLimited

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


@pytest.fixture
def real(settings, monkeypatch):
    settings.mock = False
    for k in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", "GROQ_API_KEY", "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN"):
        monkeypatch.setenv(k, "test-key")
    return settings


def test_litellm_path_records_real_usage(real, con, monkeypatch):
    orig = litellm.completion

    def fake(**kw):
        assert kw["metadata"]["studio_gateway"] is True and kw["num_retries"] == 0
        return orig(**kw, mock_response='{"verdict":"approve","issues":[]}')

    monkeypatch.setattr(litellm, "completion", fake)
    gw = Gateway(real, con)
    out = gw.complete("revisor", "sys", "roteiro", channel="curiosidade", tier="review")
    assert "approve" in out
    row = db.rows(con, "SELECT * FROM ledger")[0]
    assert row["mock"] == 0 and row["candidate"] == "claude-haiku-5-5" and row["billing"] == "paid"
    assert row["tokens_out"] > 0 and row["cost_usd"] > 0


def test_litellm_429_falls_back(real, con, monkeypatch):
    orig = litellm.completion
    tried = []

    def fake(**kw):
        tried.append(kw["model"])
        if kw["model"].startswith("gemini/"):
            raise litellm.RateLimitError("Quota exceeded: requests per day", llm_provider="gemini", model=kw["model"])
        return orig(**kw, mock_response="ok")

    monkeypatch.setattr(litellm, "completion", fake)
    monkeypatch.delenv("ZAI_API_KEY", raising=False)
    gw = Gateway(real, con)
    assert gw.complete("garimpo", "s", "u") == "ok"
    assert tried == ["gemini/gemini-3.5-flash-lite", "gemini/gemini-flash-lite-latest", "gemini/gemini-3.1-flash-lite",
                     "gemini/gemini-2.5-flash-lite", "groq/openai/gpt-oss-120b"]
    assert db.one(con, "SELECT COUNT(*) FROM cooldowns") == 4


def _transport(monkeypatch, handler):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(media.httpx, "post", lambda url, **kw: client.post(url, **kw))


def test_gemini_image_rest(real, con, monkeypatch, tmp_path):
    def handler(req: httpx.Request):
        assert req.headers["x-goog-api-key"] == "test-key"
        assert req.url.path.endswith("gemini-3.1-flash-lite-image:generateContent")
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [
            {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(PNG).decode()}}]}}]})

    _transport(monkeypatch, handler)
    real.providers["routes"]["image"] = ["gemini-3.1-flash-lite-image"]
    gw = Gateway(real, con)
    out = media.generate_image(gw, "maos_macro", "image", "p", tmp_path / "a.png", "v1")
    assert out.read_bytes() == PNG
    row = db.rows(con, "SELECT * FROM ledger")[0]
    assert row["billing"] == "paid" and abs(row["cost_usd"] - 0.0336) < 1e-9


def test_cloudflare_flux_free_then_quota_fallback(real, con, monkeypatch, tmp_path):
    state = {"n": 0}

    def handler(req: httpx.Request):
        if "cloudflare" in str(req.url):
            state["n"] += 1
            if state["n"] > 1:
                return httpx.Response(429, text="you have used up your daily free allocation of 10,000 neurons")
            return httpx.Response(200, json={"result": {"image": base64.b64encode(PNG).decode()}})
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [
            {"inlineData": {"data": base64.b64encode(PNG).decode()}}]}}]})

    _transport(monkeypatch, handler)
    monkeypatch.setenv("STUDIO_STILLS", str(tmp_path / "none"))
    gw = Gateway(real, con)
    media.generate_image(gw, "maos_macro", "image", "p", tmp_path / "a.png", "v1")
    media.generate_image(gw, "maos_macro", "image", "p", tmp_path / "b.png", "v1")
    rows = db.rows(con, "SELECT candidate, status, billing, cost_usd FROM ledger ORDER BY id")
    assert [(r["candidate"], r["status"]) for r in rows] == [
        ("cf-flux-schnell", "ok"), ("cf-flux-schnell", "rate_limited"), ("gemini-3.1-flash-lite-image", "ok")]
    assert rows[0]["cost_usd"] == 0 and rows[2]["cost_usd"] > 0


def test_local_stills_are_used_first(real, con, tmp_path, monkeypatch):
    d = tmp_path / "stills" / "cozinha"
    d.mkdir(parents=True)
    (d / "foto1.png").write_bytes(PNG)
    monkeypatch.setenv("STUDIO_STILLS", str(tmp_path / "stills"))
    gw = Gateway(real, con)
    out = media.generate_image(gw, "maos_macro", "image", "p", tmp_path / "x.png", "v1", pillar="cozinha")
    assert out.exists()
    row = db.rows(con, "SELECT * FROM ledger")[0]
    assert row["candidate"] == "local-stills" and row["cost_usd"] == 0


def test_gemini_tts_pcm_is_wrapped_in_wav(real, con, monkeypatch, tmp_path):
    pcm = b"\x00\x00" * 2400

    def handler(req):
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [
            {"inlineData": {"mimeType": "audio/L16;codec=pcm;rate=24000", "data": base64.b64encode(pcm).decode()}}]}}]})

    _transport(monkeypatch, handler)
    gw = Gateway(real, con)
    out = media.generate_tts(gw, "curiosidade", "tts_free", "Ola, tudo bem?", tmp_path / "vo.wav", "v1")
    assert out.read_bytes()[:4] == b"RIFF"
    row = db.rows(con, "SELECT * FROM ledger")[0]
    assert row["candidate"] == "gemini-3.8-flash-lite-tts" and row["billing"] == "free" and row["cost_usd"] == 0


def test_http_429_maps_to_rate_limited():
    r = httpx.Response(429, text="Resource exhausted", request=httpx.Request("POST", "http://x"))
    with pytest.raises(RateLimited):
        media._raise_for(r, "x")


def test_paid_model_on_free_project_cools_until_reset(real, con, monkeypatch, tmp_path):
    def handler(req):
        return httpx.Response(429, text='{"error":{"code":429,"quotaId":"GenerateRequestsPerMinutePerProjectPerModel-FreeTier"}}')

    _transport(monkeypatch, handler)
    real.providers["routes"]["image"] = ["gemini-3.1-flash-lite-image", "gemini-2.5-flash-image"]
    gw = Gateway(real, con)
    with pytest.raises(Exception, match="faturamento"):
        media.generate_image(gw, "maos_macro", "image", "p", tmp_path / "a.png", "v1")
    assert db.one(con, "SELECT COUNT(*) FROM cooldowns") == 2
    until = db.one(con, "SELECT until_ts FROM cooldowns WHERE candidate='gemini-3.1-flash-lite-image'")
    assert until > db.now().isoformat(timespec="seconds")


def test_omni_free_tier_limit_zero_falls_back_to_ken_burns(real, con, monkeypatch, tmp_path):
    def handler(req):
        assert req.url.path.endswith("/v1beta/interactions")
        return httpx.Response(429, text='{"error":{"message":"Rate limit exceeded for model gemini-omni-1.2-flash '
                                        '(limit: 0 input tokens per minute on Free Tier)."}}')

    _transport(monkeypatch, handler)
    img = tmp_path / "f.png"
    media.placeholder_image("x", img, "t")
    gw = Gateway(real, con)
    clip, native = media.generate_video(gw, "apresentadora", "video_presenter", img, "p", 1, tmp_path / "c.mp4", "v1")
    assert clip.exists() and not native
    rows = db.rows(con, "SELECT candidate, status, cost_usd FROM ledger ORDER BY id")
    assert [(r["candidate"], r["status"]) for r in rows] == [("gemini-omni-720p", "rate_limited"), ("ken-burns", "ok")]
    assert sum(r["cost_usd"] for r in rows) == 0

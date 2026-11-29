"""Real-mode code paths with the network mocked: LiteLLM (mock_response) and the fal.ai queue API."""

import httpx
import litellm

from casa_studio import db
from casa_studio.gateway import Gateway
from casa_studio.media import FalClient


def test_litellm_path_records_real_usage(settings, con, monkeypatch):
    settings.mock = False
    real = litellm.completion

    def fake(**kw):
        assert kw["metadata"]["studio_gateway"] is True
        return real(**kw, mock_response='{"verdict":"approve","issues":[]}')

    monkeypatch.setattr(litellm, "completion", fake)
    gw = Gateway(settings, con)
    out = gw.complete("revisor", "sys", "roteiro", channel="curiosidade", tier="review")
    assert "approve" in out
    row = db.rows(con, "SELECT * FROM ledger")[0]
    assert row["mock"] == 0 and row["provider"] == "openai" and row["tokens_out"] > 0
    assert row["price_source"] in ("litellm", "prices.yaml", "price_unknown(default)")


def test_fal_queue_client(monkeypatch):
    calls = []

    def handler(request: httpx.Request):
        calls.append((request.method, str(request.url)))
        assert request.headers["Authorization"] == "Key test-key"
        if request.method == "POST":
            return httpx.Response(200, json={"request_id": "r1", "status_url": "https://queue.fal.run/x/requests/r1/status",
                                             "response_url": "https://queue.fal.run/x/requests/r1"})
        if request.url.path.endswith("/status"):
            return httpx.Response(200, json={"status": "COMPLETED"})
        return httpx.Response(200, json={"images": [{"url": "https://fal.media/a.png"}]})

    fal = FalClient(key="test-key")
    fal.http = httpx.Client(transport=httpx.MockTransport(handler), headers={"Authorization": "Key test-key"})
    res = fal.run("fal-ai/nano-banana", {"prompt": "x"})
    assert res["images"][0]["url"].endswith("a.png")
    assert calls[0] == ("POST", "https://queue.fal.run/fal-ai/nano-banana")

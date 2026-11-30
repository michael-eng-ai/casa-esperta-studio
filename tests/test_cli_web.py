from fastapi.testclient import TestClient
from typer.testing import CliRunner

from casa_studio.cli import app
from casa_studio.web import create_app

runner = CliRunner()


def test_cli_check_plan_dry_run(settings):
    r = runner.invoke(app, ["--mock", "check-config"])
    assert r.exit_code == 0, r.output
    assert "Rota text_review" in r.output and "Revisao cruzada" in r.output
    r = runner.invoke(app, ["--mock", "plan", "--n", "1"])
    assert r.exit_code == 0 and "v001-apresentadora" in r.output
    r = runner.invoke(app, ["--mock", "produce", "--channel", "maos_macro", "--dry-run"])
    assert r.exit_code == 0 and "Pre-flight: 1 video" in r.output
    r = runner.invoke(app, ["--mock", "finops", "add-platform", "--agent", "Todd", "--usd", "0.5"])
    assert r.exit_code == 0
    r = runner.invoke(app, ["--mock", "finops", "report"])
    assert r.exit_code == 0 and "Plataforma" in r.output


def test_dashboard_renders(settings):
    client = TestClient(create_app(settings))
    r = client.get("/")
    assert r.status_code == 200 and "Casa Esperta Studio" in r.text and "MOCK" in r.text
    assert client.get("/api/finops").json()["mock"] is True
    assert "channels" in client.get("/api/ab").json()

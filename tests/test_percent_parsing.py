"""Completion and retention arrive as "34%" in the exports. A value written with a percent sign is
always a percentage, including the ones below 1%: reading "0,8%" as the fraction 0.8 turns the worst
videos into the best ones."""

import pytest

from casa_studio import db
from casa_studio.metrics import ingest_metrics, per_video, ratio


@pytest.mark.parametrize(("raw", "expected"), [
    ("34%", 0.34),
    ("74 %", 0.74),
    ("100%", 1.0),
    ("1%", 0.01),
    ("0,8%", 0.008),
    ("0.5%", 0.005),
    ("0,34", 0.34),     # no sign: already a fraction
    ("34", 0.34),       # no sign and above 1: percentage points
    ("", 0.0),
    (None, 0.0),
])
def test_ratio_reads_percentages_and_fractions(raw, expected):
    assert ratio(raw) == pytest.approx(expected)


def test_video_almost_nobody_finished_is_not_stored_as_a_hit(con, tmp_path):
    export = tmp_path / "studio.csv"
    export.write_text(
        "Título do vídeo;Visualizações;Novos seguidores;Favoritos;Assistiram ao vídeo completo;Retenção 2s\n"
        "Video fraco;5.000;0;0;0,8%;1%\n", encoding="utf-8")

    ingest_metrics(con, export, "maos_macro")

    stored = db.rows(con, "SELECT completion_rate, retention_2s FROM metrics")[0]
    assert stored["completion_rate"] == pytest.approx(0.008)
    assert stored["retention_2s"] == pytest.approx(0.01)
    assert per_video(con)[0]["decision"].startswith("cortar")

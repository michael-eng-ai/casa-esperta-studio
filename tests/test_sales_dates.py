"""TikTok Shop exports come with ISO or day-first dates depending on the account language. Sales are
stored as ISO dates so the monthly ROI counts every order, and an unreadable date fails the import
instead of silently dropping revenue from the report."""

import pytest
from typer.testing import CliRunner

from casa_studio import db
from casa_studio.cli import app
from casa_studio.finops import report
from casa_studio.metrics import ingest_sales, iso_date

HEADER = "ID do pedido,Data do pedido,Comissão estimada\n"


def sales_csv(tmp_path, rows: list[str]):
    path = tmp_path / "afiliado.csv"
    path.write_text(HEADER + "".join(row + "\n" for row in rows), encoding="utf-8")
    return path


@pytest.mark.parametrize(("raw", "expected"), [
    ("2026-12-20", "2026-12-20"),
    ("2026-12-20 14:03:22", "2026-12-20"),
    ("2026-12-20T14:03:22Z", "2026-12-20"),
    ("20/12/2026", "2026-12-20"),
    ("20/12/2026 14:03", "2026-12-20"),
    ("20-12-2026", "2026-12-20"),
    ("20.12.2026", "2026-12-20"),
    ("05/12/2026", "2026-12-05"),   # ambiguous: read day-first, the Brazilian convention
    ("12/20/2026", "2026-12-20"),   # only valid month-first
    ("5/1/26", "2026-01-05"),
    ("", ""),
    ("  ", ""),
])
def test_iso_date_reads_the_formats_the_exports_use(raw, expected):
    assert iso_date(raw) == expected


@pytest.mark.parametrize("raw", ["ontem", "32/13/2026", "2026-13-40", "20/12"])
def test_iso_date_rejects_what_it_cannot_read(raw):
    with pytest.raises(ValueError, match="data"):
        iso_date(raw)


def test_day_first_sales_count_in_the_monthly_roi(settings, con, tmp_path):
    path = sales_csv(tmp_path, ['1,2026-12-20,"9,89"', '2,21/12/2026,"9,89"', '3,22/12/2026 10:15,"0,22"'])

    ingest_sales(con, path, "maos_macro")

    assert [r["date"] for r in db.rows(con, "SELECT date FROM sales ORDER BY order_id")] == [
        "2026-12-20", "2026-12-21", "2026-12-22"]
    revenue = report(settings, con, month="2026-12")["revenue"]
    assert revenue == [{"channel": "maos_macro", "commission_brl": 20.0, "gmv_brl": 0.0, "orders": 3}]


def test_unreadable_date_fails_the_import_and_stores_nothing(con, tmp_path):
    path = sales_csv(tmp_path, ['1,2026-12-20,"9,89"', '2,semana passada,"9,89"'])

    with pytest.raises(ValueError, match="afiliado.csv.*linha 3.*semana passada"):
        ingest_sales(con, path, "maos_macro")

    assert db.one(con, "SELECT COUNT(*) FROM sales") == 0


def test_cli_reports_the_bad_row_instead_of_a_traceback(settings, tmp_path):
    path = sales_csv(tmp_path, ['1,semana passada,"9,89"'])

    result = CliRunner().invoke(app, ["--mock", "ingest", str(path), "--channel", "maos_macro", "--kind", "sales"])

    assert result.exit_code == 2
    assert "Importacao cancelada" in result.output and "linha 2" in result.output

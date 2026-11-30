"""Local dashboard (FastAPI + plain HTML, no JS build). Run: uv run studio dashboard -> http://localhost:8501"""

from __future__ import annotations

import html
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Form, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

from . import db
from .config import Settings
from .finops import report
from .gateway import Gateway
from .metrics import MILESTONES, ab_report
from .pipeline import AWAIT_FINAL, AWAIT_FRAMES, Studio

CSS = """body{font-family:-apple-system,Segoe UI,Roboto,sans-serif;margin:24px;color:#1d2b33;background:#f6f8f9}
h1{margin:0 0 4px}h2{margin-top:28px;border-bottom:2px solid #0e7c66;padding-bottom:4px}
table{border-collapse:collapse;background:#fff;margin:8px 0;min-width:420px}td,th{padding:6px 10px;border-bottom:1px solid #e3e8eb;text-align:left;font-size:14px}
th{background:#eef3f4}.bar{background:#e3e8eb;width:160px;height:10px;border-radius:5px;display:inline-block}
.bar i{display:block;height:10px;border-radius:5px;background:#0e7c66}.warn i{background:#d9a400}.over i{background:#c0392b}
.kpi{display:inline-block;background:#fff;padding:12px 16px;margin:6px 8px 6px 0;border-radius:8px;box-shadow:0 1px 2px #0001}
.kpi b{display:block;font-size:22px}.mock{background:#fff3cd;padding:8px;border-radius:6px}
img.thumb{height:160px;margin:2px;border-radius:4px}button{margin:2px}"""


def _bar(ratio: float | None) -> str:
    r = ratio or 0
    cls = "over" if r >= 1 else "warn" if r >= 0.8 else ""
    return f'<span class="bar {cls}"><i style="width:{min(r, 1) * 100:.0f}%"></i></span> {r:.0%}'


def _table(rows: list[dict], cols: list[str], fmt: dict | None = None) -> str:
    fmt = fmt or {}
    if not rows:
        return "<p><i>sem dados</i></p>"
    head = "".join(f"<th>{html.escape(c)}</th>" for c in cols)
    body = "".join("<tr>" + "".join(f"<td>{fmt.get(c, lambda v: html.escape(str(v if v is not None else '-')))(r.get(c))}</td>"
                                    for c in cols) + "</tr>" for r in rows)
    return f"<table><tr>{head}</tr>{body}</table>"


def create_app(settings: Settings) -> FastAPI:
    app = FastAPI(title="Casa Esperta Studio")
    con = db.connect(settings.db_path)

    def studio() -> Studio:
        return Studio(settings, con, Gateway(settings, con))

    @app.get("/api/finops")
    def api_finops():
        return JSONResponse(report(settings, con))

    @app.get("/api/ab")
    def api_ab():
        r = ab_report(con)
        r.pop("videos", None)
        return JSONResponse(r)

    @app.get("/file")
    def file(path: str):
        p = Path(path).resolve()
        if settings.output_dir.resolve() not in p.parents:
            raise HTTPException(403)
        return FileResponse(p)

    @app.post("/approve")
    def approve(video_id: str = Form(...), gate: str = Form(...), decision: str = Form(...)):
        studio().approve(video_id, gate, decision == "approve", note="via painel")
        return RedirectResponse("/", status_code=303)

    @app.get("/", response_class=HTMLResponse)
    def index():
        f = report(settings, con)
        ab = ab_report(con)
        usd = lambda v: f"US${(v or 0):.4f}"  # noqa: E731
        parts = [f"<html><head><meta charset='utf-8'><title>Casa Esperta Studio</title><style>{CSS}</style></head><body>",
                 "<h1>Casa Esperta Studio</h1><p>Gastos, orcamentos, teste A/B de formato e vendas. Atualize a pagina para ver novos dados.</p>"]
        if settings.mock:
            parts.append("<p class='mock'>Modo MOCK: custos simulados com a tabela de precos, nada foi cobrado.</p>")
        parts.append("".join(f"<span class='kpi'>{k}<b>{v}</b></span>" for k, v in [
            ("Gasto do estudio (mes)", usd(f["studio_usd"])), ("Plataforma (manual)", f"US${f['platform_usd']:.2f}"),
            ("Total em R$", f"R${f['total_brl']:.2f}"),
            ("Custo medio/video", usd(f["cost_per_video_usd"]) if f["cost_per_video_usd"] else "-"),
            ("Chamadas bloqueadas", f["blocked_calls"]), ("Cache hits", f["cache_hits"])]))

        pend = db.rows(con, "SELECT id, channel, status, frames_json, files_json FROM videos WHERE status IN (?,?)",
                       (AWAIT_FRAMES, AWAIT_FINAL))
        parts.append("<h2>Aprovacoes pendentes</h2>")
        if not pend:
            parts.append("<p><i>nada pendente</i></p>")
        for v in pend:
            gate = "frames" if v["status"] == AWAIT_FRAMES else "final"
            media = ""
            if gate == "frames":
                media = "".join(f"<img class='thumb' src='/file?path={quote(fr['file'])}'>"
                                for fr in db.jload(v["frames_json"], []) if fr.get("file"))
            else:
                fp = db.jload(v["files_json"], {}).get("final", "")
                media = f"<video src='/file?path={quote(fp)}' controls height='320'></video>"
            parts.append(f"<div><b>{v['id']}</b> ({v['channel']}) aguardando aprovacao de <b>{gate}</b><br>{media}"
                         f"<form method='post' action='/approve'><input type='hidden' name='video_id' value='{v['id']}'>"
                         f"<input type='hidden' name='gate' value='{gate}'>"
                         "<button name='decision' value='approve'>Aprovar</button>"
                         "<button name='decision' value='reject'>Rejeitar</button></form></div>")

        parts.append("<h2>Orcamentos (hoje / mes)</h2>")
        parts.append(_table(f["budget_burn"], ["scope", "key", "period", "spent_usd", "cap_usd", "ratio"],
                            {"ratio": _bar}))
        parts.append(f"<h2>Camadas gratis (economia estimada US${f['saved_usd']:.4f})</h2>")
        parts.append(_table(f["by_billing"], ["k", "calls", "tin", "tout", "usd", "shadow"]))
        parts.append(_table(f["free_quota"], ["k", "rpd_used", "rpd", "tpd_used", "tpd", "units_used", "units_per_day",
                                              "reset", "cooling", "trains_on_free"]))
        for title, key in [("Gasto por canal", "by_channel"), ("Gasto por agente", "by_agent"),
                           ("Gasto por modelo", "by_model"), ("Gasto por dia", "by_day")]:
            parts.append(f"<h2>{title}</h2>")
            parts.append(_table(f[key], ["k", "usd", "calls", "tin", "tout"]))
        parts.append("<h2>Plataforma de agentes (registro manual/CSV)</h2>")
        parts.append(_table(f["platform_by_agent"], ["k", "usd"]))
        parts.append("<h2>Custo por video</h2>")
        parts.append(_table(f["per_video"], ["video_id", "channel", "usd"]))

        parts.append("<h2>Teste A/B de formato (por canal)</h2>")
        if not ab["sample_ok"]:
            parts.append("<p><i>Amostra pequena: espere pelo menos ~3.000 views por canal antes de declarar vencedor.</i></p>")
        elif ab["winner"]:
            parts.append(f"<p>Formato na frente: <b>{ab['winner']}</b></p>")
        ch_rows = [dict(channel=k, **v) for k, v in ab["channels"].items()]
        pct = lambda v: f"{(v or 0):.0%}"  # noqa: E731
        one = lambda v: f"{(v or 0):.1f}"  # noqa: E731
        parts.append(_table(ch_rows, ["channel", "videos", "views", "retention_2s", "completion_rate", "follows_per_1k",
                                      "saves_per_1k", "shares_per_1k", "score", "followers", "next_milestone"],
                            {"retention_2s": pct, "completion_rate": pct, "follows_per_1k": one,
                             "saves_per_1k": one, "shares_per_1k": one}))
        parts.append(f"<p>Marcos de seguidores: {', '.join(str(m) for m in MILESTONES)} (1.000 libera o afiliado do TikTok Shop).</p>")
        parts.append("<h3>Por video (decisao cortar/manter/escalar)</h3>")
        parts.append(_table(ab["videos"], ["channel", "video_id", "post_title", "views", "follows_per_1k", "decision"],
                            {"follows_per_1k": one}))
        parts.append("<h2>Comissoes e ROI</h2>")
        parts.append(_table(f["roi"], ["channel", "spend_brl", "commission_brl", "roi"],
                            {"roi": lambda v: "-" if v is None else f"{v:.0%}"}))
        parts.append("<h2>Alertas</h2>")
        parts.append(_table(f["alerts"], ["ts", "level", "message"]))
        parts.append("</body></html>")
        return "".join(parts)

    return app

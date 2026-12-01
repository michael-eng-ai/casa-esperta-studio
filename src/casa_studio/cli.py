"""CLI: uv run studio --help"""

from __future__ import annotations

import json
import os
from pathlib import Path

import typer

from . import db
from .config import ConfigError, available_keys, load_settings, validate
from .finops import add_platform, import_platform, render_text, report
from .gateway import BudgetExceeded, Gateway
from .metrics import ab_report, ingest_metrics, ingest_sales, record_followers
from .pipeline import AWAIT_FINAL, AWAIT_FRAMES, InvalidReply, Studio

app = typer.Typer(help="Casa Esperta Studio: videos curtos com agentes, teste A/B por canal, governanca e FinOps.",
                  no_args_is_help=True)
fin = typer.Typer(help="FinOps: relatorio de gastos e registro dos gastos da plataforma de agentes.")
app.add_typer(fin, name="finops")


@app.callback()
def main(mock: bool = typer.Option(False, "--mock", help="Sem chaves: LLM falso + video placeholder + ffmpeg real.")):
    if mock:
        os.environ["STUDIO_MOCK"] = "1"


def _ctx():
    try:
        s = load_settings()
    except ConfigError as e:
        typer.secho(f"Erro de configuracao:\n{e}", fg="red")
        raise typer.Exit(2) from e
    con = db.connect(s.db_path)
    return s, con, Studio(s, con, Gateway(s, con))


def _flush(st: Studio) -> None:
    for m in st.log:
        typer.echo(m)
    for m in st.gw.messages:
        typer.secho(m, fg="yellow")
    st.log.clear()
    st.gw.messages.clear()


@app.command("check-config")
def check_config():
    """Valida configs, revisao cruzada e mostra quais chaves existem (sem mostrar valores)."""
    s, _, _ = _ctx()
    for w in validate(s):
        typer.secho(f"aviso: {w}", fg="yellow")
    typer.echo(f"Canais ativos ({len(s.active_channels)}): {', '.join(s.active_channels)}")
    gw = Gateway(s, db.connect(s.db_path), responder=lambda *a: "")
    for route in s.providers.get("routes", {}):
        typer.echo(f"Rota {route}:")
        for cand, skip in gw.candidates(route):
            mark = "->" if not skip else "  "
            typer.echo(f"  {mark} {cand['key']:<28} {gw.billing(cand):<5} {cand.get('family', ''):<16} "
                       f"{'ok' if not skip else skip}")
    lina = s.agents["lina"]
    typer.echo(f"Revisao cruzada: rascunho '{lina['draft_route']}' e revisor '{lina['review_route']}' de fabricantes diferentes "
               "(checado a cada roteiro).")
    for k, ok in available_keys().items():
        typer.echo(f"  {k}: {'ok' if ok else '-'}")
    typer.echo(f"Banco: {s.db_path} | Saida: {s.output_dir} | modo: {'MOCK' if s.mock else 'REAL'}")


@app.command()
def plan(n: int = typer.Option(1, help="Quantos temas (cada um vira 1 video por canal)."),
         pillar: str = typer.Option(None, help="Filtra um pilar (ex.: limpeza)."),
         new: bool = typer.Option(False, help="Pede temas novos ao Garimpo (LLM) em vez da lista inicial.")):
    """Garimpo: coloca temas na fila compartilhada e cria 1 video por canal (A/B: mesmo tema, formato diferente)."""
    s, con, st = _ctx()
    try:
        vids = st.plan(n, pillar, new)
    except (BudgetExceeded, InvalidReply) as e:
        typer.secho(str(e), fg="red")
        raise typer.Exit(3) from e
    _flush(st)
    for v in vids:
        typer.echo(f"  {v}")


@app.command()
def produce(channel: str = typer.Option(None, help="Canal (padrao: todos)."),
            limit: int = typer.Option(None, help="Maximo de videos nesta rodada."),
            dry_run: bool = typer.Option(False, "--dry-run", help="So estimativa de custo (pre-flight), sem gastar."),
            yes: bool = typer.Option(False, "--yes", "-y", help="Nao perguntar antes de gastar (modo real).")):
    """Avanca os videos ate a proxima aprovacao humana (quadros -> video). Sempre mostra o custo estimado antes."""
    s, con, st = _ctx()
    if channel and channel not in s.channels:
        typer.secho(f"canal desconhecido: {channel}. Opcoes: {', '.join(s.channels)}", fg="red")
        raise typer.Exit(2)
    pf = st.preflight(channel, limit)
    typer.echo(f"Pre-flight: {len(pf['videos'])} video(s), estimativa US${pf['total_usd']:.4f} (R${pf['total_brl']:.2f}) "
               "com os provedores disponiveis agora (cota gratis = US$0)")
    for v in pf["videos"]:
        typer.echo(f"  {v['video_id']:<28} {v['status']:<24} US${v['total_usd']:.4f} "
                   f"(img {v['images']:.3f} | video {v['video']:.3f} | voz {v['tts']:.3f} | llm {v['llm']:.4f}) "
                   f"| se as cotas gratis acabarem: US${v['paid_fallback_usd']:.4f}")
        typer.echo("      via " + ", ".join(f"{k}={c}" for k, c in v["providers"].items()))
    for ch, rem in pf["remaining_usd"].items():
        typer.echo(f"  saldo {ch}: " + ", ".join(f"{k.split(':', 1)[1].replace('*', 'global')}=US${v:.2f}" for k, v in rem.items()))
    if dry_run or not pf["videos"]:
        return
    if not s.mock and not yes and not typer.confirm("Gastar de verdade nessa rodada?"):
        raise typer.Exit(0)
    st.produce(channel, limit)
    _flush(st)


@app.command()
def pending():
    """Lista videos aguardando sua aprovacao."""
    s, con, st = _ctx()
    rows = db.rows(con, "SELECT id, channel, status, updated_ts FROM videos WHERE status IN (?,?) ORDER BY id",
                   (AWAIT_FRAMES, AWAIT_FINAL))
    if not rows:
        typer.echo("Nada pendente.")
    for r in rows:
        gate = "frames" if r["status"] == AWAIT_FRAMES else "final"
        typer.echo(f"{r['id']:<28} {r['channel']:<18} -> studio approve {r['id']} --gate {gate}")


@app.command()
def status():
    """Situacao de todos os videos."""
    s, con, st = _ctx()
    for r in db.rows(con, "SELECT v.id, v.status, t.title FROM videos v JOIN topics t ON t.id=v.topic_id ORDER BY v.id"):
        typer.echo(f"{r['id']:<28} {r['status']:<26} {r['title'][:60]}")


@app.command()
def approve(video_id: str = typer.Argument(None), gate: str = typer.Option(None, help="frames | final"),
            reject: bool = typer.Option(False, help="Rejeitar em vez de aprovar."),
            note: str = typer.Option("", help="Comentario."),
            all_pending: bool = typer.Option(False, "--all", help="Aprovar todos os pendentes desse gate."),
            force: bool = typer.Option(False, "--force", help="Aprovar mesmo se o validador (Decision 1) reprovar.")):
    """Aprovacao humana: quadros antes de gerar video (gate frames) e video final (gate final)."""
    s, con, st = _ctx()
    targets = []
    if all_pending:
        status_ = {"frames": AWAIT_FRAMES, "final": AWAIT_FINAL}[gate or "frames"]
        targets = [(r["id"], gate or "frames") for r in db.rows(con, "SELECT id FROM videos WHERE status=?", (status_,))]
    elif video_id:
        v = st.video(video_id)
        targets = [(video_id, gate or ("frames" if v["status"] == AWAIT_FRAMES else "final"))]
    for vid, g in targets:
        try:
            new = st.approve(vid, g, not reject, note, force=force)
            typer.echo(f"{vid}: {g} {'rejeitado' if reject else 'aprovado'} -> {new}")
        except ValueError as e:
            typer.secho(str(e), fg="red")
    _flush(st)


@app.command()
def preview(video_id: str):
    """TESTE: monta preview_NAO_APROVADO.mp4 de um video que aguarda a aprovacao dos quadros, sem aprovar nada."""
    s, con, st = _ctx()
    try:
        r = st.preview(video_id)
        val = r["validation"]
        typer.echo(f"{video_id}: {r['file']} | validador {'ok' if val['ok'] else 'reprovou: ' + ', '.join(val['failed'])}")
    except ValueError as e:
        typer.secho(str(e), fg="red")
    _flush(st)


@app.command()
def ingest(path: Path, channel: str = typer.Option(..., help="Canal dono da exportacao."),
           kind: str = typer.Option("metrics", help="metrics (TikTok Studio) | sales (TikTok Shop afiliado)")):
    """Importa CSV do TikTok Studio (metricas) ou do TikTok Shop (comissoes)."""
    s, con, st = _ctx()
    try:
        res = ingest_metrics(con, path, channel) if kind == "metrics" else ingest_sales(con, path, channel)
    except ValueError as e:  # unknown columns or an unreadable date: nothing was imported
        typer.secho(f"Importacao cancelada: {e}", fg="red")
        raise typer.Exit(2) from e
    typer.echo(json.dumps(res, ensure_ascii=False, indent=2))


@app.command()
def followers(channel: str = typer.Option(...), count: int = typer.Option(...), date: str = typer.Option(None)):
    """Registra o numero de seguidores de um canal (marcos 100 / 500 / 1.000 / 2.000)."""
    s, con, st = _ctx()
    record_followers(con, channel, count, date)
    typer.echo(f"{channel}: {count} seguidores registrados")


@app.command("report")
def report_ab(json_out: bool = typer.Option(False, "--json")):
    """Nexo: compara os formatos (canais) e diz o que cortar/escalar."""
    s, con, st = _ctx()
    r = ab_report(con)
    if json_out:
        r.pop("videos")
        typer.echo(json.dumps(r, ensure_ascii=False, indent=2, default=str))
        return
    typer.echo("Ranking de formato: " + (" > ".join(r["ranking"]) or "-"))
    typer.echo(f"Vencedor: {r['winner'] or 'ainda nao (amostra pequena)'} | vitorias por tema: {r['topic_wins']}")
    for ch, c in r["channels"].items():
        typer.echo(f"  {ch:<18} views {c['views']:>7} | 2s {c['retention_2s']:.0%} | fim {c['completion_rate']:.0%} | "
                   f"seg/1k {c['follows_per_1k']:.1f} | salv/1k {c['saves_per_1k']:.1f} | score {c['score']} | "
                   f"seguidores {c['followers'] or '-'} (proximo marco {c['next_milestone']})")
    for v in r["videos"]:
        typer.echo(f"    {v['channel']:<18} {str(v['video_id'] or '?'):<26} {v['views']:>7} views -> {v['decision']}")


@app.command()
def dashboard(port: int = 8501, host: str = "127.0.0.1"):
    """Painel local: http://localhost:8501"""
    import uvicorn

    from .web import create_app

    s, _, _ = _ctx()
    uvicorn.run(create_app(s), host=host, port=port)


@app.command()
def demo(topics: int = typer.Option(1, help="Temas no demo (cada um gera 1 video por canal).")):
    """Roda o fluxo inteiro (planeja, produz, aprova automaticamente, exporta). Use com --mock."""
    s, con, st = _ctx()
    if not s.mock:
        typer.secho("O demo aprova tudo sozinho; por seguranca ele so roda com --mock.", fg="red")
        raise typer.Exit(2)
    st.plan(topics)
    st.produce()
    for r in db.rows(con, "SELECT id FROM videos WHERE status=?", (AWAIT_FRAMES,)):
        st.approve(r["id"], "frames", True, "demo auto")
    st.produce()
    for r in db.rows(con, "SELECT id FROM videos WHERE status=?", (AWAIT_FINAL,)):
        st.approve(r["id"], "final", True, "demo auto")
    _flush(st)
    typer.echo("")
    typer.echo(render_text(report(s, con)))


@fin.command("report")
def fin_report(month: str = typer.Option(None, help="AAAA-MM (padrao: mes atual)"),
               json_out: bool = typer.Option(False, "--json"),
               out: Path = typer.Option(None, help="Salvar o relatorio (.json ou .txt).")):
    """Gasto por canal/agente/modelo/dia, orcamento, custo por video, plataforma, comissoes e ROI."""
    s, con, st = _ctx()
    r = report(s, con, month)
    text = json.dumps(r, ensure_ascii=False, indent=2) if json_out or (out and out.suffix == ".json") else render_text(r)
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        typer.echo(f"salvo em {out}")
    else:
        typer.echo(text)


@fin.command("add-platform")
def fin_add(agent: str = typer.Option(..., help="Nome do bot (ex.: 'Lina Conteudo')."),
            usd: float = typer.Option(...), date: str = typer.Option(None), note: str = typer.Option("")):
    """Registra gasto de um bot da plataforma na nuvem (nao ha API para puxar sozinho)."""
    s, con, st = _ctx()
    add_platform(con, agent, usd, date, note)
    typer.echo(f"registrado: {agent} US${usd:.2f}")


@fin.command("import-platform")
def fin_import(path: Path):
    """Importa CSV date,agent,usd[,note] com os gastos dos bots da plataforma."""
    s, con, st = _ctx()
    typer.echo(f"{import_platform(con, path)} linha(s) importada(s)")


if __name__ == "__main__":  # pragma: no cover
    app()

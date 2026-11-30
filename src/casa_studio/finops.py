"""FinOps: spend by channel/agent/model/day, budget burn, cost per video, platform (Grok Bot) spend, revenue, ROI.

Cloud agent platform spend (Grok Bot and its bots) cannot be pulled automatically: there is no API for it
here. Record it by hand (`studio finops add-platform`) or import a CSV (`studio finops import-platform`)."""

from __future__ import annotations

import csv
import sqlite3
from pathlib import Path

from . import db
from .config import Settings
from .gateway import Gateway

OK = "status IN ('ok','downgraded')"


def add_platform(con: sqlite3.Connection, agent: str, usd: float, date: str | None = None, note: str = "",
                 source: str = "manual") -> None:
    con.execute("INSERT INTO platform_spend(date,agent,usd,note,source) VALUES (?,?,?,?,?)",
                (date or db.now().strftime("%Y-%m-%d"), agent, float(usd), note, source))
    con.commit()


def import_platform(con: sqlite3.Connection, path: Path) -> int:
    """CSV with columns: date,agent,usd[,note]  (e.g. copied from the usage screen of the platform)."""
    n = 0
    with open(path, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            add_platform(con, r["agent"], float(str(r["usd"]).replace(",", ".")), r.get("date"),
                         r.get("note", ""), source=path.name)
            n += 1
    return n


def report(s: Settings, con: sqlite3.Connection, month: str | None = None) -> dict:
    month = month or db.now().strftime("%Y-%m")
    fx = s.fx

    def grp(col: str) -> list[dict]:
        return db.rows(con, f"SELECT COALESCE({col},'-') AS k, ROUND(SUM(cost_usd),4) AS usd, COUNT(*) AS calls, "
                            f"SUM(tokens_in) AS tin, SUM(tokens_out) AS tout FROM ledger WHERE month=? AND {OK} "
                            f"GROUP BY {col} ORDER BY usd DESC", (month,))

    studio_usd = float(db.one(con, f"SELECT COALESCE(SUM(cost_usd),0) FROM ledger WHERE month=? AND {OK}", (month,)))
    platform_usd = float(db.one(con, "SELECT COALESCE(SUM(usd),0) FROM platform_spend WHERE substr(date,1,7)=?",
                                (month,)))
    gw = Gateway(s, con, responder=lambda *a: "")
    burn = []
    for scope, key, per, cap in _all_limits(s, gw):
        spent = gw.burn(scope, key, per)
        burn.append({"scope": scope, "key": key, "period": per, "cap_usd": cap, "spent_usd": round(spent, 4),
                     "ratio": round(spent / cap, 3) if cap else None})
    per_video = db.rows(con, f"SELECT video_id, channel, ROUND(SUM(cost_usd),4) AS usd FROM ledger "
                             f"WHERE {OK} AND video_id IS NOT NULL GROUP BY video_id, channel ORDER BY video_id")
    revenue = db.rows(con, "SELECT channel, ROUND(SUM(commission_brl),2) AS commission_brl, "
                           "ROUND(SUM(gmv_brl),2) AS gmv_brl, COUNT(*) AS orders FROM sales "
                           "WHERE substr(date,1,7)=? OR date='' GROUP BY channel", (month,))
    roi = []
    spend_ch = {r["k"]: r["usd"] for r in grp("channel")}
    for ch in s.channels:
        rev = next((r["commission_brl"] for r in revenue if r["channel"] == ch), 0.0) or 0.0
        cost_brl = (spend_ch.get(ch) or 0.0) * fx
        roi.append({"channel": ch, "spend_brl": round(cost_brl, 2), "commission_brl": rev,
                    "roi": round((rev - cost_brl) / cost_brl, 3) if cost_brl else None})
    return {
        "month": month, "fx_brl_per_usd": fx,
        "studio_usd": round(studio_usd, 4), "platform_usd": round(platform_usd, 4),
        "total_usd": round(studio_usd + platform_usd, 4), "total_brl": round((studio_usd + platform_usd) * fx, 2),
        "by_channel": grp("channel"), "by_agent": grp("agent"), "by_model": grp("model"), "by_kind": grp("kind"),
        "by_day": grp("day"),
        "platform_by_agent": db.rows(con, "SELECT agent AS k, ROUND(SUM(usd),4) AS usd FROM platform_spend "
                                          "WHERE substr(date,1,7)=? GROUP BY agent ORDER BY usd DESC", (month,)),
        "budget_burn": burn,
        "by_billing": db.rows(con, f"SELECT COALESCE(billing,'-') AS k, ROUND(SUM(cost_usd),4) AS usd, COUNT(*) AS calls, "
                                   f"SUM(tokens_in) AS tin, SUM(tokens_out) AS tout, ROUND(SUM(shadow_usd),4) AS shadow "
                                   f"FROM ledger WHERE month=? AND {OK} GROUP BY billing ORDER BY calls DESC", (month,)),
        "saved_usd": round(float(db.one(con, f"SELECT COALESCE(SUM(shadow_usd-cost_usd),0) FROM ledger "
                                             f"WHERE month=? AND {OK}", (month,))), 4),
        "free_quota": free_quota(s, gw),
        "rate_limited": int(db.one(con, "SELECT COUNT(*) FROM ledger WHERE month=? AND status='rate_limited'", (month,))),
        "per_video": per_video,
        "cost_per_video_usd": round(sum(v["usd"] for v in per_video) / len(per_video), 4) if per_video else None,
        "blocked_calls": int(db.one(con, "SELECT COUNT(*) FROM ledger WHERE month=? AND status='blocked'", (month,))),
        "cache_hits": int(db.one(con, "SELECT COUNT(*) FROM ledger WHERE month=? AND status='cache_hit'", (month,))),
        "downgrades": int(db.one(con, "SELECT COUNT(*) FROM ledger WHERE month=? AND status='downgraded'", (month,))),
        "alerts": db.rows(con, "SELECT ts, level, message FROM alerts ORDER BY id DESC LIMIT 20"),
        "revenue": revenue, "roi": roi,
        "platform_cap_usd": s.budgets.get("platform", {}).get("monthly_usd"),
        "mock": s.mock,
    }


def free_quota(s: Settings, gw: Gateway) -> list[dict]:
    """Today's consumption of every free-tier candidate referenced by a route (counted from our ledger)."""
    seen, out = set(), []
    for keys in s.providers.get("routes", {}).values():
        for k in keys:
            if k in seen:
                continue
            seen.add(k)
            c = s.candidate(k)
            if gw.billing(c) != "free":
                continue
            u, lim = gw.quota_usage(c), c.get("free") or {}
            out.append({"k": k, "rpd_used": u["rpd"], "rpd": lim.get("rpd"), "tpd_used": u["tpd"], "tpd": lim.get("tpd"),
                        "units_used": round(u["units_day"], 2), "units_per_day": lim.get("units_per_day"),
                        "reset": lim.get("reset", "UTC"), "cooling": gw.cooling(c),
                        "trains_on_free": c.get("trains_on_free")})
    return out


def _all_limits(s: Settings, gw: Gateway):
    seen = set()
    for ch in s.channels:
        for lim in gw.limits(ch, None):
            if lim[:3] not in seen:
                seen.add(lim[:3])
                yield lim
    for ag in s.agents:
        for lim in gw.limits(None, ag):
            if lim[:3] not in seen:
                seen.add(lim[:3])
                yield lim


def render_text(r: dict) -> str:
    L = [f"FinOps {r['month']}{'  [MOCK: custos simulados]' if r['mock'] else ''}  (US$1 = R${r['fx_brl_per_usd']:.2f})",
         f"Estudio: US${r['studio_usd']:.4f} | Plataforma (manual/CSV): US${r['platform_usd']:.2f} | "
         f"Total: US${r['total_usd']:.4f} = R${r['total_brl']:.2f}",
         f"Custo medio por video: {('US${:.4f}'.format(r['cost_per_video_usd'])) if r['cost_per_video_usd'] else '-'} | "
         f"bloqueios: {r['blocked_calls']} | cache: {r['cache_hits']} | downgrades: {r['downgrades']} | "
         f"429 com troca de provedor: {r['rate_limited']}",
         f"Economia das camadas gratis/locais (custo sombra a preco pago): US${r['saved_usd']:.4f}", ""]
    L.append("Por cobranca (free = camada gratis, local = seu Mac, paid = cobrado):")
    for row in r["by_billing"] or []:
        L.append(f"  {row['k']:<8} {row['calls']:>4} chamadas | tokens {row['tin'] or 0}/{row['tout'] or 0} | "
                 f"pago US${row['usd'] or 0:.4f} | sombra US${row['shadow'] or 0:.4f}")
    L.append("Cota gratis hoje (contada pelo ledger):")
    for q in r["free_quota"]:
        lim = " | ".join(x for x in [
            f"req {q['rpd_used']}/{q['rpd']}" if q["rpd"] else f"req {q['rpd_used']}",
            f"tokens {q['tpd_used']}/{q['tpd']}" if q["tpd"] else "",
            f"unid {q['units_used']}/{q['units_per_day']}" if q["units_per_day"] else ""] if x)
        L.append(f"  {q['k']:<28} {lim}  (reset {q['reset']}){'  [429: resfriando]' if q['cooling'] else ''}"
                 f"{'  [treina com seus dados]' if q['trains_on_free'] else ''}")
    L.append("")
    for title, key in [("Por canal", "by_channel"), ("Por agente", "by_agent"), ("Por modelo", "by_model"),
                       ("Por tipo", "by_kind"), ("Por dia", "by_day"), ("Plataforma por agente", "platform_by_agent")]:
        L.append(f"{title}:")
        for row in r[key] or [{"k": "-", "usd": 0}]:
            L.append(f"  {str(row['k']):<36} US${(row['usd'] or 0):>9.4f}"
                     + (f"  {row.get('calls', '')} chamadas" if row.get("calls") else ""))
    L.append("Consumo de orcamento:")
    for b in r["budget_burn"]:
        bar = "#" * int(min(b["ratio"] or 0, 1) * 20)
        L.append(f"  {b['scope']}:{b['key']:<18} {b['period']:<7} {bar:<20} {(b['ratio'] or 0):>6.1%} de US${b['cap_usd']:.2f}")
    L.append("ROI por canal (comissao vs gasto):")
    for x in r["roi"]:
        L.append(f"  {x['channel']:<18} gasto R${x['spend_brl']:.2f}  comissao R${x['commission_brl']:.2f}  "
                 f"ROI {('%.0f%%' % (x['roi'] * 100)) if x['roi'] is not None else '-'}")
    if r["alerts"]:
        L.append("Alertas recentes:")
        L += [f"  [{a['level']}] {a['message']}" for a in r["alerts"][:8]]
    return "\n".join(L)

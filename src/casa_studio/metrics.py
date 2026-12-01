"""Nexo: ingest TikTok Studio / TikTok Shop affiliate exports and compare channel formats (A/B).

Exports change column names (and come in pt-BR or English), so columns are matched by aliases.
If your export has a column we do not know, add it to ALIASES."""

from __future__ import annotations

import csv
import re
import sqlite3
import unicodedata
from collections import defaultdict
from datetime import date
from pathlib import Path

from . import db


def _k(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.strip().lower())
    return re.sub(r"[^a-z0-9]+", "_", "".join(c for c in s if not unicodedata.combining(c))).strip("_")


ALIASES = {
    "post_title": ["video_title", "titulo", "titulo_do_video", "title", "descricao", "description", "legenda", "caption"],
    "video_id": ["video_id", "id_do_video", "studio_video_id"],
    "posted_date": ["date", "data", "post_time", "data_de_publicacao", "publish_time", "posted"],
    "views": ["views", "video_views", "visualizacoes", "visualizacoes_do_video", "plays"],
    "likes": ["likes", "curtidas"],
    "comments": ["comments", "comentarios"],
    "shares": ["shares", "compartilhamentos"],
    "saves": ["saves", "favorites", "favoritos", "salvamentos"],
    "new_followers": ["new_followers", "novos_seguidores", "followers_gained", "seguidores_ganhos"],
    "profile_visits": ["profile_views", "visitas_ao_perfil", "profile_visits"],
    "avg_watch_s": ["average_watch_time", "tempo_medio_de_exibicao", "avg_watch_time", "tempo_medio_assistido"],
    "completion_rate": ["watched_full_video", "watched_full_video_pct", "assistiram_ao_video_completo",
                        "taxa_de_conclusao", "completion_rate", "full_video_watched"],
    "retention_2s": ["retention_2s", "retencao_2s", "viewers_past_2s", "passaram_dos_2s", "retention_3s"],
}
SALES_ALIASES = {
    "order_id": ["order_id", "id_do_pedido", "pedido"],
    "video_id": ["video_id", "id_do_video", "content_id"],
    "date": ["date", "data", "order_date", "data_do_pedido", "created_time"],
    "product": ["product", "produto", "product_name", "nome_do_produto"],
    "gmv_brl": ["gmv", "valor", "order_amount", "valor_do_pedido", "payment_amount"],
    "commission_brl": ["commission", "comissao", "estimated_commission", "comissao_estimada", "est_commission"],
    "status": ["status", "order_status", "status_do_pedido"],
}


def _num(v) -> float:
    if v is None:
        return 0.0
    s = str(v).strip().replace("R$", "").replace("%", "").strip().rstrip("s").strip()
    if not s or s == "-":
        return 0.0
    if ":" in s:                       # 00:00:08 or 0:08 (watch time)
        secs = 0.0
        for part in s.split(":"):
            secs = secs * 60 + float(part.replace(",", ".") or 0)
        return secs
    if re.fullmatch(r"\d{1,3}(\.\d{3})+", s):   # 4.200 (pt-BR thousands)
        s = s.replace(".", "")
    elif "," in s and "." in s:          # 1.234,56
        s = s.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(,\d{3})+", s):   # 4,200 (en thousands)
        s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    mult = 1
    if s.lower().endswith("k"):
        mult, s = 1000, s[:-1]
    try:
        return float(s) * mult
    except ValueError:
        return 0.0


_ISO_DATE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")
_SHORT_DATE = re.compile(r"^(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4}|\d{2})(?!\d)")


def iso_date(raw: str | None) -> str:
    """Reports group by the YYYY-MM prefix, so a date kept as typed in the export (20/12/2026) falls
    out of every month. Short dates are read day-first, the Brazilian convention, unless only
    month-first is a valid date. Empty stays empty; anything unreadable raises."""
    text = (raw or "").strip()
    if not text:
        return ""
    try:
        if m := _ISO_DATE.match(text):
            year, month, day = (int(g) for g in m.groups())
        elif m := _SHORT_DATE.match(text):
            first, second, year = (int(g) for g in m.groups())
            year += 2000 if year < 100 else 0
            day, month = (second, first) if second > 12 >= first else (first, second)
        else:
            raise ValueError(text)
        return date(year, month, day).isoformat()
    except ValueError:
        raise ValueError(f"data nao reconhecida: {text!r} (use AAAA-MM-DD ou DD/MM/AAAA)") from None


def _map(header: list[str], aliases: dict) -> dict[str, str]:
    norm = {_k(h): h for h in header}
    out = {}
    for field, names in aliases.items():
        for n in names:
            if n in norm:
                out[field] = norm[n]
                break
    return out


def _read(path: Path) -> list[dict]:
    raw = path.read_text(encoding="utf-8-sig")
    dialect = csv.Sniffer().sniff(raw.splitlines()[0], delimiters=",;\t")
    return list(csv.DictReader(raw.splitlines(), dialect=dialect))


def _match_video(con: sqlite3.Connection, channel: str, title: str, video_id: str | None) -> str | None:
    if video_id and db.one(con, "SELECT id FROM videos WHERE id=?", (video_id,)):
        return video_id
    if not title:
        return None
    for r in db.rows(con, "SELECT id, post_title FROM videos WHERE channel=? AND post_title IS NOT NULL", (channel,)):
        a, b = _k(r["post_title"])[:40], _k(title)[:40]
        if a and (a.startswith(b) or b.startswith(a)):
            return r["id"]
    return None


def ratio(raw: str | float | None) -> float:
    """Rate as a 0-1 fraction. The percent sign decides: without it, "0,8%" and the fraction 0.8 are
    the same number, and a video 0.8% of viewers finished would be stored as an 80% completion."""
    value = _num(raw)
    if "%" in str(raw or ""):
        return value / 100
    return value / 100 if value > 1 else value


def ingest_metrics(con: sqlite3.Connection, path: Path, channel: str) -> dict:
    rows = _read(path)
    if not rows:
        return {"rows": 0, "matched": 0}
    m = _map(list(rows[0].keys()), ALIASES)
    if "views" not in m:
        raise ValueError(f"nao achei a coluna de views em {path.name}; colunas: {list(rows[0].keys())}")
    matched = 0
    for r in rows:
        g = {f: r.get(col) for f, col in m.items()}
        title = (g.get("post_title") or "").strip()
        vid = _match_video(con, channel, title, (g.get("video_id") or "").strip() or None)
        matched += bool(vid)
        comp = ratio(g.get("completion_rate"))
        ret = ratio(g.get("retention_2s"))
        con.execute(
            "INSERT OR REPLACE INTO metrics(channel,video_id,post_title,posted_date,views,likes,comments,shares,saves,"
            "new_followers,profile_visits,avg_watch_s,completion_rate,retention_2s,imported_ts,source_file)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (channel, vid, title, (g.get("posted_date") or "").strip(), int(_num(g.get("views"))),
             int(_num(g.get("likes"))), int(_num(g.get("comments"))), int(_num(g.get("shares"))),
             int(_num(g.get("saves"))), int(_num(g.get("new_followers"))), int(_num(g.get("profile_visits"))),
             _num(g.get("avg_watch_s")), comp, ret,
             db.now().isoformat(timespec="seconds"), path.name))
    con.commit()
    return {"rows": len(rows), "matched": matched, "columns": m}


def ingest_sales(con: sqlite3.Connection, path: Path, channel: str) -> dict:
    rows = _read(path)
    if not rows:
        return {"rows": 0}
    m = _map(list(rows[0].keys()), SALES_ALIASES)
    if "commission_brl" not in m:
        raise ValueError(f"nao achei a coluna de comissao em {path.name}; colunas: {list(rows[0].keys())}")
    sales = []
    for i, r in enumerate(rows):  # read every row before writing: a bad date must not leave half a file imported
        g = {f: r.get(col) for f, col in m.items()}
        order = (g.get("order_id") or f"{path.name}:{i}").strip()
        try:
            sold_on = iso_date(g.get("date"))
        except ValueError as e:
            raise ValueError(f"{path.name} linha {i + 2}: {e}") from e
        sales.append((channel, (g.get("video_id") or "").strip() or None, order, sold_on,
                      (g.get("product") or "").strip(), _num(g.get("gmv_brl")), _num(g.get("commission_brl")),
                      (g.get("status") or "").strip(), path.name))
    con.executemany(
        "INSERT OR REPLACE INTO sales(channel,video_id,order_id,date,product,gmv_brl,commission_brl,status,source_file)"
        " VALUES (?,?,?,?,?,?,?,?,?)", sales)
    con.commit()
    return {"rows": len(sales), "columns": m}


def record_followers(con: sqlite3.Connection, channel: str, count: int, date: str | None = None) -> None:
    con.execute("INSERT OR REPLACE INTO followers VALUES (?,?,?)",
                (channel, date or db.now().strftime("%Y-%m-%d"), int(count)))
    con.commit()


# Targets from the Casa Esperta plan (Nexo recalibrates after 2 weeks of data)
TARGETS = {"retention_2s": 0.70, "completion_rate": 0.30, "shares_per_1k": 5, "saves_per_1k": 10, "follows_per_1k": 3}
MIN_VIEWS = 1000  # do not judge a video before ~1,000 views
MILESTONES = [100, 500, 1000, 2000]


def per_video(con: sqlite3.Connection) -> list[dict]:
    out = []
    for r in db.rows(con, "SELECT m.*, v.topic_id FROM metrics m LEFT JOIN videos v ON v.id=m.video_id"):
        views = max(r["views"] or 0, 1)
        r["shares_per_1k"] = 1000 * (r["shares"] or 0) / views
        r["saves_per_1k"] = 1000 * (r["saves"] or 0) / views
        r["follows_per_1k"] = 1000 * (r["new_followers"] or 0) / views
        r["decision"] = decide(r)
        out.append(r)
    return out


def decide(r: dict) -> str:
    if (r.get("views") or 0) < MIN_VIEWS:
        return "aguardar (<1.000 views)"
    weak = []
    if r.get("retention_2s") and r["retention_2s"] < TARGETS["retention_2s"] * 0.8:
        weak.append("gancho")
    if r.get("completion_rate") is not None and r["completion_rate"] < TARGETS["completion_rate"] * 0.6:
        weak.append("ritmo")
    if r["follows_per_1k"] < TARGETS["follows_per_1k"] * 0.5 and r["saves_per_1k"] < TARGETS["saves_per_1k"] * 0.5:
        weak.append("valor")
    if len(weak) >= 2:
        return "cortar (" + ", ".join(weak) + ")"
    strong = (r["follows_per_1k"] >= TARGETS["follows_per_1k"] and (r.get("completion_rate") or 0) >= TARGETS["completion_rate"])
    if strong:
        return "escalar (fazer 3-5 variacoes de gancho / parte 2)"
    return "manter (trocar " + weak[0] + ")" if weak else "manter"


def score(c: dict) -> float:
    """Composite used to rank formats: each metric relative to its target, capped at 2x."""
    parts = [
        min((c.get("completion_rate") or 0) / TARGETS["completion_rate"], 2),
        min(c["follows_per_1k"] / TARGETS["follows_per_1k"], 2) * 1.5,  # Phase 1 goal = followers
        min(c["saves_per_1k"] / TARGETS["saves_per_1k"], 2),
        min(c["shares_per_1k"] / TARGETS["shares_per_1k"], 2),
    ]
    if c.get("retention_2s"):
        parts.append(min(c["retention_2s"] / TARGETS["retention_2s"], 2))
    return round(sum(parts) / len(parts), 3)


def ab_report(con: sqlite3.Connection) -> dict:
    vids = per_video(con)
    agg: dict[str, dict] = defaultdict(lambda: defaultdict(float))
    for r in vids:
        a = agg[r["channel"]]
        a["videos"] += 1
        for k in ("views", "likes", "comments", "shares", "saves", "new_followers"):
            a[k] += r[k] or 0
        a["_comp_w"] += (r["completion_rate"] or 0) * (r["views"] or 0)
        a["_ret_w"] += (r["retention_2s"] or 0) * (r["views"] or 0)
    channels = {}
    for ch, a in agg.items():
        views = max(a["views"], 1)
        c = {"videos": int(a["videos"]), "views": int(a["views"]), "new_followers": int(a["new_followers"]),
             "completion_rate": a["_comp_w"] / views, "retention_2s": a["_ret_w"] / views,
             "shares_per_1k": 1000 * a["shares"] / views, "saves_per_1k": 1000 * a["saves"] / views,
             "follows_per_1k": 1000 * a["new_followers"] / views}
        c["score"] = score(c)
        f = db.rows(con, "SELECT count, date FROM followers WHERE channel=? ORDER BY date DESC LIMIT 1", (ch,))
        c["followers"] = f[0]["count"] if f else None
        c["next_milestone"] = next((m for m in MILESTONES if (c["followers"] or 0) < m), None)
        channels[ch] = c
    # head-to-head on the SAME topic (fair A/B): who wins each topic with enough views on all sides
    by_topic: dict[int, list[dict]] = defaultdict(list)
    for r in vids:
        if r.get("topic_id") and (r["views"] or 0) >= MIN_VIEWS:
            by_topic[r["topic_id"]].append(r)
    wins: dict[str, int] = defaultdict(int)
    for rs in by_topic.values():
        if len(rs) >= 2:
            best = max(rs, key=lambda r: score(r))
            wins[best["channel"]] += 1
    ranked = sorted(channels.items(), key=lambda kv: kv[1]["score"], reverse=True)
    enough = all(c["views"] >= MIN_VIEWS * 3 for c in channels.values()) and len(channels) >= 2
    return {"channels": channels, "ranking": [k for k, _ in ranked], "topic_wins": dict(wins),
            "winner": ranked[0][0] if ranked and enough else None,
            "sample_ok": enough, "videos": vids}
